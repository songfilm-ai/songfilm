# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""BYOK ComfyUI media engine adapter."""

from __future__ import annotations

import base64
from typing import Any

from mvdirector.comfy.provider import StaticComfyProvider

from songfilm_api.core.providers import ConfigFieldSchema, ProviderMetadata, SelectOption

COMFYUI_METADATA = ProviderMetadata(
    id="comfyui",
    display_name="ComfyUI Server",
    capability="media_engine",
    description="Connect a local, LAN, or remote ComfyUI workflow server.",
    is_local=True,
    uses_base_url=True,
    default_base_url_placeholder="http://127.0.0.1:8188",
    config_fields=(
        ConfigFieldSchema(
            key="base_url",
            label="Default Render Server URL",
            field_type="url",
            placeholder="http://127.0.0.1:8188 (or LAN / cloud HTTPS URL)",
            legacy_key="comfy_url",
        ),
        ConfigFieldSchema(
            key="allowed_hosts",
            label="Allowed LAN / Remote Hosts (comma-separated)",
            field_type="string_list",
            placeholder="192.168.1.50, .ts.net, host.docker.internal",
            hint="Add private LAN or Tailscale IPs/domains here to allow remote render servers.",
            legacy_key="allowed_comfy_hosts",
        ),
        ConfigFieldSchema(
            key="auth_type",
            label="Server Authentication",
            field_type="select",
            default="none",
            options=(
                SelectOption("none", "None (open / local)"),
                SelectOption("basic", "Login & Password (HTTP Basic Auth)"),
                SelectOption("bearer", "Bearer Token (Authorization: Bearer)"),
                SelectOption("header", "Custom Header (e.g. X-API-Key)"),
            ),
            legacy_key="comfy_auth_type",
        ),
        ConfigFieldSchema(
            key="username",
            label="Username",
            field_type="text",
            placeholder="username",
            visible_when={"auth_type": "basic"},
            legacy_key="comfy_username",
        ),
        ConfigFieldSchema(
            key="password",
            label="Password",
            field_type="secret",
            placeholder="Server password",
            visible_when={"auth_type": "basic"},
            legacy_key="comfy_password",
            legacy_has_key="has_comfy_password",
        ),
        ConfigFieldSchema(
            key="token",
            label="Bearer Token",
            field_type="secret",
            placeholder="eyJ... or proxy token",
            visible_when={"auth_type": "bearer"},
            legacy_key="comfy_token",
            legacy_has_key="has_comfy_token",
        ),
        ConfigFieldSchema(
            key="header_name",
            label="Header Name",
            field_type="text",
            placeholder="X-API-Key",
            default="X-API-Key",
            visible_when={"auth_type": "header"},
            legacy_key="comfy_header_name",
        ),
        ConfigFieldSchema(
            key="header_token",
            label="Header Value / Key",
            field_type="secret",
            placeholder="API key value",
            visible_when={"auth_type": "header"},
        ),
        ConfigFieldSchema(
            key="cloud_api_key",
            label="Comfy.org API Key (Optional — Cloud API Nodes)",
            field_type="secret",
            placeholder="comfyui-...",
            hint=(
                "Forwarded in POST /prompt extra_data.api_key_comfy_org "
                "for ComfyUI cloud API nodes."
            ),
            env_var="COMFY_ORG_API_KEY",
            legacy_key="comfy_org_api_key",
            legacy_has_key="has_comfy_org_api_key",
            legacy_env_key="env_comfy_org_api_key",
        ),
    ),
)


class ComfyUIMediaAdapter:
    """MediaEngineProvider implementation for ComfyUI."""

    @property
    def metadata(self) -> ProviderMetadata:
        return COMFYUI_METADATA

    def build_headers(
        self,
        config: dict[str, Any],
        secrets: dict[str, str],
    ) -> dict[str, str]:
        auth_type = str(config.get("auth_type") or "none")
        if auth_type == "basic":
            username = str(config.get("username") or "").strip()
            if not username:
                return {}
            password = str(secrets.get("password") or "")
            raw_pair = f"{username}:{password}".encode()
            encoded = base64.b64encode(raw_pair).decode("ascii")
            return {"Authorization": f"Basic {encoded}"}
        if auth_type == "bearer":
            token = str(secrets.get("token") or "").strip()
            if not token:
                return {}
            return {"Authorization": f"Bearer {token}"}
        if auth_type == "header":
            header_name = str(config.get("header_name") or "").strip()
            token = str(secrets.get("header_token") or secrets.get("token") or "").strip()
            if not header_name or not token:
                return {}
            return {header_name: token}
        return {}

    def resolve_provider(self, *, demo_mode: bool = False) -> Any:
        from songfilm_api.adapters.media_local_gguf import (
            LocalLtxGgufComfyProvider,
            local_ltx_gguf_enabled,
        )
        from songfilm_api.config import get_settings

        if not demo_mode and local_ltx_gguf_enabled(get_settings()):
            return LocalLtxGgufComfyProvider()
        return StaticComfyProvider()

    def lease_client(
        self,
        project: Any,
        *,
        config: dict[str, Any],
        secrets: dict[str, str],
        demo_mode: bool = False,
    ) -> Any:
        return self.resolve_provider(demo_mode=demo_mode).lease(project)

    def preferred_size_multiple(
        self,
        class_types_by_role: dict[str, set[str]],
        workflows: dict[str, str],
    ) -> int | None:
        return detect_ltx_size_multiple(class_types_by_role, workflows)

    def default_audio_vae_offset(self, lipsync_workflow: str) -> float | None:
        return 0.046 if "ltx" in lipsync_workflow.lower() else None


def detect_ltx_size_multiple(
    class_types_by_role: dict[str, set[str]], workflows: dict[str, str]
) -> int | None:
    """Return 64 when configured ComfyUI workflows use LTX nodes, else None."""
    uses_ltx = any(
        ct.upper().startswith("LTX")
        for role in ("i2v", "lipsync")
        for ct in class_types_by_role.get(role, set())
    )
    return 64 if uses_ltx else None


def is_joint_av_lipsync_workflow(lipsync_workflow: str, class_types: set[str]) -> bool:
    """Return True when the configured lipsync workflow is an LTX joint audio-video workflow."""
    return "ltx" in lipsync_workflow.lower() or any("LTXV" in ct for ct in class_types)
