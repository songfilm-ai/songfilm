# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-30: motion-edit camera_move re-sync/clear and polyphony toggle."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mvdirector.config import PlanningConfig
from mvdirector.models import (
    AssetStatus,
    Attempt,
    CameraMove,
    QCReport,
    RetryStrategy,
    update_shot_spec,
)

from songfilm_api import assistant, db, main, service
from songfilm_api.schemas import (
    ApplySuggestedFixRequest,
    ShotPromptUpdate,
    ShotSpecUpdate,
    UpdatePipelineSettingsRequest,
    UpdatePromptsRequest,
)


def _setup_planned_demo_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SONGFILM_DEMO_MODE", "true")
    db.init_db()
    with TestClient(main.app) as client:
        created = client.post(
            "/api/projects", json={"title": "SF30 Motion Sync", "demo_mode": True}
        )
        assert created.status_code in (200, 201), created.text
        pid = str(created.json()["id"])
        project = service.open_project(pid)
        inputs_dir = project.path("inputs")
        inputs_dir.mkdir(parents=True, exist_ok=True)
        import io

        import numpy as np
        import soundfile as sf

        sr = 22050
        t = np.arange(int(8.0 * sr), dtype=np.float32) / sr
        sig = 0.25 * np.sin(2 * np.pi * 2.0 * t) * np.sin(2 * np.pi * 110.0 * t)
        buf = io.BytesIO()
        sf.write(buf, np.clip(sig, -0.95, 0.95), sr, format="WAV")
        upload = client.post(
            f"/api/projects/{pid}/inputs",
            files={"mix": ("mix.wav", buf.getvalue(), "audio/wav")},
        )
        assert upload.status_code == 200, upload.text
        planned = client.post(f"/api/projects/{pid}/plan", json={})
        assert planned.status_code == 200, planned.text
    return pid


def _seed_camera_move(pid: str, shot_id: str, move: CameraMove) -> None:
    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        shot = manifest.shot(shot_id)
        update_shot_spec(shot, camera_move=move)


def test_update_prompts_clears_or_resyncs_stale_camera_move_on_motion_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _setup_planned_demo_project(tmp_path, monkeypatch)
    project = service.open_project(pid)
    sid = project.load_manifest().shots[0].id

    # 1. Seed stale camera_move=ORBIT, then edit motion_prompt to pure subject motion -> cleared.
    _seed_camera_move(pid, sid, CameraMove.ORBIT)
    service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(id=sid, motion_prompt="Performer turns head gently in warm light.")
            ]
        ),
    )
    shot_after_clear = service.open_project(pid).load_manifest().shot(sid)
    assert shot_after_clear.spec is not None
    assert shot_after_clear.spec.camera_move is None

    # 2. Edit motion_prompt to specify a static camera -> re-synced to CameraMove.STATIC.
    _seed_camera_move(pid, sid, CameraMove.CRANE_RISE)
    service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    motion_prompt="Locked-off static camera while shoulders settle softly.",
                )
            ]
        ),
    )
    shot_after_static = service.open_project(pid).load_manifest().shot(sid)
    assert shot_after_static.spec is not None
    assert shot_after_static.spec.camera_move is CameraMove.STATIC

    # 3. Explicit camera_move in the same request wins over prose parsing.
    service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    motion_prompt="Performer glances toward the window.",
                    camera_move="slow_pull_back",
                )
            ]
        ),
    )
    shot_after_explicit = service.open_project(pid).load_manifest().shot(sid)
    assert shot_after_explicit.spec is not None
    assert shot_after_explicit.spec.camera_move is CameraMove.SLOW_PULL_BACK

    # 4. Editing via spec.motion_action without spec.camera_move also re-syncs/clears.
    service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    spec=ShotSpecUpdate(motion_action="Slow pan left across the room."),
                )
            ]
        ),
    )
    shot_after_spec = service.open_project(pid).load_manifest().shot(sid)
    assert shot_after_spec.spec is not None
    assert shot_after_spec.spec.camera_move is CameraMove.PAN_LEFT


def test_review_batch_and_assistant_motion_edits_resync_camera_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _setup_planned_demo_project(tmp_path, monkeypatch)
    project = service.open_project(pid)
    sid = project.load_manifest().shots[0].id
    with project.edit_manifest() as manifest:
        sh = manifest.shot(sid)
        update_shot_spec(sh, camera_move=CameraMove.ORBIT)
        sh.still.status = AssetStatus.PASSED
        sh.still.attempts = [
            Attempt(
                number=1,
                strategy=RetryStrategy.INITIAL,
                seed=1,
                prompt="s",
                path="assets/stills/s1.png",
                qc=QCReport(passed=True, score=0.9),
            )
        ]
        sh.still.selected_attempt = 1
        sh.video.status = AssetStatus.PASSED
        sh.video.attempts = [
            Attempt(
                number=1,
                strategy=RetryStrategy.INITIAL,
                seed=1,
                prompt="m",
                path="assets/videos/s1.mp4",
                qc=QCReport(passed=True, score=0.9),
            )
        ]
        sh.video.selected_attempt = 1
    service._save_project_meta(
        pid, stage="videos_review", prompts_approved=True, video_prompts_approved=True
    )

    # Single-shot video review rejection with prompt_override clears stale ORBIT.
    service.review_project_video(
        pid,
        sid,
        decision="reject",
        note="Keep camera calm",
        prompt_override="Performer exhales softly with gentle head tilt.",
        regenerate_now=False,
    )
    after_review = service.open_project(pid).load_manifest().shot(sid)
    assert after_review.spec is not None and after_review.spec.camera_move is None

    # Assistant apply_shot_fix with motion_prompt re-syncs stale CRANE_DROP -> SLOW_PUSH_IN.
    _seed_camera_move(pid, sid, CameraMove.CRANE_DROP)
    assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(
            shot_id=sid,
            target_asset="video",
            motion_prompt="Slow push-in as performer looks toward camera.",
            regenerate_now=False,
        ),
    )
    after_assistant = service.open_project(pid).load_manifest().shot(sid)
    assert after_assistant.spec is not None
    assert after_assistant.spec.camera_move is CameraMove.SLOW_PUSH_IN


def test_suppress_polyphonic_lipsync_pipeline_setting_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _setup_planned_demo_project(tmp_path, monkeypatch)
    detail = service.build_project_detail(pid)
    assert detail.pipeline_settings.suppress_polyphonic_lipsync is True

    if "suppress_polyphonic_lipsync" in PlanningConfig.model_fields:
        updated = service.update_pipeline_settings(
            pid, UpdatePipelineSettingsRequest(suppress_polyphonic_lipsync=False)
        )
        assert updated.pipeline_settings.suppress_polyphonic_lipsync is False
        assert service.open_project(pid).config.planning.suppress_polyphonic_lipsync is False
    else:
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            service.update_pipeline_settings(
                pid, UpdatePipelineSettingsRequest(suppress_polyphonic_lipsync=False)
            )
        assert exc_info.value.status_code == 400
