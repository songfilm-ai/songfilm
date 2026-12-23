# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for the white/black-box QA, stress, and security audit findings."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from songfilm_api import body_limit, service, studio_settings
from songfilm_api.config import Settings, set_settings
from songfilm_api.extensions import RequestContext, SongFilmExtensions, set_extensions
from songfilm_api.main import create_app

# --- Request body limits (uploads were fully spooled before the size check) --------------------


def test_max_request_bytes_defaults_and_env_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SONGFILM_MAX_REQUEST_MB", raising=False)
    mib = 1024 * 1024
    # Default 1024 MB per file: 4 files' worth beats the 2 GiB stem-pack cap.
    assert Settings(data_dir=tmp_path).max_request_bytes == (4 * 1024 + 64) * mib
    # Small per-file limit: a full 64-file stem pack still fits in one request.
    assert Settings(data_dir=tmp_path, max_upload_mb=20).max_request_bytes == (64 * 20 + 64) * mib
    assert Settings(data_dir=tmp_path, max_upload_mb=100).max_request_bytes == (2048 + 64) * mib

    monkeypatch.setenv("SONGFILM_MAX_REQUEST_MB", "300")
    assert Settings(data_dir=tmp_path).max_request_bytes == 300 * mib
    for bad in ("0", "-1", "abc"):
        monkeypatch.setenv("SONGFILM_MAX_REQUEST_MB", bad)
        with pytest.raises(ValueError, match="SONGFILM_MAX_REQUEST_MB"):
            Settings(data_dir=tmp_path)


def _create_project(client: TestClient, title: str = "QA") -> str:
    res = client.post("/api/projects", json={"title": title, "demo_mode": True})
    assert res.status_code == 201, res.text
    return str(res.json()["id"])


def test_oversized_multipart_rejected_by_declared_length(
    client: TestClient, tmp_path: Path
) -> None:
    set_settings(Settings(data_dir=tmp_path / "songfilm_data", max_upload_mb=1, max_request_mb=2))
    pid = _create_project(client)
    res = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix.wav", b"\0" * (3 * 1024 * 1024), "audio/wav")},
    )
    assert res.status_code == 413
    assert "2 MB limit" in res.json()["detail"]
    # Nothing was written into the project inputs.
    assert not (service._project_root(pid) / "inputs" / "mix.wav").exists()


def test_streamed_multipart_body_is_cut_off_at_the_limit(
    client: TestClient, tmp_path: Path
) -> None:
    set_settings(Settings(data_dir=tmp_path / "songfilm_data", max_upload_mb=1, max_request_mb=2))
    pid = _create_project(client)

    def endless_upload() -> Iterator[bytes]:
        yield (
            b'--XX\r\nContent-Disposition: form-data; name="mix"; filename="mix.wav"\r\n'
            b"Content-Type: audio/wav\r\n\r\n"
        )
        chunk = b"\0" * 65536
        for _ in range(256):  # 16 MiB, well past the 2 MiB request cap
            yield chunk

    res = client.post(
        f"/api/projects/{pid}/inputs",
        content=endless_upload(),
        headers={"content-type": "multipart/form-data; boundary=XX"},
    )
    # The middleware's message (not the per-file one) proves the streamed total was enforced.
    # (TestClient buffers generator bodies client-side, so ``produced`` can't show the cutoff.)
    assert res.status_code == 413
    assert "Request body exceeds the 2 MB limit" in res.json()["detail"]
    assert not (service._project_root(pid) / "inputs" / "mix.wav").exists()


def test_streamed_json_body_is_cut_off_at_the_limit(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(body_limit, "MAX_NON_MULTIPART_BODY_BYTES", 4096)

    def big_json() -> Iterator[bytes]:
        yield b'{"title": "'
        for _ in range(64):
            yield b"a" * 1024
        yield b'"}'

    res = client.post(
        "/api/projects", content=big_json(), headers={"content-type": "application/json"}
    )
    assert res.status_code == 413
    # The raw-body /prepare endpoint is bounded too.
    pid = _create_project(client)
    res = client.post(
        f"/api/projects/{pid}/prepare",
        content=b"x" * 8192,
        headers={"content-type": "text/plain"},
    )
    assert res.status_code == 413
    # Normal-sized requests are unaffected.
    assert client.get(f"/api/projects/{pid}").status_code == 200


def test_body_limit_413_keeps_cors_headers(client: TestClient, tmp_path: Path) -> None:
    set_settings(Settings(data_dir=tmp_path / "songfilm_data", max_request_mb=1))
    pid = _create_project(client)
    res = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix.wav", b"\0" * (2 * 1024 * 1024), "audio/wav")},
        headers={"Origin": "http://localhost:5173"},
    )
    assert res.status_code == 413
    assert res.headers.get("access-control-allow-origin") == "http://localhost:5173"


# --- Cloud metadata SSRF blocklist bypasses -------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://[::ffff:169.254.169.254]/v1",
        "http://[::ffff:a9fe:a9fe]/v1",
        "http://[2002:a9fe:a9fe::1]/v1",
        "http://metadata.google.internal./v1",
        "http://METADATA.GOOGLE.INTERNAL/v1",
        "http://2852039166/v1",
        "http://0xa9fea9fe/v1",
        "http://169.254.170.2/v2/credentials",
        "http://[fd00:ec2::254]/",
        "http://[fe80::1]:11434",
    ],
)
def test_llm_base_url_metadata_spellings_are_blocked(client: TestClient, url: str) -> None:
    assert client.patch("/api/settings", json={"llm_base_url": url}).status_code == 400
    pid = _create_project(client)
    res = client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "llm_base_url": url})
    assert res.status_code == 400
    res = client.post("/api/settings/test-llm", json={"provider": "ollama", "base_url": url})
    assert res.status_code == 400


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:11434", "http://localhost:11434", "http://0.0.0.0:11434"]
)
def test_llm_base_url_local_servers_still_allowed(client: TestClient, url: str) -> None:
    res = client.patch("/api/settings", json={"llm_base_url": url})
    assert res.status_code == 200, res.text


def test_llm_base_url_dns_name_resolving_to_metadata_is_blocked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "rebind.example.test":
            if kwargs.get("flags", 0) & socket.AI_NUMERICHOST:
                raise socket.gaierror(socket.EAI_NONAME, "not numeric")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))]
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    res = client.patch("/api/settings", json={"llm_base_url": "http://rebind.example.test/v1"})
    assert res.status_code == 400


def test_allowlisted_comfy_host_resolving_to_metadata_is_blocked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "gpu.lab.internal":
            if kwargs.get("flags", 0) & socket.AI_NUMERICHOST:
                raise socket.gaierror(socket.EAI_NONAME, "not numeric")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))]
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    assert (
        client.patch("/api/settings", json={"allowed_comfy_hosts": [".lab.internal"]}).status_code
        == 200
    )
    res = client.patch("/api/settings", json={"comfy_url": "http://gpu.lab.internal:8188"})
    assert res.status_code == 400
    assert "metadata" in res.json()["detail"]


def test_allowed_hosts_reject_metadata_aliases(client: TestClient) -> None:
    for host in ("metadata", "instance-data", "fd00:ec2::254", "metadata.google.internal."):
        res = client.patch("/api/settings", json={"allowed_comfy_hosts": [host]})
        assert res.status_code == 400, host
    assert not studio_settings.is_metadata_host("comfy.lab.internal")


# --- Project title validation ---------------------------------------------------------------


@pytest.mark.parametrize("title", ["a\u0000b", "bell\u0007", "‮‮", "x⁦y", "x\x7f"])
def test_project_title_rejects_control_and_bidi_chars(client: TestClient, title: str) -> None:
    res = client.post("/api/projects", json={"title": title, "demo_mode": True})
    assert res.status_code == 422


def test_project_title_allows_unicode(client: TestClient) -> None:
    res = client.post("/api/projects", json={"title": "Été 🎵 שלום", "demo_mode": True})
    assert res.status_code == 201


# --- Autopilot pause / restart race ---------------------------------------------------------


