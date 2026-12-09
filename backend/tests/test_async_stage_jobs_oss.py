# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Black-box acceptance and regression tests for OSS async stage jobs & auto-CPU draft."""

from __future__ import annotations

import io
import threading
import time
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from songfilm_api import service


def _wav_bytes(duration_s: float = 4.0, sr: int = 22050) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def _wait_until(predicate: Any, *, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for async OSS background job.")


def _create_prepared_demo_project(client: TestClient, title: str = "OSS Async Test") -> str:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Indie synthwave",
            "director_guidance": "Moody night rooftops",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    project_id = str(created.json()["id"])
    prep = client.post(
        f"/api/projects/{project_id}/prepare",
        files={"file": ("track.wav", _wav_bytes(4.0), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text
    return project_id


def test_oss_sync_default_and_async_stage_lifecycle_with_events(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    orig_pub = service._publish_project_event

    def _capture_event(project_id: str, event_type: str, payload: Any, ctx: Any) -> None:
        events.append((event_type, dict(payload)))
        orig_pub(project_id, event_type, payload, ctx)

    monkeypatch.setattr(service, "_publish_project_event", _capture_event)

    # 1. Sync backward compatibility when async_mode is omitted -> 200 OK + ProjectDetail
    sync_pid = _create_prepared_demo_project(client, "OSS Sync Compat")
    sync_plan = client.post(f"/api/projects/{sync_pid}/plan", json={"force": True})
    assert sync_plan.status_code == 200, sync_plan.text
    assert sync_plan.json()["id"] == sync_pid
    assert "job_id" not in sync_plan.json()
    assert sync_plan.json()["stage"] == "prompts_review"

    # 2. Async lifecycle across plan -> stills -> videos -> batch_fix
    pid = _create_prepared_demo_project(client, "OSS Async Lifecycle")

    # Query param ?async_mode=true on /plan
    plan_res = client.post(f"/api/projects/{pid}/plan?async_mode=true", json={"force": True})
    assert plan_res.status_code == 202, plan_res.text
    plan_body = plan_res.json()
    assert plan_body["operation"] == "plan"
    assert plan_body["status"] == "queued"
    assert plan_body["project"]["id"] == pid
    plan_job_id = plan_body["job_id"]

    _wait_until(
        lambda: any(
            ev == "job_updated"
            and p.get("job_id") == plan_job_id
            and p.get("status") == "completed"
            for ev, p in events
        )
    )
    plan_statuses = [
        p.get("status")
        for ev, p in events
        if ev == "job_updated" and p.get("job_id") == plan_job_id
    ]
    assert plan_statuses == ["queued", "running", "completed"]
    assert client.get(f"/api/projects/{pid}").json()["stage"] == "prompts_review"

    assert client.post(f"/api/projects/{pid}/prompts/approve", json={}).status_code == 200

    # Body async_mode=True on /stills/generate
    stills_res = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"skip_preflight": True, "async_mode": True},
    )
    assert stills_res.status_code == 202, stills_res.text
    stills_job_id = stills_res.json()["job_id"]
    assert stills_res.json()["operation"] == "stills"
    _wait_until(
        lambda: any(
            ev == "job_updated"
            and p.get("job_id") == stills_job_id
            and p.get("status") == "completed"
            for ev, p in events
        )
    )
    assert client.post(f"/api/projects/{pid}/stills/approve-all", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve", json={}).status_code == 200

    # Body async_mode=True on /videos/generate (also triggers auto-CPU draft assembly)
    videos_res = client.post(
        f"/api/projects/{pid}/videos/generate",
        json={"draft": True, "async_mode": True},
    )
    assert videos_res.status_code == 202, videos_res.text
    videos_job_id = videos_res.json()["job_id"]
    assert videos_res.json()["operation"] == "videos"
    _wait_until(
        lambda: any(
            ev == "job_updated"
            and p.get("job_id") == videos_job_id
            and p.get("status") == "completed"
            for ev, p in events
        )
    )
    after_videos = client.get(f"/api/projects/{pid}").json()
    assert after_videos["assembled_video_path"] is not None
    # Auto-draft must leave video_approvals editable (never frozen as "approved")
    assert all(val != "approved" for val in after_videos["video_approvals"].values())

    shot_ids = [s["id"] for s in after_videos["manifest"]["shots"][:2]]
    assert shot_ids

    # Async /shots/regenerate with notes_by_shot & prompt_overrides_by_shot
    batch_res = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={
            "target": "video",
            "shot_ids": shot_ids,
            "draft": True,
            "async_mode": True,
            "notes_by_shot": {shot_ids[0]: "Keep steady tracking motion"},
            "prompt_overrides_by_shot": {shot_ids[0]: "Slow dolly push through neon rain"},
        },
    )
    assert batch_res.status_code == 202, batch_res.text
    batch_job_id = batch_res.json()["job_id"]
    assert batch_res.json()["operation"] == "batch_fix"
    _wait_until(
        lambda: any(
            ev == "job_updated"
            and p.get("job_id") == batch_job_id
            and p.get("status") == "completed"
            for ev, p in events
        )
    )
    after_batch = client.get(f"/api/projects/{pid}").json()
    first_shot = next(s for s in after_batch["manifest"]["shots"] if s["id"] == shot_ids[0])
    assert first_shot["motion_prompt"] == "Slow dolly push through neon rain"
    assert after_batch["assembled_video_path"] is not None
    assert all(val != "approved" for val in after_batch["video_approvals"].values())


def test_oss_async_409_busy_guard(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    pid = _create_prepared_demo_project(client, "OSS Busy Guard")
    started = threading.Event()
    release = threading.Event()
    orig_plan = service.analyze_and_plan_prompts

    def _blocking_plan(*args: Any, **kwargs: Any) -> Any:
        started.set()
        release.wait(timeout=5.0)
        return orig_plan(*args, **kwargs)

    monkeypatch.setattr(service, "analyze_and_plan_prompts", _blocking_plan)

    first = client.post(f"/api/projects/{pid}/plan?async_mode=true", json={"force": True})
    assert first.status_code == 202, first.text
    assert started.wait(timeout=3.0)

    try:
        second = client.post(f"/api/projects/{pid}/plan?async_mode=true", json={"force": True})
        assert second.status_code == 409, second.text
    finally:
        release.set()

    _wait_until(lambda: not service.is_project_busy(pid))


def test_oss_maybe_auto_assemble_draft_guards_and_error_isolation(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = _create_prepared_demo_project(client, "OSS Draft Guards")
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/approve-all", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve", json={}).status_code == 200
    vid_resp = client.post(f"/api/projects/{pid}/videos/generate", json={"draft": True})
    assert vid_resp.status_code == 200

    # 1. Skips cleanly when final_render is active in project metadata
    assemble_calls = 0
    orig_assemble = service.assemble_project_video

    def _counting_assemble(*args: Any, **kwargs: Any) -> Any:
        nonlocal assemble_calls
        assemble_calls += 1
        return orig_assemble(*args, **kwargs)

    monkeypatch.setattr(service, "assemble_project_video", _counting_assemble)
    ctx = service.current_request_context()
    store = service.get_extensions().metadata_store
    store.save_final_render(
        pid,
        {"status": "running", "resolution": "1080p"},
        service._utc_now_ms(),
        ctx,
    )
    assert service.maybe_auto_assemble_draft(pid) is None
    assert assemble_calls == 0

    store.update_project(pid, {"final_render": None}, ctx)

    # 2. Assembly failure is logged and returns None without raising
    def _failing_assemble(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Simulated FFmpeg failure")

    monkeypatch.setattr(service, "assemble_project_video", _failing_assemble)
    assert service.maybe_auto_assemble_draft(pid) is None


def test_oss_batch_regenerate_notes_and_overrides_validation(client: TestClient) -> None:
    pid = _create_prepared_demo_project(client, "OSS Batch Validation")

    bad_shot_key = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={
            "target": "still",
            "shot_ids": ["sh_01"],
            "notes_by_shot": {"../bad": "Invalid id"},
        },
    )
    assert bad_shot_key.status_code == 422

    bad_leading_underscore = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={
            "target": "video",
            "shot_ids": ["sh_01"],
            "prompt_overrides_by_shot": {"_bad": "Invalid id"},
        },
    )
    assert bad_leading_underscore.status_code == 422

    too_long_note = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={
            "target": "still",
            "shot_ids": ["sh_01"],
            "notes_by_shot": {"sh_01": "x" * 1001},
        },
    )
    assert too_long_note.status_code == 422

    too_long_override = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={
            "target": "video",
            "shot_ids": ["sh_01"],
            "prompt_overrides_by_shot": {"sh_01": "y" * 1001},
        },
    )
    assert too_long_override.status_code == 422

    for bad_shot_id in ("../etc/passwd", "s001\r\nInjected", "A" * 65, "_leading_underscore"):
        bad_id_resp = client.post(
            f"/api/projects/{pid}/shots/regenerate",
            json={"target": "still", "shot_ids": [bad_shot_id]},
        )
        assert bad_id_resp.status_code == 422, f"Expected 422 for {bad_shot_id!r}"
