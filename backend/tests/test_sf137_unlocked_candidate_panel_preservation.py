# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-137: preserve verbatim panels, post-paste QC, and sidecars on lock=False."""

from __future__ import annotations

import io
import json
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible, WardrobeState
from mvdirector.qc.vision import SourcePortraitMediumVerdict, VisionVerdict
from PIL import Image

from songfilm_api import band_photo, service
from songfilm_api.main import app

_RED = (240, 10, 10)
_BLUE = (10, 20, 240)


def _png_bytes(size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = _RED) -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", size, color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _write_solid_grid(
    path: Path, size: tuple[int, int] = (1024, 1024), color: tuple[int, int, int] = _BLUE
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.new("RGB", size, color) as img:
        img.save(path, format="PNG")
    return path


def _is_red(rgb: tuple[int, int, int]) -> bool:
    return rgb[0] > 180 and rgb[1] < 60 and rgb[2] < 60


def _is_blue(rgb: tuple[int, int, int]) -> bool:
    return rgb[2] > 180 and rgb[0] < 60 and rgb[1] < 60


def _quadrant_center_rgb(sheet_path: Path, col: int, row: int) -> tuple[int, int, int]:
    with Image.open(sheet_path) as raw:
        img = raw.convert("RGB")
        w, h = img.size
        px = img.getpixel((int((col + 0.5) * w / 2), int((row + 0.5) * h / 2)))
    assert isinstance(px, tuple)
    return (int(px[0]), int(px[1]), int(px[2]))


