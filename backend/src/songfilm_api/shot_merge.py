# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Compat wrapper for mvdirector shot delete/merge with fallback for older mvdirector builds."""

from __future__ import annotations

import importlib
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from mvdirector.config import ProjectConfig
from mvdirector.models import (
    ContinuityMode,
    Manifest,
    ProjectMode,
    Review,
    ReviewDecision,
    TimeSpan,
    utc_now,
    validate_safe_id,
)
from pydantic import ValidationError

MergeDirection = Literal["prev", "next"]

DEFAULT_MIN_MERGED_SHOT_SECONDS = 0.5
DEFAULT_MAX_MERGED_SHOT_SECONDS = 12.0
_BOUNDARY_EPSILON_SECONDS = 1e-3
_DURATION_EPSILON_SECONDS = 1e-6


class ShotMergeCompatError(ValueError):
    """Raised when a shot delete/merge violates timeline or boundary invariants."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ShotMergeCompatResult:
    """Normalized summary returned by shot delete/merge across mvdirector versions."""

    deleted_shot_id: str
    merged_into_shot_id: str
    merge_into: MergeDirection
    new_start: float
    new_end: float
    new_duration: float
    remaining_shot_count: int
    video_invalidated_shot_id: str


def _load_mvd_shot_edit() -> Any | None:
    try:
        return importlib.import_module("mvdirector.shot_edit")
    except ImportError:
        return None


def resolve_max_merged_shot_seconds(
    config: ProjectConfig | None = None,
    *,
    max_shot_seconds: float | None = None,
) -> float:
    """Resolve the upper duration guard for merged shots (delegating to mvdirector when present)."""
    mvd_mod = _load_mvd_shot_edit()
    mvd_resolve_max = getattr(mvd_mod, "resolve_max_merged_shot_seconds", None)
    mvd_err_cls = getattr(mvd_mod, "ShotMergeError", None)
    if callable(mvd_resolve_max):
        try:
            return float(mvd_resolve_max(config, max_shot_seconds=max_shot_seconds))
        except Exception as exc:
            if isinstance(mvd_err_cls, type) and isinstance(exc, mvd_err_cls):
                raise ShotMergeCompatError(
                    str(exc), status=int(getattr(exc, "status", 400))
                ) from exc
            raise

    if max_shot_seconds is not None:
        if (
            isinstance(max_shot_seconds, bool)
            or not isinstance(max_shot_seconds, (int, float))
            or not math.isfinite(max_shot_seconds)
            or max_shot_seconds <= 0.0
        ):
            raise ShotMergeCompatError("max_shot_seconds must be a positive finite number.")
        return float(max_shot_seconds)

    cap = DEFAULT_MAX_MERGED_SHOT_SECONDS
    if config is not None:
        video_max = getattr(getattr(config, "video", None), "max_clip_seconds", None)
        if (
            not isinstance(video_max, bool)
            and isinstance(video_max, (int, float))
            and math.isfinite(video_max)
            and video_max > 0.0
        ):
            cap = max(cap, float(video_max))
        if getattr(config, "mode", None) is ProjectMode.MIX:
            mix_max = getattr(getattr(config, "mix", None), "clip_seconds", None)
            if (
                not isinstance(mix_max, bool)
                and isinstance(mix_max, (int, float))
                and math.isfinite(mix_max)
                and mix_max > 0.0
            ):
                cap = max(cap, float(mix_max))
    return cap


def _merge_mute_spans(
    first: Sequence[TimeSpan],
    second: Sequence[TimeSpan],
    start: float,
    end: float,
) -> list[TimeSpan]:
    clipped: list[tuple[float, float]] = []
    for span in (*first, *second):
        cs = max(start, float(span.start))
        ce = min(end, float(span.end))
        if math.isfinite(cs) and math.isfinite(ce) and ce > cs:
            clipped.append((round(cs, 4), round(ce, 4)))
    if not clipped:
        return []
    clipped.sort()
    merged: list[tuple[float, float]] = [clipped[0]]
    for cs, ce in clipped[1:]:
        prev_s, prev_e = merged[-1]
        if cs <= prev_e + _DURATION_EPSILON_SECONDS:
            merged[-1] = (prev_s, max(prev_e, ce))
        else:
            merged.append((cs, ce))
    return [TimeSpan(start=s, end=e) for s, e in merged]


def _fold_lyrics(first: str, second: str) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    for raw in (first, second):
        cleaned = " ".join(str(raw or "").split())
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            parts.append(cleaned)
    return " / ".join(parts)


def merge_or_delete_shot_in_manifest_compat(
    manifest: Manifest,
    shot_id: str,
    *,
    merge_into: MergeDirection | None = None,
    min_shot_seconds: float = DEFAULT_MIN_MERGED_SHOT_SECONDS,
    max_shot_seconds: float = DEFAULT_MAX_MERGED_SHOT_SECONDS,
    video_attempt_budget: int | Callable[[float], int] = 0,
) -> tuple[Manifest, ShotMergeCompatResult]:
    """Delete ``shot_id`` and fold its span into a neighbor via mvdirector or compat fallback."""
    mvd_mod = _load_mvd_shot_edit()
    mvd_merge_shot = getattr(mvd_mod, "merge_or_delete_shot_in_manifest", None)
    mvd_err_cls = getattr(mvd_mod, "ShotMergeError", None)

    if callable(mvd_merge_shot):
        try:
            updated, res = mvd_merge_shot(
                manifest,
                shot_id,
                merge_into=merge_into,
                min_shot_seconds=min_shot_seconds,
                max_shot_seconds=max_shot_seconds,
                video_attempt_budget=video_attempt_budget,
            )
        except Exception as exc:
            if isinstance(mvd_err_cls, type) and isinstance(exc, mvd_err_cls):
                raise ShotMergeCompatError(
                    str(exc), status=int(getattr(exc, "status", 400))
                ) from exc
            raise
        return (
            updated,
            ShotMergeCompatResult(
                deleted_shot_id=res.deleted_shot_id,
                merged_into_shot_id=res.merged_into_shot_id,
                merge_into=res.merge_into,
                new_start=res.new_start,
                new_end=res.new_end,
                new_duration=res.new_duration,
                remaining_shot_count=res.remaining_shot_count,
                video_invalidated_shot_id=res.video_invalidated_shot_id,
            ),
        )

    # Fallback implementation when running against mvdirector < shot_edit release.
    if not isinstance(shot_id, str) or not shot_id.strip():
        raise ShotMergeCompatError("shot_id must be a non-empty string.", status=400)
    try:
        clean_shot_id = validate_safe_id(shot_id, "shot_id")
    except ValueError as exc:
        raise ShotMergeCompatError(str(exc), status=400) from exc

    for label, val in (
        ("min_shot_seconds", min_shot_seconds),
        ("max_shot_seconds", max_shot_seconds),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ShotMergeCompatError(f"{label} must be a finite number.", status=400)
    min_dur = float(min_shot_seconds)
    max_dur = float(max_shot_seconds)
    if min_dur <= 0.0 or max_dur < min_dur:
        raise ShotMergeCompatError("Invalid merged shot duration bounds.", status=400)

    if not manifest.shots:
        raise ShotMergeCompatError("Manifest contains no shots.", status=400)
    pos = next((idx for idx, s in enumerate(manifest.shots) if s.id == clean_shot_id), None)
    if pos is None:
        raise ShotMergeCompatError(f"Unknown shot id '{clean_shot_id}'.", status=404)
    if len(manifest.shots) <= 1:
        raise ShotMergeCompatError(
            "Cannot delete the only remaining shot in the project.", status=400
        )

    if merge_into is None:
        direction: MergeDirection = "prev" if pos > 0 else "next"
    elif merge_into in ("prev", "next"):
        direction = merge_into
    else:
        raise ShotMergeCompatError(
            f"Invalid merge_into {merge_into!r}; expected 'prev' or 'next'.",
            status=400,
        )
    if direction == "prev" and pos == 0:
        raise ShotMergeCompatError(
            "Cannot merge the first shot into a preceding shot; choose 'next' instead.",
            status=400,
        )
    if direction == "next" and pos == len(manifest.shots) - 1:
        raise ShotMergeCompatError(
            "Cannot merge the last shot into a following shot; choose 'prev' instead.",
            status=400,
        )

    neighbor_idx = pos - 1 if direction == "prev" else pos + 1
    orig_target = manifest.shots[pos]
    orig_neighbor = manifest.shots[neighbor_idx]
    new_start = float(orig_neighbor.start if direction == "prev" else orig_target.start)
    new_end = float(orig_target.end if direction == "prev" else orig_neighbor.end)
    if (
        not (math.isfinite(new_start) and math.isfinite(new_end))
        or new_start < 0.0
        or new_end <= new_start
    ):
        raise ShotMergeCompatError(
            f"Merged time span [{new_start:.4f}s, {new_end:.4f}s] is invalid.",
            status=400,
        )

    left_bound_idx = neighbor_idx - 1 if direction == "prev" else pos - 1
    right_bound_idx = pos + 1 if direction == "prev" else neighbor_idx + 1
    if (
        left_bound_idx >= 0
        and new_start < manifest.shots[left_bound_idx].end - _BOUNDARY_EPSILON_SECONDS
    ):
        raise ShotMergeCompatError(
            f"Merged shot '{orig_neighbor.id}' would overlap preceding shot "
            f"'{manifest.shots[left_bound_idx].id}'.",
            status=400,
        )
    if (
        right_bound_idx < len(manifest.shots)
        and new_end > manifest.shots[right_bound_idx].start + _BOUNDARY_EPSILON_SECONDS
    ):
        raise ShotMergeCompatError(
            f"Merged shot '{orig_neighbor.id}' would overlap following shot "
            f"'{manifest.shots[right_bound_idx].id}'.",
            status=400,
        )

    r_start = round(new_start, 4)
    r_end = round(new_end, 4)
    new_duration = round(r_end - r_start, 4)
    if new_duration < min_dur - _DURATION_EPSILON_SECONDS:
        raise ShotMergeCompatError(
            f"Merged shot '{orig_neighbor.id}' duration ({new_duration:.2f}s) is below the "
            f"minimum allowed shot duration ({min_dur:.2f}s).",
            status=400,
        )
    if new_duration > max_dur + _DURATION_EPSILON_SECONDS:
        raise ShotMergeCompatError(
            f"Merged shot '{orig_neighbor.id}' would be {new_duration:.2f}s long, exceeding "
            f"the maximum allowed shot duration ({max_dur:.1f}s).",
            status=400,
        )

    raw_budget = (
        video_attempt_budget(r_start) if callable(video_attempt_budget) else video_attempt_budget
    )
    if isinstance(raw_budget, bool) or not isinstance(raw_budget, int) or raw_budget < 0:
        raise ShotMergeCompatError(
            "video_attempt_budget must be a non-negative integer.", status=400
        )

    updated = manifest.model_copy(deep=True)
    target = updated.shots[pos]
    neighbor = updated.shots[neighbor_idx]
    fps = max(1, int(updated.fps))

    neighbor.start = r_start
    neighbor.end = r_end
    neighbor.num_frames = max(1, round((r_end - r_start) * fps))
    neighbor.audio_slice.start = r_start
    neighbor.audio_slice.end = r_end
    neighbor.audio_slice.head_handle = 0.0
    neighbor.audio_slice.mute_spans = _merge_mute_spans(
        neighbor.audio_slice.mute_spans, target.audio_slice.mute_spans, r_start, r_end
    )

    if direction == "prev":
        neighbor.lyrics = _fold_lyrics(neighbor.lyrics, target.lyrics)
        neighbor.end_frame_path = None
        neighbor.requires_first_last_frame = False
        if hasattr(neighbor, "flf2v_static_pin"):
            neighbor.flf2v_static_pin = False
        if (
            getattr(neighbor, "tail_cutaway_at_seconds", None) is not None
            and float(neighbor.tail_cutaway_at_seconds) >= new_duration  # type: ignore[arg-type]
        ):
            neighbor.tail_cutaway_at_seconds = None
            neighbor.tail_cutaway_source_shot_id = None
    else:
        neighbor.lyrics = _fold_lyrics(target.lyrics, neighbor.lyrics)
        if hasattr(neighbor, "tail_cutaway_at_seconds"):
            neighbor.tail_cutaway_at_seconds = None
        if hasattr(neighbor, "tail_cutaway_source_shot_id"):
            neighbor.tail_cutaway_source_shot_id = None
        if neighbor.continuity in (ContinuityMode.CONTINUE, ContinuityMode.REFRAME):
            neighbor.continuity = ContinuityMode.CUT

    neighbor.coverage_cut_times = []
    neighbor.internal_cuts = []
    neighbor.video.reset(raw_budget, supersede=True, reviewer_reset=True)
    if neighbor.review.decision is ReviewDecision.APPROVED:
        neighbor.review = Review(
            required=neighbor.review.required,
            reasons=list(neighbor.review.reasons),
        )

    del updated.shots[pos]
    for idx, shot in enumerate(updated.shots):
        shot.index = idx

    if direction == "prev" and pos < len(updated.shots):
        following = updated.shots[pos]
        if following.continuity in (ContinuityMode.CONTINUE, ContinuityMode.REFRAME):
            following.continuity = ContinuityMode.CUT
    if pos == 0 and updated.shots:
        updated.shots[0].continuity = ContinuityMode.CUT
        updated.shots[0].transition_in = None

    for shot in updated.shots:
        if getattr(shot, "tail_cutaway_source_shot_id", None) == clean_shot_id:
            shot.tail_cutaway_source_shot_id = None
    for chapter in updated.chapters:
        if clean_shot_id in chapter.shot_ids:
            chapter.shot_ids = [sid for sid in chapter.shot_ids if sid != clean_shot_id]
    for grid in updated.draft_grids:
        if clean_shot_id in grid.shot_ids:
            grid.shot_ids = [sid for sid in grid.shot_ids if sid != clean_shot_id]
        grid.panel_paths.pop(clean_shot_id, None)

    updated.updated_at = utc_now()
    try:
        validated = Manifest.model_validate(updated.model_dump(mode="json"))
    except ValidationError as exc:
        raise ShotMergeCompatError(f"Merged manifest failed validation: {exc}", status=400) from exc

    return (
        validated,
        ShotMergeCompatResult(
            deleted_shot_id=clean_shot_id,
            merged_into_shot_id=neighbor.id,
            merge_into=direction,
            new_start=r_start,
            new_end=r_end,
            new_duration=new_duration,
            remaining_shot_count=len(validated.shots),
            video_invalidated_shot_id=neighbor.id,
        ),
    )
