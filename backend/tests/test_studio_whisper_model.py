# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for Studio-level Whisper transcription model setting."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from songfilm_api import service, studio_settings


def test_studio_whisper_model_validation_and_persistence(client: TestClient) -> None:
    # Default is unset (inherits SONGFILM_WHISPER_MODEL / large-v3-turbo).
    initial = client.get("/api/settings")
    assert initial.status_code == 200
    assert initial.json()["whisper_model"] is None

    # Invalid, path-traversal, and control-char model names are rejected.
    for bad in ("evil-model", "../../etc/passwd", "small\r\nX-Hdr: 1", "LARGE-V3", True, 123):
        res = client.patch("/api/settings", json={"whisper_model": bad})
        assert res.status_code == 422

    # Valid model persists to StudioSettings.
    updated = client.patch("/api/settings", json={"whisper_model": "small"})
    assert updated.status_code == 200
    assert updated.json()["whisper_model"] == "small"
    assert studio_settings.load_studio_settings().whisper_model == "small"

    # Empty string clears back to None (default).
    cleared = client.patch("/api/settings", json={"whisper_model": ""})
    assert cleared.status_code == 200
    assert cleared.json()["whisper_model"] is None
    assert studio_settings.load_studio_settings().whisper_model is None


def test_studio_whisper_model_applies_to_runtime_scoped_projects_and_sanitizes_disk(
    client: TestClient,
) -> None:
    assert client.patch("/api/settings", json={"whisper_model": "medium"}).status_code == 200

    created = client.post("/api/projects", json={"title": "Whisper Runtime", "demo_mode": False})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    project = service.open_project(pid)
    original = project.config.prepare.whisper_model
    with service._apply_studio_runtime_credentials(project, demo_mode=False) as scoped:
        assert scoped.config.prepare.whisper_model == "medium"
    # Must restore original config value after exiting scoped context.
    assert project.config.prepare.whisper_model == original

    # Corrupt/tampered whisper_model on disk must be safely coerced to None on load.
    settings_path = studio_settings._settings_path()
    raw = json.loads(settings_path.read_text(encoding="utf-8"))
    raw["whisper_model"] = "../../evil"
    settings_path.write_text(json.dumps(raw), encoding="utf-8")
    assert studio_settings.load_studio_settings().whisper_model is None
