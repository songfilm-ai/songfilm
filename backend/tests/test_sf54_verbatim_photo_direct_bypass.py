# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-54: verbatim real-photo preservation and Stage 1 direct multi-angle bypass."""

from __future__ import annotations

import io
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal, cast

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
        px = cast(list[tuple[int, int, int]], list(rgb.get_flattened_data()))
    n = max(1, len(px))
    return (
        sum(p[0] for p in px) / n,
        sum(p[1] for p in px) / n,
        sum(p[2] for p in px) / n,
    )


def _save_manifest(proj: Any, title: str, *, char_id: str = "lead", name: str = "Lead") -> None:
    lead = Character(name=name, appearance="Short hair")
    proj.save_manifest(
        Manifest(
            title=title,
            duration=4.0,
            fps=24,
            character=lead,
            characters={char_id: lead},
            shots=[],
            visual_bible=VisualBible(style="cinematic live action"),
        )
    )


def _img_file(
    name: str, size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (90, 130, 180)
) -> tuple[str, tuple[str, bytes, str]]:
    return ("files", (name, _png_bytes(size, color), "image/png"))


def _post_synth(tc: TestClient, pid: str, data: dict[str, Any], files: list[Any]) -> Any:
    return tc.post(f"/api/projects/{pid}/references/synthesize-turnaround", data=data, files=files)


def _post_multi(tc: TestClient, pid: str, data: dict[str, Any], files: list[Any]) -> Any:
    return tc.post(f"/api/projects/{pid}/references/upload-multi", data=data, files=files)


