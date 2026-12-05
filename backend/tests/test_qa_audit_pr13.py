# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""QA & security regression tests for PR #13 (provider registry, BYOK adapters, stage hooks)."""

from __future__ import annotations

import concurrent.futures
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from songfilm_api import (
    OperationContext,
    RequestContext,
    Settings,
    SongFilmExtensions,
    resolve_stage_kwargs,
    set_extensions,
    set_settings,
    studio_settings,
)
from songfilm_api.adapters.audio_openai_compat import OpenAICompatibleAudioAdapter
from songfilm_api.adapters.media_comfyui import ComfyUIMediaAdapter
from songfilm_api.main import create_app


@pytest.fixture(autouse=True)
def _reset_globals() -> Iterator[None]:
    yield
    set_extensions(None)
    set_settings(None)


@pytest.mark.parametrize(
    "forbidden_header",
    [
        "Host",
        "host",
        "Content-Length",
        "Transfer-Encoding",
        "Connection",
        "Upgrade",
        "Cookie",
        "Origin",
        "X-Forwarded-For",
    ],
)
def test_forbidden_auth_header_names_rejected_and_blocked_in_adapter(
    tmp_path: Path,
    forbidden_header: str,
) -> None:
    client = TestClient(create_app(settings=Settings(data_dir=tmp_path / "data")))
    resp = client.patch(
        "/api/settings",
        json={
            "provider_configs": {
                "comfyui": {"auth_type": "header", "header_name": forbidden_header}
            },
            "provider_secrets": {"comfyui": {"token": "tok-123"}},
        },
    )
    assert resp.status_code == 400
    assert "reserved" in resp.text.lower()

    # Defense-in-depth directly inside adapter.build_headers (e.g. hand-edited JSON).
    adapter = ComfyUIMediaAdapter()
    assert (
        adapter.build_headers(
            {"auth_type": "header", "header_name": forbidden_header},
            {"token": "tok-123"},
        )
        == {}
    )


def test_basic_auth_username_rejects_colon_and_control_chars(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=Settings(data_dir=tmp_path / "data")))
    resp = client.patch(
        "/api/settings",
        json={
            "provider_configs": {
                "comfyui": {"auth_type": "basic", "username": "admin:injected"},
            },
            "provider_secrets": {"comfyui": {"password": "pw"}},
        },
    )
    assert resp.status_code == 400

    adapter = ComfyUIMediaAdapter()
    assert (
        adapter.build_headers(
            {"auth_type": "basic", "username": "admin:injected"},
            {"password": "pw"},
        )
        == {}
    )
    assert (
        adapter.build_headers(
            {"auth_type": "bearer"},
            {"token": "bad\r\nX-Injected: 1"},
        )
        == {}
    )


def test_implicit_loopback_to_remote_origin_invalidates_saved_media_secrets(
    tmp_path: Path,
) -> None:
    client = TestClient(create_app(settings=Settings(data_dir=tmp_path / "data")))
    # Step 1: Save a token with unset base_url (implicit loopback default).
    r1 = client.patch(
        "/api/settings",
        json={
            "provider_configs": {"comfyui": {"auth_type": "bearer"}},
            "provider_secrets": {"comfyui": {"token": "loopback-only-secret"}},
        },
    )
    assert r1.status_code == 200
    assert r1.json()["has_secrets"]["comfyui"]["token"] is True

    # Step 2: Point base_url to a remote origin without re-supplying the secret.
    r2 = client.patch(
        "/api/settings",
        json={
            "provider_configs": {
                "comfyui": {
                    "allowed_hosts": ["remote.example"],
                    "base_url": "https://remote.example",
                }
            }
        },
    )
    assert r2.status_code == 200
    assert r2.json()["has_secrets"]["comfyui"]["token"] is False
    assert studio_settings.build_media_headers() == {}


def test_audio_llm_settings_and_adapter_block_ssrf_and_crlf(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    for bad_url in (
        "http://169.254.169.254/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://user:pass@127.0.0.1:8080/v1",
        "http://127.0.0.1:8080/v1?x=1",
        "http://127.0.0.1:8080/v1#frag",
    ):
        with pytest.raises(ValueError):
            Settings(data_dir=data_dir, audio_llm_base_url=bad_url, audio_llm_model="audio-1")

    mix = tmp_path / "mix.wav"
    mix.write_bytes(b"RIFF")
    called: list[str] = []

    class _BoomClient:
        def __enter__(self) -> _BoomClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def post(self, url: str, **_kwargs: Any) -> Any:
            called.append(url)
            raise AssertionError("Should not send request for invalid URL or CRLF key")

    adapter = OpenAICompatibleAudioAdapter()
    assert (
        adapter.analyze_audio(
            mix_path=mix,
            vocals_path=None,
            draft_lyrics="",
            tempo_bpm=120.0,
            base_url="http://169.254.169.254/latest",
            model="audio-1",
            api_key="valid-key",
            http_client_factory=lambda: _BoomClient(),  # type: ignore[arg-type,return-value]
            audio_encoder=lambda _p: "AAAA",
        )
        is None
    )
    assert (
        adapter.analyze_audio(
            mix_path=mix,
            vocals_path=None,
            draft_lyrics="",
            tempo_bpm=120.0,
            base_url="http://127.0.0.1:1234/v1",
            model="audio-1",
            api_key="bad\r\nX-Injected: 1",
            http_client_factory=lambda: _BoomClient(),  # type: ignore[arg-type,return-value]
            audio_encoder=lambda _p: "AAAA",
        )
        is None
    )
    assert called == []


def test_test_llm_rejects_control_chars_in_api_key(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=Settings(data_dir=tmp_path / "data")))
    for bad_key in ("sk-null\x00byte", "sk-crlf\r\nX-Evil: 1"):
        resp = client.post(
            "/api/settings/test-llm",
            json={"provider": "openai", "model": "model-1", "api_key": bad_key},
        )
        assert resp.status_code == 422


