# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""QA regression tests for findings from the 2026-12-06 audit of PRs #9-#22."""

from __future__ import annotations

import inspect
import io
import re
from collections.abc import Iterator

import pytest
from fastapi import params as fastapi_params
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from PIL import Image

from songfilm_api import body_limit
from songfilm_api.config import get_settings
from songfilm_api.routers import mix as mix_router
from songfilm_api.routers import projects as projects_router
from songfilm_api.routers import settings as settings_router


def _concrete_path(route_path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x1", route_path)


def _accepts_multipart(route: APIRoute) -> bool:
    """True when a route accepts uploaded files (``File``/``UploadFile`` or ``request.form()``)."""
    if any(
        isinstance(p.field_info, (fastapi_params.File, fastapi_params.Form))
        for p in route.dependant.body_params
    ):
        return True
    sig = inspect.signature(route.endpoint)
    if any("UploadFile" in str(p.annotation) for p in sig.parameters.values()):
        return True
    # /prepare parses multipart itself from the raw Request.
    return "request.form()" in inspect.getsource(route.endpoint)


def _multipart_scope(method: str, path: str, content_type: str = "multipart/form-data; boundary=x"):
    return {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [(b"content-type", content_type.encode("latin-1"))],
    }


def test_every_core_upload_route_gets_the_multipart_body_limit() -> None:
    """Upload routes must get max_request_bytes; non-upload core routes must stay JSON-capped."""
    routes = [
        r
        for r in [
            *projects_router.router.routes,
            *mix_router.router.routes,
            *settings_router.router.routes,
        ]
        if isinstance(r, APIRoute)
    ]
    max_req = get_settings().max_request_bytes
    assert max_req > body_limit.MAX_NON_MULTIPART_BODY_BYTES

    upload_endpoints: list[tuple[str, str]] = []
    missing_allowlist: list[str] = []
    over_allowed: list[str] = []

    for r in routes:
        concrete = _concrete_path(r.path)
        is_upload = _accepts_multipart(r)
        for method in sorted(r.methods or set()):
            limit = body_limit.request_body_limit(_multipart_scope(method, concrete))
            if is_upload:
                upload_endpoints.append((method, r.path))
                if limit != max_req:
                    missing_allowlist.append(f"{method} {r.path}")
            elif limit != body_limit.MAX_NON_MULTIPART_BODY_BYTES:
                over_allowed.append(f"{method} {r.path}")

    assert upload_endpoints, "expected at least one multipart upload route"
    assert missing_allowlist == [], f"Upload routes capped at JSON limit: {missing_allowlist}"
    assert over_allowed == [], f"Non-upload routes allowed multipart limit: {over_allowed}"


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


def test_multipart_content_type_prefix_spoof_stays_capped(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Media types like 'multipart/form-data-evil' must not inherit the multipart upload limit."""
    monkeypatch.setattr(body_limit, "MAX_NON_MULTIPART_BODY_BYTES", 1024)
    created = client.post("/api/projects", json={"title": "Spoof", "demo_mode": True})
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    shot_id = planned.json()["manifest"]["shots"][0]["id"]

    for path in (
        f"/api/projects/{pid}/shots/{shot_id}/recolor-mask",
        f"/api/projects/{pid}/prepare",
    ):
        res = client.post(
            path,
            content=b"x" * 2048,
            headers={"content-type": "multipart/form-data-evil; boundary=fake"},
        )
        assert res.status_code == 413, (path, res.status_code, res.text)

    assert body_limit.is_multipart_form_data("MULTIPART/FORM-DATA; boundary=abc")
    assert body_limit.is_multipart_form_data("  multipart/form-data ; charset=utf-8")
    assert not body_limit.is_multipart_form_data("multipart/form-data-evil; boundary=abc")


def test_streamed_413_sets_connection_close_and_keeps_cors(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-stream 413 responses must set Connection: close to prevent keep-alive desync."""
    monkeypatch.setattr(body_limit, "MAX_NON_MULTIPART_BODY_BYTES", 1024)

    def chunked_json() -> Iterator[bytes]:
        yield b'{"title": "'
        for _ in range(8):
            yield b"a" * 512
        yield b'"}'

    res = client.post(
        "/api/projects",
        content=chunked_json(),
        headers={
            "content-type": "application/json",
            "origin": "http://localhost:5173",
        },
    )
    assert res.status_code == 413
    assert res.headers.get("connection") == "close"
    assert res.headers.get("access-control-allow-origin") == "http://localhost:5173"
