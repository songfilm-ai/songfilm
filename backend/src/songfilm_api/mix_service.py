# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Audio Mix Studio orchestration service wrapping the weaveshift engine."""

from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import numpy as np
import soundfile as sf
from fastapi import HTTPException, UploadFile, status
from mvdirector.models import ProjectMode
from pydantic import ValidationError
from weaveshift import audio as ws_audio
from weaveshift import cues as ws_cues
from weaveshift import plan as ws_plan
from weaveshift import rendering as ws_rendering

from songfilm_api import service as video_service
from songfilm_api.config import Settings, get_settings
from songfilm_api.mix_profiles import BUILTIN_PROFILE_NAMES, ScoringProfileSchema
from songfilm_api.mix_schemas import (
    ExecuteSetlistRequest,
    ExecuteTwoTrackRequest,
    MixCapabilities,
    MixJobKind,
    MixJobOut,
    MixJobStatus,
    MixTrackInfo,
    PlanSetlistRequest,
    PlanTwoTrackRequest,
    PreviewTwoTrackRequest,
    SendMixToVideoRequest,
    TrackMismatch,
    ValidateTrackSetResponse,
    VideoCueRow,
    VideoCueSheetResponse,
)
from songfilm_api.schemas import ProjectDetail

logger = logging.getLogger(__name__)

ALLOWED_UPLOAD_SUFFIXES = frozenset({".wav", ".wave", ".mp3"})
ALLOWED_OUTPUT_FORMATS = frozenset({"wav", "mp3"})
ALLOWED_VOCAL_METHODS = frozenset({"auto", "heuristic", "none", "demucs"})
NON_TERMINAL_STATUSES = frozenset({"queued", "analyzing", "scoring", "rendering"})
HISTORY_JOB_KINDS: tuple[MixJobKind, ...] = (
    "plan_two_track",
    "execute_two_track",
    "plan_setlist",
    "execute_setlist",
)

_SAFE_FILE_ID_RE = re.compile(r"^mixf_[a-f0-9]{16}$")
_SAFE_JOB_ID_RE = re.compile(r"^mixj_[a-f0-9]{16}$")

_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="songfilm-mix")


def _utc_now_ms() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


@contextmanager
def _connect_db(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _require_file_id(file_id: str) -> str:
    if not _SAFE_FILE_ID_RE.fullmatch(file_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mix file not found.")
    return file_id


def _require_job_id(job_id: str) -> str:
    if not _SAFE_JOB_ID_RE.fullmatch(job_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mix job not found.")
    return job_id


def _sanitize_audio_info(info: dict[str, Any]) -> dict[str, Any]:
    """Strip server filesystem paths before persisting or returning audio metadata."""
    return {k: v for k, v in info.items() if k != "path"}


_BIDI_CONTROL_CHARS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _sanitize_upload_filename(raw_name: str | None) -> tuple[str, str]:
    cleaned = (raw_name or "upload.wav").replace("\\", "/").strip()
    if any(
        ord(ch) < 32
        or 0x7F <= ord(ch) <= 0x9F
        or ch in ("\u2028", "\u2029")
        or ch in _BIDI_CONTROL_CHARS
        for ch in cleaned
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid filename.",
        )
    name = Path(cleaned).name.lstrip(".")
    suffix = Path(name).suffix.lower()
    if not name or suffix not in ALLOWED_UPLOAD_SUFFIXES:
        allowed = ", ".join(sorted(ALLOWED_UPLOAD_SUFFIXES))
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported file extension '{suffix}'. Allowed: {allowed}",
        )
    return name, suffix


def _demucs_installed() -> bool:
    return importlib.util.find_spec("demucs") is not None


def get_capabilities() -> MixCapabilities:
    settings = get_settings()
    installed = _demucs_installed()
    allowed = settings.allow_demucs
    return MixCapabilities(
        demucs_allowed=allowed,
        demucs_installed=installed,
        demucs_available=bool(allowed and installed),
        max_upload_mb=settings.max_upload_mb,
        max_track_duration_sec=settings.max_mix_track_duration_sec,
        max_setlist_total_duration_sec=settings.max_setlist_total_duration_sec,
        builtin_profiles=list(BUILTIN_PROFILE_NAMES),
    )


def _validate_vocal_method(vocal_method: str, settings: Settings) -> None:
    if vocal_method not in ALLOWED_VOCAL_METHODS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid vocal_method '{vocal_method}'.",
        )
    if vocal_method in ("demucs", "auto"):
        if not settings.allow_demucs:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"vocal_method='{vocal_method}' is disabled on this server "
                    "(set SONGFILM_ALLOW_DEMUCS=true to enable neural Demucs separation)."
                ),
            )
        if not _demucs_installed():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Neural vocal separation (Demucs) is not installed in this environment.",
            )


def _validate_custom_profile_toml(profile_toml: str | None) -> None:
    if profile_toml is None:
        return
    try:
        ScoringProfileSchema.from_toml(profile_toml)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=json.loads(exc.json(include_input=False)),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid profile_toml: {exc}",
        ) from exc


def _resolve_stored_path(mix_dir: Path, stored_name: str) -> Path:
    if (
        not stored_name
        or "/" in stored_name
        or "\\" in stored_name
        or stored_name.startswith(".")
        or ".." in stored_name
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid stored mix file reference.",
        )
    root = mix_dir.resolve()
    candidate = mix_dir / stored_name
    if candidate.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to symlinked mix files is not permitted.",
        )
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access outside mix storage directory is not permitted.",
        )
    return resolved


def _row_to_track_info(row: sqlite3.Row) -> MixTrackInfo:
    info = json.loads(row["info_json"]) if row["info_json"] else {}
    return MixTrackInfo(
        id=row["id"],
        filename=row["filename"],
        samplerate=int(info.get("samplerate", 0)),
        channels=int(info.get("channels", 0)),
        subtype=str(info.get("subtype", "")),
        format=str(info.get("format", "")),
        duration_sec=float(info.get("duration_sec", 0.0)),
        lossless=bool(info.get("lossless", False)),
    )