def _stub_seed_result(cand: Path, layout: str | None) -> mvd_reference.SeedReferenceResult:
    return mvd_reference.SeedReferenceResult(
        reference=None,
        sheet=None,
        panels={},
        candidates=[cand],
        mode="generate",
        layout=layout or "grid",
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
    with Image.new("RGB", (400, 500), (40, 40, 40)) as portrait:
        for x in range(150, 250):
            for y in range(120, 220):
                portrait.putpixel((x, y), (240, 180, 120))
        monkeypatch.setattr(
            band_photo, "detect_faces_in_image", lambda _im: ([(150, 120, 250, 220)], None)
        )
        with band_photo.derive_face_closeup_panel(portrait) as detected_crop:
            assert (detected_crop.width, detected_crop.height) == (190, 200)
            assert detected_crop.getpixel((95, 100)) == (240, 180, 120) and not detected_crop.info
        monkeypatch.setattr(
            band_photo, "detect_faces_in_image", lambda _im: ([], "Face detection unavailable")
        )
        with band_photo.derive_face_closeup_panel(portrait) as fallback_crop:
            assert fallback_crop.size == (240, 240) and not fallback_crop.info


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

        resp = _post_synth(
            tc,
            pid,
            {
                "mode": "direct",
                "character": "lead",
                "character_name": "Alex",
                "state": "base",
                "angles": ["front", "profile"],
            },
            [
                ("files", ("front.jpg", front_jpg, "image/jpeg")),
                ("files", ("profile.png", profile_png, "image/png")),
            ],
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        preplan = body["preplan_turnarounds"]["lead:base"]
        assert (
            preplan["mode"] == "direct" and preplan["qc"] is None and preplan["sheet"] is not None
        )
        assert set(preplan["panels"].keys()) == {"front", "profile", "face"}
        assert preplan["panel_sources"] == {
            "front": "original",
            "profile": "original",
            "face": "original",
        }
        assert body["reference_panel_sources"][preplan["sheet"]] == preplan["panel_sources"]

        # Verify EXIF/GPS stripped on every written PNG and verbatim colors preserved.
        sheet_path, front_path = proj.path(preplan["sheet"]), proj.path(preplan["panels"]["front"])
        profile_path, face_path = (
            proj.path(preplan["panels"]["profile"]),
            proj.path(preplan["panels"]["face"]),
        )
        for asset_path in (sheet_path, front_path, profile_path, face_path):
            assert asset_path.is_file()
            _assert_no_exif_metadata(asset_path)

        fr, fg, fb = _mean_rgb(front_path)
        assert fr > 195 and fg < 60 and fb < 50
        pr, pg, pb = _mean_rgb(profile_path)
        assert pr < 50 and pg > 150 and pb > 205
        cr, cg, cb = _mean_rgb(face_path)
        assert cr > 195 and cg < 60 and cb < 50

        # Explicit 4-angle upload including 'face' keeps user's uploaded 'face' verbatim!
        resp4 = _post_synth(
            tc,
            pid,
            {
                "mode": "direct",
                "character": "lead",
                "character_name": "Alex",
                "angles": ["front", "three_quarter", "profile", "face"],
            },
            [
                ("files", ("front.jpg", front_jpg, "image/jpeg")),
                ("files", ("3q.png", _png_bytes((320, 400), (140, 90, 200)), "image/png")),
                ("files", ("profile.png", profile_png, "image/png")),
                ("files", ("face.png", _png_bytes((240, 240), (45, 225, 65)), "image/png")),
            ],
        )
        assert resp4.status_code == 200, resp4.text
        preplan4 = resp4.json()["preplan_turnarounds"]["lead:base"]
        assert set(preplan4["panels"].keys()) == {"front", "three_quarter", "profile", "face"}
        er, eg, eb = _mean_rgb(proj.path(preplan4["panels"]["face"]))
        assert eg > 210 and er < 60 and eb < 80

        service.wipe_stale_plan_assets(proj, phase="full", preserve_staged_portraits=True)
        assert proj.path(preplan4["sheet"]).is_file()

        _save_manifest(proj, "Direct Bypass Track", char_id="vocalist", name="Alex")
        assert service.apply_staged_portraits_to_manifest(pid, proj) == 1
        locked = proj.load_manifest().characters["vocalist"].references["base"]
        assert locked.sheet is not None and set(locked.panels.keys()) == {
            "front",
            "three_quarter",
            "profile",
            "face",
        }
        monkeypatch.setattr(service, "load_templates", orig_load_templates)
        assert service.build_project_detail(pid).reference_panel_sources[locked.sheet] == {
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
        return _stub_seed_result(cand, kwargs.get("layout"))

    class _PassingPostCompJudge:
        def audit_post_composition_sheet(self, *_a: Any, **_kw: Any) -> VisionVerdict:
            return VisionVerdict(spec_match=0.94, artifact_free=0.93, character_match=0.95)

    monkeypatch.setattr(service, "_comfy_provider", lambda *a, **k: _FakeProvider())
    monkeypatch.setattr(
        service, "load_templates", lambda _p, _n: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: _PassingPostCompJudge())
    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)
    monkeypatch.setattr(
        mvd_reference,
        "audit_reference_sheet",
        lambda *_a, **_k: (
            True,
            VisionVerdict(spec_match=0.94, artifact_free=0.92, character_match=0.95),
        ),
    )
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))

    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={"title": "Preserve Verbatim", "music_style": "cinematic live action"},
        ).json()["id"]
        proj = service.open_project(pid)
        orig_front = _jpeg_with_exif_and_gps((320, 320), (235, 25, 25))
        front_file = [("files", ("front.jpg", orig_front, "image/jpeg"))]

        # 1. Default photorealistic + base wardrobe -> preserves original front + derived face!
        r_keep = _post_synth(
            tc, pid, {"character": "lead", "mode": "generate", "layout": "grid"}, front_file
        )
        assert r_keep.status_code == 200, r_keep.text
        preplan_keep = r_keep.json()["preplan_turnarounds"]["lead:base"]
        assert preplan_keep["mode"] == "generate" and preplan_keep["qc"]["passed"] is True
        assert preplan_keep["warnings"] == []
        assert preplan_keep["panel_sources"] == {
            "front": "original",
            "face": "original",
            "profile": "ai_generated",
            "three_quarter": "ai_generated",
        }
        fr, fg, fb = _mean_rgb(proj.path(preplan_keep["panels"]["front"]))
        cr, cg, cb = _mean_rgb(proj.path(preplan_keep["panels"]["face"]))
        assert fr > 220 and fg < 40 and fb < 40 and cr > 220 and cg < 40 and cb < 40
        _assert_no_exif_metadata(proj.path(preplan_keep["panels"]["front"]))
        _assert_no_exif_metadata(proj.path(preplan_keep["sheet"]))

        # 2. Explicit preserve_uploaded_angles=false -> restyles all 4 angles via AI!
        r_restyle = _post_synth(
            tc,
            pid,
            {
                "character": "lead",
                "mode": "generate",
                "preserve_uploaded_angles": "false",
                "layout": "grid",
            },
            front_file,
        )
        assert r_restyle.status_code == 200, r_restyle.text
        preplan_restyle = r_restyle.json()["preplan_turnarounds"]["lead:base"]
        assert all(src == "ai_generated" for src in preplan_restyle["panel_sources"].values())
        assert _mean_rgb(proj.path(preplan_restyle["panels"]["front"]))[0] < 210

        # 3. Replacing one AI panel with a real photo updates ONLY that panel to "original".
        r_rep = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"character": "lead", "state": "base", "angle": "profile"},
            files={"file": ("real_prof.png", _png_bytes((256, 256), (10, 220, 10)), "image/png")},
        )
        assert r_rep.status_code == 200, r_rep.text
        rep_sources = r_rep.json()["preplan_turnarounds"]["lead:base"]["panel_sources"]
        assert rep_sources["profile"] == "original" and rep_sources["front"] == "ai_generated"

        # 4. Non-base wardrobe override without explicit flag -> auto-restyles + warns!
        r_wardrobe = _post_synth(
            tc,
            pid,
            {
                "character": "lead",
                "state": "concert_jacket",
                "wardrobe": "metallic silver stage coat",
                "mode": "generate",
                "layout": "grid",
            },
            front_file,
        )
        assert r_wardrobe.status_code == 200, r_wardrobe.text
        preplan_wb = r_wardrobe.json()["preplan_turnarounds"]["lead:concert_jacket"]
        assert all(src == "ai_generated" for src in preplan_wb["panel_sources"].values())
        assert any("wardrobe" in w.lower() for w in preplan_wb["warnings"])

        # 5. Non-photorealistic project style without explicit flag -> auto-restyles + warns!
        pid_anime = tc.post(
            "/api/projects",
            json={"title": "Stylized Track", "music_style": "hand-painted 2D anime cel animation"},
        ).json()["id"]
        r_anime = _post_synth(
            tc, pid_anime, {"character": "lead", "mode": "generate", "layout": "grid"}, front_file
        )
        assert r_anime.status_code == 200, r_anime.text
        preplan_anime = r_anime.json()["preplan_turnarounds"]["lead:base"]
        assert all(src == "ai_generated" for src in preplan_anime["panel_sources"].values())
        assert any("non-photorealistic" in w.lower() for w in preplan_anime["warnings"])

        # 6. Explicit preserve_uploaded_angles=true on stylized project -> preserves + warns!
        r_anime_keep = _post_synth(
            tc,
            pid_anime,
            {
                "character": "lead",
                "mode": "generate",
                "preserve_uploaded_angles": "true",
                "layout": "grid",
            },
            front_file,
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
        _save_manifest(proj, "Postplan Multi", name="Jordan")

        # Direct mode post-plan: 2 real photos -> auto-derives face + sets all "original".
        r_direct = _post_multi(
            tc,
            pid,
            {"character": "lead", "mode": "direct", "angles": ["front", "profile"]},
            [
                (
                    "files",
                    ("front.jpg", _jpeg_with_exif_and_gps((320, 320), (220, 30, 30)), "image/jpeg"),
                ),
                _img_file("profile.png", (320, 320), (30, 180, 210)),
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
        monkeypatch.setattr(
            service.mvd_api,
            "seed_reference_from_photos",
            lambda project, _photos, **kw: _stub_seed_result(
                _write_four_color_grid(project.reference_dir / "lead_post_seed.png"),
                kw.get("layout"),
            ),
        )
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: object())
        monkeypatch.setattr(
            mvd_reference,
            "audit_reference_sheet",
            lambda *_a, **_k: (
                True,
                VisionVerdict(spec_match=0.95, artifact_free=0.94, character_match=0.95),
            ),
        )
        r_gen = _post_multi(
            tc,
            pid,
            {
                "character": "lead",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "preserve_uploaded_angles": "true",
            },
            [("files", ("front.png", _png_bytes((256, 256), (240, 20, 20)), "image/png"))],
        )
        assert r_gen.status_code == 200, r_gen.text
        locked_g = proj.load_manifest().characters["lead"].references["base"]
        assert locked_g.sheet is not None
        assert r_gen.json()["reference_panel_sources"][locked_g.sheet] == {
            "front": "original",
            "face": "original",
            "profile": "ai_generated",
            "three_quarter": "ai_generated",
        }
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
        img_file = [("files", ("front.png", _png_bytes(), "image/png"))]

        assert (
            _post_synth(tc, pid, {"mode": "direct", "character": "../escape"}, img_file).status_code
            == 400
        )
        assert (
            _post_synth(
                tc,
                pid,
                {"mode": "direct", "character": "lead"},
                [("files", ("c.png", b"bad", "image/png"))],
            ).status_code
            == 400
        )
        outside = tmp_path / "outside"
        outside.mkdir()
        preplan_root = proj.reference_dir / "preplan"
        preplan_root.mkdir(parents=True, exist_ok=True)
        (preplan_root / "lead").symlink_to(outside)
        assert (
            _post_synth(tc, pid, {"mode": "direct", "character": "lead"}, img_file).status_code
            == 403
        )
        assert not any(outside.iterdir())
        (preplan_root / "lead").unlink()

        monkeypatch.setattr(style_refs, "_MAX_IMAGE_UPLOAD_BYTES", 128)
        assert (
            _post_synth(tc, pid, {"mode": "direct", "character": "lead"}, img_file).status_code
            == 413
        )


def test_derive_face_closeup_panel_handles_extreme_aspects_modes_out_of_bounds_and_multi_face(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Face close-up handles extreme aspect ratios, image modes, bad bboxes, and multi-face."""
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], None))
    samples: list[tuple[tuple[int, int], str, int | tuple[int, ...]]] = [
        ((2000, 200), "RGB", (120, 80, 40)),
        ((200, 2000), "RGB", (120, 80, 40)),
        ((16, 16), "RGB", (120, 80, 40)),
        ((12, 12), "RGB", (120, 80, 40)),
        ((300, 300), "RGBA", (120, 80, 40, 128)),
        ((300, 300), "LA", (120, 128)),
        ((300, 300), "P", 120),
        ((300, 300), "CMYK", (10, 20, 30, 40)),
    ]
    for size, mode, color in samples:
        with Image.new(mode, size, color) as im, band_photo.derive_face_closeup_panel(im) as out:
            assert out.mode == "RGB" and out.width >= 8 and out.height >= 8 and not out.info

    with Image.new("RGB", (400, 400), (40, 40, 40)) as portrait:
        for bad_boxes in (
            [(-500, 100, -10, 200)],
            [(450, 100, 600, 250)],
            [(200, 200, 200, 200)],
            [(300, 300, 100, 100)],
        ):
            monkeypatch.setattr(
                band_photo, "detect_faces_in_image", lambda _im, b=bad_boxes: (b, None)
            )
            with band_photo.derive_face_closeup_panel(portrait) as out:
                assert out.size == (240, 240)

        monkeypatch.setattr(
            band_photo, "detect_faces_in_image", lambda _im: ([(-1000, -1000, 50, 50)], None)
        )
        with band_photo.derive_face_closeup_panel(portrait) as clamped:
            assert clamped.width < 120 and clamped.height < 120

        monkeypatch.setattr(
            band_photo,
            "detect_faces_in_image",
            lambda _im: ([(0, 0, 0, 0), (10, 10, 40, 40), (150, 120, 250, 220)], None),
        )
        with band_photo.derive_face_closeup_panel(portrait) as multi:
            assert multi.size == (190, 200)

        for x in range(160, 240):
            for y in range(160, 240):
                portrait.putpixel((x, y), (250, 210, 90))
        monkeypatch.setattr(
            band_photo,
            "detect_faces_in_image",
            lambda _im: ([(10, 10, 90, 90), (160, 160, 240, 240)], None),
        )
        with band_photo.derive_face_closeup_panel(portrait) as central:
            assert central.getpixel((central.width // 2, central.height // 2)) == (250, 210, 90)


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
        r_side = _post_synth(
            tc,
            pid,
            {"mode": "direct", "character": "lead", "angles": ["front", "side"]},
            [
                _img_file("front.png", (240, 240), (220, 30, 30)),
                _img_file("side.png", (240, 240), (30, 200, 220)),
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
            storage_any: Any = p.storage
            storage_any.push_file = lambda rel: pushed_rels.append(str(rel))
            storage_any.delete_object = lambda rel: deleted_rels.append(str(rel))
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
        r_direct_clear = _post_synth(
            tc,
            pid,
            {
                "mode": "direct",
                "character": "lead",
                "layout": "headless_3panel",
                "angles": ["front", "side"],
            },
            [
                _img_file("front.png", (240, 240), (220, 30, 30)),
                _img_file("side.png", (240, 240), (30, 200, 220)),
            ],
        )
        assert r_direct_clear.status_code == 200, r_direct_clear.text
        assert not qc_a.exists() and not qc_b.exists()
        assert any(rel.endswith(".png.qc.json") for rel in deleted_rels)
        assert any(
            rel.endswith(".qc.json") and not rel.endswith(".png.qc.json") for rel in deleted_rels
        )
        assert set(r_direct_clear.json()["preplan_turnarounds"]["lead:base"]["panels"].keys()) == {
            "front",
            "side",
        }

        monkeypatch.setattr(service, "open_project", orig_open)

        # 4. Bind preplan 'side' to manifest cleanly, then verify unlabeled post-plan direct upload!
        _save_manifest(proj, "QA Edge Track")
        assert service.apply_staged_portraits_to_manifest(pid, proj) == 1
        assert set(proj.load_manifest().characters["lead"].references["base"].panels.keys()) == {
            "front",
            "side",
        }

        r_unlabeled = _post_multi(
            tc,
            pid,
            {"character": "lead", "mode": "direct"},
            [
                _img_file("p1.png", (200, 200), (230, 30, 30)),
                _img_file("p2.png", (200, 200), (30, 30, 230)),
            ],
        )
        assert r_unlabeled.status_code == 200, r_unlabeled.text
        locked = proj.load_manifest().characters["lead"].references["base"]
        assert locked.sheet is not None and set(locked.panels.keys()) == {
            "front",
            "profile",
            "face",
        }
        assert r_unlabeled.json()["reference_panel_sources"][locked.sheet] == {
            "front": "original",
            "profile": "original",
            "face": "original",
        }


def test_style_detection_generalized_negations_word_boundaries_and_variants() -> None:
    """Turnaround realism check delegates to mvdirector's typed-first canonical helper."""
    for realistic_text in (
        "cinematic live action 35mm film",
        "photorealistic live-action, no anime, not cartoon",
        "avoid 3d render and non-cartoon look, gritty documentary",
        "realistic thriller, gritty live-action — not a puppet look",
    ):
        preserve, warnings = service._resolve_preserve_uploaded_angles(
            requested=None,
            clean_state=None,
            clean_wardrobe=None,
            style_texts=[realistic_text],
        )
        assert preserve is True, realistic_text
        assert warnings == [], realistic_text

    for stylized_text in (
        "stop-motion claymation feature",
        "hand-painted watercolor fable",
        "stylized 3d render musical",
        "anime cel animation cyberpunk",
    ):
        preserve, warnings = service._resolve_preserve_uploaded_angles(
            requested=None,
            clean_state=None,
            clean_wardrobe=None,
            style_texts=[stylized_text],
        )
        assert preserve is False, stylized_text
        assert warnings, stylized_text

    # Typed is_realistic_style always takes strict precedence over prose.
    preserve_typed_false, _ = service._resolve_preserve_uploaded_angles(
        requested=None,
        clean_state=None,
        clean_wardrobe=None,
        style_texts=["35mm documentary"],
        is_realistic_style=False,
    )
    assert preserve_typed_false is False
    preserve_typed_true, _ = service._resolve_preserve_uploaded_angles(
        requested=None,
        clean_state=None,
        clean_wardrobe=None,
        style_texts=["anime watercolor"],
        is_realistic_style=True,
    )
    assert preserve_typed_true is True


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

        r = _post_synth(
            tc,
            pid,
            {"mode": "direct", "character": "lead", "angles": ["front", "profile"]},
            [
                ("files", ("front.jpg", rich_jpg, "image/jpeg")),
                ("files", ("prof.png", rich_png, "image/png")),
            ],
        )
        assert r.status_code == 200, r.text
        pre = r.json()["preplan_turnarounds"]["lead:base"]
        with (
            Image.open(proj.path(pre["panels"]["front"])) as f_im,
            Image.open(proj.path(pre["panels"]["profile"])) as p_im,
        ):
            assert f_im.size == (150, 300) and p_im.size == (150, 300)
        for rel in (pre["sheet"], *pre["panels"].values()):
            raw = proj.path(rel).read_bytes()
            assert set(_png_chunks(raw)) <= {"IHDR", "IDAT", "IEND"}
            assert not any(
                s in raw
                for s in (
                    b"SecretTextMeta",
                    b"SecretItxtMeta",
                    b"SecretPngExif",
                    b"SecretJpgMake",
                    b"SECRET_ICC",
                    b"SecretXMP",
                )
            )

        one_img = [_img_file("a.png")]
        assert (
            _post_synth(
                tc,
                pid,
                {"mode": "direct", "angles": ["front", "front"]},
                [_img_file("a.png"), _img_file("b.png")],
            ).status_code
            == 400
        )
        assert _post_synth(tc, pid, {"mode": "bogus"}, one_img).status_code == 422
        assert (
            _post_synth(tc, pid, {"mode": "direct", "angles": ["../etc"]}, one_img).status_code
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
            return _post_synth(
                tc,
                pid_stress,
                {"mode": "direct", "character": f"member_{idx}", "angles": ["front", "profile"]},
                [
                    ("files", (f"f{idx}.png", img, "image/png")),
                    ("files", (f"p{idx}.png", img, "image/png")),
                ],
            ).status_code

        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(_upload_slot, range(8)))
        assert statuses == [200] * 8 and (time.monotonic() - t0) < 10.0
        assert len(tc.get(f"/api/projects/{pid_stress}").json()["preplan_turnarounds"]) == 8


def test_compose_turnaround_sheet_layouts_roundtrip_and_unlabeled_six_photo_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """grid/row/columns sheets match split_sheet & _ASPECT_RANGE; 6+ keeps sheet."""
    from mvdirector.config import ReferenceConfig

    palette = {
        "front": (230, 30, 30),
        "profile": (30, 210, 40),
        "three_quarter": (30, 60, 230),
        "face": (235, 190, 20),
        "back": (190, 30, 220),
    }
    cases: list[
        tuple[Literal["row", "grid", "columns", "headless_3panel"], bool, tuple[str, ...]]
    ] = [
        ("grid", False, mvd_reference.PANEL_NAMES),
        ("grid", True, mvd_reference.SEED_GRID_PANEL_NAMES),
        ("row", False, mvd_reference.PANEL_NAMES),
        ("columns", False, mvd_reference.COLUMNS_PANEL_NAMES),
    ]
    for layout, include_back, expected_names in cases:
        imgs = {name: Image.new("RGB", (256, 256), palette[name]) for name in expected_names}
        try:
            with service._compose_turnaround_sheet_from_panels(
                imgs,
                layout=layout,
                config=ReferenceConfig(layout=layout),
                include_back=include_back,
            ) as sheet:
                low, high = mvd_reference._ASPECT_RANGE[layout]
                assert low <= (sheet.width / sheet.height) <= high
                pnames = (
                    mvd_reference.SEED_GRID_PANEL_NAMES
                    if (layout == "grid" and include_back)
                    else None
                )
                split = mvd_reference.split_sheet(sheet, layout, 0.04, panel_names=pnames)
                assert tuple(split.keys()) == expected_names
                for ang in expected_names:
                    px = split[ang].getpixel((split[ang].width // 2, split[ang].height // 2))
                    assert isinstance(px, tuple)
                    for ch_got, ch_exp in zip(px, palette[ang], strict=True):
                        assert abs(ch_got - ch_exp) <= 5, f"{layout}/{ang}: {px} != {palette[ang]}"
        finally:
            for im in imgs.values():
                im.close()

    # Post-plan direct mode with 6 unlabeled photos keeps mvdirector's 6-photo composite sheet!
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Six Photo Direct"}).json()["id"]
        proj = service.open_project(pid)
        _save_manifest(proj, "Six Photo Direct")
        files = [_img_file(f"p{i}.png", (200, 200), (30 * i, 120, 200)) for i in range(1, 7)]
        r6 = _post_multi(tc, pid, {"character": "lead", "mode": "direct"}, files)
        assert r6.status_code == 200, r6.text
        locked = proj.load_manifest().characters["lead"].references["base"]
        assert locked.sheet is not None
        with Image.open(proj.path(locked.sheet)) as sh:
            # 6 photos -> 3x2 grid = (1536, 1024), NOT overwritten with 2x2 (1024, 1024)!
            assert sh.size == (1536, 1024)


def test_lock_reference_sheet_resets_panel_sources_and_commit_band_members_marks_originals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """lock_reference_sheet resets stale provenance; commit_band_members marks originals."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Lock & Band Provenance"}).json()["id"]
        proj = service.open_project(pid)
        _save_manifest(proj, "Lock & Band Provenance")
        # 1. Start with direct original panels -> panel_sources all "original".
        monkeypatch.setattr(band_photo, "detect_faces_in_image", lambda _im: ([], "fallback"))
        r_dir = _post_multi(
            tc,
            pid,
            {"character": "lead", "mode": "direct", "angles": ["front", "profile"]},
            [
                _img_file("f.png", (200, 200), (220, 30, 30)),
                _img_file("p.png", (200, 200), (30, 180, 220)),
            ],
        )
        assert r_dir.status_code == 200
        sheet_rel = proj.load_manifest().characters["lead"].references["base"].sheet
        assert sheet_rel is not None
        assert r_dir.json()["reference_panel_sources"][sheet_rel]["front"] == "original"

        # 2. Lock an AI candidate sheet (matching default 'row' layout) -> resets to "ai_generated"!
        ai_cand = _write_four_color_grid(proj.reference_dir / "lead_ai_cand.png", size=(2048, 512))
        r_lock = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": proj.rel(ai_cand), "character": "lead"},
        )
        assert r_lock.status_code == 200, r_lock.text
        locked_sheet = proj.load_manifest().characters["lead"].references["base"].sheet
        assert locked_sheet is not None
        locked_sources = r_lock.json()["reference_panel_sources"][locked_sheet]
        assert locked_sources and all(v == "ai_generated" for v in locked_sources.values())

        # 3. commit_band_members marks each member's front & auto-cropped face as "original"!
        monkeypatch.setattr(
            band_photo, "detect_faces_in_image", lambda _im: ([(60, 40, 120, 100)], None)
        )
        r_det = tc.post(
            f"/api/projects/{pid}/references/detect-members",
            files={"file": ("band.png", _png_bytes((600, 300), (140, 100, 180)), "image/png")},
        )
        assert r_det.status_code == 200, r_det.text
        upload_id = r_det.json()["upload_id"]
        r_com = tc.post(
            f"/api/projects/{pid}/references/commit-members",
            json={
                "upload_id": upload_id,
                "members": [
                    {
                        "id": "singer",
                        "name": "Singer",
                        "crop_box": {"x1": 0, "y1": 0, "x2": 280, "y2": 280},
                    },
                    {
                        "id": "bassist",
                        "name": "Bassist",
                        "crop_box": {"x1": 300, "y1": 0, "x2": 580, "y2": 280},
                    },
                ],
            },
        )
        assert r_com.status_code == 200, r_com.text
        detail_sources = r_com.json()["reference_panel_sources"]
        manifest_after = proj.load_manifest()
        for cid in ("singer", "bassist"):
            ref = manifest_after.characters[cid].references["base"]
            assert ref.sheet is not None
            assert detail_sources[ref.sheet]["front"] == "original"
            assert detail_sources[ref.sheet]["face"] == "original"
