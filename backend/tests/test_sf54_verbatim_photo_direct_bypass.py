# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-54: verbatim real-photo preservation and Stage 1 direct multi-angle bypass."""

from __future__ import annotations

import io
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible
from mvdirector.qc.vision import VisionVerdict
from PIL import Image

from songfilm_api import band_photo, service, style_refs
from songfilm_api.main import app


def _png_bytes(
    size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (90, 130, 180)
) -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", size, color) as im:
        im.save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_with_exif_and_gps(
    size: tuple[int, int] = (320, 400), color: tuple[int, int, int] = (210, 45, 35)
) -> bytes:
    """Create a real JPEG embedding EXIF Make/Model and GPS coordinates."""
    exif = Image.Exif()
    exif[271] = "SecretCameraMake"  # Make
    exif[272] = "GPSCamera9000"  # Model
    exif[34853] = {1: "N", 2: (37.0, 46.0, 30.0), 3: "W"}  # GPSInfo
    buf = io.BytesIO()
    with Image.new("RGB", size, color) as im:
        im.save(buf, format="JPEG", exif=exif.tobytes())
    raw = buf.getvalue()
    assert b"SecretCameraMake" in raw
    return raw


def _write_four_color_grid(path: Path, size: tuple[int, int] = (1024, 1024)) -> Path:
    """Write a synthetic 2x2 sheet with distinct quadrant colors representing AI output."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    canvas = Image.new("RGB", (w, h), (10, 20, 30))
    colors = [
        ((0, 0, w // 2, h // 2), (20, 90, 220)),
        ((w // 2, 0, w, h // 2), (30, 180, 90)),
        ((0, h // 2, w // 2, h), (170, 50, 200)),
        ((w // 2, h // 2, w, h), (220, 180, 40)),
    ]
    for box, rgb in colors:
        with Image.new("RGB", (box[2] - box[0], box[3] - box[1]), rgb) as tile:
            canvas.paste(tile, (box[0], box[1]))
    canvas.save(path, format="PNG")
    canvas.close()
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


def _mean_rgb(path: Path) -> tuple[float, float, float]:
    with Image.open(path) as im:
        rgb = im.convert("RGB")
        px = list(rgb.get_flattened_data())
    n = max(1, len(px))
    return (
        sum(p[0] for p in px) / n,
        sum(p[1] for p in px) / n,
        sum(p[2] for p in px) / n,
    )


def _assert_no_exif_metadata(path: Path) -> None:
    raw = path.read_bytes()
    assert b"SecretCameraMake" not in raw
    assert b"GPSCamera9000" not in raw
    with Image.open(path) as im:
        assert not dict(im.getexif())
        assert "exif" not in im.info


def test_derive_face_closeup_panel_uses_detected_bbox_and_center_upper_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Face close-up uses detected face bbox when available and center-upper fallback otherwise."""
    portrait = Image.new("RGB", (400, 500), (40, 40, 40))
    try:
        # Paint a distinct bright region around a face at (150, 120, 250, 220).
        for x in range(150, 250):
            for y in range(120, 220):
                portrait.putpixel((x, y), (240, 180, 120))

        monkeypatch.setattr(
            band_photo,
            "detect_faces_in_image",
            lambda _im: ([(150, 120, 250, 220)], None),
        )
        detected_crop = band_photo.derive_face_closeup_panel(portrait)
        try:
            assert detected_crop.width == 190  # 100 + 2*45
            assert detected_crop.height == 200  # 100 + 55 + 45
            assert detected_crop.getpixel((95, 100)) == (240, 180, 120)
            assert not detected_crop.info
        finally:
            detected_crop.close()

        # Simulate missing face detector / zero detections -> deterministic center-upper fallback.
        monkeypatch.setattr(
            band_photo,
            "detect_faces_in_image",
            lambda _im: ([], "Face detection unavailable"),
        )
        fallback_crop = band_photo.derive_face_closeup_panel(portrait)
        try:
            assert fallback_crop.width == 240
            assert fallback_crop.height == 240
            assert not fallback_crop.info
        finally:
            fallback_crop.close()
    finally:
        portrait.close()


