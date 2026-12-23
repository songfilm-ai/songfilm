# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for PR-W1.5: zero-push update_prompts and text-only update_bible."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Character,
    Manifest,
    PropDesign,
    QCReport,
    RetryStrategy,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
    WardrobeState,
)
from mvdirector.store import LocalStateStore

from songfilm_api import service
from songfilm_api.schemas import ShotPromptUpdate, UpdatePromptsRequest, VisualBibleUpdate


def _seed_prompts_project(client: TestClient) -> tuple[str, Path]:
    created = client.post("/api/projects", json={"title": "P5 Fast Clicks", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    project = service.open_project(pid)

    from PIL import Image

    still_path = project.path("assets/stills/s001_001.png")
    still_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (120, 80, 60)).save(still_path)
    plate_path = project.plates_dir / "studio_plate.png"
    plate_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (40, 50, 70)).save(plate_path)

    lead = Character(
        name="Jordan",
        appearance="Short dark hair, denim jacket",
        wardrobe=[WardrobeState(id="base", description="Denim jacket")],
    )
    shot = Shot(
        id="s001",
        index=0,
        start=0.0,
        end=3.0,
        audio_slice=AudioSlice(
            path="assets/audio_slices/s001.wav", start=0.0, end=3.0, head_handle=0.0
        ),
        num_frames=73,
        type=ShotType.PERFORMANCE,
        setting="Main Studio",
        character="lead",
        characters=["lead"],
        still_prompt="singer standing under warm studio lights",
        motion_prompt="slow push in on singer",
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                Attempt(
                    number=1,
                    strategy=RetryStrategy.INITIAL,
                    seed=1,
                    prompt="still",
                    path="assets/stills/s001_001.png",
                    qc=QCReport(passed=True, score=0.95),
                )
            ],
        ),
    )
    manifest = Manifest(
        title="P5 Fast Clicks",
        duration=3.0,
        fps=24,
        character=lead,
        characters={"lead": lead},
        visual_bible=VisualBible(
            style="cinematic tungsten lighting",
            settings=[SetDesign(name="Main Studio", description="Warm recording studio")],
            props=[PropDesign(id="guitar", name="Guitar", description="Sunburst guitar")],
        ),
        shots=[shot],
    )
    project.save_manifest(manifest)
    service._save_project_meta(
        pid,
        stage="stills_review",
        prompts_approved=True,
        still_approvals={"s001": "approved"},
        video_approvals={"s001": "pending"},
    )
    return pid, project.root


def _install_push_spy(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[str], list[list[str]]]:
    push_calls: list[str] = []
    push_paths_calls: list[list[str]] = []
    orig_open = service.open_project

    def _spied_open(*args: Any, **kwargs: Any) -> Any:
        proj = orig_open(*args, **kwargs)
        orig_push = proj.storage.push

        def _spy_push() -> None:
            push_calls.append("push")
            orig_push()

        monkeypatch.setattr(proj.storage, "push", _spy_push)
        if hasattr(proj.storage, "push_paths"):
            orig_pp = proj.storage.push_paths

            def _spy_pp(paths: Any) -> None:
                push_paths_calls.append(list(paths))
                orig_pp(paths)

            monkeypatch.setattr(proj.storage, "push_paths", _spy_pp)
        return proj

    monkeypatch.setattr(service, "open_project", _spied_open)
    return push_calls, push_paths_calls


