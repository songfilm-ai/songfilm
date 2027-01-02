# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-175: per-shot Autopilot completed_shots tracking across stills & videos."""

from __future__ import annotations

import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from mvdirector.models import (
    AssetKind,
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Manifest,
    RetryStrategy,
    Shot,
    ShotType,
)

from songfilm_api import service
from songfilm_api.extensions import RequestContext, use_request_context
from songfilm_api.schemas import AutopilotJob


def _wav_bytes(duration_s: float = 8.0, sr: int = 22050) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def _wait_for_autopilot(
    client: TestClient,
    project_id: str,
    target_statuses: tuple[str, ...],
    *,
    timeout: float = 120.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        detail = client.get(f"/api/projects/{project_id}").json()
        ap = detail.get("autopilot")
        if isinstance(ap, dict):
            last = ap
            if ap.get("status") in target_statuses:
                return dict(detail)
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for autopilot in {target_statuses}; last={last}")


def _create_prepared_demo_project(client: TestClient, title: str) -> str:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Ambient electronic",
            "director_guidance": "Coastal twilight skyline",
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
    return pid


def _capture_autopilot_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> list[dict[str, Any]]:
    updates: list[dict[str, Any]] = []
    orig_pub = service._publish_project_event

    def _recording_pub(project_id: str, event_type: str, payload: Any, ctx: Any) -> None:
        if event_type == "autopilot_updated" and isinstance(payload, dict):
            updates.append(dict(payload))
        orig_pub(project_id, event_type, payload, ctx)

    monkeypatch.setattr(service, "_publish_project_event", _recording_pub)
    return updates


def _assert_incremental_stage_progression(
    updates: list[dict[str, Any]],
    *,
    step: str,
    expected_start: int,
    expected_end: int,
) -> None:
    stage_vals = [
        int(u["completed_shots"])
        for u in updates
        if u.get("status") == "running" and u.get("current_step") == step
    ]
    assert stage_vals, f"No running updates captured for step={step!r}"
    assert stage_vals[0] == expected_start, (
        f"Expected step={step!r} to start at {expected_start}, got sequence {stage_vals}"
    )
    assert stage_vals[-1] == expected_end, (
        f"Expected step={step!r} to end at {expected_end}, got sequence {stage_vals}"
    )
    # Must be monotonically non-decreasing and observe intermediate per-shot increments.
    for prev, cur in zip(stage_vals, stage_vals[1:], strict=False):
        assert cur >= prev, f"step={step!r} regressed: {stage_vals}"
        assert cur <= expected_end, f"step={step!r} exceeded total: {stage_vals}"
    if expected_end - expected_start >= 2:
        distinct = sorted(set(stage_vals))
        assert len(distinct) >= 3, (
            f"Expected incremental per-shot updates for step={step!r}, got {stage_vals}"
        )


def test_checkpoint_autopilot_tracks_stills_incrementally_and_resets_for_videos(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Checkpoint Autopilot increments stills 0->N, resets videos to 0, then increments 0->N."""
    updates = _capture_autopilot_updates(monkeypatch)
    pid = _create_prepared_demo_project(client, "SF-175 Checkpoint Progress")

    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": ["screening_room"]},
    )
    assert start_res.status_code == 202, start_res.text

    done = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    total_shots = len(done["manifest"]["shots"])
    assert total_shots >= 2

    _assert_incremental_stage_progression(
        updates, step="stills", expected_start=0, expected_end=total_shots
    )
    _assert_incremental_stage_progression(
        updates, step="videos", expected_start=0, expected_end=total_shots
    )


def test_legacy_full_autopilot_tracks_stills_and_resets_videos_incrementally(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy 1-click Autopilot (checkpoints=[]) tracks stills 0->N and resets videos 0->N."""
    updates = _capture_autopilot_updates(monkeypatch)
    pid = _create_prepared_demo_project(client, "SF-175 Legacy Progress")

    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": []},
    )
    assert start_res.status_code == 202, start_res.text

    done = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    total_shots = len(done["manifest"]["shots"])
    assert total_shots >= 2

    _assert_incremental_stage_progression(
        updates, step="stills", expected_start=0, expected_end=total_shots
    )
    _assert_incremental_stage_progression(
        updates, step="videos", expected_start=0, expected_end=total_shots
    )


def test_autopilot_resume_counts_preexisting_passed_shots_and_excludes_failed_shots(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resuming mid-stage starts at already-passed shots (excluding failed) and resets on videos."""
    pid = _create_prepared_demo_project(client, "SF-175 Partial Resume Progress")
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve", json={}).status_code == 200

    proj = service.open_project(pid)
    manifest = proj.load_manifest()
    assert len(manifest.shots) >= 3
    first_id, second_id = manifest.shots[0].id, manifest.shots[1].id

    # Generate only the first two stills, then mark the second still EXHAUSTED/failed QC.
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"shot_ids": [first_id, second_id], "skip_preflight": True},
        ).status_code
        == 200
    )
    with proj.edit_manifest() as ed:
        failed_shot = ed.shot(second_id)
        failed_shot.still.status = AssetStatus.EXHAUSTED
        failed_shot.still.accepted_by_reviewer = False
        if failed_shot.still.attempts and failed_shot.still.attempts[0].qc is not None:
            failed_shot.still.attempts[0].qc.passed = False

    # Pre-generate 1 video clip on the first shot so videos resume starts at 1 (not stale N!).
    service._save_project_meta(pid, stage="videos_review", video_prompts_approved=True)
    service.generate_project_videos(pid, shot_ids=[first_id], draft=True, auto_draft_assemble=False)
    meta = service.get_project_row(pid)
    approvals = dict(meta["still_approvals"])
    approvals[second_id] = "rejected"
    service._save_project_meta(pid, still_approvals=approvals)

    updates = _capture_autopilot_updates(monkeypatch)
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["screening_room"],
            "auto_continue_if_qc_pass_rate_gte": 0.0,
        },
    )
    assert start_res.status_code == 202, start_res.text

    done = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    total_shots = len(done["manifest"]["shots"])

    # Stills starts at 1 (first_id passed; second_id failed/rejected is NOT counted!) and ends at
    # total_shots - 1 (all remaining pending stills pass, while second_id stayed rejected/failed).
    _assert_incremental_stage_progression(
        updates, step="stills", expected_start=1, expected_end=total_shots - 1
    )
    # Videos immediately resets from (total_shots - 1) to 1 (first_id video already passed) and
    # increments up to total_shots as the remaining video clips complete.
    _assert_incremental_stage_progression(
        updates, step="videos", expected_start=1, expected_end=total_shots
    )


def test_mix_mode_checkpoint_autopilot_resets_completed_shots_between_stills_and_videos(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mix Mode (clips) tracks stills 0->N and immediately resets completed_shots to 0 on videos."""
    created = client.post(
        "/api/projects",
        json={
            "title": "SF-175 Mix Clips Progress",
            "music_style": "Melodic synth set",
            "director_guidance": "Kinetic twilight architecture",
            "demo_mode": True,
            "mode": "mix",
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert (
        client.patch(
            f"/api/projects/{pid}/mode",
            json={
                "demo_mode": True,
                "mix_config": {
                    "visual_source": "clips",
                    "clips_per_segment": 1,
                    "clip_seconds": 4.0,
                    "xfade_seconds": 1.0,
                },
            },
        ).status_code
        == 200
    )

    updates = _capture_autopilot_updates(monkeypatch)
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": ["screening_room"]},
    )
    assert start_res.status_code == 202, start_res.text

    done = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    total_shots = len(done["manifest"]["shots"])
    assert total_shots >= 3

    _assert_incremental_stage_progression(
        updates, step="stills", expected_start=0, expected_end=total_shots
    )
    _assert_incremental_stage_progression(
        updates, step="videos", expected_start=0, expected_end=total_shots
    )


def test_stage_tracker_concurrency_dedup_asset_filter_pause_and_cleanup(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent worker events stay race-free, bounded, tenant-scoped, and respect pause."""
    pid = _create_prepared_demo_project(client, "SF-175 Tracker Unit")
    seen_contexts: list[str] = []
    saved_counts: list[int] = []

    def _recording_save(project_id: str, job_obj: AutopilotJob) -> None:
        assert project_id == pid
        seen_contexts.append(service.current_request_context().tenant_id)
        saved_counts.append(job_obj.completed_shots)

    monkeypatch.setattr(service, "_save_autopilot_job", _recording_save)

    job = AutopilotJob(
        status="running",
        current_step="videos",
        step_index=4,
        total_steps=6,
        completed_shots=1,
        total_shots=4,
        started_at=service._utc_now_ms(),
    )
    pause_ev = threading.Event()
    tenant_ctx = RequestContext(tenant_id="tenant-sf175", user_id="user-1")

    with (
        use_request_context(tenant_ctx),
        service._track_autopilot_stage_shots(
            pid,
            job,
            asset_kind=AssetKind.VIDEO,
            initial_completed={"s01"},
            total_shots=4,
            pause_event=pause_ev,
        ),
    ):
        # Emit mismatched asset event, exhausted event, duplicate passed events, and over-limit
        # events concurrently from ThreadPoolExecutor workers (no inherited contextvars!).
        def _emit(ev: dict[str, Any]) -> None:
            service._update_autopilot_progress_from_event(pid, ev)

        events = [
            {"kind": "asset_passed", "asset": "still", "shot_id": "s02"},  # wrong asset -> ignored
            {"kind": "attempt_started", "asset": "video", "shot_id": "s02"},
            {"kind": "asset_exhausted", "asset": "video", "shot_id": "s02"},  # failed -> no inc
            {"kind": "asset_passed", "asset": "video", "shot_id": "s01"},  # already done -> dedup
            {"kind": "asset_passed", "asset": "video", "shot_id": "s03"},  # -> 2
            {"kind": "asset_passed", "asset": "video", "shot_id": "s03"},  # dup -> still 2
            {"kind": "asset_passed", "asset": "video", "shot_id": "s04"},  # -> 3
            {"kind": "asset_passed", "asset": "video", "shot_id": "s05"},  # -> 4 (capped)
            {"kind": "asset_passed", "asset": "video", "shot_id": "s06"},  # capped at total_shots=4
        ]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(_emit, events))

        assert job.completed_shots == 4
        assert all(c <= 4 for c in saved_counts)
        assert seen_contexts and all(tid == "tenant-sf175" for tid in seen_contexts)

        # Once pause_event is set, later events must not persist or mutate job.
        before_saves = len(saved_counts)
        pause_ev.set()
        service._update_autopilot_progress_from_event(
            pid, {"kind": "attempt_started", "asset": "video", "shot_id": "s99"}
        )
        assert len(saved_counts) == before_saves
        assert job.current_shot_id != "s99"

    # Tracker is always cleaned up after context exit.
    assert pid not in service._AUTOPILOT_STAGE_TRACKERS

    # Tracker is also cleaned up when an exception is raised inside the block.
    with (
        pytest.raises(RuntimeError, match="boom"),
        service._track_autopilot_stage_shots(
            pid,
            job,
            asset_kind=AssetKind.STILL,
            initial_completed=set(),
            total_shots=4,
            pause_event=threading.Event(),
        ),
    ):
        raise RuntimeError("boom")
    assert pid not in service._AUTOPILOT_STAGE_TRACKERS


def test_stage_tracker_never_overwrites_pause_persisted_by_another_process(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pause written by another process (API vs worker) must survive per-shot progress saves.

    The worker's in-memory pause event is only set after the remote cancel signal arrives, so a
    still/video passing in that window must not persist ``status='running'`` over ``paused``.
    """
    pid = _create_prepared_demo_project(client, "SF-175 Cross-Process Pause")
    job = AutopilotJob(
        status="running",
        current_step="stills",
        step_index=3,
        total_steps=6,
        completed_shots=0,
        total_shots=4,
        started_at=service._utc_now_ms(),
    )
    service._save_autopilot_job(pid, job)

    # Another process pauses the run: only the persisted row changes, not this process's event.
    paused = job.model_copy(deep=True)
    paused.status = "paused"
    service._save_autopilot_job(pid, paused)

    pause_ev = threading.Event()
    with service._track_autopilot_stage_shots(
        pid,
        job,
        asset_kind=AssetKind.STILL,
        initial_completed=set(),
        total_shots=4,
        pause_event=pause_ev,
    ):
        service._update_autopilot_progress_from_event(
            pid, {"kind": "asset_passed", "asset": "still", "shot_id": "s01"}
        )
    persisted = service.get_project_row(pid)["autopilot"]
    assert persisted["status"] == "paused"
    assert persisted["completed_shots"] == 0

    # A newer run (different started_at) is also never overwritten by a stale tracker.
    newer = job.model_copy(deep=True)
    newer.status = "running"
    newer.started_at = "2099-01-01T00:00:00.000Z"
    newer.completed_shots = 0
    service._save_autopilot_job(pid, newer)
    with service._track_autopilot_stage_shots(
        pid,
        job,
        asset_kind=AssetKind.STILL,
        initial_completed=set(),
        total_shots=4,
        pause_event=threading.Event(),
    ):
        service._update_autopilot_progress_from_event(
            pid, {"kind": "asset_passed", "asset": "still", "shot_id": "s02"}
        )
    persisted = service.get_project_row(pid)["autopilot"]
    assert persisted["started_at"] == "2099-01-01T00:00:00.000Z"
    assert persisted["completed_shots"] == 0

    # Sanity: the same run still persists progress while its row is running.
    service._save_autopilot_job(pid, job)
    with service._track_autopilot_stage_shots(
        pid,
        job,
        asset_kind=AssetKind.STILL,
        initial_completed=set(),
        total_shots=4,
        pause_event=threading.Event(),
    ):
        service._update_autopilot_progress_from_event(
            pid, {"kind": "asset_passed", "asset": "still", "shot_id": "s03"}
        )
    assert service.get_project_row(pid)["autopilot"]["completed_shots"] >= 1


def _shot_with_video(
    shot_id: str,
    *,
    status: AssetStatus,
    has_selected: bool = True,
    accepted_by_reviewer: bool = False,
) -> Shot:
    attempts = (
        [
            Attempt(
                number=1,
                strategy=RetryStrategy.INITIAL,
                seed=42,
                prompt="test",
                path=f"v/{shot_id}.mp4",
            )
        ]
        if has_selected
        else []
    )
    return Shot(
        id=shot_id,
        index=0,
        start=0.0,
        end=4.0,
        type=ShotType.BROLL,
        audio_slice=AudioSlice(path=f"audio/{shot_id}.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=96,
        video=AssetState(
            status=status,
            attempts=attempts,
            selected_attempt=1 if has_selected else None,
            accepted_by_reviewer=accepted_by_reviewer,
        ),
    )


def test_completed_video_shot_ids_honors_video_approvals_symmetrically() -> None:
    """_completed_video_shot_ids matches _still_passed_qc and frontend video_approvals 1:1."""
    shots = [
        # 1) passed + selected + video_approvals="rejected" -> NOT counted (0)
        _shot_with_video("s_passed_rejected", status=AssetStatus.PASSED),
        # 2) exhausted + selected + accepted_by_reviewer + video_approvals="rejected" -> NOT counted
        _shot_with_video(
            "s_exhausted_accepted_rejected",
            status=AssetStatus.EXHAUSTED,
            accepted_by_reviewer=True,
        ),
        # 3) exhausted + selected + not accepted + video_approvals="approved" -> counted (1)
        _shot_with_video("s_exhausted_approved", status=AssetStatus.EXHAUSTED),
        # 4) exhausted + selected + not accepted + no approval -> NOT counted (0)
        _shot_with_video("s_exhausted_plain", status=AssetStatus.EXHAUSTED),
        # 5) passed + selected + no approval -> counted (1)
        _shot_with_video("s_passed_plain", status=AssetStatus.PASSED),
        # 6) case-insensitive / whitespace approvals + non-pending/selected guards
        _shot_with_video("s_passed_mixed_rejected", status=AssetStatus.PASSED),
        _shot_with_video("s_exhausted_mixed_approved", status=AssetStatus.EXHAUSTED),
        _shot_with_video("s_pending_approved", status=AssetStatus.PENDING),
        _shot_with_video(
            "s_exhausted_no_selected_approved",
            status=AssetStatus.EXHAUSTED,
            has_selected=False,
        ),
    ]
    manifest = Manifest(title="SF-175 Video Approvals Parity", duration=16.0, fps=24, shots=shots)
    approvals = {
        "s_passed_rejected": "rejected",
        "s_exhausted_accepted_rejected": "rejected",
        "s_exhausted_approved": "approved",
        "s_passed_mixed_rejected": " ReJeCtEd ",
        "s_exhausted_mixed_approved": " Approved ",
        "s_pending_approved": "approved",
        "s_exhausted_no_selected_approved": "approved",
    }

    completed = service._completed_video_shot_ids(manifest, approvals)
    assert completed == {
        "s_exhausted_approved",
        "s_passed_plain",
        "s_exhausted_mixed_approved",
    }

    # Backward-compatible default (video_approvals=None) still counts passed + accepted shots.
    completed_default = service._completed_video_shot_ids(manifest)
    assert completed_default == {
        "s_passed_rejected",
        "s_exhausted_accepted_rejected",
        "s_passed_plain",
        "s_passed_mixed_rejected",
    }


def test_autopilot_videos_resume_honors_video_approvals_reject_and_approve(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Autopilot videos step excludes rejected videos and counts approved exhausted videos."""
    pid = _create_prepared_demo_project(client, "SF-175 Video Approvals Resume")
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve", json={}).status_code == 200
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"skip_preflight": True},
        ).status_code
        == 200
    )

    proj = service.open_project(pid)
    manifest = proj.load_manifest()
    assert len(manifest.shots) >= 3
    rejected_id, approved_exhausted_id = manifest.shots[0].id, manifest.shots[1].id

    service._save_project_meta(pid, stage="videos_review", video_prompts_approved=True)
    service.generate_project_videos(
        pid,
        shot_ids=[rejected_id, approved_exhausted_id],
        draft=True,
        auto_draft_assemble=False,
    )
    with proj.edit_manifest() as ed:
        ex_shot = ed.shot(approved_exhausted_id)
        ex_shot.video.status = AssetStatus.EXHAUSTED
        ex_shot.video.accepted_by_reviewer = False

    meta = service.get_project_row(pid)
    video_approvals = dict(meta["video_approvals"])
    video_approvals[rejected_id] = "rejected"
    video_approvals[approved_exhausted_id] = "approved"
    service._save_project_meta(pid, video_approvals=video_approvals)

    updates = _capture_autopilot_updates(monkeypatch)
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["screening_room"],
            "auto_continue_if_qc_pass_rate_gte": 0.0,
        },
    )
    assert start_res.status_code == 202, start_res.text

    done = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    total_shots = len(done["manifest"]["shots"])

    # Videos starts at 1 (counts approved_exhausted_id; excludes rejected_id!) and ends at
    # total_shots - 1 (all remaining pending videos pass while rejected_id stays rejected).
    _assert_incremental_stage_progression(
        updates, step="videos", expected_start=1, expected_end=total_shots - 1
    )
