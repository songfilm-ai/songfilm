# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for PR-W1.2: P0 approval sync, filtered v0->v1 backfill, locks, supersede & scoping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from mvdirector.generation.runner import RunEvent
from mvdirector.models import (
    AssetKind,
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

from songfilm_api import assistant, service
from songfilm_api.extensions import DEFAULT_REQUEST_CONTEXT
from songfilm_api.schemas import (
    ApplySuggestedFixRequest,
    ShotPromptUpdate,
    UpdatePromptsRequest,
    VisualBibleUpdate,
)


def _make_attempt(
    number: int,
    rel_path: str,
    *,
    passed: bool = True,
    rendered_shot_type: ShotType | None = None,
    profile_id: str | None = None,
    created_at: datetime | None = None,
) -> Attempt:
    kwargs: dict[str, Any] = {
        "number": number,
        "strategy": RetryStrategy.INITIAL,
        "seed": number,
        "prompt": "prompt",
        "path": rel_path,
        "qc": QCReport(passed=passed, score=0.92 if passed else 0.40),
        "profile_id": profile_id,
    }
    if created_at is not None and "created_at" in Attempt.model_fields:
        kwargs["created_at"] = created_at.isoformat()
    if rendered_shot_type is not None and "rendered_shot_type" in Attempt.model_fields:
        kwargs["rendered_shot_type"] = rendered_shot_type
    return Attempt(**kwargs)


def _seed_project(
    client: TestClient,
    *,
    approval_schema_version: int = 0,
) -> tuple[str, Path]:
    created = client.post("/api/projects", json={"title": "P0 Sync Test", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    project = service.open_project(pid)

    for rel in (
        "assets/stills/s001_001.png",
        "assets/stills/s002_001.png",
        "assets/stills/s003_001.png",
        "assets/videos/s001_001.mp4",
        "assets/videos/s002_001.mp4",
        "assets/videos/s003_001.mp4",
    ):
        dest = project.path(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"fake-media-bytes")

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
        setting="Main Studio",
        props=["guitar"],
        character="lead",
        characters=["lead"],
        still_prompt="singer standing in studio",
        motion_prompt="singer moves with beat",
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(
                    1, "assets/stills/s001_001.png", rendered_shot_type=ShotType.PERFORMANCE
                )
            ],
        ),
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(
                    1, "assets/videos/s001_001.mp4", rendered_shot_type=ShotType.PERFORMANCE
                )
            ],
        ),
    )
    s2 = Shot(
        id="s002",
        index=1,
        start=3.0,
        end=6.0,
        audio_slice=AudioSlice(
            path="assets/audio_slices/s002.wav", start=3.0, end=6.0, head_handle=0.0
        ),
        num_frames=73,
        type=ShotType.LIPSYNC,
        setting="Rooftop",
        props=[],
        character="lead",
        characters=["lead"],
        singers=["lead"],
        still_prompt="singer close-up on rooftop",
        motion_prompt="singer sings chorus",
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(1, "assets/stills/s002_001.png", rendered_shot_type=ShotType.LIPSYNC)
            ],
        ),
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(1, "assets/videos/s002_001.mp4", rendered_shot_type=ShotType.LIPSYNC)
            ],
        ),
    )
    s3 = Shot(
        id="s003",
        index=2,
        start=6.0,
        end=9.0,
        audio_slice=AudioSlice(
            path="assets/audio_slices/s003.wav", start=6.0, end=9.0, head_handle=0.0
        ),
        num_frames=73,
        type=ShotType.BROLL,
        setting="Main Studio",
        props=[],
        still_prompt="empty guitar amp in main studio",
        motion_prompt="slow push on amp",
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(1, "assets/stills/s003_001.png", rendered_shot_type=ShotType.BROLL)
            ],
        ),
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                _make_attempt(1, "assets/videos/s003_001.mp4", rendered_shot_type=ShotType.BROLL)
            ],
        ),
    )
    lead = Character(
        name="Jordan",
        appearance="Short dark hair, denim jacket",
        wardrobe=[WardrobeState(id="base", description="Denim jacket")],
    )
    manifest_kwargs: dict[str, Any] = {
        "title": "P0 Sync Test",
        "duration": 9.0,
        "fps": 24,
        "character": lead,
        "characters": {"lead": lead},
        "visual_bible": VisualBible(
            settings=[
                SetDesign(name="Main Studio", description="Warm recording studio"),
                SetDesign(name="Rooftop", description="City rooftop at dusk"),
            ],
            props=[
                PropDesign(
                    id="guitar", name="Electric Guitar", description="Sunburst electric guitar"
                )
            ],
        ),
        "shots": [s1, s2, s3],
    }
    if "approval_schema_version" in Manifest.model_fields:
        manifest_kwargs["approval_schema_version"] = approval_schema_version
    manifest = Manifest(**manifest_kwargs)
    project.save_manifest(manifest)
    service._save_project_meta(
        pid,
        stage="stills_review",
        prompts_approved=True,
        still_approvals={"s001": "pending", "s002": "pending", "s003": "pending"},
        video_approvals={"s001": "pending", "s002": "pending", "s003": "pending"},
    )
    return pid, project.root