def test_preplan_direct_mode_zero_gpu_exif_strip_face_crop_replan_and_manifest_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stage 1 mode='direct' runs synchronously with zero GPU, strips EXIF, and binds cleanly."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))

    # Guarantee zero GPU/LLM invocation during direct mode calls.
    orig_load_templates = service.load_templates

    def _forbid(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("GPU synthesis / templates / Vision QC must not run in direct mode")

    monkeypatch.setattr(service, "_comfy_provider", _forbid)
    monkeypatch.setattr(service, "load_templates", _forbid)
    monkeypatch.setattr(mvd_reference, "seed_from_photos", _forbid)
    monkeypatch.setattr(mvd_reference, "audit_reference_sheet", _forbid)
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Direct Bypass Track"}).json()["id"]
        proj = service.open_project(pid)
        assert not proj.state.has_manifest()

        front_jpg = _jpeg_with_exif_and_gps((320, 400), (210, 45, 35))
        profile_png = _png_bytes((320, 400), (35, 165, 220))

        resp = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "mode": "direct",
                "character": "lead",
                "character_name": "Alex",
                "state": "base",
                "angles": ["front", "profile"],
            },
            files=[
                ("files", ("front.jpg", front_jpg, "image/jpeg")),
                ("files", ("profile.png", profile_png, "image/png")),
            ],
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        preplan = body["preplan_turnarounds"]["lead:base"]
        assert preplan["mode"] == "direct"
        assert set(preplan["panels"].keys()) == {"front", "profile", "face"}
        assert preplan["panel_sources"] == {
            "front": "original",
            "profile": "original",
            "face": "original",
        }
        assert preplan["sheet"] is not None
        assert body["reference_panel_sources"][preplan["sheet"]] == preplan["panel_sources"]
        assert preplan["qc"] is None

        # Verify EXIF/GPS stripped on every written PNG and verbatim colors preserved.
        sheet_path = proj.path(preplan["sheet"])
        front_path = proj.path(preplan["panels"]["front"])
        profile_path = proj.path(preplan["panels"]["profile"])
        face_path = proj.path(preplan["panels"]["face"])
        for asset_path in (sheet_path, front_path, profile_path, face_path):
            assert asset_path.is_file()
            _assert_no_exif_metadata(asset_path)

        fr, fg, fb = _mean_rgb(front_path)
        assert fr > 195 and fg < 60 and fb < 50
        pr, pg, pb = _mean_rgb(profile_path)
        assert pr < 50 and pg > 150 and pb > 205
        # Auto-derived face crop is cropped directly from front.
        cr, cg, cb = _mean_rgb(face_path)
        assert cr > 195 and cg < 60 and cb < 50

        # Explicit 4-angle upload including 'face' keeps user's uploaded 'face' verbatim!
        explicit_face = _png_bytes((240, 240), (45, 225, 65))
        resp4 = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "mode": "direct",
                "character": "lead",
                "character_name": "Alex",
                "angles": ["front", "three_quarter", "profile", "face"],
            },
            files=[
                ("files", ("front.jpg", front_jpg, "image/jpeg")),
                ("files", ("3q.png", _png_bytes((320, 400), (140, 90, 200)), "image/png")),
                ("files", ("profile.png", profile_png, "image/png")),
                ("files", ("face.png", explicit_face, "image/png")),
            ],
        )
        assert resp4.status_code == 200, resp4.text
        preplan4 = resp4.json()["preplan_turnarounds"]["lead:base"]
        assert set(preplan4["panels"].keys()) == {"front", "three_quarter", "profile", "face"}
        er, eg, eb = _mean_rgb(proj.path(preplan4["panels"]["face"]))
        assert eg > 210 and er < 60 and eb < 80

        # Re-plan stale wipe preserves preplan/ when preserve_staged_portraits=True.
        service.wipe_stale_plan_assets(proj, phase="full", preserve_staged_portraits=True)
        assert proj.path(preplan4["sheet"]).is_file()

        # Post-plan manifest binding preserves sheet, panels, and panel_sources sidecar!
        lead_char = Character(name="Alex", appearance="Short wavy hair")
        proj.save_manifest(
            Manifest(
                title="Direct Bypass Track",
                duration=4.0,
                fps=24,
                character=lead_char,
                characters={"vocalist": lead_char},
                shots=[],
                visual_bible=VisualBible(style="cinematic live action"),
            )
        )
        applied = service.apply_staged_portraits_to_manifest(pid, proj)
        assert applied == 1
        locked = proj.load_manifest().characters["vocalist"].references["base"]
        assert locked.sheet is not None
        assert set(locked.panels.keys()) == {"front", "three_quarter", "profile", "face"}
        # Restore load_templates only for post-plan manifest detail prompt composition.
        monkeypatch.setattr(service, "load_templates", orig_load_templates)
        detail = service.build_project_detail(pid)
        assert detail.reference_panel_sources[locked.sheet] == {
            "front": "original",
            "three_quarter": "original",
            "profile": "original",
            "face": "original",
        }


