# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Shared verification helper for mvdirector-backed BYOK LLM adapters."""

from __future__ import annotations

from typing import Any

from mvdirector import api as mvd_api
from mvdirector.config import LLMConfig

from songfilm_api.config import redact_data_paths
from songfilm_api.core.providers import (
    LLMVerificationResult,
    ProviderActionResult,
    ProviderMetadata,
)


class MvdBackedLLMAdapter:
    """Base BYOK adapter delegating LLM verification to ``mvdirector.api.verify_llm_config``."""

    def __init__(self, metadata: ProviderMetadata) -> None:
        self._metadata = metadata

    @property
    def metadata(self) -> ProviderMetadata:
        return self._metadata

    def verify_connection(
        self,
        *,
        model: str,
        base_url: str | None,
        api_key: str | None,
        stream: bool,
        check_vision: bool,
        environ: dict[str, str],
    ) -> LLMVerificationResult:
        env = dict(environ)
        provider_id = self._metadata.id
        api_key_env: str | None = None

        secret_field = next(
            (f for f in self._metadata.config_fields if f.field_type == "secret" and f.env_var),
            None,
        )
        if secret_field is not None and secret_field.env_var:
            if api_key and api_key.strip():
                env[secret_field.env_var] = api_key.strip()
                if self._metadata.requires_base_url:
                    api_key_env = secret_field.env_var
                for alt in secret_field.alt_env_vars:
                    env.pop(alt, None)
            elif self._metadata.requires_base_url and env.get(secret_field.env_var):
                api_key_env = secret_field.env_var

        if not self._metadata.requires_base_url:
            env.pop("MVD_LLM_URL", None)

        try:
            llm_cfg = LLMConfig(
                enabled=True,
                provider=provider_id,  # type: ignore[arg-type]
                model=model,
                base_url=base_url,
                api_key_env=api_key_env,
                stream=stream,
                timeout_seconds=30.0,
            )
            check = mvd_api.verify_llm_config(
                llm_cfg,
                check_vision=check_vision,
                environ=env,
            )
        except Exception as exc:
            return LLMVerificationResult(
                ok=False,
                provider=provider_id,
                model=model,
                json_detail=redact_data_paths(str(exc)),
                json_error_kind="error",
            )

        vision_ok = not check_vision or check.vision == "ok"
        return LLMVerificationResult(
            ok=bool(check.json_ok and vision_ok),
            provider=provider_id,
            model=model,
            json_ok=check.json_ok,
            json_detail=redact_data_paths(check.json_detail),
            json_error_kind=check.json_error_kind,
            json_seconds=round(check.json_seconds, 2),
            vision=check.vision,
            vision_detail=redact_data_paths(check.vision_detail),
            vision_error_kind=check.vision_error_kind,
            vision_seconds=round(check.vision_seconds, 2),
        )

    def prepare_for_media_run(self, *, base_url: str | None) -> None:
        return None

    def run_action(
        self,
        action_id: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
    ) -> ProviderActionResult:
        return ProviderActionResult(
            ok=False,
            detail=f"Action '{action_id}' is not supported by provider '{self._metadata.id}'.",
        )
