# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-81: clearing stale fallback_from on shot-type restores and still promotion."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Character,
    Manifest,
    QCReport,
    RetryStrategy,
    Review,
    ReviewReason,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
)

from songfilm_api import assistant, service
from songfilm_api.schemas import (
    ApplySuggestedFixRequest,
    ShotPromptUpdate,
    UpdatePromptsRequest,
)


def _make_attempt(
    number: int,
    rel_path: str,
    *,
    passed: bool = True,
    rendered_shot_type: ShotType | None = None,
) -> Attempt:
    kwargs: dict[str, Any] = {
        "number": number,
        "strategy": RetryStrategy.INITIAL,
        "seed": number,
        "prompt": "scene prompt",
        "path": rel_path,
        "qc": QCReport(passed=passed, score=0.91 if passed else 0.35),
    }
    if rendered_shot_type is not None and "rendered_shot_type" in Attempt.model_fields:
        kwargs["rendered_shot_type"] = rendered_shot_type
    return Attempt(**kwargs)


def _seed_fallback_project(
    client: TestClient,
    *,
    approval_schema_version: int = 0,
) -> tuple[str, Path]:
    created = client.post(
        "/api/projects", json={"title": "Fallback Restore Test", "demo_mode": True}
    )
    assert created.status_code == 201
    pid = created.json()["id"]
    project = service.open_project(pid)

    for rel in (
        "assets/stills/s001_001.png",
        "assets/stills/s001_002.png",
        "assets/stills/s002_001.png",
        "assets/stills/s003_001.png",
        "assets/stills/s004_001.png",
        "assets/videos/s001_001.mp4",
        "assets/videos/s001_002.mp4",
        "assets/videos/s002_001.mp4",
        "assets/videos/s003_001.mp4",
        "assets/videos/s004_001.mp4",
    ):
        dest = project.path(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"fake-media-bytes")

    # s001: auto-fell back from LIPSYNC to PERFORMANCE
    s1 = Shot(
        id="s001",
        index=0,
        start=0.0,
        end=3.0,
        audio_slice=AudioSlice(
            path="assets/audio_slices/s001.wav", start=0.0, end=3.0, head_handle=0.0
        ),
        num_frames=73,
        type=ShotType.PERFORMANCE,
        fallback_from=ShotType.LIPSYNC,
        lyrics="holding on to the evening lights",
        setting="Main Stage",
        character="vocalist_a",
        characters=["vocalist_a"],
        still_prompt="vocalist standing under warm stage lamps",
        motion_prompt="steady camera push in",
        review=Review(required=True, reasons=[ReviewReason.FALLBACK, ReviewReason.RETRIED]),
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(
                    1, "assets/stills/s001_001.png", rendered_shot_type=ShotType.PERFORMANCE
                ),
                _make_attempt(
                    2, "assets/stills/s001_002.png", rendered_shot_type=ShotType.PERFORMANCE
                ),
            ],
        ),
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(
                    1,
                    "assets/videos/s001_001.mp4",
                    passed=True,
                    rendered_shot_type=ShotType.PERFORMANCE,
                ),
                _make_attempt(
                    2,
                    "assets/videos/s001_002.mp4",
                    passed=False,
                    rendered_shot_type=ShotType.PERFORMANCE,
                ),
            ],
        ),
    )
    # s002: auto-fell back from LIPSYNC to BROLL cutaway
    s2 = Shot(
        id="s002",
        index=1,
        start=3.0,
        end=6.0,
        audio_slice=AudioSlice(
            path="assets/audio_slices/s002.wav", start=3.0, end=6.0, head_handle=0.0
        ),
        num_frames=73,
        type=ShotType.BROLL,
        fallback_from=ShotType.LIPSYNC,
        lyrics="echoes drift across the hall",
        setting="Main Stage",
        still_prompt="wide view of empty stage lighting rig",
        motion_prompt="slow tilt down across lights",
        review=Review(required=True, reasons=[ReviewReason.FALLBACK]),
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(1, "assets/stills/s002_001.png", rendered_shot_type=ShotType.BROLL)
            ],
        ),
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(1, "assets/videos/s002_001.mp4", rendered_shot_type=ShotType.BROLL)
            ],
        ),
    )
    # s003: untouched fallback shot (must retain fallback_from when not switched)
    s3 = Shot(
        id="s003",
        index=2,
        start=6.0,
        end=9.0,
        audio_slice=AudioSlice(
            path="assets/audio_slices/s003.wav", start=6.0, end=9.0, head_handle=0.0
        ),
        num_frames=73,
        type=ShotType.PERFORMANCE,
        fallback_from=ShotType.LIPSYNC,
        setting="Main Stage",
        character="vocalist_b",
        characters=["vocalist_b"],
        still_prompt="second vocalist swaying near piano",
        motion_prompt="gentle pan left",
        review=Review(required=True, reasons=[ReviewReason.FALLBACK]),
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(
                    1, "assets/stills/s003_001.png", rendered_shot_type=ShotType.PERFORMANCE
                )
            ],
        ),
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(
                    1, "assets/videos/s003_001.mp4", rendered_shot_type=ShotType.PERFORMANCE
                )
            ],
        ),
    )
    # s004: pre-fix legacy self-referential state (type == fallback_from == LIPSYNC)
    s4 = Shot(
        id="s004",
        index=3,
        start=9.0,
        end=12.0,
        audio_slice=AudioSlice(
            path="assets/audio_slices/s004.wav", start=9.0, end=12.0, head_handle=0.0
        ),
        num_frames=73,
        type=ShotType.LIPSYNC,
        fallback_from=ShotType.LIPSYNC,
        lyrics="rising harmony into the night",
        setting="Main Stage",
        character="vocalist_a",
        characters=["vocalist_a"],
        singers=["vocalist_a"],
        still_prompt="vocalist singing close to microphone",
        motion_prompt="subtle push in",
        review=Review(required=True, reasons=[ReviewReason.FALLBACK]),
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(1, "assets/stills/s004_001.png", rendered_shot_type=ShotType.LIPSYNC)
            ],
        ),
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(1, "assets/videos/s004_001.mp4", rendered_shot_type=ShotType.LIPSYNC)
            ],
        ),
    )

    manifest_kwargs: dict[str, Any] = {
        "title": "Fallback Restore Test",
        "duration": 12.0,
        "fps": 24,
        "character": Character(name="Aria", appearance="dark stage jacket"),
        "characters": {
            "vocalist_a": Character(name="Aria", appearance="dark stage jacket"),
            "vocalist_b": Character(name="Devon", appearance="linen shirt"),
        },
        "visual_bible": VisualBible(
            settings=[SetDesign(name="Main Stage", description="warm concert hall")]
        ),
        "shots": [s1, s2, s3, s4],
    }
    if "approval_schema_version" in Manifest.model_fields:
        manifest_kwargs["approval_schema_version"] = approval_schema_version

    manifest = Manifest(**manifest_kwargs)
    project.state.save_manifest(manifest)
    service._save_project_meta(
        pid,
        stage="videos_review",
        prompts_approved=True,
        video_prompts_approved=True,
        still_approvals={
            "s001": "approved",
            "s002": "approved",
            "s003": "approved",
            "s004": "approved",
        },
        video_approvals={
            "s001": "approved",
            "s002": "approved",
            "s003": "approved",
            "s004": "approved",
        },
    )
    return pid, project.root


