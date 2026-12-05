# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Unit tests for the model-agnostic local GGUF low-memory ComfyUI adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from songfilm_api import compat_legacy, service
from songfilm_api.adapters.media_local_gguf import (
    LocalGgufComfyProvider,
    rewrite_graph_for_local_gguf,
)
from songfilm_api.config import Settings, set_settings


def _video_graph() -> dict[str, Any]:
    return {
        "10": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "video-model-int8.safetensors", "weight_dtype": "default"},
        },
        "11": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": "video-encoder-int8.safetensors",
                "type": "custom_encoder",
                "device": "default",
            },
        },
        "12": {
            "class_type": "ResizeImagesByLongerEdge",
            "inputs": {"images": ["13", 0], "longer_edge": 1536},
        },
        "14": {
            "class_type": "VAEDecodeTiled",
            "inputs": {
                "samples": ["15", 0],
                "vae": ["16", 0],
                "tile_size": 768,
                "overlap": 64,
                "temporal_size": 4096,
                "temporal_overlap": 4,
            },
        },
    }


def test_rewrites_matching_loaders_and_caps_memory_without_mutating_input() -> None:
    original = _video_graph()
    patched, rewritten = rewrite_graph_for_local_gguf(
        original,
        unet_gguf="video-model-Q4_K_M.gguf",
        unet_match="video-model",
        clip_gguf="video-encoder-Q4_K_M.gguf",
        clip_match="video-encoder",
        max_edge=768,
    )
    assert rewritten is True
    assert original["10"]["class_type"] == "UNETLoader"
    assert original["12"]["inputs"]["longer_edge"] == 1536
    assert patched["10"] == {
        "class_type": "UnetLoaderGGUF",
        "inputs": {"unet_name": "video-model-Q4_K_M.gguf"},
    }
    # The encoder type is preserved from the original node, not assumed.
    assert patched["11"] == {
        "class_type": "CLIPLoaderGGUF",
        "inputs": {"clip_name": "video-encoder-Q4_K_M.gguf", "type": "custom_encoder"},
    }
    assert patched["12"]["inputs"]["longer_edge"] == 768
    assert patched["14"]["inputs"]["tile_size"] == 512
    assert patched["14"]["inputs"]["temporal_size"] == 64
    assert patched["14"]["inputs"]["temporal_overlap"] == 4


def test_clip_is_left_alone_without_clip_configuration() -> None:
    patched, rewritten = rewrite_graph_for_local_gguf(
        _video_graph(), unet_gguf="video-model-Q4_K_M.gguf", unet_match="VIDEO-MODEL"
    )
    assert rewritten is True
    assert patched["11"]["class_type"] == "CLIPLoader"


def test_non_matching_graph_passes_through_untouched() -> None:
    image_graph = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "image-model-fp8.safetensors", "weight_dtype": "fp8"},
        },
        "2": {"class_type": "ResizeImagesByLongerEdge", "inputs": {"longer_edge": 2048}},
    }
    patched, rewritten = rewrite_graph_for_local_gguf(
        image_graph, unet_gguf="video-model-Q4_K_M.gguf", unet_match="video-model"
    )
    assert rewritten is False
    assert patched is image_graph


@pytest.mark.parametrize(
    "bad_name", ["../escape.gguf", "subdir/model.gguf", "model.safetensors", ""]
)
def test_rejects_unsafe_gguf_filenames(bad_name: str) -> None:
    with pytest.raises(ValueError, match="Invalid"):
        rewrite_graph_for_local_gguf({}, unet_gguf=bad_name, unet_match="x")


def test_rejects_blank_match() -> None:
    with pytest.raises(ValueError, match="match"):
        rewrite_graph_for_local_gguf({}, unet_gguf="m.gguf", unet_match="  ")


def test_settings_require_explicit_model_configuration(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="SONGFILM_LOCAL_GGUF_UNET"):
        Settings(data_dir=tmp_path / "data", local_gguf=True)
    with pytest.raises(ValueError, match="CLIP_MATCH"):
        Settings(
            data_dir=tmp_path / "data",
            local_gguf=True,
            local_gguf_unet="m.gguf",
            local_gguf_unet_match="m",
            local_gguf_clip="c.gguf",
        )
    with pytest.raises(ValueError, match="Invalid"):
        Settings(
            data_dir=tmp_path / "data",
            local_gguf=True,
            local_gguf_unet="../m.gguf",
            local_gguf_unet_match="m",
        )


def test_comfy_provider_respects_local_gguf_setting(tmp_path: Path) -> None:
    from mvdirector import api as mvd_api
    from mvdirector.comfy.provider import StaticComfyProvider
    from mvdirector.project import Project

    proj_root = tmp_path / "proj"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    try:
        default_settings = Settings(data_dir=tmp_path / "data")
        assert default_settings.local_gguf is False
        set_settings(default_settings)
        default_provider = service._comfy_provider(
            "proj_test", project, demo_mode=False, workload="video"
        )
        assert isinstance(default_provider, service._ProgressTrackingComfyProvider)
        assert isinstance(default_provider._inner, StaticComfyProvider)

        set_settings(
            Settings(
                data_dir=tmp_path / "data",
                local_gguf=True,
                local_gguf_unet="video-model-Q4_K_M.gguf",
                local_gguf_unet_match="video-model",
            )
        )
        local_provider = service._comfy_provider(
            "proj_test", project, demo_mode=False, workload="video"
        )
        assert isinstance(local_provider, service._ProgressTrackingComfyProvider)
        assert isinstance(local_provider._inner, LocalGgufComfyProvider)
    finally:
        set_settings(None)


def test_removed_model_specific_env_vars_are_reported(caplog: pytest.LogCaptureFixture) -> None:
    found = compat_legacy.warn_removed_local_adapter_env(
        {"SONGFILM_LOCAL_LTX_GGUF": "true", "OTHER": "1"}
    )
    assert found == ["SONGFILM_LOCAL_LTX_GGUF"]
    assert "no longer have any effect" in caplog.text
    assert compat_legacy.warn_removed_local_adapter_env({}) == []
