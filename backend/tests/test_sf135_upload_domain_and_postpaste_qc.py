# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-135: upload portrait domain-mismatch detection and post-paste QC provenance."""

from __future__ import annotations

import io
import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.errors import LLMError
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible, WardrobeState
from mvdirector.qc.vision import SourcePortraitMediumVerdict, VisionVerdict
from PIL import Image

from songfilm_api import service
from songfilm_api.main import app


def _png_bytes(
    size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (180, 120, 90)
) -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", size, color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _write_grid_png(
    path: Path, size: tuple[int, int] = (1024, 1024), color: tuple[int, int, int] = (110, 140, 170)
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.new("RGB", size, color) as img:
        img.save(path, format="PNG")
    return path


def _make_ref_still_template() -> WorkflowTemplate:
    return WorkflowTemplate(
        name="ref_still",
        graph={"1": {}},
        bindings=WorkflowBindings(
            workflow="ref_still.json",
            inputs={"reference_image": [Binding(node="1", field="image")]},
        ),
    )


class _FakeProvider:
    def lease(self, _proj: Any) -> Any:
        return nullcontext(object())


class _FakeVisionJudge:
    """Generic model-agnostic VisionJudge stub supporting medium, sheet, and post-comp audits."""

    def __init__(
        self,
        *,
        medium_by_photo: Any,
        sheet_verdict: VisionVerdict | None = None,
        post_comp_verdict: VisionVerdict | None = None,
        post_comp_error: Exception | None = None,
        medium_error: Exception | None = None,
    ) -> None:
        self._medium_by_photo = medium_by_photo
        self._sheet_verdict = sheet_verdict or VisionVerdict(
            spec_match=0.92,
            artifact_free=0.94,
            character_match=0.90,
            issues=[],
            fix="",
        )
        self._post_comp_verdict = post_comp_verdict
        self._post_comp_error = post_comp_error
        self._medium_error = medium_error
        self.medium_calls: int = 0
        self.sheet_calls: int = 0
        self.post_comp_calls: int = 0
        self.post_comp_replaced_panels: list[tuple[str, ...]] = []

    def classify_source_portrait_medium(self, photos: list[Path]) -> SourcePortraitMediumVerdict:
        self.medium_calls += 1
        if self._medium_error is not None:
            raise self._medium_error
        return self._medium_by_photo(photos)

    def judge_reference_sheet(self, *_args: Any, **_kwargs: Any) -> VisionVerdict:
        self.sheet_calls += 1
        return self._sheet_verdict

    def audit_post_composition_sheet(
        self,
        _sheet_path: Path,
        _character: Character,
        _manifest: Manifest,
        replaced_panels: tuple[str, ...],
        **_kwargs: Any,
    ) -> VisionVerdict:
        self.post_comp_calls += 1
        self.post_comp_replaced_panels.append(tuple(replaced_panels))
        if self._post_comp_error is not None:
            raise self._post_comp_error
        assert self._post_comp_verdict is not None
        return self._post_comp_verdict


def _make_medium_from_top_pixel(photos: list[Path]) -> SourcePortraitMediumVerdict:
    # Red-dominant upload => stylized 3D CG portrait; green-dominant => real camera photo.
    with Image.open(photos[0]) as im:
        rgb = im.convert("RGB")
        px = rgb.getpixel((0, 0))
    assert isinstance(px, tuple)
    r, g = int(px[0]), int(px[1])
    if r > g + 40:
        return SourcePortraitMediumVerdict(
            medium="stylized",
            confidence=0.94,
            style_summary="stylized 3D CG render",
            reason="Non-photographic shaded rendering.",
        )
    return SourcePortraitMediumVerdict(
        medium="photorealistic",
        confidence=0.93,
        style_summary="natural camera portrait",
        reason="Authentic camera lens photograph.",
    )