def test_single_and_bulk_update_prompts_clear_fallback_from_and_review_flag(
    client: TestClient,
) -> None:
    """Explicit single or bulk shot-type switches clear fallback_from and ReviewReason.FALLBACK."""
    pid, _ = _seed_fallback_project(client, approval_schema_version=1)

    # Bulk restore s001 (performance -> lipsync) and s002 (broll -> performance), keeping s003.
    detail = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(id="s001", type=ShotType.LIPSYNC),
                ShotPromptUpdate(id="s002", type=ShotType.PERFORMANCE),
            ]
        ),
    )
    assert detail.manifest is not None

    # Persisted manifest removes ReviewReason.FALLBACK while preserving other reasons
    persisted_s1 = service.open_project(pid).load_manifest().shot("s001")
    assert persisted_s1.fallback_from is None
    assert ReviewReason.FALLBACK not in persisted_s1.review.reasons
    assert ReviewReason.RETRIED in persisted_s1.review.reasons
    assert persisted_s1.review.required is True

    s1 = detail.manifest.shot("s001")
    assert s1.type is ShotType.LIPSYNC
    assert s1.fallback_from is None
    assert ReviewReason.FALLBACK not in s1.review.reasons
    assert s1.video.status is AssetStatus.PENDING
    assert s1.video.selected_attempt is None
    assert s1.video.superseded_through >= 2
    if "user_locked_type" in Shot.model_fields:
        assert getattr(s1, "user_locked_type", False) is True

    persisted_s2 = service.open_project(pid).load_manifest().shot("s002")
    assert persisted_s2.type is ShotType.PERFORMANCE
    assert persisted_s2.fallback_from is None
    assert ReviewReason.FALLBACK not in persisted_s2.review.reasons
    assert persisted_s2.review.required is False

    # Untouched shot s003 keeps its genuine fallback_from
    s3 = detail.manifest.shot("s003")
    assert s3.type is ShotType.PERFORMANCE
    assert s3.fallback_from is ShotType.LIPSYNC
    assert ReviewReason.FALLBACK in s3.review.reasons


