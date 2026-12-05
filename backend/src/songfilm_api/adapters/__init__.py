# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Built-in BYOK adapter registration."""

from __future__ import annotations

from songfilm_api.adapters.audio_openai_compat import OpenAICompatibleAudioAdapter
from songfilm_api.adapters.llm_anthropic import AnthropicLLMAdapter
from songfilm_api.adapters.llm_gemini import GeminiLLMAdapter
from songfilm_api.adapters.llm_ollama import OllamaLLMAdapter
from songfilm_api.adapters.llm_openai import OpenAILLMAdapter
from songfilm_api.adapters.llm_openai_compatible import OpenAICompatibleLLMAdapter
from songfilm_api.adapters.media_comfyui import ComfyUIMediaAdapter
from songfilm_api.adapters.transcription_whisper import WhisperTranscriptionAdapter
from songfilm_api.core.registry import ProviderRegistry


def register_builtin_adapters(registry: ProviderRegistry) -> None:
    """Register all built-in BYOK adapters with ``registry``."""
    registry.register(OllamaLLMAdapter())
    registry.register(AnthropicLLMAdapter())
    registry.register(OpenAILLMAdapter())
    registry.register(GeminiLLMAdapter())
    registry.register(OpenAICompatibleLLMAdapter())
    registry.register(ComfyUIMediaAdapter())
    registry.register(OpenAICompatibleAudioAdapter())
    registry.register(WhisperTranscriptionAdapter())
