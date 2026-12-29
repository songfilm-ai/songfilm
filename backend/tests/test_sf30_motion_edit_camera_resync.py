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
    MixChapter,
    QCReport,
    RetryStrategy,
    update_shot_spec,
)

from songfilm_api import assistant, db, main, service
from songfilm_api.schemas import (
    ApplySuggestedFixRequest,
    MixChapterUpdate,
    ShotPromptUpdate,
    ShotSpecUpdate,
    UpdatePipelineSettingsRequest,
    UpdatePromptsRequest,
)


def _setup_planned_demo_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, duration_s: float = 8.0
) -> str:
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
        t = np.arange(int(duration_s * sr), dtype=np.float32) / sr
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
    detail_after_clear = service.update_prompts(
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
    composed_clear = detail_after_clear.composed_prompts[sid]
    assert composed_clear.resolved_camera_move == "static"
    assert "orbit" not in composed_clear.composed_motion_prompt.lower()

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
    detail_after_explicit = service.update_prompts(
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
    assert detail_after_explicit.composed_prompts[sid].resolved_camera_move == "slow_pull_back"

    # 4. Non-motion edits and unchanged motion echoes preserve existing camera_move.
    service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    still_prompt="Performer stands beside a tall glass window in evening dusk.",
                    motion_prompt="Performer glances toward the window.",
                )
            ]
        ),
    )
    shot_after_echo = service.open_project(pid).load_manifest().shot(sid)
    assert shot_after_echo.spec is not None
    assert shot_after_echo.spec.camera_move is CameraMove.SLOW_PULL_BACK

    service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    spec=ShotSpecUpdate(
                        motion_action="Performer glances toward the window.",
                        atmosphere_cue="Soft mist drifts past the windowpane.",
                    ),
                )
            ]
        ),
    )
    shot_after_spec_echo = service.open_project(pid).load_manifest().shot(sid)
    assert shot_after_spec_echo.spec is not None
    assert shot_after_spec_echo.spec.camera_move is CameraMove.SLOW_PULL_BACK

    # 5. Editing via spec.motion_action without spec.camera_move also re-syncs/clears,
    #    while explicit spec.camera_move wins when supplied in the same request.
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

    service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    spec=ShotSpecUpdate(
                        motion_action="Performer exhales quietly in stillness.",
                        camera_move="slow_push_in",
                    ),
                )
            ]
        ),
    )
    shot_after_spec_explicit = service.open_project(pid).load_manifest().shot(sid)
    assert shot_after_spec_explicit.spec is not None
    assert shot_after_spec_explicit.spec.camera_move is CameraMove.SLOW_PUSH_IN


