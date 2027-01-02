# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Intelligent YouTube Shorts / Reels clip selection and FFmpeg rendering.

Follows music-promotion best practices across three release tiers:
- ``single_song`` (3-4 min): 3-5 core clips (scalable up to 10 on winners), 15-35s
  focused on structural contrast: Zero-Latency Drop (1-bar lead-in), Lyric/Emotional
  Anchor, Pattern Interrupt / Bridge Switch-Up, Seamless Audio Loop (beat-grid 4/8/12-bar
  loop with invisible restart), and Visual/Energy Breakdown.
- ``short_medium_mix`` (15-30 min, ~5-8 tracks): 5-8 clips, 25-45s focused on
  Handoff/Transition Flex (10-12s outgoing -> 18-25s incoming), Peak Energy Drops,
  Use-Case/Vibe Anchors, Tracklist Reveals, Hidden Gems, and a Mini-Medley supercut.
- ``full_mix`` (45-60+ min, 12-20 tracks): 8-12 clips, 30-45s focused on best
  Beat-Matched Handoffs, Sub-Genre Mood Shifts, Opening/Closing Anchors, Deep-Set
  Hidden Gems (past 40% runtime), Vibe Anchors, and a Rapid Tracklist Mini-Medley.

Universal cut rules enforced automatically:
1. 1.5-Second Scrub Test: avoids starting in silent/fade-from-black intros.
2. Musical Phrase Alignment: snaps cuts to 4-, 8-, or 16-bar boundaries when BPM/bars exist.
3. Content-ID Safety Cap: enforces <= 59.0s maximum clip length.
4. Staggered Rollout Schedule: assigns spaced release days (24-48h+) so clips don't
   cannibalize initial Shorts feed impressions.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import stat
import subprocess
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException, status
from mvdirector.errors import MVDError
from mvdirector.models import (
    Analysis,
    AnalyzedChapter,
    Manifest,
    MixChapter,
    ProjectMode,
    Shot,
    ShotType,
    validate_safe_id,
)
from mvdirector.project import Project
from mvdirector.store import atomic_write

ShortsProfile = Literal["single_song", "short_medium_mix", "full_mix"]
ShortsAspectRatio = Literal["9:16", "16:9"]
ShortsReframeMode = Literal["crop", "blur_pad"]
ShortsSourceKind = Literal["auto", "final_master", "draft_preview"]
ShortsCategory = Literal[
    "drop",
    "vocal_hook",
    "bridge",
    "switch_up",
    "emotional_lyric",
    "seamless_loop",
    "visual_breakdown",
    "seamless_transition",
    "peak_drop",
    "tracklist_reveal",
    "vibe_anchor",
    "hidden_gem",
    "mini_medley",
    "beat_matched_handoff",
    "mood_shift",
    "opening_anchor",
    "closing_anchor",
    "highlight",
]

SHORTS_META_FILENAME = "shorts.json"
SHORTS_OUTPUT_SUBDIR = "output/shorts"
_PRE_TITLE_CARD_SUFFIX = ".pre_title_card.mp4"
_FFMPEG_CLIP_TIMEOUT_SECONDS = 240
_FFPROBE_TIMEOUT_SECONDS = 30
_MIN_RENDERABLE_SECONDS = 2.0
MAX_SHORT_SECONDS = 59.0  # Stay strictly under 60s for Content ID safety

logger = logging.getLogger(__name__)

CATEGORY_LABELS: dict[ShortsCategory, str] = {
    "drop": "Zero-Latency Drop",
    "vocal_hook": "Vocal Hook",
    "bridge": "Bridge / Breakdown",
    "switch_up": "Pattern Interrupt",
    "emotional_lyric": "Lyric Anchor",
    "seamless_loop": "Seamless Loop",
    "visual_breakdown": "Visual Breakdown",
    "seamless_transition": "Transition Flex",
    "peak_drop": "Peak Energy Drop",
    "tracklist_reveal": "Tracklist Reveal",
    "vibe_anchor": "Vibe Anchor",
    "hidden_gem": "Hidden Gem",
    "mini_medley": "Mini-Medley",
    "beat_matched_handoff": "Beat-Matched Handoff",
    "mood_shift": "Mood / Genre Shift",
    "opening_anchor": "Opening Anchor",
    "closing_anchor": "Closing Anchor",
    "highlight": "Highlight",
}


@dataclass(frozen=True)
class ShortsProfileSpec:
    id: ShortsProfile
    label: str
    min_clips: int
    max_clips: int
    scale_max_clips: int
    min_seconds: float
    max_seconds: float
    default_reframe: ShortsReframeMode
    rollout_pacing: str
    strategy_summary: str


SHORTS_PROFILES: dict[ShortsProfile, ShortsProfileSpec] = {
    "single_song": ShortsProfileSpec(
        id="single_song",
        label="Single Song",
        min_clips=3,
        max_clips=5,
        scale_max_clips=10,
        min_seconds=15.0,
        max_seconds=35.0,
        default_reframe="crop",
        rollout_pacing="Staggered every 24–48h over 1–2 weeks",
        strategy_summary=(
            "Structural contrast: zero-latency drop (1-bar lead-in), lyric/emotional anchor, "
            "bridge/pattern interrupt, beat-grid seamless loop, and visual breakdown."
        ),
    ),
    "short_medium_mix": ShortsProfileSpec(
        id="short_medium_mix",
        label="Short / Medium Mix",
        min_clips=5,
        max_clips=8,
        scale_max_clips=10,
        min_seconds=25.0,
        max_seconds=45.0,
        default_reframe="blur_pad",
        rollout_pacing="2–3x per week over 2–3 weeks",
        strategy_summary=(
            "Mix highlights: transition flexes (10–12s into blend), peak energy drops, "
            "tracklist reveals, vibe anchors, hidden gems, and a rapid mini-medley."
        ),
    ),
    "full_mix": ShortsProfileSpec(
        id="full_mix",
        label="Full Mix",
        min_clips=8,
        max_clips=12,
        scale_max_clips=14,
        min_seconds=30.0,
        max_seconds=45.0,
        default_reframe="blur_pad",
        rollout_pacing="Sustained drip (2–3x/week) over 3–4 weeks",
        strategy_summary=(
            "Full-set curation: best beat-matched handoffs, sub-genre mood shifts, "
            "opening/closing anchors, deep-set hidden gems, and a rapid tracklist mini-medley."
        ),
    ),
}

_TIER_PRIMARY_CATEGORIES: dict[ShortsProfile, tuple[ShortsCategory, ...]] = {
    "single_song": (
        "drop",
        "emotional_lyric",
        "switch_up",
        "seamless_loop",
        "visual_breakdown",
        "bridge",
        "vocal_hook",
    ),
    "short_medium_mix": (
        "seamless_transition",
        "mini_medley",
        "peak_drop",
        "tracklist_reveal",
        "vibe_anchor",
        "hidden_gem",
    ),
    "full_mix": (
        "opening_anchor",
        "closing_anchor",
        "beat_matched_handoff",
        "mood_shift",
        "mini_medley",
        "hidden_gem",
        "vibe_anchor",
        "peak_drop",
    ),
}

_TIER_FILL_CATEGORIES: dict[ShortsProfile, tuple[ShortsCategory, ...]] = {
    "single_song": ("vocal_hook", "drop", "bridge", "switch_up", "emotional_lyric"),
    "short_medium_mix": ("seamless_transition", "peak_drop", "tracklist_reveal", "vibe_anchor"),
    "full_mix": ("beat_matched_handoff", "mood_shift", "peak_drop", "hidden_gem", "vibe_anchor"),
}

# Preferred rollout priority (Day 1 = highest-converting hook)
_ROLLOUT_PRIORITY: dict[ShortsCategory, int] = {
    "drop": 1,
    "beat_matched_handoff": 1,
    "seamless_transition": 1,
    "opening_anchor": 2,
    "mini_medley": 2,
    "emotional_lyric": 2,
    "vocal_hook": 3,
    "peak_drop": 3,
    "vibe_anchor": 4,
    "seamless_loop": 4,
    "switch_up": 5,
    "bridge": 5,
    "mood_shift": 5,
    "tracklist_reveal": 6,
    "hidden_gem": 7,
    "visual_breakdown": 8,
    "closing_anchor": 9,
    "highlight": 10,
}

_CHORUS_RE = re.compile(r"\b(chorus|hook|refrain|post[- ]?chorus)\b", re.IGNORECASE)
_BRIDGE_RE = re.compile(r"\b(bridge|breakdown|interlude|middle[- ]?eight)\b", re.IGNORECASE)
_LYRIC_EMOTION_RE = re.compile(r"\b(verse|pre[- ]?chorus|outro|intro)\b", re.IGNORECASE)


@dataclass
class ShortSegment:
    start: float
    end: float
    label: str = ""
    chapter_id: str | None = None


@dataclass
class PlannedShort:
    id: str
    title: str
    category: ShortsCategory
    category_label: str
    reason: str
    start: float
    end: float
    duration: float
    score: float
    section: str | None = None
    chapter_ids: list[str] = field(default_factory=list)
    lyric_excerpt: str | None = None
    hook_text: str | None = None
    bar_count: int | None = None
    is_loop: bool = False
    rollout_day: int = 1
    segments: list[ShortSegment] = field(default_factory=list)


@dataclass(frozen=True)
class ResolvedSourceVideo:
    source_kind: Literal["final_master", "draft_preview"]
    relative_path: str
    abs_path: Path
    duration: float


@dataclass(frozen=True)
class ShortClipRenderPlan:
    """Optional caller-supplied single-pass FFmpeg filter overrides and framing metadata.

    Allows an external caller to customize video framing, compositing, post-processing,
    and persisted framing/safe-zone diagnostics inside the single FFmpeg render pass
    without re-encoding generated clips.
    """

    video_filter: str | None = None
    filter_complex: str | None = None
    segment_video_filters: Sequence[str] | None = None
    post_concat_video_filter: str | None = None
    overlay_image_path: Path | None = None
    post_render: Callable[[Path, Path | None, str], None] | None = None
    crop_center_x: float | None = None
    crop_center_y: float | None = None
    face_detected: bool | None = None
    safe_zone_ok: bool | None = None
    safe_zone_warnings: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ShortsRenderContext:
    """Context passed to ``clip_render_hook`` before rendering each short clip."""

    project: Project
    source_video: ResolvedSourceVideo
    clip: PlannedShort
    clip_id: str
    clip_index: int
    total_clips: int
    aspect_ratio: ShortsAspectRatio
    reframe_mode: ShortsReframeMode
    has_audio: bool
    manifest: Manifest | None = None


ShortClipRenderHook = Callable[[ShortsRenderContext], ShortClipRenderPlan | None]
ShortsBatchMetadataHook = Callable[[list[dict[str, Any]]], Mapping[str, Any] | None]

_BATCH_FRAMING_META_KEYS: tuple[str, ...] = (
    "crop_center_x",
    "crop_x_ratio",
    "face_detected",
    "safe_zone_ok",
    "safe_zone_warnings",
    "safe_zone_targets",
)
_CLIP_FRAMING_META_KEYS: tuple[str, ...] = (
    "crop_center_x",
    "crop_center_y",
    "face_detected",
    "safe_zone_ok",
    "safe_zone_warnings",
)


