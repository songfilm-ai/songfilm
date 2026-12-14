# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for Story Treatment approval checkpoint and phased planning (`treatment` -> `shots`)."""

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


def _create_prepared_demo_project(client: TestClient, title: str) -> str:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Indie acoustic folk",
            "director_guidance": "Warm golden-hour road trip",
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


def test_phased_plan_treatment_edit_rethink_and_direct_shots(client: TestClient) -> None:
    pid = _create_prepared_demo_project(client, "Phased Story Flow")

    # Guard: cannot direct shots before treatment exists
    early_shots = client.post(
        f"/api/projects/{pid}/plan",
        json={"phase": "shots", "async_mode": False},
    )
    assert early_shots.status_code == 409

    # 1. Draft story treatment only (0 shots)
    treat_res = client.post(
        f"/api/projects/{pid}/plan",
        json={"phase": "treatment", "exclusions": ["confetti"], "async_mode": False},
    )
    assert treat_res.status_code == 200, treat_res.text
    treat_body = treat_res.json()
    assert treat_body["manifest"] is not None
    assert treat_body["manifest"]["shots"] == []
    assert treat_body["manifest"]["visual_bible"]["concept"]
    assert "confetti" in treat_body["manifest"]["visual_bible"]["exclusions"]

    # Guard: cannot approve prompts while shots have not been generated yet
    approve_early = client.post(f"/api/projects/{pid}/prompts/approve")
    assert approve_early.status_code == 400

    # 2. Rethink story with updated direction & exclusions
    rethink_res = client.post(
        f"/api/projects/{pid}/plan",
        json={
            "force": True,
            "phase": "treatment",
            "director_guidance": "Rainy midnight coastal train with warm tungsten lamps",
            "exclusions": ["confetti", "balloons"],
            "async_mode": False,
        },
    )
    assert rethink_res.status_code == 200, rethink_res.text
    rethink_body = rethink_res.json()
    assert rethink_body["manifest"]["shots"] == []
    assert "coastal train" in rethink_body["director_guidance"].lower()
    assert "balloons" in rethink_body["manifest"]["visual_bible"]["exclusions"]

    # 3. Direct edit to Visual Bible concept on treatment-only manifest
    custom_concept = "Quiet dawn arrival at a misty seaside station"
    bible_res = client.patch(
        f"/api/projects/{pid}/bible",
        json={"concept": custom_concept, "exclusions": ["confetti", "balloons", "smoke"]},
    )
    assert bible_res.status_code == 200, bible_res.text

    # 4. Generate shots from the edited treatment -> preserves concept & exclusions
    shots_res = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "phase": "shots", "async_mode": False},
    )
    assert shots_res.status_code == 200, shots_res.text
    shots_body = shots_res.json()
    assert len(shots_body["manifest"]["shots"]) > 0
    assert shots_body["manifest"]["visual_bible"]["concept"] == custom_concept
    assert "smoke" in shots_body["manifest"]["visual_bible"]["exclusions"]

    # Now approve-prompts succeeds
    approve_ok = client.post(f"/api/projects/{pid}/prompts/approve")
    assert approve_ok.status_code == 200, approve_ok.text