def test_echoed_same_type_preserves_genuine_fallback_but_heals_self_referential_fallback(
    client: TestClient,
) -> None:
    """Prompt echoes keep genuine fallback_from; self-referential fallback_from == type heals."""
    pid, _ = _seed_fallback_project(client, approval_schema_version=1)

    detail = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                # Echoing PERFORMANCE on genuinely fallen-back s003 while editing motion
                ShotPromptUpdate(
                    id="s003", type=ShotType.PERFORMANCE, motion_prompt="slow dolly right"
                ),
                # Confirming LIPSYNC on pre-fix corrupt s004 (type == fallback_from == LIPSYNC)
                ShotPromptUpdate(id="s004", type=ShotType.LIPSYNC),
            ]
        ),
    )
    assert detail.manifest is not None

    s3 = detail.manifest.shot("s003")
    assert s3.fallback_from is ShotType.LIPSYNC

    s4 = detail.manifest.shot("s004")
    assert s4.type is ShotType.LIPSYNC
    assert s4.fallback_from is None
    assert ReviewReason.FALLBACK not in s4.review.reasons

    persisted_s4 = service.open_project(pid).load_manifest().shot("s004")
    assert persisted_s4.fallback_from is None
    assert ReviewReason.FALLBACK not in persisted_s4.review.reasons
    assert persisted_s4.review.required is False


def test_at_mention_promotion_on_fallback_broll_clears_fallback_from(
    client: TestClient,
) -> None:
    """Tagging a cast member via @mention on a cutaway clears fallback_from without locking type."""
    pid, _ = _seed_fallback_project(client, approval_schema_version=1)

    detail = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id="s002",
                    still_prompt="@Aria stands beneath the concert lights",
                )
            ]
        ),
    )
    assert detail.manifest is not None
    s2 = detail.manifest.shot("s002")
    assert s2.type is ShotType.LIPSYNC
    assert s2.fallback_from is None
    assert ReviewReason.FALLBACK not in s2.review.reasons
    if "user_locked_type" in Shot.model_fields:
        assert getattr(s2, "user_locked_type", False) is False


