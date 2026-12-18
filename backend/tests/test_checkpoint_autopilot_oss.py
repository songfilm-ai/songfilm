# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Black-box acceptance & state-machine tests for OSS 3-Touchpoint Checkpoint Autopilot."""

from __future__ import annotations

import io
import time
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from mvdirector.models import AssetStatus

from songfilm_api import service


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
            "music_style": "Cyberpunk synthpop",
            "director_guidance": "Neon skyline",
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


def test_oss_checkpoint_autopilot_full_3_touchpoint_progression_and_events(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    orig_pub = service._publish_project_event

    def _capture_event(project_id: str, event_type: str, payload: Any, ctx: Any) -> None:
        events.append((event_type, dict(payload)))
        orig_pub(project_id, event_type, payload, ctx)

    monkeypatch.setattr(service, "_publish_project_event", _capture_event)

    pid = _create_prepared_demo_project(client, "OSS 3-Touchpoint")

    # Wave 1: Start Checkpoint Autopilot -> plan + prepare_all -> paused_at_checkpoint("casting")
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": ["casting", "screening_room"]},
    )
    assert start_res.status_code == 202, start_res.text

    after_wave1 = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    ap1 = after_wave1["autopilot"]
    assert ap1["status"] == "paused_at_checkpoint"
    assert ap1["active_checkpoint"] == "casting"
    assert after_wave1["manifest"] is not None
    assert len(after_wave1["manifest"]["shots"]) >= 2

    # Pick a valid section from manifest for Wave 2 Hero Section Proof
    sections = [
        s.get("section")
        for s in after_wave1["manifest"]["shots"]
        if isinstance(s.get("section"), str) and s.get("section", "").strip()
    ]
    hero_section = sections[0] if sections else "Intro"

    # Wave 2: Resume with ["hero_section", "screening_room"] -> pauses at "hero_section"
    res_wave2 = client.post(
        f"/api/projects/{pid}/autopilot/resume",
        json={
            "checkpoints": ["hero_section", "screening_room"],
            "hero_section_name": hero_section,
        },
    )
    assert res_wave2.status_code == 202, res_wave2.text

    after_wave2 = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "failed"))
    ap2 = after_wave2["autopilot"]
    assert ap2["status"] == "paused_at_checkpoint"
    assert ap2["active_checkpoint"] == "hero_section"
    assert ap2["hero_section_name"] == hero_section
    assert ap2["output_path"] is not None

    # Only hero_section shots should have videos rendered so far (if non-hero shots exist)
    shots2 = after_wave2["manifest"]["shots"]
    hero_shots = [s for s in shots2 if (s.get("section") or "").lower() == hero_section.lower()]
    non_hero_shots = [s for s in shots2 if (s.get("section") or "").lower() != hero_section.lower()]
    assert all(s["video"]["selected_attempt"] is not None for s in hero_shots)
    if non_hero_shots:
        assert all(s["video"]["selected_attempt"] is None for s in non_hero_shots)

    # Wave 3: Resume with ["screening_room"] -> remaining stills (QC >= 0.85 auto-continues)
    # -> videos -> auto_cpu_draft (editable video_approvals) -> completed("screening_room")
    res_wave3 = client.post(
        f"/api/projects/{pid}/autopilot/resume",
        json={"checkpoints": ["screening_room"]},
    )
    assert res_wave3.status_code == 202, res_wave3.text

    after_wave3 = _wait_for_autopilot(client, pid, ("completed", "failed"))
    ap3 = after_wave3["autopilot"]
    assert ap3["status"] == "completed"
    assert ap3["active_checkpoint"] == "screening_room"
    assert ap3["qc_pass_rate"] == pytest.approx(1.0, abs=0.01)
    assert ap3["stills_qc_pass_rate"] == pytest.approx(1.0, abs=0.01)
    assert ap3["failed_shot_ids"] == []
    assert after_wave3["assembled_video_path"] is not None
    # Working Draft Cut leaves video_approvals editable (never frozen as "approved")
    assert all(val != "approved" for val in after_wave3["video_approvals"].values())
    assert any(
        ev == "autopilot_updated" and p.get("active_checkpoint") == "casting" for ev, p in events
    )
    assert any(
        ev == "stage_changed"
        and p.get("checkpoint") == "screening_room"
        and p.get("working_draft") is True
        for ev, p in events
    )

    # Resuming a completed autopilot returns 400
    bad_resume = client.post(f"/api/projects/{pid}/autopilot/resume", json={})
    assert bad_resume.status_code == 400


