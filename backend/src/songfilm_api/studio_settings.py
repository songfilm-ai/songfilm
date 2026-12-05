# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Studio-wide connection defaults and generic BYOK credential store.

Stores non-sensitive provider configuration (``provider_configs[provider_id]``),
role selections (primary LLM, vision QC LLM, audio LLM), and write-only secrets
(``provider_secrets[provider_id][field_key]``) in
``<SONGFILM_DATA_DIR>/studio_settings.json`` with ``0o600`` permissions on POSIX.

Secrets are never returned over HTTP (API responses expose boolean presence flags
only) and are never persisted into per-project ``project.yaml`` files.

All vendor-specific field definitions, environment variable mappings, and
backwards-compatible legacy key aliases are discovered dynamically from
:func:`songfilm_api.core.registry.get_provider_registry`.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import socket
import tempfile
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException, status

from songfilm_api.config import get_settings
from songfilm_api.core.providers import MediaEngineProvider, TranscriptionProvider
from songfilm_api.core.registry import get_provider_registry

MediaAuthType = Literal["none", "bearer", "basic", "header"]
ComfyAuthType = MediaAuthType  # Backwards-compatible type alias.
LlmProviderType = str
AudioListenMode = Literal["auto", "always", "never"]
_VALID_AUDIO_LISTEN_MODES: frozenset[str] = frozenset({"auto", "always", "never"})

_STUDIO_SETTINGS_FILENAME = "studio_settings.json"
_LOCK = threading.RLock()

_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,127}$")
_FORBIDDEN_AUTH_HEADER_NAMES = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "upgrade",
        "te",
        "trailer",
        "proxy-connection",
        "proxy-authenticate",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "origin",
        "referer",
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
    }
)
_MAX_STUDIO_SETTINGS_BYTES = 256 * 1024
_HOST_ENTRY_RE = re.compile(r"^\.?[A-Za-z0-9][A-Za-z0-9.:-]{0,252}$")
# Cloud instance-metadata endpoints (AWS/GCP/Azure/Alibaba/OCI). These are never a legitimate
# render or LLM server and are blocked even for allowlisted / loopback-permitted URLs.
_METADATA_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
    }
)
_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)
_BLOCKED_METADATA_HOSTS = frozenset({*_METADATA_HOSTNAMES, *(str(ip) for ip in _METADATA_IPS)})

# Snapshot of original process environment values before studio settings overlay them,
# so clearing a secret in the UI cleanly restores whatever the host shell provided.
_ORIGINAL_ENV: dict[str, str | None] = {}


def valid_llm_providers() -> frozenset[str]:
    """Return the set of currently registered LLM provider IDs."""
    return get_provider_registry().ids("llm")


def default_llm_provider() -> str:
    """Return the first registered LLM provider ID, or empty string if none registered."""
    first = get_provider_registry().first("llm")
    return first.metadata.id if first is not None else ""


def default_media_engine_id() -> str:
    """Return the first registered media engine provider ID, or empty string if none."""
    first = get_provider_registry().first("media_engine")
    return first.metadata.id if first is not None else ""


def allowed_transcription_models() -> frozenset[str]:
    """Return the union of allowed models from registered transcription providers."""
    allowed: set[str] = set()
    for adapter in get_provider_registry().list_adapters("transcription"):
        if isinstance(adapter, TranscriptionProvider):
            allowed.update(adapter.allowed_models())
    return frozenset(allowed)


def _unwrap_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Return ``ip_obj`` plus any IPv4 address embedded in it (mapped, 6to4, Teredo)."""
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip_obj]
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            found.append(ip_obj.ipv4_mapped)
        if ip_obj.sixtofour is not None:
            found.append(ip_obj.sixtofour)
        if ip_obj.teredo is not None:
            found.extend(ip_obj.teredo)
    return found


def is_metadata_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for cloud metadata IPs and any link-local address (169.254/16, fe80::/10)."""
    return any(
        candidate in _METADATA_IPS or candidate.is_link_local for candidate in _unwrap_ip(ip_obj)
    )


