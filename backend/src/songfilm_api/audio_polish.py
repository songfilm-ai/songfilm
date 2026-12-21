# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Non-destructive broadcast audio polishing (FFmpeg two-pass EBU R128 mastering)."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import soundfile as sf
from fastapi import HTTPException, status
from mvdirector.project import Project
from mvdirector.store import atomic_write

logger = logging.getLogger(__name__)

AudioPolishPreset = Literal["streaming", "punchy", "warm"]

_ORIGINAL_BACKUP_NAME = ".mix_original.wav"
_POLISH_META_NAME = ".polish_meta.json"
_FFMPEG_TIMEOUT_SECONDS = 300
_MAX_FFMPEG_TIMEOUT_SECONDS = 3600
_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


@dataclass(frozen=True)
class PolishPresetSpec:
    id: AudioPolishPreset
    label: str
    target_lufs: float
    true_peak_dbtp: float
    lra: float
    pre_filters: tuple[str, ...]


POLISH_PRESETS: dict[AudioPolishPreset, PolishPresetSpec] = {
    "streaming": PolishPresetSpec(
        id="streaming",
        label="Streaming Master (-14 LUFS)",
        target_lufs=-14.0,
        true_peak_dbtp=-1.0,
        lra=11.0,
        pre_filters=("highpass=f=28",),
    ),
    "punchy": PolishPresetSpec(
        id="punchy",
        label="Punchy Pop / EDM (-11 LUFS)",
        target_lufs=-11.0,
        true_peak_dbtp=-1.0,
        lra=9.0,
        pre_filters=(
            "highpass=f=30",
            "equalizer=f=60:t=q:w=1.0:g=1.5",
            "equalizer=f=10000:t=q:w=0.9:g=1.5",
            "acompressor=threshold=-16dB:ratio=2.2:attack=15:release=120:makeup=1.5",
        ),
    ),
    "warm": PolishPresetSpec(
        id="warm",
        label="Warm & Clear (-14 LUFS)",
        target_lufs=-14.0,
        true_peak_dbtp=-1.0,
        lra=11.0,
        pre_filters=(
            "highpass=f=30",
            "equalizer=f=120:t=q:w=1.0:g=1.2",
            "equalizer=f=3200:t=q:w=1.2:g=1.0",
            "equalizer=f=12000:t=q:w=0.9:g=-0.5",
        ),
    ),
}


def _safe_polish_inputs_dir(project: Project) -> Path | None:
    """Return the parent directory of ``inputs.mix`` only when no component is a symlink."""
    raw_mix = project.config.inputs.mix or ""
    if (
        not raw_mix
        or raw_mix != raw_mix.strip()
        or "\x00" in raw_mix
        or raw_mix.startswith(("/", "~"))
    ):
        return None
    rel_path = Path(raw_mix)
    if rel_path.is_absolute() or not rel_path.parts or ".." in rel_path.parts:
        return None
    cur = project.root
    try:
        for part in rel_path.parts[:-1]:
            cur = cur / part
            if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
                return None
        leaf = cur / rel_path.parts[-1]
        if leaf.exists() and leaf.is_dir():
            return None
        if not cur.resolve().is_relative_to(project.root.resolve()):
            return None
        return cur
    except OSError:
        return None


def _safe_polish_paths(project: Project) -> tuple[Path, Path, Path] | None:
    """Return ``(mix_path, backup_path, meta_path)`` only when ``inputs.mix`` has no symlinks."""
    inputs_dir = _safe_polish_inputs_dir(project)
    if inputs_dir is None:
        return None
    mix_name = Path(project.config.inputs.mix).name
    if not mix_name or mix_name in (".", ".."):
        return None
    mix_path = inputs_dir / mix_name
    try:
        if mix_path.is_symlink() or (mix_path.exists() and not mix_path.is_file()):
            return None
        resolved_root = project.root.resolve()
        resolved_mix = mix_path.resolve()
        if resolved_mix == resolved_root or not resolved_mix.is_relative_to(resolved_root):
            return None
    except OSError:
        return None
    return (
        mix_path,
        inputs_dir / _ORIGINAL_BACKUP_NAME,
        inputs_dir / _POLISH_META_NAME,
    )