def test_oss_checkpoint_autopilot_stills_qc_gate_pauses_below_threshold(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = _create_prepared_demo_project(client, "OSS Stills QC Gate")
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve", json={}).status_code == 200

    # Generate stills normally, then force the first shot's still to EXHAUSTED / failed QC
    stills_resp = client.post(f"/api/projects/{pid}/stills/generate", json={"skip_preflight": True})
    assert stills_resp.status_code == 200
    proj = service.open_project(pid)
    with proj.edit_manifest() as ed:
        assert len(ed.shots) >= 2
        bad_id = ed.shots[0].id
        ed.shots[0].still.status = AssetStatus.EXHAUSTED
        ed.shots[0].still.selected_attempt = None
        if ed.shots[0].still.attempts and ed.shots[0].still.attempts[0].qc is not None:
            ed.shots[0].still.attempts[0].qc.passed = False
        # Mark remaining shots passed and trigger QC pause deterministically
        for shot in ed.shots[1:]:
            shot.still.status = AssetStatus.PASSED

    # Avoid generate_project_stills resetting EXHAUSTED in Demo Mode by seeding a pending shot
    # or checking when auto_continue_if_qc_pass_rate_gte=0.85 with pass_rate < 0.85
    monkeypatch.setattr(
        service,
        "_compute_stills_qc_stats",
        lambda _m, _a: (0.5, [bad_id]),
    )

    # Seed paused_at_checkpoint("casting") or start directly with auto_continue=0.85
    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["screening_room"],
            "auto_continue_if_qc_pass_rate_gte": 0.85,
        },
    )
    assert start_res.status_code == 202, start_res.text

    paused = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "completed", "failed"))
    ap = paused["autopilot"]
    assert ap["status"] == "paused_at_checkpoint"
    assert ap["active_checkpoint"] == "stills"
    assert ap["qc_pass_rate"] == pytest.approx(0.5, abs=0.01)
    assert ap["stills_qc_pass_rate"] == pytest.approx(0.5, abs=0.01)
    assert ap["failed_shot_ids"] == [bad_id]

    # Resuming from "stills" checkpoint continues through videos & screening_room
    res_cont = client.post(
        f"/api/projects/{pid}/autopilot/resume",
        json={"checkpoints": ["screening_room"]},
    )
    assert res_cont.status_code == 202, res_cont.text
    done = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    assert done["autopilot"]["active_checkpoint"] == "screening_room"
    assert done["autopilot"]["stills_qc_pass_rate"] == pytest.approx(0.5, abs=0.01)


def test_oss_autopilot_legacy_empty_checkpoints_and_invalid_resume_guards(
    client: TestClient,
) -> None:
    pid = _create_prepared_demo_project(client, "OSS Legacy 1-Click")

    # Resuming when no autopilot job exists -> 400
    assert client.post(f"/api/projects/{pid}/autopilot/resume", json={}).status_code == 400

    # Active final_render blocks autopilot start with 409
    ctx = service.current_request_context()
    service.get_extensions().metadata_store.save_final_render(
        pid,
        {"status": "running", "resolution": "1080p"},
        service._utc_now_ms(),
        ctx,
    )
    blocked = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": []},
    )
    assert blocked.status_code == 409
    service.get_extensions().metadata_store.update_project(pid, {"final_render": None}, ctx)

    # checkpoints=[] preserves legacy 1-click full run without pausing
    legacy = client.post(
        f"/api/projects/{pid}/autopilot",
        json={"draft": True, "checkpoints": []},
    )
    assert legacy.status_code == 202, legacy.text
    done = _wait_for_autopilot(client, pid, ("completed", "failed"))
    assert done["autopilot"]["status"] == "completed"
    assert done["autopilot"]["checkpoints"] == []
    assert done["assembled_video_path"] is not None