def test_autopilot_pauses_at_treatment_then_resumes_to_casting(client: TestClient) -> None:
    pid = _create_prepared_demo_project(client, "Autopilot Treatment Checkpoint")

    # Start Autopilot with treatment -> casting -> screening_room checkpoints
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": ["treatment", "casting", "screening_room"]},
    )
    assert start_res.status_code == 202, start_res.text

    after_treatment = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    ap0 = after_treatment["autopilot"]
    assert ap0["status"] == "paused_at_checkpoint"
    assert ap0["active_checkpoint"] == "treatment"
    assert after_treatment["manifest"] is not None
    assert after_treatment["manifest"]["shots"] == []
    assert after_treatment["plate_candidates"] == []
    assert after_treatment["reference_candidates"] == []

    # User edits the Visual Bible concept & exclusions at the Story Treatment checkpoint
    custom_vision = "Solitary night bicyclist riding beneath amber bridge arches"
    edit_res = client.patch(
        f"/api/projects/{pid}/bible",
        json={"concept": custom_vision, "exclusions": ["crowds"]},
    )
    assert edit_res.status_code == 200, edit_res.text

    # Resume Autopilot -> directs shots from edited story, prepares cast & sets, pauses at casting
    resume_res = client.post(f"/api/projects/{pid}/autopilot/resume", json={})
    assert resume_res.status_code == 202, resume_res.text

    after_casting = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    ap1 = after_casting["autopilot"]
    assert ap1["status"] == "paused_at_checkpoint"
    assert ap1["active_checkpoint"] == "casting"
    assert len(after_casting["manifest"]["shots"]) > 0
    assert after_casting["manifest"]["visual_bible"]["concept"] == custom_vision
    assert "crowds" in after_casting["manifest"]["visual_bible"]["exclusions"]
    assert len(after_casting["plate_candidates"]) > 0


def test_treatment_security_boundaries_and_stress_rethink(client: TestClient) -> None:
    from concurrent.futures import ThreadPoolExecutor

    pid = _create_prepared_demo_project(client, "Treatment Security & Stress")

    # Reject invalid phase and oversized director_guidance
    bad_phase = client.post(
        f"/api/projects/{pid}/plan",
        json={"phase": "unknown_phase", "async_mode": False},
    )
    assert bad_phase.status_code == 422

    huge_guidance = client.post(
        f"/api/projects/{pid}/plan",
        json={"phase": "treatment", "director_guidance": "x" * 50_001, "async_mode": False},
    )
    assert huge_guidance.status_code == 422

    # NUL bytes and Unicode bidi overrides are stripped cleanly from director_guidance
    dirty = client.post(
        f"/api/projects/{pid}/plan",
        json={
            "force": True,
            "phase": "treatment",
            "director_guidance": "Warm\x00 amber \u202esunset harbor",
            "exclusions": ["glitter"],
            "async_mode": False,
        },
    )
    assert dirty.status_code == 200, dirty.text
    cleaned_guidance = dirty.json()["director_guidance"]
    assert "\x00" not in cleaned_guidance
    assert "\u202e" not in cleaned_guidance
    assert cleaned_guidance == "Warm amber sunset harbor"

    # Clearing exclusions via empty list [] works cleanly
    cleared = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "phase": "treatment", "exclusions": [], "async_mode": False},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["manifest"]["visual_bible"]["exclusions"] == []

    # Reject treatment phase on mix-mode projects
    mix_bad = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "mode": "mix", "phase": "treatment", "async_mode": False},
    )
    assert mix_bad.status_code == 400

    # Stress: rapid sequential rethink + bible edit loop leaves manifest consistent
    for i in range(6):
        res = client.patch(
            f"/api/projects/{pid}/bible",
            json={"concept": f"Stress concept iteration {i}", "exclusions": [f"item_{i}"]},
        )
        assert res.status_code == 200, res.text
    final_detail = client.get(f"/api/projects/{pid}").json()
    assert final_detail["manifest"]["visual_bible"]["concept"] == "Stress concept iteration 5"
    assert final_detail["manifest"]["visual_bible"]["exclusions"] == ["item_5"]

    # Race test: start autopilot to treatment checkpoint, then fire two concurrent resumes
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": ["treatment", "casting", "screening_room"]},
    )
    assert start_res.status_code == 202, start_res.text
    paused = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    assert paused["autopilot"]["active_checkpoint"] == "treatment"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(lambda: client.post(f"/api/projects/{pid}/autopilot/resume", json={}))
        f2 = pool.submit(lambda: client.post(f"/api/projects/{pid}/autopilot/resume", json={}))
        codes = sorted([f1.result().status_code, f2.result().status_code])
    # Either serialized sequentially or one rejected with 409; never 500
    assert all(c in (202, 409) for c in codes), f"unexpected concurrent resume codes: {codes}"
    assert 202 in codes
    settled = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    assert settled["autopilot"]["active_checkpoint"] == "casting"
