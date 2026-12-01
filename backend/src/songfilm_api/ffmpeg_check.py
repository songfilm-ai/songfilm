# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""FFmpeg binary and filter-capability compatibility checks."""

from __future__ import annotations

import functools
import re
import shutil
import subprocess
from dataclasses import dataclass

from fastapi import HTTPException, status

# Filter options required by SongFilm / mvdirector rendering pipelines.
# Probed directly via `ffmpeg -hide_banner -h filter=<name>` so distro-packaged
# builds that lack newer filter options are caught regardless of version string format.
REQUIRED_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("showfreqs", "rate"),
    ("xfade", "expr"),
)

_VERSION_RE = re.compile(r"^ffmpeg version\s+(\S+)", re.IGNORECASE)
_PROBE_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class FfmpegCompatibilityReport:
    ffmpeg_installed: bool
    ffprobe_installed: bool
    version: str | None = None
    missing_capabilities: tuple[str, ...] = ()
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.ffmpeg_installed and self.ffprobe_installed and not self.missing_capabilities


def _parse_ffmpeg_version(output: str) -> str | None:
    first_line = output.splitlines()[0].strip() if output.strip() else ""
    match = _VERSION_RE.match(first_line)
    return match.group(1) if match else None


def _read_ffmpeg_version() -> str | None:
    try:
        proc = subprocess.run(
            ["ffmpeg", "-version"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return _parse_ffmpeg_version(proc.stdout)


def _probe_filter_option(filter_name: str, option_name: str) -> bool:
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-h", f"filter={filter_name}"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    option_re = re.compile(rf"^\s+{re.escape(option_name)}\s+<", re.MULTILINE)
    return bool(option_re.search(proc.stdout))


@functools.lru_cache(maxsize=1)
def check_ffmpeg_compatibility() -> FfmpegCompatibilityReport:
    """Verify that ffmpeg and ffprobe are installed and support required filter options."""
    ffmpeg_installed = shutil.which("ffmpeg") is not None
    ffprobe_installed = shutil.which("ffprobe") is not None

    missing_tools: list[str] = []
    if not ffmpeg_installed:
        missing_tools.append("ffmpeg")
    if not ffprobe_installed:
        missing_tools.append("ffprobe")
    if missing_tools:
        tools_str = " and ".join(missing_tools)
        return FfmpegCompatibilityReport(
            ffmpeg_installed=ffmpeg_installed,
            ffprobe_installed=ffprobe_installed,
            missing_capabilities=tuple(missing_tools),
            error=(
                f"Required media tool(s) not found on PATH: {tools_str}. "
                "Install FFmpeg 7.0+ (for example 'brew install ffmpeg' on macOS or a recent "
                "static build from https://ffmpeg.org/download.html) for SongFilm to work."
            ),
        )

    version = _read_ffmpeg_version()
    missing_caps = tuple(
        f"{filter_name}:{option_name}"
        for filter_name, option_name in REQUIRED_FILTER_OPTIONS
        if not _probe_filter_option(filter_name, option_name)
    )
    if missing_caps:
        ver_label = f"version {version}" if version else "unknown version"
        caps_str = ", ".join(missing_caps)
        return FfmpegCompatibilityReport(
            ffmpeg_installed=True,
            ffprobe_installed=True,
            version=version,
            missing_capabilities=missing_caps,
            error=(
                f"Installed FFmpeg ({ver_label}) is incompatible and does not support required "
                f"filter option(s): {caps_str}. Upgrade FFmpeg to 7.0+ (for example "
                "'brew upgrade ffmpeg' on macOS or install a recent static build from "
                "https://ffmpeg.org/download.html) before generating."
            ),
        )

    return FfmpegCompatibilityReport(
        ffmpeg_installed=True,
        ffprobe_installed=True,
        version=version,
    )


def reset_ffmpeg_check_cache() -> None:
    """Clear the cached FFmpeg compatibility probe (primarily for tests)."""
    check_ffmpeg_compatibility.cache_clear()


def require_compatible_ffmpeg() -> FfmpegCompatibilityReport:
    """FastAPI dependency that rejects generation requests when FFmpeg is missing or outdated."""
    report = check_ffmpeg_compatibility()
    if not report.ok:
        raise HTTPException(
            status_code=status.HTTP_424_FAILED_DEPENDENCY,
            detail=report.error or "Incompatible FFmpeg installation. Please upgrade FFmpeg.",
        )
    return report
