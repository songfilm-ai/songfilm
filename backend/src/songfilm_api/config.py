# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Configuration settings for the SongFilm backend.

Every deployment-specific value is read from a ``SONGFILM_*`` environment variable so the
service can run unchanged on a laptop, in CI, or behind a reverse proxy. See
``docs/configuration.md`` for the full reference.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
_DEFAULT_CORS_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173"
_DEFAULT_ALLOWED_COMFY_HOSTS = "127.0.0.1,localhost"
_DEFAULT_MAX_UPLOAD_MB = 1024
_DEFAULT_MAX_STYLE_REF_IMAGES = 10
# Headroom for multipart framing, text fields, and small sidecar files in one request.
_REQUEST_OVERHEAD_MB = 64
# Mirrors mvdirector's stem-pack caps (64 files, 2 GiB total) so a full pack fits in one request.
_STEM_PACK_MAX_FILES = 64
_STEM_PACK_MAX_TOTAL_MB = 2048
_DEFAULT_WHISPER_MODEL = "large-v3-turbo"
_DEFAULT_STEM_MODEL = "htdemucs"
_DEFAULT_STEM_DEVICE = "auto"
_DEFAULT_AUDIO_INTEL_MODE = "local"
_VALID_AUDIO_INTEL_MODES = frozenset({"local", "off"})
_VALID_STEM_DEVICES = frozenset({"auto", "cpu", "cuda", "mps"})
_DEFAULT_LOCAL_LTX_UNET_GGUF = "ltx-2.5-22b-distilled-Q4_K_M.gguf"
_DEFAULT_LOCAL_LTX_CLIP_GGUF = "gemma4-12b-with-proj-ltx-2.5-Q4_K_M.gguf"
_DEFAULT_LOCAL_LTX_MAX_EDGE = 768
_DEFAULT_MAX_MIX_TRACK_DURATION_SEC = 7200
_DEFAULT_MAX_SETLIST_TOTAL_DURATION_SEC = 14400


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _env_list(name: str, default: str) -> list[str]:
    """Parse a comma-separated environment variable into a list of trimmed, non-empty items."""
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


def _env_optional_positive_int(name: str) -> int | None:
    """Like :func:`_env_positive_int` but returns ``None`` when the variable is unset/blank."""
    if not os.environ.get(name, "").strip():
        return None
    return _env_positive_int(name, 1)


