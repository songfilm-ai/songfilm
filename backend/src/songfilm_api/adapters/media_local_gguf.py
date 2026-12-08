# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Opt-in low-memory ComfyUI adapter that swaps selected loaders for GGUF weights.

When ``SONGFILM_LOCAL_GGUF=true``, every queued graph whose ``UNETLoader`` loads a model whose
name contains ``SONGFILM_LOCAL_GGUF_UNET_MATCH`` is rewritten at queue time to:

- load ``SONGFILM_LOCAL_GGUF_UNET`` through ``UnetLoaderGGUF`` (ComfyUI-GGUF), and, when
  ``SONGFILM_LOCAL_GGUF_CLIP`` is set, swap ``CLIPLoader`` nodes whose ``clip_name`` contains
  ``SONGFILM_LOCAL_GGUF_CLIP_MATCH`` for ``CLIPLoaderGGUF`` (keeping their encoder ``type``);
- cap image-resize nodes to ``SONGFILM_LOCAL_GGUF_MAX_EDGE`` (default 768) on the longer edge;
- cap ``VAEDecodeTiled`` tile/temporal sizes so decode fits in limited unified memory;
- free ComfyUI model memory (``/free``) before the job so previously loaded models unload.

Graphs that do not match pass through untouched. The adapter knows no model families: which
weights to use is entirely operator configuration.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

from mvdirector.comfy.client import ComfyClient
from mvdirector.config import ComfyConfig
from mvdirector.project import Project

from songfilm_api.config import Settings, get_settings, validate_gguf_filename

logger = logging.getLogger(__name__)


def rewrite_graph_for_local_gguf(
    graph: dict[str, Any],
    *,
    unet_gguf: str,
    unet_match: str,
    clip_gguf: str | None = None,
    clip_match: str | None = None,
    max_edge: int = 768,
) -> tuple[dict[str, Any], bool]:
    """Return ``(rewritten_graph, was_rewritten)`` without mutating ``graph``."""
    safe_unet = validate_gguf_filename(unet_gguf, "UNet")
    safe_clip = validate_gguf_filename(clip_gguf, "CLIP") if clip_gguf else None
    unet_needle = unet_match.strip().casefold()
    clip_needle = (clip_match or "").strip().casefold()
    if not unet_needle:
        raise ValueError("A non-empty UNet match string is required.")

    def _matches_unet(node: Any) -> bool:
        if not isinstance(node, dict) or node.get("class_type") != "UNETLoader":
            return False
        inputs = node.get("inputs")
        return (
            isinstance(inputs, dict)
            and unet_needle in str(inputs.get("unet_name") or "").casefold()
        )

    if not any(_matches_unet(node) for node in graph.values()):
        return graph, False

    patched = copy.deepcopy(graph)
    for node in patched.values():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        if _matches_unet(node):
            node["class_type"] = "UnetLoaderGGUF"
            node["inputs"] = {"unet_name": safe_unet}
        elif ct == "CLIPLoader" and safe_clip and clip_needle:
            if clip_needle in str(inputs.get("clip_name") or "").casefold():
                node["class_type"] = "CLIPLoaderGGUF"
                node["inputs"] = {"clip_name": safe_clip, "type": inputs.get("type", "")}
        elif ct == "ResizeImagesByLongerEdge":
            edge = inputs.get("longer_edge")
            if not isinstance(edge, bool) and isinstance(edge, (int, float)) and edge > max_edge:
                inputs["longer_edge"] = max_edge
        elif ct == "ResizeImageMaskNode":
            edge = inputs.get("resize_type.longer_size")
            if not isinstance(edge, bool) and isinstance(edge, (int, float)) and edge > max_edge:
                inputs["resize_type.longer_size"] = max_edge
        elif ct == "VAEDecodeTiled":
            tile = inputs.get("tile_size")
            if not isinstance(tile, bool) and isinstance(tile, (int, float)) and tile > 512:
                inputs["tile_size"] = 512
            temp = inputs.get("temporal_size")
            if not isinstance(temp, bool) and isinstance(temp, (int, float)) and temp > 64:
                inputs["temporal_size"] = 64
            overlap = inputs.get("temporal_overlap")
            if not isinstance(overlap, bool) and isinstance(overlap, (int, float)) and overlap > 16:
                inputs["temporal_overlap"] = 16
    return patched, True


_MODEL_LOADER_FIELDS = frozenset(
    {"unet_name", "clip_name", "vae_name", "ckpt_name", "model_name", "audio_encoder_name"}
)


def _graph_model_signature(graph: dict[str, Any]) -> tuple[tuple[str, str, str], ...]:
    """Return a deterministic signature of model weight loaders referenced by ``graph``."""
    entries: list[tuple[str, str, str]] = []
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for field_name in _MODEL_LOADER_FIELDS:
            val = inputs.get(field_name)
            if isinstance(val, str) and val.strip():
                entries.append((ct, field_name, val.strip()))
    entries.sort()
    return tuple(entries)


class LocalGgufComfyClient(ComfyClient):
    """ComfyClient that rewrites matching graphs to GGUF loaders before queueing."""

    def __init__(
        self,
        config: ComfyConfig,
        *,
        settings: Settings,
        upload_subfolder: str = "",
    ) -> None:
        super().__init__(config, upload_subfolder=upload_subfolder)
        self._settings = settings
        self._last_loaded_signature: tuple[tuple[str, str, str], ...] | None = None

    def free_memory(self, *, unload_models: bool = True, free_memory: bool = True) -> None:
        super().free_memory(unload_models=unload_models, free_memory=free_memory)
        if unload_models:
            self._last_loaded_signature = None

    def queue(
        self,
        graph: dict[str, Any],
        *,
        partial_execution_targets: list[str] | None = None,
    ) -> str:
        s = self._settings
        patched, rewritten = rewrite_graph_for_local_gguf(
            graph,
            unet_gguf=s.local_gguf_unet,
            unet_match=s.local_gguf_unet_match,
            clip_gguf=s.local_gguf_clip or None,
            clip_match=s.local_gguf_clip_match or None,
            max_edge=s.local_gguf_max_edge,
        )
        sig = _graph_model_signature(patched)
        if rewritten:
            if self._last_loaded_signature != sig:
                logger.info(
                    "Rewrote graph for local GGUF (%s, max_edge=%d); freeing ComfyUI memory "
                    "for model transition",
                    s.local_gguf_unet,
                    s.local_gguf_max_edge,
                )
                self.free_memory(unload_models=True, free_memory=True)
            else:
                logger.debug(
                    "Reusing loaded local GGUF weights (%s); skipping redundant /free",
                    s.local_gguf_unet,
                )
        prompt_id = super().queue(patched, partial_execution_targets=partial_execution_targets)
        self._last_loaded_signature = sig
        return prompt_id


class LocalGgufComfyProvider:
    """ComfyEndpointProvider for local low-memory runs using operator-chosen GGUF weights."""

    def lease(self, project: Project) -> AbstractContextManager[ComfyClient]:
        @contextmanager
        def _ctx() -> Iterator[ComfyClient]:
            client = LocalGgufComfyClient(
                project.config.comfy,
                settings=get_settings(),
                upload_subfolder=project.comfy_subfolder,
            )
            try:
                yield client
            finally:
                client.close()

        return _ctx()