def test_paused_autopilot_worker_cannot_clobber_or_overlap_a_new_run(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _create_project(client, "Autopilot Race")
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200

    entered = threading.Event()
    release = threading.Event()
    real_generate_stills = service.generate_project_stills

    def slow_generate_stills(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(30), "test never released the stills step"
        return real_generate_stills(*args, **kwargs)

    monkeypatch.setattr(service, "generate_project_stills", slow_generate_stills)

    started = client.post(f"/api/projects/{pid}/autopilot", json={"draft": True})
    assert started.status_code == 202, started.text
    assert entered.wait(120)

    paused = client.post(f"/api/projects/{pid}/autopilot/pause")
    assert paused.json()["autopilot"]["status"] == "paused"

    # The worker is still inside the stills step: a restart or delete must wait for it.
    restart = client.post(f"/api/projects/{pid}/autopilot", json={"draft": True})
    assert restart.status_code == 409
    assert "still finishing" in restart.json()["detail"]
    assert client.delete(f"/api/projects/{pid}").status_code == 409

    release.set()
    deadline = time.monotonic() + 120
    while service._autopilot_worker_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not service._autopilot_worker_alive(pid)

    # The step that finished after the pause never flipped the status back to "running".
    ap = client.get(f"/api/projects/{pid}").json()["autopilot"]
    assert ap["status"] == "paused"

    monkeypatch.setattr(service, "generate_project_stills", real_generate_stills)
    resumed = client.post(f"/api/projects/{pid}/autopilot", json={"draft": True})
    assert resumed.status_code == 202, resumed.text
    deadline = time.monotonic() + 120
    status_value = ""
    while time.monotonic() < deadline:
        status_value = client.get(f"/api/projects/{pid}").json()["autopilot"]["status"]
        if status_value in ("completed", "failed", "paused"):
            break
        time.sleep(0.1)
    assert status_value == "completed"
    while service._autopilot_worker_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert client.delete(f"/api/projects/{pid}").status_code == 204


# --- Audio Mix API skipped the AuthProvider ---------------------------------------------------


class _RequireTokenAuth:
    def authenticate(self, request: Request) -> RequestContext:
        if request.headers.get("Authorization") != "Bearer ok":
            raise HTTPException(status_code=401, detail="Missing credentials.")
        return RequestContext(tenant_id="tenant_a", user_id="u1")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/mix/capabilities"),
        ("get", "/api/mix/profiles/builtin"),
        ("get", "/api/mix/jobs"),
        ("post", "/api/mix/tracks/sample"),
        ("post", "/api/mix/jobs/job_x/send-to-video"),
        ("delete", "/api/mix/tracks/trk_x"),
    ],
)
def test_mix_routes_require_the_auth_provider(tmp_path: Path, method: str, path: str) -> None:
    app = create_app(
        settings=Settings(data_dir=tmp_path / "data"),
        extensions=SongFilmExtensions(auth_provider=_RequireTokenAuth()),
    )
    try:
        with TestClient(app) as tc:
            assert getattr(tc, method)(path).status_code == 401
            authed = getattr(tc, method)(path, headers={"Authorization": "Bearer ok"})
            assert authed.status_code != 401
    finally:
        set_extensions(None)
        set_settings(None)


# --- Static SPA route crashed on NUL / overlong paths ---------------------------------------


def test_spa_route_handles_nul_and_overlong_paths(tmp_path: Path) -> None:
    static = tmp_path / "dist"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>spa</title>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    app = create_app(settings=Settings(data_dir=tmp_path / "data", static_dir=static))
    try:
        with TestClient(app, raise_server_exceptions=False) as tc:
            for path in ("/%00", "/a%00b/c", "/" + "x" * 5000, "/..%2Fsecret.txt"):
                res = tc.get(path)
                assert res.status_code == 200, path
                assert "<title>spa</title>" in res.text
            assert tc.get("/api/nope").status_code == 404
    finally:
        set_extensions(None)
        set_settings(None)


# --- Branch review: shared exclusions rules and ffmpeg-missing contract ---------------------


@pytest.mark.parametrize(
    ("form_value", "fragment"),
    [
        ('["ok", "' + "x" * 201 + '"]', "at most 200 characters"),
        ('["a\\u0000b"]', "NUL"),
        ("[1, 2]", "must contain strings"),
        ("[not json", "Invalid JSON array"),
    ],
)
def test_multipart_exclusions_share_json_schema_rules(
    client: TestClient, form_value: str, fragment: str
) -> None:
    pid = _create_project(client)
    res = client.post(f"/api/projects/{pid}/inputs", data={"exclusions": form_value})
    assert res.status_code == 422
    assert fragment in res.json()["detail"]


def test_multipart_exclusions_item_cap_matches_json(client: TestClient) -> None:
    from songfilm_api.schemas import MAX_LIST_ITEMS

    pid = _create_project(client)
    too_many = ", ".join(f"item{i}" for i in range(MAX_LIST_ITEMS + 1))
    res = client.post(f"/api/projects/{pid}/inputs", data={"exclusions": too_many})
    assert res.status_code == 422
    json_res = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"exclusions": [f"item{i}" for i in range(MAX_LIST_ITEMS + 1)]},
    )
    assert json_res.status_code == 422
    ok = client.post(f"/api/projects/{pid}/inputs", data={"exclusions": "modern cars, logos"})
    assert ok.status_code == 200
    assert ok.json()["exclusions"] == ["modern cars", "logos"]


@pytest.mark.parametrize("module_name", ["shorts", "audio_polish"])
def test_missing_ffmpeg_is_503(monkeypatch: pytest.MonkeyPatch, module_name: str) -> None:
    import importlib
    import subprocess

    module = importlib.import_module(f"songfilm_api.{module_name}")

    def no_ffmpeg(*_args: Any, **_kwargs: Any) -> Any:
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr(subprocess, "run", no_ffmpeg)
    with pytest.raises(HTTPException) as excinfo:
        module._run_ffmpeg(["-version"])
    assert excinfo.value.status_code == 503


# --- PR #23 QA audit regression tests -------------------------------------------------------


def _setup_polished_mix(client: TestClient) -> tuple[str, Path, bytes]:
    pid = _create_project(client)
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    root = service._project_root(pid)
    mix = root / "inputs" / "mix.wav"
    original_bytes = mix.read_bytes()
    (root / "inputs" / ".mix_original.wav").write_bytes(original_bytes)
    (root / "inputs" / ".polish_meta.json").write_text(
        json.dumps(
            {
                "preset": "streaming",
                "original_lufs": -18.5,
                "polished_lufs": -14.0,
                "polished_at": "2026-11-26T12:00:00.000001+00:00",
            }
        ),
        encoding="utf-8",
    )
    return pid, root, original_bytes