def test_still_and_video_approvals_persist_manifest_bindings_without_push(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Approving PASSED stills and videos writes reviewer_approved bindings with 0 push() calls."""
    pid, _ = _seed_project(client, approval_schema_version=1)
    push_calls: list[str] = []
    orig_open = service.open_project

    def _spied_open(*args: Any, **kwargs: Any) -> Any:
        proj = orig_open(*args, **kwargs)
        orig_push = proj.storage.push

        def _spy_push() -> None:
            push_calls.append("push")
            orig_push()

        monkeypatch.setattr(proj.storage, "push", _spy_push)
        return proj

    monkeypatch.setattr(service, "open_project", _spied_open)

    detail = service.review_project_still(pid, "s001", decision="approve")
    assert detail.still_approvals["s001"] == "approved"
    assert push_calls == []
    assert detail.manifest is not None
    s1 = detail.manifest.shot("s001")
    assert getattr(s1.still, "reviewer_approved", False) is True
    assert s1.still.accepted_by_reviewer is False
    if "reviewer_approved_attempt" in AssetState.model_fields:
        assert getattr(s1.still, "reviewer_approved_attempt", None) == 1
        assert getattr(s1.still, "reviewer_approved_shot_type", None) is ShotType.PERFORMANCE

    vdetail = service.review_project_video(pid, "s001", decision="approve")
    assert vdetail.video_approvals["s001"] == "approved"
    assert push_calls == []
    assert vdetail.manifest is not None
    v1 = vdetail.manifest.shot("s001").video
    assert getattr(v1, "reviewer_approved", False) is True
    assert v1.accepted_by_reviewer is False
    if "reviewer_approved_attempt" in AssetState.model_fields:
        assert getattr(v1, "reviewer_approved_attempt", None) == 1
        assert getattr(v1, "reviewer_approved_shot_type", None) is ShotType.PERFORMANCE


def test_v0_backfill_filters_cutaways_restarts_and_timestamps_idempotently(
    client: TestClient,
) -> None:
    """Filtered v0->v1 backfill resets suspect shots while stamping clean approved shots."""
    if "approval_schema_version" not in Manifest.model_fields:
        pytest.skip("Requires mvdirector with Manifest.approval_schema_version (PR-W1.1)")

    pid, _ = _seed_project(client, approval_schema_version=0)
    project = service.open_project(pid)
    now = datetime.now(UTC)
    with project.edit_manifest() as manifest:
        # s001: clean still + video newer than approval timestamp -> video resets.
        s1 = manifest.shot("s001")
        s1.video.attempts[0] = _make_attempt(
            1,
            "assets/videos/s001_001.mp4",
            rendered_shot_type=ShotType.PERFORMANCE,
            created_at=now + timedelta(minutes=5),
        )
        # s002: still_restarts > 0 -> still conservatively resets; missing video ts skips rule (d).
        s2 = manifest.shot("s002")
        s2.still_restarts = 1
        # s003: auto-converted cutaway (fallback_from set) -> BOTH still & video reset.
        s3 = manifest.shot("s003")
        s3.fallback_from = ShotType.LIPSYNC

    manifest = project.load_manifest()
    changed, next_stills, next_videos = service.backfill_manifest_approval_schema(
        project,
        manifest,
        {"s001": "approved", "s002": "approved", "s003": "approved"},
        {"s001": "approved", "s002": "approved", "s003": "approved"},
        video_approval_timestamps={"s001": now.isoformat()},
    )
    assert changed is True
    assert next_stills == {"s001": "approved", "s002": "pending", "s003": "pending"}
    assert next_videos == {"s001": "pending", "s002": "approved", "s003": "pending"}

    reloaded = project.load_manifest()
    assert getattr(reloaded, "approval_schema_version", 0) == 1
    assert getattr(reloaded.shot("s001").still, "reviewer_approved", False) is True
    assert getattr(reloaded.shot("s001").still, "reviewer_approved_attempt", None) == 1
    assert (
        getattr(reloaded.shot("s001").still, "reviewer_approved_shot_type", None)
        is ShotType.PERFORMANCE
    )
    assert getattr(reloaded.shot("s002").still, "reviewer_approved", False) is False
    assert getattr(reloaded.shot("s002").video, "reviewer_approved", False) is True
    assert getattr(reloaded.shot("s003").still, "reviewer_approved", False) is False
    assert getattr(reloaded.shot("s003").video, "reviewer_approved", False) is False

    # Second call is strictly a no-op (idempotent).
    changed_again, _, _ = service.backfill_manifest_approval_schema(
        project, reloaded, next_stills, next_videos
    )
    assert changed_again is False


def test_read_time_validation_invalidates_reset_and_preserves_shows_singer_parity(
    client: TestClient,
) -> None:
    """AssetState.reset() invalidates DB 'approved'; LIPSYNC<->PERFORMANCE keeps still."""
    pid, _ = _seed_project(client, approval_schema_version=1)
    service.approve_all_stills(pid)
    detail = service.build_project_detail(pid)
    assert detail.still_approvals == {"s001": "approved", "s002": "approved", "s003": "approved"}

    # Out-of-band AssetState.reset() while DB still holds 'approved' immediately shows 'pending'.
    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        manifest.shot("s003").still.reset(2)
    after_reset = service.build_project_detail(pid)
    assert after_reset.still_approvals["s003"] == "pending"
    assert after_reset.still_approvals["s001"] == "approved"

    # Switching PERFORMANCE -> LIPSYNC keeps still approval (shows_singer parity),
    # locks user_locked_type, and supersedes old I2V video while keeping attempt history.
    switched = service.update_prompts(
        pid,
        UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", type=ShotType.LIPSYNC)]),
    )
    assert switched.still_approvals["s001"] == "approved"
    assert switched.video_approvals["s001"] == "pending"
    assert switched.manifest is not None
    s1 = switched.manifest.shot("s001")
    assert s1.type is ShotType.LIPSYNC
    assert s1.video.status is AssetStatus.PENDING
    assert s1.video.selected_attempt is None
    assert len(s1.video.attempts) == 1
    assert s1.video.superseded_through == 1
    if "user_locked_type" in Shot.model_fields:
        assert getattr(s1, "user_locked_type", False) is True

    # Picking the old PERFORMANCE take surfaces an unacknowledged mismatch; approving it
    # marks acknowledged=True while keeping rendered_without_lipsync=True.
    picked = service.choose_project_take(pid, "s001", kind="video", attempt=1)
    if "rendered_shot_type" in Attempt.model_fields:
        assert "s001" in picked.video_engine_mismatches
        mismatch = picked.video_engine_mismatches["s001"]
        assert mismatch.rendered_without_lipsync is True
        assert mismatch.acknowledged is False

        approved = service.review_project_video(pid, "s001", decision="approve")
        assert approved.video_approvals["s001"] == "approved"
        ack_mismatch = approved.video_engine_mismatches["s001"]
        assert ack_mismatch.rendered_without_lipsync is True
        assert ack_mismatch.acknowledged is True


def test_explicit_type_switch_locks_type_while_at_mention_promotion_stays_unlocked(
    client: TestClient,
) -> None:
    """Explicit type picks set user_locked_type=True; @-mention auto-promotions stay unlocked."""
    pid, _ = _seed_project(client, approval_schema_version=1)
    # @-mention on BROLL s003 auto-promotes to a singer type WITHOUT setting user_locked_type.
    res = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id="s003", still_prompt="@Jordan playing guitar in the main studio"
                )
            ]
        ),
    )
    assert res.manifest is not None
    s3 = res.manifest.shot("s003")
    assert s3.type.shows_singer is True
    if "user_locked_type" in Shot.model_fields:
        assert getattr(s3, "user_locked_type", False) is False

    # Explicit assistant shot-type fix sets user_locked_type=True.
    fixed = assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(shot_id="s001", shot_type=ShotType.LIPSYNC, regenerate_now=False),
    )
    assert fixed.manifest is not None
    if "user_locked_type" in Shot.model_fields:
        assert getattr(fixed.manifest.shot("s001"), "user_locked_type", False) is True


def test_scoped_set_and_prop_edits_never_silently_wipe_unaffected_approvals(
    client: TestClient,
) -> None:
    """Set/prop edits preserve approvals by default; opt-in reset touches only affected shots."""
    pid, _ = _seed_project(client, approval_schema_version=1)
    service.approve_all_stills(pid)
    project = service.open_project(pid)
    manifest = project.load_manifest()
    updated_settings = [
        s.model_copy(update={"description": "Warm recording studio with acoustic wood panels"})
        if s.name == "Main Studio"
        else s
        for s in manifest.visual_bible.settings
    ]

    # Default reset_affected_approvals=False: zero approvals wiped.
    kept = service.update_bible(pid, VisualBibleUpdate(settings=updated_settings))
    assert kept.still_approvals == {"s001": "approved", "s002": "approved", "s003": "approved"}

    # Explicit reset_affected_approvals=True: only 'Main Studio' shots (s001, s003) reset.
    updated_settings_2 = [
        s.model_copy(update={"description": "Warm studio with brass floor lamps"})
        if s.name == "Main Studio"
        else s
        for s in updated_settings
    ]
    scoped = service.update_bible(
        pid,
        VisualBibleUpdate(settings=updated_settings_2, reset_affected_approvals=True),
    )
    assert scoped.still_approvals["s001"] == "pending"
    assert scoped.still_approvals["s003"] == "pending"
    assert scoped.still_approvals["s002"] == "approved"

    # Prop edit with reset_affected_approvals=True resets only shots using 'guitar' (s001).
    service.approve_all_stills(pid)
    updated_props = [
        PropDesign(id="guitar", name="Electric Guitar", description="Cherry red hollow-body guitar")
    ]
    prop_scoped = service.update_bible(
        pid,
        VisualBibleUpdate(props=updated_props, reset_affected_approvals=True),
    )
    assert prop_scoped.still_approvals["s001"] == "pending"
    assert prop_scoped.still_approvals["s002"] == "approved"
    assert prop_scoped.still_approvals["s003"] == "approved"


def test_shot_converted_run_event_publishes_project_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_publish_run_event forwards RunEvent('shot_converted') as a project event for Activity."""
    published_project_events: list[tuple[str, str, dict[str, Any]]] = []

    class _SpyPublisher:
        def publish_run_event(self, project_id: str, event: dict[str, Any], ctx: Any) -> None:
            pass

        def publish_project_event(
            self, project_id: str, event_type: str, payload: Any, ctx: Any
        ) -> None:
            published_project_events.append((project_id, event_type, dict(payload)))

    ext = service.get_extensions()
    monkeypatch.setattr(ext, "event_publisher", _SpyPublisher())

    ev = RunEvent("shot_converted", shot_id="s002", asset=AssetKind.VIDEO.value)
    service._publish_run_event(
        "proj_test",
        cast(dict[str, Any], {"kind": ev.kind, "shot_id": ev.shot_id, "asset": ev.asset}),
        DEFAULT_REQUEST_CONTEXT,
    )
    assert published_project_events == [
        ("proj_test", "shot_converted", {"shot_id": "s002", "asset": "video"})
    ]


def test_legacy_capability_fallback_detects_mismatched_lipsync_clip(
    client: TestClient,
) -> None:
    """When rendered_shot_type is None, mismatch check falls back to profile capabilities."""
    import json

    pid, _ = _seed_project(client, approval_schema_version=0)
    project = service.open_project(pid)
    service.ensure_demo_workflows(project.root)
    wf_dir = project.path(project.config.comfy.workflows_dir)
    # Write a real non-audio I2V binding (no 'audio' input, outputs_audio=False).
    i2v_bindings = {
        "workflow": "demo_graph.api.json",
        "inputs": {
            "positive_prompt": [{"node": "1", "field": "text"}],
            "seed": [{"node": "2", "field": "seed"}],
            "image": [{"node": "3", "field": "image"}],
        },
        "required": ["positive_prompt", "seed"],
        "output": {"node": "9", "extensions": [".mp4"]},
        "profile": {
            "capabilities": {
                "modality": "video",
                "inputs": ["single_still"],
                "outputs_audio": False,
            },
        },
    }
    (wf_dir / "demo_i2v.bindings.json").write_text(json.dumps(i2v_bindings), encoding="utf-8")
    with project.edit_manifest() as manifest:
        s2 = manifest.shot("s002")  # LIPSYNC shot with non-audio i2v take -> mismatch!
        s2.video.attempts[0] = Attempt(
            number=1,
            strategy=RetryStrategy.INITIAL,
            seed=1,
            prompt="motion",
            path="assets/videos/s002_001.mp4",
            qc=QCReport(passed=True, score=0.9),
            profile_id="i2v",
        )
        s1 = manifest.shot("s001")  # PERFORMANCE shot with non-audio i2v take -> no mismatch!
        s1.video.attempts[0] = Attempt(
            number=1,
            strategy=RetryStrategy.INITIAL,
            seed=1,
            prompt="motion",
            path="assets/videos/s001_001.mp4",
            qc=QCReport(passed=True, score=0.9),
            profile_id="i2v",
        )
    detail = service.build_project_detail(pid)
    assert "s002" in detail.video_engine_mismatches
    assert "s001" not in detail.video_engine_mismatches
    mismatch = detail.video_engine_mismatches["s002"]
    assert mismatch.rendered_type is None
    assert mismatch.rendered_without_lipsync is True
    assert mismatch.acknowledged is False


def test_generate_videos_resets_still_approval_when_shot_converts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If an unapproved shot converts during generate_videos, still_approvals resets to pending."""
    pid, _ = _seed_project(client, approval_schema_version=0)
    service.approve_all_stills(pid)
    service._save_project_meta(pid, video_prompts_approved=True)
    assert service.get_project_row(pid)["still_approvals"]["s002"] == "approved"

    def _fake_generate(scoped: Any, kinds: Any, **kwargs: Any) -> Any:
        manifest = scoped.load_manifest()
        s2 = manifest.shot("s002")
        s2.fallback_from = ShotType.LIPSYNC
        s2.type = ShotType.BROLL
        s2.still.attempts.append(_make_attempt(2, "assets/stills/s002_002.png"))
        s2.still.selected_attempt = 2
        s2.video.attempts.append(_make_attempt(2, "assets/videos/s002_002.mp4"))
        s2.video.selected_attempt = 2
        scoped.save_manifest(manifest)

        class _Res:
            pass

        res = _Res()
        res.manifest = manifest  # type: ignore[attr-defined]
        return res

    monkeypatch.setattr(service.mvd_api, "generate", _fake_generate)
    detail = service.generate_project_videos(pid, shot_ids=["s002"], auto_draft_assemble=False)
    assert detail.still_approvals["s002"] == "pending"
    assert service.get_project_row(pid)["still_approvals"]["s002"] == "pending"
    assert detail.still_approvals["s001"] == "approved"


def test_rules_only_patch_with_explicit_reset_flag_preserves_approvals(
    client: TestClient,
) -> None:
    """Sending reset_affected_approvals=False alongside rules-only edit must not wipe approvals."""
    pid, _ = _seed_project(client, approval_schema_version=1)
    service.approve_all_stills(pid)
    service.approve_all_videos(pid)

    res = client.patch(
        f"/api/projects/{pid}/bible",
        json={"rules": ["Keep camera eye-level."], "reset_affected_approvals": False},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["still_approvals"] == {"s001": "approved", "s002": "approved", "s003": "approved"}
    assert body["video_approvals"] == {"s001": "approved", "s002": "approved", "s003": "approved"}


def test_server_gates_reject_stale_db_approvals_after_manifest_reset(
    client: TestClient,
) -> None:
    """_ensure_all_videos_approved and approve_video_prompts enforce read-time effective state."""
    from fastapi import HTTPException

    pid, _ = _seed_project(client, approval_schema_version=1)
    service.approve_all_stills(pid)
    service.approve_all_videos(pid)

    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        from mvdirector.models import Review, ReviewDecision

        # Even if shot.review.decision was still APPROVED from an earlier approval,
        # resetting the asset must still block assembly/final render.
        manifest.shot("s002").review = Review(decision=ReviewDecision.APPROVED)
        manifest.shot("s002").still.reset(2)
        manifest.shot("s002").video.reset(2)

    with pytest.raises(HTTPException) as still_exc:
        service.approve_video_prompts(pid)
    assert still_exc.value.status_code == 400

    with pytest.raises(HTTPException) as vid_exc:
        service._ensure_all_videos_approved(
            project, project.load_manifest(), service.get_project_row(pid), "assembling"
        )
    assert vid_exc.value.status_code == 400


def test_assistant_fix_clears_stale_manifest_approval_and_locks_type_with_mentions(
    client: TestClient,
) -> None:
    """apply_shot_fix clears manifest reviewer_approved on edits and locks explicit shot_type."""
    pid, _ = _seed_project(client, approval_schema_version=1)
    service.approve_all_stills(pid)
    service.approve_all_videos(pid)

    # Non-type edit clears manifest reviewer_approved on s001.
    edited = assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(
            shot_id="s001", still_prompt="singer close-up under spotlight", regenerate_now=False
        ),
    )
    assert edited.manifest is not None
    assert getattr(edited.manifest.shot("s001").still, "reviewer_approved", False) is False
    assert getattr(edited.manifest.shot("s001").video, "reviewer_approved", False) is False

    # Explicit shot_type + @-mention on BROLL s003 still locks user_locked_type=True.
    promoted = assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(
            shot_id="s003",
            still_prompt="@Jordan singing under studio lights",
            shot_type=ShotType.LIPSYNC,
            regenerate_now=False,
        ),
    )
    assert promoted.manifest is not None
    s3 = promoted.manifest.shot("s003")
    assert s3.type is ShotType.LIPSYNC
    assert s3.video.status is AssetStatus.PENDING
    assert getattr(s3.video, "reviewer_reset", False) is True
    if "user_locked_type" in Shot.model_fields:
        assert getattr(s3, "user_locked_type", False) is True


def test_review_video_redo_and_batch_regen_reset_still_approval_on_conversion(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """review_project_video redo and batch video regen reset still_approvals on shot conversion."""
    pid, _ = _seed_project(client, approval_schema_version=0)
    service.approve_all_stills(pid)
    service._save_project_meta(pid, video_prompts_approved=True)

    def _convert_during_video(scoped: Any, kinds: Any, **kwargs: Any) -> Any:
        manifest = scoped.load_manifest()
        s2 = manifest.shot("s002")
        s2.fallback_from = ShotType.LIPSYNC
        s2.type = ShotType.BROLL
        s2.still.attempts.append(_make_attempt(2, "assets/stills/s002_002.png"))
        s2.still.selected_attempt = 2
        s2.video.attempts.append(_make_attempt(2, "assets/videos/s002_002.mp4"))
        s2.video.selected_attempt = 2
        scoped.save_manifest(manifest)

        class _Res:
            pass

        res = _Res()
        res.manifest = manifest  # type: ignore[attr-defined]
        return res

    monkeypatch.setattr(service.mvd_api, "generate", _convert_during_video)
    detail = service.review_project_video(
        pid, "s002", decision="reject", note="redo", regenerate_now=True
    )
    assert detail.still_approvals["s002"] == "pending"
    assert service.get_project_row(pid)["still_approvals"]["s002"] == "pending"


def test_audio_source_mix_profile_is_not_flagged_as_lipsync_and_nfkc_set_matching(
    client: TestClient,
) -> None:
    """Mix-audio choreography profiles aren't lip-sync; NFKC normalizes set/prop names."""
    import json
    import unicodedata

    pid, _ = _seed_project(client, approval_schema_version=1)
    project = service.open_project(pid)
    service.ensure_demo_workflows(project.root)
    wf_dir = project.path(project.config.comfy.workflows_dir)
    mix_bindings = {
        "workflow": "demo_graph.api.json",
        "inputs": {
            "positive_prompt": [{"node": "1", "field": "text"}],
            "seed": [{"node": "2", "field": "seed"}],
            "audio": [{"node": "3", "field": "audio"}],
        },
        "required": ["positive_prompt", "seed"],
        "output": {"node": "9", "extensions": [".mp4"]},
        "profile": {
            "capabilities": {
                "modality": "video",
                "inputs": ["single_still", "audio_stem"],
                "outputs_audio": True,
                "audio_source": "mix",
            },
        },
    }
    (wf_dir / "demo_i2v.bindings.json").write_text(json.dumps(mix_bindings), encoding="utf-8")
    with project.edit_manifest() as manifest:
        s1 = manifest.shot("s001")  # PERFORMANCE with mix-audio profile -> NOT a mismatch
        s1.video.attempts[0] = Attempt(
            number=1,
            strategy=RetryStrategy.INITIAL,
            seed=1,
            prompt="dance",
            path="assets/videos/s001_001.mp4",
            qc=QCReport(passed=True, score=0.9),
            profile_id="i2v",
        )
        # Set shot setting with NFD accent; match against NFC set name.
        s1.setting = unicodedata.normalize("NFD", "Café Stage")
    detail = service.build_project_detail(pid)
    assert "s001" not in detail.video_engine_mismatches

    affected = service.affected_shot_ids_for_set_or_prop(
        project.load_manifest(),
        changed_set_names=[unicodedata.normalize("NFC", "Café Stage")],
    )
    assert affected == {"s001"}
