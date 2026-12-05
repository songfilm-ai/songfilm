# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Local Whisper speech transcription adapter."""

from __future__ import annotations

from songfilm_api.core.providers import ConfigFieldSchema, ProviderMetadata, SelectOption

ALLOWED_WHISPER_MODELS: frozenset[str] = frozenset(
    {"large-v3-turbo", "large-v3", "medium", "small", "base", "tiny"}
)
DEFAULT_WHISPER_MODEL = "large-v3-turbo"

WHISPER_METADATA = ProviderMetadata(
    id="whisper",
    display_name="Local Audio Transcription (Whisper)",
    capability="transcription",
    description="Local faster-whisper transcription model selection.",
    is_local=True,
    config_fields=(
        ConfigFieldSchema(
            key="model",
            label="Transcription Model",
            field_type="select",
            default=None,
            hint=(
                "Defaults to large-v3-turbo (~1.6 GB) for best multilingual accuracy. "
                "Pick small or medium for faster CPU-only runs."
            ),
            options=(
                SelectOption("", "Default (large-v3-turbo)"),
                SelectOption("large-v3-turbo", "large-v3-turbo (~1.6 GB · best accuracy)"),
                SelectOption("large-v3", "large-v3 (~3.0 GB)"),
                SelectOption("medium", "medium (~1.5 GB)"),
                SelectOption("small", "small (~500 MB · faster on CPU)"),
                SelectOption("base", "base (~150 MB · lightest)"),
                SelectOption("tiny", "tiny (~75 MB · fastest)"),
            ),
            legacy_key="whisper_model",
        ),
    ),
)


class WhisperTranscriptionAdapter:
    """TranscriptionProvider implementation for local faster-whisper models."""

    @property
    def metadata(self) -> ProviderMetadata:
        return WHISPER_METADATA

    def allowed_models(self) -> frozenset[str]:
        return ALLOWED_WHISPER_MODELS

    def default_model(self) -> str:
        return DEFAULT_WHISPER_MODEL