def test_provider_action_bounds_payload_and_validates_path_ids(tmp_path: Path) -> None:
    client = TestClient(create_app(settings=Settings(data_dir=tmp_path / "data")))
    big_payload = {f"k{i}": "v" for i in range(40)}
    resp = client.post(
        "/api/settings/providers/ollama/actions/pull_model",
        json={"payload": big_payload},
    )
    assert resp.status_code == 422

    bad_id = client.post(
        "/api/settings/providers/bad..provider/actions/pull_model",
        json={"payload": {"model": "m:1"}},
    )
    assert bad_id.status_code == 400


def test_load_studio_settings_ignores_symlink_and_oversized_file(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text('{"llm_model": "leaked-outside"}', encoding="utf-8")
    data_dir = tmp_path / "data_sym"
    data_dir.mkdir()
    (data_dir / "studio_settings.json").symlink_to(outside)
    set_settings(Settings(data_dir=data_dir))
    assert studio_settings.load_studio_settings().llm_model is None

    big_dir = tmp_path / "data_big"
    big_dir.mkdir()
    (big_dir / "studio_settings.json").write_text(
        '{"llm_model": "' + ("a" * (300 * 1024)) + '"}',
        encoding="utf-8",
    )
    set_settings(Settings(data_dir=big_dir))
    assert studio_settings.load_studio_settings().llm_model is None


def test_resolve_stage_kwargs_handles_non_mapping_hook_return(tmp_path: Path) -> None:
    from mvdirector.config import ProjectConfig
    from mvdirector.project import Project

    class _BadHook:
        def prepare_stage_kwargs(self, *_args: Any, **_kwargs: Any) -> Any:
            return ["not", "a", "mapping"]

    set_extensions(SongFilmExtensions(pipeline_stage_hook=_BadHook()))
    project = Project(tmp_path, ProjectConfig())
    op = OperationContext(
        operation="plan",
        project_id="proj_1",
        ctx=RequestContext(),
        demo_mode=True,
    )
    assert resolve_stage_kwargs("plan", project, op, {"overwrite": True}) == {"overwrite": True}


def test_concurrent_settings_updates_and_environ_reads_never_leak_or_crash(
    tmp_path: Path,
) -> None:
    client = TestClient(create_app(settings=Settings(data_dir=tmp_path / "data_stress")))
    errors: list[str] = []

    def _worker(worker_id: int) -> None:
        try:
            for step in range(20):
                if (worker_id + step) % 3 == 0:
                    resp = client.patch(
                        "/api/settings",
                        json={
                            "llm_provider": "openai" if step % 2 == 0 else "anthropic",
                            "provider_secrets": {
                                "openai": {"api_key": f"sk-stress-{worker_id}-{step}"}
                            },
                        },
                    )
                    assert resp.status_code == 200
                    assert "sk-stress-" not in resp.text
                elif (worker_id + step) % 3 == 1:
                    env = studio_settings.build_llm_environ()
                    assert isinstance(env, dict)
                else:
                    resp = client.get("/api/settings")
                    assert resp.status_code == 200
                    assert "sk-stress-" not in resp.text
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(_worker, range(10)))
    assert errors == []


def test_workflow_size_grid_and_gguf_reject_extreme_and_bool_values(tmp_path: Path) -> None:
    from mvdirector.config import ProjectConfig

    from songfilm_api import service
    from songfilm_api.adapters.media_local_gguf import rewrite_graph_for_local_gguf

    wf_dir = tmp_path / "proj" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "bad.api.json").write_text('{"1": {"class_type": "X"}}', encoding="utf-8")
    (wf_dir / "bad.bindings.json").write_text(
        '{"workflow": "bad.api.json", "profile": {"resolution": {"size_multiple": 999999}}}',
        encoding="utf-8",
    )
    cfg = ProjectConfig()
    cfg.comfy.workflows["i2v"] = "bad.bindings.json"
    service._apply_workflow_size_grid(tmp_path / "proj", cfg)
    assert cfg.video.size_multiple == 1

    graph: dict[str, Any] = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "custom_video.safetensors"}},
        "2": {"class_type": "ResizeImagesByLongerEdge", "inputs": {"longer_edge": True}},
        "3": {"class_type": "VAEDecodeTiled", "inputs": {"tile_size": True, "temporal_size": 128}},
    }
    patched, rewritten = rewrite_graph_for_local_gguf(
        graph, unet_gguf="quant.gguf", unet_match="custom_video", max_edge=0
    )
    assert rewritten is True
    assert patched["2"]["inputs"]["longer_edge"] is True
    assert patched["3"]["inputs"]["tile_size"] is True
    assert patched["3"]["inputs"]["temporal_size"] == 64
