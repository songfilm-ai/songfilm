# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-172: Mix Mode Checkpoint Autopilot pause & resume state machine."""

from __future__ import annotations

import io
import time
from typing import Any

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient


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


def _create_sample_mix_project(
    client: TestClient,
    title: str,
    *,
    visual_source: str = "stills",
) -> str:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Ambient electronic set",
            "director_guidance": "Architectural coastal silhouettes in shifting twilight",
            "demo_mode": True,
            "mode": "mix",
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])
    sample_res = client.post(f"/api/projects/{pid}/inputs/sample")
    assert sample_res.status_code == 200, sample_res.text
    cfg_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": True,
            "mix_config": {
                "visual_source": visual_source,
                "clips_per_segment": 1,
                "clip_seconds": 4.0,
                "xfade_seconds": 1.0,
            },
        },
    )
    assert cfg_res.status_code == 200, cfg_res.text
    return pid


def test_mix_checkpoint_autopilot_pauses_at_treatment_when_casting_unprepared_and_resumes_cleanly(
    client: TestClient,
) -> None:
    """Mix Mode with casting prep disabled pauses at 'treatment', then resumes cleanly."""
    pid = _create_sample_mix_project(client, "Mix Pause At Treatment")

    # Wave 1: Start Checkpoint Autopilot with auto_prepare_cast_after_plan=False.
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["treatment", "casting", "screening_room"],
            "auto_prepare_cast_after_plan": False,
        },
    )
    assert start_res.status_code == 202, start_res.text

    wave1 = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    ap1 = wave1["autopilot"]
    assert ap1["status"] == "paused_at_checkpoint"
    assert ap1["active_checkpoint"] == "treatment"
    assert ap1["current_step"] == "treatment"
    assert wave1["manifest"] is not None
    assert len(wave1["manifest"]["shots"]) >= 3
    assert len(wave1["manifest"]["visual_bible"]["settings"]) >= 3
    assert wave1["plate_candidates"] == []

    # Wave 2: Resume from "treatment" -> prepares chapter sets and pauses at "casting".
    res_wave2 = client.post(f"/api/projects/{pid}/autopilot/resume", json={})
    assert res_wave2.status_code == 202, res_wave2.text

    wave2 = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    ap2 = wave2["autopilot"]
    assert ap2["status"] == "paused_at_checkpoint"
    assert ap2["active_checkpoint"] == "casting"
    assert len(wave2["plate_candidates"]) > 0

    # Wave 3: Resume from "casting" -> completes stills + draft assembly without looping.
    res_wave3 = client.post(f"/api/projects/{pid}/autopilot/resume", json={})
    assert res_wave3.status_code == 202, res_wave3.text

    wave3 = _wait_for_autopilot(client, pid, ("completed", "failed"))
    ap3 = wave3["autopilot"]
    assert ap3["status"] == "completed"
    assert ap3["active_checkpoint"] == "screening_room"
    assert wave3["assembled_video_path"] is not None


def test_mix_checkpoint_autopilot_omitted_flag_and_resume_with_casting_disabled(
    client: TestClient,
) -> None:
    """Default Mix launch pauses at 'treatment'; resuming with casting disabled never loops."""
    pid = _create_sample_mix_project(client, "Mix Default Treatment Pause")

    # Omitting auto_prepare_cast_after_plan (existing caller payload) still pauses at 'treatment'.
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": ["treatment", "casting", "screening_room"]},
    )
    assert start_res.status_code == 202, start_res.text

    wave1 = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    assert wave1["autopilot"]["status"] == "paused_at_checkpoint"
    assert wave1["autopilot"]["active_checkpoint"] == "treatment"
    assert wave1["plate_candidates"] == []

    # Resuming from "treatment" with auto_prepare_cast_after_plan=False skips casting preparation
    # and finishes stills + draft assembly without looping back to "treatment" or pausing at
    # "casting" with 0 prepared sets.
    res_cont = client.post(
        f"/api/projects/{pid}/autopilot/resume",
        json={"auto_prepare_cast_after_plan": False},
    )
    assert res_cont.status_code == 202, res_cont.text

    done = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    assert done["autopilot"]["active_checkpoint"] == "screening_room"
    assert done["plate_candidates"] == []
    assert done["assembled_video_path"] is not None