def safe_original_backup_path(project: Project) -> Path | None:
    """Return the existing non-symlink polish backup path inside project root, or ``None``."""
    paths = _safe_polish_paths(project)
    if paths is None:
        return None
    _mix_path, backup, _meta = paths
    try:
        if (
            not backup.is_symlink()
            and backup.is_file()
            and backup.resolve().is_relative_to(project.root.resolve())
        ):
            return backup
    except OSError:
        return None
    return None


def require_safe_polish_targets(project: Project) -> tuple[Path, Path, Path]:
    """Validate ``mix.wav``, backup, and metadata paths before DSP or file writes."""
    paths = _safe_polish_paths(project)
    if paths is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or symlinked mix audio path.",
        )
    mix_path, backup, meta_file = paths
    if not mix_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload a mix audio track before polishing.",
        )
    if backup.is_symlink() or (backup.exists() and not backup.is_file()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid audio backup path.",
        )
    if meta_file.is_symlink() or (meta_file.exists() and not meta_file.is_file()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid audio polish metadata path.",
        )
    return mix_path, backup, meta_file


def _inputs_dir(project: Project) -> Path:
    return project.path(project.config.inputs.mix).parent


def original_backup_path(project: Project) -> Path:
    return _inputs_dir(project) / _ORIGINAL_BACKUP_NAME


def polish_meta_path(project: Project) -> Path:
    return _inputs_dir(project) / _POLISH_META_NAME


def clear_polish_backup(project: Project) -> None:
    """Remove polish backup & metadata locally and from remote storage if supported."""
    inputs_dir = _safe_polish_inputs_dir(project)
    if inputs_dir is None:
        return
    resolved_root = project.root.resolve()
    backup = inputs_dir / _ORIGINAL_BACKUP_NAME
    meta = inputs_dir / _POLISH_META_NAME
    rel_paths: list[str] = []
    rel_parent = inputs_dir.relative_to(project.root)
    for name, path in ((_ORIGINAL_BACKUP_NAME, backup), (_POLISH_META_NAME, meta)):
        is_unsafe = False
        with suppress(OSError):
            if path.is_symlink() or path.is_dir():
                is_unsafe = True
            elif path.is_file() and path.resolve().is_relative_to(resolved_root):
                path.unlink()
        if not is_unsafe:
            rel_paths.append((rel_parent / name).as_posix())

    storage = getattr(project, "storage", None)
    if storage is None:
        return
    delete_objects = getattr(storage, "delete_objects", None)
    delete_object = getattr(storage, "delete_object", None)
    if not callable(delete_objects) and not callable(delete_object):
        return
    if not rel_paths:
        return

    if callable(delete_objects):
        try:
            delete_objects(rel_paths)
        except Exception:
            logger.warning(
                "Could not delete remote polish backup artifacts %s for project %s",
                rel_paths,
                project.root.name,
                exc_info=True,
            )
    elif callable(delete_object):
        for rel in rel_paths:
            try:
                delete_object(rel)
            except Exception:
                logger.warning(
                    "Could not delete remote polish backup artifact %s for project %s",
                    rel,
                    project.root.name,
                    exc_info=True,
                )


def _finite_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def is_polish_original_rel_path(project: Project, relative_path: str) -> bool:
    """True iff ``relative_path`` is the exact project-relative path of the polish backup."""
    if "\x00" in relative_path or "\\" in relative_path:
        return False
    cleaned = relative_path.lstrip("/")
    if not cleaned or any(part in ("", ".", "..") for part in cleaned.split("/")):
        return False
    paths = _safe_polish_paths(project)
    if paths is None:
        return False
    _mix_path, backup, _meta = paths
    try:
        expected = backup.relative_to(project.root).as_posix()
    except ValueError:
        return False
    return cleaned == expected