# ---------------------------------------------------------------------------
# Profile classification & phrase-grid helpers
# ---------------------------------------------------------------------------


def detect_shorts_profile(
    duration: float,
    mode: ProjectMode | str,
    chapter_count: int,
    profile_override: ShortsProfile | None = None,
) -> tuple[ShortsProfileSpec, int]:
    """Classify a video into single_song / short_medium_mix / full_mix and pick default count."""
    mode_str = mode.value if isinstance(mode, ProjectMode) else str(mode)

    if profile_override is not None:
        spec = SHORTS_PROFILES[profile_override]
    elif duration >= 40 * 60 or chapter_count >= 10:
        spec = SHORTS_PROFILES["full_mix"]
    elif mode_str == "mix" or chapter_count >= 4 or duration >= 12 * 60:
        spec = SHORTS_PROFILES["short_medium_mix"]
    else:
        spec = SHORTS_PROFILES["single_song"]

    if spec.id == "single_song":
        if duration < 150.0:
            default_clips = 3
        elif duration < 220.0:
            default_clips = 4
        else:
            default_clips = 5
    elif spec.id == "short_medium_mix":
        basis = chapter_count if chapter_count >= 4 else round(duration / 220.0)
        default_clips = max(spec.min_clips, min(spec.max_clips, basis))
    else:
        basis = round(chapter_count * 0.65) if chapter_count >= 10 else round(duration / 360.0)
        default_clips = max(spec.min_clips, min(spec.max_clips, basis))

    return spec, default_clips


