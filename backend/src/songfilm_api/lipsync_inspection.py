# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Read-only lip-sync inspection helpers (mouth box, M/B/P/W anchors, tail cutaway metrics)."""

from __future__ import annotations

import bisect
import json
import math
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from mvdirector.qc import lipsync as mvd_lipsync

_MAX_WORD_TIMESTAMPS_BYTES = 10 * 1024 * 1024
_MAX_LYRIC_WORDS = 10_000
_BILABIAL_MAP = {"m": "M", "b": "B", "p": "P"}
_SILENT_W_WORDS = frozenset({"who", "whom", "whose", "whoever", "whomever", "whole", "wholly"})
_SILENT_P_PREFIXES = ("ps", "pn", "pt")


def _extract_lipsync_metrics_map(qc: Any) -> Mapping[str, Any] | None:
    if qc is None:
        return None
    checks = qc.get("checks") if isinstance(qc, Mapping) else getattr(qc, "checks", None)
    if not isinstance(checks, Sequence):
        return None
    for chk in checks:
        name = chk.get("name") if isinstance(chk, Mapping) else getattr(chk, "name", None)
        if name == "lipsync":
            metrics = (
                chk.get("metrics") if isinstance(chk, Mapping) else getattr(chk, "metrics", None)
            )
            if isinstance(metrics, Mapping):
                return metrics
    return None


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def extract_mouth_box(qc: Any) -> list[float] | None:
    """Extract normalized ``[x, y, w, h]`` singer mouth box from a shot QC report or dict."""
    helper = getattr(mvd_lipsync, "extract_mouth_box_from_qc", None)
    if callable(helper):
        box = helper(qc)
        if isinstance(box, list) and len(box) == 4:
            return box
    metrics = _extract_lipsync_metrics_map(qc)
    if metrics is None:
        return None
    vals = [
        _finite_float(metrics.get(k))
        for k in ("mouth_box_x", "mouth_box_y", "mouth_box_w", "mouth_box_h")
    ]
    if any(v is None for v in vals):
        return None
    x, y, w, h = vals[0], vals[1], vals[2], vals[3]
    assert x is not None and y is not None and w is not None and h is not None
    if w <= 0.0 or h <= 0.0:
        return None
    cx, cy = max(0.0, min(1.0, x)), max(0.0, min(1.0, y))
    return [
        round(cx, 4),
        round(cy, 4),
        round(max(0.01, min(1.0 - cx, w)), 4),
        round(max(0.01, min(1.0 - cy, h)), 4),
    ]


def _fallback_phoneme_anchors(
    words: Sequence[Any], *, shot_start: float, shot_end: float, max_anchors: int = 32
) -> list[dict[str, Any]]:
    """Fallback M/B/P/W anchor extractor when running against an older mvdirector package."""
    if not words or shot_end <= shot_start:
        return []
    candidates: list[dict[str, Any]] = []
    for item in words:
        if not isinstance(item, Mapping):
            continue
        raw_word = item.get("word") if item.get("word") is not None else item.get("text")
        w_start = _finite_float(item.get("start"))
        w_end = _finite_float(item.get("end"))
        if not isinstance(raw_word, str) or w_start is None or w_end is None or w_start < 0.0:
            continue
        w_end = max(w_start, w_end)
        if w_end < shot_start or w_start > shot_end:
            continue
        display = " ".join(raw_word.split()).strip()[:48]
        token = "".join(
            ch.lower()
            for ch in unicodedata.normalize("NFKD", display)
            if unicodedata.category(ch) != "Mn" and ch.isascii() and ch.isalpha()
        )
        n = len(token)
        if n == 0:
            continue
        w_dur = max(0.0, w_end - w_start)
        for idx, ch in enumerate(token):
            if idx > 0 and token[idx - 1] == ch:
                continue
            sym: str | None = None
            kind = "bilabial_closure"
            if ch in _BILABIAL_MAP:
                if ch == "p" and (
                    (idx + 1 < n and token[idx + 1] == "h")
                    or (idx == 0 and token.startswith(_SILENT_P_PREFIXES))
                ):
                    continue
                if ch == "b" and (
                    (idx == n - 1 and idx > 0 and token[idx - 1] == "m")
                    or (
                        idx + 1 < n
                        and token[idx + 1] == "t"
                        and (idx + 2 == n or any(s in token for s in ("debt", "doubt", "subtl")))
                    )
                ):
                    continue
                sym = _BILABIAL_MAP[ch]
            elif ch == "w":
                if (idx == 0 and n >= 2 and token[1] == "r") or (
                    idx == 0 and token in _SILENT_W_WORDS
                ):
                    continue
                if idx > 0 and token[idx - 1] in "aeou":
                    continue
                sym = "W"
                kind = "lip_rounding"
            if sym is None:
                continue
            t_abs = w_start + (0.05 if idx == 0 else min(0.92, idx / n)) * w_dur
            if t_abs < shot_start - 1e-6 or t_abs > shot_end + 1e-6:
                continue
            clamped = max(shot_start, min(shot_end, t_abs))
            candidates.append(
                {
                    "time": round(clamped, 3),
                    "relative_time": round(max(0.0, clamped - shot_start), 3),
                    "phoneme": sym,
                    "kind": kind,
                    "word": display,
                }
            )
    candidates.sort(key=lambda a: (a["time"], a["phoneme"]))
    out: list[dict[str, Any]] = []
    for a in candidates:
        if not out or abs(a["time"] - out[-1]["time"]) >= 0.06:
            out.append(a)
            if len(out) >= max_anchors:
                break
    return out