def test_relit_driving_video_and_chapter_motion_edits_resync_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _setup_planned_demo_project(tmp_path, monkeypatch, duration_s=14.0)
    project = service.open_project(pid)
    manifest = project.load_manifest()
    shots = manifest.shots
    assert len(shots) >= 3
    s_inherit, s_custom_relit, s_spec_explicit = shots[0].id, shots[1].id, shots[2].id
    old_style = "Slow orbit around the stage."

    with project.edit_manifest() as editable:
        # Shot 0 inherits chapter motion_style with stale ORBIT camera_move.
        sh0 = editable.shot(s_inherit)
        update_shot_spec(sh0, motion_action=old_style, camera_move=CameraMove.ORBIT)

        # Shot 1 is a legacy relit driving-video shot (spec=None + stale legacy motion_prompt).
        sh1 = editable.shot(s_custom_relit)
        sh1.spec = None
        sh1.motion_prompt = old_style
        sh1.driving_video = "inputs/driving_videos/ref.mp4"
        sh1.driving_video_prompt = "Custom user relit lighting shimmer."

        # Shot 2 also inherits old_style, but will get an explicit spec.motion_action in req.shots.
        sh2 = editable.shot(s_spec_explicit)
        update_shot_spec(sh2, motion_action=old_style, camera_move=CameraMove.ORBIT)

        editable.chapters = [
            MixChapter(
                id="ch1",
                index=0,
                start=0.0,
                end=max(sh2.end, 4.0),
                title="Chapter 1",
                bpm=120.0,
                motion_style=old_style,
                shot_ids=[s_inherit, s_custom_relit, s_spec_explicit],
            )
        ]

    # Chapter motion_style update clears camera_move on inheriting shot, preserves custom relit
    # driving_video_prompt, and defers to explicit spec.motion_action on s_spec_explicit.
    service.update_prompts(
        pid,
        UpdatePromptsRequest(
            chapters=[
                MixChapterUpdate(
                    id="ch1",
                    motion_style="Gentle ambient sway under warm lights.",
                )
            ],
            shots=[
                ShotPromptUpdate(
                    id=s_spec_explicit,
                    spec=ShotSpecUpdate(motion_action="Slow tilt up toward the ceiling rafters."),
                )
            ],
        ),
    )
    reloaded = service.open_project(pid).load_manifest()
    sh0_after = reloaded.shot(s_inherit)
    assert sh0_after.spec is not None
    assert sh0_after.spec.motion_action == "Gentle ambient sway under warm lights."
    assert sh0_after.spec.camera_move is None

    sh1_after_ch = reloaded.shot(s_custom_relit)
    assert sh1_after_ch.driving_video_prompt == "Custom user relit lighting shimmer."

    sh2_after = reloaded.shot(s_spec_explicit)
    assert sh2_after.spec is not None
    assert sh2_after.spec.camera_move is CameraMove.TILT_UP

    # Directly editing the legacy relit shot (spec=None) materializes spec with cleared camera_move
    # so composed prompts do not resurrect stale ORBIT from legacy sh1.motion_prompt.
    detail_relit = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=s_custom_relit,
                    motion_prompt="Performer breathes calmly in soft twilight.",
                )
            ]
        ),
    )
    sh1_after_edit = service.open_project(pid).load_manifest().shot(s_custom_relit)
    assert sh1_after_edit.driving_video_prompt == "Performer breathes calmly in soft twilight."
    assert sh1_after_edit.spec is not None
    assert sh1_after_edit.spec.camera_move is None
    composed_relit = detail_relit.composed_prompts[s_custom_relit]
    assert composed_relit.resolved_camera_move == "static"
    assert "orbit" not in composed_relit.composed_motion_prompt.lower()

    # Assistant motion edit on a relit driving-video shot also re-syncs camera_move.
    _seed_camera_move(pid, s_custom_relit, CameraMove.CRANE_DROP)
    assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(
            shot_id=s_custom_relit,
            target_asset="video",
            motion_prompt="Slow dolly pull back as performer lowers gaze.",
            regenerate_now=False,
        ),
    )
    sh1_after_assist = service.open_project(pid).load_manifest().shot(s_custom_relit)
    assert sh1_after_assist.driving_video_prompt == "Slow dolly pull back as performer lowers gaze."
    assert sh1_after_assist.spec is not None
    assert sh1_after_assist.spec.camera_move is CameraMove.SLOW_PULL_BACK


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

    # Assistant apply_shot_fix with regenerate_now=True and an UNCHANGED motion_prompt echo
    # must NOT pass prompt_override to review_project_video or wipe existing camera_move.
    with project.edit_manifest() as manifest:
        sh = manifest.shot(sid)
        update_shot_spec(
            sh,
            motion_action="Performer exhales steadily in soft rim light.",
            camera_move=CameraMove.SLOW_PUSH_IN,
        )
    review_calls: list[dict[str, object]] = []
    orig_review_video = service.review_project_video

    def _spy_review_video(*args: object, **kwargs: object) -> object:
        review_calls.append(dict(kwargs))
        return orig_review_video(
            *args,
            **{**kwargs, "regenerate_now": False},  # type: ignore[arg-type]
        )

    monkeypatch.setattr(service, "review_project_video", _spy_review_video)
    assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(
            shot_id=sid,
            target_asset="video",
            motion_prompt="Performer exhales steadily in soft rim light.",
            rationale="Retry clip for cleaner motion stability.",
            regenerate_now=True,
        ),
    )
    assert len(review_calls) == 1
    assert review_calls[0]["prompt_override"] is None
    after_regen_echo = service.open_project(pid).load_manifest().shot(sid)
    assert after_regen_echo.spec is not None
    assert after_regen_echo.spec.camera_move is CameraMove.SLOW_PUSH_IN

    # Batch video regeneration with prompt_overrides_by_shot clears stale camera_move.
    _seed_camera_move(pid, sid, CameraMove.ORBIT)
    monkeypatch.setattr(service, "review_project_video", orig_review_video)
    monkeypatch.setattr(service.mvd_api, "generate", lambda *_a, **_kw: None)
    service.regenerate_project_shots_batch(
        pid,
        target="video",
        shot_ids=[sid],
        prompt_overrides_by_shot={sid: "Performer tilts head slightly toward the lamp."},
        auto_draft_assemble=False,
    )
    after_batch = service.open_project(pid).load_manifest().shot(sid)
    assert after_batch.spec is not None
    assert after_batch.spec.camera_move is None


def test_suppress_polyphonic_lipsync_pipeline_setting_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _setup_planned_demo_project(tmp_path, monkeypatch)
    detail = service.build_project_detail(pid)
    assert detail.pipeline_settings.suppress_polyphonic_lipsync is True

    with TestClient(main.app) as client:
        # StrictBool rejects string coercion on the HTTP boundary.
        bad = client.patch(
            f"/api/projects/{pid}/settings",
            json={"suppress_polyphonic_lipsync": "false"},
        )
        assert bad.status_code == 422

        # Explicit null on a non-nullable setting is a safe no-op.
        noop = client.patch(
            f"/api/projects/{pid}/settings",
            json={"suppress_polyphonic_lipsync": None},
        )
        assert noop.status_code == 200, noop.text
        assert noop.json()["pipeline_settings"]["suppress_polyphonic_lipsync"] is True

        res = client.patch(
            f"/api/projects/{pid}/settings",
            json={"suppress_polyphonic_lipsync": False},
        )
        if "suppress_polyphonic_lipsync" in PlanningConfig.model_fields:
            assert res.status_code == 200, res.text
            assert res.json()["pipeline_settings"]["suppress_polyphonic_lipsync"] is False
            assert service.open_project(pid).config.planning.suppress_polyphonic_lipsync is False
        else:
            assert res.status_code == 400
            assert "newer mvdirector" in res.json()["detail"]

    if "suppress_polyphonic_lipsync" in PlanningConfig.model_fields:
        updated = service.update_pipeline_settings(
            pid, UpdatePipelineSettingsRequest(suppress_polyphonic_lipsync=True)
        )
        assert updated.pipeline_settings.suppress_polyphonic_lipsync is True
        assert service.open_project(pid).config.planning.suppress_polyphonic_lipsync is True