def _format_ts(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _estimate_bar_seconds(bars: list[float], bpm: float | None) -> float | None:
    if len(bars) >= 2:
        diffs = [
            bars[i + 1] - bars[i] for i in range(min(32, len(bars) - 1)) if bars[i + 1] > bars[i]
        ]
        if diffs:
            diffs.sort()
            median = diffs[len(diffs) // 2]
            if 0.5 <= median <= 6.0:
                return median
    if bpm is not None and 40.0 <= bpm <= 240.0:
        return (60.0 / bpm) * 4.0
    return None


def _snap_to_bar_index(t: float, bars: list[float], max_delta: float = 2.0) -> int | None:
    if not bars:
        return None
    best_i = min(range(len(bars)), key=lambda i: abs(bars[i] - t))
    return best_i if abs(bars[best_i] - t) <= max_delta else None


def _align_window_to_phrase(
    raw_start: float,
    target_dur: float,
    total_duration: float,
    min_dur: float,
    max_dur: float,
    *,
    bars: list[float],
    bpm: float | None = None,
) -> tuple[float, float, int | None]:
    """Align [start, end] to 4-, 8-, or 16-bar musical phrase boundaries."""
    eff_max = min(max_dur, MAX_SHORT_SECONDS, total_duration)
    eff_min = min(min_dur, eff_max)
    clamped_target = max(eff_min, min(eff_max, target_dur))
    bar_sec = _estimate_bar_seconds(bars, bpm)

    # 1. Exact measured bars array available
    start_idx = _snap_to_bar_index(raw_start, bars)
    if start_idx is not None and bar_sec is not None:
        s = bars[start_idx]
        best_end: float | None = None
        best_bars: int | None = None
        best_err = float("inf")
        for phrase_bars in (4, 8, 12, 16, 20, 24, 32):
            end_idx = start_idx + phrase_bars
            if end_idx >= len(bars):
                continue
            cand_end = bars[end_idx]
            dur = cand_end - s
            if eff_min <= dur <= eff_max:
                err = abs(dur - clamped_target)
                if err < best_err:
                    best_err = err
                    best_end = cand_end
                    best_bars = phrase_bars
        if best_end is not None and best_end <= total_duration:
            return round(s, 2), round(best_end, 2), best_bars

    # 2. BPM-based phrase multiple (e.g., mix mode chapters without global bar grid)
    if bar_sec is not None and bar_sec > 0:
        best_bars = None
        best_dur = clamped_target
        best_err = float("inf")
        for phrase_bars in (4, 8, 12, 16, 20, 24, 32):
            dur = phrase_bars * bar_sec
            if eff_min <= dur <= eff_max:
                err = abs(dur - clamped_target)
                if err < best_err:
                    best_err = err
                    best_dur = dur
                    best_bars = phrase_bars
        s, e = _clamp_window(raw_start, raw_start + best_dur, total_duration, eff_min, eff_max)
        actual_bars = (
            best_bars if (best_bars is not None and abs((e - s) - best_dur) < 0.5) else None
        )
        return s, e, actual_bars

    s, e = _clamp_window(raw_start, raw_start + clamped_target, total_duration, eff_min, eff_max)
    return s, e, None


def _clamp_window(
    start: float,
    end: float,
    total_duration: float,
    min_dur: float,
    max_dur: float,
) -> tuple[float, float]:
    """Clamp a candidate [start, end] cleanly inside [0, total_duration] and <= 59s."""
    if total_duration <= 0.0:
        return 0.0, 0.0
    eff_max = min(max_dur, MAX_SHORT_SECONDS, total_duration)
    eff_min = min(min_dur, eff_max)

    dur = end - start
    if dur < eff_min:
        center = (start + end) / 2.0
        start = center - eff_min / 2.0
        end = center + eff_min / 2.0
    elif dur > eff_max:
        end = start + eff_max

    if start < 0.0:
        end = min(total_duration, end - start)
        start = 0.0
    if end > total_duration:
        shift = end - total_duration
        start = max(0.0, start - shift)
        end = total_duration

    return round(start, 2), round(end, 2)


def _apply_scrub_test_start(
    start: float,
    bars: list[float],
    bar_intensity: list[float],
    first_lift: float | None,
) -> float:
    """1.5-Second Scrub Test: nudge past quiet fade-in intros so impact hits on frame 1."""
    if start > 4.0:
        return start
    if first_lift is not None and 1.5 <= first_lift <= 18.0 and start < first_lift - 2.0:
        return max(0.0, first_lift - 1.5)
    if bars and bar_intensity:
        n = min(len(bars), len(bar_intensity))
        for i in range(n):
            if bars[i] >= start and bar_intensity[i] >= 0.30:
                if bars[i] - start <= 12.0:
                    return bars[i]
                break
    return start


def _overlap_ratio(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    overlap = max(0.0, min(a_end, b_end) - max(a_start, b_start))
    if overlap <= 0.0:
        return 0.0
    shorter = min(max(0.01, a_end - a_start), max(0.01, b_end - b_start))
    return overlap / shorter


def _mean_intensity(
    bars: list[float],
    bar_intensity: list[float],
    start: float,
    end: float,
) -> float:
    if not bars or not bar_intensity:
        return 0.5
    n = min(len(bars), len(bar_intensity))
    vals = [bar_intensity[i] for i in range(n) if start <= bars[i] <= end]
    if not vals:
        nearest_idx = min(range(n), key=lambda i: abs(bars[i] - (start + end) / 2.0))
        return float(bar_intensity[nearest_idx])
    return float(sum(vals) / len(vals))


def _lyric_snippet(
    start: float,
    end: float,
    analysis: Analysis | None,
    manifest: Manifest | None,
) -> str | None:
    lines: list[str] = []
    if analysis and analysis.lyric_lines:
        for line in analysis.lyric_lines:
            if line.start is None or line.end is None:
                continue
            if line.end >= start and line.start <= end and line.text.strip():
                lines.append(line.text.strip())
                if len(lines) >= 2:
                    break
    if not lines and manifest and manifest.shots:
        for shot in manifest.shots:
            if shot.end >= start and shot.start <= end and shot.lyrics.strip():
                lines.append(shot.lyrics.strip())
                if len(lines) >= 2:
                    break
    if not lines:
        return None
    joined = " / ".join(lines)
    return joined if len(joined) <= 120 else joined[:117].rstrip() + "..."


def _effective_duration_bounds(
    total_duration: float,
    min_dur: float,
    max_dur: float,
) -> tuple[float, float, float]:
    """Return (eff_min, eff_max, target_dur) adapted gracefully to short videos & 59s cap."""
    capped_max = min(max_dur, MAX_SHORT_SECONDS)
    eff_max = min(capped_max, max(_MIN_RENDERABLE_SECONDS, total_duration))
    eff_min = min(min_dur, eff_max)
    if total_duration < min_dur * 2.5:
        eff_min = min(eff_min, max(_MIN_RENDERABLE_SECONDS, total_duration * 0.25))
    target = min(eff_max, max(eff_min, (eff_min + eff_max) / 2.0))
    return eff_min, eff_max, target


# ---------------------------------------------------------------------------
# Single-song candidate generation (Section 1 playbook)
# ---------------------------------------------------------------------------


def _group_shots_by_section(shots: list[Shot]) -> list[tuple[str, float, float, list[Shot]]]:
    groups: list[tuple[str, float, float, list[Shot]]] = []
    for shot in shots:
        sec = (shot.section or "").strip()
        if not sec:
            continue
        if groups and groups[-1][0].lower() == sec.lower():
            prev_sec, prev_start, _, prev_shots = groups[-1]
            prev_shots.append(shot)
            groups[-1] = (prev_sec, prev_start, shot.end, prev_shots)
        else:
            groups.append((sec, shot.start, shot.end, [shot]))
    return groups


def _plan_single_song_candidates(
    duration: float,
    analysis: Analysis | None,
    manifest: Manifest | None,
    eff_min: float,
    eff_max: float,
    target_dur: float,
) -> list[PlannedShort]:
    candidates: list[PlannedShort] = []
    bars = analysis.bars if analysis else []
    bar_intensity = analysis.bar_intensity if analysis else []
    bpm = analysis.tempo_bpm if analysis else None
    cues = analysis.cues if analysis else None
    shots = manifest.shots if manifest else []
    section_groups = _group_shots_by_section(shots)
    bar_sec = _estimate_bar_seconds(bars, bpm) or 2.0
    # Playbook Clip 1: start 1 bar (~1.5-2.0s) before the drop for zero-latency payoff
    one_bar_lead = max(1.2, min(2.4, bar_sec))

    def _make(
        category: ShortsCategory,
        title: str,
        reason: str,
        raw_start: float,
        preferred_dur: float,
        score: float,
        *,
        cat_min: float | None = None,
        cat_max: float | None = None,
        section: str | None = None,
        hook_text: str | None = None,
        is_loop: bool = False,
    ) -> PlannedShort:
        lo = max(eff_min, cat_min) if (cat_min is not None and cat_min <= eff_max) else eff_min
        hi = min(eff_max, cat_max) if (cat_max is not None and cat_max >= lo) else eff_max
        nudged_start = _apply_scrub_test_start(
            raw_start,
            bars,
            bar_intensity,
            cues.first_lift if cues else None,
        )
        s, e, bar_count = _align_window_to_phrase(
            nudged_start,
            preferred_dur,
            duration,
            lo,
            hi,
            bars=bars,
            bpm=bpm,
        )
        lyric = _lyric_snippet(s, e, analysis, manifest)
        return PlannedShort(
            id="",
            title=title,
            category=category,
            category_label=CATEGORY_LABELS[category],
            reason=reason,
            start=s,
            end=e,
            duration=round(e - s, 2),
            score=round(max(0.0, min(1.0, score)), 3),
            section=section,
            lyric_excerpt=lyric,
            hook_text=hook_text or (f'"{lyric}"' if lyric else None),
            bar_count=bar_count,
            is_loop=is_loop,
        )

    # 1. Zero-Latency Drop / Main Chorus (15-25s, 1-bar lead-in)
    drop_points: list[tuple[float, float, str]] = []
    if cues and cues.main_peak is not None:
        conf_bonus = (
            0.08 if cues.confidence == "high" else (0.04 if cues.confidence == "medium" else 0.0)
        )
        drop_points.append(
            (
                cues.main_peak,
                0.94 + conf_bonus,
                f"Zero-latency 1-bar lead-in to primary drop at {_format_ts(cues.main_peak)}",
            )
        )
    if analysis and analysis.stems and analysis.stems.rhythm_drops:
        for drop_t in analysis.stems.rhythm_drops[:3]:
            intensity = _mean_intensity(bars, bar_intensity, drop_t, drop_t + 8.0)
            drop_points.append(
                (
                    drop_t,
                    0.84 + 0.12 * intensity,
                    f"1-bar lead-in to drum/bass rhythm drop at {_format_ts(drop_t)}",
                )
            )
    if len(bars) >= 6 and len(bar_intensity) >= 6:
        n = min(len(bars), len(bar_intensity))
        best_jump = -1.0
        best_idx = -1
        for i in range(2, n - 2):
            pre = sum(bar_intensity[max(0, i - 3) : i]) / min(3, i)
            post = sum(bar_intensity[i : min(n, i + 3)]) / min(3, n - i)
            jump = post - pre
            if jump > best_jump:
                best_jump = jump
                best_idx = i
        if best_idx >= 0 and best_jump > 0.08:
            drop_t = bars[best_idx]
            pct = int(round(best_jump * 100))
            drop_points.append(
                (
                    drop_t,
                    0.80 + min(0.16, best_jump),
                    f"1-bar lead-in to sharp intensity surge (+{pct}%) at {_format_ts(drop_t)}",
                )
            )

    for drop_t, score, reason in drop_points:
        start = max(0.0, drop_t - one_bar_lead)
        candidates.append(
            _make(
                "drop",
                "Zero-Latency Drop",
                reason,
                start,
                min(22.0, target_dur),
                score,
                cat_min=15.0,
                cat_max=25.0,
            )
        )

    # 2. Seamless Audio Loop (15-20s, strictly beat-grid 8-bar chorus/peak loop)
    loop_anchors: list[tuple[float, float, str | None]] = []
    for sec, s_start, s_end, sec_shots in section_groups:
        if _CHORUS_RE.search(sec) and (s_end - s_start) >= 14.0:
            avg_int = sum(sh.intensity for sh in sec_shots) / max(1, len(sec_shots))
            # Start slightly inside the chorus (e.g., bar 5) so the groove loops seamlessly
            loop_start = s_start + (bar_sec * 2 if (s_end - s_start) >= 24.0 else 0.0)
            loop_anchors.append((loop_start, 0.82 + 0.14 * avg_int, sec))
    if not loop_anchors and bars and bar_intensity:
        n = min(len(bars), len(bar_intensity))
        peak_i = max(range(n), key=lambda i: bar_intensity[i])
        loop_anchors.append((bars[peak_i], 0.80, None))
    for loop_start, sc, loop_sec in loop_anchors[:2]:
        candidates.append(
            _make(
                "seamless_loop",
                f"Seamless Audio Loop{f' — {loop_sec}' if loop_sec else ''}",
                (
                    f"Beat-grid phrase loop at {_format_ts(loop_start)} with invisible "
                    "restart for >100% replay rate"
                ),
                loop_start,
                16.0,
                sc,
                cat_min=15.0,
                cat_max=20.0,
                section=loop_sec,
                is_loop=True,
            )
        )

    # 3. Vocal Hook(s): chorus/hook sections or highest-energy vocal windows
    for sec, s_start, s_end, sec_shots in section_groups:
        if _CHORUS_RE.search(sec):
            avg_int = sum(sh.intensity for sh in sec_shots) / max(1, len(sec_shots))
            lipsync_ratio = sum(1 for sh in sec_shots if sh.type is ShotType.LIPSYNC) / max(
                1, len(sec_shots)
            )
            score = 0.78 + 0.14 * avg_int + 0.08 * lipsync_ratio
            candidates.append(
                _make(
                    "vocal_hook",
                    f"Vocal Hook — {sec}",
                    f"High-impact {sec.lower()} hook at {_format_ts(s_start)}",
                    s_start,
                    max(20.0, min(30.0, s_end - s_start)),
                    score,
                    cat_min=15.0,
                    cat_max=30.0,
                    section=sec,
                )
            )
    if analysis and analysis.vocal_windows:
        ranked_vocals = sorted(
            analysis.vocal_windows,
            key=lambda w: (
                _mean_intensity(bars, bar_intensity, w.start, w.end) * min(1.0, w.duration / 8.0)
            ),
            reverse=True,
        )
        for vw in ranked_vocals[:2]:
            avg_int = _mean_intensity(bars, bar_intensity, vw.start, vw.end)
            candidates.append(
                _make(
                    "vocal_hook",
                    "Vocal Hook",
                    f"Peak vocal presence at {_format_ts(vw.start)} (energy {int(avg_int * 100)}%)",
                    vw.start,
                    22.0,
                    0.74 + 0.16 * avg_int,
                    cat_min=15.0,
                    cat_max=30.0,
                )
            )

    # 4. Pattern Interrupt / Bridge Switch-Up (20-30s)
    for sec, s_start, s_end, _ in section_groups:
        if _BRIDGE_RE.search(sec):
            candidates.append(
                _make(
                    "bridge",
                    f"Pattern Interrupt — {sec}",
                    f"Arrangement shift into {sec.lower()} at {_format_ts(s_start)}",
                    s_start,
                    max(20.0, min(30.0, s_end - s_start)),
                    0.87,
                    cat_min=20.0,
                    cat_max=30.0,
                    section=sec,
                )
            )
    if cues and cues.second_peak is not None:
        start = max(0.0, cues.second_peak - one_bar_lead)
        candidates.append(
            _make(
                "switch_up",
                "Pattern Interrupt / Switch-Up",
                f"Secondary peak & final modulation turn at {_format_ts(cues.second_peak)}",
                start,
                24.0,
                0.88,
                cat_min=20.0,
                cat_max=30.0,
            )
        )
    if cues and cues.breakdown is not None:
        start = max(0.0, cues.breakdown - bar_sec)
        candidates.append(
            _make(
                "bridge",
                "Breakdown & Release",
                f"Halftime energy valley at {_format_ts(cues.breakdown)} lifting back up",
                start,
                25.0,
                0.83,
                cat_min=20.0,
                cat_max=30.0,
            )
        )
    elif len(bars) >= 8 and len(bar_intensity) >= 8:
        n = min(len(bars), len(bar_intensity))
        lo_i = int(n * 0.30)
        hi_i = max(lo_i + 1, int(n * 0.80))
        valley_idx = min(range(lo_i, hi_i), key=lambda i: bar_intensity[i])
        valley_t = bars[valley_idx]
        candidates.append(
            _make(
                "bridge",
                "Dynamic Breakdown",
                f"Low-energy dynamic contrast valley at {_format_ts(valley_t)}",
                max(0.0, valley_t - bar_sec),
                24.0,
                0.74,
                cat_min=20.0,
                cat_max=30.0,
            )
        )

    # 5. Lyric / Emotional Anchor (20-35s)
    for sec, s_start, s_end, sec_shots in section_groups:
        if _LYRIC_EMOTION_RE.search(sec):
            lyric_chars = sum(len(sh.lyrics.strip()) for sh in sec_shots)
            if lyric_chars < 12:
                continue
            avg_int = sum(sh.intensity for sh in sec_shots) / max(1, len(sec_shots))
            expressive = 1.0 - abs(avg_int - 0.52)
            score = 0.76 + 0.14 * expressive + min(0.08, lyric_chars / 200.0)
            candidates.append(
                _make(
                    "emotional_lyric",
                    f"Lyric Anchor — {sec}",
                    f"Evocative 4–8 bar lyric phrase in {sec.lower()} at {_format_ts(s_start)}",
                    s_start,
                    max(22.0, min(32.0, s_end - s_start)),
                    score,
                    cat_min=20.0,
                    cat_max=35.0,
                    section=sec,
                )
            )
    if analysis and analysis.lyric_lines:
        timed_lines = [
            ln for ln in analysis.lyric_lines if ln.start is not None and ln.end is not None
        ]
        if timed_lines:
            best_score = -1.0
            best_start = 0.0
            for ln in timed_lines:
                assert ln.start is not None
                win_start = ln.start
                win_end = win_start + 26.0
                words = sum(
                    len(x.text.split())
                    for x in timed_lines
                    if x.start is not None and win_start <= x.start <= win_end
                )
                avg_int = _mean_intensity(bars, bar_intensity, win_start, win_end)
                expressive = 1.0 - abs(avg_int - 0.5)
                sc = min(1.0, words / 40.0) * 0.65 + expressive * 0.35
                if sc > best_score:
                    best_score = sc
                    best_start = win_start
            candidates.append(
                _make(
                    "emotional_lyric",
                    "Emotional Lyric Anchor",
                    f"Storytelling lyric passage starting at {_format_ts(best_start)}",
                    best_start,
                    26.0,
                    0.78 + 0.12 * best_score,
                    cat_min=20.0,
                    cat_max=35.0,
                )
            )

    # 6. Visual / Energy Breakdown (25-35s): biggest low-to-high contrast contrast arc
    if len(bars) >= 10 and len(bar_intensity) >= 10:
        n = min(len(bars), len(bar_intensity))
        best_arc = -1.0
        best_arc_start = 0.0
        for i in range(0, n - 8):
            low_seg = sum(bar_intensity[i : i + 4]) / 4.0
            high_seg = sum(bar_intensity[i + 4 : i + 8]) / 4.0
            arc = high_seg - low_seg
            if arc > best_arc:
                best_arc = arc
                best_arc_start = bars[i]
        if best_arc >= 0.15:
            candidates.append(
                _make(
                    "visual_breakdown",
                    "Stripped-to-Full Breakdown",
                    (
                        f"Before/after energy contrast (+{int(best_arc * 100)}%) "
                        f"starting at {_format_ts(best_arc_start)}"
                    ),
                    best_arc_start,
                    28.0,
                    0.76 + min(0.14, best_arc),
                    cat_min=24.0,
                    cat_max=35.0,
                )
            )

    return candidates


# ---------------------------------------------------------------------------
# Mix candidate generation (Section 2 playbook: Short/Medium & Full Mix)
# ---------------------------------------------------------------------------


@dataclass
class _MergedChapter:
    id: str
    index: int
    start: float
    end: float
    title: str
    artist: str | None
    bpm: float
    energy: float
    mood_tags: set[str]
    genre_tags: set[str]
    key: str | None = None
    first_lift: float | None = None
    main_peak: float | None = None
    cue_confidence: str = "low"


def _merge_chapters(
    analysis: Analysis | None,
    manifest: Manifest | None,
) -> list[_MergedChapter]:
    analyzed_by_id: dict[str, AnalyzedChapter] = {
        ch.id: ch for ch in (analysis.chapters if analysis else [])
    }
    manifest_chapters: list[MixChapter] = manifest.chapters if manifest else []

    merged: list[_MergedChapter] = []
    if manifest_chapters:
        for ch in manifest_chapters:
            ach = analyzed_by_id.get(ch.id)
            merged.append(
                _MergedChapter(
                    id=ch.id,
                    index=ch.index,
                    start=ch.start,
                    end=ch.end,
                    title=ch.title,
                    artist=ch.artist or (ach.artist if ach else None),
                    bpm=ch.bpm,
                    energy=ch.energy,
                    mood_tags={t.strip().lower() for t in ch.mood_tags if t.strip()},
                    genre_tags={t.strip().lower() for t in ch.genre_tags if t.strip()},
                    key=ach.key if ach else None,
                    first_lift=ach.cues.first_lift if (ach and ach.cues) else None,
                    main_peak=ach.cues.main_peak if (ach and ach.cues) else None,
                    cue_confidence=ach.cues.confidence if (ach and ach.cues) else "low",
                )
            )
    elif analysis and analysis.chapters:
        for ach in analysis.chapters:
            merged.append(
                _MergedChapter(
                    id=ach.id,
                    index=ach.index,
                    start=ach.start,
                    end=ach.end,
                    title=ach.title,
                    artist=ach.artist,
                    bpm=ach.bpm,
                    energy=ach.energy,
                    mood_tags={t.strip().lower() for t in ach.mood_tags if t.strip()},
                    genre_tags={t.strip().lower() for t in ach.genre_tags if t.strip()},
                    key=ach.key,
                    first_lift=ach.cues.first_lift if ach.cues else None,
                    main_peak=ach.cues.main_peak if ach.cues else None,
                    cue_confidence=ach.cues.confidence if ach.cues else "low",
                )
            )

    merged.sort(key=lambda c: c.start)
    return merged


def _jaccard_distance(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    union = a | b
    if not union:
        return 0.0
    return 1.0 - (len(a & b) / len(union))


def _chapter_label(ch: _MergedChapter) -> str:
    return f"{ch.artist} — {ch.title}" if ch.artist else ch.title


def _build_mini_medley_candidate(
    chapters: list[_MergedChapter],
    duration: float,
    eff_min: float,
    eff_max: float,
) -> PlannedShort | None:
    """Supercut 4-5 standout chapters at 7-8s each for a 30-45s Rapid Tracklist Preview."""
    if len(chapters) < 3 or duration < 24.0:
        return None
    seg_count = min(5, max(4, len(chapters))) if len(chapters) >= 4 else len(chapters)
    target_total = min(eff_max, max(eff_min, 36.0))
    seg_dur = max(4.0, min(8.5, target_total / seg_count))

    # Pick evenly spaced chapters across the mix, preferring higher-energy tracks in each bucket
    picked: list[_MergedChapter] = []
    bucket_size = len(chapters) / seg_count
    for b in range(seg_count):
        lo = int(b * bucket_size)
        hi = max(lo + 1, int((b + 1) * bucket_size))
        bucket = chapters[lo:hi]
        best_ch = max(bucket, key=lambda c: c.energy)
        picked.append(best_ch)

    segments: list[ShortSegment] = []
    stamps: list[str] = []
    for ch in picked:
        ch_dur = ch.end - ch.start
        if ch_dur < 3.0:
            continue
        bar_sec = _estimate_bar_seconds([], ch.bpm) or 2.0
        # Snap each medley snippet to a 4-bar phrase (~7-8s)
        phrase_seg = max(3.5, min(seg_dur, round(seg_dur / bar_sec) * bar_sec or seg_dur))
        anchor = (
            ch.main_peak
            if (ch.main_peak is not None and ch.start <= ch.main_peak <= ch.end)
            else ch.start + ch_dur * 0.40
        )
        s = max(ch.start, min(anchor - 1.5, ch.end - phrase_seg))
        e = min(ch.end, s + phrase_seg)
        if e - s < 2.0:
            continue
        segments.append(
            ShortSegment(
                start=round(s, 2),
                end=round(e, 2),
                label=f"{_format_ts(ch.start)} · {ch.title}",
                chapter_id=ch.id,
            )
        )
        stamps.append(_format_ts(ch.start))

    if len(segments) < 3:
        return None

    total_medley_dur = round(sum(seg.end - seg.start for seg in segments), 2)
    if total_medley_dur > MAX_SHORT_SECONDS:
        scale = (MAX_SHORT_SECONDS - 1.0) / total_medley_dur
        for seg in segments:
            seg.end = round(seg.start + max(2.0, (seg.end - seg.start) * scale), 2)
        total_medley_dur = round(sum(seg.end - seg.start for seg in segments), 2)

    stamp_chain = " → ".join(stamps)
    return PlannedShort(
        id="",
        title=f"Mini-Medley ({len(segments)}-Track Preview)",
        category="mini_medley",
        category_label=CATEGORY_LABELS["mini_medley"],
        reason=f"Rapid {len(segments)}-track downbeat supercut showcasing set flow ({stamp_chain})",
        start=segments[0].start,
        end=round(segments[0].start + total_medley_dur, 2),
        duration=total_medley_dur,
        score=0.93,
        chapter_ids=[seg.chapter_id for seg in segments if seg.chapter_id],
        hook_text=stamp_chain,
        segments=segments,
    )


def _plan_mix_candidates(
    profile_id: Literal["short_medium_mix", "full_mix"],
    duration: float,
    analysis: Analysis | None,
    manifest: Manifest | None,
    eff_min: float,
    eff_max: float,
    target_dur: float,
) -> list[PlannedShort]:
    candidates: list[PlannedShort] = []
    chapters = _merge_chapters(analysis, manifest)
    bars = analysis.bars if analysis else []

    def _make_mix(
        category: ShortsCategory,
        title: str,
        reason: str,
        raw_start: float,
        preferred_dur: float,
        score: float,
        chapter_ids: list[str],
        *,
        bpm: float | None = None,
        cat_min: float | None = None,
        cat_max: float | None = None,
        hook_text: str | None = None,
    ) -> PlannedShort:
        lo = max(eff_min, cat_min) if (cat_min is not None and cat_min <= eff_max) else eff_min
        hi = min(eff_max, cat_max) if (cat_max is not None and cat_max >= lo) else eff_max
        s, e, bar_count = _align_window_to_phrase(
            raw_start,
            preferred_dur,
            duration,
            lo,
            hi,
            bars=bars,
            bpm=bpm,
        )
        return PlannedShort(
            id="",
            title=title,
            category=category,
            category_label=CATEGORY_LABELS[category],
            reason=reason,
            start=s,
            end=e,
            duration=round(e - s, 2),
            score=round(max(0.0, min(1.0, score)), 3),
            chapter_ids=chapter_ids,
            hook_text=hook_text,
            bar_count=bar_count,
        )

    if not chapters:
        return candidates

    # Mini-Medley / Rapid Tracklist Preview supercut (Section 2 playbook)
    medley = _build_mini_medley_candidate(chapters, duration, eff_min, eff_max)
    if medley is not None:
        candidates.append(medley)

    # Full-mix opening & closing anchors
    if profile_id == "full_mix":
        first = chapters[0]
        # 1.5s scrub test: start at first_lift - 1.5s if present, else 0.0
        open_start = (
            max(0.0, first.first_lift - 1.5)
            if (first.first_lift is not None and first.first_lift < 45.0)
            else 0.0
        )
        candidates.append(
            _make_mix(
                "opening_anchor",
                f"Opening Anchor — {first.title}",
                f"Sets the sonic tone with opener {_chapter_label(first)} ({first.bpm:.0f} BPM)",
                open_start,
                target_dur,
                0.96,
                [first.id],
                bpm=first.bpm,
                hook_text=f"00:00 · {_chapter_label(first)}",
            )
        )

        last = chapters[-1]
        if last.main_peak is not None and last.start <= last.main_peak <= last.end:
            close_start = max(last.start, last.main_peak - target_dur * 0.35)
        else:
            close_start = max(last.start, duration - target_dur)
        candidates.append(
            _make_mix(
                "closing_anchor",
                f"Closing Anchor — {last.title}",
                f"Closing payoff with finale {_chapter_label(last)} at {_format_ts(close_start)}",
                close_start,
                target_dur,
                0.95,
                [last.id],
                bpm=last.bpm,
                hook_text=f"Finale · {_chapter_label(last)}",
            )
        )

    # Adjacent chapter transitions: Handoff Flex (10-12s before exit -> 18-25s into Track B)
    for prev_ch, next_ch in zip(chapters, chapters[1:], strict=False):
        boundary = next_ch.start
        bpm_diff = abs(next_ch.bpm - prev_ch.bpm)
        energy_diff = abs(next_ch.energy - prev_ch.energy)
        tag_dist = _jaccard_distance(
            prev_ch.genre_tags | prev_ch.mood_tags,
            next_ch.genre_tags | next_ch.mood_tags,
        )
        avg_energy = (prev_ch.energy + next_ch.energy) / 2.0

        # Start 11s before Track A exits, ride ~23-26s into Track B's drop (34-38s total)
        outgoing_lead = min(11.5, target_dur * 0.35)
        t_start = max(0.0, boundary - outgoing_lead)
        handoff_dur = max(30.0, min(42.0, target_dur))
        bpm_tightness = max(0.0, 1.0 - bpm_diff / 20.0)
        key_bonus = 0.06 if (prev_ch.key and next_ch.key and prev_ch.key == next_ch.key) else 0.0
        overlay = f"{prev_ch.title} ➔ {next_ch.title}"

        if profile_id == "short_medium_mix":
            trans_score = 0.74 + 0.18 * bpm_tightness + 0.06 * avg_energy + key_bonus
            candidates.append(
                _make_mix(
                    "seamless_transition",
                    f"Transition: {prev_ch.title} → {next_ch.title}",
                    (
                        f"11s lead-in to seamless blend at {_format_ts(boundary)} "
                        f"({prev_ch.bpm:.0f} → {next_ch.bpm:.0f} BPM)"
                    ),
                    t_start,
                    handoff_dur,
                    trans_score,
                    [prev_ch.id, next_ch.id],
                    bpm=next_ch.bpm,
                    cat_min=28.0,
                    cat_max=45.0,
                    hook_text=overlay,
                )
            )
        else:
            handoff_score = 0.74 + 0.20 * bpm_tightness + 0.06 * avg_energy + key_bonus
            candidates.append(
                _make_mix(
                    "beat_matched_handoff",
                    f"Handoff: {prev_ch.title} → {next_ch.title}",
                    (
                        f"Beat-matched handoff at {_format_ts(boundary)} "
                        f"({prev_ch.bpm:.0f} → {next_ch.bpm:.0f} BPM, Δ{bpm_diff:.1f})"
                    ),
                    t_start,
                    handoff_dur,
                    handoff_score,
                    [prev_ch.id, next_ch.id],
                    bpm=next_ch.bpm,
                    cat_min=30.0,
                    cat_max=45.0,
                    hook_text=overlay,
                )
            )

            shift_signal = (
                0.55 * tag_dist
                + 0.30 * min(1.0, energy_diff * 2.0)
                + 0.15 * min(1.0, bpm_diff / 18.0)
            )
            if shift_signal >= 0.20 or len(chapters) >= 6:
                shift_score = 0.70 + 0.26 * shift_signal
                next_tags = sorted(next_ch.genre_tags or next_ch.mood_tags)[:2]
                tag_note = f" into {', '.join(next_tags)}" if next_tags else ""
                candidates.append(
                    _make_mix(
                        "mood_shift",
                        f"Mood Shift: {prev_ch.title} → {next_ch.title}",
                        (
                            f"Energy / sub-genre shift at {_format_ts(boundary)}{tag_note} "
                            f"({int(prev_ch.energy * 100)}% → {int(next_ch.energy * 100)}%)"
                        ),
                        t_start,
                        35.0,
                        shift_score,
                        [prev_ch.id, next_ch.id],
                        bpm=next_ch.bpm,
                        cat_min=30.0,
                        cat_max=40.0,
                        hook_text=overlay,
                    )
                )

    # Per-chapter Peak Drops, Vibe Anchors, Hidden Gems (past 40% runtime), & Tracklist Reveals
    deep_cutoff = max(duration * 0.40, 12 * 60.0 if profile_id == "full_mix" else duration * 0.45)
    for ch in chapters:
        ch_dur = ch.end - ch.start
        if ch_dur < _MIN_RENDERABLE_SECONDS:
            continue

        bar_sec = _estimate_bar_seconds([], ch.bpm) or 2.0
        peak_t = (
            ch.main_peak
            if (ch.main_peak is not None and ch.start <= ch.main_peak <= ch.end)
            else (ch.start + ch_dur * 0.45)
        )
        p_start = max(ch.start, peak_t - max(1.5, min(3.0, bar_sec * 1.5)))
        conf_bonus = (
            0.06
            if ch.cue_confidence == "high"
            else (0.03 if ch.cue_confidence == "medium" else 0.0)
        )
        peak_score = 0.70 + 0.22 * ch.energy + conf_bonus
        candidates.append(
            _make_mix(
                "peak_drop",
                f"Peak Drop — {ch.title}",
                (
                    f"High-energy peak in {_chapter_label(ch)} at {_format_ts(peak_t)} "
                    f"(energy {int(ch.energy * 100)}%)"
                ),
                p_start,
                target_dur,
                peak_score,
                [ch.id],
                bpm=ch.bpm,
                hook_text=f"{_format_ts(ch.start)} · {_chapter_label(ch)}",
            )
        )

        # Use-Case / Vibe Anchor (25-35s): tracks with strong mood/genre identity or peak BPM
        if ch.mood_tags or ch.genre_tags or ch.energy >= 0.75:
            vibe_tags = sorted(ch.mood_tags or ch.genre_tags)[:2]
            vibe_label = ", ".join(vibe_tags) if vibe_tags else f"{ch.bpm:.0f} BPM peak"
            vibe_score = 0.72 + 0.16 * ch.energy + (0.06 if vibe_tags else 0.0)
            candidates.append(
                _make_mix(
                    "vibe_anchor",
                    f"Vibe Anchor — {ch.title}",
                    f"Signature {vibe_label} moment at {_format_ts(peak_t)} ({ch.bpm:.0f} BPM)",
                    p_start,
                    30.0,
                    vibe_score,
                    [ch.id],
                    bpm=ch.bpm,
                    cat_min=25.0,
                    cat_max=35.0,
                    hook_text=f"Vibe: {vibe_label} · {_chapter_label(ch)}",
                )
            )

        # Hidden Gem Standout (20-30s): buried past 40% into the set
        if ch.start >= deep_cutoff and ch.index < len(chapters) - 1:
            gem_score = 0.76 + 0.20 * ch.energy + conf_bonus
            candidates.append(
                _make_mix(
                    "hidden_gem",
                    f"Hidden Gem — {ch.title}",
                    (
                        f"Late-set standout buried at {_format_ts(ch.start)} "
                        f"to pull Shorts traffic into middle chapters"
                    ),
                    p_start,
                    26.0,
                    gem_score,
                    [ch.id],
                    bpm=ch.bpm,
                    cat_min=20.0,
                    cat_max=30.0,
                    hook_text=f"Hidden gem at {_format_ts(ch.start)} · {_chapter_label(ch)}",
                )
            )

        # Tracklist reveal (short/medium mix)
        if profile_id == "short_medium_mix":
            r_start = max(0.0, ch.start - 2.0) if ch.index > 0 else ch.start
            reveal_score = 0.70 + 0.16 * ch.energy + (0.06 if ch.artist else 0.0)
            candidates.append(
                _make_mix(
                    "tracklist_reveal",
                    f"Track Reveal — {ch.title}",
                    f"Now-playing reveal for {_chapter_label(ch)} at {_format_ts(ch.start)}",
                    r_start,
                    target_dur,
                    reveal_score,
                    [ch.id],
                    bpm=ch.bpm,
                    hook_text=f"ID: {_chapter_label(ch)} ({_format_ts(ch.start)})",
                )
            )

    return candidates


# ---------------------------------------------------------------------------
# Diversity, non-overlap selection & rollout pacing
# ---------------------------------------------------------------------------


def _assign_rollout_days(profile_id: ShortsProfile, clips: list[PlannedShort]) -> None:
    """Assign staggered release days (Day 1, Day 3, ...) ranked by editorial conversion priority."""
    step_days = 2 if profile_id == "single_song" else 3
    ranked = sorted(
        clips,
        key=lambda c: (_ROLLOUT_PRIORITY.get(c.category, 10), -c.score, c.start),
    )
    for idx, clip in enumerate(ranked):
        clip.rollout_day = 1 + idx * step_days


def _select_diverse_clips(
    profile_id: ShortsProfile,
    candidates: list[PlannedShort],
    target_count: int,
    total_duration: float,
    eff_min: float,
    eff_max: float,
    target_dur: float,
    analysis: Analysis | None,
    manifest: Manifest | None,
) -> list[PlannedShort]:
    selected: list[PlannedShort] = []
    max_overlap = 0.15

    def _is_clear(cand: PlannedShort, threshold: float = max_overlap) -> bool:
        # Multi-segment mini-medleys are supercuts and don't collide with single-window clips
        if cand.category == "mini_medley":
            return all(s.category != "mini_medley" for s in selected)
        return all(
            s.category == "mini_medley"
            or _overlap_ratio(cand.start, cand.end, s.start, s.end) <= threshold
            for s in selected
        )

    def _temporal_spread_bonus(cand: PlannedShort) -> float:
        single_sel = [s for s in selected if s.category != "mini_medley"]
        if not single_sel or total_duration <= 0.0 or cand.category == "mini_medley":
            return 0.0
        mid = (cand.start + cand.end) / 2.0
        nearest_dist = min(abs(mid - (s.start + s.end) / 2.0) for s in single_sel)
        return min(0.12, (nearest_dist / total_duration) * 0.25)

    # Pass 1: guarantee coverage across primary editorial categories
    for cat in _TIER_PRIMARY_CATEGORIES[profile_id]:
        if len(selected) >= target_count:
            break
        pool = [c for c in candidates if c.category == cat and _is_clear(c)]
        if not pool:
            continue
        best = max(pool, key=lambda c: c.score + _temporal_spread_bonus(c))
        selected.append(best)

    # Pass 2: round-robin fill categories to keep variety balanced across timeline
    fill_cats = _TIER_FILL_CATEGORIES[profile_id]
    made_progress = True
    while len(selected) < target_count and made_progress:
        made_progress = False
        for cat in fill_cats:
            if len(selected) >= target_count:
                break
            pool = [c for c in candidates if c.category == cat and _is_clear(c)]
            if not pool:
                continue
            best = max(pool, key=lambda c: c.score + _temporal_spread_bonus(c))
            selected.append(best)
            made_progress = True

    # Pass 3: any remaining non-overlapping candidate regardless of category
    while len(selected) < target_count:
        pool = [c for c in candidates if _is_clear(c)]
        if not pool:
            break
        best = max(pool, key=lambda c: c.score + _temporal_spread_bonus(c))
        selected.append(best)

    # Pass 4: synthesize evenly-spaced fallback highlights if metadata was sparse
    if len(selected) < target_count and total_duration >= _MIN_RENDERABLE_SECONDS:
        bars = analysis.bars if analysis else []
        bar_intensity = analysis.bar_intensity if analysis else []
        bpm = analysis.tempo_bpm if analysis else None
        stride = total_duration / max(1, target_count)
        for idx in range(target_count):
            if len(selected) >= target_count:
                break
            raw_start = idx * stride
            s, e, bar_count = _align_window_to_phrase(
                raw_start,
                target_dur,
                total_duration,
                eff_min,
                eff_max,
                bars=bars,
                bpm=bpm,
            )
            if any(
                ex.category != "mini_medley" and _overlap_ratio(s, e, ex.start, ex.end) > 0.35
                for ex in selected
            ):
                continue
            avg_int = _mean_intensity(bars, bar_intensity, s, e)
            selected.append(
                PlannedShort(
                    id="",
                    title=f"Highlight {idx + 1}",
                    category="highlight",
                    category_label=CATEGORY_LABELS["highlight"],
                    reason=f"Balanced timeline highlight at {_format_ts(s)}",
                    start=s,
                    end=e,
                    duration=round(e - s, 2),
                    score=round(0.60 + 0.15 * avg_int, 3),
                    lyric_excerpt=_lyric_snippet(s, e, analysis, manifest),
                    bar_count=bar_count,
                )
            )

    _assign_rollout_days(profile_id, selected)
    selected.sort(key=lambda c: (c.category == "mini_medley", c.start))
    for i, clip in enumerate(selected, start=1):
        clip.id = f"short_{i:02d}"
    return selected


def plan_shorts(
    duration: float,
    mode: ProjectMode | str,
    analysis: Analysis | None,
    manifest: Manifest | None,
    *,
    clip_count: int | None = None,
    min_duration: float | None = None,
    max_duration: float | None = None,
    profile_override: ShortsProfile | None = None,
) -> tuple[ShortsProfileSpec, int, list[PlannedShort]]:
    """Plan editorial short clips for a project without invoking FFmpeg."""
    if duration < _MIN_RENDERABLE_SECONDS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Final video is too short to generate shorts clips.",
        )

    chapter_count = (
        len(manifest.chapters)
        if (manifest and manifest.chapters)
        else (len(analysis.chapters) if (analysis and analysis.chapters) else 0)
    )
    spec, default_clips = detect_shorts_profile(
        duration=duration,
        mode=mode,
        chapter_count=chapter_count,
        profile_override=profile_override,
    )

    target_count = clip_count if clip_count is not None else default_clips
    min_d = min_duration if min_duration is not None else spec.min_seconds
    max_d = min(
        MAX_SHORT_SECONDS,
        max_duration if max_duration is not None else spec.max_seconds,
    )
    if min_d > max_d:
        min_d, max_d = max_d, min_d

    eff_min, eff_max, target_dur = _effective_duration_bounds(duration, min_d, max_d)

    if spec.id == "single_song":
        candidates = _plan_single_song_candidates(
            duration, analysis, manifest, eff_min, eff_max, target_dur
        )
    else:
        candidates = _plan_mix_candidates(
            spec.id, duration, analysis, manifest, eff_min, eff_max, target_dur
        )

    selected = _select_diverse_clips(
        spec.id,
        candidates,
        target_count,
        duration,
        eff_min,
        eff_max,
        target_dur,
        analysis,
        manifest,
    )
    return spec, default_clips, selected


# ---------------------------------------------------------------------------
# Source resolution, persistence, and FFmpeg rendering
# ---------------------------------------------------------------------------


def shorts_meta_path(project: Project) -> Path:
    return project.root / SHORTS_META_FILENAME


def shorts_output_dir(project: Project) -> Path:
    return project.root / SHORTS_OUTPUT_SUBDIR


def _probe_media_info(video_path: Path) -> tuple[float | None, bool]:
    """Return (duration_seconds, has_audio) via ffprobe."""
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_type",
                "-of",
                "json",
                str(video_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=_FFPROBE_TIMEOUT_SECONDS,
            shell=False,
        )
        data = json.loads(proc.stdout)
    except (FileNotFoundError, subprocess.SubprocessError, ValueError):
        return None, True

    duration: float | None = None
    raw_dur = (data.get("format") or {}).get("duration")
    if raw_dur is not None:
        try:
            parsed = float(raw_dur)
            if math.isfinite(parsed) and parsed > 0:
                duration = parsed
        except (TypeError, ValueError):
            duration = None

    streams = data.get("streams") or []
    has_audio = any(isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams)
    return duration, has_audio


def resolve_source_video(
    project: Project,
    meta: dict[str, Any],
    *,
    source: ShortsSourceKind = "auto",
    manifest: Manifest | None = None,
    analysis: Analysis | None = None,
) -> ResolvedSourceVideo | None:
    """Resolve the best available assembled video for shorts extraction."""
    candidates: list[tuple[Literal["final_master", "draft_preview"], str]] = []

    final_raw = meta.get("final_render")
    if (
        isinstance(final_raw, dict)
        and final_raw.get("status") == "completed"
        and isinstance(final_raw.get("output_path"), str)
        and final_raw["output_path"]
    ):
        candidates.append(("final_master", final_raw["output_path"]))

    assembled_rel = meta.get("assembled_video_path")
    if isinstance(assembled_rel, str) and assembled_rel:
        candidates.append(("draft_preview", assembled_rel))

    if source != "auto":
        candidates = [c for c in candidates if c[0] == source]

    for kind, rel_path in candidates:
        try:
            abs_path = project.path(rel_path)
        except MVDError:
            continue
        if not abs_path.is_file() or abs_path.is_symlink():
            continue
        probed_dur, _ = _probe_media_info(abs_path)
        fallback_dur = (
            manifest.duration
            if manifest and manifest.duration > 0
            else (analysis.duration if analysis and analysis.duration > 0 else 0.0)
        )
        duration = probed_dur if (probed_dur is not None and probed_dur > 0) else fallback_dur
        return ResolvedSourceVideo(
            source_kind=kind,
            relative_path=project.rel(abs_path),
            abs_path=abs_path,
            duration=round(duration, 2),
        )
    return None


def load_shorts_metadata(project: Project) -> dict[str, Any] | None:
    path = shorts_meta_path(project)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _run_ffmpeg(args: list[str]) -> None:
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=_FFMPEG_CLIP_TIMEOUT_SECONDS,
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
            detail="FFmpeg timed out while rendering shorts clip.",
        ) from exc
    except subprocess.CalledProcessError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="FFmpeg failed while rendering shorts clip.",
        ) from exc


def _build_video_filter(aspect_ratio: ShortsAspectRatio, reframe_mode: ShortsReframeMode) -> str:
    if aspect_ratio == "16:9":
        return "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
    if reframe_mode == "blur_pad":
        return (
            "split[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,gblur=sigma=24[b];"
            "[fg]scale=1080:1920:force_original_aspect_ratio=decrease:flags=lanczos[f];"
            "[b][f]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    return (
        "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:1920,setsar=1"
    )


def _extract_poster(mp4_path: Path, dest_jpg: Path, duration: float) -> None:
    tmp_jpg = dest_jpg.parent / f".tmp_{uuid.uuid4().hex[:8]}.jpg"
    thumb_offset = min(max(0.0, duration * 0.25), max(0.0, duration - 0.1))
    try:
        _run_ffmpeg(
            [
                "-ss",
                f"{thumb_offset:.3f}",
                "-i",
                str(mp4_path),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(tmp_jpg),
            ]
        )
        os.replace(tmp_jpg, dest_jpg)
    finally:
        tmp_jpg.unlink(missing_ok=True)


def _validate_filter_expr(expr: str, field_name: str) -> str:
    if not isinstance(expr, str):
        raise ValueError(f"{field_name} must be a string.")
    cleaned = expr.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty.")
    if any(ch in cleaned for ch in ("\x00", "\r", "\n")):
        raise ValueError(f"{field_name} contains invalid control characters.")
    return cleaned


def _validate_overlay_path(path: Path | None) -> Path | None:
    if path is None:
        return None
    if not isinstance(path, Path):
        raise ValueError("overlay_image_path must be a pathlib.Path.")
    if any(ch in str(path) for ch in ("\x00", "\r", "\n")):
        raise ValueError("overlay_image_path contains invalid control characters.")
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise ValueError(
            f"overlay_image_path must point to an existing regular file: {path}"
        ) from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"overlay_image_path must point to an existing regular file: {path}")
    return path.resolve()