def extract_shot_phoneme_anchors(
    words: Sequence[Any], *, shot_start: float, shot_end: float, max_anchors: int = 32
) -> list[dict[str, Any]]:
    """Return M/B/P/W phoneme anchor dicts for ``[shot_start, shot_end]``."""
    extractor = getattr(mvd_lipsync, "extract_bilabial_phoneme_anchors", None)
    if callable(extractor):
        return [
            a.to_dict()
            for a in extractor(
                words, shot_start=shot_start, shot_end=shot_end, max_anchors=max_anchors
            )
        ]
    return _fallback_phoneme_anchors(
        words, shot_start=shot_start, shot_end=shot_end, max_anchors=max_anchors
    )


def load_word_timestamps_file(project_root: Path, configured_rel: str | None = None) -> list[Any]:
    """Safely read bounded word-timestamp JSON inside ``project_root`` (no symlink traversal)."""
    rel = (configured_rel or "").strip() or "inputs/word_timestamps.json"
    if Path(rel).is_absolute() or ".." in Path(rel).parts:
        return []
    try:
        resolved_root = project_root.resolve()
        candidate = project_root / rel
        if candidate.is_symlink() or not candidate.is_file():
            return []
        resolved = candidate.resolve()
        if not resolved.is_relative_to(resolved_root):
            return []
        if resolved.stat().st_size > _MAX_WORD_TIMESTAMPS_BYTES:
            return []
        parsed = json.loads(resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return []
    raw_list = (
        parsed["words"]
        if isinstance(parsed, Mapping) and isinstance(parsed.get("words"), list)
        else (parsed if isinstance(parsed, list) else [])
    )
    return [item for item in raw_list[:_MAX_LYRIC_WORDS] if isinstance(item, Mapping)]


def _slice_words_for_window(
    indexed_words: Sequence[tuple[float, float, Any]],
    starts: Sequence[float],
    shot_start: float,
    shot_end: float,
) -> list[Any]:
    """Return words overlapping ``[shot_start, shot_end]`` in O(log W + k)."""
    if not indexed_words or shot_end <= shot_start:
        return []
    right = bisect.bisect_right(starts, shot_end)
    # Scan backwards from ``right`` until word start is far enough before shot_start.
    out: list[Any] = []
    for idx in range(right - 1, -1, -1):
        ws, we, item = indexed_words[idx]
        if we >= shot_start:
            out.append(item)
        elif shot_start - ws > 30.0:
            break
    out.reverse()
    return out


def _index_words(words: Sequence[Any]) -> tuple[list[tuple[float, float, Any]], list[float]]:
    rows: list[tuple[float, float, Any]] = []
    for item in words[:_MAX_LYRIC_WORDS]:
        if isinstance(item, Mapping):
            ws, we = _finite_float(item.get("start")), _finite_float(item.get("end"))
        else:
            ws, we = (
                _finite_float(getattr(item, "start", None)),
                _finite_float(getattr(item, "end", None)),
            )
        if ws is not None and we is not None and ws >= 0.0:
            rows.append((ws, max(ws, we), item))
    rows.sort(key=lambda r: r[0])
    return rows, [r[0] for r in rows]


def extract_shot_inspection_from_dict(
    shot_dict: Mapping[str, Any],
    words: Sequence[Any],
) -> dict[str, Any] | None:
    """Build inspection payload dict for a serialized shot dict, or ``None`` if empty."""
    video_state = shot_dict.get("video")
    qc: Any = None
    if isinstance(video_state, Mapping):
        attempts = video_state.get("attempts")
        if isinstance(attempts, Sequence) and attempts:
            selected_num = video_state.get("selected_attempt")
            active = next(
                (a for a in attempts if isinstance(a, Mapping) and a.get("number") == selected_num),
                attempts[-1] if isinstance(attempts[-1], Mapping) else None,
            )
            if isinstance(active, Mapping):
                qc = active.get("qc")

    mouth_box = extract_mouth_box(qc)
    metrics = _extract_lipsync_metrics_map(qc)
    tail_rec = (
        _finite_float(metrics.get("tail_cutaway_recommended_at_seconds")) if metrics else None
    )
    core_corr = _finite_float(metrics.get("vocal_core_correlation")) if metrics else None
    tail_drift = _finite_float(metrics.get("tail_mouth_drift")) if metrics else None

    s_start = _finite_float(shot_dict.get("start"))
    s_end = _finite_float(shot_dict.get("end"))
    anchors = (
        extract_shot_phoneme_anchors(words, shot_start=s_start, shot_end=s_end)
        if words and s_start is not None and s_end is not None and s_end > s_start
        else []
    )

    if (
        mouth_box is None
        and not anchors
        and tail_rec is None
        and core_corr is None
        and tail_drift is None
    ):
        return None
    return {
        "mouth_box": mouth_box,
        "phoneme_anchors": anchors,
        "tail_cutaway_recommended_at_seconds": tail_rec,
        "vocal_core_correlation": core_corr,
        "tail_mouth_drift": tail_drift,
    }


def collect_project_lipsync_inspection(project: Any, manifest: Any) -> dict[str, dict[str, Any]]:
    """Collect per-shot lip-sync QA inspection payloads for ``ProjectDetail``."""
    if manifest is None or not getattr(manifest, "shots", None):
        return {}
    configured_rel = getattr(getattr(project.config, "inputs", None), "word_timestamps", None)
    words = load_word_timestamps_file(project.root, configured_rel)
    indexed_words, word_starts = _index_words(words) if words else ([], [])
    out: dict[str, dict[str, Any]] = {}
    for shot in manifest.shots:
        active = shot.video.active_attempt() if hasattr(shot.video, "active_attempt") else None
        qc = active.qc if active is not None else None
        mouth_box = extract_mouth_box(qc)
        metrics = _extract_lipsync_metrics_map(qc)
        tail_rec = (
            _finite_float(metrics.get("tail_cutaway_recommended_at_seconds")) if metrics else None
        )
        core_corr = _finite_float(metrics.get("vocal_core_correlation")) if metrics else None
        tail_drift = _finite_float(metrics.get("tail_mouth_drift")) if metrics else None
        shot_words = (
            _slice_words_for_window(indexed_words, word_starts, shot.start, shot.end)
            if indexed_words and shot.end > shot.start
            else []
        )
        anchors = (
            extract_shot_phoneme_anchors(shot_words, shot_start=shot.start, shot_end=shot.end)
            if shot_words
            else []
        )
        if any(v is not None for v in (mouth_box, tail_rec, core_corr, tail_drift)) or anchors:
            out[shot.id] = {
                "mouth_box": mouth_box,
                "phoneme_anchors": anchors,
                "tail_cutaway_recommended_at_seconds": tail_rec,
                "vocal_core_correlation": core_corr,
                "tail_mouth_drift": tail_drift,
            }
    return out