def test_preplan_stylized_upload_on_realistic_project_auto_restyles_and_warns_without_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-plan intake detects stylized upload vs real photo and audits post-paste single-pass."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    seed_calls: list[int] = []

    def _fake_seed(
        project: Any, _manifest: Manifest, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        seed_calls.append(1)
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(
            project.reference_dir / f"preplan_cand_{len(seed_calls)}.png", size=(1024, 1024)
        )
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Realistic Live Action Film",
                "demo_mode": False,
                "music_style": "35mm live-action concert documentary",
                "is_realistic_style": True,
            },
        ).json()["id"]

        # 1) Stylized 3D CG portrait upload + Auto (preserve_uploaded_angles omitted):
        #    automatically restyles all 4 angles, warns creator, ZERO retries, pure AI QC passes!
        judge_stylized = _FakeVisionJudge(medium_by_photo=_make_medium_from_top_pixel)
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_stylized)
        seed_calls.clear()
        res_auto = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("cg.png", _png_bytes((256, 256), (235, 45, 45)), "image/png"))],
        )
        assert res_auto.status_code == 200, res_auto.text
        assert len(seed_calls) == 1
        assert judge_stylized.medium_calls == 1
        assert judge_stylized.post_comp_calls == 0
        pre_auto = res_auto.json()["preplan_turnarounds"]["lead:base"]
        assert all(src == "ai_generated" for src in pre_auto["panel_sources"].values())
        assert pre_auto["warnings"], "Expected domain-mismatch advisory warning."
        assert any("stylized" in w.lower() for w in pre_auto["warnings"])
        assert all("preserve_uploaded_angles" not in w.lower() for w in pre_auto["warnings"])
        assert pre_auto["qc"]["passed"] is True
        assert pre_auto["qc"]["panels_replaced_post_audit"] is False

        # 2) Matching real camera portrait + Auto: ZERO false-positive warnings, keeps uploaded
        #    angles verbatim, runs single-pass post-composition audit -> passed=True!
        judge_real = _FakeVisionJudge(
            medium_by_photo=_make_medium_from_top_pixel,
            post_comp_verdict=VisionVerdict(
                spec_match=0.91,
                artifact_free=0.93,
                character_match=0.92,
                issues=[],
                fix="",
            ),
        )
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_real)
        seed_calls.clear()
        res_real = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("real.png", _png_bytes((256, 256), (40, 210, 80)), "image/png"))],
        )
        assert res_real.status_code == 200, res_real.text
        assert len(seed_calls) == 1
        assert judge_real.post_comp_calls == 1
        pre_real = res_real.json()["preplan_turnarounds"]["lead:base"]
        assert pre_real["warnings"] == []
        assert pre_real["panel_sources"]["front"] == "original"
        assert pre_real["panel_sources"]["face"] == "original"
        assert pre_real["qc"]["passed"] is True
        assert pre_real["qc"]["panels_replaced_post_audit"] is True
        assert pre_real["qc"]["post_composition_audit"] == "passed"
        assert pre_real["qc"]["post_composition_passed"] is True
        assert set(pre_real["qc"]["replaced_panels"]) == {"front", "face"}

        # 3) Explicit preserve_uploaded_angles=true with stylized upload: honors explicit user
        #    choice, warns clearly, runs SINGLE-PASS post-comp check (ZERO retries!) that flags
        #    the mixed-domain split so the sheet NEVER falsely reports Vision QC Passed!
        judge_split = _FakeVisionJudge(
            medium_by_photo=_make_medium_from_top_pixel,
            post_comp_verdict=VisionVerdict(
                spec_match=0.45,
                artifact_free=0.50,
                character_match=0.40,
                issues=["Cross-panel domain split: stylized front/face vs photographic profile."],
                fix="Restyle all angles in one uniform visual medium.",
            ),
        )
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_split)
        seed_calls.clear()
        res_keep = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "character": "lead",
                "mode": "generate",
                "layout": "grid",
                "lock": "true",
                "preserve_uploaded_angles": "true",
            },
            files=[("files", ("cg.png", _png_bytes((256, 256), (235, 45, 45)), "image/png"))],
        )
        assert res_keep.status_code == 200, res_keep.text
        assert len(seed_calls) == 1, "Must NEVER retry synthesis over immutable user upload."
        assert judge_split.post_comp_calls == 1
        pre_keep = res_keep.json()["preplan_turnarounds"]["lead:base"]
        assert pre_keep["panel_sources"]["front"] == "original"
        assert any("kept as-is" in w.lower() for w in pre_keep["warnings"])
        assert pre_keep["qc"]["passed"] is False
        assert pre_keep["qc"]["panels_replaced_post_audit"] is True
        assert pre_keep["qc"]["post_composition_audit"] == "warning"
        assert pre_keep["qc"]["post_composition_passed"] is False
        assert "Cross-panel domain split" in pre_keep["qc"]["reason"]


