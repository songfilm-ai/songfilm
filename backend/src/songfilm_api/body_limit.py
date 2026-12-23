# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Transport-level request body size limits.

Starlette spools an entire ``multipart/form-data`` body to temporary files (and FastAPI buffers a
whole JSON body in memory) *before* any endpoint code runs, so the per-file
``SONGFILM_MAX_UPLOAD_MB`` checks in :mod:`songfilm_api.service` only fire after an arbitrarily
large (or never-ending) body has already been received. This middleware bounds the body while it
streams in: a declared ``Content-Length`` over the limit is refused before any bytes are read, and
chunked or under-declared bodies are cut off as soon as the running total crosses the limit.
"""

from __future__ import annotations

import json
import re

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from songfilm_api.config import get_settings

# JSON / form-urlencoded bodies are parsed fully in memory. The largest schema-valid payload
# (500 shot prompt updates at their maximum lengths in 4-byte UTF-8) stays under ~16 MiB.
MAX_NON_MULTIPART_BODY_BYTES = 32 * 1024 * 1024

# Core SongFilm routes that genuinely accept streaming ``multipart/form-data`` file uploads.
# JSON-only routes under ``/api/projects``, ``/api/mix``, and ``/api/settings`` must stay
# bounded by ``MAX_NON_MULTIPART_BODY_BYTES`` even if a client spoofs ``multipart/form-data``.
_MULTIPART_UPLOAD_PATH_RE = re.compile(
    r"^/api/(?:"
    r"projects/[^/]+/(?:"
    r"inputs(?:/(?:stems|tracklist|style-references))?"
    r"|prepare"
    r"|shots/[^/]+/(?:sfx|driving-video|sketch|recolor-mask)"
    r"|references/(?:upload|upload-multi|detect-members|synthesize-turnaround|replace-panel)"
    r")"
    r"|mix/tracks/upload"
    r")/?$"
)
_CORE_API_PREFIXES = (
    "/api/projects",
    "/api/mix",
    "/api/settings",
    "/api/health",
    "/api/environment",
)


class _BodyTooLarge(HTTPException):
    """Raised from ``receive`` once the streamed body crosses the limit.

    It is an ``HTTPException`` so FastAPI's body parser re-raises it unchanged (instead of
    wrapping it in a generic ``400``) and the app's exception middleware renders the ``413``.
    Setting ``Connection: close`` ensures the ASGI server closes the socket instead of trying to
    parse unread streamed body bytes as the next keep-alive request.
    """

    def __init__(self, limit: int) -> None:
        super().__init__(
            status_code=413,
            detail=_limit_detail(limit),
            headers={"Connection": "close"},
        )


def is_multipart_form_data(content_type: str) -> bool:
    """Return True only when the Content-Type media type is exactly ``multipart/form-data``."""
    return content_type.split(";", 1)[0].strip().lower() == "multipart/form-data"


def _limit_detail(limit: int) -> str:
    limit_mb = max(1, limit // (1024 * 1024))
    return f"Request body exceeds the {limit_mb} MB limit for this request."


def request_body_limit(scope: Scope) -> int:
    """Return the maximum accepted body size, in bytes, for this request."""
    content_type = Headers(scope=scope).get("content-type", "")
    if is_multipart_form_data(content_type):
        path = re.sub(r"/+", "/", str(scope.get("path") or ""))
        method = str(scope.get("method") or "").upper()
        is_core_api = any(
            path == prefix or path.startswith(f"{prefix}/") for prefix in _CORE_API_PREFIXES
        )
        if not is_core_api or (method == "POST" and _MULTIPART_UPLOAD_PATH_RE.match(path)):
            return get_settings().max_request_bytes
    return MAX_NON_MULTIPART_BODY_BYTES


async def _send_413(send: Send, limit: int) -> None:
    body = json.dumps({"detail": _limit_detail(limit)}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RequestBodyLimitMiddleware:
    """Reject HTTP request bodies larger than :func:`request_body_limit` while streaming."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = request_body_limit(scope)
        raw_length = Headers(scope=scope).get("content-length")
        if raw_length is not None:
            try:
                declared = int(raw_length)
            except ValueError:
                declared = None
            if declared is not None and declared > limit:
                await _send_413(send, limit)
                return

        received = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge(limit)
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            # Normally rendered by the app's HTTPException handler; this covers bodies read
            # outside FastAPI routing (e.g. a mounted sub-app).
            if response_started:
                raise
            await _send_413(send, limit)
