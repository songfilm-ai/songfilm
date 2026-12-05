# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Local/LAN Ollama LLM adapter."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

import httpx
from mvdirector import setup as mvd_setup

from songfilm_api.adapters._mvd_llm import MvdBackedLLMAdapter
from songfilm_api.config import redact_data_paths
from songfilm_api.core.providers import (
    ConfigFieldSchema,
    ProviderActionResult,
    ProviderActionSchema,
    ProviderMetadata,
)

logger = logging.getLogger(__name__)

DEFAULT_OLLAMA_BASE_URL = mvd_setup.DEFAULT_OLLAMA_URL

OLLAMA_METADATA = ProviderMetadata(
    id="ollama",
    display_name="Ollama (local / LAN)",
    capability="llm",
    description="Self-hosted Ollama server on localhost or LAN.",
    is_local=True,
    uses_base_url=True,
    requires_base_url=False,
    default_base_url_placeholder=DEFAULT_OLLAMA_BASE_URL,
    model_placeholder="gemma3:12b",
    supports_streaming=False,
    supports_vision=True,
    supports_audio=False,
    actions=(
        ProviderActionSchema(
            id="pull_model",
            label="Pull Model",
            description="Download a model tag onto the configured Ollama server.",
            input_fields=(
                ConfigFieldSchema(
                    key="model",
                    label="Model Tag",
                    field_type="text",
                    required=True,
                    placeholder="model:tag",
                ),
            ),
        ),
    ),
)


def unload_local_ollama_models(ollama_base_url: str) -> None:
    """Ask a local Ollama server to evict loaded models so GPU/unified RAM is free."""
    base = ollama_base_url.strip().rstrip("/")
    if not base:
        return
    if base.endswith("/v1"):
        base = base[:-3]
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in (
        "127.0.0.1",
        "localhost",
        "::1",
    ):
        return
    try:
        with httpx.Client(timeout=5.0) as client:
            ps = client.get(f"{base}/api/ps")
            if ps.status_code != 200:
                return
            models = ps.json().get("models") or []
            for entry in models:
                name = entry.get("name") or entry.get("model")
                if not name:
                    continue
                client.post(
                    f"{base}/api/generate",
                    json={"model": name, "prompt": "", "keep_alive": 0},
                )
                logger.info("Evicted local Ollama model %s before render run", name)
    except Exception as exc:
        logger.debug("Skipping local Ollama model eviction (%s): %s", base, exc)


class OllamaLLMAdapter(MvdBackedLLMAdapter):
    def __init__(self) -> None:
        super().__init__(OLLAMA_METADATA)

    def prepare_for_media_run(self, *, base_url: str | None) -> None:
        unload_local_ollama_models(base_url or DEFAULT_OLLAMA_BASE_URL)

    def run_action(
        self,
        action_id: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
    ) -> ProviderActionResult:
        if action_id != "pull_model":
            return super().run_action(action_id, payload, base_url=base_url)
        model = str(payload.get("model") or "").strip()
        if not model:
            return ProviderActionResult(ok=False, detail="Model name cannot be blank.")
        target_url = (base_url or DEFAULT_OLLAMA_BASE_URL).strip()
        ok, detail = mvd_setup.pull_ollama_model(model, base_url=target_url)
        return ProviderActionResult(
            ok=ok,
            detail=redact_data_paths(detail),
            data={"model": model},
        )
