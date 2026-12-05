# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Capability-based provider interfaces and metadata schemas.

This module is strictly vendor- and model-agnostic. All concrete provider
implementations live under ``songfilm_api.adapters``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

FieldType = Literal["text", "secret", "url", "select", "string_list"]
ProviderCapability = Literal["llm", "media_engine", "transcription", "audio_analysis"]


@dataclass(frozen=True)
class SelectOption:
    value: str
    label: str

    def to_dict(self) -> dict[str, str]:
        return {"value": self.value, "label": self.label}


@dataclass(frozen=True)
class ConfigFieldSchema:
    key: str
    label: str
    field_type: FieldType
    required: bool = False
    placeholder: str = ""
    hint: str = ""
    default: Any = None
    options: tuple[SelectOption, ...] = ()
    env_var: str | None = None
    alt_env_vars: tuple[str, ...] = ()
    visible_when: dict[str, str | tuple[str, ...]] | None = None
    # Optional backwards-compatible flat key names for legacy API/JSON payloads.
    legacy_key: str | None = None
    legacy_has_key: str | None = None
    legacy_env_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "field_type": self.field_type,
            "required": self.required,
            "placeholder": self.placeholder,
            "hint": self.hint,
            "default": self.default,
            "options": [opt.to_dict() for opt in self.options],
            "visible_when": (
                {k: list(v) if isinstance(v, tuple) else v for k, v in self.visible_when.items()}
                if self.visible_when
                else None
            ),
        }


@dataclass(frozen=True)
class ProviderActionSchema:
    id: str
    label: str
    description: str = ""
    input_fields: tuple[ConfigFieldSchema, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "input_fields": [f.to_dict() for f in self.input_fields],
        }


@dataclass(frozen=True)
class ProviderMetadata:
    id: str
    display_name: str
    capability: ProviderCapability
    description: str = ""
    is_local: bool = False
    uses_base_url: bool = False
    requires_base_url: bool = False
    default_base_url_placeholder: str = ""
    model_placeholder: str = ""
    supports_streaming: bool = False
    supports_vision: bool = False
    supports_audio: bool = False
    official_origin: tuple[str, str, int] | None = None
    config_fields: tuple[ConfigFieldSchema, ...] = ()
    actions: tuple[ProviderActionSchema, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "capability": self.capability,
            "description": self.description,
            "is_local": self.is_local,
            "uses_base_url": self.uses_base_url,
            "requires_base_url": self.requires_base_url,
            "default_base_url_placeholder": self.default_base_url_placeholder,
            "model_placeholder": self.model_placeholder,
            "supports_streaming": self.supports_streaming,
            "supports_vision": self.supports_vision,
            "supports_audio": self.supports_audio,
            "config_fields": [f.to_dict() for f in self.config_fields],
            "actions": [a.to_dict() for a in self.actions],
        }


@dataclass(frozen=True)
class LLMVerificationResult:
    ok: bool
    provider: str
    model: str
    json_ok: bool = False
    json_detail: str = ""
    json_error_kind: str = ""
    json_seconds: float = 0.0
    vision: str = "skipped"
    vision_detail: str = ""
    vision_error_kind: str = ""
    vision_seconds: float = 0.0


@dataclass(frozen=True)
class ProviderActionResult:
    ok: bool
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AudioAnalysisResult:
    music_style: str
    lyrics: str
    director_guidance: str
    backend: str


@runtime_checkable
class ProviderAdapter(Protocol):
    @property
    def metadata(self) -> ProviderMetadata: ...


@runtime_checkable
class LLMProvider(ProviderAdapter, Protocol):
    def verify_connection(
        self,
        *,
        model: str,
        base_url: str | None,
        api_key: str | None,
        stream: bool,
        check_vision: bool,
        environ: dict[str, str],
    ) -> LLMVerificationResult: ...

    def prepare_for_media_run(self, *, base_url: str | None) -> None: ...

    def run_action(
        self,
        action_id: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
    ) -> ProviderActionResult: ...


@runtime_checkable
class MediaEngineProvider(ProviderAdapter, Protocol):
    def build_headers(
        self,
        config: dict[str, Any],
        secrets: dict[str, str],
    ) -> dict[str, str]: ...

    def lease_client(
        self,
        project: Any,
        *,
        config: dict[str, Any],
        secrets: dict[str, str],
        demo_mode: bool = False,
    ) -> Any: ...


@runtime_checkable
class AudioAnalysisProvider(ProviderAdapter, Protocol):
    def analyze_audio(
        self,
        *,
        mix_path: Path,
        vocals_path: Path | None,
        draft_lyrics: str,
        tempo_bpm: float | None,
        base_url: str,
        model: str,
        api_key: str,
        vocal_register_hint: str | None = None,
        http_client_factory: Any = None,
        audio_encoder: Any = None,
    ) -> AudioAnalysisResult | None: ...


@runtime_checkable
class TranscriptionProvider(ProviderAdapter, Protocol):
    def allowed_models(self) -> frozenset[str]: ...

    def default_model(self) -> str: ...
