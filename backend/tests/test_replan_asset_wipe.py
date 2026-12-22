# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for wiping stale plan-derived assets when regenerating a plan."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from PIL import Image

from songfilm_api import service


def _wav_bytes(duration_s: float = 8.0, sr: int = 22050) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def _png_bytes(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


def _create_planned_demo_project(client: TestClient, title: str) -> tuple[str, Path]:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Atmospheric indie rock",
            "director_guidance": "Rain-slicked train platform at twilight",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])
    prep = client.post(
        f"/api/projects/{pid}/prepare",
        files={"file": ("track.wav", _wav_bytes(8.0), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text
    planned = client.post(f"/api/projects/{pid}/plan", json={"async_mode": False})
    assert planned.status_code == 200, planned.text
    root = service.open_project(pid, read_only=True).root
    return pid, root


def _seed_derived_and_preserved_assets(root: Path) -> None:
    png = _png_bytes()
    for rel in (
        "assets/reference/lead_default_candidate_1.png",
        "assets/reference/lead_front.png",
        "assets/reference/framing_packs/lead/default/pack.json",
        "assets/reference/group_uploads/band_01.png",
        "assets/references/legacy_sheet.png",
        "assets/plates/station_platform_candidate_1.png",
        "assets/props/vintage_lantern_candidate_1.png",
        "assets/stills/s001_v1.png",
        "assets/videos/s001_v1.mp4",
        "assets/draft_grids/grid_01.png",
        "assets/end_frames/s001_end.png",
        "assets/masks/s001_mask.png",
        "assets/audio_slices/s001.wav",
        "assets/sfx/s001.wav",
        "assets/cache/context/s001.mp4",
        "assets/qc/face_crops/s001.png",
        "assets/prompt_outcomes.jsonl",
        "shorts.json",
        ".songfilm_still_choices.json",
        "output/final.mp4",
        "shorts/short_01.mp4",
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(png if rel.endswith(".png") else b"derived-data")

    # User inputs & project-level branding that must survive any re-plan
    for rel, payload in (
        ("inputs/style_refs/mood_01.png", png),
        ("assets/album_cover.png", png),
        ("assets/watermark_logo.png", png),
        ("assets/grade_ref.png", png),
        ("assets/style/palette_ref.png", png),
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(payload)


def test_full_replan_wipes_cast_plates_props_and_shots_but_preserves_inputs_and_branding(
    client: TestClient,
) -> None:
    pid, root = _create_planned_demo_project(client, "Full Replan Asset Wipe")
    _seed_derived_and_preserved_assets(root)

    before = client.get(f"/api/projects/{pid}").json()
    assert before["reference_candidates"]
    assert before["plate_candidates"]
    assert before["prop_candidates"]

    replanned = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "phase": "full", "async_mode": False},
    )
    assert replanned.status_code == 200, replanned.text
    body = replanned.json()

    # Candidate galleries must be empty immediately after full regeneration.
    assert body["reference_candidates"] == []
    assert body["plate_candidates"] == []
    assert body["prop_candidates"] == []

    # Derived cast/set/prop/shot/render files must be gone from disk.
    for rel in (
        "assets/reference/lead_default_candidate_1.png",
        "assets/reference/lead_front.png",
        "assets/reference/framing_packs/lead/default/pack.json",
        "assets/reference/group_uploads/band_01.png",
        "assets/references/legacy_sheet.png",
        "assets/plates/station_platform_candidate_1.png",
        "assets/props/vintage_lantern_candidate_1.png",
        "assets/stills/s001_v1.png",
        "assets/videos/s001_v1.mp4",
        "assets/draft_grids/grid_01.png",
        "assets/end_frames/s001_end.png",
        "assets/masks/s001_mask.png",
        "assets/audio_slices/s001.wav",
        "assets/sfx/s001.wav",
        "assets/cache/context/s001.mp4",
        "assets/qc/face_crops/s001.png",
        "assets/prompt_outcomes.jsonl",
        "shorts.json",
        ".songfilm_still_choices.json",
        "output/final.mp4",
        "shorts/short_01.mp4",
    ):
        assert not (root / rel).exists(), f"Expected stale derived asset {rel} to be wiped"

    # User inputs, project config, analysis, and branding art must remain intact.
    for rel in (
        "project.yaml",
        "analysis.json",
        "inputs/mix.wav",
        "inputs/style_refs/mood_01.png",
        "assets/album_cover.png",
        "assets/watermark_logo.png",
        "assets/grade_ref.png",
        "assets/style/palette_ref.png",
    ):
        assert (root / rel).is_file(), f"Expected preserved project input {rel} to remain"


def test_treatment_replan_wipes_world_assets_and_shots_replan_preserves_world_assets(
    client: TestClient,
) -> None:
    pid, root = _create_planned_demo_project(client, "Phase Selective Wipe")
    _seed_derived_and_preserved_assets(root)

    # phase="shots" (Apply Story to Shots) keeps cast/plates/props, wipes shot/render assets.
    shots_res = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "phase": "shots", "async_mode": False},
    )
    assert shots_res.status_code == 200, shots_res.text
    shots_body = shots_res.json()
    assert (root / "assets/reference/lead_default_candidate_1.png").is_file()
    assert (root / "assets/plates/station_platform_candidate_1.png").is_file()
    assert (root / "assets/props/vintage_lantern_candidate_1.png").is_file()
    assert shots_body["reference_candidates"]
    assert shots_body["plate_candidates"]
    assert shots_body["prop_candidates"]
    assert not (root / "assets/stills/s001_v1.png").exists()
    assert not (root / "assets/videos/s001_v1.mp4").exists()
    assert not (root / "output/final.mp4").exists()

    # phase="treatment" (Rethink Story) wipes cast/plates/props too.
    treat_res = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "phase": "treatment", "async_mode": False},
    )
    assert treat_res.status_code == 200, treat_res.text
    treat_body = treat_res.json()
    assert treat_body["reference_candidates"] == []
    assert treat_body["plate_candidates"] == []
    assert treat_body["prop_candidates"] == []
    assert not (root / "assets/reference/lead_default_candidate_1.png").exists()
    assert not (root / "assets/plates/station_platform_candidate_1.png").exists()
    assert not (root / "assets/props/vintage_lantern_candidate_1.png").exists()
    assert (root / "assets/album_cover.png").is_file()


