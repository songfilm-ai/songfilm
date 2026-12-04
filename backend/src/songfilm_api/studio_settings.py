# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Studio-wide connection defaults and credential store.

Stores non-sensitive defaults (ComfyUI URL, allowed LAN/remote hosts, LLM provider/model/base URL)
and write-only credentials (ComfyUI Basic Auth / Bearer / custom header, Comfy.org API key, and
LLM provider API keys) in ``<SONGFILM_DATA_DIR>/studio_settings.json`` with ``0o600`` permissions
on POSIX systems.

Secrets are never returned over HTTP (API responses expose boolean ``has_*`` flags only) and are
never persisted into per-project ``project.yaml`` files.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import math
import os
import re
import socket
import tempfile
import threading
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException, status

from songfilm_api.config import get_settings

ComfyAuthType = Literal["none", "bearer", "basic", "header"]
LlmProviderType = Literal["anthropic", "openai", "gemini", "ollama", "openai_compatible"]
AudioListenMode = Literal["auto", "always", "never"]
_VALID_LLM_PROVIDERS: frozenset[str] = frozenset(
    {"anthropic", "openai", "gemini", "ollama", "openai_compatible"}
)
_VALID_AUDIO_LISTEN_MODES: frozenset[str] = frozenset({"auto", "always", "never"})

_STUDIO_SETTINGS_FILENAME = "studio_settings.json"
_LOCK = threading.RLock()

_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,127}$")
_HOST_ENTRY_RE = re.compile(r"^\.?[A-Za-z0-9][A-Za-z0-9.:-]{0,252}$")
# Cloud instance-metadata endpoints (AWS/GCP/Azure/Alibaba/OCI). These are never a legitimate
# ComfyUI or LLM server and are blocked even for allowlisted / loopback-permitted URLs.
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
# Kept for backwards compatibility with callers that import the old name.
_BLOCKED_METADATA_HOSTS = frozenset({*_METADATA_HOSTNAMES, *(str(ip) for ip in _METADATA_IPS)})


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
    """True when ``host`` names a cloud metadata endpoint in any spelling.

    Catches trailing-dot FQDNs, IPv4-mapped / 6to4 IPv6 forms, and legacy numeric encodings.
    With ``resolve=True`` a DNS name is also resolved and rejected if any address is a metadata
    or link-local IP; resolution failures are not treated as metadata (the connection would
    fail anyway).
    """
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


_MANAGED_ENV_FIELDS: tuple[tuple[str, str], ...] = (
    ("anthropic_api_key", "ANTHROPIC_API_KEY"),
    ("openai_api_key", "OPENAI_API_KEY"),
    ("gemini_api_key", "GEMINI_API_KEY"),
    ("openai_compatible_api_key", "MVD_LLM_KEY"),
    ("comfy_org_api_key", "COMFY_ORG_API_KEY"),
)

# Snapshot of original process environment values before studio settings overlay them,
# so clearing a secret in the UI cleanly restores whatever the host shell provided.
_ORIGINAL_ENV: dict[str, str | None] = {}


@dataclass
class StudioSettings:
    comfy_url: str | None = None
    comfy_auth_type: ComfyAuthType = "none"
    comfy_username: str | None = None
    comfy_password: str | None = None
    comfy_token: str | None = None
    comfy_header_name: str | None = None
    comfy_org_api_key: str | None = None
    allowed_comfy_hosts: list[str] = field(default_factory=list)

    llm_provider: LlmProviderType = "ollama"
    llm_model: str | None = "gemma3:12b"
    llm_base_url: str | None = None
    llm_stream: bool = False
    llm_max_tokens: int | None = None
    qc_llm_provider: LlmProviderType | None = None
    qc_llm_model: str | None = None
    qc_llm_base_url: str | None = None
    qc_llm_stream: bool = False
    audio_listen: AudioListenMode = "auto"
    audio_llm_provider: LlmProviderType | None = None
    audio_llm_model: str | None = None
    audio_llm_base_url: str | None = None
    audio_llm_stream: bool = False
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    gemini_api_key: str | None = None
    openai_compatible_api_key: str | None = None
    still_price_usd: float | None = None
    video_price_per_second_usd: float | None = None
    whisper_model: str | None = None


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
ALLOWED_WHISPER_MODELS = frozenset(
    {"large-v3-turbo", "large-v3", "medium", "small", "base", "tiny"}
)


