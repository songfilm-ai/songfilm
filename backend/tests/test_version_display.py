# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from songfilm_api import __version__
from songfilm_api.config import Settings
from songfilm_api.main import create_app


def test_health_endpoint_reports_app_version(tmp_path: Path) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path))
    assert app.version == __version__
    with TestClient(app) as client:
        resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"] == __version__
    assert body["engine"] == "mvdirector"
    assert body["mix_engine"] == "weaveshift"


def test_backend_and_frontend_versions_match() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    pkg_json = json.loads((repo_root / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg_json["version"] == __version__
