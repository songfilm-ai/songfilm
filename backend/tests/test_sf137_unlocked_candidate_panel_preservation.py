# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-137: full-res verbatim panels, post-paste QC, and sidecars on lock=False."""

from __future__ import annotations

import hashlib
import io
import json
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible, WardrobeState
from mvdirector.qc.vision import SourcePortraitMediumVerdict, VisionVerdict
from PIL import Image

from songfilm_api import band_photo, service
from songfilm_api.main import app

_BLUE = (10, 20, 240)


def _textured_portrait_pil(size: tuple[int, int] = (768, 1024)) -> Image.Image:
    """Create a deterministic non-square textured portrait where any resize/crop alters its hash."""
    w, h = size
    xs = np.linspace(0, 1, w, dtype=np.float32)[None, :]
    ys = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    r = np.clip(195.0 + 50.0 * xs + 10.0 * ((np.arange(h)[:, None] // 16) % 2), 0, 255)
    g = np.clip(15.0 + 35.0 * ys + 8.0 * ((np.arange(w)[None, :] // 24) % 2), 0, 255)
    b = np.clip(15.0 + 30.0 * (1.0 - xs) * ys, 0, 255)
    arr = np.stack([r, g, b], axis=-1).astype(np.uint8)
    # Deterministic high-contrast asymmetric corners so letterboxing or cropping is unmistakable.
    arr[0:24, 0:24] = (255, 250, 10)
    arr[h - 24 : h, w - 24 : w] = (10, 250, 120)
    return Image.fromarray(arr, mode="RGB")


def _textured_portrait_bytes(size: tuple[int, int] = (768, 1024)) -> bytes:
    buf = io.BytesIO()
    with _textured_portrait_pil(size) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _rgb_sha256_bytes(png_bytes: bytes) -> str:
    with Image.open(io.BytesIO(png_bytes)) as raw:
        return hashlib.sha256(raw.convert("RGB").tobytes()).hexdigest()


def _rgb_sha256_path(path: Path) -> str:
    with Image.open(path) as raw:
        return hashlib.sha256(raw.convert("RGB").tobytes()).hexdigest()


def _image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as raw:
        return raw.size


def _write_solid_grid(
    path: Path, size: tuple[int, int] = (1536, 1536), color: tuple[int, int, int] = _BLUE
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.new("RGB", size, color) as img:
        img.save(path, format="PNG")
    return path


def _is_warm_red(rgb: tuple[int, int, int]) -> bool:
    return rgb[0] > 180 and rgb[1] < 80 and rgb[2] < 80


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


def test_postplan_unlocked_candidate_matches_lock_true_full_res_hash_and_qc_through_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """lock=false -> /references/lock preserves exact 768x1024 RGB SHA-256 & full-res face."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    portrait_bytes = _textured_portrait_bytes((768, 1024))
    upload_rgb_hash = _rgb_sha256_bytes(portrait_bytes)

    cand_seq = {"n": 0}

    def _fake_api_seed(
        project: Any, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        cand_seq["n"] += 1
        layout = kwargs.get("layout") or "grid"
        cand = _write_solid_grid(
            project.reference_dir / f"lead_base_seed_cand_{cand_seq['n']:02d}.png",
            size=(1536, 1536),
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
    deleted_rels: list[str] = []
    orig_push_paths = service._push_storage_paths
    orig_delete_rel = service._delete_remote_storage_rel

    def _record_push(project: Any, paths: Any) -> None:
        for p in paths:
            pushed_rels.append(project.rel(p))
        orig_push_paths(project, paths)

    def _record_delete(project: Any, rel_path: str) -> None:
        deleted_rels.append(rel_path)
        orig_delete_rel(project, rel_path)

    monkeypatch.setattr(service, "_push_storage_paths", _record_push)
    monkeypatch.setattr(service, "_delete_remote_storage_rel", _record_delete)

    with TestClient(app) as tc:
        # Baseline: lock=true produces full-resolution 768x1024 front & full-res derived face.
        pid_base = tc.post(
            "/api/projects",
            json={
                "title": "Lock True Baseline",
                "demo_mode": False,
                "music_style": "35mm live-action concert film",
                "is_realistic_style": True,
            },
        ).json()["id"]
        proj_base = service.open_project(pid_base)
        _seed_planned_manifest(proj_base)
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: _FakeVisionJudge())
        r_true = tc.post(
            f"/api/projects/{pid_base}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "true",
            },
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r_true.status_code == 200, r_true.text
        ref_true = proj_base.load_manifest().characters["lead"].references["base"]
        lock_true_front_path = proj_base.path(ref_true.panels["front"])
        lock_true_face_path = proj_base.path(ref_true.panels["face"])
        assert _image_size(lock_true_front_path) == (768, 1024)
        assert _rgb_sha256_path(lock_true_front_path) == upload_rgb_hash
        lock_true_face_size = _image_size(lock_true_face_path)
        lock_true_face_hash = _rgb_sha256_path(lock_true_face_path)

        # 1) lock=false + Auto + vision_identity=True -> lock matches lock=true byte-for-byte!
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
        assert proj.config.reference.layout == "row"
        _seed_planned_manifest(proj)

        judge_on = _FakeVisionJudge(medium="photorealistic")
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: judge_on)
        pushed_rels.clear()
        deleted_rels.clear()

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
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r_auto.status_code == 200, r_auto.text
        cand1_rel = "assets/reference/lead_base_seed_cand_02.png"
        cand1_path = proj.path(cand1_rel)
        cand1_orig_dir = cand1_path.parent / f"{cand1_path.stem}.originals"
        assert _is_warm_red(_quadrant_center_rgb(cand1_path, 0, 0))  # front preview
        assert _is_blue(_quadrant_center_rgb(cand1_path, 1, 0))  # profile
        assert _is_blue(_quadrant_center_rgb(cand1_path, 0, 1))  # three_quarter
        assert _is_warm_red(_quadrant_center_rgb(cand1_path, 1, 1))  # derived face preview
        assert (cand1_orig_dir / "front.png").is_file()
        assert (cand1_orig_dir / "face.png").is_file()
        assert _image_size(cand1_orig_dir / "front.png") == (768, 1024)
        assert _rgb_sha256_path(cand1_orig_dir / "front.png") == upload_rgb_hash
        assert _rgb_sha256_path(cand1_orig_dir / "face.png") == lock_true_face_hash

        expected_sources = {
            "front": "original",
            "face": "original",
            "profile": "ai_generated",
            "three_quarter": "ai_generated",
        }
        body_auto = r_auto.json()
        # *.originals/ files MUST NEVER leak into reference_candidates!
        assert all(".originals" not in c for c in body_auto["reference_candidates"])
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
        assert proj.rel(cand1_orig_dir / "front.png") in pushed_rels
        assert proj.rel(cand1_orig_dir / "face.png") in pushed_rels
        assert proj.rel(service._panel_sources_sidecar_path(cand1_path)) in pushed_rels
        assert f"{cand1_rel}.qc.json" in pushed_rels
        assert f"{cand1_rel}.layout.json" in pushed_rels

        # Locking cand1 promotes FULL-RESOLUTION 768x1024 front & full-res face AND cleans up!
        r_lock1 = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand1_rel, "character": "lead", "state": "base"},
        )
        assert r_lock1.status_code == 200, r_lock1.text
        locked_ref = proj.load_manifest().characters["lead"].references["base"]
        assert locked_ref.sheet is not None
        assert locked_ref.layout == "grid"
        locked_front = proj.path(locked_ref.panels["front"])
        locked_face = proj.path(locked_ref.panels["face"])
        assert _image_size(locked_front) == (768, 1024)
        assert _rgb_sha256_path(locked_front) == upload_rgb_hash
        assert _image_size(locked_face) == lock_true_face_size
        assert _rgb_sha256_path(locked_face) == lock_true_face_hash
        assert _is_blue(_center_rgb(proj.path(locked_ref.panels["profile"])))
        assert _is_blue(_center_rgb(proj.path(locked_ref.panels["three_quarter"])))
        # Originals stay while the candidate is lockable (re-lock stays verbatim).
        assert (cand1_orig_dir / "front.png").is_file()
        assert proj.rel(cand1_orig_dir / "front.png") not in deleted_rels
        assert proj.rel(cand1_orig_dir / "face.png") not in deleted_rels
        body_lock1 = r_lock1.json()
        assert body_lock1["reference_panel_sources"][locked_ref.sheet] == expected_sources
        qc_lock1 = body_lock1["turnaround_qc"][locked_ref.sheet]
        assert qc_lock1["passed"] is True
        assert qc_lock1["panels_replaced_post_audit"] is True
        assert qc_lock1["post_composition_audit"] == "passed"
        assert qc_lock1["post_composition_passed"] is True

        # 2) SF-53 compliance: vision_identity=False -> 0 post-paste Vision calls, unverified QC,
        #    AND locked front/face still match full-res 768x1024 RGB SHA-256!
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
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r_off.status_code == 200, r_off.text
        cand2_rel = "assets/reference/lead_base_seed_cand_03.png"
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
        locked_ref2 = proj.load_manifest().characters["lead"].references["base"]
        assert locked_ref2.sheet is not None
        assert _image_size(proj.path(locked_ref2.panels["front"])) == (768, 1024)
        assert _rgb_sha256_path(proj.path(locked_ref2.panels["front"])) == upload_rgb_hash
        assert _rgb_sha256_path(proj.path(locked_ref2.panels["face"])) == lock_true_face_hash
        # Originals stay while the candidate is lockable (re-lock stays verbatim).
        assert (proj.reference_dir / "lead_base_seed_cand_03.originals" / "front.png").is_file()
        qc_lock2 = r_lock2.json()["turnaround_qc"][locked_ref2.sheet]
        assert qc_lock2["passed"] is False
        assert qc_lock2["post_composition_audit"] == "unverified"
        assert r_lock2.json()["reference_panel_sources"][locked_ref2.sheet] == expected_sources
        assert r_lock2.json()["reference_turnaround_warnings"][locked_ref2.sheet]

        # 3) Explicit restyle (preserve_uploaded_angles=false): keeps BLUE AI pixels untouched,
        #    creates NO *.originals/ dir, marks all panels ai_generated!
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
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r_restyle.status_code == 200, r_restyle.text
        cand3_rel = "assets/reference/lead_base_seed_cand_04.png"
        cand3_path = proj.path(cand3_rel)
        for col, row in ((0, 0), (1, 0), (0, 1), (1, 1)):
            assert _is_blue(_quadrant_center_rgb(cand3_path, col, row))
        assert not (proj.reference_dir / "lead_base_seed_cand_04.originals").exists()
        assert judge_restyle.post_comp_calls == 0
        assert r_restyle.json()["reference_panel_sources"][cand3_rel] == {
            "front": "ai_generated",
            "profile": "ai_generated",
            "three_quarter": "ai_generated",
            "face": "ai_generated",
        }

        # 4) Stylized Auto (is_realistic_style=False): keeps BLUE AI pixels, no *.originals/,
        #    records all ai_generated panel_sources + restyle warnings!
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
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r_sty.status_code == 200, r_sty.text
        cand4_rel = "assets/reference/lead_base_seed_cand_05.png"
        for col, row in ((0, 0), (1, 0), (0, 1), (1, 1)):
            assert _is_blue(_quadrant_center_rgb(proj_s.path(cand4_rel), col, row))
        assert not (proj_s.reference_dir / "lead_base_seed_cand_05.originals").exists()
        assert r_sty.json()["reference_panel_sources"][cand4_rel] == {
            "front": "ai_generated",
            "profile": "ai_generated",
            "three_quarter": "ai_generated",
            "face": "ai_generated",
        }
        assert r_sty.json()["reference_turnaround_warnings"][cand4_rel]


def test_preplan_unlocked_candidate_preserves_full_res_originals_outside_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-plan synthesize-turnaround(lock=False) saves full-res originals & respects SF-53."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    portrait_bytes = _textured_portrait_bytes((768, 1024))
    upload_rgb_hash = _rgb_sha256_bytes(portrait_bytes)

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
            size=(1536, 1536),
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

        # 1) vision_identity=True + lock=False: saves exact 768x1024 front & full-res face,
        #    runs post-paste audit strictly outside GPU lease & run_lock!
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
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r1.status_code == 200, r1.text
        cand1_rel = "assets/reference/preplan_unlocked_01.png"
        cand1_orig_dir = proj.reference_dir / "preplan_unlocked_01.originals"
        assert _image_size(cand1_orig_dir / "front.png") == (768, 1024)
        assert _rgb_sha256_path(cand1_orig_dir / "front.png") == upload_rgb_hash
        assert (cand1_orig_dir / "face.png").is_file()
        assert observed == {"gpu_lease_held": False, "run_lock_reacquired": True}
        assert judge_on.post_comp_calls == 1
        assert all(".originals" not in c for c in r1.json()["reference_candidates"])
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
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r2.status_code == 200, r2.text
        cand2_rel = "assets/reference/preplan_unlocked_02.png"
        assert _rgb_sha256_path(
            proj.reference_dir / "preplan_unlocked_02.originals" / "front.png"
        ) == (upload_rgb_hash)
        assert judge_off.sheet_calls == 1
        assert judge_off.post_comp_calls == 0
        assert r2.json()["turnaround_qc"][cand2_rel]["passed"] is False
        assert r2.json()["turnaround_qc"][cand2_rel]["post_composition_audit"] == "unverified"

        # 3) No Vision judge (judge=None) + lock=False: still preserves full-res originals & locks!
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
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r3.status_code == 200, r3.text
        cand3_rel = "assets/reference/preplan_unlocked_03.png"
        assert r3.json()["reference_panel_sources"][cand3_rel]["front"] == "original"
        assert cand3_rel not in r3.json()["turnaround_qc"]

        # After planning, locking preplan_unlocked_03 promotes the exact 768x1024 upload!
        _seed_planned_manifest(proj)
        r_lock3 = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand3_rel, "character": "lead", "state": "base"},
        )
        assert r_lock3.status_code == 200, r_lock3.text
        locked3 = proj.load_manifest().characters["lead"].references["base"]
        assert _image_size(proj.path(locked3.panels["front"])) == (768, 1024)
        assert _rgb_sha256_path(proj.path(locked3.panels["front"])) == upload_rgb_hash
        # Originals stay while the candidate is lockable (re-lock stays verbatim).
        assert (proj.reference_dir / "preplan_unlocked_03.originals" / "front.png").is_file()


def test_unlocked_grid_with_include_back_preserves_exact_panel_names_and_full_res_front(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """grid + include_back=True preserves exact panel_names & 768x1024 front cleanly."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    portrait_bytes = _textured_portrait_bytes((768, 1024))
    upload_rgb_hash = _rgb_sha256_bytes(portrait_bytes)
    with (
        _textured_portrait_pil((768, 1024)) as full_pil,
        band_photo.derive_face_closeup_panel(full_pil) as expected_face_pil,
    ):
        expected_face_hash = hashlib.sha256(expected_face_pil.convert("RGB").tobytes()).hexdigest()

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
        #    saves ONLY front.png in *.originals/, preserves exact 768x1024 on lock, keeps back!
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
            files=[("files", ("portrait.png", portrait_bytes, "image/png"))],
        )
        assert r_back.status_code == 200, r_back.text
        cand1_rel = "assets/reference/lead_back_cand_01.png"
        cand1 = proj.path(cand1_rel)
        cand1_orig_dir = proj.reference_dir / "lead_back_cand_01.originals"
        assert (cand1_orig_dir / "front.png").is_file()
        assert not (cand1_orig_dir / "face.png").exists()
        assert _is_warm_red(_quadrant_center_rgb(cand1, 0, 0))
        assert _is_blue(_quadrant_center_rgb(cand1, 1, 0))
        assert _is_blue(_quadrant_center_rgb(cand1, 0, 1))
        assert _is_blue(_quadrant_center_rgb(cand1, 1, 1))  # back intact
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

        r_lock = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand1_rel, "character": "lead", "state": "base"},
        )
        assert r_lock.status_code == 200, r_lock.text
        locked = proj.load_manifest().characters["lead"].references["base"]
        assert locked.sheet is not None
        assert set(locked.panels) == {"front", "three_quarter", "profile", "back"}
        assert "face" not in locked.panels
        assert _image_size(proj.path(locked.panels["front"])) == (768, 1024)
        assert _rgb_sha256_path(proj.path(locked.panels["front"])) == upload_rgb_hash
        assert _is_blue(_center_rgb(proj.path(locked.panels["back"])))
        assert (cand1_orig_dir / "front.png").is_file()
        assert r_lock.json()["reference_panel_sources"][locked.sheet] == expected_back_sources

        # 2) SEED_GRID_PANEL_NAMES ("front", "profile", "back", "face") with 2 uploads (front +
        #    three_quarter): stays 1:1 2x2 grid, promotes exact 768x1024 front & full-res face!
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
                ("files", ("portrait.png", portrait_bytes, "image/png")),
                ("files", ("tq.png", _textured_portrait_bytes((512, 512)), "image/png")),
            ],
        )
        assert r_seed_grid.status_code == 200, r_seed_grid.text
        cand2_rel = "assets/reference/lead_back_cand_02.png"
        cand2 = proj.path(cand2_rel)
        w2, h2 = _image_size(cand2)
        assert w2 == h2
        r_lock2 = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand2_rel, "character": "lead", "state": "encore"},
        )
        assert r_lock2.status_code == 200, r_lock2.text
        locked2 = proj.load_manifest().characters["lead"].references["encore"]
        assert locked2.layout == "grid"
        assert set(locked2.panels) == set(mvd_reference.SEED_GRID_PANEL_NAMES)
        assert _image_size(proj.path(locked2.panels["front"])) == (768, 1024)
        assert _rgb_sha256_path(proj.path(locked2.panels["front"])) == upload_rgb_hash
        assert _rgb_sha256_path(proj.path(locked2.panels["face"])) == expected_face_hash
        assert _is_blue(_center_rgb(proj.path(locked2.panels["back"])))
        # Originals stay while the candidate is lockable (re-lock stays verbatim).
        assert (proj.reference_dir / "lead_back_cand_02.originals" / "front.png").is_file()