def _center_rgb(panel_path: Path) -> tuple[int, int, int]:
    with Image.open(panel_path) as raw:
        img = raw.convert("RGB")
        w, h = img.size
        px = img.getpixel((w // 2, h // 2))
    assert isinstance(px, tuple)
    return (int(px[0]), int(px[1]), int(px[2]))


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
    """Generic VisionJudge stub tracking sheet, medium, and post-composition calls."""

    def __init__(
        self,
        *,
        medium: str = "photorealistic",
        post_comp_verdict: VisionVerdict | None = None,
    ) -> None:
        self._medium = medium
        self._post_comp_verdict = post_comp_verdict or VisionVerdict(
            spec_match=0.92,
            artifact_free=0.93,
            character_match=0.91,
            issues=[],
            fix="",
        )
        self.medium_calls = 0
        self.sheet_calls = 0
        self.post_comp_calls = 0
        self.post_comp_panels: list[tuple[str, ...]] = []

    def classify_source_portrait_medium(self, _photos: list[Path]) -> SourcePortraitMediumVerdict:
        self.medium_calls += 1
        return SourcePortraitMediumVerdict(
            medium="stylized" if self._medium == "stylized" else "photorealistic",
            confidence=0.95,
            style_summary=(
                "stylized graphic illustration"
                if self._medium == "stylized"
                else "natural camera portrait"
            ),
            reason="Generic medium classification.",
        )

    def judge_reference_sheet(self, *_args: Any, **_kwargs: Any) -> VisionVerdict:
        self.sheet_calls += 1
        return VisionVerdict(
            spec_match=0.93,
            artifact_free=0.92,
            character_match=0.91,
            issues=[],
            fix="",
        )

    def audit_post_composition_sheet(
        self,
        _sheet_path: Path,
        _character: Character,
        _manifest: Manifest,
        replaced_panels: tuple[str, ...],
        **_kwargs: Any,
    ) -> VisionVerdict:
        self.post_comp_calls += 1
        self.post_comp_panels.append(tuple(replaced_panels))
        return self._post_comp_verdict


def _seed_planned_manifest(
    project: Any,
    *,
    style: str = "35mm live-action concert film",
    is_realistic_style: bool = True,
) -> None:
    lead = Character(
        name="Lead",
        appearance="Performer in stage jacket",
        wardrobe=[
            WardrobeState(id="base", description="stage jacket"),
            WardrobeState(id="encore", description="velvet suit"),
        ],
    )
    project.save_manifest(
        Manifest(
            title="Turnaround Preservation",
            duration=24.0,
            fps=24,
            character=lead,
            characters={"lead": lead},
            visual_bible=VisualBible(style=style, is_realistic_style=is_realistic_style),
        )
    )


def test_postplan_unlocked_candidate_preserves_pixels_qc_and_panel_sources_through_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-plan lock=False preserves RED upload, SF-135 QC, and panel_sources through lock."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    cand_seq = {"n": 0}

    def _fake_api_seed(
        project: Any, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        cand_seq["n"] += 1
        layout = kwargs.get("layout") or "grid"
        cand = _write_solid_grid(
            project.reference_dir / f"lead_base_seed_cand_{cand_seq['n']:02d}.png",
            size=(1024, 1024),
            color=_BLUE,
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

    pushed_rels: list[str] = []
    orig_push_paths = service._push_storage_paths

    def _record_push(project: Any, paths: Any) -> None:
        for p in paths:
            pushed_rels.append(project.rel(p))
        orig_push_paths(project, paths)

    monkeypatch.setattr(service, "_push_storage_paths", _record_push)

    with TestClient(app) as tc:
        # 1) Realistic Auto + vision_identity=True: preserves RED pixels in front/face, runs
        #    SF-135 post-paste QC, populates reference_panel_sources, and survives lock!
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Postplan Unlocked Realistic",
                "demo_mode": False,
                "music_style": "35mm live-action concert film",
                "is_realistic_style": True,
            },
        ).json()["id"]
        proj = service.open_project(pid)
        assert proj.config.reference.layout == "row"  # default project layout
        _seed_planned_manifest(proj)

        judge_on = _FakeVisionJudge(medium="photorealistic")
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_on)
        pushed_rels.clear()

        r_auto = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), _RED), "image/png"))],
        )
        assert r_auto.status_code == 200, r_auto.text
        cand1_rel = "assets/reference/lead_base_seed_cand_01.png"
        cand1_path = proj.path(cand1_rel)
        assert _is_red(_quadrant_center_rgb(cand1_path, 0, 0))  # front
        assert _is_blue(_quadrant_center_rgb(cand1_path, 1, 0))  # profile
        assert _is_blue(_quadrant_center_rgb(cand1_path, 0, 1))  # three_quarter
        assert _is_red(_quadrant_center_rgb(cand1_path, 1, 1))  # derived face

        expected_sources = {
            "front": "original",
            "face": "original",
            "profile": "ai_generated",
            "three_quarter": "ai_generated",
        }
        body_auto = r_auto.json()
        assert body_auto["reference_panel_sources"][cand1_rel] == expected_sources
        assert tc.get(f"/api/projects/{pid}").json()["reference_panel_sources"][cand1_rel] == (
            expected_sources
        )
        assert judge_on.sheet_calls == 1
        assert judge_on.post_comp_calls == 1
        qc_cand1 = body_auto["turnaround_qc"][cand1_rel]
        assert qc_cand1["passed"] is True
        assert qc_cand1["panels_replaced_post_audit"] is True
        assert qc_cand1["post_composition_audit"] == "passed"
        assert qc_cand1["post_composition_passed"] is True
        assert set(qc_cand1["replaced_panels"]) == {"front", "face"}
        assert cand1_rel in pushed_rels
        assert proj.rel(service._panel_sources_sidecar_path(cand1_path)) in pushed_rels
        assert f"{cand1_rel}.qc.json" in pushed_rels
        assert f"{cand1_rel}.layout.json" in pushed_rels

        # Locking cand1 promotes RED pixels, panel_sources, layout, and post-paste QC!
        r_lock1 = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand1_rel, "character": "lead", "state": "base"},
        )
        assert r_lock1.status_code == 200, r_lock1.text
        locked_ref = proj.load_manifest().characters["lead"].references["base"]
        assert locked_ref.sheet is not None
        assert locked_ref.layout == "grid"
        assert _is_red(_center_rgb(proj.path(locked_ref.panels["front"])))
        assert _is_red(_center_rgb(proj.path(locked_ref.panels["face"])))
        assert _is_blue(_center_rgb(proj.path(locked_ref.panels["profile"])))
        assert _is_blue(_center_rgb(proj.path(locked_ref.panels["three_quarter"])))
        body_lock1 = r_lock1.json()
        assert body_lock1["reference_panel_sources"][locked_ref.sheet] == expected_sources
        qc_lock1 = body_lock1["turnaround_qc"][locked_ref.sheet]
        assert qc_lock1["passed"] is True
        assert qc_lock1["panels_replaced_post_audit"] is True
        assert qc_lock1["post_composition_audit"] == "passed"
        assert qc_lock1["post_composition_passed"] is True

        # 2) SF-53 compliance: vision_identity=False -> preserves RED pixels, ZERO post-paste
        #    Vision calls, marks unverified (passed=False), and survives lock!
        upd = tc.patch(f"/api/projects/{pid}/settings", json={"vision_identity": False})
        assert upd.status_code == 200, upd.text
        judge_off = _FakeVisionJudge(medium="photorealistic")
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_off)

        r_off = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
                "preserve_uploaded_angles": "true",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), _RED), "image/png"))],
        )
        assert r_off.status_code == 200, r_off.text
        cand2_rel = "assets/reference/lead_base_seed_cand_02.png"
        assert _is_red(_quadrant_center_rgb(proj.path(cand2_rel), 0, 0))
        assert judge_off.sheet_calls == 1
        assert judge_off.post_comp_calls == 0
        qc_cand2 = r_off.json()["turnaround_qc"][cand2_rel]
        assert qc_cand2["passed"] is False
        assert qc_cand2["score"] == 0.0
        assert qc_cand2["panels_replaced_post_audit"] is True
        assert qc_cand2["post_composition_audit"] == "unverified"
        assert qc_cand2["post_composition_passed"] is None
        assert qc_cand2["source_photo_audit"] == "skipped_identity_disabled"
        assert r_off.json()["reference_panel_sources"][cand2_rel] == expected_sources
        assert r_off.json()["reference_turnaround_warnings"][cand2_rel]

        r_lock2 = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand2_rel, "character": "lead", "state": "base"},
        )
        assert r_lock2.status_code == 200, r_lock2.text
        locked_sheet2 = proj.load_manifest().characters["lead"].references["base"].sheet
        assert locked_sheet2 is not None
        qc_lock2 = r_lock2.json()["turnaround_qc"][locked_sheet2]
        assert qc_lock2["passed"] is False
        assert qc_lock2["post_composition_audit"] == "unverified"
        assert r_lock2.json()["reference_panel_sources"][locked_sheet2] == expected_sources
        assert r_lock2.json()["reference_turnaround_warnings"][locked_sheet2]

        # 3) Explicit restyle (preserve_uploaded_angles=false): keeps BLUE AI pixels untouched,
        #    0 post-paste calls, marks all panels ai_generated!
        judge_restyle = _FakeVisionJudge(medium="photorealistic")
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_restyle)
        r_restyle = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
                "preserve_uploaded_angles": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), _RED), "image/png"))],
        )
        assert r_restyle.status_code == 200, r_restyle.text
        cand3_rel = "assets/reference/lead_base_seed_cand_03.png"
        cand3_path = proj.path(cand3_rel)
        for col, row in ((0, 0), (1, 0), (0, 1), (1, 1)):
            assert _is_blue(_quadrant_center_rgb(cand3_path, col, row))
        assert judge_restyle.post_comp_calls == 0
        assert r_restyle.json()["reference_panel_sources"][cand3_rel] == {
            "front": "ai_generated",
            "profile": "ai_generated",
            "three_quarter": "ai_generated",
            "face": "ai_generated",
        }

        # 4) Stylized Auto (is_realistic_style=False): keeps BLUE AI pixels, records all
        #    ai_generated panel_sources + restyle warnings, and preserves both on lock!
        pid_stylized = tc.post(
            "/api/projects",
            json={
                "title": "Postplan Unlocked Stylized",
                "demo_mode": False,
                "music_style": "Cel-shaded graphic novel animation",
                "is_realistic_style": False,
            },
        ).json()["id"]
        proj_s = service.open_project(pid_stylized)
        _seed_planned_manifest(
            proj_s, style="Cel-shaded graphic novel animation", is_realistic_style=False
        )
        r_sty = tc.post(
            f"/api/projects/{pid_stylized}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), _RED), "image/png"))],
        )
        assert r_sty.status_code == 200, r_sty.text
        cand4_rel = "assets/reference/lead_base_seed_cand_04.png"
        for col, row in ((0, 0), (1, 0), (0, 1), (1, 1)):
            assert _is_blue(_quadrant_center_rgb(proj_s.path(cand4_rel), col, row))
        assert r_sty.json()["reference_panel_sources"][cand4_rel] == {
            "front": "ai_generated",
            "profile": "ai_generated",
            "three_quarter": "ai_generated",
            "face": "ai_generated",
        }
        assert r_sty.json()["reference_turnaround_warnings"][cand4_rel]