def _env_positive_int(name: str, default: int) -> int:
    """Parse a positive integer environment variable, failing fast on malformed values."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer, got {raw!r}.") from exc
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {raw!r}.")
    return value


@dataclass
class Settings:
    data_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("SONGFILM_DATA_DIR", str(_DEFAULT_DATA_DIR))
        ).resolve()
    )
    max_upload_mb: int = field(
        default_factory=lambda: _env_positive_int("SONGFILM_MAX_UPLOAD_MB", _DEFAULT_MAX_UPLOAD_MB)
    )
    # Total size of one multipart request (several files at once). ``None`` derives it from
    # ``max_upload_mb``; see :attr:`max_request_bytes`.
    max_request_mb: int | None = field(
        default_factory=lambda: _env_optional_positive_int("SONGFILM_MAX_REQUEST_MB")
    )
    max_style_ref_images: int = field(
        default_factory=lambda: _env_positive_int(
            "SONGFILM_MAX_STYLE_REF_IMAGES", _DEFAULT_MAX_STYLE_REF_IMAGES
        )
    )
    cors_origins: list[str] = field(
        default_factory=lambda: _env_list("SONGFILM_CORS_ORIGINS", _DEFAULT_CORS_ORIGINS)
    )
    allowed_comfy_hosts: list[str] = field(
        default_factory=lambda: [
            host.lower()
            for host in _env_list("SONGFILM_ALLOWED_COMFY_HOSTS", _DEFAULT_ALLOWED_COMFY_HOSTS)
        ]
    )
    static_dir: Path | None = field(
        default_factory=lambda: (
            Path(raw).resolve()
            if (raw := os.environ.get("SONGFILM_STATIC_DIR", "").strip())
            else None
        )
    )
    whisper_model: str = field(
        default_factory=lambda: (
            os.environ.get("SONGFILM_WHISPER_MODEL", "").strip() or _DEFAULT_WHISPER_MODEL
        )
    )
    stem_model: str = field(
        default_factory=lambda: (
            os.environ.get("SONGFILM_STEM_MODEL", "").strip() or _DEFAULT_STEM_MODEL
        )
    )
    stem_device: str = field(
        default_factory=lambda: (
            os.environ.get("SONGFILM_STEM_DEVICE", "").strip().lower() or _DEFAULT_STEM_DEVICE
        )
    )
    audio_intel_mode: str = field(
        default_factory=lambda: (
            os.environ.get("SONGFILM_AUDIO_INTEL_MODE", "").strip().lower()
            or _DEFAULT_AUDIO_INTEL_MODE
        )
    )
    audio_llm_base_url: str = field(
        default_factory=lambda: os.environ.get("SONGFILM_AUDIO_LLM_BASE_URL", "").strip()
    )
    audio_llm_model: str = field(
        default_factory=lambda: os.environ.get("SONGFILM_AUDIO_LLM_MODEL", "").strip()
    )
    audio_llm_api_key: str = field(
        default_factory=lambda: os.environ.get("SONGFILM_AUDIO_LLM_API_KEY", "").strip(),
        repr=False,
    )
    local_ltx_gguf: bool = field(
        default_factory=lambda: _env_bool("SONGFILM_LOCAL_LTX_GGUF", False)
    )
    local_ltx_unet_gguf: str = field(
        default_factory=lambda: (
            os.environ.get("SONGFILM_LOCAL_LTX_UNET_GGUF", "").strip()
            or _DEFAULT_LOCAL_LTX_UNET_GGUF
        )
    )
    local_ltx_clip_gguf: str = field(
        default_factory=lambda: (
            os.environ.get("SONGFILM_LOCAL_LTX_CLIP_GGUF", "").strip()
            or _DEFAULT_LOCAL_LTX_CLIP_GGUF
        )
    )
    local_ltx_max_edge: int = field(
        default_factory=lambda: _env_positive_int(
            "SONGFILM_LOCAL_LTX_MAX_EDGE", _DEFAULT_LOCAL_LTX_MAX_EDGE
        )
    )
    allow_demucs: bool = field(default_factory=lambda: _env_bool("SONGFILM_ALLOW_DEMUCS", False))
    max_mix_track_duration_sec: int = field(
        default_factory=lambda: _env_positive_int(
            "SONGFILM_MAX_MIX_TRACK_DURATION_SEC", _DEFAULT_MAX_MIX_TRACK_DURATION_SEC
        )
    )
    max_setlist_total_duration_sec: int = field(
        default_factory=lambda: _env_positive_int(
            "SONGFILM_MAX_SETLIST_TOTAL_DURATION_SEC", _DEFAULT_MAX_SETLIST_TOTAL_DURATION_SEC
        )
    )

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).resolve()
        if self.static_dir is not None:
            self.static_dir = Path(self.static_dir).resolve()
        self.audio_intel_mode = self.audio_intel_mode.strip().lower() or _DEFAULT_AUDIO_INTEL_MODE
        if self.audio_intel_mode not in _VALID_AUDIO_INTEL_MODES:
            raise ValueError(
                f"SONGFILM_AUDIO_INTEL_MODE must be one of {sorted(_VALID_AUDIO_INTEL_MODES)}, "
                f"got {self.audio_intel_mode!r}."
            )
        self.stem_device = self.stem_device.strip().lower() or _DEFAULT_STEM_DEVICE
        if self.stem_device not in _VALID_STEM_DEVICES:
            raise ValueError(
                f"SONGFILM_STEM_DEVICE must be one of {sorted(_VALID_STEM_DEVICES)}, "
                f"got {self.stem_device!r}."
            )
        self.audio_llm_base_url = self.audio_llm_base_url.strip()
        if self.audio_llm_base_url:
            parsed = urlparse(self.audio_llm_base_url)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.netloc
                or any(ch.isspace() or ord(ch) < 32 for ch in self.audio_llm_base_url)
            ):
                raise ValueError(
                    "SONGFILM_AUDIO_LLM_BASE_URL must be a valid http:// or https:// URL."
                )
            if (
                self.audio_llm_api_key
                and parsed.scheme == "http"
                and (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1")
            ):
                logger.warning(
                    "SONGFILM_AUDIO_LLM_API_KEY is configured with a non-loopback http:// "
                    "SONGFILM_AUDIO_LLM_BASE_URL (%s); use https:// to avoid sending bearer "
                    "tokens in plaintext.",
                    parsed.hostname,
                )

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_request_bytes(self) -> int:
        """Largest accepted ``multipart/form-data`` request body, enforced while streaming.

        Defaults to room for the biggest multi-file request (mix + vocals + drums + style
        references on ``/inputs``, or a full stem pack) plus framing overhead.
        """
        if self.max_request_mb is not None:
            return self.max_request_mb * 1024 * 1024
        per_file = self.max_upload_mb
        derived = max(
            4 * per_file,
            min(_STEM_PACK_MAX_FILES * per_file, _STEM_PACK_MAX_TOTAL_MB),
        )
        return (derived + _REQUEST_OVERHEAD_MB) * 1024 * 1024

    @property
    def db_path(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir / "songfilm.db"

    @property
    def projects_dir(self) -> Path:
        target = self.data_dir / "projects"
        target.mkdir(parents=True, exist_ok=True)
        return target

    @property
    def mix_dir(self) -> Path:
        target = self.data_dir / "mixes"
        target.mkdir(parents=True, exist_ok=True)
        return target


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def set_settings(settings: Settings | None) -> None:
    global _settings
    _settings = settings


def redact_data_paths(text: str) -> str:
    """Replace any occurrence of the current (or default) data_dir path with ``<data>``."""
    active = get_settings().data_dir
    candidates = {
        str(active.resolve()),
        str(active),
        str(_DEFAULT_DATA_DIR.resolve()),
        str(_DEFAULT_DATA_DIR),
    }
    redacted = text
    for prefix in sorted(candidates, key=len, reverse=True):
        if prefix:
            redacted = redacted.replace(prefix, "<data>")
    return redacted