def test_postplan_mixed_upload_post_paste_invalidation_panel_replace_and_r2_legacy_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-plan mixed uploads restyle; post-paste skip/panel-replace invalidate stale QC pass."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    def _fake_api_seed(
        project: Any, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(
            project.reference_dir / "lead_base_seed_candidate_01.png", size=(1024, 1024)
        )
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(service.mvd_api, "seed_reference_from_photos", _fake_api_seed)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Postplan Realistic",
                "demo_mode": False,
                "music_style": "35mm live action indie film",
                "is_realistic_style": True,
            },
        ).json()["id"]
        proj = service.open_project(pid)
        lead = Character(
            name="Lead",
            appearance="Performer in dark coat",
            wardrobe=[WardrobeState(id="base", description="dark coat")],
        )
        proj.save_manifest(
            Manifest(
                title="Postplan Realistic",
                duration=20.0,
                fps=24,
                character=lead,
                characters={"lead": lead},
                visual_bible=VisualBible(
                    style="35mm live action indie film",
                    is_realistic_style=True,
                ),
            )
        )

        # 1) Mixed upload set (1 real photo + 1 stylized CG portrait) + Auto -> restyles all 4!
        judge_mixed = _FakeVisionJudge(medium_by_photo=_make_medium_from_top_pixel)
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_mixed)
        res_mixed = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "true",
            },
            files=[
                ("files", ("front.png", _png_bytes((256, 256), (40, 210, 80)), "image/png")),
                ("files", ("profile.png", _png_bytes((256, 256), (235, 45, 45)), "image/png")),
            ],
        )
        assert res_mixed.status_code == 200, res_mixed.text
        sheet_rel = proj.load_manifest().characters["lead"].references["base"].sheet
        assert sheet_rel is not None
        body_mixed = res_mixed.json()
        assert all(
            src == "ai_generated"
            for src in body_mixed["reference_panel_sources"][sheet_rel].values()
        )
        assert any(
            "mix" in w.lower() for w in body_mixed["reference_turnaround_warnings"][sheet_rel]
        )
        assert body_mixed["turnaround_qc"][sheet_rel]["passed"] is True
        assert judge_mixed.post_comp_calls == 0

        # 2) Post-plan preserve_uploaded_angles=true where post-comp vision check raises LLMError:
        #    MUST invalidate pre-paste passed=True AND drop stale top-level score (0.0, not 0.92)!
        judge_skip = _FakeVisionJudge(
            medium_by_photo=_make_medium_from_top_pixel,
            post_comp_error=LLMError("vision timeout"),
        )
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_skip)
        res_skip = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "true",
                "preserve_uploaded_angles": "true",
            },
            files=[("files", ("real.png", _png_bytes((256, 256), (40, 210, 80)), "image/png"))],
        )
        assert res_skip.status_code == 200, res_skip.text
        qc_skip = res_skip.json()["turnaround_qc"][sheet_rel]
        assert qc_skip["passed"] is False
        assert qc_skip["score"] == 0.0
        assert qc_skip["panels_replaced_post_audit"] is True
        assert qc_skip["post_composition_audit"] == "skipped"
        assert qc_skip["post_composition_passed"] is None
        assert set(qc_skip["replaced_panels"]) == {"front", "face"}

        # 3) Single-panel replacement on an audited sheet invalidates stale "passed: true" badge,
        #    and a second sequential panel replacement accumulates replaced_panels without flipping
        #    pre_replacement_passed or post_composition_audit!
        sheet_abs = proj.path(sheet_rel)
        canonical_qc = sheet_abs.with_name(f"{sheet_abs.name}.qc.json")
        canonical_qc.write_text(
            json.dumps({"passed": True, "score": 0.96, "issues": [], "reason": "Clean"}),
            encoding="utf-8",
        )
        assert tc.get(f"/api/projects/{pid}").json()["turnaround_qc"][sheet_rel]["passed"] is True
        res_rep = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"angle": "front", "character": "lead", "state": "base"},
            files={"file": ("new_front.png", _png_bytes((256, 256), (120, 140, 160)), "image/png")},
        )
        assert res_rep.status_code == 200, res_rep.text
        qc_rep = res_rep.json()["turnaround_qc"][sheet_rel]
        assert qc_rep["passed"] is False
        assert qc_rep["score"] == 0.0
        assert qc_rep["panels_replaced_post_audit"] is True
        assert qc_rep["replaced_panels"] == ["front"]
        assert qc_rep["post_composition_audit"] == "unverified"
        assert qc_rep["post_composition_passed"] is None

        res_rep2 = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"angle": "profile", "character": "lead", "state": "base"},
            files={
                "file": ("new_profile.png", _png_bytes((256, 256), (130, 150, 170)), "image/png")
            },
        )
        assert res_rep2.status_code == 200, res_rep2.text
        qc_rep2 = res_rep2.json()["turnaround_qc"][sheet_rel]
        assert qc_rep2["passed"] is False
        assert qc_rep2["score"] == 0.0
        assert qc_rep2["panels_replaced_post_audit"] is True
        assert qc_rep2["replaced_panels"] == ["front", "profile"]
        assert qc_rep2["post_composition_audit"] == "unverified"
        assert qc_rep2["post_composition_passed"] is None
        raw_rep2 = json.loads(canonical_qc.read_text(encoding="utf-8"))
        assert raw_rep2["pre_replacement_passed"] is True

        # 4) Cross-repo R2 legacy cleanup in _copy_reference_qc_sidecar: even if local canonical
        #    was already unlinked before calling _copy_reference_qc_sidecar, remote deletes fire
        #    for BOTH canonical <sheet>.png.qc.json and legacy <sheet>.qc.json!
        deleted_remote: list[str] = []

        class _FakeStorage:
            def delete_object(self, rel: str) -> None:
                deleted_remote.append(rel)

        proj.storage = _FakeStorage()  # type: ignore[assignment]
        unaudited_src = _write_grid_png(proj.reference_dir / "unaudited_cand.png")
        canonical_qc.unlink(missing_ok=True)
        legacy_qc = sheet_abs.with_suffix(".qc.json")
        legacy_qc.write_text(json.dumps({"passed": True, "score": 0.95}), encoding="utf-8")
        assert service._copy_reference_qc_sidecar(proj, unaudited_src, sheet_abs) is None
        assert not legacy_qc.exists()
        assert proj.rel(canonical_qc) in deleted_remote
        assert proj.rel(legacy_qc) in deleted_remote