def test_preplan_unlocked_candidate_preserves_pixels_outside_locks_and_respects_vision_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-plan synthesize-turnaround(lock=False) preserves pixels, QC, and sidecars safely."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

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

    cand_seq = {"n": 0}

    def _fake_seed(
        project: Any, _manifest: Manifest, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        cand_seq["n"] += 1
        layout = kwargs.get("layout") or "grid"
        cand = _write_solid_grid(
            project.reference_dir / f"preplan_unlocked_{cand_seq['n']:02d}.png",
            size=(1024, 1024),
            color=_BLUE,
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
            probe = service.open_local_project(_sheet_path.parents[2])
            with probe.run_lock():
                observed["run_lock_reacquired"] = True
            return super().audit_post_composition_sheet(
                _sheet_path, _character, _manifest, replaced_panels, **_kwargs
            )

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Preplan Unlocked Preservation",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        proj = service.open_project(pid)

        # 1) vision_identity=True + lock=False: preserves RED front/face, runs post-paste audit
        #    strictly outside GPU lease & run_lock, populates reference_panel_sources!
        judge_on = _LockInspectingJudge(medium="photorealistic")
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_on)
        r1 = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "character": "lead",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), _RED), "image/png"))],
        )
        assert r1.status_code == 200, r1.text
        cand1_rel = "assets/reference/preplan_unlocked_01.png"
        assert _is_red(_quadrant_center_rgb(proj.path(cand1_rel), 0, 0))
        assert _is_blue(_quadrant_center_rgb(proj.path(cand1_rel), 1, 0))
        assert _is_blue(_quadrant_center_rgb(proj.path(cand1_rel), 0, 1))
        assert _is_red(_quadrant_center_rgb(proj.path(cand1_rel), 1, 1))
        assert observed == {"gpu_lease_held": False, "run_lock_reacquired": True}
        assert judge_on.post_comp_calls == 1
        assert r1.json()["reference_panel_sources"][cand1_rel]["front"] == "original"
        assert r1.json()["reference_panel_sources"][cand1_rel]["face"] == "original"
        assert r1.json()["turnaround_qc"][cand1_rel]["post_composition_audit"] == "passed"
        assert tc.get(f"/api/projects/{pid}").json()["reference_panel_sources"][cand1_rel][
            "front"
        ] == ("original")

        # 2) vision_identity=False + lock=False: 0 post-paste vision calls, unverified badge!
        upd_vi = tc.patch(f"/api/projects/{pid}/settings", json={"vision_identity": False})
        assert upd_vi.status_code == 200, upd_vi.text
        judge_off = _FakeVisionJudge(medium="photorealistic")
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_off)
        r2 = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "character": "lead",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), _RED), "image/png"))],
        )
        assert r2.status_code == 200, r2.text
        cand2_rel = "assets/reference/preplan_unlocked_02.png"
        assert _is_red(_quadrant_center_rgb(proj.path(cand2_rel), 0, 0))
        assert judge_off.sheet_calls == 1
        assert judge_off.post_comp_calls == 0
        assert r2.json()["turnaround_qc"][cand2_rel]["passed"] is False
        assert r2.json()["turnaround_qc"][cand2_rel]["post_composition_audit"] == "unverified"

        # 3) No Vision judge (judge=None) + lock=False: still preserves RED pixels & panel_sources!
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)
        r3 = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "character": "lead",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), _RED), "image/png"))],
        )
        assert r3.status_code == 200, r3.text
        cand3_rel = "assets/reference/preplan_unlocked_03.png"
        assert _is_red(_quadrant_center_rgb(proj.path(cand3_rel), 0, 0))
        assert r3.json()["reference_panel_sources"][cand3_rel]["front"] == "original"
        assert cand3_rel not in r3.json()["turnaround_qc"]


