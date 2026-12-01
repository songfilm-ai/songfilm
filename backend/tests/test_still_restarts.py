# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for retry.max_still_restarts setting and asset_restarted live progress events."""

from __future__ import annotations

from fastapi.testclient import TestClient

from songfilm_api import service


def test_max_still_restarts_validation_and_persistence(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Still Restarts", "demo_mode": True})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    # Reject booleans, floats, strings, and out-of-range values.
    for bad in (True, False, -1, 11, 1.5, "two"):
        res = client.patch(f"/api/projects/{pid}/settings", json={"max_still_restarts": bad})
        assert res.status_code == 422

    # Boundary values 0 and 10 both succeed.
    for valid in (0, 10, 3):
        updated = client.patch(
            f"/api/projects/{pid}/settings",
            json={"keep_still_on_video_fail": False, "max_still_restarts": valid},
        )
        assert updated.status_code == 200
        ps = updated.json()["pipeline_settings"]
        assert ps["keep_still_on_video_fail"] is False
        assert ps["max_still_restarts"] == valid
        assert service.open_project(pid, read_only=True).config.retry.max_still_restarts == valid


def test_asset_restarted_event_sets_restarting_state_and_clears_on_next_event(
    client: TestClient,
) -> None:
    created = client.post("/api/projects", json={"title": "Restart Progress", "demo_mode": True})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    with service._track_live_progress(
        pid, operation="videos", label="Generating videos", total_items=4
    ):
        service._update_live_progress_from_event(
            pid, {"kind": "asset_restarted", "shot_id": "s3", "asset": "video"}
        )
        progress = client.get(f"/api/projects/{pid}/progress").json()
        assert progress["active"] is True
        assert progress["shot_id"] == "s3"
        assert progress["completed_items"] == 0
        assert progress["label"] == "Generating videos"
        assert progress["comfy_state"] == "restarting"

        # Subsequent event for the next shot must clear "restarting" and keep original label.
        service._update_live_progress_from_event(
            pid, {"kind": "attempt_started", "shot_id": "s4", "asset": "video", "attempt": 1}
        )
        next_progress = client.get(f"/api/projects/{pid}/progress").json()
        assert next_progress["shot_id"] == "s4"
        assert next_progress["label"] == "Generating videos"
        assert next_progress["comfy_state"] == "running"
        assert next_progress["completed_items"] == 0