def test_hero_section_autopilot_never_auto_approves_failed_exhausted_still(
    client: TestClient,
) -> None:
    pid = _create_prepared_demo_project(client, "Hero Still QC Guard")
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve", json={}).status_code == 200
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate", json={"skip_preflight": True}
        ).status_code
        == 200
    )

    proj = service.open_project(pid)
    manifest = proj.load_manifest()
    assert len(manifest.shots) >= 2
    hero_section = manifest.shots[0].section or "Intro"
    hero_ids = [s.id for s in manifest.shots if (s.section or "Intro") == hero_section]
    failed_id = hero_ids[0]

    with proj.edit_manifest() as ed:
        for shot in ed.shots:
            if shot.id == failed_id:
                shot.still.status = AssetStatus.EXHAUSTED
                shot.still.accepted_by_reviewer = False
                if shot.still.attempts and shot.still.attempts[0].qc is not None:
                    shot.still.attempts[0].qc.passed = False
                    shot.still.attempts[0].qc.score = 0.55

    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["hero_section", "screening_room"],
            "hero_section_name": hero_section,
        },
    )
    assert start_res.status_code == 202, start_res.text
    paused = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "completed", "failed"))
    ap = paused["autopilot"]
    assert ap["status"] == "paused_at_checkpoint"
    assert ap["active_checkpoint"] == "hero_section"
    assert failed_id in ap["failed_shot_ids"]
    assert paused["still_approvals"].get(failed_id) != "approved"

    refreshed = service.open_project(pid).load_manifest()
    failed_shot = refreshed.shot(failed_id)
    assert failed_shot.still.status is AssetStatus.EXHAUSTED
    assert failed_shot.still.accepted_by_reviewer is False
    assert failed_shot.video.status is AssetStatus.PENDING


def test_hero_section_autopilot_pauses_cleanly_when_all_hero_stills_fail_qc(
    client: TestClient,
) -> None:
    pid = _create_prepared_demo_project(client, "All Hero Stills Failed")
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve", json={}).status_code == 200
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate", json={"skip_preflight": True}
        ).status_code
        == 200
    )

    proj = service.open_project(pid)
    manifest = proj.load_manifest()
    hero_section = manifest.shots[0].section or "Intro"
    hero_ids = [s.id for s in manifest.shots if (s.section or "Intro") == hero_section]

    with proj.edit_manifest() as ed:
        for shot in ed.shots:
            if shot.id in hero_ids:
                shot.still.status = AssetStatus.EXHAUSTED
                shot.still.accepted_by_reviewer = False
                if shot.still.attempts and shot.still.attempts[0].qc is not None:
                    shot.still.attempts[0].qc.passed = False
                    shot.still.attempts[0].qc.score = 0.40

    start_res = client.post(
        f"/api/projects/{pid}/autopilot",
        json={
            "draft": True,
            "checkpoints": ["hero_section", "screening_room"],
            "hero_section_name": hero_section,
        },
    )
    assert start_res.status_code == 202, start_res.text
    paused = _wait_for_autopilot(client, pid, ("paused_at_checkpoint", "completed", "failed"))
    ap = paused["autopilot"]
    assert ap["status"] == "paused_at_checkpoint"
    assert ap["active_checkpoint"] == "hero_section"
    assert ap["stills_qc_pass_rate"] == 0.0
    assert set(ap["failed_shot_ids"]) == set(hero_ids)
    assert not paused["assembled_video_path"]
