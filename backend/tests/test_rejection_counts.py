# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for total_rejections in cost estimates and durable per-shot rejection_count."""

from __future__ import annotations

from fastapi.testclient import TestClient

from songfilm_api import service


def test_cost_estimate_and_manifest_expose_rejection_counts(client: TestClient) -> None:
    created = client.post(
        "/api/projects", json={"title": "Rejection Count Test", "demo_mode": True}
    )
    assert created.status_code in (200, 201)
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200

    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        manifest.shots[0].rejection_count = 2
        manifest.shots[1].rejection_count = 1

    proj_res = client.get(f"/api/projects/{pid}")
    assert proj_res.status_code == 200
    shots = proj_res.json()["manifest"]["shots"]
    assert shots[0]["rejection_count"] == 2
    assert shots[1]["rejection_count"] == 1

    cost_res = client.get(f"/api/projects/{pid}/cost-estimate")
    assert cost_res.status_code == 200
    assert cost_res.json()["total_rejections"] == 3


def test_real_still_reject_increments_and_persists_across_regeneration(
    client: TestClient,
) -> None:
    created = client.post("/api/projects", json={"title": "E2E Rejection Test", "demo_mode": True})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200

    shot_id = client.get(f"/api/projects/{pid}").json()["manifest"]["shots"][0]["id"]
    gen = client.post(f"/api/projects/{pid}/stills/generate", json={"shot_ids": [shot_id]})
    assert gen.status_code == 200, gen.text

    # Reject the still via the real review endpoint (which also regenerates).
    rej = client.post(
        f"/api/projects/{pid}/stills/{shot_id}/review",
        json={"decision": "reject", "note": "too dark"},
    )
    assert rej.status_code == 200, rej.text
    shot_after = next(s for s in rej.json()["manifest"]["shots"] if s["id"] == shot_id)
    assert shot_after["rejection_count"] == 1

    cost_res = client.get(f"/api/projects/{pid}/cost-estimate")
    assert cost_res.status_code == 200
    assert cost_res.json()["total_rejections"] == 1