def _row_to_job_out(row: sqlite3.Row) -> MixJobOut:
    return MixJobOut(
        id=row["id"],
        kind=cast(MixJobKind, row["kind"]),
        status=cast(MixJobStatus, row["status"]),
        profile_name=row["profile_name"],
        plan_job_id=row["plan_job_id"],
        result=json.loads(row["result_json"]) if row["result_json"] else None,
        error=row["error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _get_file_row(db_path: Path, file_id: str) -> sqlite3.Row:
    _require_file_id(file_id)
    with _connect_db(db_path) as conn:
        row = conn.execute("SELECT * FROM mix_files WHERE id = ?", (file_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mix file not found.")
    return row


def _register_file(
    db_path: Path,
    *,
    file_id: str,
    filename: str,
    stored_name: str,
    kind: str,
    size_bytes: int,
    info: dict[str, Any] | None,
) -> MixTrackInfo:
    now = _utc_now_ms()
    clean_info = _sanitize_audio_info(info) if info is not None else None
    with _connect_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO mix_files (
                id, filename, stored_name, kind, size_bytes, info_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id,
                filename,
                stored_name,
                kind,
                size_bytes,
                json.dumps(clean_info) if clean_info is not None else None,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM mix_files WHERE id = ?", (file_id,)).fetchone()
    assert row is not None
    return _row_to_track_info(row)


def _register_generated_file(
    db_path: Path,
    mix_dir: Path,
    path: Path,
    *,
    file_id: str,
    filename: str,
    kind: str,
) -> str:
    resolved = _resolve_stored_path(mix_dir, path.name)
    size_bytes = resolved.stat().st_size if resolved.is_file() else 0
    info: dict[str, Any] | None = None
    if kind in ("render", "snippet"):
        try:
            info = _sanitize_audio_info(ws_audio.audio_info(resolved))
        except Exception:
            logger.warning("Could not probe audio_info for generated file %s", file_id)
    _register_file(
        db_path,
        file_id=file_id,
        filename=filename,
        stored_name=path.name,
        kind=kind,
        size_bytes=size_bytes,
        info=info,
    )
    return file_id


# ---------------------------------------------------------------------------
# Tracks: upload, sample synthesis, validation, streaming, delete
# ---------------------------------------------------------------------------


def _strip_mix_audio_metadata(path: Path, suffix: str) -> None:
    """Re-mux or re-encode an uploaded mix track via FFmpeg to strip RIFF/ID3/cover-art tags."""
    tmp_clean = path.with_name(f".clean_{uuid.uuid4().hex[:12]}{suffix}")
    base_cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-fflags",
        "+bitexact",
        "-vn",
    ]
    try:
        if suffix == ".mp3":
            try:
                subprocess.run(
                    [*base_cmd, "-c:a", "copy", "-f", "mp3", str(tmp_clean)],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except subprocess.CalledProcessError:
                tmp_clean.unlink(missing_ok=True)
                subprocess.run(
                    [*base_cmd, "-c:a", "libmp3lame", "-q:a", "2", "-f", "mp3", str(tmp_clean)],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
        elif suffix in (".wav", ".wave"):
            subprocess.run(
                [*base_cmd, "-c:a", "pcm_s16le", "-f", "wav", str(tmp_clean)],
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unsupported audio format '{suffix}'.",
            )
        os.replace(tmp_clean, path)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="FFmpeg is not installed on the server.",
        ) from exc
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Could not sanitize uploaded audio track.",
        ) from exc
    finally:
        tmp_clean.unlink(missing_ok=True)


def upload_track(upload: UploadFile) -> MixTrackInfo:
    settings = get_settings()
    safe_filename, suffix = _sanitize_upload_filename(upload.filename)
    mix_dir = settings.mix_dir
    file_id = f"mixf_{uuid.uuid4().hex[:16]}"
    stored_name = f"{file_id}{suffix}"
    dest = mix_dir / stored_name
    tmp_path = mix_dir / f".upload_{uuid.uuid4().hex[:12]}{suffix}"

    total = 0
    try:
        with tmp_path.open("wb") as handle:
            while True:
                chunk = upload.file.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > settings.max_upload_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Uploaded file exceeds {settings.max_upload_mb} MB limit.",
                    )
                handle.write(chunk)
        tmp_path.replace(dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise

    try:
        validated = ws_audio.validate_audio_input(str(dest), "Track")
        info = ws_audio.audio_info(validated)
        duration = float(cast(float, info.get("duration_sec", 0.0)))
        if duration > settings.max_mix_track_duration_sec:
            raise ValueError(
                f"Track duration {duration:.0f}s exceeds the "
                f"{settings.max_mix_track_duration_sec}s limit."
            )
        _strip_mix_audio_metadata(dest, suffix)
        info = ws_audio.audio_info(dest)
        size_bytes = dest.stat().st_size
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    except (ValueError, FileNotFoundError) as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception:
        dest.unlink(missing_ok=True)
        raise

    return _register_file(
        settings.db_path,
        file_id=file_id,
        filename=safe_filename,
        stored_name=stored_name,
        kind="upload",
        size_bytes=size_bytes,
        info=info,
    )


def _synthesize_sample_track(
    dest: Path,
    *,
    bpm: float,
    root_hz: float,
    duration_sec: float = 16.0,
    sr: int = 44100,
) -> None:
    """Synthesize a clean 44.1 kHz stereo PCM_16 demo track with intro/peak/outro dynamics."""
    n = int(duration_sec * sr)
    t = np.arange(n, dtype=np.float32) / sr
    beat_period = 60.0 / bpm
    beat_phase = np.mod(t, beat_period)
    kick = np.exp(-beat_phase * 18.0) * np.sin(
        2.0 * np.pi * (55.0 + 70.0 * np.exp(-beat_phase * 22.0)) * beat_phase
    )
    # Soft intro and outro so WeaveShift finds clean, musical handoff points.
    env = np.ones_like(t)
    fade_samples = int(2.5 * sr)
    env[:fade_samples] = np.linspace(0.25, 1.0, fade_samples, dtype=np.float32)
    env[-fade_samples:] = np.linspace(1.0, 0.2, fade_samples, dtype=np.float32)
    # Mid-track chorus energy lift for clear video cue peak detection.
    lift = np.where((t >= duration_sec * 0.35) & (t <= duration_sec * 0.72), 1.25, 0.85).astype(
        np.float32
    )
    pad_l = (
        0.22 * np.sin(2.0 * np.pi * root_hz * t)
        + 0.14 * np.sin(2.0 * np.pi * (root_hz * 1.25) * t)
        + 0.10 * np.sin(2.0 * np.pi * (root_hz * 1.5) * t)
    )
    pad_r = (
        0.22 * np.sin(2.0 * np.pi * root_hz * t + 0.15)
        + 0.14 * np.sin(2.0 * np.pi * (root_hz * 1.25) * t + 0.25)
        + 0.10 * np.sin(2.0 * np.pi * (root_hz * 1.5) * t + 0.35)
    )
    left = np.clip((0.36 * kick + pad_l) * env * lift * 0.7, -0.92, 0.92)
    right = np.clip((0.36 * kick + pad_r) * env * lift * 0.7, -0.92, 0.92)
    stereo = np.stack([left, right], axis=1)
    sf.write(str(dest), stereo, sr, format="WAV", subtype="PCM_16")


def load_sample_tracks() -> list[MixTrackInfo]:
    """Generate 3 format-compatible synthetic demo WAV tracks for instant Audio Mix testing."""
    settings = get_settings()
    mix_dir = settings.mix_dir
    specs = [
        ("01_midnight_pulse_edm_120bpm.wav", 120.0, 220.0),
        ("02_neon_drift_edm_122bpm.wav", 122.0, 246.94),
        ("03_afterglow_finale_120bpm.wav", 120.0, 196.0),
    ]
    created: list[MixTrackInfo] = []
    for filename, bpm, root_hz in specs:
        file_id = f"mixf_{uuid.uuid4().hex[:16]}"
        stored_name = f"{file_id}.wav"
        dest = mix_dir / stored_name
        _synthesize_sample_track(dest, bpm=bpm, root_hz=root_hz)
        info = ws_audio.audio_info(dest)
        created.append(
            _register_file(
                settings.db_path,
                file_id=file_id,
                filename=filename,
                stored_name=stored_name,
                kind="upload",
                size_bytes=dest.stat().st_size,
                info=info,
            )
        )
    return created


def get_track(track_id: str) -> MixTrackInfo:
    settings = get_settings()
    row = _get_file_row(settings.db_path, track_id)
    return _row_to_track_info(row)


def resolve_mix_file(file_id: str) -> tuple[Path, str, str]:
    settings = get_settings()
    row = _get_file_row(settings.db_path, file_id)
    resolved = _resolve_stored_path(settings.mix_dir, row["stored_name"])
    if not resolved.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mix file no longer exists on disk.",
        )
    suffix = resolved.suffix.lower()
    kind = str(row["kind"])
    if kind == "upload":
        download_name = str(row["filename"])
    elif kind == "render":
        download_name = f"songfilm-mix-{file_id}{suffix}"
    elif kind == "snippet":
        download_name = f"transition-preview-{file_id}{suffix}"
    elif kind == "cue_csv":
        download_name = f"video-cues-{file_id}.csv"
    else:
        download_name = str(row["filename"])

    media_type = {
        ".wav": "audio/wav",
        ".wave": "audio/wav",
        ".mp3": "audio/mpeg",
        ".csv": "text/csv; charset=utf-8",
    }.get(suffix, "application/octet-stream")
    return resolved, download_name, media_type


def delete_track(track_id: str) -> None:
    settings = get_settings()
    row = _get_file_row(settings.db_path, track_id)
    resolved = _resolve_stored_path(settings.mix_dir, row["stored_name"])
    with _connect_db(settings.db_path) as conn:
        conn.execute("DELETE FROM mix_files WHERE id = ?", (track_id,))
    resolved.unlink(missing_ok=True)


def validate_track_set(track_ids: list[str]) -> ValidateTrackSetResponse:
    settings = get_settings()
    if len(track_ids) < 2:
        if len(track_ids) == 1:
            _get_file_row(settings.db_path, track_ids[0])
        return ValidateTrackSetResponse(compatible=True, mismatches=[])

    rows = [_get_file_row(settings.db_path, tid) for tid in track_ids]
    first = rows[0]
    first_info = json.loads(first["info_json"]) if first["info_json"] else {}
    mismatches: list[TrackMismatch] = []
    for row in rows[1:]:
        info = json.loads(row["info_json"]) if row["info_json"] else {}
        for field_name in ws_audio.compatibility_fields(first_info, info):
            if first_info.get(field_name) != info.get(field_name):
                mismatches.append(
                    TrackMismatch(
                        field=field_name,
                        first_track_id=first["id"],
                        first_value=first_info.get(field_name),
                        track_id=row["id"],
                        value=info.get(field_name),
                    )
                )
    return ValidateTrackSetResponse(compatible=not mismatches, mismatches=mismatches)


# ---------------------------------------------------------------------------
# Engine serialization helpers (stateless JSON-safe payloads)
# ---------------------------------------------------------------------------


def _candidate_to_dict(cand: ws_audio.SetlistTransition) -> dict[str, Any]:
    kind = "natural" if isinstance(cand, ws_audio.NaturalTransition) else "candidate"
    return {"__type__": kind, **asdict(cand)}


def _dict_to_candidate(data: dict[str, Any]) -> ws_audio.SetlistTransition:
    copy = dict(data)
    kind = copy.pop("__type__")
    if kind == "natural":
        return ws_audio.NaturalTransition(**copy)
    return ws_audio.TransitionCandidate(**copy)


def _write_temp_profile(mix_dir: Path, profile_toml: str) -> Path:
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=".profile_",
        suffix=".toml",
        dir=mix_dir,
        delete=False,
    ) as tmp:
        tmp.write(profile_toml)
        return Path(tmp.name)


def _safe_job_error(exc: Exception, data_dir: Path) -> str:
    if isinstance(exc, (ValueError, PermissionError)):
        return str(exc).replace(str(data_dir), "<data>")
    logger.exception("Unexpected audio mix job failure")
    return "Internal error while processing this mix job; see server logs."


def _set_job_status(db_path: Path, job_id: str, job_status: MixJobStatus) -> None:
    with _connect_db(db_path) as conn:
        conn.execute(
            "UPDATE mix_jobs SET status = ?, updated_at = ? WHERE id = ?",
            (job_status, _utc_now_ms(), job_id),
        )


def _finish_job(
    db_path: Path,
    job_id: str,
    *,
    result: dict[str, Any] | None = None,
    plan_payload: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    final_status: MixJobStatus = "failed" if error else "done"
    with _connect_db(db_path) as conn:
        conn.execute(
            """
            UPDATE mix_jobs
            SET status = ?,
                result_json = ?,
                plan_payload_json = COALESCE(?, plan_payload_json),
                error = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                final_status,
                json.dumps(result) if result is not None else None,
                json.dumps(plan_payload) if plan_payload is not None else None,
                error,
                _utc_now_ms(),
                job_id,
            ),
        )


def _create_job_row(
    db_path: Path,
    *,
    kind: MixJobKind,
    profile_name: str | None = None,
    plan_job_id: str | None = None,
) -> MixJobOut:
    job_id = f"mixj_{uuid.uuid4().hex[:16]}"
    now = _utc_now_ms()
    with _connect_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO mix_jobs (
                id, kind, status, profile_name, plan_job_id,
                result_json, plan_payload_json, error, created_at, updated_at
            ) VALUES (?, ?, 'queued', ?, ?, NULL, NULL, NULL, ?, ?)
            """,
            (job_id, kind, profile_name, plan_job_id, now, now),
        )
        row = conn.execute("SELECT * FROM mix_jobs WHERE id = ?", (job_id,)).fetchone()
    assert row is not None
    return _row_to_job_out(row)


def _get_job_row(db_path: Path, job_id: str) -> sqlite3.Row:
    _require_job_id(job_id)
    with _connect_db(db_path) as conn:
        row = conn.execute("SELECT * FROM mix_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mix job not found.")
    return row


def _require_done_plan_row(
    db_path: Path, plan_job_id: str, expected_kind: MixJobKind, not_found_detail: str
) -> sqlite3.Row:
    row = _get_job_row(db_path, plan_job_id)
    if row["kind"] != expected_kind:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=not_found_detail)
    if row["status"] != "done" or not row["plan_payload_json"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Plan job is not ready (status={row['status']}).",
        )
    return row


def _track_path_for_id(db_path: Path, mix_dir: Path, track_id: str) -> tuple[Path, str]:
    row = _get_file_row(db_path, track_id)
    path = _resolve_stored_path(mix_dir, row["stored_name"])
    if not path.is_file():
        raise ValueError(f"Source track {track_id} is missing from disk.")
    return path, str(row["filename"])


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------


def _run_plan_two_track(
    settings: Settings,
    job_id: str,
    track_a_id: str,
    track_b_id: str,
    profile_name: str,
    profile_toml: str | None,
    mode: str,
    vocal_method: str,
) -> None:
    db_path = settings.db_path
    mix_dir = settings.mix_dir
    _set_job_status(db_path, job_id, "analyzing")
    temp_profile: Path | None = None
    try:
        path_a, name_a = _track_path_for_id(db_path, mix_dir, track_a_id)
        path_b, name_b = _track_path_for_id(db_path, mix_dir, track_b_id)
        effective_mode = mode
        if profile_toml is not None:
            temp_profile = _write_temp_profile(mix_dir, profile_toml)
            effective_mode = "profile"
        elif profile_name not in BUILTIN_PROFILE_NAMES:
            raise ValueError(f"Unknown built-in profile '{profile_name}'.")
        _set_job_status(db_path, job_id, "scoring")
        mix_plan = ws_plan.plan_two_track_mix(
            str(path_a),
            str(path_b),
            mode=effective_mode,
            profile=profile_name,
            scoring_config=str(temp_profile) if temp_profile else None,
            vocal_method=vocal_method,
        )
        result: dict[str, Any] = {
            "recommended_name": mix_plan.recommended_name,
            "ranked": mix_plan.ranked,
            "track_a_title": Path(name_a).stem,
            "track_b_title": Path(name_b).stem,
            "track_a_info": _sanitize_audio_info(mix_plan.track_a_wav_info),
            "track_b_info": _sanitize_audio_info(mix_plan.track_b_wav_info),
        }
        plan_payload: dict[str, Any] = {
            "track_a_id": track_a_id,
            "track_b_id": track_b_id,
            "track_a_title": Path(name_a).stem,
            "track_b_title": Path(name_b).stem,
            "track_a_subtype": ws_audio.resolve_wav_export_subtype(
                [mix_plan.track_a_wav_info, mix_plan.track_b_wav_info]
            ),
            "candidates": [_candidate_to_dict(c) for c in mix_plan.candidates],
        }
        _finish_job(db_path, job_id, result=result, plan_payload=plan_payload)
    except Exception as exc:
        _finish_job(db_path, job_id, error=_safe_job_error(exc, settings.data_dir))
    finally:
        if temp_profile is not None:
            temp_profile.unlink(missing_ok=True)


def _run_render_two_track(
    settings: Settings,
    job_id: str,
    plan_job_id: str,
    candidate_name: str,
    output_format: str,
) -> None:
    db_path = settings.db_path
    mix_dir = settings.mix_dir
    _set_job_status(db_path, job_id, "rendering")
    try:
        if output_format not in ALLOWED_OUTPUT_FORMATS:
            raise ValueError(f"Unsupported output format '{output_format}'.")
        plan_row = _get_job_row(db_path, plan_job_id)
        if plan_row["status"] != "done" or not plan_row["plan_payload_json"]:
            raise ValueError("Plan job is not ready.")
        payload = json.loads(plan_row["plan_payload_json"])

        candidates: list[dict[str, Any]] = payload["candidates"]
        candidate_dict = next((c for c in candidates if c.get("name") == candidate_name), None)
        if candidate_dict is None:
            available = ", ".join(str(c.get("name", "?")) for c in candidates)
            raise ValueError(f"Unknown candidate '{candidate_name}'. Available: {available}")
        candidate = _dict_to_candidate(candidate_dict)
        if not isinstance(candidate, ws_audio.TransitionCandidate):
            raise ValueError("Two-track render requires a scored transition candidate.")

        path_a, _ = _track_path_for_id(db_path, mix_dir, payload["track_a_id"])
        path_b, _ = _track_path_for_id(db_path, mix_dir, payload["track_b_id"])
        seg_a = ws_audio.load_audio_segment(path_a)
        seg_b = ws_audio.load_audio_segment(path_b)

        suffix = f".{output_format}"
        out_id = f"mixf_{uuid.uuid4().hex[:16]}"
        snip_id = f"mixf_{uuid.uuid4().hex[:16]}"
        out_path = mix_dir / f"{out_id}{suffix}"
        snip_path = mix_dir / f"{snip_id}{suffix}"

        ws_rendering.render_candidate(
            seg_a,
            seg_b,
            candidate,
            out_path,
            snippet_path=snip_path,
            output_subtype=payload.get("track_a_subtype") if output_format == "wav" else None,
        )

        _register_generated_file(
            db_path,
            mix_dir,
            out_path,
            file_id=out_id,
            filename=f"songfilm-mix{suffix}",
            kind="render",
        )
        _register_generated_file(
            db_path,
            mix_dir,
            snip_path,
            file_id=snip_id,
            filename=f"transition-preview{suffix}",
            kind="snippet",
        )
        _finish_job(
            db_path,
            job_id,
            result={
                "output_file_id": out_id,
                "snippet_file_id": snip_id,
                "candidate_name": candidate_name,
                "output_format": output_format,
            },
        )
    except Exception as exc:
        _finish_job(db_path, job_id, error=_safe_job_error(exc, settings.data_dir))


def _run_plan_setlist(
    settings: Settings,
    job_id: str,
    track_ids: list[str],
    titles: list[str],
    profile_name: str,
    profile_toml: str | None,
    transition_mode: str,
    vocal_method: str,
    transition_overrides: list[dict[str, Any]] | None,
) -> None:
    db_path = settings.db_path
    mix_dir = settings.mix_dir
    _set_job_status(db_path, job_id, "analyzing")
    temp_profile: Path | None = None
    try:
        track_paths = [str(_track_path_for_id(db_path, mix_dir, tid)[0]) for tid in track_ids]
        manifest_settings: dict[str, Any] = {}
        if transition_overrides:
            manifest_settings["transition_overrides"] = transition_overrides
        effective_mode = transition_mode
        if profile_toml is not None:
            temp_profile = _write_temp_profile(mix_dir, profile_toml)
            effective_mode = "profile"
        elif profile_name not in BUILTIN_PROFILE_NAMES:
            raise ValueError(f"Unknown built-in profile '{profile_name}'.")

        specs = [
            ws_plan.TrackSpec(path=path, title=title)
            for path, title in zip(track_paths, titles, strict=True)
        ]
        _set_job_status(db_path, job_id, "scoring")
        mix_plan = ws_plan.plan_setlist_mix(
            specs,
            manifest_settings=manifest_settings,
            transition_mode=effective_mode,
            profile=profile_name,
            scoring_config=str(temp_profile) if temp_profile else None,
            vocal_method=vocal_method,
        )

        clean_wav_infos = [_sanitize_audio_info(info) for info in mix_plan.wav_infos]
        junctions_out = [
            {
                "index": junction.index,
                "from_title": junction.from_title,
                "to_title": junction.to_title,
                "selected_candidate": junction.selected.name,
                "override_mode": junction.override_mode,
                "mix_transition_start_sec": junction.mix_transition_start_sec,
                "next_track_source_zero_in_mix_sec": junction.next_track_source_zero_in_mix_sec,
                "ranked": junction.ranked,
            }
            for junction in mix_plan.junctions
        ]
        result: dict[str, Any] = {
            "tracks": titles,
            "junctions": junctions_out,
            "wav_infos": clean_wav_infos,
            "track_source_zero_in_mix_sec": [round(x, 3) for x in mix_plan.source_zero_in_mix_sec],
        }
        plan_payload: dict[str, Any] = {
            "track_ids": track_ids,
            "titles": titles,
            "wav_infos": clean_wav_infos,
            "source_zero_in_mix_sec": [float(x) for x in mix_plan.source_zero_in_mix_sec],
            "junctions": [
                {
                    "index": junction.index,
                    "from_title": junction.from_title,
                    "to_title": junction.to_title,
                    "mix_transition_start_sec": junction.mix_transition_start_sec,
                    "selected": _candidate_to_dict(junction.selected),
                }
                for junction in mix_plan.junctions
            ],
        }
        _finish_job(db_path, job_id, result=result, plan_payload=plan_payload)
    except Exception as exc:
        _finish_job(db_path, job_id, error=_safe_job_error(exc, settings.data_dir))
    finally:
        if temp_profile is not None:
            temp_profile.unlink(missing_ok=True)


def _run_render_setlist(
    settings: Settings,
    job_id: str,
    plan_job_id: str,
    make_snippets: bool,
    output_format: str,
) -> None:
    db_path = settings.db_path
    mix_dir = settings.mix_dir
    _set_job_status(db_path, job_id, "rendering")
    try:
        if output_format not in ALLOWED_OUTPUT_FORMATS:
            raise ValueError(f"Unsupported output format '{output_format}'.")
        plan_row = _get_job_row(db_path, plan_job_id)
        if plan_row["status"] != "done" or not plan_row["plan_payload_json"]:
            raise ValueError("Setlist plan job is not ready.")
        payload = json.loads(plan_row["plan_payload_json"])

        track_paths = [_track_path_for_id(db_path, mix_dir, tid)[0] for tid in payload["track_ids"]]
        segments = [ws_audio.load_audio_segment(p) for p in track_paths]
        source_subtype = ws_audio.resolve_wav_export_subtype(payload["wav_infos"])

        final = segments[0]
        snippet_requests: list[tuple[int, str, float]] = []
        for junction in payload["junctions"]:
            i = int(junction["index"]) - 1
            selected = _dict_to_candidate(junction["selected"])
            mix_transition_start_ms = ws_audio.sec_to_ms(junction["mix_transition_start_sec"])
            tail = ws_rendering.build_transition_audio(segments[i], segments[i + 1], selected).body
            final = final[:mix_transition_start_ms] + tail
            if make_snippets:
                snippet_requests.append(
                    (
                        int(junction["index"]),
                        f"{junction['from_title']} → {junction['to_title']}",
                        float(junction["mix_transition_start_sec"]),
                    )
                )

        final_gain_db = round(-1.0 - final.max_dBFS, 3) if final.max_dBFS > -1.0 else 0.0
        final = ws_rendering.apply_final_peak_guard(final, target_dbfs=-1.0)

        suffix = f".{output_format}"
        export_subtype = source_subtype if output_format == "wav" else None
        out_id = f"mixf_{uuid.uuid4().hex[:16]}"
        out_path = mix_dir / f"{out_id}{suffix}"
        ws_rendering.export_audio(final, out_path, export_subtype)
        _register_generated_file(
            db_path,
            mix_dir,
            out_path,
            file_id=out_id,
            filename=f"songfilm-setlist-mix{suffix}",
            kind="render",
        )

        snippets: list[dict[str, Any]] = []
        for idx, label, start_sec in snippet_requests:
            start_ms = ws_audio.sec_to_ms(max(0.0, start_sec - 12.0))
            end_ms = ws_audio.sec_to_ms(min(len(final) / 1000.0, start_sec + 24.0))
            snip_id = f"mixf_{uuid.uuid4().hex[:16]}"
            snip_path = mix_dir / f"{snip_id}{suffix}"
            ws_rendering.export_audio(final[start_ms:end_ms], snip_path, export_subtype)
            _register_generated_file(
                db_path,
                mix_dir,
                snip_path,
                file_id=snip_id,
                filename=f"transition-{idx}{suffix}",
                kind="snippet",
            )
            snippets.append({"junction_index": idx, "label": label, "file_id": snip_id})

        _finish_job(
            db_path,
            job_id,
            result={
                "output_file_id": out_id,
                "duration_sec": round(len(final) / 1000.0, 3),
                "final_gain_db": final_gain_db,
                "output_format": output_format,
                "snippets": snippets,
            },
        )
    except Exception as exc:
        _finish_job(db_path, job_id, error=_safe_job_error(exc, settings.data_dir))


# ---------------------------------------------------------------------------
# Public job dispatch, inspection, history, deletion
# ---------------------------------------------------------------------------


def create_plan_two_track_job(req: PlanTwoTrackRequest) -> MixJobOut:
    settings = get_settings()
    _validate_custom_profile_toml(req.profile_toml)
    _validate_vocal_method(req.vocal_method, settings)
    _get_file_row(settings.db_path, req.track_a_id)
    _get_file_row(settings.db_path, req.track_b_id)

    job = _create_job_row(
        settings.db_path,
        kind="plan_two_track",
        profile_name=req.profile_name,
    )
    _EXECUTOR.submit(
        _run_plan_two_track,
        settings,
        job.id,
        req.track_a_id,
        req.track_b_id,
        req.profile_name,
        req.profile_toml,
        req.mode,
        req.vocal_method,
    )
    return job


def _require_candidate_in_plan(plan_row: sqlite3.Row, candidate_name: str) -> None:
    payload = json.loads(plan_row["plan_payload_json"])
    names = [str(c.get("name", "")) for c in payload.get("candidates") or []]
    if candidate_name not in names:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown candidate '{candidate_name}'. Available: {', '.join(names)}",
        )


def create_preview_two_track_job(plan_job_id: str, req: PreviewTwoTrackRequest) -> MixJobOut:
    settings = get_settings()
    plan_row = _require_done_plan_row(
        settings.db_path, plan_job_id, "plan_two_track", "Two-track plan job not found."
    )
    _require_candidate_in_plan(plan_row, req.candidate_name)
    job = _create_job_row(
        settings.db_path,
        kind="preview_two_track",
        profile_name=plan_row["profile_name"],
        plan_job_id=plan_job_id,
    )
    _EXECUTOR.submit(
        _run_render_two_track, settings, job.id, plan_job_id, req.candidate_name, "wav"
    )
    return job


def create_execute_two_track_job(plan_job_id: str, req: ExecuteTwoTrackRequest) -> MixJobOut:
    settings = get_settings()
    plan_row = _require_done_plan_row(
        settings.db_path, plan_job_id, "plan_two_track", "Two-track plan job not found."
    )
    _require_candidate_in_plan(plan_row, req.candidate_name)
    job = _create_job_row(
        settings.db_path,
        kind="execute_two_track",
        profile_name=plan_row["profile_name"],
        plan_job_id=plan_job_id,
    )
    _EXECUTOR.submit(
        _run_render_two_track,
        settings,
        job.id,
        plan_job_id,
        req.candidate_name,
        req.output_format,
    )
    return job


def create_plan_setlist_job(req: PlanSetlistRequest) -> MixJobOut:
    settings = get_settings()
    if req.titles is not None and len(req.titles) != len(req.track_ids):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="titles must have the same length as track_ids.",
        )
    _validate_custom_profile_toml(req.profile_toml)
    _validate_vocal_method(req.vocal_method, settings)

    rows = [_get_file_row(settings.db_path, tid) for tid in req.track_ids]
    total_duration = sum(
        float((json.loads(row["info_json"]) if row["info_json"] else {}).get("duration_sec", 0.0))
        for row in rows
    )
    if total_duration > settings.max_setlist_total_duration_sec:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Total setlist duration {total_duration:.0f}s exceeds the "
                f"{settings.max_setlist_total_duration_sec}s limit across {len(rows)} tracks."
            ),
        )
    titles = req.titles or [Path(str(row["filename"])).stem for row in rows]
    job = _create_job_row(
        settings.db_path,
        kind="plan_setlist",
        profile_name=req.profile_name,
    )
    _EXECUTOR.submit(
        _run_plan_setlist,
        settings,
        job.id,
        req.track_ids,
        titles,
        req.profile_name,
        req.profile_toml,
        req.transition_mode,
        req.vocal_method,
        req.transition_overrides,
    )
    return job


