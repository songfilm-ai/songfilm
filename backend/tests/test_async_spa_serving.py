"""Tests ensuring SPA index.html serving stays non-blocking on the asyncio event loop."""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path

import anyio
import httpx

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


def test_serve_spa_is_async_and_handles_routes_and_cache_invalidation(tmp_path: Path) -> None:
    app, static_dir = _make_spa_app(tmp_path)
    spa_routes = [r for r in app.routes if getattr(r, "path", None) == "/{full_path:path}"]
    assert len(spa_routes) == 1
    assert inspect.iscoroutinefunction(spa_routes[0].endpoint)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_root = await client.get("/")
            assert r_root.status_code == 200
            assert "text/html" in r_root.headers.get("content-type", "")
            assert "v1" in r_root.text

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

            # Updating index.html on disk refreshes the cached HTML body.
            (static_dir / "index.html").write_text(
                "<!doctype html><html><body>v2-updated</body></html>", "utf-8"
            )
            r_updated = await client.get("/")
            assert r_updated.status_code == 200
            assert "v2-updated" in r_updated.text

    asyncio.run(_run())


def test_serve_spa_root_succeeds_when_anyio_threadpool_is_saturated(tmp_path: Path) -> None:
    """GET / must respond on the event loop even when all sync worker threads are busy."""
    app, _ = _make_spa_app(tmp_path)

    async def _run() -> None:
        limiter = anyio.to_thread.current_default_thread_limiter()
        original_tokens = limiter.total_tokens
        limiter.total_tokens = 1
        try:
            # Occupy the single threadpool token so any sync `def` route would deadlock/hang.
            await limiter.acquire()
            try:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://testserver"
                ) as client:
                    # Stress 100 concurrent SPA requests while the sync threadpool is 100% blocked.
                    resps = await asyncio.wait_for(
                        asyncio.gather(
                            *(
                                client.get("/" if i % 2 == 0 else f"/projects/proj_{i}")
                                for i in range(100)
                            )
                        ),
                        timeout=3.0,
                    )
                    assert len(resps) == 100
                    assert all(r.status_code == 200 and "v1" in r.text for r in resps)
            finally:
                limiter.release()
        finally:
            limiter.total_tokens = original_tokens

    asyncio.run(_run())


def test_serve_spa_adversarial_symlinks_null_bytes_and_long_paths(tmp_path: Path) -> None:
    """Adversarial inputs must never escape static_root or crash with 500."""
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

            # Replacing index.html with a symlink outside static_root must return 404.
            (static_dir / "index.html").unlink()
            (static_dir / "index.html").symlink_to(secret)
            r_idx_sym = await client.get("/")
            assert r_idx_sym.status_code == 404
            assert "top-secret" not in r_idx_sym.text

    asyncio.run(_run())
