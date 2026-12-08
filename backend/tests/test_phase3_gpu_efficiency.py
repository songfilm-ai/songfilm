# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Phase 3 GPU efficiency tests for SongFilm: local GGUF/VRAM thrash avoidance & lazy leases."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mvdirector import api as mvd_api
from mvdirector.config import ComfyConfig
from mvdirector.project import Project

from songfilm_api import service
from songfilm_api.adapters.media_local_gguf import LocalGgufComfyClient
from songfilm_api.config import Settings


def _gguf_video_graph(unet: str = "video-model-fp8.safetensors") -> dict[str, Any]:
    return {
        "10": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": unet, "weight_dtype": "fp8"},
        },
        "11": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "text-encoder.safetensors", "type": "video"},
        },
    }


def test_local_gguf_skips_redundant_free_memory_on_consecutive_same_model_jobs(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Consecutive shots using identical GGUF weights should not evict/reload on every shot."""
    settings = Settings(
        data_dir=tmp_path / "data",
        local_gguf=True,
        local_gguf_unet="video-model-Q4_K_M.gguf",
        local_gguf_unet_match="video-model",
    )
    client = LocalGgufComfyClient(ComfyConfig(base_url="http://127.0.0.1:8188"), settings=settings)

    free_calls: list[tuple[bool, bool]] = []
    queued_graphs: list[dict[str, Any]] = []

    def _fake_free(*, unload_models: bool = True, free_memory: bool = True) -> None:
        free_calls.append((unload_models, free_memory))
        if unload_models:
            client._last_loaded_signature = None

    monkeypatch.setattr(client, "free_memory", _fake_free)

    def _fake_queue(_self: Any, graph: dict[str, Any], **_kw: Any) -> str:
        queued_graphs.append(graph)
        return f"p{len(queued_graphs)}"

    monkeypatch.setattr("mvdirector.comfy.client.ComfyClient.queue", _fake_queue)

    # Shot 1: first rewritten GGUF graph -> frees memory once.
    assert client.queue(_gguf_video_graph()) == "p1"
    assert len(free_calls) == 1

    # Shots 2 and 3: exact same rewritten GGUF weights -> zero extra /free calls.
    assert client.queue(_gguf_video_graph()) == "p2"
    assert client.queue(_gguf_video_graph()) == "p3"
    assert len(free_calls) == 1

    # Switch to a non-matching image workflow, then back to GGUF -> triggers /free on return.
    image_graph = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "still-model.safetensors"}}
    }
    assert client.queue(image_graph) == "p4"
    assert len(free_calls) == 1

    assert client.queue(_gguf_video_graph()) == "p5"
    assert len(free_calls) == 2


def test_progress_tracking_provider_avoids_vram_thrash_across_consecutive_comfy_leases(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Consecutive local ComfyUI leases should not unload LLM/Comfy VRAM on every lease."""
    proj_root = tmp_path / "proj"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    project.config.llm.enabled = True
    project.config.llm.provider = "openai_compatible"
    project.config.llm.base_url = "http://127.0.0.1:11434"
    project.config.comfy.base_url = "http://127.0.0.1:8188"

    prepare_calls = 0
    free_calls = 0

    class _FakeLocalLLMAdapter:
        metadata = type(
            "Meta", (), {"is_local": True, "default_base_url_placeholder": "http://127.0.0.1:11434"}
        )()

        def prepare_for_media_run(self, *, base_url: str | None) -> None:
            nonlocal prepare_calls
            prepare_calls += 1

    class _FakeClient:
        def set_progress_callback(self, _cb: Any) -> None:
            pass

        def free_memory(self, *, unload_models: bool = True, free_memory: bool = True) -> None:
            nonlocal free_calls
            free_calls += 1

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    class _FakeInnerProvider:
        @contextmanager
        def lease(self, _project: Project) -> Iterator[Any]:
            yield _FakeClient()

    fake_adapter = _FakeLocalLLMAdapter()
    monkeypatch.setattr(
        service,
        "_uses_shared_local_vram",
        lambda _proj: (True, fake_adapter),
    )
    monkeypatch.setattr(service, "ComfyClient", lambda _cfg: _FakeClient())

    with service._LOCAL_VRAM_STATE_LOCK:
        service._LOCAL_VRAM_OWNER.clear()

    provider = service._ProgressTrackingComfyProvider("p1", _FakeInnerProvider())  # type: ignore[arg-type]

    # Lease 1: evicts local LLM once; does not evict ComfyUI on exit.
    with provider.lease(project):
        pass
    assert prepare_calls == 1
    assert free_calls == 0

    # Lease 2 (back-to-back ComfyUI stage): zero LLM prepare calls and zero ComfyUI evictions.
    with provider.lease(project):
        pass
    assert prepare_calls == 1
    assert free_calls == 0

    # Transitioning back to a local LLM lazily frees ComfyUI VRAM once.
    service._release_local_comfy_for_llm(project)
    assert free_calls == 1
    service._release_local_comfy_for_llm(project)
    assert free_calls == 1

    # Next ComfyUI lease after local LLM evicts LLM again.
    with provider.lease(project):
        pass
    assert prepare_calls == 2