def test_failed_and_reused_plans_never_wipe_existing_assets(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, root = _create_planned_demo_project(client, "Safe Replan Guard")
    # Seed only derived assets (do not mutate inputs/style_refs after initial plan so
    # force=False hits the unchanged-plan reuse path).
    png = _png_bytes()
    for rel in (
        "assets/reference/lead_default_candidate_1.png",
        "assets/plates/station_platform_candidate_1.png",
        "assets/stills/s001_v1.png",
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(png)

    # 1. Reused plan (force=False with unchanged inputs) must keep existing assets.
    reused = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": False, "phase": "full", "async_mode": False},
    )
    assert reused.status_code == 200, reused.text
    assert (root / "assets/reference/lead_default_candidate_1.png").is_file()
    assert (root / "assets/plates/station_platform_candidate_1.png").is_file()
    assert (root / "assets/stills/s001_v1.png").is_file()

    # 2. Failed plan must not destroy existing assets.
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("simulated planner failure")

    monkeypatch.setattr(service.mvd_api, "plan", _boom)
    with pytest.raises(RuntimeError, match="simulated planner failure"):
        client.post(
            f"/api/projects/{pid}/plan",
            json={"force": True, "phase": "full", "async_mode": False},
        )
    assert (root / "assets/reference/lead_default_candidate_1.png").is_file()
    assert (root / "assets/plates/station_platform_candidate_1.png").is_file()
    assert (root / "assets/stills/s001_v1.png").is_file()


def test_wipe_stale_plan_assets_preserves_staged_portraits_and_blocks_symlinks(
    tmp_path: Path,
) -> None:
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()
    outside_file = outside_dir / "keep_me.txt"
    outside_file.write_text("do not delete", encoding="utf-8")

    proj_root = tmp_path / "proj"
    proj_root.mkdir()
    _seed_derived_and_preserved_assets(proj_root)

    staged = proj_root / "assets/reference/staged_portraits/default/early.png"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(_png_bytes((200, 80, 40)))

    # Symlink escape inside assets/reference and symlinked assets/previz must never be traversed.
    (proj_root / "assets/reference/escape_link").symlink_to(outside_dir)
    (proj_root / "assets/previz").symlink_to(outside_dir)

    class _FakeRemoteStorage:
        def __init__(self) -> None:
            self.list_calls: list[str] = []
            self.deleted_prefixes: list[str] = []
            self.deleted_objects: list[list[str]] = []

        def delete_prefix(self, prefix: str) -> int:
            self.deleted_prefixes.append(prefix)
            return 1

        def list_relative_paths(self, subprefix: str = "") -> list[str]:
            self.list_calls.append(subprefix)
            return [
                "inputs/mix.wav",
                "assets/album_cover.png",
                "assets/plates/station_platform_candidate_1.png",
                "assets/props/vintage_lantern_candidate_1.png",
                "assets/stills/s001_v1.png",
                "assets/prompt_outcomes.jsonl",
                "shorts.json",
                "assets/reference/lead_default_candidate_1.png",
                "assets/reference/staged_portraits/default/early.png",
                "assets/reference/staged_portraits/staged_portraits.json",
            ]

        def delete_objects(self, rel_paths: list[str]) -> int:
            self.deleted_objects.append(list(rel_paths))
            return len(rel_paths)

    fake_storage = _FakeRemoteStorage()

    class _FakeProject:
        def __init__(self, root: Path, storage: Any) -> None:
            self.root = root
            self.storage = storage

        @property
        def reference_dir(self) -> Path:
            return self.root / "assets" / "reference"

    service.wipe_stale_plan_assets(
        _FakeProject(proj_root, fake_storage),  # type: ignore[arg-type]
        phase="full",
        preserve_staged_portraits=True,
    )

    # Staged early portrait survives locally and remotely; single batched list+delete used.
    assert staged.is_file()
    assert not (proj_root / "assets/reference/lead_default_candidate_1.png").exists()
    assert fake_storage.list_calls == [""]
    assert fake_storage.deleted_prefixes == []
    assert len(fake_storage.deleted_objects) == 1
    deleted_set = set(fake_storage.deleted_objects[0])
    assert deleted_set == {
        "assets/plates/station_platform_candidate_1.png",
        "assets/props/vintage_lantern_candidate_1.png",
        "assets/stills/s001_v1.png",
        "assets/prompt_outcomes.jsonl",
        "shorts.json",
        "assets/reference/lead_default_candidate_1.png",
    }

    # External symlink target was never touched.
    assert outside_file.is_file()
    assert outside_file.read_text(encoding="utf-8") == "do not delete"


def test_initial_plan_preserves_preplan_assets_and_replan_fires_hook_and_clears_final_render(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Initial plan preserves pre-plan persona/library assets; replan wipes, clears final_render,
    and invokes ExecutionHook.on_plan_regenerated cleanly.
    """
    from songfilm_api.extensions import get_extensions

    created = client.post(
        "/api/projects",
        json={
            "title": "Preplan Preserve Then Replan",
            "music_style": "Ambient synth",
            "director_guidance": "Misty coastal lighthouse at dusk",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])
    prep = client.post(
        f"/api/projects/{pid}/prepare",
        files={"file": ("track.wav", _wav_bytes(8.0), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text
    root = service.open_project(pid, read_only=True).root

    # Pre-plan cast/library files uploaded BEFORE any manifest exists.
    png = _png_bytes()
    for rel in (
        "assets/reference/persona_hero.png",
        "assets/plates/imported_set.png",
        "assets/props/imported_prop.png",
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(png)

    hook_calls: list[tuple[str, str]] = []
    ext = get_extensions()

    def _on_plan_regenerated(
        project_id: str, project: Any, *, phase: str = "full", ctx: Any = None
    ) -> None:
        del project, ctx
        hook_calls.append((project_id, phase))

    monkeypatch.setattr(
        ext.execution_hook, "on_plan_regenerated", _on_plan_regenerated, raising=False
    )

    # 1. Very first plan (no prior manifest) must preserve pre-plan assets and NOT fire replan hook.
    first_plan = client.post(f"/api/projects/{pid}/plan", json={"async_mode": False})
    assert first_plan.status_code == 200, first_plan.text
    assert (root / "assets/reference/persona_hero.png").is_file()
    assert (root / "assets/plates/imported_set.png").is_file()
    assert (root / "assets/props/imported_prop.png").is_file()
    assert hook_calls == []

    # Simulate a completed OSS final render metadata record before re-planning.
    ext.metadata_store.update_project(
        pid,
        {
            "final_render": {
                "status": "completed",
                "resolution": "1080p",
                "width": 1920,
                "height": 1080,
                "mode": "upscale",
                "started_at": "2026-12-22T00:00:00Z",
                "output_path": "output/final.mp4",
            }
        },
        service.current_request_context(),
    )
    assert client.get(f"/api/projects/{pid}").json()["final_render"] is not None

    # 2. Re-plan with force=True wipes assets, clears final_render, and fires hook once.
    replan = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "phase": "full", "async_mode": False},
    )
    assert replan.status_code == 200, replan.text
    assert replan.json()["final_render"] is None
    assert not (root / "assets/reference/persona_hero.png").exists()
    assert not (root / "assets/plates/imported_set.png").exists()
    assert not (root / "assets/props/imported_prop.png").exists()
    assert hook_calls == [(pid, "full")]


def test_wipe_remote_fallback_never_uses_unsafe_delete_prefix_when_preserving_staged(
    tmp_path: Path,
) -> None:
    """A delete_prefix-only backend skips unsafe assets/reference wipe when preserving staged."""
    proj_root = tmp_path / "proj_fallback"
    proj_root.mkdir()
    _seed_derived_and_preserved_assets(proj_root)

    class _PrefixOnlyStorage:
        def __init__(self) -> None:
            self.deleted_prefixes: list[str] = []

        def delete_prefix(self, prefix: str) -> int:
            self.deleted_prefixes.append(prefix)
            return 1

    storage = _PrefixOnlyStorage()

    class _FakeProj:
        def __init__(self) -> None:
            self.root = proj_root
            self.storage = storage

        @property
        def reference_dir(self) -> Path:
            return proj_root / "assets" / "reference"

    service.wipe_stale_plan_assets(
        _FakeProj(),  # type: ignore[arg-type]
        phase="full",
        preserve_staged_portraits=True,
    )
    assert "assets/plates" in storage.deleted_prefixes
    assert "assets/stills" in storage.deleted_prefixes
    assert "assets/reference" not in storage.deleted_prefixes


def test_prepare_all_casting_regenerates_fresh_candidates_after_full_replan(
    client: TestClient,
) -> None:
    """After a full re-plan wipes old candidates, Prepare All Casting generates fresh ones."""
    pid, root = _create_planned_demo_project(client, "Fresh Casting After Replan")
    first_cast = client.post(
        f"/api/projects/{pid}/casting/prepare-all",
        json={"async_mode": False},
    )
    assert first_cast.status_code == 200, first_cast.text
    first_plates = set(first_cast.json()["plate_candidates"])
    assert first_plates

    # Mark one old plate candidate with distinctive sentinel bytes.
    first_plate_path = root / next(iter(first_plates))
    first_plate_path.write_bytes(b"STALE_SOURCE_PLATE_SENTINEL")

    # Regenerate plan -> wipes the stale candidate files.
    replan = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "phase": "full", "async_mode": False},
    )
    assert replan.status_code == 200, replan.text
    assert replan.json()["plate_candidates"] == []
    assert not first_plate_path.exists()

    # Prepare All Casting must generate brand-new plate candidates instead of skipping.
    second_cast = client.post(
        f"/api/projects/{pid}/casting/prepare-all",
        json={"async_mode": False},
    )
    assert second_cast.status_code == 200, second_cast.text
    second_plates = second_cast.json()["plate_candidates"]
    assert second_plates
    for rel in second_plates:
        assert (root / rel).read_bytes() != b"STALE_SOURCE_PLATE_SENTINEL"