def test_type_switch_save_prompt_and_text_bible_skip_storage_push(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Type switch, Save Prompt, and text-only update_bible persist with 0 storage.push() calls."""
    pid, _ = _seed_prompts_project(client)
    push_calls, _ = _install_push_spy(monkeypatch)

    # 1. Shot-type switch (PERFORMANCE -> LIPSYNC)
    switched = service.update_prompts(
        pid,
        UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", type=ShotType.LIPSYNC)]),
    )
    assert push_calls == []
    assert switched.manifest is not None
    assert switched.manifest.shot("s001").type is ShotType.LIPSYNC

    # 2. Save Prompt (still + motion edit)
    edited = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id="s001",
                    still_prompt="singer singing close-up near studio mic",
                    motion_prompt="expressive delivery with gentle handheld sway",
                )
            ]
        ),
    )
    assert push_calls == []
    assert edited.manifest is not None
    assert "studio mic" in edited.manifest.shot("s001").still_prompt

    # 3. Text-only update_bible (style + rules + set description)
    bible_res = service.update_bible(
        pid,
        VisualBibleUpdate(
            style="warm filmic tungsten glow",
            rules=["Keep camera eye-level."],
        ),
    )
    assert push_calls == []
    assert bible_res.manifest is not None
    assert bible_res.manifest.visual_bible.style == "warm filmic tungsten glow"
    assert bible_res.manifest.visual_bible.rules == ["Keep camera eye-level."]


def test_shot_only_update_prompts_routes_through_fast_patch_when_patch_shots_present(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shot-only update_prompts uses _apply_fast_shot_patch (O(1) patch_shots) when available."""
    pid, _ = _seed_prompts_project(client)
    push_calls, _ = _install_push_spy(monkeypatch)
    seen_patches: list[dict[str, Any]] = []

    def _spy_patch_shots(
        self: Any,
        shot_field_updates: Any,
        *,
        total_generations_delta: int = 0,
        refresh_reviews_for: Any = None,
        add_escalated_types: Any = None,
        config: Any = None,
        return_manifest: bool = True,
    ) -> tuple[bool, Any]:
        del self, total_generations_delta, refresh_reviews_for, add_escalated_types, config
        del return_manifest
        seen_patches.append({k: dict(v) for k, v in shot_field_updates.items()})
        return False, None  # fall back to local write without pushing media

    monkeypatch.setattr(LocalStateStore, "patch_shots", _spy_patch_shots, raising=False)

    res = service.update_prompts(
        pid,
        UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", type=ShotType.LIPSYNC)]),
    )
    assert push_calls == []
    assert len(seen_patches) == 1
    assert "s001" in seen_patches[0]
    assert seen_patches[0]["s001"]["type"] == "lipsync"
    assert res.manifest is not None
    assert res.manifest.shot("s001").type is ShotType.LIPSYNC


def test_lock_set_plate_still_pushes_media_assets(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asset-writing endpoints (like lock_set_plate) still invoke storage.push()."""
    pid, _ = _seed_prompts_project(client)
    push_calls, _ = _install_push_spy(monkeypatch)

    detail = service.lock_set_plate(
        pid,
        image_path="assets/plates/studio_plate.png",
        set_name="Main Studio",
    )
    assert len(push_calls) >= 1
    assert detail.manifest is not None
    assert detail.manifest.visual_bible.settings[0].plate == "assets/plates/main_studio.png"


def test_synced_exclusions_uses_push_paths_and_falls_back_when_false(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exclusion updates push only config+style via push_paths, falling back if False."""
    pid, _ = _seed_prompts_project(client)
    push_calls: list[str] = []
    push_paths_calls: list[list[str]] = []
    push_paths_return = {"value": True}
    orig_open = service.open_project

    def _spied_open(*args: Any, **kwargs: Any) -> Any:
        proj = orig_open(*args, **kwargs)
        orig_push = proj.storage.push

        def _spy_push() -> None:
            push_calls.append("push")
            orig_push()

        def _spy_push_paths(paths: Any) -> bool:
            push_paths_calls.append(list(paths))
            return push_paths_return["value"]

        monkeypatch.setattr(proj.storage, "push", _spy_push)
        monkeypatch.setattr(proj.storage, "push_paths", _spy_push_paths, raising=False)
        return proj

    monkeypatch.setattr(service, "open_project", _spied_open)

    # When push_paths returns True, full storage.push() is skipped.
    service.update_bible(pid, VisualBibleUpdate(exclusions=["neon signs"]))
    assert push_calls == []
    assert len(push_paths_calls) == 1
    assert "project.yaml" in push_paths_calls[0]

    # When push_paths returns False (kill switch off), falls back to full storage.push().
    push_paths_return["value"] = False
    service.update_bible(pid, VisualBibleUpdate(exclusions=["neon signs", "text overlays"]))
    assert len(push_paths_calls) == 2
    assert len(push_calls) == 1


def test_fast_shot_patch_and_metadata_save_rollback_on_errors_and_handle_duplicates(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invalid shot IDs, stale base_plan_id, and duplicate shot edits behave atomically."""
    from fastapi import HTTPException

    pid, _ = _seed_prompts_project(client)
    push_calls, _ = _install_push_spy(monkeypatch)
    seen_patches: list[dict[str, Any]] = []

    def _spy_patch_shots(
        self: Any,
        shot_field_updates: Any,
        *,
        total_generations_delta: int = 0,
        refresh_reviews_for: Any = None,
        add_escalated_types: Any = None,
        config: Any = None,
        return_manifest: bool = True,
    ) -> tuple[bool, Any]:
        del self, total_generations_delta, refresh_reviews_for, add_escalated_types, config
        del return_manifest
        seen_patches.append({k: dict(v) for k, v in shot_field_updates.items()})
        return False, None

    monkeypatch.setattr(LocalStateStore, "patch_shots", _spy_patch_shots, raising=False)

    # Mixed valid + invalid shot ID fails with 404 before any patch is written.
    with pytest.raises(HTTPException) as exc_404:
        service.update_prompts(
            pid,
            UpdatePromptsRequest(
                shots=[
                    ShotPromptUpdate(id="s001", type=ShotType.LIPSYNC),
                    ShotPromptUpdate(id="missing_shot", type=ShotType.BROLL),
                ]
            ),
        )
    assert exc_404.value.status_code == 404
    assert seen_patches == []
    assert push_calls == []
    assert service.open_project(pid).load_manifest().shot("s001").type is ShotType.PERFORMANCE

    # Stale base_plan_id fails with 409 under _edit_manifest_metadata without saving or pushing.
    with pytest.raises(HTTPException) as exc_409:
        service.update_prompts(
            pid,
            UpdatePromptsRequest(
                base_plan_id="stale-plan-id",
                shots=[ShotPromptUpdate(id="s001", type=ShotType.LIPSYNC)],
            ),
        )
    assert exc_409.value.status_code == 409
    assert push_calls == []
    assert service.open_project(pid).load_manifest().shot("s001").type is ShotType.PERFORMANCE

    # Duplicate entries for s001 collapse into a single fast patch.
    res = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(id="s001", type=ShotType.LIPSYNC),
                ShotPromptUpdate(id="s001", motion_prompt="energetic singing performance"),
            ]
        ),
    )
    assert push_calls == []
    assert len(seen_patches) == 1
    assert res.manifest is not None
    assert res.manifest.shot("s001").type is ShotType.LIPSYNC
    assert "energetic singing" in res.manifest.shot("s001").motion_prompt