def test_mix_checkpoint_autopilot_casting_only_and_explicit_prepare_casting(
    client: TestClient,
) -> None:
    """Covers casting-only checkpoints with prepare disabled, enabled, and pre-prepared sets."""
    # Case A: checkpoints=["casting", "screening_room"] with auto_prepare_cast_after_plan=False
    # must NOT falsely pause at "casting" with 0/N sets prepared — pauses at "treatment" instead.
    pid_a = _create_sample_mix_project(client, "Mix Casting Only Disabled")
    res_a = client.post(
        f"/api/projects/{pid_a}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["casting", "screening_room"],
            "auto_prepare_cast_after_plan": False,
        },
    )
    assert res_a.status_code == 202, res_a.text
    paused_a = _wait_for_autopilot(client, pid_a, ("paused_at_checkpoint", "failed"))
    assert paused_a["autopilot"]["status"] == "paused_at_checkpoint"
    assert paused_a["autopilot"]["active_checkpoint"] == "treatment"
    assert paused_a["plate_candidates"] == []

    # Case B: checkpoints=["treatment", "casting", "screening_room"] with
    # auto_prepare_cast_after_plan=True prepares chapter sets and pauses at "casting".
    pid_b = _create_sample_mix_project(client, "Mix Explicit Prepare Casting")
    res_b = client.post(
        f"/api/projects/{pid_b}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["treatment", "casting", "screening_room"],
            "auto_prepare_cast_after_plan": True,
        },
    )
    assert res_b.status_code == 202, res_b.text
    paused_b = _wait_for_autopilot(client, pid_b, ("paused_at_checkpoint", "failed"))
    assert paused_b["autopilot"]["status"] == "paused_at_checkpoint"
    assert paused_b["autopilot"]["active_checkpoint"] == "casting"
    assert len(paused_b["plate_candidates"]) > 0

    # Case C: On a Mix project where sets ARE already prepared, starting with
    # checkpoints=["treatment", "casting", "screening_room"] and
    # auto_prepare_cast_after_plan=False skips re-pausing at "treatment" and pauses at
    # "casting" so the user can review/lock their prepared chapter sets.
    res_c = client.post(
        f"/api/projects/{pid_b}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["treatment", "casting", "screening_room"],
            "auto_prepare_cast_after_plan": False,
        },
    )
    assert res_c.status_code == 202, res_c.text
    paused_c = _wait_for_autopilot(client, pid_b, ("paused_at_checkpoint", "failed"))
    assert paused_c["autopilot"]["status"] == "paused_at_checkpoint"
    assert paused_c["autopilot"]["active_checkpoint"] == "casting"


