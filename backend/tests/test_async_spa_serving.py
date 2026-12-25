# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests ensuring SPA index.html and /api/health stay non-blocking on the asyncio event loop."""

from __future__ import annotations

import asyncio
import inspect
import time
from pathlib import Path

import anyio
import httpx
import pytest

from songfilm_api.config import Settings
from songfilm_api.main import create_app


def _make_spa_app(tmp_path: Path):
    static_dir = tmp_path / "static"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("<!doctype html><html><body>v1</body></html>", "utf-8")
    (static_dir / "robots.txt").write_text("User-agent: *\nDisallow:\n", "utf-8")
    (tmp_path / "secret.txt").write_text("top-secret", "utf-8")
    settings = Settings(
        data_dir=tmp_path / "data",
        static_dir=static_dir,
    )
    return create_app(settings=settings), static_dir


def test_serve_spa_and_health_are_async_with_etag_and_cache_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])

    app, static_dir = _make_spa_app(tmp_path)
    spa_routes = [r for r in app.routes if getattr(r, "path", None) == "/{full_path:path}"]
    health_routes = [r for r in app.routes if getattr(r, "path", None) == "/api/health"]
    assert len(spa_routes) == 1
    assert len(health_routes) == 1
    assert inspect.iscoroutinefunction(spa_routes[0].endpoint)
    assert inspect.iscoroutinefunction(health_routes[0].endpoint)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_root = await client.get("/")
            assert r_root.status_code == 200
            assert "text/html" in r_root.headers.get("content-type", "")
            assert r_root.headers.get("cache-control") == "no-cache"
            etag_v1 = r_root.headers.get("etag")
            assert etag_v1 and etag_v1.startswith('W/"')
            assert "v1" in r_root.text

            # Matching If-None-Match returns 304 Not Modified without body.
            r_304 = await client.get("/", headers={"If-None-Match": etag_v1})
            assert r_304.status_code == 304
            assert r_304.headers.get("etag") == etag_v1
            assert r_304.content == b""

            r_spa = await client.get("/projects/proj_demo_123")
            assert r_spa.status_code == 200
            assert "v1" in r_spa.text

            r_api = await client.get("/api/does-not-exist")
            assert r_api.status_code == 404

            r_static = await client.get("/robots.txt")
            assert r_static.status_code == 200
            assert "User-agent" in r_static.text

            r_trav = await client.get("/../secret.txt")
            assert "top-secret" not in r_trav.text

            # Updating index.html refreshes cached HTML & ETag once stat TTL elapses.
            (static_dir / "index.html").write_text(
                "<!doctype html><html><body>v2-updated</body></html>", "utf-8"
            )
            clock["now"] += 2.0
            r_updated = await client.get("/", headers={"If-None-Match": etag_v1})
            assert r_updated.status_code == 200
            assert "v2-updated" in r_updated.text
            assert r_updated.headers.get("etag") != etag_v1

            # Transient disappearance of index.html falls back cleanly to cached HTML (no 500).
            (static_dir / "index.html").unlink()
            clock["now"] += 2.0
            r_fallback = await client.get("/")
            assert r_fallback.status_code == 200
            assert "v2-updated" in r_fallback.text

    asyncio.run(_run())


def test_serve_spa_and_health_succeed_when_anyio_threadpool_is_saturated(tmp_path: Path) -> None:
    """GET / and /api/health must respond on the event loop even when all sync threads are busy."""
    app, _ = _make_spa_app(tmp_path)

    async def _run() -> None:
        limiter = anyio.to_thread.current_default_thread_limiter()
        original_tokens = limiter.total_tokens
        limiter.total_tokens = 1
        try:
            await limiter.acquire()
            try:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://testserver"
                ) as client:
                    # Stress 100 concurrent SPA + health requests while threadpool is 100% blocked.
                    resps = await asyncio.wait_for(
                        asyncio.gather(
                            client.get("/api/health"),
                            *(
                                client.get("/" if i % 2 == 0 else f"/projects/proj_{i}")
                                for i in range(100)
                            ),
                        ),
                        timeout=3.0,
                    )
                    assert resps[0].status_code == 200
                    assert len(resps) == 101
                    assert all(r.status_code == 200 and "v1" in r.text for r in resps[1:])
            finally:
                limiter.release()
        finally:
            limiter.total_tokens = original_tokens

    asyncio.run(_run())


def test_serve_spa_adversarial_symlinks_null_bytes_and_long_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Adversarial inputs must never escape static_root or crash with 500."""
    clock = {"now": 2000.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])

    app, static_dir = _make_spa_app(tmp_path)
    secret = tmp_path / "secret.txt"
    (static_dir / "leak.txt").symlink_to(secret)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Symlink inside static_root pointing outside must never expose secret.txt.
            r_sym = await client.get("/leak.txt")
            assert r_sym.status_code == 200
            assert "top-secret" not in r_sym.text
            assert "v1" in r_sym.text

            # Overlong path (ENAMETOOLONG) must cleanly fall back to SPA index.
            r_long = await client.get("/" + ("a" * 5000))
            assert r_long.status_code == 200
            assert "v1" in r_long.text

            # Null byte in path must not crash or leak.
            r_null = await client.get("/index.html%00.txt")
            assert r_null.status_code == 200
            assert "v1" in r_null.text

            # Replacing index.html with a symlink outside static_root must return 404 after TTL.
            (static_dir / "index.html").unlink()
            (static_dir / "index.html").symlink_to(secret)
            clock["now"] += 2.0
            r_idx_sym = await client.get("/")
            assert r_idx_sym.status_code == 404
            assert "top-secret" not in r_idx_sym.text

    asyncio.run(_run())


def test_symlinked_index_html_at_startup_does_not_crash_app(tmp_path: Path) -> None:
    """A rejected index.html at boot must 404 per request, not break create_app / the API."""
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    real_index = tmp_path / "real_index.html"
    real_index.write_text("<!doctype html><html><body>outside</body></html>", "utf-8")
    (static_dir / "index.html").symlink_to(real_index)
    app = create_app(settings=Settings(data_dir=tmp_path / "data", static_dir=static_dir))

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_health = await client.get("/api/health")
            assert r_health.status_code == 200
            r_root = await client.get("/")
            assert r_root.status_code == 404
            assert "outside" not in r_root.text

    asyncio.run(_run())
