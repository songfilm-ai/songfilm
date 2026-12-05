# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Lightweight capability-based provider registry.

Adapters register themselves at startup (via ``songfilm_api.adapters`` or external
plugins). Core code queries this registry exclusively by capability and ``provider_id``.
"""

from __future__ import annotations

import importlib
import logging
import threading
from typing import Any

from songfilm_api.core.providers import (
    ConfigFieldSchema,
    ProviderAdapter,
    ProviderCapability,
)

logger = logging.getLogger(__name__)


class ProviderRegistry:
    """Thread-safe registry of BYOK provider adapters indexed by capability and ID."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._adapters: dict[ProviderCapability, dict[str, ProviderAdapter]] = {
            "llm": {},
            "media_engine": {},
            "transcription": {},
            "audio_analysis": {},
        }

    def register(self, adapter: ProviderAdapter) -> None:
        meta = adapter.metadata
        with self._lock:
            bucket = self._adapters.setdefault(meta.capability, {})
            bucket[meta.id] = adapter

    def unregister(self, capability: ProviderCapability, provider_id: str) -> None:
        with self._lock:
            bucket = self._adapters.get(capability)
            if bucket is not None:
                bucket.pop(provider_id, None)

    def get(self, capability: ProviderCapability, provider_id: str) -> ProviderAdapter | None:
        with self._lock:
            return self._adapters.get(capability, {}).get(provider_id)

    def find_by_id(self, provider_id: str) -> ProviderAdapter | None:
        with self._lock:
            for bucket in self._adapters.values():
                if provider_id in bucket:
                    return bucket[provider_id]
        return None

    def list_adapters(self, capability: ProviderCapability | None = None) -> list[ProviderAdapter]:
        with self._lock:
            if capability is not None:
                return list(self._adapters.get(capability, {}).values())
            result: list[ProviderAdapter] = []
            for bucket in self._adapters.values():
                result.extend(bucket.values())
            return result

    def ids(self, capability: ProviderCapability) -> frozenset[str]:
        with self._lock:
            return frozenset(self._adapters.get(capability, {}).keys())

    def first(self, capability: ProviderCapability) -> ProviderAdapter | None:
        with self._lock:
            bucket = self._adapters.get(capability, {})
            return next(iter(bucket.values()), None)

    def list_schemas(self, capability: ProviderCapability | None = None) -> list[dict[str, Any]]:
        return [adapter.metadata.to_dict() for adapter in self.list_adapters(capability)]

    def managed_secret_fields(
        self,
    ) -> list[tuple[str, ConfigFieldSchema]]:
        """Return ``(provider_id, field_schema)`` for every registered secret field."""
        out: list[tuple[str, ConfigFieldSchema]] = []
        for adapter in self.list_adapters():
            pid = adapter.metadata.id
            for field_schema in adapter.metadata.config_fields:
                if field_schema.field_type == "secret":
                    out.append((pid, field_schema))
        return out

    def legacy_field_map(
        self,
    ) -> dict[str, tuple[str, ConfigFieldSchema]]:
        """Map legacy flat field names to ``(provider_id, field_schema)``."""
        mapping: dict[str, tuple[str, ConfigFieldSchema]] = {}
        for adapter in self.list_adapters():
            pid = adapter.metadata.id
            for field_schema in adapter.metadata.config_fields:
                if field_schema.legacy_key:
                    mapping[field_schema.legacy_key] = (pid, field_schema)
        return mapping


_registry_lock = threading.RLock()
_registry: ProviderRegistry | None = None


def _discover_builtin_adapters(registry: ProviderRegistry) -> None:
    """Dynamically load the optional ``songfilm_api.adapters`` package if installed."""
    try:
        mod = importlib.import_module("songfilm_api.adapters")
    except ModuleNotFoundError:
        return
    registrar = getattr(mod, "register_builtin_adapters", None)
    if callable(registrar):
        registrar(registry)


def get_provider_registry() -> ProviderRegistry:
    """Return the process-wide provider registry, discovering adapters on first access."""
    global _registry
    with _registry_lock:
        if _registry is None:
            reg = ProviderRegistry()
            _discover_builtin_adapters(reg)
            _registry = reg
        return _registry


def set_provider_registry(registry: ProviderRegistry | None) -> None:
    """Override the process-wide provider registry (primarily for tests)."""
    global _registry
    with _registry_lock:
        _registry = registry