def test_mix_legacy_full_autopilot_and_standard_mode_regression(client: TestClient) -> None:
    """Empty checkpoints on Mix runs 1-click full autopilot; non-MIX modes stay unchanged."""
    # 1. Legacy 1-click Full Autopilot (checkpoints=[]) on Mix Mode completes without pausing.
    mix_pid = _create_sample_mix_project(client, "Mix Full Autopilot")
    mix_res = client.post(
        f"/api/projects/{mix_pid}/autopilot",
        json={"draft": True, "checkpoints": []},
    )
    assert mix_res.status_code == 202, mix_res.text
    mix_done = _wait_for_autopilot(client, mix_pid, ("completed", "failed"))
    assert mix_done["autopilot"]["status"] == "completed"
    assert mix_done["autopilot"]["checkpoints"] == []
    assert mix_done["assembled_video_path"] is not None

    # 2. Standard (non-MIX) project still runs 0-shot treatment phase before casting.
    std_created = client.post(
        "/api/projects",
        json={
            "title": "Standard Mode Regression",
            "music_style": "Acoustic indie",
            "director_guidance": "Sunlit studio performance",
            "demo_mode": True,
        },
    )
    assert std_created.status_code == 201, std_created.text
    std_pid = str(std_created.json()["id"])
    prep = client.post(
        f"/api/projects/{std_pid}/prepare",
        files={"file": ("track.wav", _wav_bytes(8.0), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text

    std_start = client.post(
        f"/api/projects/{std_pid}/autopilot",
        json={"draft": True, "checkpoints": ["treatment", "casting", "screening_room"]},
    )
    assert std_start.status_code == 202, std_start.text
    std_treat = _wait_for_autopilot(client, std_pid, ("paused_at_checkpoint", "failed"))
    assert std_treat["autopilot"]["status"] == "paused_at_checkpoint"
    assert std_treat["autopilot"]["active_checkpoint"] == "treatment"
    assert std_treat["manifest"]["shots"] == []

    std_resume = client.post(f"/api/projects/{std_pid}/autopilot/resume", json={})
    assert std_resume.status_code == 202, std_resume.text
    std_cast = _wait_for_autopilot(client, std_pid, ("paused_at_checkpoint", "failed"))
    assert std_cast["autopilot"]["status"] == "paused_at_checkpoint"
    assert std_cast["autopilot"]["active_checkpoint"] == "casting"
    assert len(std_cast["manifest"]["shots"]) > 0
    assert len(std_cast["plate_candidates"]) > 0


def _create_prepared_standard_project(client: TestClient, title: str) -> str:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Acoustic indie",
            "director_guidance": "Sunlit studio performance with warm wood tones",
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


def test_standard_mode_casting_only_auto_prepare_false_falls_back_to_treatment_and_resumes_cleanly(
    client: TestClient,
) -> None:
    """Option A: Standard mode with auto_prepare=False & 0 prepared assets pauses at 'treatment'."""
    pid = _create_prepared_standard_project(client, "Standard Casting Only Fallback")

    # Wave 1: checkpoints=["casting", "screening_room"] with auto_prepare_cast_after_plan=False
    # plans shots, skips casting prep (0 cast & 0 sets prepared), and falls back to "treatment".
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["casting", "screening_room"],
            "auto_prepare_cast_after_plan": False,
        },
    )
    assert start_res.status_code == 202, start_res.text

    wave1 = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    assert wave1["autopilot"]["status"] == "paused_at_checkpoint"
    assert wave1["autopilot"]["active_checkpoint"] == "treatment"
    assert wave1["autopilot"]["current_step"] == "treatment"
    assert wave1["manifest"] is not None
    assert len(wave1["manifest"]["shots"]) > 0
    assert wave1["plate_candidates"] == []
    assert wave1["reference_candidates"] == []

    # Wave 2: Resume from "treatment" prepares cast & sets and advances cleanly to "casting"
    # without looping back to "treatment".
    res_wave2 = client.post(f"/api/projects/{pid}/autopilot/resume", json={})
    assert res_wave2.status_code == 202, res_wave2.text

    wave2 = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    assert wave2["autopilot"]["status"] == "paused_at_checkpoint"
    assert wave2["autopilot"]["active_checkpoint"] == "casting"
    assert len(wave2["plate_candidates"]) > 0 or len(wave2["reference_candidates"]) > 0

    # Wave 3: Resume from "casting" completes cleanly at "screening_room".
    res_wave3 = client.post(f"/api/projects/{pid}/autopilot/resume", json={})
    assert res_wave3.status_code == 202, res_wave3.text

    wave3 = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert wave3["autopilot"]["status"] == "completed"
    assert wave3["autopilot"]["active_checkpoint"] == "screening_room"
    assert wave3["assembled_video_path"] is not None


def test_standard_mode_default_casting_only_and_resume_with_auto_prepare_false(
    client: TestClient,
) -> None:
    """Standard defaults stay intact; resuming fallback with auto_prepare=False completes."""
    # 1. Default auto_prepare_cast_after_plan=None + checkpoints=["casting", "screening_room"]
    #    prepares cast & sets immediately and pauses directly at "casting" (100% unchanged).
    pid_default = _create_prepared_standard_project(client, "Standard Default Casting Only")
    res_default = client.post(
        f"/api/projects/{pid_default}/autopilot",
        json={"draft": True, "checkpoints": ["casting", "screening_room"]},
    )
    assert res_default.status_code == 202, res_default.text
    paused_default = _wait_for_autopilot(client, pid_default, ("paused_at_checkpoint", "failed"))
    assert paused_default["autopilot"]["status"] == "paused_at_checkpoint"
    assert paused_default["autopilot"]["active_checkpoint"] == "casting"
    assert (
        len(paused_default["plate_candidates"]) > 0
        or len(paused_default["reference_candidates"]) > 0
    )

    # 2. Resuming from the "treatment" fallback with auto_prepare_cast_after_plan=False skips the
    #    unprepared "casting" checkpoint and completes without looping back to "treatment".
    pid_skip = _create_prepared_standard_project(client, "Standard Skip Casting On Resume")
    start_skip = client.post(
        f"/api/projects/{pid_skip}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["casting", "screening_room"],
            "auto_prepare_cast_after_plan": False,
        },
    )
    assert start_skip.status_code == 202, start_skip.text
    wave1 = _wait_for_autopilot(client, pid_skip, ("paused_at_checkpoint", "failed"))
    assert wave1["autopilot"]["active_checkpoint"] == "treatment"
    assert wave1["plate_candidates"] == []
    assert wave1["reference_candidates"] == []

    res_skip = client.post(
        f"/api/projects/{pid_skip}/autopilot/resume",
        json={"auto_prepare_cast_after_plan": False},
    )
    assert res_skip.status_code == 202, res_skip.text
    done = _wait_for_autopilot(client, pid_skip, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    assert done["autopilot"]["active_checkpoint"] == "screening_room"
    assert done["plate_candidates"] == []
    assert done["assembled_video_path"] is not None
