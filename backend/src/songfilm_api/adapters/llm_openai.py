# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""BYOK OpenAI LLM adapter."""

from __future__ import annotations

from songfilm_api.adapters._mvd_llm import MvdBackedLLMAdapter
from songfilm_api.core.providers import ConfigFieldSchema, ProviderMetadata

OPENAI_METADATA = ProviderMetadata(
    id="openai",
    display_name="OpenAI",
    capability="llm",
    description="BYOK OpenAI API adapter.",
    is_local=False,
    uses_base_url=False,
    model_placeholder="gpt-4o",
    supports_streaming=True,
    supports_vision=True,
    supports_audio=True,
    official_origin=("https", "api.openai.com", 443),
    config_fields=(
        ConfigFieldSchema(
            key="api_key",
            label="OpenAI API Key",
            field_type="secret",
            required=True,
            placeholder="sk-...",
            env_var="OPENAI_API_KEY",
            legacy_key="openai_api_key",
            legacy_has_key="has_openai_api_key",
            legacy_env_key="env_openai_api_key",
        ),
    ),
)


class OpenAILLMAdapter(MvdBackedLLMAdapter):
    def __init__(self) -> None:
        super().__init__(OPENAI_METADATA)
