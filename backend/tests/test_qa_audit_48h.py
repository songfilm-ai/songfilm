# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""QA regression tests for findings from the 2026-12-06 audit of PRs #9-#22."""

from __future__ import annotations

import inspect
import io
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from PIL import Image

from songfilm_api import body_limit
from songfilm_api.routers import mix as mix_router
from songfilm_api.routers import projects as projects_router
from songfilm_api.routers import settings as settings_router


def _concrete_path(route_path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x1", route_path)


def _accepts_multipart(route: APIRoute) -> bool:
    """True when a route reads uploaded files (``UploadFile`` params or a raw ``Request`` form)."""
    sig = inspect.signature(route.endpoint)
    if any("UploadFile" in str(p.annotation) for p in sig.parameters.values()):
        return True
    # /prepare parses multipart itself from the raw Request.
    return "request.form()" in inspect.getsource(route.endpoint)


def test_every_core_upload_route_gets_the_multipart_body_limit() -> None:
    """Upload routes must not fall back to the JSON body cap (recolor-mask regression)."""
    routes = [
        *projects_router.router.routes,
        *mix_router.router.routes,
        *settings_router.router.routes,
    ]
    upload_routes = [
        r
        for r in routes
        if isinstance(r, APIRoute) and "POST" in (r.methods or set()) and _accepts_multipart(r)
    ]
    assert upload_routes, "expected at least one multipart upload route"
    missing = [
        r.path
        for r in upload_routes
        if not body_limit._MULTIPART_UPLOAD_PATH_RE.match(_concrete_path(r.path))
    ]
    assert missing == [], f"Upload routes missing from _MULTIPART_UPLOAD_PATH_RE: {missing}"


def test_recolor_mask_upload_above_json_cap_is_not_rejected_by_body_limit(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recolor mask bigger than the JSON cap but within max_upload_mb must reach the service."""
    monkeypatch.setattr(body_limit, "MAX_NON_MULTIPART_BODY_BYTES", 1024)
    created = client.post("/api/projects", json={"title": "Mask", "demo_mode": True})
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200, planned.text
    shot_id = planned.json()["manifest"]["shots"][0]["id"]

    buf = io.BytesIO()
    Image.new("L", (256, 256), 128).save(buf, "PNG", compress_level=0)
    payload = buf.getvalue()
    assert len(payload) > 1024

    res = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/recolor-mask",
        files={"file": ("mask.png", payload, "image/png")},
    )
    assert res.status_code == 200, res.text
    shot = next(s for s in res.json()["manifest"]["shots"] if s["id"] == shot_id)
    assert shot["post_recolor_mask"] == f"assets/masks/{shot_id}_recolor_mask.png"