def read_polish_status(project: Project) -> dict[str, Any]:
    """Return persisted polish metadata if the mix is currently polished."""
    empty = {
        "polished": False,
        "preset": None,
        "can_revert": False,
        "original_lufs": None,
        "polished_lufs": None,
        "polished_at": None,
    }
    paths = _safe_polish_paths(project)
    if paths is None:
        return empty
    _mix_path, backup, meta_file = paths
    resolved_root = project.root.resolve()
    try:
        if (
            backup.is_symlink()
            or meta_file.is_symlink()
            or not backup.is_file()
            or not meta_file.is_file()
            or not backup.resolve().is_relative_to(resolved_root)
            or not meta_file.resolve().is_relative_to(resolved_root)
        ):
            return empty
    except OSError:
        return empty
    try:
        raw = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    if not isinstance(raw, dict):
        return {**empty, "polished": True, "can_revert": True}
    preset = raw.get("preset")
    if preset not in POLISH_PRESETS:
        preset = None
    raw_polished_at = raw.get("polished_at")
    polished_at = (
        raw_polished_at.strip()
        if isinstance(raw_polished_at, str) and raw_polished_at.strip()
        else None
    )
    return {
        "polished": True,
        "preset": preset,
        "can_revert": True,
        "original_lufs": _finite_or_none(raw.get("original_lufs")),
        "polished_lufs": _finite_or_none(raw.get("polished_lufs")),
        "polished_at": polished_at,
    }


def record_polish_loudness(
    project: Project, original_lufs: float | None, polished_lufs: float | None
) -> None:
    """Persist measured integrated loudness for the original and polished mixes.

    Lets the UI loudness-match an A/B comparison across reloads without re-measuring.
    """
    paths = _safe_polish_paths(project)
    if paths is None:
        return
    _mix_path, _backup, meta_file = paths
    resolved_root = project.root.resolve()
    try:
        if (
            meta_file.is_symlink()
            or not meta_file.is_file()
            or not meta_file.resolve().is_relative_to(resolved_root)
        ):
            return
    except OSError:
        return
    try:
        raw = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    meta = raw if isinstance(raw, dict) else {}
    meta["original_lufs"] = _finite_or_none(original_lufs)
    meta["polished_lufs"] = _finite_or_none(polished_lufs)
    atomic_write(meta_file, json.dumps(meta, indent=2))


def polished_original_file(project: Project) -> Path:
    """Return the pre-polish original mix for A/B listening, or 404 if not polished."""
    paths = _safe_polish_paths(project)
    if paths is None or not read_polish_status(project)["polished"]:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No original audio to compare: the mix is not polished.",
        )
    _mix_path, backup, _meta_file = paths
    resolved_root = project.root.resolve()
    try:
        if (
            backup.is_symlink()
            or not backup.is_file()
            or not backup.resolve().is_relative_to(resolved_root)
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No original audio to compare: the mix is not polished.",
            )
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No original audio to compare: the mix is not polished.",
        ) from exc
    return backup


def _parse_loudnorm_stats(stderr: str) -> dict[str, float] | None:
    matches = _LOUDNORM_JSON_RE.findall(stderr)
    if not matches:
        return None
    try:
        raw = json.loads(matches[-1])
    except ValueError:
        return None
    required = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
    parsed: dict[str, float] = {}
    for key in required:
        try:
            val = float(raw[key])
        except (KeyError, TypeError, ValueError):
            return None
        if not math.isfinite(val):
            return None
        parsed[key] = val
    return parsed


def _ffmpeg_timeout_for_audio(audio_path: Path) -> int:
    """Scale FFmpeg polish timeout for long-form mixes (60-90+ min)."""
    try:
        duration = float(sf.info(str(audio_path)).duration)
    except (OSError, RuntimeError, ValueError):
        return _FFMPEG_TIMEOUT_SECONDS
    if not math.isfinite(duration) or duration <= 0.0:
        return _FFMPEG_TIMEOUT_SECONDS
    return min(
        _MAX_FFMPEG_TIMEOUT_SECONDS,
        max(_FFMPEG_TIMEOUT_SECONDS, int(math.ceil(duration * 0.25)) + 120),
    )