def _normalize_host(host: str) -> str:
    return host.strip().strip("[]").rstrip(".").lower()


def _numeric_host_ips(
    host: str,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Parse ``host`` as an IP literal, including legacy forms (``2852039166``, ``0xa9fea9fe``)."""
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, flags=socket.AI_NUMERICHOST)
    except (OSError, UnicodeError):
        return []
    parsed: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        try:
            parsed.append(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
        except ValueError:
            continue
    return parsed


def is_metadata_host(host: str, *, resolve: bool = False) -> bool:
    """True when ``host`` names a cloud metadata endpoint in any spelling."""
    name = _normalize_host(host)
    if not name:
        return False
    if name in _METADATA_HOSTNAMES:
        return True
    numeric = _numeric_host_ips(name)
    if numeric:
        return any(is_metadata_ip(ip) for ip in numeric)
    if not resolve:
        return False
    try:
        infos = socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    for info in infos:
        try:
            resolved = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        if is_metadata_ip(resolved):
            return True
    return False


_CORE_STUDIO_FIELDS = frozenset(
    {
        "provider_configs",
        "provider_secrets",
        "media_engine_id",
        "llm_provider",
        "llm_model",
        "llm_base_url",
        "llm_stream",
        "llm_max_tokens",
        "qc_llm_provider",
        "qc_llm_model",
        "qc_llm_base_url",
        "qc_llm_stream",
        "audio_listen",
        "audio_llm_provider",
        "audio_llm_model",
        "audio_llm_base_url",
        "audio_llm_stream",
        "still_price_usd",
        "video_price_per_second_usd",
    }
)


@dataclass
class StudioSettings:
    """Provider-keyed studio configuration and write-only BYOK credentials."""

    provider_configs: dict[str, dict[str, Any]] = field(default_factory=dict)
    provider_secrets: dict[str, dict[str, str]] = field(default_factory=dict, repr=False)
    media_engine_id: str = field(default_factory=default_media_engine_id)

    llm_provider: str = field(default_factory=default_llm_provider)
    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_stream: bool = False
    llm_max_tokens: int | None = None
    qc_llm_provider: str | None = None
    qc_llm_model: str | None = None
    qc_llm_base_url: str | None = None
    qc_llm_stream: bool = False
    audio_listen: AudioListenMode = "auto"
    audio_llm_provider: str | None = None
    audio_llm_model: str | None = None
    audio_llm_base_url: str | None = None
    audio_llm_stream: bool = False
    still_price_usd: float | None = None
    video_price_per_second_usd: float | None = None

    def get_config(self, provider_id: str, key: str, default: Any = None) -> Any:
        return self.provider_configs.get(provider_id, {}).get(key, default)

    def set_config(self, provider_id: str, key: str, value: Any) -> None:
        bucket = self.provider_configs.setdefault(provider_id, {})
        if value is None or value == "" or value == []:
            bucket.pop(key, None)
        else:
            bucket[key] = value

    def get_secret(self, provider_id: str, key: str = "api_key") -> str | None:
        val = self.provider_secrets.get(provider_id, {}).get(key)
        return val if isinstance(val, str) and val.strip() else None

    def set_secret(self, provider_id: str, key: str, value: str | None) -> None:
        bucket = self.provider_secrets.setdefault(provider_id, {})
        if value is None or not str(value).strip():
            bucket.pop(key, None)
        else:
            bucket[key] = str(value).strip()

    def active_media_engine_id(self) -> str:
        return self.media_engine_id or default_media_engine_id()

    def active_media_base_url(self) -> str | None:
        pid = self.active_media_engine_id()
        if not pid:
            return None
        val = self.get_config(pid, "base_url")
        return val if isinstance(val, str) and val.strip() else None

    def active_media_secret(self, key: str) -> str | None:
        pid = self.active_media_engine_id()
        return self.get_secret(pid, key) if pid else None

    def active_transcription_model(self) -> str | None:
        adapter = get_provider_registry().first("transcription")
        if adapter is None:
            return None
        val = self.get_config(adapter.metadata.id, "model")
        return val if isinstance(val, str) and val.strip() else None

    def __getattr__(self, name: str) -> Any:
        # Dynamic backwards-compatible read access for adapter-declared legacy flat keys.
        legacy_map = get_provider_registry().legacy_field_map()
        if name in legacy_map:
            provider_id, field_schema = legacy_map[name]
            if field_schema.field_type == "secret":
                return self.get_secret(provider_id, field_schema.key)
            default = [] if field_schema.field_type == "string_list" else field_schema.default
            val = self.get_config(provider_id, field_schema.key, default)
            if field_schema.field_type == "string_list" and not isinstance(val, list):
                return []
            return val
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _CORE_STUDIO_FIELDS or name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        legacy_map = get_provider_registry().legacy_field_map()
        if name in legacy_map:
            provider_id, field_schema = legacy_map[name]
            if field_schema.field_type == "secret":
                self.set_secret(provider_id, field_schema.key, value)
            else:
                self.set_config(provider_id, field_schema.key, value)
            return
        object.__setattr__(self, name, value)

    def to_storage_dict(self) -> dict[str, Any]:
        """Serialize to JSON-safe dict (generic provider-keyed structure)."""
        return {
            "provider_configs": self.provider_configs,
            "provider_secrets": self.provider_secrets,
            "media_engine_id": self.media_engine_id,
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "llm_base_url": self.llm_base_url,
            "llm_stream": self.llm_stream,
            "llm_max_tokens": self.llm_max_tokens,
            "qc_llm_provider": self.qc_llm_provider,
            "qc_llm_model": self.qc_llm_model,
            "qc_llm_base_url": self.qc_llm_base_url,
            "qc_llm_stream": self.qc_llm_stream,
            "audio_listen": self.audio_listen,
            "audio_llm_provider": self.audio_llm_provider,
            "audio_llm_model": self.audio_llm_model,
            "audio_llm_base_url": self.audio_llm_base_url,
            "audio_llm_stream": self.audio_llm_stream,
            "still_price_usd": self.still_price_usd,
            "video_price_per_second_usd": self.video_price_per_second_usd,
        }


def _settings_path() -> Path:
    return get_settings().data_dir / _STUDIO_SETTINGS_FILENAME


_BIDI_CONTROL_CHARS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _reject_control_chars(value: str, field_name: str) -> str:
    if any(
        ord(ch) < 32
        or 0x7F <= ord(ch) <= 0x9F
        or ch in ("\u2028", "\u2029")
        or ch in _BIDI_CONTROL_CHARS
        for ch in value
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{field_name} must not contain control or bidi override characters.",
        )
    return value


def validate_llm_model_name(raw: str, field_name: str = "llm_model") -> str:
    """Reject control/bidi characters (including \\r/\\n/\\x85) then strip an LLM model name."""
    return _reject_control_chars(raw, field_name).strip()


MAX_PRICE_USD = 10_000.0


def validate_optional_transcription_model(value: str | None) -> str | None:
    """Validate an optional transcription model against registered transcription providers."""
    if value is None:
        return None
    cleaned = _reject_control_chars(value, "transcription_model").strip()
    if not cleaned:
        return None
    allowed = allowed_transcription_models()
    if allowed and cleaned not in allowed:
        allowed_str = ", ".join(sorted(allowed))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"transcription model must be one of: {allowed_str}.",
        )
    return cleaned


# Backwards-compatible alias.
validate_optional_whisper_model = validate_optional_transcription_model


def validate_optional_price_usd(value: Any, field_name: str) -> float | None:
    """Validate an optional non-negative finite USD price (rejecting booleans and huge values)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{field_name} must be a non-negative number.",
        )
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0 or numeric > MAX_PRICE_USD:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{field_name} must be a finite number between 0 and {MAX_PRICE_USD:g}.",
        )
    return numeric


