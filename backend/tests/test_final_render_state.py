# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Final render must not strand shots as ``pending`` or start an upscale that cannot succeed."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.models import AssetStatus
from mvdirector.project import Project

from songfilm_api import service


def _approved_videos_demo_project(client: TestClient) -> str:
    pid = client.post("/api/projects", json={"title": "Whitebox", "demo_mode": True}).json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/videos/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200
    return pid


def _wait_for_final_render(client: TestClient, pid: str) -> dict[str, Any]:
    deadline = time.monotonic() + 120.0
    while time.monotonic() < deadline:
        job = client.get(f"/api/projects/{pid}").json()["final_render"]
        if job and job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for the final render to finish.")


def _configure_demo_upscale(pid: str) -> None:
    root = service._project_root(pid)
    bindings = {
        "workflow": "demo_graph.api.json",
        "inputs": {
            "video": [{"node": "3", "field": "video"}],
            "width": [{"node": "2", "field": "width"}],
            "height": [{"node": "2", "field": "height"}],
            "fps": [{"node": "2", "field": "fps"}],
            "seed": [{"node": "2", "field": "seed"}],
            "positive_prompt": [{"node": "1", "field": "text"}],
        },
        "required": ["video"],
        "output": {"node": "9", "extensions": [".mp4"]},
    }
    (root / "workflows" / "demo_upscale.bindings.json").write_text(
        json.dumps(bindings, indent=2), encoding="utf-8"
    )
    project = Project.open(root)
    project.config.comfy.workflows["upscale"] = "demo_upscale.bindings.json"
    service._write_project_config(root, project.config)


def test_upscale_is_rejected_when_a_shot_video_is_still_pending(client: TestClient) -> None:
    pid = _approved_videos_demo_project(client)
    _configure_demo_upscale(pid)

    project = Project.open(service._project_root(pid))
    with project.edit_manifest() as manifest:
        stuck_id = manifest.shots[0].id
        manifest.shots[0].video.status = AssetStatus.PENDING

    res = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert res.status_code == 409, res.text
    assert "not ready to upscale" in res.json()["detail"]
    assert stuck_id in res.json()["detail"]
    assert client.get(f"/api/projects/{pid}").json()["final_render"] is None


def test_failed_regeneration_restores_shots_it_did_not_finish(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _approved_videos_demo_project(client)  # no upscale workflow -> regenerate mode
    project = Project.open(service._project_root(pid))
    before = {
        s.id: (s.video.status, s.video.upscaled_path, s.video.attempts_allowed)
        for s in project.load_manifest().shots
    }
    assert len(before) >= 2
    assert all(status is AssetStatus.PASSED for status, _, _ in before.values())
    finished_id = next(iter(before))

    def fake_generate(proj: Project, *_args: Any, **_kwargs: Any) -> Any:
        # The run finishes one shot, then stops (interrupt / GPU failure).
        with proj.edit_manifest() as manifest:
            done = next(s for s in manifest.shots if s.id == finished_id)
            done.video.status = AssetStatus.PASSED
            done.video.attempts_allowed = 99
        raise RuntimeError("simulated interrupt")

    monkeypatch.setattr(service.mvd_api, "generate", fake_generate)

    res = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert res.status_code == 202, res.text
    assert res.json()["final_render"]["mode"] == "regenerate"
    job = _wait_for_final_render(client, pid)
    assert job["status"] == "failed", job

    after = {s.id: s.video for s in project.load_manifest().shots}
    for shot_id, (status, upscaled_path, attempts_allowed) in before.items():
        video = after[shot_id]
        assert video.status is status, f"{shot_id} was left {video.status.value}"
        assert video.upscaled_path == upscaled_path
        if shot_id == finished_id:
            assert video.attempts_allowed == 99  # finished by the run: not rolled back
        else:
            assert video.attempts_allowed == attempts_allowed


def test_upscale_concurrency_is_passed_only_when_mvdirector_supports_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _approved_videos_demo_project(client)
    project = Project.open(service._project_root(pid))

    def old_upscale(project: Any, shots: Any = None, force: bool = False) -> list[Any]:
        return []

    def new_upscale(
        project: Any, shots: Any = None, force: bool = False, *, max_concurrency: Any = None
    ) -> list[Any]:
        return []

    # An mvdirector without the option is called exactly as before.
    monkeypatch.setattr(service.mvd_api, "upscale", old_upscale)
    assert service._upscale_concurrency_kwargs(project) == {}

    # With it, the open-source build is held at 1 ...
    monkeypatch.setattr(service.mvd_api, "upscale", new_upscale)
    assert service._upscale_concurrency_kwargs(project) == {"max_concurrency": 1}

    # ... and a registered project scoper's higher setting is honoured.
    project.config.comfy.max_concurrency = 4
    monkeypatch.setattr(service, "_effective_comfy_max_concurrency", lambda p: 4)
    assert service._upscale_concurrency_kwargs(project) == {"max_concurrency": 4}


def _job(**overrides: Any) -> service.FinalRenderJob:
    fields: dict[str, Any] = {
        "status": "queued",
        "resolution": "1080p",
        "width": 1920,
        "height": 1080,
        "mode": "upscale",
        "started_at": "2026-01-01T00:00:00.000+00:00",
    }
    fields.update(overrides)
    return service.FinalRenderJob(**fields)


def test_a_re_render_resumes_only_when_mvdirector_can_tell_which_clips_are_valid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_upscale_resume_supported", lambda: True)
    assert service._upscale_overwrite(_job()) is False, "skip clips that are still valid"
    assert service._upscale_overwrite(_job(force_upscale=True)) is True, "unless asked to redo all"

    # An older mvdirector skips by take number alone, which would keep a stale result.
    monkeypatch.setattr(service, "_upscale_resume_supported", lambda: False)
    assert service._upscale_overwrite(_job()) is True


@pytest.mark.parametrize("force", [False, True])
def test_final_render_passes_the_resume_decision_to_mvdirector(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, force: bool
) -> None:
    pid = _approved_videos_demo_project(client)
    _configure_demo_upscale(pid)
    seen: dict[str, Any] = {}
    real_upscale = service.mvd_api.upscale

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real_upscale(*args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "upscale", spy)
    monkeypatch.setattr(service, "_upscale_resume_supported", lambda: True)

    res = client.post(
        f"/api/projects/{pid}/final-render", json={"resolution": "720p", "force_upscale": force}
    )
    assert res.status_code == 202, res.text
    assert res.json()["final_render"]["force_upscale"] is force
    job = _wait_for_final_render(client, pid)
    assert job["status"] == "completed", job
    assert seen["overwrite"] is force
