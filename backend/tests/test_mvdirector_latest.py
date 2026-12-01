# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Settings and demo behavior for options added in recent mvdirector releases.

``retry.keep_vision_passing_lipsync`` and ``comfy.cleanup_after_download`` exist only on newer
mvdirector builds; SongFilm reports them as ``null`` and refuses to change them otherwise.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from mvdirector.config import ComfyConfig, RetryConfig
from pydantic import BaseModel

from songfilm_api import service
from songfilm_api.demo import _DemoComfyServer

NEW_FIELDS: dict[str, type[BaseModel]] = {
    "keep_vision_passing_lipsync": RetryConfig,
    "cleanup_after_download": ComfyConfig,
}


def _supported(field: str) -> bool:
    return field in NEW_FIELDS[field].model_fields


def _create(client: TestClient) -> str:
    created = client.post("/api/projects", json={"title": "Latest", "demo_mode": True})
    assert created.status_code in (200, 201)
    return str(created.json()["id"])


@pytest.mark.parametrize("field", sorted(NEW_FIELDS))
def test_new_settings_report_mvdirector_defaults_or_null(client: TestClient, field: str) -> None:
    project_id = _create(client)
    settings = client.get(f"/api/projects/{project_id}").json()["pipeline_settings"]
    # Both default to on in mvdirector; null means the installed mvdirector lacks the option.
    assert settings[field] is (True if _supported(field) else None)


@pytest.mark.parametrize("field", sorted(NEW_FIELDS))
def test_new_settings_can_be_turned_off_and_persist(client: TestClient, field: str) -> None:
    if not _supported(field):
        pytest.skip(f"installed mvdirector predates {field}")
    project_id = _create(client)
    res = client.patch(f"/api/projects/{project_id}/settings", json={field: False})
    assert res.status_code == 200, res.text
    assert res.json()["pipeline_settings"][field] is False

    reopened = service.open_project(project_id)
    config = reopened.config
    section = config.retry if field == "keep_vision_passing_lipsync" else config.comfy
    assert getattr(section, field) is False


def test_a_setting_the_installed_mvdirector_lacks_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_id = _create(client)
    targets = dict(service._PIPELINE_SETTING_TARGETS)
    targets["cleanup_after_download"] = ("comfy", "not_in_this_mvdirector")
    monkeypatch.setattr(service, "_PIPELINE_SETTING_TARGETS", targets)
    res = client.patch(
        f"/api/projects/{project_id}/settings", json={"cleanup_after_download": False}
    )
    assert res.status_code == 400
    assert "newer mvdirector" in res.json()["detail"]


def _demo_post(server: _DemoComfyServer, path: str, body: object | bytes) -> httpx.Response:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    with httpx.Client(transport=server.transport(), base_url="http://demo") as http:
        return http.post(path, content=content)


def test_demo_comfy_forgets_a_prompt_when_its_history_is_deleted() -> None:
    server = _DemoComfyServer()
    first = _demo_post(server, "/prompt", {"prompt": {"1": {"inputs": {"text": "a"}}}})
    second = _demo_post(server, "/prompt", {"prompt": {"1": {"inputs": {"text": "b"}}}})
    first_id, second_id = first.json()["prompt_id"], second.json()["prompt_id"]

    assert _demo_post(server, "/history", {"delete": [first_id, 7, "unknown"]}).status_code == 200
    assert set(server.queued) == {second_id}

    assert _demo_post(server, "/history", {"clear": True}).status_code == 200
    assert server.queued == {}

    assert _demo_post(server, "/history", b"not json").status_code == 400
    assert _demo_post(server, "/history", [1, 2]).status_code == 400
