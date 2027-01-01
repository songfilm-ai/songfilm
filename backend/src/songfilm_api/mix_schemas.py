# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Pydantic request and response schemas for the WeaveShift Audio Mix Studio API."""

from __future__ import annotations

import math
from typing import Any, Literal

from mvdirector.models import VideoStyle
from pydantic import BaseModel, Field, field_validator

from songfilm_api.mix_profiles import BUILTIN_PROFILE_NAMES
from songfilm_api.schemas import (
    MAX_DIRECTOR_GUIDANCE_CHARS,
    MixConfigUpdate,
    StrictSchema,
    _reject_title_control_chars,
)

MixJobKind = Literal[
    "plan_two_track",
    "execute_two_track",
    "preview_two_track",
    "plan_setlist",
    "execute_setlist",
    "preview_setlist",
]

MixJobStatus = Literal[
    "queued",
    "analyzing",
    "scoring",
    "rendering",
    "done",
    "failed",
]

TwoTrackMode = Literal[
    "all",
    "vocal_safe",
    "beat_aligned",
    "quick_cut",
    "smooth",
    "profile",
    "vocal_ducked",
    "long_blend",
]

SetlistMode = Literal[
    "recommended",
    "vocal_safe",
    "beat_aligned",
    "quick_cut",
    "smooth",
    "profile",
    "vocal_ducked",
    "long_blend",
    "natural",
]

VocalMethod = Literal["auto", "heuristic", "none", "demucs"]
OutputFormat = Literal["wav", "mp3"]


class MixCapabilities(BaseModel):
    demucs_allowed: bool
    demucs_installed: bool
    demucs_available: bool
    max_upload_mb: int
    max_track_duration_sec: int
    max_setlist_total_duration_sec: int
    builtin_profiles: list[str]


class ProfileTomlRequest(StrictSchema):
    toml: str = Field(min_length=1, max_length=65536)


class MixTrackInfo(BaseModel):
    id: str
    filename: str
    samplerate: int
    channels: int
    subtype: str
    format: str
    duration_sec: float
    lossless: bool


class ValidateTrackSetRequest(StrictSchema):
    track_ids: list[str] = Field(min_length=1, max_length=200)


class TrackMismatch(BaseModel):
    field: str
    first_track_id: str
    first_value: Any
    track_id: str
    value: Any


class ValidateTrackSetResponse(BaseModel):
    compatible: bool
    mismatches: list[TrackMismatch]


class _ProfileSelectionMixin(StrictSchema):
    profile_name: str = "edm"
    profile_toml: str | None = Field(default=None, max_length=65536)

    @field_validator("profile_name")
    @classmethod
    def _check_profile_name(cls, value: str) -> str:
        if value not in BUILTIN_PROFILE_NAMES:
            raise ValueError(f"profile_name must be one of {list(BUILTIN_PROFILE_NAMES)}")
        return value


class PlanTwoTrackRequest(_ProfileSelectionMixin):
    track_a_id: str = Field(min_length=1, max_length=64)
    track_b_id: str = Field(min_length=1, max_length=64)
    mode: TwoTrackMode = "all"
    vocal_method: VocalMethod = "heuristic"


class ExecuteTwoTrackRequest(StrictSchema):
    candidate_name: str = Field(min_length=1, max_length=200)
    output_format: OutputFormat = "wav"


class PreviewTwoTrackRequest(StrictSchema):
    candidate_name: str = Field(min_length=1, max_length=200)


ALLOWED_TRANSITION_OVERRIDE_KEYS = frozenset(
    {
        "index",
        "from",
        "to",
        "name",
        "mode",
        "candidate",
        "transition_mode",
        "pause_sec",
        "a_fade_start_sec",
        "a_cut_sec",
        "b_cue_sec",
        "overlap_sec",
        "b_gain_db",
        "trim_a_tail_sec",
        "soft_duck_db",
        "soft_duck_target",
        "takeover_overlap_sec",
        "b_fade_in_sec",
        "b_entry_gain_db",
    }
)


class PlanSetlistRequest(_ProfileSelectionMixin):
    track_ids: list[str] = Field(min_length=2, max_length=200)
    titles: list[str] | None = Field(default=None, max_length=200)
    transition_mode: SetlistMode = "profile"
    vocal_method: VocalMethod = "heuristic"
    transition_overrides: list[dict[str, Any]] | None = Field(default=None, max_length=200)

    @field_validator("titles")
    @classmethod
    def _check_title_lengths(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and any(len(t) > 200 for t in value):
            raise ValueError("Each title must be at most 200 characters")
        return value

    @field_validator("transition_overrides")
    @classmethod
    def _check_transition_overrides(
        cls, value: list[dict[str, Any]] | None
    ) -> list[dict[str, Any]] | None:
        if value is None:
            return None
        for idx, item in enumerate(value):
            unknown = set(item.keys()) - ALLOWED_TRANSITION_OVERRIDE_KEYS
            if unknown:
                raise ValueError(
                    f"transition_overrides[{idx}] contains unsupported keys: "
                    f"{', '.join(sorted(unknown))}"
                )
            for key, field_val in item.items():
                if field_val is not None and not isinstance(field_val, (str, int, float, bool)):
                    raise ValueError(f"transition_overrides[{idx}].{key} must be a scalar value")
                if isinstance(field_val, float) and not math.isfinite(field_val):
                    raise ValueError(f"transition_overrides[{idx}].{key} must be a finite number")
                if isinstance(field_val, str) and len(field_val) > 200:
                    raise ValueError(
                        f"transition_overrides[{idx}].{key} must be at most 200 characters"
                    )
        return value


class ExecuteSetlistRequest(StrictSchema):
    make_snippets: bool = True
    output_format: OutputFormat = "wav"


class MixJobOut(BaseModel):
    id: str
    kind: MixJobKind
    status: MixJobStatus
    profile_name: str | None = None
    plan_job_id: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: str
    updated_at: str


class GenerateCuesRequest(StrictSchema):
    candidate_name: str | None = Field(default=None, max_length=200)


class VideoCueRow(BaseModel):
    title: str
    bpm_detected: float | None = None
    duration_sec: float
    final_start_sec: float | None = None
    transition_out_sec: float | None = None
    first_lift_sec: float | None = None
    first_lift_final_sec: float | None = None
    main_peak_sec: float | None = None
    main_peak_final_sec: float | None = None
    second_peak_sec: float | None = None
    second_peak_final_sec: float | None = None
    breakdown_sec: float | None = None
    breakdown_final_sec: float | None = None
    confidence: str
    notes: str = ""


class VideoCueSheetResponse(BaseModel):
    plan_job_id: str
    cues: list[VideoCueRow]
    csv_file_id: str


class SendMixToVideoRequest(StrictSchema):
    target_project_id: str | None = Field(default=None, max_length=64)
    title: str = Field(default="", max_length=120)
    music_style: str = Field(default="", max_length=2000)
    director_guidance: str = Field(default="", max_length=MAX_DIRECTOR_GUIDANCE_CHARS)
    demo_mode: bool = True
    video_style: VideoStyle = VideoStyle.VISUAL
    include_timeline_in_guidance: bool = True
    mix_config: MixConfigUpdate | None = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        return _reject_title_control_chars(value)