def test_generate_mode_preserve_uploaded_angles_true_vs_false_and_style_wardrobe_awareness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """mode='generate' preserves uploaded angles + face crop by default, respects restyle/style."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))

    class _FakeProvider:
        def lease(self, _proj: Any) -> Any:
            return nullcontext(object())

    def _fake_seed(
        project: Any, manifest: Any, photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        del manifest, photos
        cand = _write_four_color_grid(project.reference_dir / "lead_seed_01.png")
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=kwargs.get("layout") or "grid",
        )

    def _fake_audit(sheet_path: Path, manifest: Any, **kwargs: Any) -> tuple[bool, VisionVerdict]:
        del sheet_path, manifest, kwargs
        return True, VisionVerdict(spec_match=0.94, artifact_free=0.92, character_match=0.95)

    monkeypatch.setattr(service, "_comfy_provider", lambda *a, **k: _FakeProvider())
    monkeypatch.setattr(
        service, "load_templates", lambda _p, _n: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: object())
    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)
    monkeypatch.setattr(mvd_reference, "audit_reference_sheet", _fake_audit)
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={"title": "Preserve Verbatim", "music_style": "cinematic live action"},
        ).json()["id"]
        proj = service.open_project(pid)
        orig_front = _jpeg_with_exif_and_gps((320, 320), (235, 25, 25))

        # 1. Default photorealistic + base wardrobe -> preserves original front + derived face!
        r_keep = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid"},
            files=[("files", ("front.jpg", orig_front, "image/jpeg"))],
        )
        assert r_keep.status_code == 200, r_keep.text
        preplan_keep = r_keep.json()["preplan_turnarounds"]["lead:base"]
        assert preplan_keep["mode"] == "generate"
        assert preplan_keep["qc"]["passed"] is True
        assert preplan_keep["warnings"] == []
        assert preplan_keep["panel_sources"]["front"] == "original"
        assert preplan_keep["panel_sources"]["face"] == "original"
        assert preplan_keep["panel_sources"]["profile"] == "ai_generated"
        assert preplan_keep["panel_sources"]["three_quarter"] == "ai_generated"
        # Front & derived face carry the original red photo pixels (EXIF-stripped), not AI blue!
        fr, fg, fb = _mean_rgb(proj.path(preplan_keep["panels"]["front"]))
        assert fr > 220 and fg < 40 and fb < 40
        cr, cg, cb = _mean_rgb(proj.path(preplan_keep["panels"]["face"]))
        assert cr > 220 and cg < 40 and cb < 40
        _assert_no_exif_metadata(proj.path(preplan_keep["panels"]["front"]))
        _assert_no_exif_metadata(proj.path(preplan_keep["sheet"]))

        # 2. Explicit preserve_uploaded_angles=false -> restyles all 4 angles via AI!
        r_restyle = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "character": "lead",
                "mode": "generate",
                "preserve_uploaded_angles": "false",
                "layout": "grid",
            },
            files=[("files", ("front.jpg", orig_front, "image/jpeg"))],
        )
        assert r_restyle.status_code == 200, r_restyle.text
        preplan_restyle = r_restyle.json()["preplan_turnarounds"]["lead:base"]
        assert all(src == "ai_generated" for src in preplan_restyle["panel_sources"].values())
        # Front panel is now AI-synthesized (not bright pure red).
        r_ai, _, _ = _mean_rgb(proj.path(preplan_restyle["panels"]["front"]))
        assert r_ai < 210

        # 3. Replacing one AI panel with a real photo updates ONLY that panel to "original".
        r_rep = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"character": "lead", "state": "base", "angle": "profile"},
            files={"file": ("real_prof.png", _png_bytes((256, 256), (10, 220, 10)), "image/png")},
        )
        assert r_rep.status_code == 200, r_rep.text
        rep_sources = r_rep.json()["preplan_turnarounds"]["lead:base"]["panel_sources"]
        assert rep_sources["profile"] == "original"
        assert rep_sources["front"] == "ai_generated"

        # 4. Non-base wardrobe override without explicit flag -> auto-restyles + warns!
        r_wardrobe = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "character": "lead",
                "state": "concert_jacket",
                "wardrobe": "metallic silver stage coat",
                "mode": "generate",
                "layout": "grid",
            },
            files=[("files", ("front.jpg", orig_front, "image/jpeg"))],
        )
        assert r_wardrobe.status_code == 200, r_wardrobe.text
        preplan_wb = r_wardrobe.json()["preplan_turnarounds"]["lead:concert_jacket"]
        assert all(src == "ai_generated" for src in preplan_wb["panel_sources"].values())
        assert any("wardrobe" in w.lower() for w in preplan_wb["warnings"])

        # 5. Non-photorealistic project style without explicit flag -> auto-restyles + warns!
        pid_anime = tc.post(
            "/api/projects",
            json={
                "title": "Stylized Track",
                "music_style": "hand-painted 2D anime cel animation",
            },
        ).json()["id"]
        r_anime = tc.post(
            f"/api/projects/{pid_anime}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid"},
            files=[("files", ("front.jpg", orig_front, "image/jpeg"))],
        )
        assert r_anime.status_code == 200, r_anime.text
        preplan_anime = r_anime.json()["preplan_turnarounds"]["lead:base"]
        assert all(src == "ai_generated" for src in preplan_anime["panel_sources"].values())
        assert any("non-photorealistic" in w.lower() for w in preplan_anime["warnings"])

        # 6. Explicit preserve_uploaded_angles=true on stylized project -> preserves + warns!
        r_anime_keep = tc.post(
            f"/api/projects/{pid_anime}/references/synthesize-turnaround",
            data={
                "character": "lead",
                "mode": "generate",
                "preserve_uploaded_angles": "true",
                "layout": "grid",
            },
            files=[("files", ("front.jpg", orig_front, "image/jpeg"))],
        )
        assert r_anime_keep.status_code == 200, r_anime_keep.text
        preplan_ak = r_anime_keep.json()["preplan_turnarounds"]["lead:base"]
        assert preplan_ak["panel_sources"]["front"] == "original"
        assert any("non-photorealistic" in w.lower() for w in preplan_ak["warnings"])


def test_postplan_upload_multi_direct_and_generate_preserve_uploaded_angles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-plan Stage 2 upload-multi derives face in direct mode and preserves in generate mode."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Postplan Multi"}).json()["id"]
        proj = service.open_project(pid)
        lead = Character(name="Jordan", appearance="Short dark hair")
        proj.save_manifest(
            Manifest(
                title="Postplan Multi",
                duration=4.0,
                fps=24,
                character=lead,
                characters={"lead": lead},
                shots=[],
                visual_bible=VisualBible(style="cinematic live action"),
            )
        )

        # Direct mode post-plan: 2 real photos -> auto-derives face + sets all "original".
        r_direct = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={"character": "lead", "mode": "direct", "angles": ["front", "profile"]},
            files=[
                (
                    "files",
                    ("front.jpg", _jpeg_with_exif_and_gps((320, 320), (220, 30, 30)), "image/jpeg"),
                ),
                ("files", ("profile.png", _png_bytes((320, 320), (30, 180, 210)), "image/png")),
            ],
        )
        assert r_direct.status_code == 200, r_direct.text
        locked_d = proj.load_manifest().characters["lead"].references["base"]
        assert locked_d.sheet is not None
        assert {"front", "profile", "face"} <= set(locked_d.panels.keys())
        assert r_direct.json()["reference_panel_sources"][locked_d.sheet] == {
            "front": "original",
            "profile": "original",
            "face": "original",
        }
        _assert_no_exif_metadata(proj.path(locked_d.panels["front"]))

        # Generate mode post-plan with preserve_uploaded_angles=True preserves front & face!
        def _fake_api_seed(
            project: Any, photos: Any, **kwargs: Any
        ) -> mvd_reference.SeedReferenceResult:
            del photos
            cand = _write_four_color_grid(project.reference_dir / "lead_post_seed.png")
            return mvd_reference.SeedReferenceResult(
                reference=None,
                sheet=None,
                panels={},
                candidates=[cand],
                mode="generate",
                layout=kwargs.get("layout") or "grid",
            )

        monkeypatch.setattr(service.mvd_api, "seed_reference_from_photos", _fake_api_seed)
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: object())
        monkeypatch.setattr(
            mvd_reference,
            "audit_reference_sheet",
            lambda *_a, **_k: (
                True,
                VisionVerdict(spec_match=0.95, artifact_free=0.94, character_match=0.95),
            ),
        )

        r_gen = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "preserve_uploaded_angles": "true",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), (240, 20, 20)), "image/png"))],
        )
        assert r_gen.status_code == 200, r_gen.text
        locked_g = proj.load_manifest().characters["lead"].references["base"]
        assert locked_g.sheet is not None
        sources_g = r_gen.json()["reference_panel_sources"][locked_g.sheet]
        assert sources_g["front"] == "original"
        assert sources_g["face"] == "original"
        assert sources_g["profile"] == "ai_generated"
        assert sources_g["three_quarter"] == "ai_generated"
        fr, fg, fb = _mean_rgb(proj.path(locked_g.panels["front"]))
        assert fr > 225 and fg < 35 and fb < 35


def test_direct_mode_rejects_symlinks_path_traversal_corrupt_and_oversized_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Security checks: reject symlinks, traversal IDs, corrupt payloads, and oversized files."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Security Direct"}).json()["id"]
        proj = service.open_project(pid)

        # 1. Path traversal in character or state rejected with 400.
        r_trav = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"mode": "direct", "character": "../escape"},
            files=[("files", ("front.png", _png_bytes(), "image/png"))],
        )
        assert r_trav.status_code == 400

        # 2. Corrupt image rejected with 400.
        r_corrupt = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"mode": "direct", "character": "lead"},
            files=[("files", ("corrupt.png", b"not-a-valid-png-payload", "image/png"))],
        )
        assert r_corrupt.status_code == 400

        # 3. Symlinked preplan directory rejected with 403 before any write.
        outside = tmp_path / "outside"
        outside.mkdir()
        preplan_root = proj.reference_dir / "preplan"
        preplan_root.mkdir(parents=True, exist_ok=True)
        (preplan_root / "lead").symlink_to(outside)
        r_sym = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"mode": "direct", "character": "lead"},
            files=[("files", ("front.png", _png_bytes(), "image/png"))],
        )
        assert r_sym.status_code == 403
        assert not any(outside.iterdir())
        (preplan_root / "lead").unlink()

        # 4. Oversized upload rejected with 413.
        monkeypatch.setattr(style_refs, "_MAX_IMAGE_UPLOAD_BYTES", 128)
        r_big = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"mode": "direct", "character": "lead"},
            files=[("files", ("big.png", _png_bytes((256, 256)), "image/png"))],
        )
        assert r_big.status_code == 413
