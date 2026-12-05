# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""BYOK Anthropic LLM adapter."""

from __future__ import annotations

from songfilm_api.adapters._mvd_llm import MvdBackedLLMAdapter
from songfilm_api.core.providers import ConfigFieldSchema, ProviderMetadata

ANTHROPIC_METADATA = ProviderMetadata(
    id="anthropic",
    display_name="Anthropic (Claude)",
    capability="llm",
    description="BYOK Anthropic API adapter.",
    is_local=False,
    uses_base_url=False,
    model_placeholder="claude-sonnet-4-20250514",
    supports_streaming=False,
    supports_vision=True,
    supports_audio=False,
    official_origin=("https", "api.anthropic.com", 443),
    config_fields=(
        ConfigFieldSchema(
            key="api_key",
            label="Anthropic API Key",
            field_type="secret",
            required=True,
            placeholder="sk-ant-...",
            env_var="ANTHROPIC_API_KEY",
            legacy_key="anthropic_api_key",
            legacy_has_key="has_anthropic_api_key",
            legacy_env_key="env_anthropic_api_key",
        ),
    ),
)


class AnthropicLLMAdapter(MvdBackedLLMAdapter):
    def __init__(self) -> None:
        super().__init__(ANTHROPIC_METADATA)