def create_preview_setlist_job(plan_job_id: str) -> MixJobOut:
    settings = get_settings()
    plan_row = _require_done_plan_row(
        settings.db_path, plan_job_id, "plan_setlist", "Setlist plan job not found."
    )
    job = _create_job_row(
        settings.db_path,
        kind="preview_setlist",
        profile_name=plan_row["profile_name"],
        plan_job_id=plan_job_id,
    )
    _EXECUTOR.submit(_run_render_setlist, settings, job.id, plan_job_id, True, "wav")
    return job


def create_execute_setlist_job(plan_job_id: str, req: ExecuteSetlistRequest) -> MixJobOut:
    settings = get_settings()
    plan_row = _require_done_plan_row(
        settings.db_path, plan_job_id, "plan_setlist", "Setlist plan job not found."
    )
    job = _create_job_row(
        settings.db_path,
        kind="execute_setlist",
        profile_name=plan_row["profile_name"],
        plan_job_id=plan_job_id,
    )
    _EXECUTOR.submit(
        _run_render_setlist,
        settings,
        job.id,
        plan_job_id,
        req.make_snippets,
        req.output_format,
    )
    return job


def list_mix_jobs() -> list[MixJobOut]:
    settings = get_settings()
    placeholders = ",".join("?" for _ in HISTORY_JOB_KINDS)
    with _connect_db(settings.db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM mix_jobs
            WHERE kind IN ({placeholders})
            ORDER BY created_at DESC
            LIMIT 50
            """,
            HISTORY_JOB_KINDS,
        ).fetchall()
    return [_row_to_job_out(row) for row in rows]


def get_mix_job(job_id: str) -> MixJobOut:
    settings = get_settings()
    return _row_to_job_out(_get_job_row(settings.db_path, job_id))


def _extract_job_output_file_ids(result: dict[str, Any] | None) -> list[str]:
    if not isinstance(result, dict):
        return []
    ids: list[str] = []
    for key in ("output_file_id", "snippet_file_id", "csv_file_id"):
        val = result.get(key)
        if isinstance(val, str) and _SAFE_FILE_ID_RE.fullmatch(val):
            ids.append(val)
    snippets = result.get("snippets")
    if isinstance(snippets, list):
        for item in snippets:
            if isinstance(item, dict):
                fid = item.get("file_id")
                if isinstance(fid, str) and _SAFE_FILE_ID_RE.fullmatch(fid):
                    ids.append(fid)
    return ids


def delete_mix_job(job_id: str) -> None:
    settings = get_settings()
    row = _get_job_row(settings.db_path, job_id)
    if row["status"] in NON_TERMINAL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Wait for this mix job to finish before deleting it.",
        )
    result = json.loads(row["result_json"]) if row["result_json"] else None
    file_ids = _extract_job_output_file_ids(result)
    paths_to_unlink: list[Path] = []
    with _connect_db(settings.db_path) as conn:
        for fid in file_ids:
            frow = conn.execute(
                "SELECT stored_name, kind FROM mix_files WHERE id = ?", (fid,)
            ).fetchone()
            if frow is not None and frow["kind"] != "upload":
                paths_to_unlink.append(_resolve_stored_path(settings.mix_dir, frow["stored_name"]))
                conn.execute("DELETE FROM mix_files WHERE id = ?", (fid,))
        conn.execute("DELETE FROM mix_jobs WHERE id = ?", (job_id,))
    for path in paths_to_unlink:
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Video Cue Sheet (weaveshift.cues) + SongFilm Music Video Bridge
# ---------------------------------------------------------------------------


def generate_video_cues(
    plan_job_id: str,
    *,
    candidate_name: str | None = None,
) -> VideoCueSheetResponse:
    """Analyze mix tracks via weaveshift.cues and map energy/peak cues onto the final mix."""
    settings = get_settings()
    row = _get_job_row(settings.db_path, plan_job_id)
    if row["kind"] not in ("plan_two_track", "plan_setlist"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mix plan job not found.",
        )
    if row["status"] != "done" or not row["plan_payload_json"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Plan job is not ready (status={row['status']}).",
        )

    payload = json.loads(row["plan_payload_json"])
    result_data = json.loads(row["result_json"]) if row["result_json"] else {}

    track_entries: list[tuple[str, str, float | None, float | None]] = []
    if row["kind"] == "plan_two_track":
        candidates: list[dict[str, Any]] = payload["candidates"]
        chosen_name = candidate_name or result_data.get("recommended_name")
        chosen_dict = next((c for c in candidates if c.get("name") == chosen_name), None)
        if chosen_dict is None and candidates:
            chosen_dict = candidates[0]
        if chosen_dict is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No transition candidate found on this plan.",
            )
        cand = _dict_to_candidate(chosen_dict)
        b_start_offset = ws_plan.candidate_b_start_offset_sec(cand)
        pause = cand.pause_sec if isinstance(cand, ws_audio.NaturalTransition) else 0.0
        b_zero = max(0.0, b_start_offset + pause - cand.b_cue_sec)
        track_entries.append(
            (payload["track_a_id"], payload["track_a_title"], 0.0, round(cand.a_fade_start_sec, 3))
        )
        track_entries.append(
            (payload["track_b_id"], payload["track_b_title"], round(b_zero, 3), None)
        )
    else:
        track_ids: list[str] = payload["track_ids"]
        titles: list[str] = payload["titles"]
        starts: list[float] = payload.get("source_zero_in_mix_sec") or []
        junctions: list[dict[str, Any]] = payload.get("junctions") or []
        for idx, (tid, title) in enumerate(zip(track_ids, titles, strict=True)):
            start_sec = round(float(starts[idx]), 3) if idx < len(starts) else None
            trans_out = (
                round(float(junctions[idx]["mix_transition_start_sec"]), 3)
                if idx < len(junctions)
                else None
            )
            track_entries.append((tid, title, start_sec, trans_out))

    cue_results: list[ws_cues.CueResult] = []
    cue_rows: list[VideoCueRow] = []
    for tid, title, final_start, trans_out in track_entries:
        try:
            audio_path, _ = _track_path_for_id(settings.db_path, settings.mix_dir, tid)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        duration_sec, bpm_detected, cues, confidence, notes = ws_cues.analyze_track(
            audio_path, None
        )
        cue_results.append(
            ws_cues.CueResult(
                title=title,
                path=title,  # Never write absolute server paths into downloadable CSVs.
                bpm_manifest=None,
                bpm_detected=bpm_detected,
                key="",
                duration_sec=duration_sec,
                final_start_sec=final_start,
                transition_out_sec=trans_out,
                first_lift_sec=cues.get("first_lift"),
                main_peak_sec=cues.get("main_peak"),
                second_peak_sec=cues.get("second_peak"),
                breakdown_sec=cues.get("breakdown"),
                visual_mood="",
                confidence=confidence,
                notes=notes,
            )
        )
        first_lift = cues.get("first_lift")
        main_peak = cues.get("main_peak")
        second_peak = cues.get("second_peak")
        breakdown = cues.get("breakdown")
        cue_rows.append(
            VideoCueRow(
                title=title,
                bpm_detected=round(bpm_detected, 2) if bpm_detected is not None else None,
                duration_sec=round(duration_sec, 3),
                final_start_sec=final_start,
                transition_out_sec=trans_out,
                first_lift_sec=round(first_lift, 3) if first_lift is not None else None,
                first_lift_final_sec=(
                    round(val, 3)
                    if (val := ws_cues.add_final_time(final_start, first_lift)) is not None
                    else None
                ),
                main_peak_sec=round(main_peak, 3) if main_peak is not None else None,
                main_peak_final_sec=(
                    round(val, 3)
                    if (val := ws_cues.add_final_time(final_start, main_peak)) is not None
                    else None
                ),
                second_peak_sec=round(second_peak, 3) if second_peak is not None else None,
                second_peak_final_sec=(
                    round(val, 3)
                    if (val := ws_cues.add_final_time(final_start, second_peak)) is not None
                    else None
                ),
                breakdown_sec=round(breakdown, 3) if breakdown is not None else None,
                breakdown_final_sec=(
                    round(val, 3)
                    if (val := ws_cues.add_final_time(final_start, breakdown)) is not None
                    else None
                ),
                confidence=confidence,
                notes=notes,
            )
        )

    csv_id = f"mixf_{uuid.uuid4().hex[:16]}"
    csv_path = settings.mix_dir / f"{csv_id}.csv"
    ws_cues.write_results(csv_path, cue_results)
    _register_generated_file(
        settings.db_path,
        settings.mix_dir,
        csv_path,
        file_id=csv_id,
        filename=f"video-cues-{plan_job_id}.csv",
        kind="cue_csv",
    )
    return VideoCueSheetResponse(plan_job_id=plan_job_id, cues=cue_rows, csv_file_id=csv_id)


def _build_weaveshift_tracklist(
    plan_row: sqlite3.Row | None, execute_result: dict[str, Any]
) -> list[dict[str, Any]]:
    """Build structured mvdirector tracklist entries from a WeaveShift plan/execute result."""
    if plan_row is None or not plan_row["result_json"]:
        return []
    plan_result = json.loads(plan_row["result_json"])
    entries: list[dict[str, Any]] = []
    if plan_row["kind"] == "plan_two_track":
        title_a = str(plan_result.get("track_a_title") or "Track A").strip()
        title_b = str(plan_result.get("track_b_title") or "Track B").strip()
        chosen_name = execute_result.get("candidate_name") or plan_result.get("recommended_name")
        ranked = plan_result.get("ranked") or []
        chosen = next((c for c in ranked if c.get("name") == chosen_name), None)
        start_b: float | None = None
        if chosen and isinstance(chosen.get("transition"), dict):
            raw_sec = chosen["transition"].get("new_song_starts_in_mix_sec")
            if isinstance(raw_sec, (int, float)) and raw_sec > 0:
                start_b = round(float(raw_sec), 3)
        entries.append({"start": 0.0, "title": title_a})
        if start_b is not None:
            entries.append({"start": start_b, "title": title_b})
    else:
        tracks = plan_result.get("tracks") or []
        starts = plan_result.get("track_source_zero_in_mix_sec") or []
        last_start = -1.0
        for idx, title in enumerate(tracks):
            raw_start = starts[idx] if idx < len(starts) else 0.0
            start_sec = round(max(0.0, float(raw_start)), 3)
            if start_sec <= last_start:
                start_sec = round(last_start + 0.1, 3)
            entries.append({"start": start_sec, "title": str(title).strip() or f"Track {idx + 1}"})
            last_start = start_sec
    return entries


def _format_timeline_guidance(plan_row: sqlite3.Row | None, execute_result: dict[str, Any]) -> str:
    if plan_row is None or not plan_row["result_json"]:
        return ""
    plan_result = json.loads(plan_row["result_json"])
    profile = (plan_row["profile_name"] or "custom").replace("_", " ")
    if plan_row["kind"] == "plan_two_track":
        title_a = str(plan_result.get("track_a_title") or "Track A")
        title_b = str(plan_result.get("track_b_title") or "Track B")
        return (
            f"WeaveShift {profile} continuous DJ mix transitioning seamlessly from "
            f"{title_a} into {title_b}."
        )
    tracks = [str(t) for t in (plan_result.get("tracks") or []) if str(t).strip()]
    if not tracks:
        return f"WeaveShift {profile} continuous DJ mix with beat-matched transitions."
    summary = ", ".join(tracks[:6])
    if len(tracks) > 6:
        summary += f", +{len(tracks) - 6} more"
    return (
        f"WeaveShift {profile} continuous DJ mix ({len(tracks)} tracks: {summary}) "
        f"with beat-matched transitions."
    )


def send_mix_to_video_project(
    execute_job_id: str,
    req: SendMixToVideoRequest,
) -> ProjectDetail:
    """Import a rendered WeaveShift mix into a new or existing SongFilm music video project."""
    settings = get_settings()
    exec_row = _get_job_row(settings.db_path, execute_job_id)
    if exec_row["kind"] not in ("execute_two_track", "execute_setlist"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only completed render jobs can be sent to a music video project.",
        )
    if exec_row["status"] != "done" or not exec_row["result_json"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Render job is not complete (status={exec_row['status']}).",
        )
    exec_result = json.loads(exec_row["result_json"])
    output_file_id = exec_result.get("output_file_id")
    if not isinstance(output_file_id, str):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Render job does not have an output audio file.",
        )

    audio_path, _, _ = resolve_mix_file(output_file_id)

    plan_row: sqlite3.Row | None = None
    if exec_row["plan_job_id"]:
        with _connect_db(settings.db_path) as conn:
            plan_row = conn.execute(
                "SELECT * FROM mix_jobs WHERE id = ?", (exec_row["plan_job_id"],)
            ).fetchone()

    timeline_note = (
        _format_timeline_guidance(plan_row, exec_result) if req.include_timeline_in_guidance else ""
    )
    tracklist_entries = _build_weaveshift_tracklist(plan_row, exec_result)

    target_id = (req.target_project_id or "").strip()
    if target_id:
        return video_service.import_local_mix_into_project(
            target_id,
            audio_path,
            music_style=req.music_style or None,
            director_guidance=req.director_guidance or None,
            append_guidance=timeline_note or None,
            tracklist_entries=tracklist_entries or None,
            mix_config=req.mix_config,
        )

    profile_label = (exec_row["profile_name"] or "continuous").replace("_", " ").title()
    project_title = req.title.strip() or f"{profile_label} Continuous Mix"
    default_style = req.music_style.strip() or f"{profile_label} continuous DJ mix"
    created = video_service.create_project(
        title=project_title,
        music_style=default_style,
        director_guidance=req.director_guidance.strip(),
        demo_mode=req.demo_mode,
        mode=ProjectMode.MIX,
        video_style=req.video_style,
    )
    try:
        return video_service.import_local_mix_into_project(
            created.id,
            audio_path,
            append_guidance=timeline_note or None,
            tracklist_entries=tracklist_entries or None,
            mix_config=req.mix_config,
        )
    except Exception:
        video_service.delete_project(created.id)
        raise
