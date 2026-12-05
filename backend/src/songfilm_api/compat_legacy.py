# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Deprecated model-specific defaults kept so existing SongFilm deployments behave the same.

The rest of ``songfilm_api`` is model-agnostic: live workflows, size grids, and audio offsets come
from operator configuration and each workflow's bindings ``profile`` block. Anything here is a
fallback that logs a deprecation warning and is removed together with mvdirector 2.0 support.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Mapping

logger = logging.getLogger(__name__)

_warned: set[str] = set()
_warned_lock = threading.Lock()


def warn_once(key: str, message: str) -> None:
    with _warned_lock:
        if key in _warned:
            return
        _warned.add(key)
    logger.warning("Deprecated: %s", message)


# Live-mode workflow map used when the operator has not configured one.
LEGACY_LIVE_WORKFLOWS_MAP: dict[str, str] = {
    "t2i": "qwen_t2i.bindings.json",
    "still": "qwen_edit_still.bindings.json",
    "lipsync": "infinitetalk_lipsync.bindings.json",
    "i2v": "ltx_i2v.bindings.json",
}


def legacy_live_workflows_map() -> dict[str, str]:
    warn_once(
        "live-workflows-default",
        "no live workflow map configured; using the built-in model-specific defaults. Add "
        "<data_dir>/workflows/live_workflows.json (or SONGFILM_LIVE_WORKFLOWS) mapping "
        "t2i/still/lipsync/i2v to your bindings files.",
    )
    return dict(LEGACY_LIVE_WORKFLOWS_MAP)


def legacy_size_multiple(class_types: Iterable[str]) -> int | None:
    """64-px grid for graphs whose node classes identify a half-size-latent video model."""
    if any(ct.upper().startswith("LTX") for ct in class_types):
        warn_once(
            "size-grid-class-types",
            "video workflow size grid inferred from its node classes; declare "
            "profile.resolution.size_multiple in its bindings file instead.",
        )
        return 64
    return None


def legacy_audio_vae_offset(lipsync_workflow: str) -> float | None:
    """Audio-VAE front-crop offset inferred from a lip-sync workflow's file name."""
    if "ltx" in lipsync_workflow.lower():
        warn_once(
            "audio-vae-offset-name",
            "lip-sync audio VAE offset inferred from the workflow file name; declare "
            "profile.temporal.audio_vae_offset_seconds in its bindings file instead.",
        )
        return 0.046
    return None


# Environment variables of the removed model-specific local adapter (replaced, no fallback).
REMOVED_LOCAL_ADAPTER_ENV: tuple[str, ...] = (
    "SONGFILM_LOCAL_LTX_GGUF",
    "SONGFILM_LOCAL_LTX_UNET_GGUF",
    "SONGFILM_LOCAL_LTX_CLIP_GGUF",
    "SONGFILM_LOCAL_LTX_MAX_EDGE",
)


def warn_removed_local_adapter_env(environ: Mapping[str, str]) -> list[str]:
    """Log an error for each removed local-adapter variable that is still set."""
    found = [name for name in REMOVED_LOCAL_ADAPTER_ENV if environ.get(name, "").strip()]
    if found:
        logger.error(
            "%s no longer have any effect: the local GGUF adapter is now model-agnostic. Set "
            "SONGFILM_LOCAL_GGUF=true with SONGFILM_LOCAL_GGUF_UNET / "
            "SONGFILM_LOCAL_GGUF_UNET_MATCH (and optionally SONGFILM_LOCAL_GGUF_CLIP / "
            "SONGFILM_LOCAL_GGUF_CLIP_MATCH, "
            "SONGFILM_LOCAL_GGUF_MAX_EDGE). See docs/configuration.md.",
            ", ".join(found),
        )
    return found