def test_assistant_shot_type_fix_and_context_summary_handle_fallback_from(
    client: TestClient,
) -> None:
    """Assistant shot-type restore clears fallback_from and hides self-referential text."""
    pid, _ = _seed_fallback_project(client, approval_schema_version=1)
    project = service.open_project(pid)
    manifest = project.load_manifest()

    # Self-referential s004 (type == fallback_from == LIPSYNC) must NOT say "lipsync to lipsync"
    s4_blocks = assistant._build_content_blocks(
        project, manifest, manifest.shot("s004"), [], "review shot", False
    )
    s4_text = "\n".join(str(b.get("text", "")) for b in s4_blocks)
    assert "converted from lipsync to lipsync" not in s4_text
    s4_demo = assistant._synthesize_local_co_director_reply(
        manifest, manifest.shot("s004"), "review shot"
    )
    assert "Converted from `lipsync` to `lipsync`" not in s4_demo.reply

    # Genuine fallback s001 (PERFORMANCE from LIPSYNC) DOES surface fallback before restore
    s1_blocks = assistant._build_content_blocks(
        project, manifest, manifest.shot("s001"), [], "review shot", False
    )
    s1_text = "\n".join(str(b.get("text", "")) for b in s1_blocks)
    assert "converted from lipsync to performance" in s1_text
    s1_demo = assistant._synthesize_local_co_director_reply(
        manifest, manifest.shot("s001"), "review shot"
    )
    assert "Converted from `lipsync` to `performance`" in s1_demo.reply

    # Applying assistant fix to restore s001 back to LIPSYNC clears fallback_from
    fixed = assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(shot_id="s001", shot_type=ShotType.LIPSYNC, regenerate_now=False),
    )
    assert fixed.manifest is not None
    s1_after = fixed.manifest.shot("s001")
    assert s1_after.type is ShotType.LIPSYNC
    assert s1_after.fallback_from is None
    assert ReviewReason.FALLBACK not in s1_after.review.reasons


def test_backfill_treats_restored_and_self_referential_shots_as_approvable(
    client: TestClient,
) -> None:
    """v0->v1 backfill keeps restored shots approved while still resetting genuine fallbacks."""
    pid, _ = _seed_fallback_project(client, approval_schema_version=0)
    project = service.open_project(pid)

    # Restore s001 via update_prompts and mark its new video as PASSED before backfill
    service.update_prompts(
        pid,
        UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", type=ShotType.LIPSYNC)]),
    )
    with project.edit_manifest() as live:
        s1 = live.shot("s001")
        assert s1.fallback_from is None
        s1.video.attempts.append(
            _make_attempt(3, "assets/videos/s001_001.mp4", rendered_shot_type=ShotType.LIPSYNC)
        )
        s1.video.selected_attempt = 3
        s1.video.status = AssetStatus.PASSED

    manifest = project.load_manifest()
    did_backfill, eff_stills, eff_videos = service.backfill_manifest_approval_schema(
        project,
        manifest,
        {"s001": "approved", "s002": "approved", "s003": "approved", "s004": "approved"},
        {"s001": "approved", "s002": "approved", "s003": "approved", "s004": "approved"},
    )
    assert did_backfill is True
    # Restored s001 and self-referential legacy s004 remain approved
    assert eff_stills["s001"] == "approved"
    assert eff_videos["s001"] == "approved"
    assert eff_stills["s004"] == "approved"
    assert eff_videos["s004"] == "approved"
    # Genuine fallbacks s002 (broll) and s003 (performance) from lipsync reset to pending
    assert eff_stills["s002"] == "pending"
    assert eff_videos["s002"] == "pending"
    assert eff_stills["s003"] == "pending"
    assert eff_videos["s003"] == "pending"

    reloaded = project.load_manifest()
    assert reloaded.shot("s004").fallback_from is None