def test_unlocked_grid_with_include_back_preserves_exact_panel_names_without_corrupting_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """grid + include_back=True preserves exact panel_names and never overwrites back with face."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    panel_names_per_call: list[list[str]] = [
        ["front", "three_quarter", "profile", "back"],
        list(mvd_reference.SEED_GRID_PANEL_NAMES),
    ]
    call_idx = {"n": 0}

    def _fake_api_seed(
        project: Any, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        idx = call_idx["n"]
        call_idx["n"] += 1
        layout = kwargs.get("layout") or "grid"
        cand = _write_solid_grid(
            project.reference_dir / f"lead_back_cand_{idx + 1:02d}.png",
            size=(1536, 1536),
            color=_BLUE,
        )
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout, "panel_names": panel_names_per_call[idx]}),
            encoding="utf-8",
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
                "title": "Grid Include Back",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        proj = service.open_project(pid)
        _seed_planned_manifest(proj)

        # 1) panel_names=["front", "three_quarter", "profile", "back"] (no "face"):
        #    MUST preserve RED only in front (0,0) and keep BLUE in back (1,1) without adding face!
        r_back = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "true",
                "lock": "false",
                "preserve_uploaded_angles": "true",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), _RED), "image/png"))],
        )
        assert r_back.status_code == 200, r_back.text
        cand1_rel = "assets/reference/lead_back_cand_01.png"
        cand1 = proj.path(cand1_rel)
        assert _is_red(_quadrant_center_rgb(cand1, 0, 0))  # front
        assert _is_blue(_quadrant_center_rgb(cand1, 1, 0))  # three_quarter
        assert _is_blue(_quadrant_center_rgb(cand1, 0, 1))  # profile
        assert _is_blue(_quadrant_center_rgb(cand1, 1, 1))  # back (NOT overwritten with face!)
        layout_meta = json.loads(
            mvd_reference.sheet_metadata_sidecar_path(cand1).read_text(encoding="utf-8")
        )
        assert layout_meta == {
            "layout": "grid",
            "panel_names": ["front", "three_quarter", "profile", "back"],
        }
        expected_back_sources = {
            "front": "original",
            "three_quarter": "ai_generated",
            "profile": "ai_generated",
            "back": "ai_generated",
        }
        assert r_back.json()["reference_panel_sources"][cand1_rel] == expected_back_sources

        # Locking cand1 slices exact 4 panels without corrupting "back" into "face"!
        r_lock = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand1_rel, "character": "lead", "state": "base"},
        )
        assert r_lock.status_code == 200, r_lock.text
        locked = proj.load_manifest().characters["lead"].references["base"]
        assert locked.sheet is not None
        assert set(locked.panels) == {"front", "three_quarter", "profile", "back"}
        assert "face" not in locked.panels
        assert _is_red(_center_rgb(proj.path(locked.panels["front"])))
        assert _is_blue(_center_rgb(proj.path(locked.panels["back"])))
        assert r_lock.json()["reference_panel_sources"][locked.sheet] == expected_back_sources

        # 2) SEED_GRID_PANEL_NAMES ("front", "profile", "back", "face") with 2 uploads (front +
        #    three_quarter): stays 1:1 2x2 grid (never balloons to 5-panel 3x2!) and locks cleanly!
        r_seed_grid = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "encore",
                "mode": "generate",
                "layout": "grid",
                "include_back": "true",
                "lock": "false",
                "preserve_uploaded_angles": "true",
                "angles": ["front", "three_quarter"],
            },
            files=[
                ("files", ("front.png", _png_bytes((256, 256), _RED), "image/png")),
                ("files", ("tq.png", _png_bytes((256, 256), (20, 220, 40)), "image/png")),
            ],
        )
        assert r_seed_grid.status_code == 200, r_seed_grid.text
        cand2_rel = "assets/reference/lead_back_cand_02.png"
        cand2 = proj.path(cand2_rel)
        with Image.open(cand2) as im2:
            w2, h2 = im2.size
        assert w2 == h2  # strict 1:1 2x2 grid preserved
        assert _is_red(_quadrant_center_rgb(cand2, 0, 0))  # front
        assert _is_blue(_quadrant_center_rgb(cand2, 1, 0))  # profile
        assert _is_blue(_quadrant_center_rgb(cand2, 0, 1))  # back
        assert _is_red(_quadrant_center_rgb(cand2, 1, 1))  # derived face
        r_lock2 = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand2_rel, "character": "lead", "state": "encore"},
        )
        assert r_lock2.status_code == 200, r_lock2.text
        locked2 = proj.load_manifest().characters["lead"].references["encore"]
        assert locked2.layout == "grid"
        assert set(locked2.panels) == set(mvd_reference.SEED_GRID_PANEL_NAMES)
        assert _is_blue(_center_rgb(proj.path(locked2.panels["back"])))
