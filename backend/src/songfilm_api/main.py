# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""FastAPI application entrypoint for SongFilm Music Video Studio."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import stat
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from mvdirector.errors import ComfyResourceError, LLMQuotaError, MVDError, ProjectLocked

from songfilm_api import __version__, service, studio_settings
from songfilm_api.body_limit import RequestBodyLimitMiddleware
from songfilm_api.compat_legacy import warn_removed_local_adapter_env
from songfilm_api.config import Settings, get_settings, redact_data_paths, set_settings
from songfilm_api.extensions import SongFilmExtensions, get_extensions, set_extensions
from songfilm_api.ffmpeg_check import check_ffmpeg_compatibility
from songfilm_api.routers import mix, projects
from songfilm_api.routers import settings as settings_router
from songfilm_api.schemas import EnvironmentReportOut

logger = logging.getLogger(__name__)


def _sanitize_non_finite_floats(value: Any) -> Any:
    """Convert non-finite floats (NaN, Inf) to strings so JSONResponse never raises ValueError."""
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, list):
        return [_sanitize_non_finite_floats(item) for item in value]
    if isinstance(value, dict):
        return {k: _sanitize_non_finite_floats(v) for k, v in value.items()}
    return value


def _build_lifespan(
    extra_lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        get_extensions().metadata_store.init()
        studio_settings.sync_process_env()
        ffmpeg_report = check_ffmpeg_compatibility()
        if not ffmpeg_report.ok:
            logger.error("FFmpeg compatibility check failed: %s", ffmpeg_report.error)
        if extra_lifespan is not None:
            async with extra_lifespan(app):
                yield
        else:
            yield

    return _lifespan


def create_app(
    *,
    settings: Settings | None = None,
    extensions: SongFilmExtensions | None = None,
    extra_routers: Sequence[APIRouter] = (),
    extra_lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    configure_app: Callable[[FastAPI], None] | None = None,
    title: str | None = None,
) -> FastAPI:
    """Build the SongFilm FastAPI application with optional enterprise extensions.

    ``extra_routers`` and ``configure_app`` are applied *before* the static SPA catch-all route so
    extension endpoints (e.g. auth, billing, SSE streams) are never shadowed by ``serve_spa``.
    """
    if settings is not None:
        set_settings(settings)
    if extensions is not None:
        set_extensions(extensions)

    active_settings = get_settings()
    warn_removed_local_adapter_env(os.environ)
    app = FastAPI(
        title=title or "SongFilm Music Video Studio API",
        version=__version__,
        description="Music Video Director Studio backend powered by mvdirector.",
        lifespan=_build_lifespan(extra_lifespan),
    )

    # Added first so it is the innermost middleware: CORS still decorates its 413 responses.
    app.add_middleware(RequestBodyLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=active_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[
            "X-SongFilm-Queued",
            "X-SongFilm-Job-Id",
            "X-SongFilm-Queue-Position",
            "X-SongFilm-Queue-Label",
            "X-SongFilm-Queue-Message",
            "X-SongFilm-Operation",
        ],
    )

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation_error(
        _req: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": _sanitize_non_finite_floats(jsonable_encoder(exc.errors()))},
        )

    @app.exception_handler(ProjectLocked)
    async def _handle_project_locked(_req: Request, exc: ProjectLocked) -> JSONResponse:
        msg = str(exc)
        if "holds" in msg and ".run.lock" in msg:
            user_msg = (
                "Another generation or render job is currently running on this project. "
                "Please wait for it to finish, or cancel it before performing this action."
            )
        else:
            user_msg = redact_data_paths(msg)
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": user_msg},
        )

    @app.exception_handler(ComfyResourceError)
    async def _handle_comfy_resource_error(_req: Request, exc: ComfyResourceError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": redact_data_paths(str(exc))},
        )

    @app.exception_handler(LLMQuotaError)
    async def _handle_llm_quota_error(_req: Request, exc: LLMQuotaError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            content={"detail": redact_data_paths(str(exc))},
        )

    @app.exception_handler(MVDError)
    async def _handle_mvd_error(_req: Request, exc: MVDError) -> JSONResponse:
        # Engine errors embed absolute workspace paths; never reveal the server's layout.
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": redact_data_paths(str(exc))},
        )

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "version": __version__,
            "engine": "mvdirector",
            "mix_engine": "weaveshift",
        }

    @app.get(
        "/api/environment",
        response_model=EnvironmentReportOut,
        dependencies=[Depends(projects._bind_request_context)],
    )
    def environment_diagnostics(
        comfy_url: str | None = None,
        ollama_url: str | None = None,
    ) -> EnvironmentReportOut:
        return service.inspect_environment(comfy_url=comfy_url, ollama_url=ollama_url)

    app.include_router(projects.router)
    app.include_router(settings_router.router)
    app.include_router(mix.router)
    for extra_router in extra_routers:
        app.include_router(extra_router)

    if configure_app is not None:
        configure_app(app)

    if (
        active_settings.static_dir is not None
        and (active_settings.static_dir / "index.html").is_file()
    ):
        static_root = active_settings.static_dir.resolve()
        assets_dir = static_root / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        index_path = static_root / "index.html"
        index_cache: dict[str, Any] = {
            "sig": None,
            "body": b"",
            "etag": "",
            "checked_at": 0.0,
        }
        index_stat_ttl_seconds = 1.0

        def _load_index_html(*, force_stat: bool = False) -> tuple[bytes, str]:
            now = time.monotonic()
            if (
                not force_stat
                and index_cache["sig"] is not None
                and (now - float(index_cache["checked_at"])) < index_stat_ttl_seconds
            ):
                return index_cache["body"], index_cache["etag"]
            try:
                st = os.lstat(index_path)
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
                sig = (st.st_ino, st.st_mtime_ns, st.st_size)
                if index_cache["sig"] != sig:
                    body = index_path.read_bytes()
                    etag = f'W/"{hashlib.sha256(body).hexdigest()[:16]}"'
                    index_cache["body"] = body
                    index_cache["etag"] = etag
                    index_cache["sig"] = sig
                index_cache["checked_at"] = now
            except OSError:
                if index_cache["sig"] is not None:
                    index_cache["checked_at"] = now
                    return index_cache["body"], index_cache["etag"]
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Not Found"
                ) from None
            return index_cache["body"], index_cache["etag"]

        def _etag_matches(if_none_match: str | None, etag: str) -> bool:
            if not if_none_match or not etag:
                return False
            raw_target = etag[2:] if etag.startswith("W/") else etag
            for part in if_none_match.split(","):
                tok = part.strip()
                if tok == "*":
                    return True
                tok_clean = tok[2:] if tok.startswith("W/") else tok
                if tok_clean == raw_target:
                    return True
            return False

        def _index_response(request: Request) -> Response:
            body, etag = _load_index_html()
            headers = {"ETag": etag, "Cache-Control": "no-cache"}
            if _etag_matches(request.headers.get("if-none-match"), etag):
                return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
            return HTMLResponse(content=body, headers=headers)

        # Warm the cache at startup, but never fail app construction: a rejected (symlinked or
        # non-regular) index.html must surface as a per-request 404, not take down the API.
        with suppress(HTTPException):
            _load_index_html(force_stat=True)

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str, request: Request) -> Response:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
            if full_path and "\x00" not in full_path:
                try:
                    candidate = (static_root / full_path).resolve()
                    servable = candidate.is_relative_to(static_root) and candidate.is_file()
                except (OSError, ValueError):
                    # e.g. ENAMETOOLONG for an absurdly long client route.
                    servable = False
                if servable:
                    if candidate == index_path:
                        return _index_response(request)
                    return FileResponse(candidate)
            return _index_response(request)

    return app


app = create_app()
