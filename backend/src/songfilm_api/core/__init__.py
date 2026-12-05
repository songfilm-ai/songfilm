# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Model-agnostic core provider interfaces and registry."""

from songfilm_api.core.providers import (
    AudioAnalysisProvider,
    AudioAnalysisResult,
    ConfigFieldSchema,
    FieldType,
    LLMProvider,
    LLMVerificationResult,
    MediaEngineProvider,
    ProviderActionResult,
    ProviderActionSchema,
    ProviderAdapter,
    ProviderCapability,
    ProviderMetadata,
    SelectOption,
    TranscriptionProvider,
)
from songfilm_api.core.registry import (
    ProviderRegistry,
    get_provider_registry,
    set_provider_registry,
)

__all__ = [
    "AudioAnalysisProvider",
    "AudioAnalysisResult",
    "ConfigFieldSchema",
    "FieldType",
    "LLMProvider",
    "LLMVerificationResult",
    "MediaEngineProvider",
    "ProviderActionResult",
    "ProviderActionSchema",
    "ProviderAdapter",
    "ProviderCapability",
    "ProviderMetadata",
    "ProviderRegistry",
    "SelectOption",
    "TranscriptionProvider",
    "get_provider_registry",
    "set_provider_registry",
]