def validate_header_name(name: str) -> str:
    cleaned = name.strip()
    if not _HEADER_NAME_RE.match(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="header_name must be a valid HTTP header name (letters, digits, hyphens).",
        )
    if cleaned.lower() in _FORBIDDEN_AUTH_HEADER_NAMES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"header_name '{cleaned}' is reserved and cannot be used for authentication.",
        )
    return cleaned


def validate_basic_auth_username(username: str) -> str:
    cleaned = _reject_control_chars(username, "username").strip()
    if ":" in cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Basic authentication username must not contain ':'.",
        )
    return cleaned


def validate_allowed_hosts(hosts: list[str]) -> list[str]:
    if len(hosts) > 32:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="allowed_hosts supports at most 32 entries.",
        )
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in hosts:
        item = raw.strip().lower()
        if not item:
            continue
        if not _HOST_ENTRY_RE.match(item):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid host entry '{raw}' in allowed_hosts.",
            )
        bare = item.lstrip(".")
        if is_metadata_host(bare):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Host '{bare}' is not permitted in allowed_hosts.",
            )
        if item not in seen:
            seen.add(item)
            cleaned.append(item)
    return cleaned


def url_origin(raw_url: str | None) -> tuple[str, str, int] | None:
    """Return ``(scheme, normalized_host, effective_port)`` for an http(s) URL, else ``None``."""
    if not raw_url or not raw_url.strip():
        return None
    try:
        parsed = urllib.parse.urlparse(raw_url.strip())
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    effective_port = port if port is not None else (443 if parsed.scheme == "https" else 80)
    return (parsed.scheme.lower(), _normalize_host(parsed.hostname), effective_port)


