# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Configurable audio-native genre/style and lyric refinement for ``mvd prepare``.

Delegates audio-native LLM inference to the registered ``audio_analysis`` provider
adapter in :mod:`songfilm_api.core.registry`. If audio analysis is disabled,
unconfigured, or unavailable, returns ``None`` so ``mvd prepare`` retains its
standard transcription and rule-based output.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from songfilm_api.config import Settings
from songfilm_api.core.providers import AudioAnalysisProvider, AudioAnalysisResult
from songfilm_api.core.registry import get_provider_registry

# Backwards-compatible alias for callers importing AudioIntelResult.
AudioIntelResult = AudioAnalysisResult


def resolve_audio_intel_target(
    settings: Settings,
) -> tuple[str, str, str, str] | None:
    """Resolve ``(backend, base_url, model, api_key)`` or ``None`` if inactive."""
    if settings.audio_intel_mode == "off":
        return None

    if settings.audio_llm_base_url and settings.audio_llm_model.strip():
        return (
            "local:custom_audio_llm",
            settings.audio_llm_base_url.rstrip("/"),
            settings.audio_llm_model.strip(),
            settings.audio_llm_api_key,
        )

    from songfilm_api import studio_settings

    stored = studio_settings.load_studio_settings()
    for adapter in get_provider_registry().list_adapters("audio_analysis"):
        pid = adapter.metadata.id
        base_url = str(stored.get_config(pid, "base_url") or "").strip().rstrip("/")
        model = str(stored.get_config(pid, "model") or "").strip()
        if base_url and model:
            api_key = stored.get_secret(pid, "api_key") or settings.audio_llm_api_key
            return (f"adapter:{pid}", base_url, model, api_key)

    return None


def analyze_audio_with_llm(
    *,
    mix_path: Path,
    vocals_path: Path | None,
    whisper_lyrics: str,
    tempo_bpm: float | None,
    settings: Settings,
    vocal_register_hint: str | None = None,
    http_client_factory: Callable[[], httpx.Client] | None = None,
    audio_encoder: Callable[[Path], str] | None = None,
    provider_id: str | None = None,
) -> AudioIntelResult | None:
    """Refine ``music_style``, ``lyrics``, and ``director_guidance`` via an audio adapter."""
    target = resolve_audio_intel_target(settings)
    if target is None or not mix_path.is_file():
        return None

    _backend_name, base_url, model, api_key = target
    registry = get_provider_registry()
    adapter: Any = (
        registry.get("audio_analysis", provider_id)
        if provider_id
        else registry.first("audio_analysis")
    )
    if not isinstance(adapter, AudioAnalysisProvider):
        return None

    return adapter.analyze_audio(
        mix_path=mix_path,
        vocals_path=vocals_path,
        draft_lyrics=whisper_lyrics,
        tempo_bpm=tempo_bpm,
        base_url=base_url,
        model=model,
        api_key=api_key,
        vocal_register_hint=vocal_register_hint,
        http_client_factory=http_client_factory,
        audio_encoder=audio_encoder,
    )