def _validate_unit_ratio(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number in [0.0, 1.0].")
    fval = float(value)
    if not math.isfinite(fval) or not (0.0 <= fval <= 1.0):
        raise ValueError(f"{field_name} must be a finite number in [0.0, 1.0].")
    return round(fval, 4)


def _normalize_safe_zone_warnings(raw_warnings: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_warnings, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in raw_warnings:
        if not isinstance(item, Mapping):
            continue
        platform = item.get("platform")
        platform_name = item.get("platform_name")
        edge = item.get("edge")
        inset_pct = item.get("inset_pct")
        message = item.get("message")
        if not (
            isinstance(platform, str)
            and isinstance(platform_name, str)
            and isinstance(edge, str)
            and isinstance(message, str)
            and not isinstance(inset_pct, bool)
            and isinstance(inset_pct, (int, float))
            and math.isfinite(float(inset_pct))
        ):
            continue
        key = (platform, edge, message)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "platform": platform,
                "platform_name": platform_name,
                "edge": edge,
                "inset_pct": round(float(inset_pct), 4),
                "message": message,
            }
        )
    return out


def _validate_render_plan(plan: ShortClipRenderPlan) -> tuple[Path | None, list[str] | None]:
    if plan.video_filter is not None and plan.filter_complex is not None:
        raise ValueError("Cannot set both video_filter and filter_complex on ShortClipRenderPlan.")
    if plan.video_filter is not None:
        _validate_filter_expr(plan.video_filter, "video_filter")
    if plan.filter_complex is not None:
        fc = _validate_filter_expr(plan.filter_complex, "filter_complex")
        if "[vout]" not in fc:
            raise ValueError("filter_complex must produce a [vout] output pad.")
    seg_filters: list[str] | None = None
    if plan.segment_video_filters is not None:
        if isinstance(plan.segment_video_filters, (str, bytes)):
            raise ValueError("segment_video_filters must be a sequence of filter strings.")
        seg_filters = [
            _validate_filter_expr(expr, "segment_video_filters")
            for expr in plan.segment_video_filters
        ]
        if not seg_filters:
            raise ValueError("segment_video_filters must not be empty when provided.")
    if plan.post_concat_video_filter is not None:
        _validate_filter_expr(plan.post_concat_video_filter, "post_concat_video_filter")
    overlay_path = _validate_overlay_path(plan.overlay_image_path)
    _validate_unit_ratio(plan.crop_center_x, "crop_center_x")
    _validate_unit_ratio(plan.crop_center_y, "crop_center_y")
    return overlay_path, seg_filters


