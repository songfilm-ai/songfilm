# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""SF-74 tests: model-agnostic neutral-grey cutout preprocessing & SF-54 verbatim preservation."""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from mvdirector.models import (
    Character,
    Manifest,
    PropDesign,
    VisualBible,
)
from mvdirector.project import Project
from PIL import Image

from songfilm_api import service
from songfilm_api.config import Settings, set_settings
from songfilm_api.db import init_db
from songfilm_api.extensions import RequestContext, SongFilmExtensions, set_extensions
from songfilm_api.main import create_app

_mvd_cutout = pytest.importorskip(
    "mvdirector.generation.cutout",
    reason="requires mvdirector#287 cutout module",
)
NEUTRAL_GREY_RGB: tuple[int, int, int] = _mvd_cutout.NEUTRAL_GREY_RGB
derived_cutout_path = _mvd_cutout.derived_cutout_path


class _StubCutoutHook:
    """Deterministic model-agnostic hook isolating center foreground onto transparent RGBA."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: int = 0

    def remove_background(
        self,
        image: Image.Image,
        *,
        background_rgb: tuple[int, int, int] = NEUTRAL_GREY_RGB,
    ) -> Image.Image:
        del background_rgb
        self.calls += 1
        if self.fail:
            raise RuntimeError("simulated cutout backend offline")
        w, h = image.size
        arr = np.asarray(image.convert("RGBA"), dtype=np.uint8).copy()
        alpha = np.zeros((h, w), dtype=np.uint8)
        alpha[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4] = 255
        arr[:, :, 3] = alpha
        return Image.fromarray(arr, mode="RGBA")


class _StubResolver:
    def __init__(self, hook: _StubCutoutHook | None) -> None:
        self.hook = hook

    def resolve(
        self,
        project_id: str,
        project: Project,
        *,
        demo_mode: bool,
        ctx: RequestContext,
    ) -> _StubCutoutHook | None:
        del project_id, project, demo_mode, ctx
        return self.hook


def _make_cluttered_png(
    size: tuple[int, int] = (160, 160),
    *,
    center_rgb: tuple[int, int, int] = (210, 40, 40),
    seed: int = 74,
    with_exif: bool = False,
) -> bytes:
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 256, size=(size[1], size[0], 3), dtype=np.uint8)
    h, w = size[1], size[0]
    arr[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4] = center_rgb
    img = Image.fromarray(arr, mode="RGB")
    buf = io.BytesIO()
    if with_exif:
        exif = Image.Exif()
        exif[0x010F] = "PrivateCamera"
        img.save(buf, format="JPEG", exif=exif.tobytes())
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _make_plain_png(size: tuple[int, int] = (160, 160)) -> bytes:
    arr = np.full((size[1], size[0], 3), 235, dtype=np.uint8)
    arr[40:120, 50:110] = (180, 130, 100)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path, _StubCutoutHook]]:
    settings = Settings(data_dir=tmp_path / "data")
    set_settings(settings)
    hook = _StubCutoutHook()
    set_extensions(SongFilmExtensions(background_removal_resolver=_StubResolver(hook)))
    init_db()
    app = create_app()
    try:
        yield TestClient(app), settings.projects_dir, hook
    finally:
        set_extensions(None)


def _create_planned_project(client: TestClient, projects_dir: Path) -> tuple[str, Path]:
    created = client.post(
        "/api/projects",
        json={"title": "Cutout Song", "demo_mode": True},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    proj_root = projects_dir / pid
    project = Project.open(proj_root)
    lead = Character(name="Lead Singer", appearance="singer in jacket")
    manifest = Manifest(
        title="Cutout Song",
        duration=12.0,
        fps=24,
        character=lead,
        characters={"lead": lead},
        visual_bible=VisualBible(
            style="cinematic live action",
            props=[PropDesign(id="guitar", name="Vintage Guitar", description="electric guitar")],
        ),
        shots=[],
    )
    project.state.save_manifest(manifest)
    return pid, proj_root


# ------------------------------------------------------------------ 1. Single & Multi Uploads


def test_single_portrait_upload_preserves_original_and_writes_derived_cutout(
    env: tuple[TestClient, Path, _StubCutoutHook],
) -> None:
    client, projects_dir, hook = env
    pid, proj_root = _create_planned_project(client, projects_dir)
    jpeg_bytes = _make_cluttered_png(center_rgb=(200, 30, 30), with_exif=True)

    res = client.post(
        f"/api/projects/{pid}/references/upload",
        files={"file": ("portrait.jpg", jpeg_bytes, "image/jpeg")},
        data={"character": "lead", "single": "true", "clean_background": "true"},
    )
    assert res.status_code == 200, res.text
    detail = res.json()
    assert hook.calls == 1

    sheet_rel = detail["manifest"]["characters"]["lead"]["references"]["base"]["sheet"]
    assert detail["reference_panel_sources"][sheet_rel]["front"] == "original"
    assert sheet_rel in detail["reference_cutouts"]
    cutout_rel = detail["reference_cutouts"][sheet_rel]
    assert "/cutouts/" in cutout_rel and cutout_rel.endswith("_cutout.png")

    orig_path = proj_root / sheet_rel
    cutout_path = proj_root / cutout_rel
    assert orig_path.is_file() and cutout_path.is_file()
    assert cutout_path == derived_cutout_path(orig_path)

    with Image.open(orig_path) as orig_img, Image.open(cutout_path) as cut_img:
        assert not orig_img.info.get("exif")
        assert not cut_img.info.get("exif")
        # Original retains cluttered border pixel (not flat #EBEBEB); cutout is flat #EBEBEB.
        assert orig_img.getpixel((0, 0)) != NEUTRAL_GREY_RGB
        assert cut_img.getpixel((0, 0)) == NEUTRAL_GREY_RGB
        # Foreground center preserved in cutout.
        center_px = cut_img.getpixel((80, 80))
        assert isinstance(center_px, tuple) and len(center_px) >= 3
        assert center_px[0] > 150 and center_px[1] < 80 and center_px[2] < 80

    # Cutout file is servable through the standard project files endpoint.
    served = client.get(f"/api/projects/{pid}/files/{cutout_rel}")
    assert served.status_code == 200

    # Re-uploading with clean_background=false clears any stale cutout.
    res_plain = client.post(
        f"/api/projects/{pid}/references/upload",
        files={"file": ("plain.png", _make_plain_png(), "image/png")},
        data={"character": "lead", "single": "true", "clean_background": "false"},
    )
    assert res_plain.status_code == 200, res_plain.text
    assert not cutout_path.exists()
    assert sheet_rel not in res_plain.json()["reference_cutouts"]


def test_multi_photo_direct_and_preplan_promotion_preserve_originals_and_cutouts(
    env: tuple[TestClient, Path, _StubCutoutHook],
) -> None:
    client, projects_dir, hook = env

    # Pre-plan Stage 1 direct multi-angle turnaround with clean_background=true.
    created = client.post("/api/projects", json={"title": "Preplan Cutout", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    proj_root = projects_dir / pid

    front_png = _make_cluttered_png(center_rgb=(210, 40, 40), seed=1)
    profile_png = _make_cluttered_png(center_rgb=(40, 210, 40), seed=2)
    res = client.post(
        f"/api/projects/{pid}/references/synthesize-turnaround",
        files=[
            ("files", ("front.png", front_png, "image/png")),
            ("files", ("profile.png", profile_png, "image/png")),
        ],
        data={
            "angles": ["front", "profile"],
            "character": "lead",
            "mode": "direct",
            "clean_background": "true",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert hook.calls == 2  # Auto-derived face panel reuses front cutout without a 3rd call!
    preplan = body["preplan_turnarounds"]["lead:base"]
    assert preplan["panel_sources"]["front"] == "original"
    assert preplan["panel_sources"]["profile"] == "original"
    assert preplan["panel_sources"]["face"] == "original"
    for ang in ("front", "profile", "face"):
        panel_rel = preplan["panels"][ang]
        assert panel_rel in preplan["cutouts"]
        assert panel_rel in body["reference_cutouts"]
        with Image.open(proj_root / preplan["cutouts"][panel_rel]) as cut_img:
            assert cut_img.getpixel((0, 0)) == NEUTRAL_GREY_RGB

    # Replace profile panel with clean_background=false -> clears profile cutout only.
    rep = client.post(
        f"/api/projects/{pid}/references/replace-panel",
        files={"file": ("profile_new.png", _make_plain_png(), "image/png")},
        data={"angle": "profile", "character": "lead", "clean_background": "false"},
    )
    assert rep.status_code == 200, rep.text
    preplan_after = rep.json()["preplan_turnarounds"]["lead:base"]
    assert preplan_after["panels"]["front"] in preplan_after["cutouts"]
    assert preplan_after["panels"]["profile"] not in preplan_after["cutouts"]

    # Promote pre-plan turnaround into a newly created manifest -> front/face cutouts promoted!
    project = Project.open(proj_root)
    lead = Character(name="Lead", appearance="performer")
    project.state.save_manifest(
        Manifest(
            title="Preplan Cutout",
            duration=8.0,
            fps=24,
            character=lead,
            characters={"lead": lead},
            visual_bible=VisualBible(style="live action"),
            shots=[],
        )
    )
    applied = service.apply_staged_portraits_to_manifest(pid, project)
    assert applied == 1
    detail = service.build_project_detail(pid)
    locked_panels = detail.manifest.characters["lead"].references["base"].panels  # type: ignore[union-attr]
    assert locked_panels["front"] in detail.reference_cutouts
    assert locked_panels["face"] in detail.reference_cutouts
    assert locked_panels["profile"] not in detail.reference_cutouts


# ------------------------------------------------------------------ 2. Band Photo Splitter


def test_band_photo_detect_recommends_cutout_and_commit_applies_per_member(
    env: tuple[TestClient, Path, _StubCutoutHook],
) -> None:
    client, projects_dir, hook = env
    pid, proj_root = _create_planned_project(client, projects_dir)

    plain_detect = client.post(
        f"/api/projects/{pid}/references/detect-members",
        files={"file": ("studio_band.png", _make_plain_png((320, 200)), "image/png")},
    )
    assert plain_detect.status_code == 200, plain_detect.text
    assert plain_detect.json()["recommend_clean_background"] is False

    cluttered_detect = client.post(
        f"/api/projects/{pid}/references/detect-members",
        files={"file": ("stage_band.png", _make_cluttered_png((320, 200), seed=99), "image/png")},
    )
    assert cluttered_detect.status_code == 200, cluttered_detect.text
    detect_json = cluttered_detect.json()
    assert detect_json["recommend_clean_background"] is True

    commit = client.post(
        f"/api/projects/{pid}/references/commit-members",
        json={
            "upload_id": detect_json["upload_id"],
            "clean_background": True,
            "members": [
                {
                    "id": "lead",
                    "name": "Lead Singer",
                    "crop_box": {"x1": 10, "y1": 10, "x2": 150, "y2": 190},
                    "is_primary": True,
                },
                {
                    "id": "bassist",
                    "name": "Bassist",
                    "crop_box": {"x1": 160, "y1": 10, "x2": 310, "y2": 190},
                    "is_primary": False,
                },
            ],
        },
    )
    assert commit.status_code == 200, commit.text
    detail = commit.json()
    assert hook.calls == 2
    for cid in ("lead", "bassist"):
        sheet_rel = detail["manifest"]["characters"][cid]["references"]["base"]["sheet"]
        assert detail["reference_panel_sources"][sheet_rel]["front"] == "original"
        assert sheet_rel in detail["reference_cutouts"]
        with Image.open(proj_root / detail["reference_cutouts"][sheet_rel]) as cut_img:
            assert cut_img.getpixel((0, 0)) == NEUTRAL_GREY_RGB


# ------------------------------------------------------------------ 3. Prop Lock & Fallback


def test_prop_lock_cutout_and_graceful_fallback_when_backend_unavailable(
    env: tuple[TestClient, Path, _StubCutoutHook],
) -> None:
    client, projects_dir, _ = env
    pid, proj_root = _create_planned_project(client, projects_dir)

    cand = proj_root / "assets" / "props" / "guitar_cand.png"
    cand.parent.mkdir(parents=True, exist_ok=True)
    cand.write_bytes(_make_cluttered_png(center_rgb=(50, 50, 220), seed=55))

    res = client.post(
        f"/api/projects/{pid}/props/lock",
        json={
            "image_path": "assets/props/guitar_cand.png",
            "prop": "guitar",
            "clean_background": True,
        },
    )
    assert res.status_code == 200, res.text
    detail = res.json()
    prop_plate = detail["manifest"]["visual_bible"]["props"][0]["plate"]
    assert prop_plate == "assets/props/guitar.png"
    assert prop_plate in detail["reference_cutouts"]
    with (
        Image.open(proj_root / prop_plate) as orig_img,
        Image.open(proj_root / detail["reference_cutouts"][prop_plate]) as cut_img,
    ):
        assert orig_img.getpixel((0, 0)) != NEUTRAL_GREY_RGB
        assert cut_img.getpixel((0, 0)) == NEUTRAL_GREY_RGB

    # Backend failure must fall back gracefully without failing upload or corrupting original.
    set_extensions(
        SongFilmExtensions(background_removal_resolver=_StubResolver(_StubCutoutHook(fail=True)))
    )
    created2 = client.post("/api/projects", json={"title": "Fallback Song", "demo_mode": True})
    pid2 = created2.json()["id"]
    fallback_res = client.post(
        f"/api/projects/{pid2}/references/synthesize-turnaround",
        files=[("files", ("front.png", _make_cluttered_png(), "image/png"))],
        data={
            "angles": ["front"],
            "character": "lead",
            "mode": "direct",
            "clean_background": "true",
        },
    )
    assert fallback_res.status_code == 200, fallback_res.text
    fb_body = fallback_res.json()
    fb_preplan = fb_body["preplan_turnarounds"]["lead:base"]
    assert fb_preplan["panel_sources"]["front"] == "original"
    assert fb_preplan["cutouts"] == {}
    assert any("Background cleanup was unavailable" in w for w in fb_preplan["warnings"])
    assert (projects_dir / pid2 / fb_preplan["panels"]["front"]).is_file()


def test_stateless_remote_cutout_deletion_and_symlink_cutout_dir_blocked(
    env: tuple[TestClient, Path, _StubCutoutHook],
    tmp_path: Path,
) -> None:
    from songfilm_api import cutouts as sf_cutouts

    client, projects_dir, _ = env
    pid, proj_root = _create_planned_project(client, projects_dir)
    project = Project.open(proj_root)

    # Stateless worker case: remote cutout deleted even when local cutout does not exist.
    deleted_rels: list[str] = []

    class _RecordingStorage:
        def delete_object(self, rel: str) -> None:
            deleted_rels.append(rel)

    project.storage = _RecordingStorage()  # type: ignore[assignment]
    sheet = proj_root / "assets" / "reference" / "lead_base_sheet.png"
    sheet.parent.mkdir(parents=True, exist_ok=True)
    sheet.write_bytes(_make_plain_png())
    assert not derived_cutout_path(sheet).exists()
    sf_cutouts.sync_asset_cutout(project, sheet, None)
    assert deleted_rels == ["assets/reference/cutouts/lead_base_sheet_cutout.png"]

    # Stateless worker case: locking or uploading a multi-panel sheet clears remote cutouts
    # for both the sheet and every split panel even when no local cutout files exist.
    deleted_rels.clear()
    row_sheet = proj_root / "assets" / "reference" / "lead_cand_row.png"
    row_sheet.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1024, 256), (235, 235, 235)).save(row_sheet)
    orig_open_project = service.open_project

    class _PushableRecordingStorage(_RecordingStorage):
        def push(self) -> None:
            return None

        def push_file(self, rel: str) -> None:
            del rel

        def pull(self, *, skip_manifest: bool = False) -> None:
            del skip_manifest

    def _open_with_pushable_storage(project_id: str, *, read_only: bool = False) -> Project:
        proj = orig_open_project(project_id, read_only=read_only)
        proj.storage = _PushableRecordingStorage()  # type: ignore[assignment]
        return proj

    service.open_project = _open_with_pushable_storage  # type: ignore[assignment]
    try:
        lock_res = client.post(
            f"/api/projects/{pid}/references/lock",
            json={
                "image_path": "assets/reference/lead_cand_row.png",
                "character": "lead",
                "single": False,
            },
        )
        assert lock_res.status_code == 200, lock_res.text
        assert "assets/reference/cutouts/lead_base_sheet_cutout.png" in deleted_rels
        assert "assets/reference/lead_base/cutouts/lead_base_front_cutout.png" in deleted_rels
        assert "assets/reference/lead_base/cutouts/lead_base_face_cutout.png" in deleted_rels

        deleted_rels.clear()
        buf_row = io.BytesIO()
        Image.new("RGB", (1024, 256), (235, 235, 235)).save(buf_row, format="PNG")
        up_row = client.post(
            f"/api/projects/{pid}/references/upload",
            files={"file": ("sheet.png", buf_row.getvalue(), "image/png")},
            data={"character": "lead", "single": "false", "clean_background": "false"},
        )
        assert up_row.status_code == 200, up_row.text
        assert "assets/reference/cutouts/lead_base_sheet_cutout.png" in deleted_rels
        assert "assets/reference/lead_base/cutouts/lead_base_front_cutout.png" in deleted_rels
        assert "assets/reference/lead_base/cutouts/lead_base_face_cutout.png" in deleted_rels
    finally:
        service.open_project = orig_open_project  # type: ignore[assignment]

    # Symlinked cutouts/ directory must be blocked when promoting preplan cutouts.
    outside = tmp_path / "escape_dir"
    outside.mkdir()
    cut_dir = proj_root / "assets" / "reference" / "cutouts"
    cut_dir.symlink_to(outside)
    assert (
        sf_cutouts.lookup_derived_cutout_rel(project, "assets/reference/lead_base_sheet.png")
        is None
    )
