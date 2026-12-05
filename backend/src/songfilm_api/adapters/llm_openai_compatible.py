# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""BYOK OpenAI-compatible HTTP LLM adapter."""

from __future__ import annotations

from songfilm_api.adapters._mvd_llm import MvdBackedLLMAdapter
from songfilm_api.core.providers import ConfigFieldSchema, ProviderMetadata

OPENAI_COMPATIBLE_METADATA = ProviderMetadata(
    id="openai_compatible",
    display_name="OpenAI-Compatible",
    capability="llm",
    description="Generic OpenAI-compatible HTTP endpoint (self-hosted or custom router).",
    is_local=False,
    uses_base_url=True,
    requires_base_url=True,
    default_base_url_placeholder="http://127.0.0.1:1234/v1",
    model_placeholder="model-name",
    supports_streaming=True,
    supports_vision=True,
    supports_audio=False,
    config_fields=(
        ConfigFieldSchema(
            key="api_key",
            label="OpenAI-Compatible API Key",
            field_type="secret",
            required=False,
            placeholder="Optional server / router key",
            env_var="MVD_LLM_KEY",
            legacy_key="openai_compatible_api_key",
            legacy_has_key="has_openai_compatible_api_key",
            legacy_env_key="env_openai_compatible_api_key",
        ),
    ),
)


class OpenAICompatibleLLMAdapter(MvdBackedLLMAdapter):
    def __init__(self) -> None:
        super().__init__(OPENAI_COMPATIBLE_METADATA)
