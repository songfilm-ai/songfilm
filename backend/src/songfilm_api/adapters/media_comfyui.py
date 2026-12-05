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
            key="header_name",
            label="Header Name",
            field_type="text",
            placeholder="X-API-Key",
            default="X-API-Key",
            visible_when={"auth_type": "header"},
            legacy_key="comfy_header_name",
        ),
        ConfigFieldSchema(
            key="token",
            label="Bearer Token / Header Value",
            field_type="secret",
            placeholder="eyJ..., proxy token, or API key value",
            visible_when={"auth_type": ("bearer", "header")},
            legacy_key="comfy_token",
            legacy_has_key="has_comfy_token",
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
        from songfilm_api.studio_settings import (
            _FORBIDDEN_AUTH_HEADER_NAMES,
            _HEADER_NAME_RE,
        )

        auth_type = str(config.get("auth_type") or "none")
        if auth_type == "basic":
            username = str(config.get("username") or "").strip()
            if (
                not username
                or ":" in username
                or any(ord(c) < 32 or ord(c) == 127 for c in username)
            ):
                return {}
            password = str(secrets.get("password") or "")
            if any(ord(c) < 32 or ord(c) == 127 for c in password):
                return {}
            raw_pair = f"{username}:{password}".encode()
            encoded = base64.b64encode(raw_pair).decode("ascii")
            return {"Authorization": f"Basic {encoded}"}
        if auth_type == "bearer":
            token = str(secrets.get("token") or "").strip()
            if not token or any(ord(c) < 32 or ord(c) == 127 for c in token):
                return {}
            return {"Authorization": f"Bearer {token}"}
        if auth_type == "header":
            header_name = str(config.get("header_name") or "").strip() or "X-API-Key"
            token = str(secrets.get("token") or "").strip()
            if (
                not token
                or not _HEADER_NAME_RE.match(header_name)
                or header_name.lower() in _FORBIDDEN_AUTH_HEADER_NAMES
                or any(ord(c) < 32 or ord(c) == 127 for c in token)
            ):
                return {}
            return {header_name: token}
        return {}

    def resolve_provider(self, *, demo_mode: bool = False) -> Any:
        from songfilm_api.adapters.media_local_gguf import LocalGgufComfyProvider
        from songfilm_api.config import get_settings

        if not demo_mode and get_settings().local_gguf:
            return LocalGgufComfyProvider()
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