def validate_optional_whisper_model(value: str | None) -> str | None:
    """Validate an optional Whisper model alias (empty/None clears to env default)."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned not in ALLOWED_WHISPER_MODELS:
        allowed = ", ".join(sorted(ALLOWED_WHISPER_MODELS))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"whisper_model must be one of: {allowed}.",
        )
    return cleaned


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
            detail="comfy_header_name must be a valid HTTP header name (letters, digits, hyphens).",
        )
    return cleaned


def validate_allowed_hosts(hosts: list[str]) -> list[str]:
    if len(hosts) > 32:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="allowed_comfy_hosts supports at most 32 entries.",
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
                detail=f"Invalid host entry '{raw}' in allowed_comfy_hosts.",
            )
        bare = item.lstrip(".")
        if is_metadata_host(bare):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Host '{bare}' is not permitted in allowed_comfy_hosts.",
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

    auth_type = raw.get("comfy_auth_type", "none")
    if auth_type not in ("none", "bearer", "basic", "header"):
        auth_type = "none"

    provider = raw.get("llm_provider", "ollama")
    if provider not in _VALID_LLM_PROVIDERS:
        provider = "ollama"

    def _opt_provider(key: str) -> LlmProviderType | None:
        val = raw.get(key)
        if isinstance(val, str) and val in _VALID_LLM_PROVIDERS:
            return val  # type: ignore[return-value]
        return None

    audio_listen_raw = raw.get("audio_listen", "auto")
    audio_listen: AudioListenMode = (
        audio_listen_raw  # type: ignore[assignment]
        if isinstance(audio_listen_raw, str) and audio_listen_raw in _VALID_AUDIO_LISTEN_MODES
        else "auto"
    )

    raw_hosts = raw.get("allowed_comfy_hosts")
    hosts = (
        [h.strip().lower() for h in raw_hosts if isinstance(h, str) and h.strip()]
        if isinstance(raw_hosts, list)
        else []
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

    return StudioSettings(
        comfy_url=_opt_str("comfy_url"),
        comfy_auth_type=auth_type,
        comfy_username=_opt_str("comfy_username"),
        comfy_password=_opt_str("comfy_password"),
        comfy_token=_opt_str("comfy_token"),
        comfy_header_name=_opt_str("comfy_header_name"),
        comfy_org_api_key=_opt_str("comfy_org_api_key"),
        allowed_comfy_hosts=hosts,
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
        anthropic_api_key=_opt_str("anthropic_api_key"),
        openai_api_key=_opt_str("openai_api_key"),
        gemini_api_key=_opt_str("gemini_api_key"),
        openai_compatible_api_key=_opt_str("openai_compatible_api_key"),
        still_price_usd=_opt_price("still_price_usd"),
        video_price_per_second_usd=_opt_price("video_price_per_second_usd"),
        whisper_model=(
            raw_wm
            if isinstance(raw_wm := _opt_str("whisper_model"), str)
            and raw_wm in ALLOWED_WHISPER_MODELS
            else None
        ),
    )


def settings_lock() -> threading.RLock:
    """Return the re-entrant lock protecting studio settings read-modify-write cycles."""
    return _LOCK


def load_studio_settings() -> StudioSettings:
    """Load persisted studio settings from ``SONGFILM_DATA_DIR/studio_settings.json``."""
    with _LOCK:
        path = _settings_path()
        if not path.is_file():
            return StudioSettings()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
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
        payload = json.dumps(asdict(settings), indent=2, sort_keys=True)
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
    """Overlay saved studio API keys into process env so mvdirector picks them up automatically."""
    with _LOCK:
        active = load_studio_settings() if settings is None else settings
        for field_name, env_var in _MANAGED_ENV_FIELDS:
            if env_var not in _ORIGINAL_ENV:
                _ORIGINAL_ENV[env_var] = os.environ.get(env_var)
            val = getattr(active, field_name)
            if isinstance(val, str) and val.strip():
                os.environ[env_var] = val.strip()
            else:
                original = _ORIGINAL_ENV.get(env_var)
                if original is None:
                    os.environ.pop(env_var, None)
                else:
                    os.environ[env_var] = original


def build_llm_environ(settings: StudioSettings | None = None) -> dict[str, str]:
    """Return an ``os.environ`` copy overlaid with studio-configured API keys."""
    active = load_studio_settings() if settings is None else settings
    env = dict(os.environ)
    for field_name, env_var in _MANAGED_ENV_FIELDS:
        val = getattr(active, field_name)
        if isinstance(val, str) and val.strip():
            env[env_var] = val.strip()
    return env


def build_comfy_headers(settings: StudioSettings | None = None) -> dict[str, str]:
    """Build ComfyUI authentication HTTP headers from the studio settings."""
    active = load_studio_settings() if settings is None else settings
    if active.comfy_auth_type == "basic":
        if not active.comfy_username:
            return {}
        raw_pair = f"{active.comfy_username}:{active.comfy_password or ''}".encode()
        encoded = base64.b64encode(raw_pair).decode("ascii")
        return {"Authorization": f"Basic {encoded}"}
    if active.comfy_auth_type == "bearer":
        if not active.comfy_token:
            return {}
        return {"Authorization": f"Bearer {active.comfy_token}"}
    if active.comfy_auth_type == "header":
        if not active.comfy_header_name or not active.comfy_token:
            return {}
        return {active.comfy_header_name: active.comfy_token}
    return {}


def effective_allowed_comfy_hosts(
    extra_hosts: list[str] | None = None,
) -> list[str]:
    """Combine env-configured ``SONGFILM_ALLOWED_COMFY_HOSTS`` with studio-allowed hosts."""
    combined: list[str] = list(get_settings().allowed_comfy_hosts)
    studio_hosts = (
        load_studio_settings().allowed_comfy_hosts if extra_hosts is None else extra_hosts
    )
    for host in studio_hosts:
        cleaned = host.strip().lower()
        if cleaned and cleaned not in combined:
            combined.append(cleaned)
    return combined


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