def test_polish_original_concurrent_revert_never_500s_and_supports_ranges(
    client: TestClient,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    pid, root, original_bytes = _setup_polished_mix(client)

    # Verify headers, Range 206, and unsatisfiable Range 416.
    ok = client.get(f"/api/projects/{pid}/inputs/polish/original")
    assert ok.status_code == 200
    assert ok.content == original_bytes
    assert ok.headers.get("x-content-type-options") == "nosniff"
    assert ok.headers.get("cache-control") == "no-cache"
    assert ok.headers.get("accept-ranges") == "bytes"

    partial = client.get(
        f"/api/projects/{pid}/inputs/polish/original", headers={"Range": "bytes=0-15"}
    )
    assert partial.status_code == 206
    assert partial.content == original_bytes[:16]
    assert partial.headers.get("content-range") == f"bytes 0-15/{len(original_bytes)}"

    oob = client.get(
        f"/api/projects/{pid}/inputs/polish/original",
        headers={"Range": f"bytes={len(original_bytes) + 10}-"},
    )
    assert oob.status_code == 416

    # Concurrency race: 8 rounds of 6 concurrent GETs racing against 1 POST /revert.
    statuses: list[int] = []
    for _ in range(8):
        (root / "inputs" / ".mix_original.wav").write_bytes(original_bytes)
        (root / "inputs" / ".polish_meta.json").write_text(
            json.dumps({"preset": "streaming", "polished_at": "2026-11-26T12:00:00+00:00"}),
            encoding="utf-8",
        )
        with ThreadPoolExecutor(max_workers=7) as pool:
            get_futs = [
                pool.submit(client.get, f"/api/projects/{pid}/inputs/polish/original")
                for _ in range(6)
            ]
            rev_fut = pool.submit(client.post, f"/api/projects/{pid}/inputs/polish/revert")
            rev_res = rev_fut.result()
            assert rev_res.status_code == 200
            for fut in get_futs:
                resp = fut.result()
                statuses.append(resp.status_code)
                if resp.status_code == 200:
                    assert resp.content == original_bytes
                    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert all(code in (200, 404) for code in statuses), statuses


def test_polish_original_uses_workspace_provider_while_files_blocks_dotfile(
    client: TestClient,
) -> None:
    from fastapi import Response
    from fastapi.responses import RedirectResponse

    from songfilm_api.extensions import LocalWorkspaceProvider, get_extensions

    pid, _root, _orig = _setup_polished_mix(client)
    calls: list[tuple[str, str]] = []

    class _SpyWorkspaceProvider(LocalWorkspaceProvider):
        def build_file_response(
            self, project_id: str, relative_path: str, ctx: RequestContext
        ) -> Response:
            calls.append((project_id, relative_path))
            return RedirectResponse(
                url=f"https://cdn.example.test/{project_id}/{relative_path}",
                status_code=307,
            )

    prev = get_extensions()
    set_extensions(SongFilmExtensions(workspace_provider=_SpyWorkspaceProvider()))
    try:
        # Generic /files endpoint still refuses the dotfile BEFORE WorkspaceProvider runs.
        blocked = client.get(f"/api/projects/{pid}/files/inputs/.mix_original.wav")
        assert blocked.status_code == 403
        assert calls == []

        # Dedicated polish/original route delegates through WorkspaceProvider.build_file_response.
        served = client.get(f"/api/projects/{pid}/inputs/polish/original", follow_redirects=False)
        assert served.status_code == 307
        assert served.headers.get("x-content-type-options") == "nosniff"
        assert served.headers.get("cache-control") == "no-cache"
        assert calls == [(pid, "inputs/.mix_original.wav")]
    finally:
        set_extensions(prev)


def test_live_progress_does_not_overcount_shot_retries_but_still_counts_references(
    client: TestClient,
) -> None:
    from mvdirector.comfy.client import ComfyProgress

    pid = _create_project(client)
    with service._track_live_progress(
        pid, operation="stills", label="Generating stills", total_items=3
    ):
        for attempt in (1, 2, 3):
            service._update_comfy_progress(
                pid, ComfyProgress(prompt_id=f"p{attempt}", state="running", percent=50.0)
            )
            service._update_comfy_progress(
                pid, ComfyProgress(prompt_id=f"p{attempt}", state="done", percent=100.0)
            )
            snap = service.get_project_progress(pid)
            assert snap.completed_items == 0, f"retry attempt {attempt} over-counted"
            assert snap.overall_percent is None or snap.overall_percent <= 35.0
        service._update_live_progress_from_event(
            pid, {"kind": "asset_passed", "shot_id": "s01", "attempt": 3}
        )
        passed = service.get_project_progress(pid)
        assert passed.completed_items == 1
        assert passed.overall_percent is not None and passed.overall_percent >= 33.0

    # Reference sheets have no per-shot run events and still count ComfyUI done transitions.
    with service._track_live_progress(
        pid, operation="references", label="Generating reference sheets", total_items=2
    ):
        service._update_comfy_progress(
            pid, ComfyProgress(prompt_id="r1", state="running", percent=50.0)
        )
        service._update_comfy_progress(
            pid, ComfyProgress(prompt_id="r1", state="done", percent=100.0)
        )
        assert service.get_project_progress(pid).completed_items == 1

    # final_render stops counting ComfyUI done as soon as a run event arrives.
    with service._track_live_progress(
        pid, operation="final_render", label="Rendering master", total_items=2
    ):
        service._update_live_progress_from_event(
            pid, {"kind": "attempt_started", "shot_id": "s01", "attempt": 1}
        )
        service._update_comfy_progress(
            pid, ComfyProgress(prompt_id="f1", state="running", percent=50.0)
        )
        service._update_comfy_progress(
            pid, ComfyProgress(prompt_id="f1", state="done", percent=100.0)
        )
        assert service.get_project_progress(pid).completed_items == 0


def test_live_progress_resets_percent_and_done_state_when_same_shot_retries(
    client: TestClient,
) -> None:
    """Advancing attempt on the same shot must clear stale 100%/done state from the prior take."""
    from mvdirector.comfy.client import ComfyProgress

    pid = _create_project(client)
    with service._track_live_progress(
        pid, operation="videos", label="Regenerating clip", total_items=1
    ):
        service._update_live_progress_from_event(
            pid, {"kind": "attempt_started", "shot_id": "s018", "attempt": 2}
        )
        service._update_comfy_progress(
            pid,
            ComfyProgress(
                prompt_id="p2",
                state="done",
                step=20,
                total_steps=20,
                percent=100.0,
            ),
        )
        take2 = service.get_project_progress(pid)
        assert take2.attempt == 2
        assert take2.percent == 100.0
        assert take2.comfy_state == "done"

        # Take 3 begins on the SAME shot_id: percent/steps/done state MUST reset immediately.
        service._update_live_progress_from_event(
            pid, {"kind": "attempt_started", "shot_id": "s018", "attempt": 3}
        )
        take3 = service.get_project_progress(pid)
        assert take3.shot_id == "s018"
        assert take3.attempt == 3
        assert take3.percent == 0.0
        assert take3.step is None
        assert take3.total_steps is None
        assert take3.comfy_state == "running"
        assert take3.overall_percent == 0.0

        # The shot then finishes keeping the EARLIER take 2: that terminal event must not be
        # read as a new attempt (no reset to 0%/running, no attempt rewind).
        service._update_comfy_progress(
            pid,
            ComfyProgress(prompt_id="p3", state="done", step=20, total_steps=20, percent=100.0),
        )
        service._update_live_progress_from_event(
            pid, {"kind": "asset_exhausted", "shot_id": "s018", "attempt": 2}
        )
        finished = service.get_project_progress(pid)
        assert finished.attempt == 3
        assert finished.comfy_state == "done"
        assert finished.completed_items == 1


def test_analysis_fingerprint_skips_external_symlinks(client: TestClient, tmp_path: Path) -> None:
    pid = _create_project(client)
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    project = service.open_project(pid)
    outside = tmp_path / "external_secret.txt"
    outside.write_text("v1", encoding="utf-8")
    link = project.root / "inputs" / "linked.txt"
    link.symlink_to(outside)

    fp1 = service._analysis_fingerprint(project)
    outside.write_text("v2-mutated-outside-root", encoding="utf-8")
    fp2 = service._analysis_fingerprint(project)
    assert fp1 == fp2


def test_workflow_class_types_and_polish_status_reject_symlinks_and_escapes(
    client: TestClient, tmp_path: Path
) -> None:
    from songfilm_api import audio_polish

    pid = _create_project(client)
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    project = service.open_project(pid)
    root = project.root

    # 1. _workflow_class_types refuses external workflows_dir and symlinked bindings/graphs.
    ext_wf = tmp_path / "ext_wf"
    ext_wf.mkdir()
    (ext_wf / "evil.api.json").write_text(
        json.dumps({"1": {"class_type": "LTXVTest", "inputs": {}}}), encoding="utf-8"
    )
    (ext_wf / "evil.bindings.json").write_text(
        json.dumps({"workflow": "evil.api.json"}), encoding="utf-8"
    )
    cfg = project.config.model_copy(deep=True)
    cfg.comfy.workflows_dir = str(ext_wf)
    cfg.comfy.workflows["i2v"] = "evil.bindings.json"
    assert service._workflow_class_types(root, cfg, "i2v") == set()

    # Symlinked bindings file inside project workflows/ is also rejected.
    wf_dir = root / "workflows"
    wf_dir.mkdir(exist_ok=True)
    (wf_dir / "sym.bindings.json").symlink_to(ext_wf / "evil.bindings.json")
    cfg2 = project.config.model_copy(deep=True)
    cfg2.comfy.workflows_dir = "workflows"
    cfg2.comfy.workflows["i2v"] = "sym.bindings.json"
    assert service._workflow_class_types(root, cfg2, "i2v") == set()

    # 2. audio_polish.read_polish_status refuses symlinked .polish_meta.json and .mix_original.wav.
    ext_meta = tmp_path / "outside_meta.json"
    ext_meta.write_text(
        json.dumps({"preset": "punchy", "original_lufs": -19.0, "polished_lufs": -11.0}),
        encoding="utf-8",
    )
    ext_wav = tmp_path / "outside.wav"
    ext_wav.write_bytes(b"RIFF0000WAVE")

    backup = root / "inputs" / ".mix_original.wav"
    meta = root / "inputs" / ".polish_meta.json"
    backup.write_bytes(b"RIFF0000WAVE")
    meta.symlink_to(ext_meta)
    assert audio_polish.read_polish_status(project)["polished"] is False
    assert audio_polish.read_polish_status(project)["preset"] is None

    meta.unlink()
    backup.unlink()
    backup.symlink_to(ext_wav)
    meta.write_text(json.dumps({"preset": "streaming"}), encoding="utf-8")
    assert audio_polish.read_polish_status(project)["polished"] is False


def test_fresh_candidate_seeds_stays_within_signed_32bit_bounds(client: TestClient) -> None:
    pid = _create_project(client)
    project = service.open_project(pid)
    max_allowed = (2**31) - service._CANDIDATE_REROLL_STRIDE
    for initial in (0, 42, 2_000_000_000, (2**31) - 1):
        project.config.seed = initial
        for _ in range(50):
            with service._fresh_candidate_seeds(project):
                rerolled = project.config.seed
                assert 0 <= rerolled < max_allowed
                assert rerolled != initial
            assert project.config.seed == initial


def test_chat_with_co_director_tolerates_unset_env_placeholders(client: TestClient) -> None:
    import yaml

    pid = _create_project(client)
    cfg_path = service._project_root(pid) / "project.yaml"
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw.setdefault("comfy", {})["headers"] = {"Authorization": "Bearer ${MVD_UNSET_SECRET_999}"}
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    assert client.get(f"/api/projects/{pid}").status_code == 200
    chat = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "How do I tighten framing on shot s001?"},
    )
    assert chat.status_code == 200, chat.text