def _run_ffmpeg(
    args: list[str], *, timeout_seconds: int = _FFMPEG_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["ffmpeg", "-hide_banner", "-y", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
        )
    except FileNotFoundError as exc:
        # Same contract as audio uploads: a missing system dependency is 503, not a crash.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="FFmpeg is not installed or not on PATH.",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Audio polish timed out while processing the track.",
        ) from exc
    except subprocess.CalledProcessError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not polish audio track with FFmpeg.",
        ) from exc


def polish_project_mix(project: Project, preset: AudioPolishPreset) -> PolishPresetSpec:
    """Apply two-pass EBU R128 mastering to ``inputs/mix.wav``, backing up the original first."""
    spec = POLISH_PRESETS[preset]
    mix_path, backup, meta_file = require_safe_polish_targets(project)
    if not backup.is_file():
        tmp_backup = mix_path.parent / f".tmp_backup_{uuid.uuid4().hex[:8]}.wav"
        try:
            shutil.copyfile(mix_path, tmp_backup)
            os.replace(tmp_backup, backup)
        finally:
            tmp_backup.unlink(missing_ok=True)

    # Always process from the clean original backup so trying presets never degrades audio.
    source_path = backup
    ffmpeg_timeout = _ffmpeg_timeout_for_audio(source_path)
    base_loudnorm = f"loudnorm=I={spec.target_lufs}:TP={spec.true_peak_dbtp}:LRA={spec.lra}"
    pass1_chain = ",".join((*spec.pre_filters, f"{base_loudnorm}:print_format=json"))
    pass1 = _run_ffmpeg(
        ["-i", str(source_path), "-af", pass1_chain, "-f", "null", "-"],
        timeout_seconds=ffmpeg_timeout,
    )
    stats = _parse_loudnorm_stats(pass1.stderr)

    if stats is not None:
        loudnorm_pass2 = (
            f"{base_loudnorm}"
            f":measured_I={stats['input_i']}"
            f":measured_TP={stats['input_tp']}"
            f":measured_LRA={stats['input_lra']}"
            f":measured_thresh={stats['input_thresh']}"
            f":offset={stats['target_offset']}"
            ":linear=true:print_format=summary"
        )
    else:
        loudnorm_pass2 = base_loudnorm

    pass2_chain = ",".join((*spec.pre_filters, loudnorm_pass2))
    tmp_out = mix_path.parent / f".polished_{uuid.uuid4().hex[:8]}.wav"
    try:
        _run_ffmpeg(
            [
                "-i",
                str(source_path),
                "-af",
                pass2_chain,
                "-ar",
                "44100",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(tmp_out),
            ],
            timeout_seconds=ffmpeg_timeout,
        )
        os.replace(tmp_out, mix_path)
    finally:
        tmp_out.unlink(missing_ok=True)

    atomic_write(
        meta_file,
        json.dumps(
            {
                "preset": spec.id,
                "polished_at": datetime.now(UTC).isoformat(timespec="microseconds"),
            },
            indent=2,
        ),
    )
    return spec


def revert_project_mix(project: Project) -> None:
    """Restore ``inputs/mix.wav`` from the pre-polish original backup."""
    paths = _safe_polish_paths(project)
    if paths is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or symlinked mix audio path.",
        )
    mix_path, backup, _meta_file = paths
    if not backup.is_file() or backup.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No original audio backup available to revert to.",
        )
    tmp_restore = mix_path.parent / f".restore_{uuid.uuid4().hex[:8]}.wav"
    try:
        shutil.copyfile(backup, tmp_restore)
        os.replace(tmp_restore, mix_path)
    finally:
        tmp_restore.unlink(missing_ok=True)
    clear_polish_backup(project)