def same_url_origin(url_a: str | None, url_b: str | None) -> bool:
    """True iff both strings are valid http(s) URLs sharing the same scheme, host, and port."""
    origin_a = url_origin(url_a)
    origin_b = url_origin(url_b)
    return origin_a is not None and origin_a == origin_b


def validate_llm_base_url(raw_url: str) -> str:
    cleaned = _reject_control_chars(raw_url, "llm_base_url").strip()
    if "${" in cleaned or any(ch.isspace() for ch in cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "llm_base_url must not contain whitespace or environment variable placeholders."
            ),
        )
    try:
        parsed = urllib.parse.urlparse(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="llm_base_url is malformed (check host and port).",
        ) from exc
    if port == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="llm_base_url port must be between 1 and 65535.",
        )
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="llm_base_url must be a valid http:// or https:// URL.",
        )
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="llm_base_url must not contain embedded credentials.",
        )
    if parsed.query or parsed.fragment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="llm_base_url must not contain query parameters or fragments.",
        )
    normalized_host = _normalize_host(parsed.hostname)
    if not normalized_host:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="llm_base_url must specify a valid host.",
        )
    if not _numeric_host_ips(normalized_host):
        try:
            normalized_host.encode("idna")
        except UnicodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"llm_base_url host '{parsed.hostname}' is malformed.",
            ) from exc
    if is_metadata_host(parsed.hostname, resolve=True):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"llm_base_url host '{parsed.hostname}' is not permitted.",
        )
    return cleaned


