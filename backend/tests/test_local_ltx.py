# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Unit tests for local Mac LTX-2.5 GGUF Q4 + low-VRAM workflow rewriting."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from songfilm_api import service
from songfilm_api.adapters.media_local_gguf import (
    LocalLtxGgufComfyProvider,
    rewrite_ltx_graph_for_local_gguf,
)
from songfilm_api.config import Settings, set_settings


def test_rewrite_ltx_graph_converts_loaders_and_caps_memory() -> None:
    original: dict[str, Any] = {
        "792:788": {
            "class_type": "UNETLoader",
            "inputs": {
                "unet_name": "ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors",
                "weight_dtype": "default",
            },
        },
        "792:789": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": "gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors",
                "type": "ltxv",
                "device": "default",
            },
        },
        "792:294": {
            "class_type": "ResizeImagesByLongerEdge",
            "inputs": {"images": ["792:297", 0], "longer_edge": 1536},
        },
        "792:316": {
            "class_type": "VAEDecodeTiled",
            "inputs": {
                "samples": ["792:311", 0],
                "vae": ["792:797", 0],
                "tile_size": 768,
                "overlap": 64,
                "temporal_size": 4096,
                "temporal_overlap": 4,
            },
        },
    }

    patched, rewritten = rewrite_ltx_graph_for_local_gguf(
        original,
        unet_gguf="ltx-2.5-22b-distilled-Q4_K_M.gguf",
        clip_gguf="gemma4-12b-with-proj-ltx-2.5-Q4_K_M.gguf",
        max_edge=768,
    )
    assert rewritten is True
    # Original dict is never mutated
    assert original["792:788"]["class_type"] == "UNETLoader"
    assert original["792:294"]["inputs"]["longer_edge"] == 1536

    assert patched["792:788"] == {
        "class_type": "UnetLoaderGGUF",
        "inputs": {"unet_name": "ltx-2.5-22b-distilled-Q4_K_M.gguf"},
    }
    assert patched["792:789"] == {
        "class_type": "CLIPLoaderGGUF",
        "inputs": {"clip_name": "gemma4-12b-with-proj-ltx-2.5-Q4_K_M.gguf", "type": "ltxv"},
    }
    assert patched["792:294"]["inputs"]["longer_edge"] == 768
    assert patched["792:316"]["inputs"]["tile_size"] == 512
    assert patched["792:316"]["inputs"]["temporal_size"] == 64
    assert patched["792:316"]["inputs"]["temporal_overlap"] == 4


def test_non_ltx_qwen_image_graph_passes_through_untouched() -> None:
    qwen_graph = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "qwen_image_2.1_fp8.safetensors", "weight_dtype": "fp8"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "qwen_2.5_vl_7b_fp8.safetensors", "type": "qwen_image"},
        },
    }
    patched, rewritten = rewrite_ltx_graph_for_local_gguf(
        qwen_graph,
        unet_gguf="ltx-2.5-22b-distilled-Q4_K_M.gguf",
        clip_gguf="gemma4-12b-with-proj-ltx-2.5-Q4_K_M.gguf",
    )
    assert rewritten is False
    assert patched is qwen_graph


@pytest.mark.parametrize(
    "bad_name",
    ["../escape.gguf", "subdir/model.gguf", "model.safetensors", ""],
)
def test_rejects_unsafe_gguf_filenames(bad_name: str) -> None:
    with pytest.raises(ValueError, match="Invalid"):
        rewrite_ltx_graph_for_local_gguf(
            {},
            unet_gguf=bad_name,
            clip_gguf="gemma4-12b-with-proj-ltx-2.5-Q4_K_M.gguf",
        )


def test_comfy_provider_respects_local_ltx_gguf_setting(tmp_path: Path) -> None:
    from mvdirector import api as mvd_api
    from mvdirector.comfy.provider import StaticComfyProvider
    from mvdirector.project import Project

    proj_root = tmp_path / "proj"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    try:
        # Default is opt-in (False) so remote/cloud GPUs are never silently rewritten
        default_settings = Settings(data_dir=tmp_path / "data")
        assert default_settings.local_ltx_gguf is False
        set_settings(default_settings)
        default_provider = service._comfy_provider(
            "proj_test", project, demo_mode=False, workload="video"
        )
        assert isinstance(default_provider, service._ProgressTrackingComfyProvider)
        assert isinstance(default_provider._inner, StaticComfyProvider)

        # Explicitly enabled -> wraps LocalLtxGgufComfyProvider
        set_settings(Settings(data_dir=tmp_path / "data", local_ltx_gguf=True))
        ltx_provider = service._comfy_provider(
            "proj_test", project, demo_mode=False, workload="video"
        )
        assert isinstance(ltx_provider, service._ProgressTrackingComfyProvider)
        assert isinstance(ltx_provider._inner, LocalLtxGgufComfyProvider)
    finally:
        set_settings(None)


def test_live_project_defaults_to_wan_infinitetalk_and_advisory_lipsync_qc(tmp_path: Path) -> None:
    from mvdirector.project import Project

    from songfilm_api.db import init_db

    try:
        set_settings(Settings(data_dir=tmp_path / "data"))
        init_db()
        detail = service.create_project("Live LipSync Check", demo_mode=False)
        project = Project.open(tmp_path / "data" / "projects" / detail.id)
        assert project.config.comfy.workflows["lipsync"] == "infinitetalk_lipsync.bindings.json"
        # MediaPipe's mouth-vs-loudness score is advisory: low scores go to review, not retries.
        assert project.config.qc.lipsync_backend == "mediapipe"
        assert project.config.qc.video.lipsync_blocking is False
    finally:
        set_settings(None)