def test_polish_inputs_status_exposes_mix_path_and_stable_polished_at(
    client: TestClient,
) -> None:
    pid, _root, _orig = _setup_polished_mix(client)
    detail1 = client.get(f"/api/projects/{pid}").json()
    assert detail1["inputs"]["mix_path"] == "inputs/mix.wav"
    assert detail1["inputs"]["audio_polished_at"] == "2026-11-26T12:00:00.000001+00:00"

    # Unrelated text input save bumps updated_at but leaves audio_polished_at untouched.
    saved = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={"lyrics": "Updated lyrics", "music_style": "Indie", "director_guidance": "Warm"},
    )
    assert saved.status_code == 200
    assert saved.json()["inputs"]["audio_polished_at"] == detail1["inputs"]["audio_polished_at"]


def test_ensure_isolated_vocals_skips_symlink_marker_and_catches_runtime_error(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvdirector.models import VideoStyle

    pid = _create_project(client)
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    project = service.open_project(pid)
    marker = project.root / "inputs" / ".vocals_from_mix"

    # Symlinked marker is ignored even when demucs is present.
    ext_marker = tmp_path / "ext_marker"
    ext_marker.write_text("1", encoding="utf-8")
    marker.unlink(missing_ok=True)
    marker.symlink_to(ext_marker)

    called = {"count": 0}

    class _ExplodingSeparator:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def separate(self, *_args: Any, **_kwargs: Any) -> None:
            called["count"] += 1
            raise RuntimeError("CUDA OOM")

    monkeypatch.setattr(service.importlib_util, "find_spec", lambda name: object())
    monkeypatch.setattr(service.mvd_stems, "DemucsSeparator", _ExplodingSeparator)

    assert (
        service._ensure_isolated_vocals_for_lipsync(
            project, demo_mode=False, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is False
    )
    assert called["count"] == 0

    # Real marker + RuntimeError falls back cleanly instead of crashing planning.
    marker.unlink()
    marker.write_text("1", encoding="utf-8")
    assert (
        service._ensure_isolated_vocals_for_lipsync(
            project, demo_mode=False, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is False
    )
    assert called["count"] == 1
    assert marker.is_file()


def test_environment_probe_does_not_forward_comfy_auth_to_different_origin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stored ComfyUI auth headers must only be sent to the configured ComfyUI origin."""
    r = client.patch(
        "/api/settings",
        json={
            "comfy_url": "http://127.0.0.1:8188",
            "comfy_auth_type": "bearer",
            "comfy_token": "secret-comfy-token",
        },
    )
    assert r.status_code == 200

    captured_headers: list[dict[str, str] | None] = []
    real_inspect = service.mvd_api.inspect_environment

    def _spy_inspect(*, comfy_url=None, comfy_headers=None, ollama_url=None):  # type: ignore[no-untyped-def]
        captured_headers.append(comfy_headers)
        return real_inspect(comfy_url=None, comfy_headers=None, ollama_url=None)

    monkeypatch.setattr(service.mvd_api, "inspect_environment", _spy_inspect)

    # Probing a DIFFERENT port/origin must NOT forward the stored Bearer token.
    assert client.get("/api/environment?comfy_url=http://127.0.0.1:9999").status_code == 200
    assert captured_headers[-1] is None

    # Probing the SAME stored origin (or omitting comfy_url) DOES forward the stored token.
    assert client.get("/api/environment?comfy_url=http://127.0.0.1:8188").status_code == 200
    assert captured_headers[-1] == {"Authorization": "Bearer secret-comfy-token"}
    assert client.get("/api/environment").status_code == 200
    assert captured_headers[-1] == {"Authorization": "Bearer secret-comfy-token"}


def test_test_llm_does_not_forward_stored_key_to_different_origin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/settings/test-llm must not send stored MVD_LLM_KEY to an overridden base_url."""
    from types import SimpleNamespace

    r = client.patch(
        "/api/settings",
        json={
            "llm_provider": "openai_compatible",
            "llm_base_url": "http://127.0.0.1:9999/v1",
            "llm_model": "my-model",
            "openai_compatible_api_key": "secret-llm-key",
        },
    )
    assert r.status_code == 200

    captured: list[tuple[str | None, str | None]] = []

    def _spy_verify(cfg, *, check_vision=False, environ=None):  # type: ignore[no-untyped-def]
        captured.append((cfg.api_key_env, (environ or {}).get("MVD_LLM_KEY")))
        return SimpleNamespace(
            json_ok=True,
            json_detail="ok",
            json_error_kind="",
            json_seconds=0.01,
            vision="skipped",
            vision_detail="",
            vision_error_kind="",
            vision_seconds=0.0,
        )

    monkeypatch.setattr(service.mvd_api, "verify_llm_config", _spy_verify)

    # Different origin without explicit api_key -> stored MVD_LLM_KEY must be stripped.
    res_other = client.post(
        "/api/settings/test-llm",
        json={
            "provider": "openai_compatible",
            "model": "other",
            "base_url": "http://127.0.0.1:8888/v1",
            "check_vision": False,
        },
    )
    assert res_other.status_code == 200
    assert captured[-1] == (None, None)

    # Same stored origin -> stored MVD_LLM_KEY is forwarded.
    res_same = client.post(
        "/api/settings/test-llm",
        json={
            "provider": "openai_compatible",
            "model": "my-model",
            "base_url": "http://127.0.0.1:9999/v1",
            "check_vision": False,
        },
    )
    assert res_same.status_code == 200
    assert captured[-1] == ("MVD_LLM_KEY", "secret-llm-key")


def test_llm_base_url_rejects_env_placeholders_and_pull_ollama_rejects_control_chars(
    client: TestClient,
) -> None:
    res_env = client.patch("/api/settings", json={"llm_base_url": "http://${HOME}:8188"})
    assert res_env.status_code == 400

    for bad_model in ("gemma3:12b\r\nX-Injected: 1", "gemma3\x00:12b", "gemma3\u202e:12b"):
        res_pull = client.post(
            "/api/settings/pull-ollama-model",
            json={"model": bad_model},
        )
        assert res_pull.status_code == 400


def test_mix_sanitize_upload_filename_rejects_control_and_bidi_chars() -> None:
    from fastapi import HTTPException

    from songfilm_api.mix_service import _sanitize_upload_filename

    for bad_name in ("evil\r\nX-Hdr: 1.wav", "bad\x00name.wav", "bad\u202ename.wav"):
        with pytest.raises(HTTPException) as exc_info:
            _sanitize_upload_filename(bad_name)
        assert exc_info.value.status_code == 422


def test_auto_optimize_and_runtime_credentials_gate_secrets_by_origin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stored ComfyUI headers, comfy_org_api_key, and MVD_LLM_KEY must not leak across origins."""
    r = client.patch(
        "/api/settings",
        json={
            "comfy_url": "http://127.0.0.1:8188",
            "comfy_auth_type": "bearer",
            "comfy_token": "secret-comfy-token",
            "comfy_org_api_key": "secret-org-key",
            "llm_provider": "openai_compatible",
            "llm_base_url": "http://127.0.0.1:11434/v1",
            "openai_compatible_api_key": "secret-llm-key",
        },
    )
    assert r.status_code == 200

    proj = client.post("/api/projects", json={"title": "Origin Gate Test", "demo_mode": False})
    assert proj.status_code in (200, 201)
    pid = proj.json()["id"]

    # 1. auto-optimize with an overridden comfy_url must not leak stored ComfyUI headers.
    captured_headers: list[dict[str, str] | None] = []

    def _spy_probe(url: str, *, headers=None, timeout: float = 3.0):  # type: ignore[no-untyped-def]
        captured_headers.append(headers)
        return None

    monkeypatch.setattr(service.mvd_setup, "probe_comfy", _spy_probe)
    assert (
        client.post(
            f"/api/projects/{pid}/auto-optimize",
            json={"comfy_url": "http://127.0.0.1:9999", "apply": False},
        ).status_code
        == 200
    )
    assert captured_headers[-1] is None

    assert (
        client.post(
            f"/api/projects/{pid}/auto-optimize",
            json={"comfy_url": "http://127.0.0.1:8188", "apply": False},
        ).status_code
        == 200
    )
    assert captured_headers[-1] == {"Authorization": "Bearer secret-comfy-token"}

    # 2. _apply_studio_runtime_credentials must not attach comfy_org_api_key or MVD_LLM_KEY
    #    when the project points at a different origin.
    project_obj = service.open_project(pid)
    project_obj.config.comfy.base_url = "http://127.0.0.1:9999"
    project_obj.config.comfy.api_key_comfy_org = None
    project_obj.config.llm.provider = "openai_compatible"
    project_obj.config.llm.base_url = "http://127.0.0.1:7777/v1"
    project_obj.config.llm.api_key_env = None
    with service._apply_studio_runtime_credentials(project_obj, demo_mode=False) as scoped:
        assert scoped.config.comfy.headers == {}
        assert scoped.config.comfy.api_key_comfy_org is None
        assert scoped.config.llm.api_key_env is None

    # Same origin DOES receive all three credentials.
    project_obj.config.comfy.base_url = "http://127.0.0.1:8188"
    project_obj.config.llm.base_url = "http://127.0.0.1:11434/v1"
    with service._apply_studio_runtime_credentials(project_obj, demo_mode=False) as scoped:
        assert scoped.config.comfy.headers == {"Authorization": "Bearer secret-comfy-token"}
        assert scoped.config.comfy.api_key_comfy_org == "secret-org-key"
        assert scoped.config.llm.api_key_env == "MVD_LLM_KEY"


def test_sanitize_log_value_strips_line_breaks_and_control_chars(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log sanitization prevents CRLF / ANSI / Unicode line-separator log injection."""
    assert service._sanitize_log_value("proj_123") == "proj_123"
    assert (
        service._sanitize_log_value("proj_1\r\nFAKE ERROR\x1b[31m\x00\u2028\u2029tail")
        == "proj_1FAKE ERROR[31mtail"
    )

    class _BoomPublisher:
        def publish_project_event(
            self, project_id: str, event_type: str, payload: object, ctx: object
        ) -> None:
            raise RuntimeError("boom")

    class _StubExtensions:
        event_publisher = _BoomPublisher()

    monkeypatch.setattr(service, "get_extensions", lambda: _StubExtensions())
    with caplog.at_level("WARNING", logger=service.logger.name):
        service._publish_project_event(
            "proj\r\ninjected", "stage\nchanged", {}, service.RequestContext()
        )

    assert caplog.records
    message = caplog.records[-1].getMessage()
    assert "\n" not in message
    assert "\r" not in message
    assert "projinjected" in message
    assert "stagechanged" in message


def test_parallel_single_shot_progress_isolates_shots_stragglers_and_non_lifo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent single-shot redos route RunEvents strictly to their own stack entry,
    suppress background hook emissions, survive non-LIFO exit, ignore straggler events
    for popped shots, and ignore shot-less lifecycle events while a sibling restarts.
    """
    pid = "proj_parallel_progress_isolation"
    emitted: list[dict[str, object] | None] = []

    class _CaptureHook:
        def on_live_progress(self, project_id: str, snapshot: dict[str, object] | None) -> None:
            if project_id == pid:
                emitted.append(snapshot)

    class _StubExtensions:
        execution_hook = _CaptureHook()

    monkeypatch.setattr(service, "get_extensions", lambda: _StubExtensions())

    cm_s008 = service._track_live_progress(
        pid, operation="review_video", label="Regenerating video clip s008", shot_id="s008"
    )
    cm_s006 = service._track_live_progress(
        pid, operation="review_video", label="Regenerating video clip s006", shot_id="s006"
    )
    cm_s008.__enter__()
    try:
        service._update_live_progress_from_event(
            pid, {"kind": "attempt_started", "shot_id": "s008", "attempt": 4}
        )
        cm_s006.__enter__()
        try:
            service._update_live_progress_from_event(
                pid, {"kind": "attempt_started", "shot_id": "s006", "attempt": 4}
            )
            emits_before_bg = len(emitted)
            # s008 updates and restarts in the background while s006 is stack top -> NO emit.
            service._update_live_progress_from_event(
                pid, {"kind": "attempt_started", "shot_id": "s008", "attempt": 5}
            )
            service._update_live_progress_from_event(
                pid, {"kind": "asset_restarted", "shot_id": "s008", "attempt": 5}
            )
            assert len(emitted) == emits_before_bg
            assert service._LIVE_PROGRESS[pid]["shot_id"] == "s006"
            assert service._LIVE_PROGRESS[pid]["attempt"] == 4
            assert service._LIVE_PROGRESS[pid]["comfy_state"] != "restarting"

            # s006 restarts; shot-less run_finished from another runner must NOT flip it.
            service._update_live_progress_from_event(
                pid, {"kind": "asset_restarted", "shot_id": "s006", "attempt": 4}
            )
            assert service._LIVE_PROGRESS[pid]["comfy_state"] == "restarting"
            emits_before_lifecycle = len(emitted)
            service._update_live_progress_from_event(pid, {"kind": "run_finished", "shot_id": None})
            assert len(emitted) == emits_before_lifecycle
            assert service._LIVE_PROGRESS[pid]["comfy_state"] == "restarting"

            service._update_live_progress_from_event(
                pid, {"kind": "asset_passed", "shot_id": "s006", "attempt": 4}
            )
        finally:
            cm_s006.__exit__(None, None, None)

        # Once s006 pops, s008 immediately surfaces its preserved attempt 5 + restarting state
        # with completed_items still 0 (not polluted by s006's asset_passed).
        assert service._LIVE_PROGRESS[pid]["shot_id"] == "s008"
        assert service._LIVE_PROGRESS[pid]["label"] == "Regenerating video clip s008"
        assert service._LIVE_PROGRESS[pid]["attempt"] == 5
        assert service._LIVE_PROGRESS[pid]["comfy_state"] == "restarting"
        assert service._LIVE_PROGRESS[pid]["completed_items"] == 0
        assert emitted[-1] is not None
        assert emitted[-1]["shot_id"] == "s008"
        assert emitted[-1]["attempt"] == 5

        # Straggler event for popped s006 must NOT overwrite s008 or emit.
        emits_before_straggler = len(emitted)
        service._update_live_progress_from_event(
            pid, {"kind": "asset_passed", "shot_id": "s006", "attempt": 4}
        )
        assert len(emitted) == emits_before_straggler
        assert service._LIVE_PROGRESS[pid]["shot_id"] == "s008"
        assert service._LIVE_PROGRESS[pid]["completed_items"] == 0

        # Non-LIFO exit: open s009 on top, then pop outer s008 BEFORE inner s009.
        cm_s009 = service._track_live_progress(
            pid, operation="review_video", label="Regenerating video clip s009", shot_id="s009"
        )
        cm_s009.__enter__()
        try:
            service._update_live_progress_from_event(
                pid, {"kind": "attempt_started", "shot_id": "s009", "attempt": 2}
            )
            cm_s008.__exit__(None, None, None)
            assert service._LIVE_PROGRESS[pid]["shot_id"] == "s009"
            assert service._LIVE_PROGRESS[pid]["attempt"] == 2
        finally:
            cm_s009.__exit__(None, None, None)
    except BaseException:
        cm_s008.__exit__(None, None, None)
        raise

    assert pid not in service._LIVE_PROGRESS
    assert pid not in service._LIVE_PROGRESS_STACKS
    assert service._CURRENT_LIVE_PROGRESS_ENTRIES.get() == ()
    assert emitted[-1] is None


def test_parallel_batch_and_comfy_progress_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multi-shot batch progress owns all its shot IDs (no misrouting to a single-shot top or
    lower project-wide entry), and shot-scoped ComfyUI callbacks isolate step/percent/done.
    """
    from mvdirector.comfy.client import ComfyProgress

    pid = "proj_batch_and_comfy_isolation"
    emitted: list[dict[str, object] | None] = []

    class _CaptureHook:
        def on_live_progress(self, project_id: str, snapshot: dict[str, object] | None) -> None:
            if project_id == pid:
                emitted.append(snapshot)

    class _StubExtensions:
        execution_hook = _CaptureHook()

    monkeypatch.setattr(service, "get_extensions", lambda: _StubExtensions())

    # 1. Batch on top of project-wide run: s002 must stay on Batch, never hijacked by Gen.
    with service._track_live_progress(
        pid, operation="videos", label="Generating videos", total_items=5, shot_ids=None
    ):
        with service._track_live_progress(
            pid,
            operation="batch_regenerate_videos",
            label="Regenerating 2 video clip(s)",
            total_items=2,
            shot_id=None,
            shot_ids=["s001", "s002"],
        ):
            service._update_live_progress_from_event(
                pid, {"kind": "asset_passed", "shot_id": "s002", "attempt": 1}
            )
            assert service._LIVE_PROGRESS[pid]["operation"] == "batch_regenerate_videos"
            assert service._LIVE_PROGRESS[pid]["completed_items"] == 1

            # Concurrent single-shot redo s008 on top of Batch: s001 stays on Batch, not s008.
            with service._track_live_progress(
                pid,
                operation="review_video",
                label="Regenerating video clip s008",
                shot_id="s008",
            ):
                service._update_live_progress_from_event(
                    pid, {"kind": "asset_passed", "shot_id": "s001", "attempt": 1}
                )
                assert service._LIVE_PROGRESS[pid]["shot_id"] == "s008"
                assert service._LIVE_PROGRESS[pid]["completed_items"] == 0

                # Shot-scoped ComfyUI progress for s001 must NOT overwrite s008's step/done.
                service._update_comfy_progress(
                    pid,
                    ComfyProgress(
                        prompt_id="p_s008", state="running", step=3, total_steps=20, percent=15.0
                    ),
                    shot_id="s008",
                )
                emits_before_other = len(emitted)
                service._update_comfy_progress(
                    pid,
                    ComfyProgress(
                        prompt_id="p_s001", state="done", step=20, total_steps=20, percent=100.0
                    ),
                    shot_id="s001",
                )
                assert len(emitted) == emits_before_other
                assert service._LIVE_PROGRESS[pid]["comfy_state"] == "running"
                assert service._LIVE_PROGRESS[pid]["step"] == 3
                assert service._LIVE_PROGRESS[pid]["percent"] == 15.0

            # After s008 pops, Batch has both s001 & s002 counted and its ComfyUI state intact.
            assert service._LIVE_PROGRESS[pid]["completed_items"] == 2
            assert service._LIVE_PROGRESS[pid]["comfy_state"] == "done"

        # Project-wide Gen underneath was never polluted by Batch's shots.
        assert service._LIVE_PROGRESS[pid]["operation"] == "videos"
        assert service._LIVE_PROGRESS[pid]["completed_items"] == 0

    assert pid not in service._LIVE_PROGRESS_STACKS


def test_non_shot_aware_comfy_provider_routes_multi_shot_batch_and_ignores_shotless_lifecycle(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-ShotAware providers (like StaticComfyProvider) capture their owning progress entry at
    construction time so multi-shot batches neither clobber concurrent single-shot redos nor sink
    into a lower project-wide entry, post-exit callbacks never resurrect zombie entries, shot-less
    warning/qc_summary events do not flip job_counted/comfy_state, and delete_project clears stacks.
    """
    from contextlib import contextmanager

    from mvdirector.comfy.client import ComfyProgress

    res = client.post("/api/projects", json={"title": "Comfy Routing & Cleanup"})
    assert res.status_code == 201
    pid = res.json()["id"]
    proj = service.open_project(pid)

    class _FakeComfyClient:
        def __init__(self) -> None:
            self.cb: Any = None

        def set_progress_callback(self, cb: Any) -> None:
            self.cb = cb

    class _PlainProvider:
        def __init__(self, fake_client: _FakeComfyClient) -> None:
            self._client = fake_client

        @contextmanager
        def lease(self, _project: Any):
            yield self._client

    batch_client = _FakeComfyClient()
    single_client = _FakeComfyClient()
    providers = [_PlainProvider(batch_client), _PlainProvider(single_client)]

    class _StubResolver:
        def resolve(self, *_args: Any, **_kwargs: Any) -> Any:
            return providers.pop(0)

    real_ext = service.get_extensions()

    class _ProxyExt:
        comfy_provider_resolver = _StubResolver()

        def __getattr__(self, name: str) -> Any:
            return getattr(real_ext, name)

    proxy_ext = _ProxyExt()
    monkeypatch.setattr(service, "get_extensions", lambda: proxy_ext)

    with service._track_live_progress(
        pid,
        operation="references",
        label="Generating reference sheets",
        total_items=2,
        shot_ids=None,
    ):
        # Shot-less warning / qc_summary must NOT flip job_counted=True on references!
        service._update_live_progress_from_event(
            pid, {"kind": "warning", "shot_id": "", "message": "preflight note"}
        )
        service._update_live_progress_from_event(
            pid, {"kind": "qc_summary", "shot_id": "", "message": "qc active"}
        )
        assert service._LIVE_PROGRESS[pid]["job_counted"] is False

        with service._track_live_progress(
            pid,
            operation="batch_regenerate_videos",
            label="Regenerating 2 video clip(s)",
            total_items=2,
            shot_id=None,
            shot_ids=["s001", "s002"],
        ):
            assert service._LIVE_PROGRESS[pid]["job_counted"] is True
            batch_provider = service._comfy_provider(
                pid,
                proj,
                demo_mode=True,
                workload="video",
                shot_ids=["s001", "s002"],
            )
            with batch_provider.lease(proj):
                # While Batch is on top of project-wide References, Batch's non-ShotAware
                # callback updates Batch (not References underneath).
                assert callable(batch_client.cb)
                batch_client.cb(
                    ComfyProgress(
                        prompt_id="p_batch_1", state="running", step=4, total_steps=20, percent=20.0
                    )
                )
                assert service._LIVE_PROGRESS[pid]["operation"] == "batch_regenerate_videos"
                assert service._LIVE_PROGRESS[pid]["step"] == 4

                # Now a concurrent single-shot redo starts on top of Batch.
                with service._track_live_progress(
                    pid,
                    operation="review_video",
                    label="Regenerating video clip s008",
                    shot_id="s008",
                ):
                    single_provider = service._comfy_provider(
                        pid,
                        proj,
                        demo_mode=True,
                        workload="video",
                        shot_ids=["s008"],
                    )
                    with single_provider.lease(proj):
                        assert callable(single_client.cb)
                        single_client.cb(
                            ComfyProgress(
                                prompt_id="p_s008",
                                state="running",
                                step=2,
                                total_steps=10,
                                percent=20.0,
                            )
                        )
                        # Batch fires progress while s008 is on top: s008 must stay untouched!
                        batch_client.cb(
                            ComfyProgress(
                                prompt_id="p_batch_1",
                                state="done",
                                step=20,
                                total_steps=20,
                                percent=100.0,
                            )
                        )
                        assert service._LIVE_PROGRESS[pid]["shot_id"] == "s008"
                        assert service._LIVE_PROGRESS[pid]["step"] == 2
                        assert service._LIVE_PROGRESS[pid]["comfy_state"] == "running"

                # After s008 exits, Batch reflects its own updated state.
                assert service._LIVE_PROGRESS[pid]["comfy_state"] == "done"
                assert service._LIVE_PROGRESS[pid]["step"] == 20
                saved_batch_cb = batch_client.cb

        # Project-wide References underneath was never polluted by Batch's done callback.
        assert service._LIVE_PROGRESS[pid]["operation"] == "references"
        assert service._LIVE_PROGRESS[pid]["completed_items"] == 0
        assert service._LIVE_PROGRESS[pid]["job_counted"] is False

        # Stale callback from already-exited Batch must be ignored (no pollution).
        saved_batch_cb(
            ComfyProgress(prompt_id="p_late", state="done", step=20, total_steps=20, percent=100.0)
        )
        assert service._LIVE_PROGRESS[pid]["completed_items"] == 0

    # After all operations exit, a late callback must NOT create a zombie "comfy" entry.
    saved_batch_cb(
        ComfyProgress(prompt_id="p_zombie", state="running", step=1, total_steps=10, percent=10.0)
    )
    assert pid not in service._LIVE_PROGRESS
    assert pid not in service._LIVE_PROGRESS_STACKS

    # Concurrent project-wide stills underneath references/plates: RunEvents must stay on stills
    # and never flip job_counted or pollute references; straggler RunEvents over references alone
    # must be ignored.
    with service._track_live_progress(
        pid, operation="stills", label="Generating stills", total_items=2, shot_ids=None
    ):
        with service._track_live_progress(
            pid,
            operation="references",
            label="Generating reference sheets",
            total_items=2,
            shot_ids=None,
        ):
            service._update_live_progress_from_event(
                pid, {"kind": "asset_passed", "shot_id": "s001", "attempt": 1}
            )
            assert service._LIVE_PROGRESS[pid]["operation"] == "references"
            assert service._LIVE_PROGRESS[pid]["job_counted"] is False
            assert service._LIVE_PROGRESS[pid]["completed_items"] == 0
        assert service._LIVE_PROGRESS[pid]["operation"] == "stills"
        assert service._LIVE_PROGRESS[pid]["completed_items"] == 1

    with service._track_live_progress(
        pid,
        operation="references",
        label="Generating reference sheets",
        total_items=2,
        shot_ids=None,
    ):
        service._update_live_progress_from_event(
            pid, {"kind": "asset_passed", "shot_id": "s006", "attempt": 1}
        )
        assert service._LIVE_PROGRESS[pid]["job_counted"] is False
        assert service._LIVE_PROGRESS[pid]["completed_items"] == 0

    # Unbound shot-scoped ComfyUI progress still matches explicit _owner_shot_ids on
    # count_comfy_jobs=True operations (draft_grid) without falling back into references.
    with service._track_live_progress(
        pid,
        operation="references",
        label="Generating reference sheets",
        total_items=2,
        shot_ids=None,
    ):
        with service._track_live_progress(
            pid,
            operation="draft_grid",
            label="Generating storyboard contact sheets",
            total_items=1,
            shot_ids=["s001"],
            count_comfy_jobs=True,
        ):
            service._update_comfy_progress(
                pid,
                ComfyProgress(prompt_id="p_grid", state="done", percent=100.0),
                shot_id="s001",
            )
            assert service._LIVE_PROGRESS[pid]["operation"] == "draft_grid"
            assert service._LIVE_PROGRESS[pid]["completed_items"] == 1
        assert service._LIVE_PROGRESS[pid]["operation"] == "references"
        assert service._LIVE_PROGRESS[pid]["completed_items"] == 0

    # Cross-thread teardown marks entry closed so the entering thread never binds a dead entry,
    # and subsequent enter/exit prunes _closed entries cleanly from _CURRENT_LIVE_PROGRESS_ENTRIES.
    import threading

    cross_cm = service._track_live_progress(
        pid, operation="stills", label="Cross-thread stills", total_items=1, shot_id="s001"
    )
    cross_cm.__enter__()
    closer = threading.Thread(target=cross_cm.__exit__, args=(None, None, None))
    closer.start()
    closer.join(timeout=5.0)
    assert service._current_live_progress_entry_for_project(pid) is None
    with service._track_live_progress(
        pid, operation="stills", label="Prune closed entries", total_items=1, shot_id="s002"
    ):
        assert len(service._CURRENT_LIVE_PROGRESS_ENTRIES.get()) == 1
    assert service._CURRENT_LIVE_PROGRESS_ENTRIES.get() == ()

    # delete_project clears _LIVE_PROGRESS_STACKS and marks popped entries _closed.
    stale_entry: dict[str, Any] = {"active": True, "operation": "stills", "_closed": False}
    service._LIVE_PROGRESS_STACKS[pid] = [stale_entry]
    service._LIVE_PROGRESS[pid] = stale_entry
    service.delete_project(pid)
    assert stale_entry["_closed"] is True
    assert pid not in service._LIVE_PROGRESS_STACKS
    assert pid not in service._LIVE_PROGRESS


def test_select_still_attempt_supersedes_video_resets_restarts_and_blocks_active_render(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Picking a different still take supersedes passing prior clips, resets still_restarts,
    uses attempt_budget(shot.start), passes reviewer_reset when supported, leaves kind='video'
    untouched, and rejects with 409 while a lock-free render is active on that shot.
    """
    from mvdirector.models import (
        AssetStatus,
        Attempt,
        AudioSlice,
        Framing,
        Manifest,
        QCReport,
        RetryStrategy,
        Shot,
        ShotType,
    )

    res = client.post("/api/projects", json={"title": "Still Swap Supersede"})
    assert res.status_code == 201
    pid = res.json()["id"]
    proj = service.open_project(pid)

    still1 = proj.root / "assets" / "stills" / "s001_a01.png"
    still2 = proj.root / "assets" / "stills" / "s001_a02.png"
    vid1 = proj.root / "assets" / "videos" / "s001_a01.mp4"
    vid2 = proj.root / "assets" / "videos" / "s001_a02.mp4"
    still1.parent.mkdir(parents=True, exist_ok=True)
    vid1.parent.mkdir(parents=True, exist_ok=True)
    still1.write_bytes(b"png1")
    still2.write_bytes(b"png2")
    vid1.write_bytes(b"mp4_1")
    vid2.write_bytes(b"mp4_2")

    shot = Shot(
        id="s001",
        index=0,
        section="Verse 1",
        start=0.0,
        end=3.0,
        type=ShotType.PERFORMANCE,
        framing=Framing.MEDIUM,
        still_prompt="Performer stands on a quiet street.",
        motion_prompt="Performer nods steadily.",
        audio_slice=AudioSlice(
            path="assets/audio_slices/s001.wav", start=0.0, end=3.0, head_handle=0.0
        ),
        num_frames=73,
        still_restarts=1,
    )
    shot.still.status = AssetStatus.PASSED
    shot.still.selected_attempt = 1
    shot.still.attempts = [
        Attempt(
            number=1,
            strategy=RetryStrategy.INITIAL,
            seed=1,
            prompt="p1",
            path="assets/stills/s001_a01.png",
            qc=QCReport(passed=True, score=0.9),
        ),
        Attempt(
            number=2,
            strategy=RetryStrategy.INITIAL,
            seed=2,
            prompt="p2",
            path="assets/stills/s001_a02.png",
            qc=QCReport(passed=True, score=0.92),
        ),
    ]
    shot.video.status = AssetStatus.PASSED
    shot.video.selected_attempt = 2
    shot.video.attempts = [
        Attempt(
            number=1,
            strategy=RetryStrategy.INITIAL,
            seed=1,
            prompt="v1",
            path="assets/videos/s001_a01.mp4",
            qc=QCReport(passed=True, score=0.88),
        ),
        Attempt(
            number=2,
            strategy=RetryStrategy.INITIAL,
            seed=2,
            prompt="v2",
            path="assets/videos/s001_a02.mp4",
            qc=QCReport(passed=True, score=0.95),
        ),
    ]
    manifest = Manifest(title="Still Swap Supersede", duration=30.0, fps=24, shots=[shot])
    proj.save_manifest(manifest)

    # 1. Active lock-free render on s001 (from another thread/worker) must reject take switch (409).
    import threading

    with service._claim_render_targets(pid, ["s001"]):
        conflict_errors: list[Exception] = []

        def _try_concurrent_switch() -> None:
            try:
                service.choose_project_take(pid, "s001", kind="still", attempt=2)
            except Exception as exc:  # noqa: BLE001 - captured for assertion
                conflict_errors.append(exc)

        t = threading.Thread(target=_try_concurrent_switch)
        t.start()
        t.join(timeout=5.0)
        assert len(conflict_errors) == 1
        assert isinstance(conflict_errors[0], service.HTTPException)
        assert conflict_errors[0].status_code == 409

    # 2. Negative boundary: switching video take does NOT supersede video or clear still_restarts.
    service.choose_project_take(pid, "s001", kind="video", attempt=1)
    after_vid = proj.load_manifest().shot("s001")
    assert after_vid.video.selected_attempt == 1
    assert after_vid.video.superseded_through == 0
    assert after_vid.still_restarts == 1

    # 3. Spy on AssetState.reset to verify reviewer_reset=True is forwarded when supported.
    orig_reset = type(after_vid.video).reset
    seen_kwargs: list[dict[str, object]] = []

    def _spy_reset(
        self,
        extra_attempts: int,
        note: str | None = None,
        *,
        supersede: bool = False,
        keep_override: bool = False,
        reviewer_reset: bool = False,
    ) -> None:
        seen_kwargs.append(
            {
                "extra_attempts": extra_attempts,
                "supersede": supersede,
                "reviewer_reset": reviewer_reset,
            }
        )
        call_kwargs: dict[str, object] = {"supersede": supersede}
        if service._mvd_target_accepts(orig_reset, "keep_override"):
            call_kwargs["keep_override"] = keep_override
        if service._mvd_target_accepts(orig_reset, "reviewer_reset"):
            call_kwargs["reviewer_reset"] = reviewer_reset
        orig_reset(self, extra_attempts, note, **call_kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(type(after_vid.video), "reset", _spy_reset)

    detail = service.choose_project_take(pid, "s001", kind="still", attempt=2)
    reloaded = proj.load_manifest().shot("s001")
    assert reloaded.still.selected_attempt == 2
    assert reloaded.still_restarts == 0
    assert reloaded.video.status is AssetStatus.PENDING
    assert reloaded.video.selected_attempt is None
    assert reloaded.video.superseded_through == 2
    assert reloaded.video.active_attempt() is None
    assert reloaded.video.best_attempt() is None
    # Video resets use the video-specific budget when installed mvdirector supports it.
    expected_budget = service._video_attempt_budget(proj.config, reloaded.start)
    assert reloaded.video.attempts_allowed == 2 + expected_budget
    assert seen_kwargs == [
        {
            "extra_attempts": expected_budget,
            "supersede": True,
            "reviewer_reset": True,
        }
    ]
    assert detail.still_approvals["s001"] == "pending"
    assert detail.video_approvals["s001"] == "pending"
    if service._mvd_target_accepts(orig_reset, "reviewer_reset"):
        assert getattr(reloaded.video, "reviewer_reset", None) is True

    # 4. No-op boundary: re-selecting already-selected passing still #2 does NOT reset video again.
    seen_kwargs.clear()
    service.choose_project_take(pid, "s001", kind="still", attempt=2)
    assert seen_kwargs == []

    # 5. Fast-patch + targeted push_paths + merge_project_approvals path (Enterprise contract).
    #    Restore still_restarts=1 and a passing video first so patch_shots actually receives the
    #    still_restarts=0 and video reset diff, then verify:
    #    (a) patch_shots receives still_restarts=0 & video reset diff,
    #    (b) push_paths([".songfilm_still_choices.json"]) is used instead of full storage.push(),
    #    (c) merge_project_approvals receives targeted approval updates, and
    #    (d) _claim_render_targets is held during execution (no TOCTOU window).
    proj2 = service.open_project(pid)
    pre_fast = proj2.load_manifest()
    s_pre = pre_fast.shot("s001")
    s_pre.still_restarts = 1
    s_pre.still.selected_attempt = 2
    s_pre.still.status = AssetStatus.PASSED
    s_pre.video.status = AssetStatus.PASSED
    s_pre.video.selected_attempt = 2
    s_pre.video.attempts_allowed = 2
    s_pre.video.superseded_through = 0
    s_pre.video.strategy_reset_through = 0
    if hasattr(s_pre.video, "reviewer_reset"):
        s_pre.video.reviewer_reset = False
    proj2.state.save_manifest(pre_fast)

    patch_calls: list[dict[str, Any]] = []
    push_paths_calls: list[list[str]] = []
    full_push_calls = {"count": 0}
    approval_merges: list[dict[str, Any]] = []
    claim_held_during_patch = {"held": False}

    def _stub_patch_shots(updates: dict[str, Any], **_kwargs: Any) -> tuple[bool, Any]:
        patch_calls.append(updates)
        with service._RENDER_CLAIMS_LOCK:
            claim_held_during_patch["held"] = any(
                "s001" in (targets or set())
                for targets in service._RENDER_CLAIMS.get(service._active_run_key(pid), {}).values()
            )
        # Apply onto local manifest so subsequent build_project_detail sees updated state.
        fresh = proj2.load_manifest()
        s = fresh.shot("s001")
        shot_upd = updates.get("s001", {})
        if isinstance(shot_upd.get("still"), dict) and "selected_attempt" in shot_upd["still"]:
            s.still.selected_attempt = shot_upd["still"]["selected_attempt"]
        if "still_restarts" in shot_upd:
            s.still_restarts = shot_upd["still_restarts"]
        if isinstance(shot_upd.get("video"), dict):
            reset_kwargs: dict[str, Any] = {"supersede": True}
            if service._mvd_target_accepts(s.video.reset, "reviewer_reset"):
                reset_kwargs["reviewer_reset"] = True
            s.video.reset(proj2.config.attempt_budget(s.start), **reset_kwargs)
        proj2.state.save_manifest(fresh)
        return True, fresh

    def _stub_push_paths(paths: list[str]) -> bool:
        push_paths_calls.append(list(paths))
        return True

    def _stub_full_push() -> None:
        full_push_calls["count"] += 1

    monkeypatch.setattr(proj2.state, "patch_shots", _stub_patch_shots, raising=False)
    monkeypatch.setattr(proj2.storage, "push_paths", _stub_push_paths, raising=False)
    monkeypatch.setattr(proj2.storage, "push", _stub_full_push)
    monkeypatch.setattr(service, "open_project", lambda _pid, **_kwargs: proj2)

    orig_merge_approvals = service._merge_project_approvals_or_save

    def _spy_merge_approvals(project_id_arg: str, **kwargs: Any) -> Any:
        approval_merges.append(dict(kwargs))
        return orig_merge_approvals(project_id_arg, **kwargs)

    monkeypatch.setattr(service, "_merge_project_approvals_or_save", _spy_merge_approvals)

    service.choose_project_take(pid, "s001", kind="still", attempt=1)
    assert claim_held_during_patch["held"] is True
    assert len(patch_calls) == 1
    shot_diff = patch_calls[0]["s001"]
    assert shot_diff["still_restarts"] == 0
    assert shot_diff["still"]["selected_attempt"] == 1
    assert shot_diff["video"]["status"] == "pending"
    assert shot_diff["video"]["selected_attempt"] is None
    assert shot_diff["video"]["superseded_through"] == 2
    assert shot_diff["video"]["attempts_allowed"] == 2 + expected_budget
    if service._mvd_target_accepts(orig_reset, "reviewer_reset"):
        assert shot_diff["video"]["reviewer_reset"] is True
    assert push_paths_calls == [[service._STILL_CHOICES_FILE]]
    assert full_push_calls["count"] == 0
    assert len(approval_merges) == 1
    assert approval_merges[0]["still_updates"] == {"s001": "pending"}
    assert approval_merges[0]["video_updates"] == {"s001": "pending"}

    # When push_paths returns False (targeted sync disabled), fall back cleanly to storage.push().
    monkeypatch.setattr(proj2.storage, "push_paths", lambda _paths: False, raising=False)
    service.choose_project_take(pid, "s001", kind="still", attempt=2)
    assert full_push_calls["count"] == 1