def _from_dict(raw: dict[str, Any]) -> StudioSettings:
    def _opt_str(key: str) -> str | None:
        val = raw.get(key)
        return val if isinstance(val, str) and val.strip() else None

    valid_llms = valid_llm_providers()
    fallback_llm = default_llm_provider()
    provider_raw = raw.get("llm_provider", fallback_llm)
    provider = (
        provider_raw
        if isinstance(provider_raw, str) and (not valid_llms or provider_raw in valid_llms)
        else fallback_llm
    )

    def _opt_provider(key: str) -> str | None:
        val = raw.get(key)
        if isinstance(val, str) and val.strip() and (not valid_llms or val in valid_llms):
            return val
        return None

    audio_listen_raw = raw.get("audio_listen", "auto")
    audio_listen: AudioListenMode = (
        audio_listen_raw  # type: ignore[assignment]
        if isinstance(audio_listen_raw, str) and audio_listen_raw in _VALID_AUDIO_LISTEN_MODES
        else "auto"
    )

    def _opt_price(key: str) -> float | None:
        val = raw.get(key)
        if val is None or isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        numeric = float(val)
        return numeric if math.isfinite(numeric) and 0.0 <= numeric <= MAX_PRICE_USD else None

    def _opt_max_tokens(key: str) -> int | None:
        val = raw.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and 256 <= val <= 200000:
            return val
        return None

    provider_configs: dict[str, dict[str, Any]] = {}
    raw_cfgs = raw.get("provider_configs")
    if isinstance(raw_cfgs, dict):
        for pid, cfg in raw_cfgs.items():
            if isinstance(pid, str) and isinstance(cfg, dict):
                provider_configs[pid] = dict(cfg)

    provider_secrets: dict[str, dict[str, str]] = {}
    raw_secs = raw.get("provider_secrets")
    if isinstance(raw_secs, dict):
        for pid, secs in raw_secs.items():
            if isinstance(pid, str) and isinstance(secs, dict):
                cleaned_secs = {
                    k: v.strip()
                    for k, v in secs.items()
                    if isinstance(k, str) and isinstance(v, str) and v.strip()
                }
                if cleaned_secs:
                    provider_secrets[pid] = cleaned_secs

    # Migrate any legacy flat keys into provider_configs / provider_secrets dynamically.
    registry = get_provider_registry()
    legacy_map = registry.legacy_field_map()
    for legacy_key, (pid, field_schema) in legacy_map.items():
        if legacy_key not in raw or raw[legacy_key] is None:
            continue
        val = raw[legacy_key]
        if field_schema.field_type == "secret":
            if isinstance(val, str) and val.strip():
                provider_secrets.setdefault(pid, {})[field_schema.key] = val.strip()
        elif field_schema.field_type == "string_list":
            if isinstance(val, list):
                items = [h.strip().lower() for h in val if isinstance(h, str) and h.strip()]
                if items:
                    provider_configs.setdefault(pid, {})[field_schema.key] = items
        elif isinstance(val, str) and val.strip():
            provider_configs.setdefault(pid, {})[field_schema.key] = val.strip()

    # Sanitize persisted select-field values against registered adapter options.
    for adapter in registry.list_adapters():
        pid = adapter.metadata.id
        cfg = provider_configs.get(pid)
        if not cfg:
            continue
        for field_schema in adapter.metadata.config_fields:
            if field_schema.field_type == "select" and field_schema.key in cfg:
                valid_opts = {opt.value for opt in field_schema.options if opt.value}
                raw_val = cfg[field_schema.key]
                if not isinstance(raw_val, str) or (valid_opts and raw_val not in valid_opts):
                    cfg.pop(field_schema.key, None)

    media_engine_id = _opt_str("media_engine_id") or default_media_engine_id()

    return StudioSettings(
        provider_configs=provider_configs,
        provider_secrets=provider_secrets,
        media_engine_id=media_engine_id,
        llm_provider=provider,
        llm_model=_opt_str("llm_model"),
        llm_base_url=_opt_str("llm_base_url"),
        llm_stream=bool(raw.get("llm_stream", False)),
        llm_max_tokens=_opt_max_tokens("llm_max_tokens"),
        qc_llm_provider=_opt_provider("qc_llm_provider"),
        qc_llm_model=_opt_str("qc_llm_model"),
        qc_llm_base_url=_opt_str("qc_llm_base_url"),
        qc_llm_stream=bool(raw.get("qc_llm_stream", False)),
        audio_listen=audio_listen,
        audio_llm_provider=_opt_provider("audio_llm_provider"),
        audio_llm_model=_opt_str("audio_llm_model"),
        audio_llm_base_url=_opt_str("audio_llm_base_url"),
        audio_llm_stream=bool(raw.get("audio_llm_stream", False)),
        still_price_usd=_opt_price("still_price_usd"),
        video_price_per_second_usd=_opt_price("video_price_per_second_usd"),
    )


def settings_lock() -> threading.RLock:
    """Return the re-entrant lock protecting studio settings read-modify-write cycles."""
    return _LOCK


def load_studio_settings() -> StudioSettings:
    """Load persisted studio settings from ``SONGFILM_DATA_DIR/studio_settings.json``."""
    with _LOCK:
        path = _settings_path()
        if path.is_symlink() or not path.is_file():
            return StudioSettings()
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(get_settings().data_dir.resolve()):
                return StudioSettings()
            if resolved.stat().st_size > _MAX_STUDIO_SETTINGS_BYTES:
                return StudioSettings()
            raw = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return StudioSettings()
        if not isinstance(raw, dict):
            return StudioSettings()
        return _from_dict(raw)


