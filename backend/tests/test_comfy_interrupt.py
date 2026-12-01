# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for ComfyUI interrupt endpoint and Autopilot pause interrupt hook."""

from __future__ import annotations

import concurrent.futures
from typing import Any

import pytest
from fastapi.testclient import TestClient

from songfilm_api import service
from songfilm_api.schemas import AutopilotJob


def test_interrupt_comfy_demo_mode_skips_network(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Demo Interrupt", "demo_mode": True})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    res = client.post(f"/api/projects/{pid}/comfy/interrupt")
    assert res.status_code == 200
    body = res.json()
    assert body["interrupted"] is False
    assert body["demo_mode"] is True


def test_interrupt_comfy_live_mode_calls_client_with_origin_gated_headers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        client.patch(
            "/api/settings",
            json={
                "comfy_url": "http://127.0.0.1:8188",
                "comfy_auth_type": "bearer",
                "comfy_token": "secret-token",
            },
        ).status_code
        == 200
    )

    created = client.post("/api/projects", json={"title": "Live Interrupt", "demo_mode": False})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    calls: list[dict[str, Any]] = []

    class _FakeComfyClient:
        def __init__(self, cfg: Any) -> None:
            self.cfg = cfg

        def __enter__(self) -> _FakeComfyClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def interrupt(self) -> None:
            calls.append({"base_url": self.cfg.base_url, "headers": dict(self.cfg.headers)})

    monkeypatch.setattr(service, "ComfyClient", _FakeComfyClient)

    # Same origin -> receives Studio Bearer header.
    res_same = client.post(f"/api/projects/{pid}/comfy/interrupt")
    assert res_same.status_code == 200
    assert res_same.json()["interrupted"] is True
    assert calls[-1]["headers"] == {"Authorization": "Bearer secret-token"}

    # Different origin -> does NOT receive Studio Bearer header.
    project = service.open_project(pid)
    project.config.comfy.base_url = "http://127.0.0.1:9999"
    service._write_project_config(project.root, project.config, explicit_comfy_url=True)

    res_other = client.post(f"/api/projects/{pid}/comfy/interrupt")
    assert res_other.status_code == 200
    assert res_other.json()["interrupted"] is True
    assert calls[-1]["base_url"] == "http://127.0.0.1:9999"
    assert calls[-1]["headers"] == {}


def test_interrupt_comfy_blocks_ssrf_and_invalid_project_ids(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "SSRF Interrupt", "demo_mode": False})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    # Point project comfy.base_url at cloud metadata endpoint -> must be rejected before network.
    project = service.open_project(pid)
    project.config.comfy.base_url = "http://169.254.169.254/latest/meta-data/"
    service._write_project_config(project.root, project.config, explicit_comfy_url=True)

    res_ssrf = client.post(f"/api/projects/{pid}/comfy/interrupt")
    assert res_ssrf.status_code == 400

    assert client.post("/api/projects/nonexistent/comfy/interrupt").status_code == 404
    assert client.post("/api/projects/..%2Fetc%2Fpasswd/comfy/interrupt").status_code in (400, 404)


def test_pause_autopilot_only_interrupts_when_active(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = client.post("/api/projects", json={"title": "Pause Interrupt", "demo_mode": False})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    called = {"count": 0}

    def _boom(_pid: str) -> Any:
        called["count"] += 1
        raise RuntimeError("comfy unreachable")

    monkeypatch.setattr(service, "interrupt_project_comfy", _boom)

    # Idle Autopilot must NOT fire an interrupt (avoid killing another project's GPU job).
    res_idle = client.post(f"/api/projects/{pid}/autopilot/pause")
    assert res_idle.status_code == 200
    assert called["count"] == 0

    # Active ("running") Autopilot DOES fire a best-effort interrupt and still returns 200.
    service._save_autopilot_job(
        pid,
        AutopilotJob(status="running", current_step="videos", started_at="2026-11-27T00:00:00Z"),
    )
    res_active = client.post(f"/api/projects/{pid}/autopilot/pause")
    assert res_active.status_code == 200
    assert called["count"] == 1
    assert res_active.json()["autopilot"]["status"] == "paused"


def test_interrupt_comfy_handles_concurrent_burst(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = client.post("/api/projects", json={"title": "Burst Interrupt", "demo_mode": False})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    class _FastComfyClient:
        def __init__(self, _cfg: Any) -> None:
            pass

        def __enter__(self) -> _FastComfyClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def interrupt(self) -> None:
            return None

    monkeypatch.setattr(service, "ComfyClient", _FastComfyClient)

    def _fire(_: int) -> int:
        return client.post(f"/api/projects/{pid}/comfy/interrupt").status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        codes = list(pool.map(_fire, range(12)))
    assert all(code == 200 for code in codes)
