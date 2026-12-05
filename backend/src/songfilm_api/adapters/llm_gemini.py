# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""BYOK Google Gemini LLM adapter."""

from __future__ import annotations

from songfilm_api.adapters._mvd_llm import MvdBackedLLMAdapter
from songfilm_api.core.providers import ConfigFieldSchema, ProviderMetadata

GEMINI_METADATA = ProviderMetadata(
    id="gemini",
    display_name="Google Gemini",
    capability="llm",
    description="BYOK Google Gemini API adapter with vision and native audio support.",
    is_local=False,
    uses_base_url=False,
    model_placeholder="gemini-2.5-flash",
    supports_streaming=False,
    supports_vision=True,
    supports_audio=True,
    official_origin=("https", "generativelanguage.googleapis.com", 443),
    config_fields=(
        ConfigFieldSchema(
            key="api_key",
            label="Google Gemini API Key",
            field_type="secret",
            required=True,
            placeholder="AIza...",
            env_var="GEMINI_API_KEY",
            alt_env_vars=("GOOGLE_API_KEY",),
            legacy_key="gemini_api_key",
            legacy_has_key="has_gemini_api_key",
            legacy_env_key="env_gemini_api_key",
        ),
    ),
)


class GeminiLLMAdapter(MvdBackedLLMAdapter):
    def __init__(self) -> None:
        super().__init__(GEMINI_METADATA)