def save_studio_settings(settings: StudioSettings) -> None:
    """Atomically persist studio settings with owner-only (0o600) permissions on POSIX."""
    with _LOCK:
        path = _settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(settings.to_storage_dict(), indent=2, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".studio_settings_", suffix=".tmp", dir=str(path.parent)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            if os.name == "posix":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        sync_process_env(settings)


def sync_process_env(settings: StudioSettings | None = None) -> None:
    """Overlay saved studio provider secrets into process env for downstream adapters."""
    with _LOCK:
        active = load_studio_settings() if settings is None else settings
        for provider_id, field_schema in get_provider_registry().managed_secret_fields():
            env_var = field_schema.env_var
            if not env_var:
                continue
            if env_var not in _ORIGINAL_ENV:
                _ORIGINAL_ENV[env_var] = os.environ.get(env_var)
            val = active.get_secret(provider_id, field_schema.key)
            if isinstance(val, str) and val.strip():
                os.environ[env_var] = val.strip()
            else:
                original = _ORIGINAL_ENV.get(env_var)
                if original is None:
                    os.environ.pop(env_var, None)
                else:
                    os.environ[env_var] = original


def build_llm_environ(settings: StudioSettings | None = None) -> dict[str, str]:
    """Return an ``os.environ`` copy overlaid with studio-configured provider secrets."""
    with _LOCK:
        active = load_studio_settings() if settings is None else settings
        env = dict(os.environ)
    for provider_id, field_schema in get_provider_registry().managed_secret_fields():
        env_var = field_schema.env_var
        if not env_var:
            continue
        val = active.get_secret(provider_id, field_schema.key)
        if isinstance(val, str) and val.strip():
            env[env_var] = val.strip()
    return env


def build_media_headers(settings: StudioSettings | None = None) -> dict[str, str]:
    """Build render-engine authentication HTTP headers via the registered MediaEngineProvider."""
    active = load_studio_settings() if settings is None else settings
    registry = get_provider_registry()
    adapter = registry.get("media_engine", active.media_engine_id) or registry.first("media_engine")
    if isinstance(adapter, MediaEngineProvider):
        pid = adapter.metadata.id
        return adapter.build_headers(
            active.provider_configs.get(pid, {}),
            active.provider_secrets.get(pid, {}),
        )
    return {}


# Backwards-compatible alias.
build_comfy_headers = build_media_headers


def effective_allowed_media_hosts(
    extra_hosts: list[str] | None = None,
) -> list[str]:
    """Combine env-configured allowed hosts with studio-configured allowed hosts."""
    combined: list[str] = list(get_settings().allowed_comfy_hosts)
    if extra_hosts is None:
        active = load_studio_settings()
        media_id = active.media_engine_id or default_media_engine_id()
        raw_hosts = active.get_config(media_id, "allowed_hosts", [])
        studio_hosts = raw_hosts if isinstance(raw_hosts, list) else []
    else:
        studio_hosts = extra_hosts
    for host in studio_hosts:
        cleaned = str(host).strip().lower()
        if cleaned and cleaned not in combined:
            combined.append(cleaned)
    return combined


# Backwards-compatible alias.
effective_allowed_comfy_hosts = effective_allowed_media_hosts


def env_key_configured(env_var: str) -> bool:
    """True when the host environment (outside studio settings) already provides ``env_var``."""
    with _LOCK:
        if env_var in _ORIGINAL_ENV:
            return bool(_ORIGINAL_ENV[env_var])
        return bool(os.environ.get(env_var, "").strip())


def apply_secret_update(current: str | None, incoming: str | None, field_name: str) -> str | None:
    """Update a write-only secret: ``None`` keeps current, ``""`` clears, non-empty replaces."""
    if incoming is None:
        return current
    cleaned = _reject_control_chars(incoming, field_name).strip()
    return cleaned or None