def test_invalidate_stateless_promote_and_symlink_fail_closed_for_candidate_originals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tests invalidate_candidate_original_panel, stateless pull promotion, and symlink guards."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    portrait_bytes = _textured_portrait_bytes((768, 1024))
    upload_rgb_hash = _rgb_sha256_bytes(portrait_bytes)

    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Originals Helpers"}).json()["id"]
        proj = service.open_project(pid)
        cand = _write_solid_grid(proj.reference_dir / "lead_cand_01.png")
        orig_dir = proj.reference_dir / "lead_cand_01.originals"
        orig_dir.mkdir(parents=True, exist_ok=True)
        (orig_dir / "front.png").write_bytes(portrait_bytes)
        (orig_dir / "face.png").write_bytes(portrait_bytes)
        service._write_panel_sources_sidecar(
            proj,
            cand,
            {"front": "original", "face": "original", "profile": "ai_generated"},
            warnings=["Advisory warning."],
        )

        # 1) Fake remote storage recording pull_file, push_file, delete_object (stateless pod).
        remote_blobs: dict[str, bytes] = {
            proj.rel(orig_dir / "front.png"): portrait_bytes,
            proj.rel(orig_dir / "face.png"): portrait_bytes,
        }
        pulled: list[str] = []
        pushed: list[str] = []
        deleted: list[str] = []

        class _FakeRemoteStorage:
            def pull_file(self, rel: str) -> None:
                pulled.append(rel)
                if rel in remote_blobs:
                    dst = proj.path(rel)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(remote_blobs[rel])

            def push_file(self, rel: str) -> None:
                pushed.append(rel)
                src = proj.path(rel)
                if src.is_file():
                    remote_blobs[rel] = src.read_bytes()

            def delete_object(self, rel: str) -> None:
                deleted.append(rel)
                remote_blobs.pop(rel, None)

        proj.storage = _FakeRemoteStorage()  # type: ignore[assignment]

        # 2) invalidate_candidate_original_panel removes front.png locally & remotely, flips
        #    panel_sources["front"] -> "ai_generated", preserves face & warnings, and pushes!
        service.invalidate_candidate_original_panel(proj, cand, "front")
        assert not (orig_dir / "front.png").exists()
        assert (orig_dir / "face.png").is_file()
        assert proj.rel(orig_dir / "front.png") in deleted
        assert service._read_panel_sources_sidecar(proj, proj.rel(cand)) == {
            "front": "ai_generated",
            "face": "original",
            "profile": "ai_generated",
        }
        assert service._read_turnaround_warnings_sidecar(proj, proj.rel(cand)) == [
            "Advisory warning."
        ]
        assert proj.rel(service._panel_sources_sidecar_path(cand)) in pushed

        # Invalid panel name / path traversal rejected immediately.
        with pytest.raises(ValueError):
            service.invalidate_candidate_original_panel(proj, cand, "../escape")

        # 3) Stateless pod promote_candidate_original_panels pulls missing local face.png from
        #    remote storage, copies exact bytes onto dst, pushes dst, and cleans up remotely!
        (orig_dir / "face.png").unlink()
        orig_dir.rmdir()
        dst_face = proj.reference_dir / "lead_base" / "lead_base_face.png"
        dst_face.parent.mkdir(parents=True, exist_ok=True)
        _write_solid_grid(dst_face, size=(512, 512), color=_BLUE)

        promoted = service.promote_candidate_original_panels(
            proj,
            cand,
            {"face": dst_face},
            {"front": "ai_generated", "face": "original"},
            cleanup=True,
        )
        assert promoted == [proj.rel(dst_face)]
        assert proj.rel(orig_dir / "face.png") in pulled
        assert _image_size(dst_face) == (768, 1024)
        assert _rgb_sha256_path(dst_face) == upload_rgb_hash
        assert proj.rel(dst_face) in pushed
        assert proj.rel(orig_dir / "face.png") in deleted
        assert not orig_dir.exists()

        # 4) Symlink escape fail-closed: symlinked *.originals/ dir or file MUST be rejected!
        outside_dir = tmp_path / "outside_secret"
        outside_dir.mkdir(parents=True, exist_ok=True)
        outside_file = outside_dir / "front.png"
        outside_file.write_bytes(portrait_bytes)

        cand_sym = _write_solid_grid(proj.reference_dir / "lead_cand_sym.png")
        sym_orig_dir = proj.reference_dir / "lead_cand_sym.originals"
        sym_orig_dir.symlink_to(outside_dir)
        dst_safe = _write_solid_grid(
            proj.reference_dir / "lead_base" / "lead_base_front.png",
            size=(512, 512),
            color=_BLUE,
        )
        assert (
            service.promote_candidate_original_panels(
                proj, cand_sym, {"front": dst_safe}, {"front": "original"}, cleanup=True
            )
            == []
        )
        assert _is_blue(_center_rgb(dst_safe))
        assert outside_file.is_file()  # NEVER deleted or modified!
        service.invalidate_candidate_original_panel(proj, cand_sym, "front")
        assert outside_file.is_file()  # NEVER unlinked!

        # Symlinked destination panel MUST NOT be overwritten!
        cand_file_sym = _write_solid_grid(proj.reference_dir / "lead_cand_dst_sym.png")
        real_orig_dir = proj.reference_dir / "lead_cand_dst_sym.originals"
        real_orig_dir.mkdir(parents=True, exist_ok=True)
        (real_orig_dir / "front.png").write_bytes(portrait_bytes)
        outside_target = outside_dir / "victim.png"
        _write_solid_grid(outside_target, size=(256, 256), color=_BLUE)
        dst_symlink = proj.reference_dir / "lead_base" / "symlink_front.png"
        dst_symlink.symlink_to(outside_target)
        assert (
            service.promote_candidate_original_panels(
                proj, cand_file_sym, {"front": dst_symlink}, {"front": "original"}, cleanup=False
            )
            == []
        )
        assert _is_blue(_center_rgb(outside_target))

        # 5) Corrupt / 0-byte / non-PNG candidate original MUST NOT clobber a valid locked panel!
        cand_corrupt = _write_solid_grid(proj.reference_dir / "lead_cand_corrupt.png")
        corrupt_orig_dir = proj.reference_dir / "lead_cand_corrupt.originals"
        corrupt_orig_dir.mkdir(parents=True, exist_ok=True)
        (corrupt_orig_dir / "front.png").write_bytes(b"TRUNCATED_NOT_A_PNG")
        (corrupt_orig_dir / "face.png").write_bytes(b"")
        dst_valid_front = _write_solid_grid(
            proj.reference_dir / "lead_base" / "valid_front.png", size=(512, 512), color=_BLUE
        )
        dst_valid_face = _write_solid_grid(
            proj.reference_dir / "lead_base" / "valid_face.png", size=(512, 512), color=_BLUE
        )
        assert (
            service.promote_candidate_original_panels(
                proj,
                cand_corrupt,
                {"front": dst_valid_front, "face": dst_valid_face},
                {"front": "original", "face": "original"},
                cleanup=True,
            )
            == []
        )
        assert _is_blue(_center_rgb(dst_valid_front))
        assert _is_blue(_center_rgb(dst_valid_face))
        assert not corrupt_orig_dir.exists()

        # 6) Stateless pod: effective_preserve=False deletes stale remote *.originals/*.png even
        #    when local *.originals/ directory is absent on the current worker.
        cand_stateless = _write_solid_grid(proj.reference_dir / "lead_cand_stateless.png")
        stale_remote_front = proj.rel(
            proj.reference_dir / "lead_cand_stateless.originals" / "front.png"
        )
        remote_blobs[stale_remote_front] = portrait_bytes
        deleted.clear()
        service._finalize_unlocked_turnaround_candidates(
            proj,
            [cand_stateless],
            manifest=None,
            layout="grid",
            include_back=False,
            uploaded_by_angle={},
            preserve_originals=False,
        )
        assert stale_remote_front in deleted
        assert stale_remote_front not in remote_blobs