def test_choose_still_take_supersedes_video_without_reverting_to_rejected_take(
    client: TestClient,
) -> None:
    """Promoting a different still take supersedes video cleanly and clears approval bindings."""
    pid, _ = _seed_fallback_project(client, approval_schema_version=1)
    project = service.open_project(pid)

    # Stamp approved metadata on s001 video Take #1 (Take #2 failed QC)
    with project.edit_manifest() as live:
        s1 = live.shot("s001")
        if "reviewer_approved" in AssetState.model_fields:
            cast(Any, s1.video).reviewer_approved = True
            cast(Any, s1.video).reviewer_approved_attempt = 1
            cast(Any, s1.video).reviewer_approved_shot_type = ShotType.PERFORMANCE

    detail = service.choose_project_take(pid, "s001", kind="still", attempt=2)
    assert detail.manifest is not None
    s1 = detail.manifest.shot("s001")
    assert s1.still.selected_attempt == 2
    assert detail.still_approvals["s001"] == "pending"
    assert detail.video_approvals["s001"] == "pending"
    # Video is superseded (pending, no active selected_attempt) instead of reverting to Take #2
    assert s1.video.status is AssetStatus.PENDING
    assert s1.video.selected_attempt is None
    assert s1.video.superseded_through >= 2
    assert s1.video.active_attempt() is None
    if "reviewer_approved" in AssetState.model_fields:
        assert getattr(s1.video, "reviewer_approved", False) is False
        assert getattr(s1.video, "reviewer_approved_attempt", None) is None
        assert getattr(s1.video, "reviewer_approved_shot_type", None) is None

    persisted_s1 = service.open_project(pid).load_manifest().shot("s001")
    assert persisted_s1.video.status is AssetStatus.PENDING
    assert persisted_s1.video.selected_attempt is None
    assert persisted_s1.video.superseded_through >= 2
    if "reviewer_approved" in AssetState.model_fields:
        assert getattr(persisted_s1.video, "reviewer_approved", False) is False
        assert getattr(persisted_s1.video, "reviewer_approved_attempt", None) is None
        assert getattr(persisted_s1.video, "reviewer_approved_shot_type", None) is None


def test_build_project_detail_sanitizes_legacy_self_referential_fallback_on_read(
    client: TestClient,
) -> None:
    """GET detail strips self-referential fallback_from == type without touching genuine ones."""
    pid, _ = _seed_fallback_project(client, approval_schema_version=1)

    detail = service.build_project_detail(pid)
    assert detail.manifest is not None

    # Pre-fix corrupt s004 (LIPSYNC -> LIPSYNC) is sanitized on read
    s4 = detail.manifest.shot("s004")
    assert s4.type is ShotType.LIPSYNC
    assert s4.fallback_from is None
    assert ReviewReason.FALLBACK not in s4.review.reasons

    # Genuine fallback s003 (LIPSYNC -> PERFORMANCE) stays intact
    s3 = detail.manifest.shot("s003")
    assert s3.type is ShotType.PERFORMANCE
    assert s3.fallback_from is ShotType.LIPSYNC
    assert ReviewReason.FALLBACK in s3.review.reasons

    # Read path must remain side-effect-free on disk
    on_disk_s4 = service.open_project(pid).load_manifest().shot("s004")
    assert on_disk_s4.fallback_from is ShotType.LIPSYNC


def test_non_type_edits_self_heal_corrupt_fallback_from_on_prompts_and_assistant_fix(
    client: TestClient,
) -> None:
    """Editing motion without passing type/shot_type still heals self-referential fallback_from."""
    pid1, _ = _seed_fallback_project(client, approval_schema_version=1)
    service.update_prompts(
        pid1,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(id="s003", motion_prompt="slow orbit right"),
                ShotPromptUpdate(id="s004", motion_prompt="gentle handheld sway"),
            ]
        ),
    )
    persisted_1 = service.open_project(pid1).load_manifest()
    assert persisted_1.shot("s003").fallback_from is ShotType.LIPSYNC
    assert persisted_1.shot("s004").fallback_from is None
    assert ReviewReason.FALLBACK not in persisted_1.shot("s004").review.reasons

    pid2, _ = _seed_fallback_project(client, approval_schema_version=1)
    assistant.apply_shot_fix(
        pid2,
        ApplySuggestedFixRequest(
            shot_id="s004", motion_prompt="subtle push toward microphone", regenerate_now=False
        ),
    )
    persisted_2 = service.open_project(pid2).load_manifest()
    assert persisted_2.shot("s004").fallback_from is None
    assert ReviewReason.FALLBACK not in persisted_2.shot("s004").review.reasons
    assert persisted_2.shot("s003").fallback_from is ShotType.LIPSYNC
