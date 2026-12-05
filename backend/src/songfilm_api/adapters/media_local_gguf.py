# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Local Mac (Apple Silicon) ComfyUI adapter for LTX-2.5 GGUF Q4 + low-memory tiling.

When ``SONGFILM_LOCAL_LTX_GGUF=true``, this adapter intercepts LTX-2.5 workflow graphs at
queue time and rewrites them to:
- Load ``Q4_K_M`` GGUF weights via ``ComfyUI-GGUF`` (``UnetLoaderGGUF`` & ``CLIPLoaderGGUF``)
  instead of full ``int8`` safetensors (~18-22 GB peak vs ~40-48 GB).
- Cap video resolution longer edge to ``SONGFILM_LOCAL_LTX_MAX_EDGE`` (default 768 px).
- Cap ``VAEDecodeTiled`` tile/temporal sizes so VAE decode stays within 36 GB unified memory.
- Flush ComfyUI model memory (``/free``) right before each LTX video job so image models
  are unloaded first.

Non-LTX graphs pass through untouched.
"""

from __future__ import annotations

import copy
import logging
import os
import re
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

from mvdirector.comfy.client import ComfyClient
from mvdirector.config import ComfyConfig
from mvdirector.project import Project

from songfilm_api.config import Settings, get_settings

logger = logging.getLogger(__name__)

_SAFE_GGUF_RE = re.compile(r"^[A-Za-z0-9._\-]{1,180}\.gguf$", re.IGNORECASE)
DEFAULT_LOCAL_LTX_UNET_GGUF = "ltx-2.5-22b-distilled-Q4_K_M.gguf"
DEFAULT_LOCAL_LTX_CLIP_GGUF = "gemma4-12b-with-proj-ltx-2.5-Q4_K_M.gguf"
DEFAULT_LOCAL_LTX_MAX_EDGE = 768


def local_ltx_gguf_enabled(settings: Settings | None = None) -> bool:
    """True when local GGUF graph rewriting is enabled via settings or env."""
    if settings is not None and getattr(settings, "local_ltx_gguf", False):
        return True
    raw = os.environ.get("SONGFILM_LOCAL_LTX_GGUF", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def resolve_local_ltx_gguf_options(settings: Settings | None = None) -> tuple[str, str, int]:
    """Resolve ``(unet_gguf, clip_gguf, max_edge)`` from settings or environment."""
    unet = (
        getattr(settings, "local_ltx_unet_gguf", "")
        or os.environ.get("SONGFILM_LOCAL_LTX_UNET_GGUF", "").strip()
        or DEFAULT_LOCAL_LTX_UNET_GGUF
    )
    clip = (
        getattr(settings, "local_ltx_clip_gguf", "")
        or os.environ.get("SONGFILM_LOCAL_LTX_CLIP_GGUF", "").strip()
        or DEFAULT_LOCAL_LTX_CLIP_GGUF
    )
    max_edge_raw = getattr(settings, "local_ltx_max_edge", None)
    if isinstance(max_edge_raw, int) and max_edge_raw > 0:
        max_edge = max_edge_raw
    else:
        env_edge = os.environ.get("SONGFILM_LOCAL_LTX_MAX_EDGE", "").strip()
        max_edge = (
            int(env_edge)
            if env_edge.isdigit() and int(env_edge) > 0
            else DEFAULT_LOCAL_LTX_MAX_EDGE
        )
    return unet, clip, max_edge


def _validate_gguf_filename(name: str, label: str) -> str:
    cleaned = name.strip()
    if not _SAFE_GGUF_RE.match(cleaned) or ".." in cleaned:
        raise ValueError(f"Invalid {label} GGUF filename: {name!r}")
    return cleaned


def _is_ltx_graph(graph: dict[str, Any]) -> bool:
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        if "LTXV" in ct:
            return True
        inputs = node.get("inputs")
        if isinstance(inputs, dict):
            for val in inputs.values():
                if isinstance(val, str) and "ltx-2." in val.lower():
                    return True
    return False


def rewrite_ltx_graph_for_local_gguf(
    graph: dict[str, Any],
    *,
    unet_gguf: str,
    clip_gguf: str,
    max_edge: int = 768,
) -> tuple[dict[str, Any], bool]:
    """Return ``(rewritten_graph, was_rewritten)`` without mutating ``graph``."""
    safe_unet = _validate_gguf_filename(unet_gguf, "LTX UNET")
    safe_clip = _validate_gguf_filename(clip_gguf, "LTX CLIP")
    if not _is_ltx_graph(graph):
        return graph, False

    patched = copy.deepcopy(graph)
    for node in patched.values():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue

        if ct == "UNETLoader":
            unet_val = str(inputs.get("unet_name") or "").lower()
            if "ltx" in unet_val:
                node["class_type"] = "UnetLoaderGGUF"
                node["inputs"] = {"unet_name": safe_unet}
        elif ct == "CLIPLoader":
            clip_val = str(inputs.get("clip_name") or "").lower()
            clip_type = str(inputs.get("type") or "").lower()
            if clip_type == "ltxv" and ("gemma" in clip_val or "ltx" in clip_val):
                node["class_type"] = "CLIPLoaderGGUF"
                node["inputs"] = {"clip_name": safe_clip, "type": "ltxv"}
        elif ct == "ResizeImagesByLongerEdge":
            edge = inputs.get("longer_edge")
            if isinstance(edge, (int, float)) and edge > max_edge:
                inputs["longer_edge"] = max_edge
        elif ct == "ResizeImageMaskNode":
            edge = inputs.get("resize_type.longer_size")
            if isinstance(edge, (int, float)) and edge > max_edge:
                inputs["resize_type.longer_size"] = max_edge
        elif ct == "VAEDecodeTiled":
            tile = inputs.get("tile_size")
            if isinstance(tile, (int, float)) and tile > 512:
                inputs["tile_size"] = 512
            temp = inputs.get("temporal_size")
            if isinstance(temp, (int, float)) and temp > 64:
                inputs["temporal_size"] = 64
            overlap = inputs.get("temporal_overlap")
            if isinstance(overlap, (int, float)) and overlap > 16:
                inputs["temporal_overlap"] = 16

    return patched, True


class LocalLtxGgufComfyClient(ComfyClient):
    """ComfyClient subclass that transparently rewrites LTX-2.5 graphs to GGUF Q4 on Mac."""

    def __init__(
        self,
        config: ComfyConfig,
        *,
        settings: Settings,
        upload_subfolder: str = "",
    ) -> None:
        super().__init__(config, upload_subfolder=upload_subfolder)
        self._settings = settings

    def queue(
        self,
        graph: dict[str, Any],
        *,
        partial_execution_targets: list[str] | None = None,
    ) -> str:
        unet_gguf, clip_gguf, max_edge = resolve_local_ltx_gguf_options(self._settings)
        patched, rewritten = rewrite_ltx_graph_for_local_gguf(
            graph,
            unet_gguf=unet_gguf,
            clip_gguf=clip_gguf,
            max_edge=max_edge,
        )
        if rewritten:
            logger.info(
                "Rewrote LTX graph for local GGUF (%s, %s, max_edge=%d); freeing ComfyUI VRAM",
                unet_gguf,
                clip_gguf,
                max_edge,
            )
            self.free_memory(unload_models=True, free_memory=True)
        return super().queue(patched, partial_execution_targets=partial_execution_targets)


class LocalLtxGgufComfyProvider:
    """ComfyEndpointProvider for local Mac runs using LTX-2.5 GGUF Q4."""

    def lease(self, project: Project) -> AbstractContextManager[ComfyClient]:
        @contextmanager
        def _ctx() -> Iterator[ComfyClient]:
            client = LocalLtxGgufComfyClient(
                project.config.comfy,
                settings=get_settings(),
                upload_subfolder=project.comfy_subfolder,
            )
            try:
                yield client
            finally:
                client.close()

        return _ctx()