@pytest.mark.parametrize("fault", ["missing", "corrupt"])
def test_lock_downgrades_original_label_when_full_res_original_cannot_be_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Approve & Lock must not label a re-cropped sheet cell as "original" (review of 17a83f49).

    If the saved ``<cand>.originals/<angle>.png`` is missing (e.g. stateless pod pull failed) or
    corrupt, promotion is skipped; the locked panel is then only the letterboxed/inset crop of
    the candidate cell, so its panel_sources label must become ``ai_generated`` with a warning.
    """
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)

    portrait_bytes = _textured_portrait_bytes((768, 1024))
    upload_rgb_hash = _rgb_sha256_bytes(portrait_bytes)

    def _fake_api_seed(
        project: Any, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cand = _write_solid_grid(project.reference_dir / "lead_base_seed_candidate_01.png")
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None, sheet=None, panels={}, candidates=[cand], mode="generate", layout=layout
        )

    monkeypatch.setattr(service.mvd_api, "seed_reference_from_photos", _fake_api_seed)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Lock Label Truth",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        proj = service.open_project(pid)
        _seed_planned_manifest(proj)
        cand_rel = "assets/reference/lead_base_seed_candidate_01.png"

        def _upload_unlocked() -> None:
            r = tc.post(
                f"/api/projects/{pid}/references/upload-multi",
                data={
                    "character": "lead",
                    "state": "base",
                    "mode": "generate",
                    "layout": "grid",
                    "include_back": "false",
                    "lock": "false",
                },
                files=[("files", ("front.png", portrait_bytes, "image/png"))],
            )
            assert r.status_code == 200, r.text
            assert r.json()["reference_panel_sources"][cand_rel]["front"] == "original"

        def _lock() -> tuple[dict[str, str], Any, list[str]]:
            r = tc.post(
                f"/api/projects/{pid}/references/lock",
                json={"image_path": cand_rel, "character": "lead", "state": "base"},
            )
            assert r.status_code == 200, r.text
            ref = proj.load_manifest().characters["lead"].references["base"]
            assert ref.sheet is not None
            return (
                r.json()["reference_panel_sources"][ref.sheet],
                ref,
                service._read_turnaround_warnings_sidecar(proj, ref.sheet),
            )

        # Healthy path: verbatim restore keeps the "original" label.
        _upload_unlocked()
        sources, ref, _ = _lock()
        assert sources["front"] == "original" and sources["face"] == "original"
        assert _rgb_sha256_path(proj.path(ref.panels["front"])) == upload_rgb_hash

        # Faulted originals: label must not claim "original" for the re-cropped cell.
        _upload_unlocked()
        orig_dir = proj.reference_dir / "lead_base_seed_candidate_01.originals"
        for child in orig_dir.iterdir():
            if fault == "missing":
                child.unlink()
            else:
                child.write_bytes(b"TRUNCATED_NOT_A_PNG")
        sources, ref, warnings = _lock()
        assert _rgb_sha256_path(proj.path(ref.panels["front"])) != upload_rgb_hash
        assert sources["front"] == "ai_generated"
        assert sources["face"] == "ai_generated"
        assert any("full-resolution" in w for w in warnings)


def test_relock_candidate_after_locking_sibling_stays_verbatim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock _01, lock _02, lock _01 again: the re-locked front must still be the upload."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)

    portrait_bytes = _textured_portrait_bytes((768, 1024))
    upload_rgb_hash = _rgb_sha256_bytes(portrait_bytes)

    def _fake_api_seed(
        project: Any, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cands = []
        for i in range(2):
            cand = _write_solid_grid(
                project.reference_dir / f"lead_base_seed_candidate_{i + 1:02d}.png"
            )
            mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
                json.dumps({"layout": layout}), encoding="utf-8"
            )
            cands.append(cand)
        return mvd_reference.SeedReferenceResult(
            reference=None, sheet=None, panels={}, candidates=cands, mode="generate", layout=layout
        )

    monkeypatch.setattr(service.mvd_api, "seed_reference_from_photos", _fake_api_seed)

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={
                "title": "Relock Sibling",
                "demo_mode": False,
                "music_style": "35mm live-action concert",
                "is_realistic_style": True,
            },
        ).json()["id"]
        proj = service.open_project(pid)
        _seed_planned_manifest(proj)
        r = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
                "count": "2",
            },
            files=[("files", ("front.png", portrait_bytes, "image/png"))],
        )
        assert r.status_code == 200, r.text

        front_file_hashes: list[str] = []
        for idx in ("01", "02", "01"):
            rl = tc.post(
                f"/api/projects/{pid}/references/lock",
                json={
                    "image_path": f"assets/reference/lead_base_seed_candidate_{idx}.png",
                    "character": "lead",
                    "state": "base",
                },
            )
            assert rl.status_code == 200, rl.text
            ref = proj.load_manifest().characters["lead"].references["base"]
            front = proj.path(ref.panels["front"])
            assert _image_size(front) == (768, 1024)
            assert _rgb_sha256_path(front) == upload_rgb_hash
            assert rl.json()["reference_panel_sources"][ref.sheet]["front"] == "original"
            assert rl.json()["reference_panel_sources"][ref.sheet]["face"] == "original"
            front_file_hashes.append(hashlib.sha256(front.read_bytes()).hexdigest())
        assert len(set(front_file_hashes)) == 1