def test_upload_domain_check_fails_open_and_tampered_unverified_sidecar_never_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Intake fails open on vision errors; tampered replaced sidecars never claim passed=True."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    judge_err = _FakeVisionJudge(
        medium_by_photo=_make_medium_from_top_pixel,
        medium_error=LLMError("vision offline"),
        post_comp_verdict=VisionVerdict(
            spec_match=0.90, artifact_free=0.90, character_match=0.90, issues=[], fix=""
        ),
    )
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_err)

    def _fake_seed(
        project: Any, _manifest: Manifest, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(project.reference_dir / "failopen_cand.png", size=(1024, 1024))
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Fail Open Realistic",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        res = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("real.png", _png_bytes((256, 256), (40, 210, 80)), "image/png"))],
        )
        assert res.status_code == 200, res.text
        pre = res.json()["preplan_turnarounds"]["lead:base"]
        # Fails open: does not crash or emit false-positive warnings, keeps uploaded front/face.
        assert pre["warnings"] == []
        assert pre["panel_sources"]["front"] == "original"

        # Tampered sidecar with passed=True + panels_replaced_post_audit=True + unverified MUST
        # be coerced to passed=False and score=0.0 by _read_turnaround_qc_sidecar!
        proj = service.open_project(pid)
        tampered_sheet = _write_grid_png(proj.reference_dir / "tampered_sheet.png")
        tampered_qc = tampered_sheet.with_name("tampered_sheet.png.qc.json")
        tampered_qc.write_text(
            json.dumps(
                {
                    "passed": True,
                    "score": 0.99,
                    "panels_replaced_post_audit": True,
                    "replaced_panels": ["front", "face"],
                    "post_composition_audit": "unverified",
                }
            ),
            encoding="utf-8",
        )
        parsed = service._read_turnaround_qc_sidecar(proj, proj.rel(tampered_sheet))
        assert parsed is not None
        assert parsed.passed is False
        assert parsed.score == 0.0
        assert parsed.panels_replaced_post_audit is True
        assert parsed.post_composition_passed is None

        # Contradictory explicit post_composition_passed=False or non-bool "true" MUST fail closed!
        for bad_val, expected_post in ((False, False), ("true", None)):
            tampered_qc.write_text(
                json.dumps(
                    {
                        "passed": True,
                        "score": 0.97,
                        "panels_replaced_post_audit": True,
                        "replaced_panels": ["front"],
                        "post_composition_audit": "passed",
                        "post_composition_passed": bad_val,
                    }
                ),
                encoding="utf-8",
            )
            bad_parsed = service._read_turnaround_qc_sidecar(proj, proj.rel(tampered_sheet))
            assert bad_parsed is not None
            assert bad_parsed.passed is False
            assert bad_parsed.post_composition_passed is expected_post