def _extract_clip_framing_metadata(plan: ShortClipRenderPlan | None) -> dict[str, Any]:
    if plan is None:
        return {}
    meta: dict[str, Any] = {}
    cx = _validate_unit_ratio(plan.crop_center_x, "crop_center_x")
    if cx is not None:
        meta["crop_center_x"] = cx
    cy = _validate_unit_ratio(plan.crop_center_y, "crop_center_y")
    if cy is not None:
        meta["crop_center_y"] = cy
    if plan.face_detected is not None:
        meta["face_detected"] = bool(plan.face_detected)
    if plan.safe_zone_ok is not None:
        meta["safe_zone_ok"] = bool(plan.safe_zone_ok)
    warnings = _normalize_safe_zone_warnings(plan.safe_zone_warnings)
    if warnings:
        meta["safe_zone_warnings"] = warnings
    return meta


def _summarize_batch_framing_metadata(
    clips: Sequence[Mapping[str, Any]],
    *,
    safe_zone_targets: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Aggregate per-clip framing and safe-zone diagnostics into batch metadata."""
    face_values: list[bool] = []
    face_crop_xs: list[float] = []
    all_crop_xs: list[float] = []
    safe_zone_oks: list[bool] = []
    raw_warnings: list[Any] = []

    for clip in clips:
        raw_face = clip.get("face_detected")
        if isinstance(raw_face, bool):
            face_values.append(raw_face)
        raw_cx = clip.get("crop_center_x")
        if not isinstance(raw_cx, bool) and isinstance(raw_cx, (int, float)):
            fcx = float(raw_cx)
            if math.isfinite(fcx) and 0.0 <= fcx <= 1.0:
                all_crop_xs.append(fcx)
                if raw_face is True:
                    face_crop_xs.append(fcx)
        raw_sz = clip.get("safe_zone_ok")
        if isinstance(raw_sz, bool):
            safe_zone_oks.append(raw_sz)
        clip_warnings = clip.get("safe_zone_warnings")
        if isinstance(clip_warnings, list):
            raw_warnings.extend(clip_warnings)

    warnings_out = _normalize_safe_zone_warnings(raw_warnings)
    targets_out = (
        [t.strip() for t in safe_zone_targets if isinstance(t, str) and t.strip()]
        if safe_zone_targets is not None
        else []
    )
    if not (face_values or all_crop_xs or safe_zone_oks or warnings_out or targets_out):
        return {}

    summary: dict[str, Any] = {}
    cx_pool = face_crop_xs if face_crop_xs else all_crop_xs
    if cx_pool:
        avg_cx = round(sum(cx_pool) / len(cx_pool), 4)
        summary["crop_center_x"] = avg_cx
        summary["crop_x_ratio"] = avg_cx
    if face_values:
        summary["face_detected"] = any(face_values)
    if safe_zone_oks:
        summary["safe_zone_ok"] = all(safe_zone_oks)
    elif warnings_out:
        summary["safe_zone_ok"] = False
    if warnings_out or safe_zone_oks:
        summary["safe_zone_warnings"] = warnings_out
    if targets_out:
        summary["safe_zone_targets"] = targets_out
    return summary


def _merge_batch_framing_override(
    base: dict[str, Any],
    override: Mapping[str, Any] | None,
) -> dict[str, Any]:
    merged = dict(base)
    if not override:
        return merged
    if "crop_center_x" in override and override["crop_center_x"] is not None:
        cx = _validate_unit_ratio(override["crop_center_x"], "crop_center_x")
        if cx is not None:
            merged["crop_center_x"] = cx
            if "crop_x_ratio" not in override or override["crop_x_ratio"] is None:
                merged["crop_x_ratio"] = cx
    if "crop_x_ratio" in override and override["crop_x_ratio"] is not None:
        rx = _validate_unit_ratio(override["crop_x_ratio"], "crop_x_ratio")
        if rx is not None:
            merged["crop_x_ratio"] = rx
            if "crop_center_x" not in merged:
                merged["crop_center_x"] = rx
    if "face_detected" in override and override["face_detected"] is not None:
        merged["face_detected"] = bool(override["face_detected"])
    if "safe_zone_ok" in override and override["safe_zone_ok"] is not None:
        merged["safe_zone_ok"] = bool(override["safe_zone_ok"])
    if "safe_zone_warnings" in override and override["safe_zone_warnings"] is not None:
        merged["safe_zone_warnings"] = _normalize_safe_zone_warnings(override["safe_zone_warnings"])
    if "safe_zone_targets" in override and override["safe_zone_targets"] is not None:
        raw_targets = override["safe_zone_targets"]
        if isinstance(raw_targets, (list, tuple)):
            merged["safe_zone_targets"] = [
                t.strip() for t in raw_targets if isinstance(t, str) and t.strip()
            ]
    return merged


def _render_single_clip(
    source_path: Path,
    dest_mp4: Path,
    dest_jpg: Path,
    start: float,
    duration: float,
    aspect_ratio: ShortsAspectRatio,
    reframe_mode: ShortsReframeMode,
    has_audio: bool,
    *,
    is_loop: bool = False,
    render_plan: ShortClipRenderPlan | None = None,
) -> None:
    overlay_path: Path | None = None
    if render_plan is not None:
        overlay_path, _ = _validate_render_plan(render_plan)

    vf = _build_video_filter(aspect_ratio, reframe_mode)
    tmp_mp4 = dest_mp4.parent / f".tmp_{uuid.uuid4().hex[:8]}.mp4"

    args: list[str] = [
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(source_path),
    ]
    if overlay_path is not None:
        args.extend(["-i", str(overlay_path)])

    if render_plan is not None and render_plan.filter_complex is not None:
        fc = _validate_filter_expr(render_plan.filter_complex, "filter_complex").rstrip(";").strip()
        if overlay_path is not None:
            args.extend(
                [
                    "-filter_complex",
                    f"{fc};[vout][1:v]overlay=0:0:format=auto[vfinal]",
                    "-map",
                    "[vfinal]",
                ]
            )
        else:
            args.extend(["-filter_complex", fc, "-map", "[vout]"])
    else:
        custom_vf = (
            _validate_filter_expr(render_plan.video_filter, "video_filter")
            if (render_plan is not None and render_plan.video_filter is not None)
            else None
        )
        active_vf = custom_vf if custom_vf is not None else vf
        is_complex_default = (
            custom_vf is None and aspect_ratio == "9:16" and reframe_mode == "blur_pad"
        )
        if overlay_path is not None:
            args.extend(
                [
                    "-filter_complex",
                    f"[0:v]{active_vf}[vbase];[vbase][1:v]overlay=0:0:format=auto[vout]",
                    "-map",
                    "[vout]",
                ]
            )
        elif is_complex_default:
            args.extend(["-filter_complex", f"[0:v]{active_vf}[vout]", "-map", "[vout]"])
        else:
            args.extend(["-vf", active_vf, "-map", "0:v:0"])

    if has_audio:
        if is_loop:
            # Seamless loop: tiny 15ms anti-click micro-fade so end flows invisibly into beat 1
            fade_in = 0.015
            fade_out = 0.015
        else:
            fade_in = min(0.25, duration * 0.10)
            fade_out = min(0.45, duration * 0.18)
        fade_out_start = max(0.0, duration - fade_out)
        args.extend(
            [
                "-map",
                "0:a:0?",
                "-af",
                (
                    f"afade=t=in:st=0:d={fade_in:.3f},"
                    f"afade=t=out:st={fade_out_start:.3f}:d={fade_out:.3f}"
                ),
                "-c:a",
                "aac",
                "-b:a",
                "192k",
            ]
        )
    else:
        args.append("-an")

    args.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(tmp_mp4),
        ]
    )

    try:
        _run_ffmpeg(args)
        os.replace(tmp_mp4, dest_mp4)
    finally:
        tmp_mp4.unlink(missing_ok=True)

    _extract_poster(dest_mp4, dest_jpg, duration)


def _render_medley_clip(
    source_path: Path,
    dest_mp4: Path,
    dest_jpg: Path,
    segments: list[ShortSegment],
    aspect_ratio: ShortsAspectRatio,
    reframe_mode: ShortsReframeMode,
    has_audio: bool,
    *,
    render_plan: ShortClipRenderPlan | None = None,
) -> float:
    """Render a multi-segment Mini-Medley supercut via FFmpeg concat."""
    overlay_path: Path | None = None
    seg_filters: list[str] | None = None
    plan_vf: str | None = None
    post_vf: str | None = None
    if render_plan is not None:
        overlay_path, seg_filters = _validate_render_plan(render_plan)
        if render_plan.filter_complex is not None:
            raise ValueError(
                "filter_complex is not supported for multi-segment medley clips; "
                "use segment_video_filters and/or post_concat_video_filter."
            )
        if render_plan.video_filter is not None:
            plan_vf = _validate_filter_expr(render_plan.video_filter, "video_filter")
        if render_plan.post_concat_video_filter is not None:
            post_vf = _validate_filter_expr(
                render_plan.post_concat_video_filter, "post_concat_video_filter"
            )

    vf = _build_video_filter(aspect_ratio, reframe_mode)
    tmp_mp4 = dest_mp4.parent / f".tmp_{uuid.uuid4().hex[:8]}.mp4"

    args: list[str] = []
    valid_segs: list[tuple[int, float, float]] = []
    remaining_budget = MAX_SHORT_SECONDS
    for seg_idx, seg in enumerate(segments):
        dur = min(seg.end - seg.start, remaining_budget)
        if dur >= _MIN_RENDERABLE_SECONDS:
            valid_segs.append((seg_idx, seg.start, dur))
            args.extend(["-ss", f"{seg.start:.3f}", "-t", f"{dur:.3f}", "-i", str(source_path)])
            remaining_budget -= dur
            if remaining_budget < _MIN_RENDERABLE_SECONDS:
                break

    n = len(valid_segs)
    if n == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Medley clip has no renderable segments (each must be at least 2.0s).",
        )
    if overlay_path is not None:
        args.extend(["-i", str(overlay_path)])

    total_dur = sum(d for _, _, d in valid_segs)

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    for i, (orig_idx, _, seg_d) in enumerate(valid_segs):
        seg_override: str | None = None
        if seg_filters is not None:
            if orig_idx < len(seg_filters):
                seg_override = seg_filters[orig_idx]
            elif i < len(seg_filters):
                seg_override = seg_filters[i]
        elif plan_vf is not None:
            seg_override = plan_vf

        if seg_override is not None:
            filter_parts.append(f"[{i}:v]{seg_override},setpts=PTS-STARTPTS[v{i}]")
        elif aspect_ratio == "9:16" and reframe_mode == "blur_pad":
            filter_parts.append(
                f"[{i}:v]split[bg{i}][fg{i}];"
                f"[bg{i}]scale=1080:1920:force_original_aspect_ratio=increase,"
                f"crop=1080:1920,gblur=sigma=24[b{i}];"
                f"[fg{i}]scale=1080:1920:force_original_aspect_ratio=decrease:flags=lanczos[f{i}];"
                f"[b{i}][f{i}]overlay=(W-w)/2:(H-h)/2,setsar=1,setpts=PTS-STARTPTS[v{i}]"
            )
        else:
            filter_parts.append(f"[{i}:v]{vf},setpts=PTS-STARTPTS[v{i}]")
        concat_inputs.append(f"[v{i}]")
        if has_audio:
            micro_out = max(0.0, seg_d - 0.03)
            filter_parts.append(
                f"[{i}:a]asetpts=PTS-STARTPTS,"
                f"afade=t=in:st=0:d=0.03,afade=t=out:st={micro_out:.3f}:d=0.03[a{i}]"
            )
            concat_inputs.append(f"[a{i}]")

    has_post_chain = post_vf is not None or overlay_path is not None
    concat_vlabel = "[vcat]" if has_post_chain else "[vout]"
    if has_audio:
        filter_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=1{concat_vlabel}[aout]")
    else:
        filter_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=0{concat_vlabel}")

    cur_vlabel = concat_vlabel
    if post_vf is not None:
        next_vlabel = "[vpost]" if overlay_path is not None else "[vout]"
        filter_parts.append(f"{cur_vlabel}{post_vf}{next_vlabel}")
        cur_vlabel = next_vlabel
    if overlay_path is not None:
        filter_parts.append(f"{cur_vlabel}[{n}:v]overlay=0:0:format=auto[vout]")

    if has_audio:
        args.extend(
            [
                "-filter_complex",
                ";".join(filter_parts),
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
            ]
        )
    else:
        args.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]", "-an"])

    args.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(tmp_mp4),
        ]
    )

    try:
        _run_ffmpeg(args)
        os.replace(tmp_mp4, dest_mp4)
    finally:
        tmp_mp4.unlink(missing_ok=True)

    _extract_poster(dest_mp4, dest_jpg, total_dur)
    return round(total_dur, 2)


def render_shorts(
    project: Project,
    source_video: ResolvedSourceVideo,
    profile_id: ShortsProfile,
    clips: list[PlannedShort],
    *,
    aspect_ratio: ShortsAspectRatio = "9:16",
    reframe_mode: ShortsReframeMode = "crop",
    manifest: Manifest | None = None,
    clip_render_hook: ShortClipRenderHook | None = None,
    batch_metadata_hook: ShortsBatchMetadataHook | None = None,
) -> list[dict[str, Any]]:
    """Render planned short clips from ``source_video`` into ``output/shorts/``."""
    out_dir = shorts_output_dir(project)
    if out_dir.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid shorts output directory.",
        )
    out_dir.mkdir(parents=True, exist_ok=True)

    _, has_audio = _probe_media_info(source_video.abs_path)
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")

    keep_names: set[str] = set()
    rendered_items: list[dict[str, Any]] = []
    total_clips = len(clips)
    for idx, clip in enumerate(clips, start=1):
        clip_id = validate_safe_id(clip.id or f"short_{idx:02d}", "short id")
        mp4_name = f"{clip_id}.mp4"
        jpg_name = f"{clip_id}.jpg"
        keep_names.add(mp4_name)
        keep_names.add(jpg_name)

        dest_mp4 = out_dir / mp4_name
        dest_jpg = out_dir / jpg_name

        render_plan: ShortClipRenderPlan | None = None
        if clip_render_hook is not None:
            ctx = ShortsRenderContext(
                project=project,
                source_video=source_video,
                clip=clip,
                clip_id=clip_id,
                clip_index=idx - 1,
                total_clips=total_clips,
                aspect_ratio=aspect_ratio,
                reframe_mode=reframe_mode,
                has_audio=has_audio,
                manifest=manifest,
            )
            render_plan = clip_render_hook(ctx)

        if len(clip.segments) >= 2:
            clip_dur = _render_medley_clip(
                source_path=source_video.abs_path,
                dest_mp4=dest_mp4,
                dest_jpg=dest_jpg,
                segments=clip.segments,
                aspect_ratio=aspect_ratio,
                reframe_mode=reframe_mode,
                has_audio=has_audio,
                render_plan=render_plan,
            )
            clip_start = round(clip.segments[0].start, 2)
            clip_end = round(clip_start + clip_dur, 2)
        else:
            clip_dur = min(MAX_SHORT_SECONDS, max(_MIN_RENDERABLE_SECONDS, clip.end - clip.start))
            _render_single_clip(
                source_path=source_video.abs_path,
                dest_mp4=dest_mp4,
                dest_jpg=dest_jpg,
                start=clip.start,
                duration=clip_dur,
                aspect_ratio=aspect_ratio,
                reframe_mode=reframe_mode,
                has_audio=has_audio,
                is_loop=clip.is_loop or clip.category == "seamless_loop",
                render_plan=render_plan,
            )
            clip_start = round(clip.start, 2)
            clip_end = round(clip_start + clip_dur, 2)

        if render_plan is not None and render_plan.post_render is not None:
            try:
                render_plan.post_render(
                    dest_mp4,
                    dest_jpg if dest_jpg.is_file() else None,
                    clip_id,
                )
            except Exception:
                dest_mp4.unlink(missing_ok=True)
                dest_jpg.unlink(missing_ok=True)
                raise

        clip_entry: dict[str, Any] = {
            "id": clip_id,
            "title": clip.title,
            "category": clip.category,
            "category_label": clip.category_label,
            "reason": clip.reason,
            "start": clip_start,
            "end": clip_end,
            "duration": round(clip_dur, 2),
            "score": round(clip.score, 3),
            "aspect_ratio": aspect_ratio,
            "reframe_mode": reframe_mode,
            "video_path": project.rel(dest_mp4),
            "thumbnail_path": project.rel(dest_jpg) if dest_jpg.is_file() else None,
            "section": clip.section,
            "chapter_ids": list(clip.chapter_ids),
            "lyric_excerpt": clip.lyric_excerpt,
            "hook_text": clip.hook_text,
            "bar_count": clip.bar_count,
            "is_loop": clip.is_loop or clip.category == "seamless_loop",
            "rollout_day": clip.rollout_day,
            "segments": [
                {
                    "start": seg.start,
                    "end": seg.end,
                    "label": seg.label,
                    "chapter_id": seg.chapter_id,
                }
                for seg in clip.segments
            ],
            "created_at": now_iso,
        }
        clip_entry.update(_extract_clip_framing_metadata(render_plan))
        rendered_items.append(clip_entry)

    # Remove stale clip files from prior runs
    for child in out_dir.iterdir():
        if (
            child.is_file()
            and not child.is_symlink()
            and child.name not in keep_names
            and child.suffix.lower() in {".mp4", ".jpg"}
        ):
            child.unlink(missing_ok=True)

    payload: dict[str, Any] = {
        "profile": profile_id,
        "source_kind": source_video.source_kind,
        "source_video_path": source_video.relative_path,
        "source_duration": source_video.duration,
        "aspect_ratio": aspect_ratio,
        "reframe_mode": reframe_mode,
        "generated_at": now_iso,
        "clips": rendered_items,
    }
    batch_framing = _summarize_batch_framing_metadata(rendered_items)
    if batch_metadata_hook is not None:
        batch_framing = _merge_batch_framing_override(
            batch_framing, batch_metadata_hook(rendered_items)
        )
    payload.update(batch_framing)
    atomic_write(shorts_meta_path(project), json.dumps(payload, indent=2))
    return rendered_items


def _short_artifact_names(safe_id: str) -> tuple[str, ...]:
    """Return local/remote filenames owned by one generated short clip."""
    return (
        f"{safe_id}.mp4",
        f"{safe_id}.jpg",
        f".{safe_id}{_PRE_TITLE_CARD_SUFFIX}",
    )


def _has_symlink_ancestor(path: Path, boundary: Path) -> bool:
    """Return True if ``path`` or any ancestor strictly below ``boundary`` is a symlink.

    ``boundary`` itself (the project root) may legitimately be a symlink, e.g. a workspace
    directory mounted via a symlink; containment is enforced separately against its resolved
    path, so only components inside the project fail closed.
    """
    cur = path
    while True:
        if cur == boundary or cur.parent == cur:
            return False
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
        cur = cur.parent


def _unlink_safe_short_artifact(
    path: Path,
    *,
    resolved_root: Path,
    resolved_out_dir: Path,
) -> str | None:
    """Unlink ``path`` if it is a safe regular file inside ``resolved_out_dir``.

    Returns its POSIX path relative to ``resolved_root`` when safe (including when absent
    locally so stateless workers still purge remote storage), or ``None`` if unsafe (symlink,
    directory, or path escape).
    """
    try:
        if path.is_symlink() or path.is_dir():
            return None
        resolved = path.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(resolved_out_dir) or not resolved.is_relative_to(resolved_root):
        return None
    try:
        if path.is_file():
            path.unlink(missing_ok=True)
    except OSError:
        return None
    return resolved.relative_to(resolved_root).as_posix()


def _delete_remote_short_artifacts(project: Project, rel_paths: list[str]) -> None:
    """Best-effort delete of removed short artifacts from remote project storage."""
    if not rel_paths:
        return
    storage = getattr(project, "storage", None)
    if storage is None:
        return
    deduped = list(dict.fromkeys(rel_paths))
    delete_objects = getattr(storage, "delete_objects", None)
    if callable(delete_objects):
        try:
            delete_objects(deduped)
        except Exception:
            logger.warning(
                "Could not delete remote short artifacts %s for project %s",
                deduped,
                project.root.name,
                exc_info=True,
            )
        return
    delete_single = getattr(storage, "delete_object", None) or getattr(storage, "delete_file", None)
    if not callable(delete_single):
        return
    for rel in deduped:
        try:
            delete_single(rel)
        except Exception:
            logger.warning(
                "Could not delete remote short artifact %s for project %s",
                rel,
                project.root.name,
                exc_info=True,
            )


def delete_short_clip(project: Project, short_id: str) -> list[dict[str, Any]]:
    """Delete one generated short clip, its backups, and update ``shorts.json``."""
    safe_id = validate_safe_id(short_id, "short id")
    meta = load_shorts_metadata(project)
    if not meta or not isinstance(meta.get("clips"), list):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Short clip '{safe_id}' not found.",
        )

    remaining: list[dict[str, Any]] = []
    removed: dict[str, Any] | None = None
    for item in meta["clips"]:
        if isinstance(item, dict) and item.get("id") == safe_id:
            removed = item
        elif isinstance(item, dict):
            remaining.append(item)

    if removed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Short clip '{safe_id}' not found.",
        )

    out_dir = shorts_output_dir(project)
    resolved_root = project.root.resolve()
    remote_rel_paths: list[str] = []
    if not _has_symlink_ancestor(out_dir, project.root):
        try:
            resolved_out_dir = out_dir.resolve()
        except OSError:
            resolved_out_dir = None
        if resolved_out_dir is not None and resolved_out_dir.is_relative_to(resolved_root):
            for filename in _short_artifact_names(safe_id):
                rel = _unlink_safe_short_artifact(
                    out_dir / filename,
                    resolved_root=resolved_root,
                    resolved_out_dir=resolved_out_dir,
                )
                if rel is not None:
                    remote_rel_paths.append(rel)

    meta["clips"] = remaining
    had_clip_framing = any(
        any(k in c for k in _CLIP_FRAMING_META_KEYS) for c in (removed, *remaining)
    )
    if not remaining:
        for key in _BATCH_FRAMING_META_KEYS:
            meta.pop(key, None)
    elif had_clip_framing:
        raw_targets = meta.get("safe_zone_targets")
        targets = raw_targets if isinstance(raw_targets, list) else None
        refreshed = _summarize_batch_framing_metadata(remaining, safe_zone_targets=targets)
        for key in _BATCH_FRAMING_META_KEYS:
            meta.pop(key, None)
        meta.update(refreshed)

    atomic_write(shorts_meta_path(project), json.dumps(meta, indent=2))
    _delete_remote_short_artifacts(project, remote_rel_paths)
    return remaining


def clear_all_shorts(project: Project) -> None:
    """Remove all generated short clips, backups, and ``shorts.json`` (local + remote)."""
    meta = load_shorts_metadata(project)
    known_clip_ids: list[str] = []
    if isinstance(meta, dict) and isinstance(meta.get("clips"), list):
        for item in meta["clips"]:
            raw_id = item.get("id") if isinstance(item, dict) else None
            if isinstance(raw_id, str) and raw_id.strip():
                try:
                    known_clip_ids.append(validate_safe_id(raw_id, "short id"))
                except ValueError:
                    continue

    out_dir = shorts_output_dir(project)
    resolved_root = project.root.resolve()
    remote_rel_paths: list[str] = []
    shorts_prefix = f"{SHORTS_OUTPUT_SUBDIR}/"
    skipped_symlink_rels: set[str] = set()
    out_dir_safe = False
    if not _has_symlink_ancestor(out_dir, project.root):
        try:
            resolved_out_dir = out_dir.resolve()
        except OSError:
            resolved_out_dir = None
        if resolved_out_dir is not None and resolved_out_dir.is_relative_to(resolved_root):
            out_dir_safe = True
            if out_dir.is_dir():
                for child in out_dir.iterdir():
                    if child.suffix.lower() in {".mp4", ".jpg"}:
                        if child.is_symlink():
                            skipped_symlink_rels.add(f"{shorts_prefix}{child.name}")
                            continue
                        rel = _unlink_safe_short_artifact(
                            child,
                            resolved_root=resolved_root,
                            resolved_out_dir=resolved_out_dir,
                        )
                        if rel is not None:
                            remote_rel_paths.append(rel)
            for clip_id in known_clip_ids:
                for filename in _short_artifact_names(clip_id):
                    rel = _unlink_safe_short_artifact(
                        out_dir / filename,
                        resolved_root=resolved_root,
                        resolved_out_dir=resolved_out_dir,
                    )
                    if rel is not None:
                        remote_rel_paths.append(rel)

    storage = getattr(project, "storage", None)
    list_remote = getattr(storage, "list_relative_paths", None)
    if out_dir_safe and callable(list_remote):
        try:
            for raw_rel in list_remote(SHORTS_OUTPUT_SUBDIR):
                rel_str = str(raw_rel).strip()
                if (
                    not rel_str.startswith(shorts_prefix)
                    or "\\" in rel_str
                    or "\x00" in rel_str
                    or rel_str in skipped_symlink_rels
                ):
                    continue
                rel_tail = rel_str[len(shorts_prefix) :]
                if (
                    not rel_tail
                    or "/" in rel_tail
                    or rel_tail in (".", "..")
                    or Path(rel_tail).suffix.lower() not in {".mp4", ".jpg"}
                ):
                    continue
                remote_rel_paths.append(rel_str)
        except Exception:
            logger.warning(
                "Could not list remote short artifacts for project %s",
                project.root.name,
                exc_info=True,
            )

    meta_path = shorts_meta_path(project)
    if not meta_path.is_symlink() and not meta_path.is_dir():
        try:
            resolved_meta = meta_path.resolve()
        except OSError:
            resolved_meta = None
        if resolved_meta is not None and resolved_meta.is_relative_to(resolved_root):
            meta_path.unlink(missing_ok=True)
            remote_rel_paths.append(SHORTS_META_FILENAME)

    _delete_remote_short_artifacts(project, remote_rel_paths)
