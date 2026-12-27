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


def test_derive_face_closeup_panel_handles_extreme_aspects_modes_out_of_bounds_and_multi_face(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Face close-up handles extreme aspect ratios, image modes, bad bboxes, and multi-face."""
    # Extreme aspect ratios, tiny images, and non-RGB modes produce clean RGB crops with empty info.
    for size, mode, color in [
        ((2000, 200), "RGB", (120, 80, 40)),
        ((200, 2000), "RGB", (120, 80, 40)),
        ((16, 16), "RGB", (120, 80, 40)),
        ((12, 12), "RGB", (120, 80, 40)),
        ((300, 300), "RGBA", (120, 80, 40, 128)),
        ((300, 300), "LA", (120, 128)),
        ((300, 300), "P", 120),
        ((300, 300), "CMYK", (10, 20, 30, 40)),
    ]:
        monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], None))
        with Image.new(mode, size, color) as im:
            out = band_photo.derive_face_closeup_panel(im)
            try:
                assert out.mode == "RGB"
                assert out.width >= 8 and out.height >= 8
                assert not out.info
            finally:
                out.close()

    with Image.new("RGB", (400, 400), (40, 40, 40)) as portrait:
        # Completely offscreen, inverted, and zero-area bboxes fall back to 240x240 center-upper.
        for bad_boxes in (
            [(-500, 100, -10, 200)],
            [(450, 100, 600, 250)],
            [(200, 200, 200, 200)],
            [(300, 300, 100, 100)],
        ):
            monkeypatch.setattr(
                band_photo, "detect_faces_in_image", lambda _im, b=bad_boxes: (b, None)
            )
            out = band_photo.derive_face_closeup_panel(portrait)
            try:
                assert out.size == (240, 240)
            finally:
                out.close()

        # Partially offscreen huge bbox clamps to visible region instead of inflating padding.
        monkeypatch.setattr(
            band_photo, "detect_faces_in_image", lambda _im: ([(-1000, -1000, 50, 50)], None)
        )
        clamped = band_photo.derive_face_closeup_panel(portrait)
        try:
            assert clamped.width < 120 and clamped.height < 120
        finally:
            clamped.close()

        # Degenerate first box skipped; unsorted multi-face picks largest face (150,120,250,220).
        monkeypatch.setattr(
            band_photo,
            "detect_faces_in_image",
            lambda _im: ([(0, 0, 0, 0), (10, 10, 40, 40), (150, 120, 250, 220)], None),
        )
        multi = band_photo.derive_face_closeup_panel(portrait)
        try:
            assert multi.size == (190, 200)
        finally:
            multi.close()

        # Equal-area multi-face tie-breaks to the most central face.
        for x in range(160, 240):
            for y in range(160, 240):
                portrait.putpixel((x, y), (250, 210, 90))
        monkeypatch.setattr(
            band_photo,
            "detect_faces_in_image",
            lambda _im: ([(10, 10, 90, 90), (160, 160, 240, 240)], None),
        )
        central = band_photo.derive_face_closeup_panel(portrait)
        try:
            assert central.getpixel((central.width // 2, central.height // 2)) == (250, 210, 90)
        finally:
            central.close()


def test_postplan_unlabeled_direct_side_angle_r2_sync_and_headless_3panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify unlabeled direct mapping, side angle, R2 sidecar sync/delete, and headless_3panel."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "QA Edge Track"}).json()["id"]
        proj = service.open_project(pid)

        # 1. Pre-plan 'side' angle is kept in preplan_turnarounds AND manifest binding.
        r_side = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"mode": "direct", "character": "lead", "angles": ["front", "side"]},
            files=[
                ("files", ("front.png", _png_bytes((240, 240), (220, 30, 30)), "image/png")),
                ("files", ("side.png", _png_bytes((240, 240), (30, 200, 220)), "image/png")),
            ],
        )
        assert r_side.status_code == 200, r_side.text
        pre_side = r_side.json()["preplan_turnarounds"]["lead:base"]
        assert set(pre_side["panels"].keys()) == {"front", "side", "face"}
        assert pre_side["panel_sources"] == {
            "front": "original",
            "side": "original",
            "face": "original",
        }

        # 2. Pre-plan replace-panel pushes updated .panel_sources.json sidecar to remote storage.
        pushed_rels: list[str] = []
        deleted_rels: list[str] = []
        orig_open = service.open_project

        def _open_with_storage_spy(project_id: str, *args: Any, **kwargs: Any) -> Any:
            p = orig_open(project_id, *args, **kwargs)
            p.storage.push_file = lambda rel: pushed_rels.append(str(rel))
            p.storage.delete_object = lambda rel: deleted_rels.append(str(rel))
            return p

        monkeypatch.setattr(service, "open_project", _open_with_storage_spy)
        r_rep = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"character": "lead", "state": "base", "angle": "profile"},
            files={"file": ("prof.png", _png_bytes((240, 240), (40, 220, 40)), "image/png")},
        )
        assert r_rep.status_code == 200, r_rep.text
        assert any(rel.endswith(".panel_sources.json") for rel in pushed_rels)

        # 3. Switching to direct deletes BOTH .png.qc.json & .qc.json locally and via delete_object.
        sheet_path = proj.path(pre_side["sheet"])
        qc_a = sheet_path.with_name(f"{sheet_path.name}.qc.json")
        qc_b = sheet_path.with_suffix(".qc.json")
        qc_a.write_text('{"passed": true, "score": 0.9}', encoding="utf-8")
        qc_b.write_text('{"passed": true, "score": 0.9}', encoding="utf-8")
        r_direct_clear = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "mode": "direct",
                "character": "lead",
                "layout": "headless_3panel",
                "angles": ["front", "side"],
            },
            files=[
                ("files", ("front.png", _png_bytes((240, 240), (220, 30, 30)), "image/png")),
                ("files", ("side.png", _png_bytes((240, 240), (30, 200, 220)), "image/png")),
            ],
        )
        assert r_direct_clear.status_code == 200, r_direct_clear.text
        assert not qc_a.exists() and not qc_b.exists()
        assert any(rel.endswith(".png.qc.json") for rel in deleted_rels)
        assert any(
            rel.endswith(".qc.json") and not rel.endswith(".png.qc.json") for rel in deleted_rels
        )
        # headless_3panel does not auto-derive a face panel.
        pre_hl = r_direct_clear.json()["preplan_turnarounds"]["lead:base"]
        assert set(pre_hl["panels"].keys()) == {"front", "side"}

        monkeypatch.setattr(service, "open_project", orig_open)

        # 4. Bind preplan 'side' to manifest cleanly, then verify unlabeled post-plan direct upload!
        lead = Character(name="Lead", appearance="Short hair")
        proj.save_manifest(
            Manifest(
                title="QA Edge Track",
                duration=4.0,
                fps=24,
                character=lead,
                characters={"lead": lead},
                shots=[],
                visual_bible=VisualBible(style="cinematic live action"),
            )
        )
        assert service.apply_staged_portraits_to_manifest(pid, proj) == 1
        assert set(proj.load_manifest().characters["lead"].references["base"].panels.keys()) == {
            "front",
            "side",
        }

        # Unlabeled 2-photo post-plan direct upload maps to front+profile+face with no stale panels.
        r_unlabeled = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={"character": "lead", "mode": "direct"},
            files=[
                ("files", ("p1.png", _png_bytes((200, 200), (230, 30, 30)), "image/png")),
                ("files", ("p2.png", _png_bytes((200, 200), (30, 30, 230)), "image/png")),
            ],
        )
        assert r_unlabeled.status_code == 200, r_unlabeled.text
        locked = proj.load_manifest().characters["lead"].references["base"]
        assert set(locked.panels.keys()) == {"front", "profile", "face"}
        assert locked.sheet is not None
        assert r_unlabeled.json()["reference_panel_sources"][locked.sheet] == {
            "front": "original",
            "profile": "original",
            "face": "original",
        }


def test_style_detection_generalized_negations_word_boundaries_and_variants() -> None:
    """Style classifier avoids negated/substring false positives and catches common art styles."""
    for realistic_text in (
        "cinematic live action 35mm film",
        "photorealistic live-action, no anime, not cartoon",
        "avoid 3d render and non-cartoon look, gritty documentary",
        "industrial manganese factory music video, live action",
        "realistic thriller, gritty live-action — not a puppet look",
        "dramatic live-action performance about a political puppeteer",
    ):
        assert service._is_non_photorealistic_style(realistic_text) is False, realistic_text

    for stylized_text in (
        "stop motion clay animation",
        "hand painted watercolor fable",
        "stylized 3d animated musical",
        "rotoscoped ink visual world",
        "low poly voxel arcade world",
        "ukiyo-e woodblock print look",
        "anime cel shaded cyberpunk",
    ):
        assert service._is_non_photorealistic_style(stylized_text) is True, stylized_text


def test_direct_mode_png_metadata_strip_orientation_spoofed_sidecars_and_concurrent_stress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify PNG/JPEG metadata strip, EXIF transpose, spoofed sidecar safety, and concurrency."""
    import struct
    import time
    from concurrent.futures import ThreadPoolExecutor

    from PIL import PngImagePlugin

    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    # Craft PNG with eXIf (Orientation=6), tEXt, zTXt, and iTXt chunks.
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Author", "SecretTextMeta")
    meta.add_text("SecretZ", "SecretZtxtMeta", zip=True)
    meta.add_itxt("SecretI", "SecretItxtMeta")
    png_exif = Image.Exif()
    png_exif[271] = "SecretPngExif"
    png_exif[274] = 6
    png_buf = io.BytesIO()
    with Image.new("RGB", (300, 150), (200, 50, 50)) as im:
        im.save(png_buf, format="PNG", pnginfo=meta, exif=png_exif.tobytes())
    rich_png = png_buf.getvalue()

    # Craft JPEG with Orientation=6, GPS EXIF, ICC profile, and injected APP1 XMP segment.
    jpg_exif = Image.Exif()
    jpg_exif[271] = "SecretJpgMake"
    jpg_exif[274] = 6
    jpg_exif[34853] = {1: "N", 2: (37.0, 46.0, 30.0), 3: "W"}
    jpg_buf = io.BytesIO()
    with Image.new("RGB", (300, 150), (50, 180, 210)) as im:
        im.save(jpg_buf, format="JPEG", exif=jpg_exif.tobytes(), icc_profile=b"SECRET_ICC" * 8)
    xmp = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta>SecretXMP</x:xmpmeta>"
    rich_jpg = (
        jpg_buf.getvalue()[:2]
        + b"\xff\xe1"
        + struct.pack(">H", len(xmp) + 2)
        + xmp
        + jpg_buf.getvalue()[2:]
    )

    def _png_chunks(raw: bytes) -> list[str]:
        pos = 8
        out: list[str] = []
        while pos < len(raw):
            length = struct.unpack(">I", raw[pos : pos + 4])[0]
            out.append(raw[pos + 4 : pos + 8].decode("ascii"))
            pos += 12 + length
        return out

    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Metadata & Stress"}).json()["id"]
        proj = service.open_project(pid)

        r = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"mode": "direct", "character": "lead", "angles": ["front", "profile"]},
            files=[
                ("files", ("front.jpg", rich_jpg, "image/jpeg")),
                ("files", ("prof.png", rich_png, "image/png")),
            ],
        )
        assert r.status_code == 200, r.text
        pre = r.json()["preplan_turnarounds"]["lead:base"]
        # Both images were 300x150 with Orientation=6 -> transposed upright to 150x300!
        with Image.open(proj.path(pre["panels"]["front"])) as f_im:
            assert f_im.size == (150, 300)
        with Image.open(proj.path(pre["panels"]["profile"])) as p_im:
            assert p_im.size == (150, 300)
        for rel in (pre["sheet"], *pre["panels"].values()):
            raw = proj.path(rel).read_bytes()
            assert set(_png_chunks(raw)) <= {"IHDR", "IDAT", "IEND"}
            for secret in (
                b"SecretTextMeta",
                b"SecretItxtMeta",
                b"SecretPngExif",
                b"SecretJpgMake",
                b"SECRET_ICC",
                b"SecretXMP",
            ):
                assert secret not in raw

        # Boundary checks: duplicate angles, invalid mode, invalid angle, mismatched count.
        assert (
            tc.post(
                f"/api/projects/{pid}/references/synthesize-turnaround",
                data={"mode": "direct", "angles": ["front", "front"]},
                files=[
                    ("files", ("a.png", _png_bytes(), "image/png")),
                    ("files", ("b.png", _png_bytes(), "image/png")),
                ],
            ).status_code
            == 400
        )
        assert (
            tc.post(
                f"/api/projects/{pid}/references/synthesize-turnaround",
                data={"mode": "bogus"},
                files=[("files", ("a.png", _png_bytes(), "image/png"))],
            ).status_code
            == 422
        )
        assert (
            tc.post(
                f"/api/projects/{pid}/references/synthesize-turnaround",
                data={"mode": "direct", "angles": ["../etc"]},
                files=[("files", ("a.png", _png_bytes(), "image/png"))],
            ).status_code
            == 400
        )

        # Spoofed/oversized/symlinked .panel_sources.json sidecars are safely sanitized or ignored.
        sidecar = service._panel_sources_sidecar_path(proj.path(pre["sheet"]))
        sidecar.write_text(
            '{"panel_sources": {"front": "original", "../pwn": "original", "profile": "spoofed"}}',
            encoding="utf-8",
        )
        assert service._read_panel_sources_sidecar(proj, pre["sheet"]) == {"front": "original"}
        sidecar.write_text("x" * 70_000, encoding="utf-8")
        assert service._read_panel_sources_sidecar(proj, pre["sheet"]) == {}
        sidecar.unlink()
        outside_json = tmp_path / "outside.json"
        outside_json.write_text('{"panel_sources": {"front": "original"}}', encoding="utf-8")
        sidecar.symlink_to(outside_json)
        assert service._read_panel_sources_sidecar(proj, pre["sheet"]) == {}
        sidecar.unlink()

        # Concurrent stress: 8 parallel mode='direct' uploads across distinct character slots.
        pid_stress = tc.post("/api/projects", json={"title": "Concurrent Stress"}).json()["id"]
        t0 = time.monotonic()

        def _upload_slot(idx: int) -> int:
            img = _png_bytes((200, 200), ((idx * 31) % 255, 110, 170))
            res = tc.post(
                f"/api/projects/{pid_stress}/references/synthesize-turnaround",
                data={
                    "mode": "direct",
                    "character": f"member_{idx}",
                    "angles": ["front", "profile"],
                },
                files=[
                    ("files", (f"f{idx}.png", img, "image/png")),
                    ("files", (f"p{idx}.png", img, "image/png")),
                ],
            )
            return res.status_code

        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(_upload_slot, range(8)))
        elapsed = time.monotonic() - t0
        assert statuses == [200] * 8
        assert elapsed < 10.0
        stress_detail = tc.get(f"/api/projects/{pid_stress}").json()
        assert len(stress_detail["preplan_turnarounds"]) == 8