def test_preplan_post_paste_audit_runs_outside_run_lock_and_gpu_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-paste vision audit in synthesize_character_turnaround releases GPU lease & run_lock."""
    from contextlib import contextmanager

    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    lease_active = {"held": False}

    class _TrackingProvider:
        @contextmanager
        def lease(self, _proj: Any) -> Any:
            lease_active["held"] = True
            try:
                yield object()
            finally:
                lease_active["held"] = False

    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _TrackingProvider())

    def _fake_seed(
        project: Any, _manifest: Manifest, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(project.reference_dir / "lockcheck_cand.png", size=(1024, 1024))
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

    observed: dict[str, bool] = {}

    class _LockInspectingJudge(_FakeVisionJudge):
        def audit_post_composition_sheet(
            self,
            _sheet_path: Path,
            _character: Character,
            _manifest: Manifest,
            replaced_panels: tuple[str, ...],
            **_kwargs: Any,
        ) -> VisionVerdict:
            observed["gpu_lease_held"] = lease_active["held"]
            # Attempt a non-blocking run_lock() acquisition to prove run_lock is NOT held!
            proj_root = _sheet_path.parents[4]
            probe_proj = service.open_local_project(proj_root)
            with probe_proj.run_lock():
                observed["run_lock_reacquired"] = True
            return super().audit_post_composition_sheet(
                _sheet_path, _character, _manifest, replaced_panels, **_kwargs
            )

    judge = _LockInspectingJudge(
        medium_by_photo=_make_medium_from_top_pixel,
        post_comp_verdict=VisionVerdict(
            spec_match=0.92, artifact_free=0.93, character_match=0.91, issues=[], fix=""
        ),
    )
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Lock Hygiene Realistic",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        res = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("real.png", _png_bytes((256, 256), (40, 210, 80)), "image/png"))],
        )
        assert res.status_code == 200, res.text
        assert observed == {"gpu_lease_held": False, "run_lock_reacquired": True}


def test_post_paste_vision_audit_gated_off_when_vision_identity_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SF-53 compliance: qc.vision_identity=False skips post-paste vision audit (0 calls)."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    def _fake_seed(
        project: Any, _manifest: Manifest, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(project.reference_dir / "vi_gate_cand.png", size=(1024, 1024))
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Consent Gate Realistic",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        upd = tc.patch(f"/api/projects/{pid}/settings", json={"vision_identity": False})
        assert upd.status_code == 200, upd.text
        assert upd.json()["pipeline_settings"]["vision_identity"] is False

        judge = _FakeVisionJudge(
            medium_by_photo=_make_medium_from_top_pixel,
            post_comp_verdict=VisionVerdict(
                spec_match=0.95, artifact_free=0.95, character_match=0.95, issues=[], fix=""
            ),
        )
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge)

        res = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("real.png", _png_bytes((256, 256), (40, 210, 80)), "image/png"))],
        )
        assert res.status_code == 200, res.text
        assert judge.sheet_calls == 1
        assert judge.post_comp_calls == 0
        pre = res.json()["preplan_turnarounds"]["lead:base"]
        assert pre["panel_sources"]["front"] == "original"
        assert pre["qc"]["passed"] is False
        assert pre["qc"]["score"] == 0.0
        assert pre["qc"]["panels_replaced_post_audit"] is True
        assert pre["qc"]["post_composition_audit"] == "unverified"
        assert pre["qc"]["post_composition_passed"] is None
        assert pre["qc"]["source_photo_audit"] == "skipped_identity_disabled"
        assert set(pre["qc"]["replaced_panels"]) == {"front", "face"}


def test_domain_mismatch_warnings_never_truncate_mid_word_and_keep_opt_in_guidance() -> None:
    """Long model style_summary falls back cleanly <= 300 chars and retains opt-in guidance."""
    long_summary = (
        "glossy non-photographic stylized 3D animated character sculpt with exaggerated iris "
        "proportions, cel-like rim highlights, painterly subsurface shading, smooth matte clay "
        "textures, simplified hand-painted garment folds, and illustrative studio key lighting"
    )
    suffix = getattr(mvd_reference, "_RESTYLE_RECOMMENDATION_SUFFIX", "")
    long_check = mvd_reference.UploadStyleDomainCheckResult(
        uploaded_medium="stylized",
        confidence=0.95,
        style_summary=long_summary,
        target_is_realistic=True,
        mismatch_detected=True,
        recommendation="restyle_all_angles",
        recommended_preserve_uploaded_angles=False,
        warning=(
            f"Uploaded character portrait appears stylized/non-photographic ({long_summary}), "
            f"while this project targets a realistic live-action visual style. {suffix}"
        ),
    )
    preserve, warnings = service._resolve_preserve_uploaded_angles(
        requested=None,
        clean_state=None,
        clean_wardrobe="",
        style_texts=["35mm live-action concert"],
        is_realistic_style=True,
        domain_check=long_check,
    )
    assert preserve is False
    sanitized = service._sanitize_turnaround_warnings(warnings)
    assert sanitized == warnings
    assert len(sanitized) == 2
    assert all(len(w) <= service._MAX_TURNAROUND_WARNING_CHARS for w in sanitized)
    assert all(w.endswith(".") for w in sanitized)
    assert sanitized[0] == (
        "Your uploaded character portrait looks stylized or non-photographic, "
        "which does not match this project's realistic live-action visual style."
    )
    assert (
        "Choose the option to keep uploaded photos as-is if the original look is intended."
        in (sanitized[1])
    )

    # Short style_summary strips mvdirector's long recommendation suffix cleanly without clipping.
    short_check = mvd_reference.UploadStyleDomainCheckResult(
        uploaded_medium="stylized",
        confidence=0.93,
        style_summary="stylized 3D CG render",
        target_is_realistic=True,
        mismatch_detected=True,
        recommendation="restyle_all_angles",
        recommended_preserve_uploaded_angles=False,
        warning=(
            "Uploaded character portrait appears stylized/non-photographic "
            "(stylized 3D CG render), while this project targets a realistic live-action "
            f"visual style. {suffix}"
        ),
    )
    _, short_warnings = service._resolve_preserve_uploaded_angles(
        requested=None,
        clean_state=None,
        clean_wardrobe="",
        style_texts=["35mm live-action concert"],
        is_realistic_style=True,
        domain_check=short_check,
    )
    assert service._sanitize_turnaround_warnings(short_warnings) == short_warnings
    assert all(len(w) <= service._MAX_TURNAROUND_WARNING_CHARS for w in short_warnings)
    assert short_warnings[0].endswith("realistic live-action visual style.")


def test_preplan_rerun_without_qc_clears_previous_sheet_stale_failure_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fresh unaudited pre-plan pasted sheet must never inherit prior sheet's stale QC failure."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)

    def _fake_seed(
        project: Any, _manifest: Manifest, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(project.reference_dir / "unaudited_preplan.png", size=(1024, 1024))
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Preplan Stale QC Reset",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        proj = service.open_project(pid)
        prev_sheet = _write_grid_png(proj.reference_dir / "preplan" / "lead" / "base_sheet.png")
        prev_canonical = prev_sheet.with_name(f"{prev_sheet.name}.qc.json")
        prev_legacy = prev_sheet.with_suffix(".qc.json")
        stale_payload = json.dumps(
            {"passed": False, "score": 0.2, "reason": "PREVIOUS SHEET failed identity"}
        )
        prev_canonical.write_text(stale_payload, encoding="utf-8")
        prev_legacy.write_text(stale_payload, encoding="utf-8")

        res = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("real.png", _png_bytes((256, 256), (40, 210, 80)), "image/png"))],
        )
        assert res.status_code == 200, res.text
        pre = res.json()["preplan_turnarounds"]["lead:base"]
        assert pre["panel_sources"]["front"] == "original"
        assert pre["qc"] is None
        assert not prev_canonical.exists()
        assert not prev_legacy.exists()
        assert "PREVIOUS SHEET" not in res.text


def test_post_paste_skipped_audit_hides_internal_llm_error_urls_in_warnings_and_qc_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skipped post-paste audit must never leak internal LLMError URLs/IPs to warnings or QC."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    def _fake_seed(
        project: Any, _manifest: Manifest, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(project.reference_dir / "skip_err_cand.png", size=(1024, 1024))
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

    secret_err = "Could not reach http://10.1.2.3:11434/api/chat: connection refused"
    judge = _FakeVisionJudge(
        medium_by_photo=_make_medium_from_top_pixel,
        post_comp_error=LLMError(secret_err),
    )
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Internal URL Sanitization",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        res = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("real.png", _png_bytes((256, 256), (40, 210, 80)), "image/png"))],
        )
        assert res.status_code == 200, res.text
        pre = res.json()["preplan_turnarounds"]["lead:base"]
        assert pre["qc"]["passed"] is False
        assert pre["qc"]["post_composition_audit"] == "skipped"
        assert pre["qc"]["post_composition_passed"] is None
        assert "the post-composition consistency check could not run" in pre["qc"]["reason"]
        assert any(
            "the post-composition consistency check could not run" in w for w in pre["warnings"]
        )
        for leak in ("10.1.2.3", "11434", "http://", "connection refused"):
            assert leak not in pre["qc"]["reason"]
            assert all(leak not in w for w in pre["warnings"])

        proj = service.open_project(pid)
        raw_sc = proj.path(pre["sheet"]).with_name(f"{Path(pre['sheet']).name}.qc.json")
        raw_text = raw_sc.read_text(encoding="utf-8")
        for leak in ("10.1.2.3", "11434", "http://", "connection refused"):
            assert leak not in raw_text
