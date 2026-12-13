# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Black-box acceptance & regression tests for OSS Phase 2 milestones & casting/prepare-all."""

from __future__ import annotations

import io
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from mvdirector.models import Character, ReferenceSet, SetDesign, VideoStyle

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
    raise AssertionError("Timed out waiting for async OSS job.")


def _create_prepared_demo_project(
    client: TestClient,
    *,
    title: str = "Phase 2 OSS Track",
    video_style: str = "lipsync",
) -> str:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Indie synthwave",
            "director_guidance": "Neon rooftop stage",
            "demo_mode": True,
            "video_style": video_style,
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


def test_oss_plan_emits_ordered_milestones_persists_progress_and_auto_chains_casting(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    orig_pub = service._publish_project_event

    def _capture_event(project_id: str, event_type: str, payload: Any, ctx: Any) -> None:
        events.append((event_type, dict(payload)))
        orig_pub(project_id, event_type, payload, ctx)

    monkeypatch.setattr(service, "_publish_project_event", _capture_event)

    # 1. auto_prepare_cast_after_plan=False (default) emits 4 milestones without casting
    pid_no_chain = _create_prepared_demo_project(client, title="Milestones Only")
    casting_calls: list[str] = []
    orig_prepare_all = service.prepare_all_casting

    def _spy_prepare_all(project_id: str, **kwargs: Any) -> Any:
        casting_calls.append(project_id)
        return orig_prepare_all(project_id, **kwargs)

    monkeypatch.setattr(service, "prepare_all_casting", _spy_prepare_all)

    plan_res = client.post(
        f"/api/projects/{pid_no_chain}/plan",
        json={"force": True, "auto_prepare_cast_after_plan": False},
    )
    assert plan_res.status_code == 200, plan_res.text
    assert casting_calls == []

    milestone_keys = [p.get("milestone") for ev, p in events if ev == "plan_milestone"]
    assert milestone_keys == [
        "audio_analysis",
        "stem_lyric_sync",
        "treatment_cast",
        "shot_planning",
    ]

    prog_res = client.get(f"/api/projects/{pid_no_chain}/progress")
    assert prog_res.status_code == 200, prog_res.text
    prog_milestones = prog_res.json()["milestones"]
    assert [m["milestone"] for m in prog_milestones] == [
        "audio_analysis",
        "stem_lyric_sync",
        "treatment_cast",
        "shot_planning",
    ]
    cast_milestone = next(m for m in prog_milestones if m["milestone"] == "treatment_cast")
    cast_interp = cast_milestone["payload"].get("interpretation")
    assert isinstance(cast_interp, dict)
    assert isinstance(cast_interp.get("meaning"), str) and cast_interp["meaning"].strip()
    assert isinstance(cast_interp.get("tone"), str)
    assert isinstance(cast_interp.get("visual_motifs"), list)
    assert isinstance(cast_interp.get("section_beats"), list)

    # 2. auto_prepare_cast_after_plan=True chains prepare_all_casting after planning
    events.clear()
    pid_chain = _create_prepared_demo_project(client, title="Auto Chain Cast")
    chain_res = client.post(
        f"/api/projects/{pid_chain}/plan",
        json={"force": True, "auto_prepare_cast_after_plan": True},
    )
    assert chain_res.status_code == 200, chain_res.text
    assert casting_calls == [pid_chain]


def test_oss_prepare_all_casting_concurrent_fanout_async_sync_and_skip_rules(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    orig_pub = service._publish_project_event

    def _capture_event(project_id: str, event_type: str, payload: Any, ctx: Any) -> None:
        events.append((event_type, dict(payload)))
        orig_pub(project_id, event_type, payload, ctx)

    monkeypatch.setattr(service, "_publish_project_event", _capture_event)

    pid = _create_prepared_demo_project(client, title="Prepare All Cast & Sets")
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200

    # Seed 2 sets + 2 characters (one already has uploaded portrait, one missing)
    proj = service.open_project(pid)
    uploaded_rel = "assets/reference/uploaded_portrait.png"
    uploaded_abs = proj.path(uploaded_rel)
    uploaded_abs.parent.mkdir(parents=True, exist_ok=True)
    uploaded_abs.write_bytes(b"png-bytes")

    with proj.edit_manifest() as ed:
        ed.visual_bible.settings = [
            SetDesign(name="Neon Rooftop", description="Rain-slicked city roof"),
            SetDesign(name="Velvet Stage", description="Warm tungsten curtains"),
        ]
        ed.characters = {
            "lead_uploaded": Character(
                name="Aria",
                appearance="Silver jacket",
                references={"base": ReferenceSet(sheet=uploaded_rel)},
            ),
            "lead_generated": Character(
                name="Kai",
                appearance="Black leather coat",
            ),
        }

    # Spy plate & reference generation calls and verify concurrent execution + skip uploaded
    plate_calls: list[str] = []
    ref_calls: list[str | None] = []
    lock_held_during_gen: list[bool] = []
    active_workers = 0
    max_concurrent = 0
    worker_mu = threading.Lock()

    def _fake_plate_gen(
        task_project: Any,
        manifest: Any,
        comfy: Any,
        templates: Any,
        set_name: str,
        count: int,
        **_kwargs: Any,
    ) -> dict[str, list[Path]]:
        nonlocal active_workers, max_concurrent
        del manifest, comfy, templates
        lock_held_during_gen.append(task_project.is_locked)
        with worker_mu:
            active_workers += 1
            max_concurrent = max(max_concurrent, active_workers)
            plate_calls.append(set_name)
        try:
            time.sleep(0.05)
            slug = service.mvd_plates.plate_slug(set_name)
            out_paths: list[Path] = []
            for idx in range(1, count + 1):
                p = task_project.path(f"assets/plates/{slug}_candidate_{idx}.png")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"plate-png")
                out_paths.append(p)
            return {set_name: out_paths}
        finally:
            with worker_mu:
                active_workers -= 1

    def _fake_ref_gen(
        task_project: Any,
        manifest: Any,
        comfy: Any,
        templates: Any,
        state_id: str,
        count: int,
        *,
        character_id: str | None = None,
        **_kwargs: Any,
    ) -> list[Path]:
        nonlocal active_workers, max_concurrent
        del manifest, comfy, templates
        lock_held_during_gen.append(task_project.is_locked)
        with worker_mu:
            active_workers += 1
            max_concurrent = max(max_concurrent, active_workers)
            ref_calls.append(character_id)
        try:
            time.sleep(0.05)
            out_paths: list[Path] = []
            prefix = f"{character_id}_{state_id}" if character_id else state_id
            for idx in range(1, count + 1):
                p = task_project.path(f"assets/reference/{prefix}_candidate_{idx}.png")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"ref-png")
                out_paths.append(p)
            return out_paths
        finally:
            with worker_mu:
                active_workers -= 1

    monkeypatch.setattr(service.mvd_plates, "generate_candidates", _fake_plate_gen)
    monkeypatch.setattr(service.mvd_reference, "generate_candidates", _fake_ref_gen)
    monkeypatch.setattr(service, "_effective_comfy_max_concurrency", lambda _proj: 4)

    # Async default -> 202 Accepted + AsyncJobAcceptedOut(operation="casting")
    async_res = client.post(
        f"/api/projects/{pid}/casting/prepare-all",
        json={"count": 2},
    )
    assert async_res.status_code == 202, async_res.text
    async_body = async_res.json()
    assert async_body["operation"] == "casting"
    assert async_body["status"] == "queued"
    job_id = async_body["job_id"]

    _wait_until(
        lambda: any(
            ev == "job_updated" and p.get("job_id") == job_id and p.get("status") == "completed"
            for ev, p in events
        )
    )

    # Skips uploaded portrait (lead_uploaded) and generates only missing sets + lead_generated
    assert sorted(plate_calls) == ["Neon Rooftop", "Velvet Stage"]
    assert ref_calls == ["lead_generated"]
    assert all(held is False for held in lock_held_during_gen)
    assert max_concurrent >= 2
    assert any(ev == "casting_updated" and p.get("completed") is True for ev, p in events)

    # Sync mode (async_mode=False) returns 200 OK + ProjectDetail directly
    sync_res = client.post(
        f"/api/projects/{pid}/casting/prepare-all",
        json={"count": 2, "async_mode": False},
    )
    assert sync_res.status_code == 200, sync_res.text
    assert sync_res.json()["id"] == pid

    # VideoStyle.VISUAL skips all character sheets and prepares only Set Plates
    vis_pid = _create_prepared_demo_project(
        client, title="Visual Style Cast Skip", video_style=VideoStyle.VISUAL.value
    )
    assert client.post(f"/api/projects/{vis_pid}/plan", json={"force": True}).status_code == 200
    vis_proj = service.open_project(vis_pid)
    with vis_proj.edit_manifest() as ed:
        ed.visual_bible.settings = [SetDesign(name="Desert Horizon", description="Golden dunes")]
        ed.characters = {
            "lead": Character(name="Invisible", appearance="Should be skipped in visual style")
        }

    plate_calls.clear()
    ref_calls.clear()
    vis_res = client.post(
        f"/api/projects/{vis_pid}/casting/prepare-all",
        json={"count": 1, "async_mode": False},
    )
    assert vis_res.status_code == 200, vis_res.text
    assert plate_calls == ["Desert Horizon"]
    assert ref_calls == []
