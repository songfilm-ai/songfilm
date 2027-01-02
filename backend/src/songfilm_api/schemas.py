# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Pydantic request and response schemas for the SongFilm API."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from mvdirector import models as _mvd_models
from mvdirector.config import (
    MixConfig,
    PlanningConfig,
    PolicyConfig,
    ProfileEntryConfig,
    ProfileEscalationRule,
    RoutingConfig,
)
from mvdirector.models import (
    Analysis,
    ContinuityMode,
    FaceVisibilityMode,
    Framing,
    IdentityAnchorMode,
    ImageRole,
    LightingPolarity,
    Manifest,
    MouthStateMode,
    PaletteMode,
    PlateAngle,
    ProjectMode,
    PropDesign,
    SetDesign,
    ShotType,
    StemRole,
    TrackProfile,
    VideoRole,
    VideoStyle,
    WardrobeState,
    accept_do_not_show_alias,
    normalize_exclusions,
    validate_anchor_asset_id,
    validate_prompt_cue,
    validate_safe_id,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    StrictBool,
    StringConstraints,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

# Generous caps: LLM prompts and art bibles can be long, but payloads must stay bounded.
MAX_PROMPT_CHARS = 10_000
MAX_DIRECTOR_GUIDANCE_CHARS = 50_000
MAX_TRACKLIST_CHARS = 2_000_000
DEFAULT_MAX_SIMULTANEOUS_MEMBERS: int = int(
    getattr(_mvd_models, "DEFAULT_MAX_SIMULTANEOUS_MEMBERS", 5)
)
MAX_SIMULTANEOUS_MEMBERS: int = int(getattr(_mvd_models, "MAX_SIMULTANEOUS_MEMBERS", 7))
MAX_ROSTER_MEMBERS = 16
MAX_LIST_ITEMS = 50

ProjectStage = Literal[
    "inputs",
    "prompts_review",
    "stills_review",
    "video_prompts_review",
    "videos_review",
    "assembled",
]


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _accept_optional_do_not_show_alias(data: Any) -> Any:
    """Fold ``do_not_show`` into ``exclusions`` while preserving ``None`` when omitted/null."""
    if not isinstance(data, dict) or "do_not_show" not in data:
        return data
    if data["do_not_show"] is None:
        updated = dict(data)
        updated.pop("do_not_show")
        return updated
    return accept_do_not_show_alias(data)


# Unicode bidirectional embedding/override/isolate controls (Trojan-Source style spoofing).
_BIDI_CONTROL_CHARS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def sanitize_single_line_text(raw: str | None, *, max_chars: int | None = None) -> str | None:
    """Strip NUL/C0/C1/newline/bidi controls, collapse whitespace, and optionally cap length."""
    if raw is None:
        return None
    normalized = (
        raw.replace("\r", " ")
        .replace("\n", " ")
        .replace("\t", " ")
        .replace("\x85", " ")
        .replace("\u2028", " ")
        .replace("\u2029", " ")
    )
    cleaned_chars = [
        ch
        for ch in normalized
        if not (ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F or ch in _BIDI_CONTROL_CHARS)
    ]
    collapsed = " ".join("".join(cleaned_chars).split())
    if not collapsed:
        return None
    if max_chars is not None and len(collapsed) > max_chars:
        collapsed = collapsed[:max_chars].rstrip()
    return collapsed or None


def validate_recolor_hex(value: str | None) -> str | None:
    """Validate an optional ``#RRGGBB`` tint color; blank strings become ``None``."""
    if value is None:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Invalid recolor hex: must not contain control characters.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if (
        len(cleaned) != 7
        or not cleaned.startswith("#")
        or any(ch not in "0123456789abcdefABCDEF" for ch in cleaned[1:])
    ):
        raise ValueError(f"Invalid recolor hex {value!r}: expected '#RRGGBB' (6 hex digits).")
    return cleaned


def validate_exclusions_list(value: Any) -> list[str]:
    cleaned = normalize_exclusions(value)
    if len(cleaned) > MAX_LIST_ITEMS:
        raise ValueError(f"At most {MAX_LIST_ITEMS} exclusion items are allowed.")
    for item in cleaned:
        if "\x00" in item:
            raise ValueError("Exclusion items must not contain NUL bytes.")
        if len(item) > 200:
            raise ValueError("Each exclusion item must be at most 200 characters.")
    return cleaned


# --- Projects -----------------------------------------------------------------


def _reject_title_control_chars(value: str) -> str:
    # Titles flow into project.yaml, render filenames, and every project list in the UI;
    # NUL, C0/C1 control characters (including YAML NEL \x85), Unicode line/paragraph
    # separators, and bidi overrides only enable spoofed or broken titles.
    if any(
        ord(ch) < 32
        or 0x7F <= ord(ch) <= 0x9F
        or ch in ("\u2028", "\u2029")
        or ch in _BIDI_CONTROL_CHARS
        for ch in value
    ):
        raise ValueError("Project title must not contain control or bidi override characters.")
    return value


class CreateProjectRequest(StrictSchema):
    title: str = Field(min_length=1, max_length=120)
    mode: ProjectMode = ProjectMode.STANDARD
    music_style: str = Field(default="", max_length=2000)
    director_guidance: str = Field(default="", max_length=MAX_DIRECTOR_GUIDANCE_CHARS)
    exclusions: list[str] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)
    demo_mode: bool = True
    video_style: VideoStyle = VideoStyle.LIPSYNC
    is_realistic_style: bool | None = Field(
        default=None,
        description=(
            "Optional typed visual-style realism flag (True for live-action/photorealistic, "
            "False for stylized/animated/CG/illustrated mediums). When omitted, SongFilm "
            "classifies non-empty pre-plan style inputs via LLM when configured or falls back "
            "to mvdirector's realism helper."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _accept_alias(cls, data: Any) -> Any:
        return accept_do_not_show_alias(data)

    @field_validator("exclusions", mode="before")
    @classmethod
    def _clean_exclusions(cls, value: Any) -> list[str]:
        return validate_exclusions_list(value)

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        return _reject_title_control_chars(value)


class RenameProjectRequest(StrictSchema):
    title: str = Field(min_length=1, max_length=120)

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        return _reject_title_control_chars(value)


MixVisualSource = Literal["clips", "stills"]
MixVisualPacing = Literal["visual_acts", "living_scene", "unified_pool", "per_track"]
MixLoopBlend = Literal["xfade", "smoothstep"]
MixHudPosition = Literal["bottom_left", "bottom_right", "top_left", "top_right"]


def _reject_bool_for_number(value: Any, info: ValidationInfo) -> Any:
    """Reject Python/JSON booleans for numeric fields instead of coercing True/False to 1/0."""
    if isinstance(value, bool):
        raise ValueError(f"{info.field_name} must be a number, not a boolean.")
    return value


class MixHudConfigUpdate(StrictSchema):
    enabled: bool | None = None
    show_title: bool | None = None
    watermark: str | None = Field(default=None, max_length=200)
    show_spectrum: bool | None = None
    position: MixHudPosition | None = None


class MixConfigUpdate(StrictSchema):
    default_segment_seconds: float | None = Field(
        default=None, ge=30.0, le=1800.0, allow_inf_nan=False
    )
    visual_source: MixVisualSource | None = None
    visual_pacing: MixVisualPacing | None = None
    clips_per_segment: int | None = Field(default=None, ge=1, le=6)
    clip_seconds: float | None = Field(default=None, ge=4.0, le=8.0, allow_inf_nan=False)
    xfade_seconds: float | None = Field(default=None, ge=0.25, le=3.0, allow_inf_nan=False)
    loop_blend: MixLoopBlend | None = None
    chapter_fade_seconds: float | None = Field(default=None, ge=0.0, le=5.0, allow_inf_nan=False)
    beat_pulse: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    chapters_sidecar: bool | None = None
    hud: MixHudConfigUpdate | None = None

    @field_validator(
        "default_segment_seconds",
        "clips_per_segment",
        "clip_seconds",
        "xfade_seconds",
        "chapter_fade_seconds",
        "beat_pulse",
        mode="before",
    )
    @classmethod
    def _no_bool_numbers(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)


class UpdateProjectModeRequest(StrictSchema):
    demo_mode: bool
    mode: ProjectMode | None = None
    auto_tune: bool | None = None
    comfy_url: str | None = Field(default=None, max_length=500)
    llm_provider: str | None = Field(default=None, max_length=64)

    @field_validator("llm_provider", mode="after")
    @classmethod
    def _validate_llm_provider(cls, value: str | None) -> str | None:
        return _validate_registered_llm_provider(value, allow_empty=False)

    llm_model: str | None = Field(default=None, max_length=200)
    llm_base_url: str | None = Field(default=None, max_length=500)
    llm_enabled: bool | None = None
    llm_stream: bool | None = None
    llm_max_tokens: int | None = Field(default=None, ge=256, le=200000)
    auto_optimize: bool = True
    lipsync_backend: Literal["mediapipe", "stable_syncnet"] | None = None
    mix_config: MixConfigUpdate | None = None


class AudioPolishRequest(StrictSchema):
    preset: Literal["streaming", "punchy", "warm"] = "streaming"


class UpdateStyleReferenceRequest(StrictSchema):
    description: str = Field(default="", max_length=2000)


class SectionMarkerItem(StrictSchema):
    """User-defined section boundary ({label, start, end} in seconds)."""

    label: str = Field(min_length=1, max_length=120)
    start: float = Field(ge=0.0, le=86400.0, allow_inf_nan=False)
    end: float = Field(gt=0.0, le=86400.0, allow_inf_nan=False)

    @field_validator("label")
    @classmethod
    def _clean_label(cls, value: str) -> str:
        stripped = "".join(ch for ch in value if ch not in "\u200e\u200f\u061c")
        cleaned = sanitize_single_line_text(stripped, max_chars=120)
        if not cleaned:
            raise ValueError("Section marker label must not be blank.")
        return cleaned

    @field_validator("start", "end", mode="before")
    @classmethod
    def _reject_bool_time(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Section marker timestamps must be numbers, not booleans.")
        return value

    @model_validator(mode="after")
    def _check_bounds(self) -> SectionMarkerItem:
        if self.end <= self.start:
            raise ValueError(
                f"Section marker {self.label!r} must have end ({self.end}) > start ({self.start})."
            )
        return self


class UpdateSectionMarkersRequest(StrictSchema):
    section_markers: list[SectionMarkerItem] = Field(default_factory=list, max_length=64)


class UpdateTextInputsRequest(StrictSchema):
    lyrics: str = Field(default="", max_length=50000)
    music_style: str = Field(default="", max_length=2000)
    director_guidance: str = Field(default="", max_length=MAX_DIRECTOR_GUIDANCE_CHARS)
    exclusions: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    tracklist_text: str | None = Field(default=None, max_length=MAX_TRACKLIST_CHARS)
    tracklist_format: Literal["txt", "json", "yaml", "cue"] | None = None
    mode: ProjectMode | None = None
    auto_tune: bool | None = None
    mix_config: MixConfigUpdate | None = None
    video_style: VideoStyle | None = None
    vocals: Literal["auto", "solo", "multi"] | None = None
    max_lipsync_share: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    max_broll_share: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    is_realistic_style: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_alias(cls, data: Any) -> Any:
        return _accept_optional_do_not_show_alias(data)

    @field_validator("exclusions", mode="before")
    @classmethod
    def _clean_exclusions(cls, value: Any) -> list[str] | None:
        return None if value is None else validate_exclusions_list(value)

    @field_validator("max_lipsync_share", "max_broll_share", mode="before")
    @classmethod
    def _no_bool_numbers(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)


class PatchInputsRequest(StrictSchema):
    lyrics: str | None = Field(default=None, max_length=50000)
    music_style: str | None = Field(default=None, max_length=2000)
    director_guidance: str | None = Field(default=None, max_length=MAX_DIRECTOR_GUIDANCE_CHARS)
    exclusions: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    tracklist_text: str | None = Field(default=None, max_length=MAX_TRACKLIST_CHARS)
    tracklist_format: Literal["txt", "json", "yaml", "cue"] | None = None
    mode: ProjectMode | None = None
    auto_tune: bool | None = None
    mix_config: MixConfigUpdate | None = None
    video_style: VideoStyle | None = None
    vocals: Literal["auto", "solo", "multi"] | None = None
    max_lipsync_share: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    max_broll_share: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    is_realistic_style: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_alias(cls, data: Any) -> Any:
        return _accept_optional_do_not_show_alias(data)

    @field_validator("exclusions", mode="before")
    @classmethod
    def _clean_exclusions(cls, value: Any) -> list[str] | None:
        return None if value is None else validate_exclusions_list(value)

    @field_validator("max_lipsync_share", "max_broll_share", mode="before")
    @classmethod
    def _no_bool_numbers(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)


class PrepareProjectRequest(StrictSchema):
    overwrite: bool = True
    separate_drums: bool = False


class TuneProjectRequest(StrictSchema):
    apply: bool = False
    force: bool = False


class BriefRequest(StrictSchema):
    idea: str = Field(min_length=3, max_length=4000)
    vibe: str | None = Field(default=None, max_length=500)
    duration: int | None = Field(default=30, ge=10, le=600)
    exclusions: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)

    @model_validator(mode="before")
    @classmethod
    def _accept_alias(cls, data: Any) -> Any:
        return _accept_optional_do_not_show_alias(data)

    @field_validator("exclusions", mode="before")
    @classmethod
    def _clean_exclusions(cls, value: Any) -> list[str] | None:
        return None if value is None else validate_exclusions_list(value)


PlanPhase = Literal["full", "treatment", "shots"]


class PlanProjectRequest(StrictSchema):
    force: bool = False
    phase: PlanPhase = "full"
    mode: ProjectMode | None = None
    max_lipsync_share: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    max_broll_share: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    apply_tuning: bool = False
    auto_tune: bool | None = None
    video_style: VideoStyle | None = None
    vocals: Literal["auto", "solo", "multi"] | None = None
    phrase_dp_slicing: bool | None = None
    prefer_vocal_onset: bool | None = None
    broll_min_clip_seconds: float | None = Field(default=None, gt=0.0, le=8.0, allow_inf_nan=False)
    audio_listen: Literal["auto", "always", "never"] | None = None
    director_guidance: str | None = Field(default=None, max_length=MAX_DIRECTOR_GUIDANCE_CHARS)
    exclusions: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    async_mode: bool = False
    auto_prepare_cast_after_plan: bool = False

    @model_validator(mode="before")
    @classmethod
    def _accept_alias(cls, data: Any) -> Any:
        return _accept_optional_do_not_show_alias(data)

    @field_validator("director_guidance", mode="before")
    @classmethod
    def _clean_director_guidance(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("director_guidance must be a string.")
        return "".join(ch for ch in value if ch != "\x00" and ch not in _BIDI_CONTROL_CHARS)

    @field_validator("exclusions", mode="before")
    @classmethod
    def _clean_exclusions(cls, value: Any) -> list[str] | None:
        return None if value is None else validate_exclusions_list(value)

    @field_validator(
        "max_lipsync_share", "max_broll_share", "broll_min_clip_seconds", mode="before"
    )
    @classmethod
    def _no_bool_numbers(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)


def _validate_camera_axis(value: str | None, *, kind: str) -> str | None:
    """Reject camera angle/move strings the v2 resolver cannot parse (instead of ignoring them)."""
    if value is None:
        return None
    from mvdirector.planning.resolver import parse_camera_angle_preset, parse_camera_move

    parser = parse_camera_move if kind == "camera_move" else parse_camera_angle_preset
    if parser(value) is None:
        raise ValueError(f"unsupported {kind}: {value!r}")
    return value


class ShotSpecUpdate(StrictSchema):
    """Typed v2.0 ShotSpec edits submitted from Studio UI or API clients."""

    framing: Framing | None = None
    camera_angle: str | None = Field(default=None, max_length=64)
    camera_move: str | None = Field(default=None, max_length=64)
    face_visibility: FaceVisibilityMode | None = None
    mouth_state: MouthStateMode | None = None
    lighting_override: LightingPolarity | None = None
    identity_anchor_mode: IdentityAnchorMode | None = None
    still_scene: str | None = Field(default=None, max_length=480)
    motion_action: str | None = Field(default=None, max_length=360)
    diegetic_text: str | None = Field(default=None, max_length=160)
    atmosphere_cue: str | None = Field(default=None, max_length=240)
    negative_additions: list[str] | None = Field(default=None, max_length=16)

    @field_validator("camera_angle")
    @classmethod
    def _check_camera_angle(cls, value: str | None) -> str | None:
        return _validate_camera_axis(value, kind="camera_angle")

    @field_validator("camera_move")
    @classmethod
    def _check_camera_move(cls, value: str | None) -> str | None:
        return _validate_camera_axis(value, kind="camera_move")


class RawOverrideUpdate(StrictSchema):
    """Explicit raw-prompt escape hatch; Tier 0 Hard Constraints remain enforced."""

    still: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    motion: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    bypass_structured_render: StrictBool = True


class ShotPromptUpdate(StrictSchema):
    id: str = Field(min_length=1, max_length=64)
    type: ShotType | None = None
    framing: Framing | None = None
    setting: str | None = Field(default=None, max_length=200)
    wardrobe: str | None = Field(default=None, max_length=64)
    characters: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    singers: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    props: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    still_prompt: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    motion_prompt: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    camera_angle: str | None = Field(default=None, max_length=120)
    camera_move: str | None = Field(default=None, max_length=64)
    spec: ShotSpecUpdate | None = None
    raw_override: RawOverrideUpdate | None = None
    allow_cuts: bool | None = None
    continuity: ContinuityMode | None = None
    plate_angle: PlateAngle | None = None
    camera_path_zoom: float | None = Field(default=None, gt=1.0, le=3.0, allow_inf_nan=False)
    sfx_gain_db: float | None = Field(default=None, ge=-40.0, le=24.0, allow_inf_nan=False)
    sfx_duck_db: float | None = Field(default=None, ge=-40.0, le=0.0, allow_inf_nan=False)
    lock_mouth: bool | None = None
    image_role: ImageRole | None = None
    video_role: VideoRole | None = None
    palette_mode: PaletteMode | None = None
    anchor_asset_ids: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    requires_audio_input: StrictBool | None = None
    requires_multi_image_ref: StrictBool | None = None
    requires_first_last_frame: StrictBool | None = None
    requires_layout_sketch: StrictBool | None = None
    image_profile_override: str | None = Field(default=None, max_length=64)
    video_profile_override: str | None = Field(default=None, max_length=64)
    post_recolor_hex: str | None = Field(default=None, max_length=16)
    tail_cutaway_at_seconds: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    tail_cutaway_source_shot_id: str | None = Field(default=None, max_length=64)

    @field_validator("tail_cutaway_at_seconds", mode="before")
    @classmethod
    def _no_bool_tail_cutaway(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)

    @field_validator("tail_cutaway_source_shot_id")
    @classmethod
    def _clean_tail_cutaway_source_shot_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("Invalid tail_cutaway_source_shot_id: control characters disallowed.")
        cleaned = value.strip()
        return validate_safe_id(cleaned, "tail_cutaway_source_shot_id") if cleaned else None

    @field_validator("camera_move")
    @classmethod
    def _check_shot_camera_move(cls, value: str | None) -> str | None:
        return _validate_camera_axis(value, kind="camera_move")

    @field_validator("palette_mode", mode="before")
    @classmethod
    def _clean_palette_mode(cls, value: Any) -> Any:
        if isinstance(value, str):
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
                raise ValueError("palette_mode must not contain control characters.")
            cleaned = value.strip().lower()
            return cleaned or None
        return value

    @field_validator("anchor_asset_ids")
    @classmethod
    def _clean_anchor_asset_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
                raise ValueError("Invalid anchor asset id: must not contain control characters.")
            validated = validate_anchor_asset_id(raw.strip(), "anchor asset id")
            if validated not in seen:
                seen.add(validated)
                cleaned.append(validated)
        return cleaned

    @field_validator("image_profile_override", "video_profile_override")
    @classmethod
    def _clean_profile_override(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError(
                f"Invalid {info.field_name or 'profile id'}: must not contain control characters."
            )
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_safe_id(cleaned, info.field_name or "profile id")

    @field_validator("post_recolor_hex")
    @classmethod
    def _clean_post_recolor_hex(cls, value: str | None) -> str | None:
        return validate_recolor_hex(value)

    @staticmethod
    def _clean_cast_id_list(value: list[str] | None, *, kind: str) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
                raise ValueError(f"Invalid {kind} id: must not contain control characters.")
            item = raw.strip()
            if not item:
                raise ValueError(f"{kind.capitalize()} IDs must not be blank.")
            if len(item) > 64:
                raise ValueError(f"{kind.capitalize()} ID must be at most 64 characters.")
            validate_safe_id(item, f"{kind} id")
            if item not in seen:
                seen.add(item)
                cleaned.append(item)
        if len(cleaned) > MAX_SIMULTANEOUS_MEMBERS:
            raise ValueError(
                f"At most {MAX_SIMULTANEOUS_MEMBERS} band/cast members can appear simultaneously "
                f"in one frame (up to {DEFAULT_MAX_SIMULTANEOUS_MEMBERS} recommended for fast, "
                "rock-solid identity and room for set plate + props). For larger collectives, "
                "cut between solos, duets, and 3–5 person subgroups."
            )
        return cleaned

    @field_validator("characters")
    @classmethod
    def _clean_characters(cls, value: list[str] | None) -> list[str] | None:
        return cls._clean_cast_id_list(value, kind="character")

    @field_validator("singers")
    @classmethod
    def _clean_singers(cls, value: list[str] | None) -> list[str] | None:
        return cls._clean_cast_id_list(value, kind="singer")

    @field_validator("props")
    @classmethod
    def _clean_props(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            if "\x00" in raw:
                raise ValueError("Prop entries must not contain NUL bytes.")
            item = " ".join(raw.split())
            if not item:
                raise ValueError("Prop entries must not be blank.")
            if len(item) > 200:
                raise ValueError("Prop entries must be at most 200 characters.")
            key = item.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(item)
        return cleaned


class WorldFactInput(StrictSchema):
    entity: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    attribute: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    start_shot: int = Field(default=0, ge=0, le=10_000)
    irreversible: bool = False


class MixChapterUpdate(StrictSchema):
    id: str = Field(min_length=1, max_length=64)
    title: str | None = Field(default=None, max_length=200)
    artist: str | None = Field(default=None, max_length=200)
    environment: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    palette: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    lighting: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    motion_style: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)


ShortText = Annotated[str, StringConstraints(max_length=200)]
MediumText = Annotated[str, StringConstraints(max_length=2000)]
PromptText = Annotated[str, StringConstraints(max_length=MAX_PROMPT_CHARS)]


class SectionBeatIn(StrictSchema):
    section: ShortText
    emotion: MediumText = ""
    visual_beat: MediumText = ""
    camera_energy: MediumText = ""


class SongInterpretationIn(StrictSchema):
    meaning: PromptText = ""
    tone: PromptText = ""
    music_feel: PromptText = ""
    visual_motifs: list[Annotated[str, StringConstraints(max_length=1000)]] = Field(
        default_factory=list, max_length=MAX_LIST_ITEMS
    )
    section_beats: list[SectionBeatIn] = Field(default_factory=list, max_length=MAX_LIST_ITEMS)


class CharacterEntryUpdate(StrictSchema):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    appearance: str = Field(default="", max_length=MAX_PROMPT_CHARS)
    invariants: str = Field(default="", max_length=MAX_PROMPT_CHARS)
    wardrobe: list[WardrobeState] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    is_primary: bool = False

    @field_validator("id")
    @classmethod
    def _clean_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Character ID must not be blank.")
        validate_safe_id(cleaned, "character id")
        return cleaned

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = _reject_title_control_chars(value).strip()
        if not cleaned:
            raise ValueError("Character name must not be blank.")
        return cleaned


class VisualBibleUpdate(StrictSchema):
    interpretation: SongInterpretationIn | None = None
    concept: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    style: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    palette: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    lighting: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    negative_prompt: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    character_name: str | None = Field(default=None, max_length=200)
    character_appearance: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    character_invariants: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    wardrobe: list[WardrobeState] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    characters: list[CharacterEntryUpdate] | None = Field(
        default=None, max_length=MAX_ROSTER_MEMBERS
    )
    settings: list[SetDesign] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    props: list[PropDesign] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    world_facts: list[WorldFactInput] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    exclusions: list[str] | None = Field(default=None, max_length=MAX_LIST_ITEMS)
    rules: list[Annotated[str, StringConstraints(max_length=1000)]] | None = Field(
        default=None, max_length=MAX_LIST_ITEMS
    )
    reset_affected_approvals: bool = False

    @model_validator(mode="before")
    @classmethod
    def _accept_alias(cls, data: Any) -> Any:
        return _accept_optional_do_not_show_alias(data)

    @field_validator("exclusions", mode="before")
    @classmethod
    def _clean_exclusions(cls, value: Any) -> list[str] | None:
        return None if value is None else validate_exclusions_list(value)

    @field_validator("rules")
    @classmethod
    def _clean_rules(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for item in value:
            sanitized = sanitize_single_line_text(item, max_chars=1000)
            if sanitized:
                cleaned.append(sanitized)
        return cleaned

    @field_validator("characters")
    @classmethod
    def _unique_character_ids(
        cls, value: list[CharacterEntryUpdate] | None
    ) -> list[CharacterEntryUpdate] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("visual_bible.characters must include at least one character.")
        seen: set[str] = set()
        for entry in value:
            key = entry.id.lower()
            if key in seen:
                raise ValueError(f"Duplicate character id '{entry.id}' in visual_bible.characters.")
            seen.add(key)
        return value

    @field_validator("props")
    @classmethod
    def _unique_prop_ids(cls, value: list[PropDesign] | None) -> list[PropDesign] | None:
        if value is None:
            return None
        seen: set[str] = set()
        for prop in value:
            key = prop.id.casefold()
            if key in seen:
                raise ValueError(f"Duplicate prop id '{prop.id}' in visual_bible.props.")
            seen.add(key)
        return value


class UpdatePromptsRequest(StrictSchema):
    visual_bible: VisualBibleUpdate | None = None
    chapters: list[MixChapterUpdate] = Field(default_factory=list, max_length=200)
    shots: list[ShotPromptUpdate] = Field(default_factory=list, max_length=500)
    # ``ProjectDetail.plan_id`` the edits were made against. When given and the project has
    # been re-planned since, the update is rejected with 409 instead of overwriting the new
    # plan with a stale draft. Omit it for edits that don't depend on a particular plan.
    base_plan_id: str | None = Field(default=None, max_length=200)
    # Explicit opt-in for resetting approvals on shots affected by set/prop edits.
    # Defaults to False so updating a set photo or prop never silently wipes approvals.
    reset_affected_approvals: bool = False


class GenerateReferenceRequest(StrictSchema):
    state: str | None = None
    character: str | None = None
    count: int = Field(default=2, ge=1, le=8)


ReferenceLockLayout = Literal["row", "grid", "columns", "headless_3panel", "auto"]


class LockReferenceRequest(StrictSchema):
    image_path: str = Field(min_length=1, max_length=300)
    state: str | None = None
    character: str | None = None
    single: bool = False
    layout: ReferenceLockLayout | None = Field(
        default=None,
        description=(
            "Optional sheet layout override ('row', 'grid', 'columns', 'headless_3panel', "
            "or 'auto'). When omitted, uses the candidate's .layout.json sidecar if present "
            "or falls back to the project's configured reference.layout."
        ),
    )


class GeneratePlatesRequest(StrictSchema):
    set_name: str | None = None
    count: int = Field(default=2, ge=1, le=6)
    style_ref_path: str | None = Field(default=None, max_length=300)
    use_style_ref: bool = True


class PrepareAllCastingRequest(StrictSchema):
    include_plates: bool = True
    include_characters: bool = True
    count: int = Field(default=2, ge=1, le=4)
    async_mode: bool = True

    @field_validator("count", mode="before")
    @classmethod
    def _no_bool_count(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)


class CropBoxSchema(StrictSchema):
    x1: int = Field(ge=0)
    y1: int = Field(ge=0)
    x2: int = Field(gt=0)
    y2: int = Field(gt=0)


class DetectedBandMemberOut(BaseModel):
    index: int
    face_box: CropBoxSchema
    crop_box: CropBoxSchema
    suggested_id: str
    suggested_name: str


class DetectBandMembersResponse(BaseModel):
    upload_id: str
    group_image_path: str
    image_width: int
    image_height: int
    members: list[DetectedBandMemberOut] = Field(default_factory=list)
    warning: str | None = None
    recommend_clean_background: bool = False


class BandMemberCommit(StrictSchema):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    crop_box: CropBoxSchema
    is_primary: bool = False
    appearance: str | None = Field(default=None, max_length=2000)
    invariants: str | None = Field(default=None, max_length=1000)


class CommitBandMembersRequest(StrictSchema):
    upload_id: str = Field(min_length=16, max_length=16)
    members: list[BandMemberCommit] = Field(min_length=1, max_length=MAX_ROSTER_MEMBERS)
    clean_background: bool = False


class LockPlateRequest(StrictSchema):
    image_path: str = Field(min_length=1, max_length=300)
    set_name: str = Field(min_length=1, max_length=200)


class GeneratePropsRequest(StrictSchema):
    prop: str | None = Field(default=None, max_length=64)
    count: int = Field(default=2, ge=1, le=6)

    @field_validator("prop")
    @classmethod
    def _clean_prop_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_safe_id(cleaned, "prop id")


class LockPropRequest(StrictSchema):
    image_path: str = Field(min_length=1, max_length=300)
    prop: str = Field(min_length=1, max_length=64)
    clean_background: bool = False

    @field_validator("prop")
    @classmethod
    def _clean_prop_id(cls, value: str) -> str:
        return validate_safe_id(value.strip(), "prop id")


class CoverageFindingOut(BaseModel):
    noun: str
    count: int
    sections: list[str] = Field(default_factory=list)
    shot_ids: list[str] = Field(default_factory=list)
    suggested_command: str = ""
    entity_kind: Literal["prop", "set", "character"] = "prop"
    declared: bool = False
    locked: bool = False


class AssetCoverageLintOut(BaseModel):
    findings: list[CoverageFindingOut] = Field(default_factory=list)


class GeneratePlateTurnaroundRequest(StrictSchema):
    count: int = Field(default=1, ge=1, le=6)
    lock: bool = True
    inset: float = Field(default=0.012, ge=0.0, lt=0.2, allow_inf_nan=False)
    preserve_uploaded_angles: bool = True


class EditPlateRequest(StrictSchema):
    instruction: str = Field(..., min_length=1, max_length=800)
    angle: Literal["wide", "reverse", "side", "detail"] | None = None
    count: int = Field(default=1, ge=1, le=4)
    lock: bool = True

    @field_validator("instruction")
    @classmethod
    def _clean_instruction(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("instruction must not be empty.")
        return cleaned


class GenerateDraftGridRequest(StrictSchema):
    section: str | None = Field(default=None, max_length=120)
    shots: list[str] | None = Field(default=None, max_length=100)
    layout: Literal["auto", "2x2", "3x2"] = "auto"
    mode: Literal["sheet", "stills", "r2v", "both"] = "stills"
    draft: bool = True
    overwrite: bool = False
    apply_to_shots: bool = True
    run_qc: bool = False

    @field_validator("section")
    @classmethod
    def _clean_section(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("Section name must not contain NUL bytes.")
        cleaned = value.strip()
        return cleaned or None


class GenerateStillsRequest(StrictSchema):
    shot_ids: list[str] | None = None
    chapter_id: str | None = Field(default=None, max_length=64)
    chapters: list[str] | None = None
    skip_preflight: bool = True
    draft: bool = False
    async_mode: bool = False


class GenerateVideosRequest(StrictSchema):
    shot_ids: list[str] | None = None
    chapter_id: str | None = Field(default=None, max_length=64)
    chapters: list[str] | None = None
    draft: bool = True
    canary: bool = False
    async_mode: bool = False


class ApproveBatchRequest(StrictSchema):
    chapters: list[str] | None = None


class ChooseTakeRequest(StrictSchema):
    """Use one of a shot's earlier takes (including ones QC rejected) instead of the current one."""

    kind: Literal["still", "video"]
    attempt: int = Field(ge=1, le=10_000)


ShotRejectionReason = Literal[
    "wrong_framing",
    "crowd_cloning",
    "wardrobe_drift",
    "identity_drift",
    "bad_lipsync",
    "camera_motion",
    "artifact_or_glitch",
    "style_mismatch",
    "other",
]


class ShotDecisionRequest(StrictSchema):
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=2000)
    prompt_override: str | None = Field(default=None, max_length=4000)
    regenerate_now: bool = True
    draft: bool = True
    rejection_reason: ShotRejectionReason | None = None

    @field_validator("note", "prompt_override")
    @classmethod
    def _reject_nul_in_review_text(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Review note and prompt override must not contain NUL bytes.")
        return value

    @model_validator(mode="after")
    def _rejection_reason_requires_reject(self) -> ShotDecisionRequest:
        if self.rejection_reason is not None and self.decision != "reject":
            raise ValueError("rejection_reason is only allowed when decision is 'reject'.")
        return self


class RepairStillRequest(StrictSchema):
    instruction: str = Field(default="", max_length=2000)
    prompt_override: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    attempts: int | None = Field(default=None, ge=1, le=5)
    draft: bool = False

    @field_validator("instruction", "prompt_override")
    @classmethod
    def _reject_nul_bytes(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Repair instructions and prompt overrides must not contain NUL bytes.")
        return value


class BatchRegenerateShotsRequest(StrictSchema):
    """Regenerate multiple stills or video clips concurrently in a single parallel GPU batch."""

    target: Literal["still", "video"]
    shot_ids: list[str] = Field(min_length=1, max_length=200)
    draft: bool = True
    async_mode: bool = False
    notes_by_shot: dict[str, str] | None = None
    prompt_overrides_by_shot: dict[str, str] | None = None
    rejection_reasons_by_shot: dict[str, ShotRejectionReason] | None = None

    @field_validator("rejection_reasons_by_shot")
    @classmethod
    def _validate_rejection_reasons_map(
        cls, value: dict[str, ShotRejectionReason] | None
    ) -> dict[str, ShotRejectionReason] | None:
        if value is None:
            return None
        if len(value) > 200:
            raise ValueError("rejection_reasons_by_shot may contain at most 200 shot entries.")
        cleaned: dict[str, ShotRejectionReason] = {}
        for shot_id, reason in value.items():
            sid = shot_id.strip()
            validate_safe_id(sid, "shot id")
            cleaned[sid] = reason
        return cleaned

    @field_validator("shot_ids")
    @classmethod
    def _reject_blank_or_nul_shot_ids(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in item):
                raise ValueError("Shot ids must not contain control characters.")
            stripped = item.strip()
            if not stripped or len(stripped) > 64:
                raise ValueError("Shot ids must be 1-64 non-empty characters.")
            validate_safe_id(stripped, "shot id")
            if stripped not in seen:
                seen.add(stripped)
                cleaned.append(stripped)
        return cleaned

    @field_validator("notes_by_shot", "prompt_overrides_by_shot")
    @classmethod
    def _validate_shot_text_map(
        cls, value: dict[str, str] | None, info: ValidationInfo
    ) -> dict[str, str] | None:
        if value is None:
            return None
        if len(value) > 200:
            raise ValueError(f"{info.field_name} may contain at most 200 shot entries.")
        cleaned: dict[str, str] = {}
        for raw_key, raw_text in value.items():
            if not isinstance(raw_key, str) or any(
                ord(ch) < 32 or ord(ch) == 127 for ch in raw_key
            ):
                raise ValueError(f"{info.field_name} keys must not contain control characters.")
            key = raw_key.strip()
            if not key or len(key) > 64:
                raise ValueError(f"{info.field_name} shot keys must be 1-64 characters.")
            validate_safe_id(key, "shot id")
            if "\x00" in raw_text:
                raise ValueError(f"{info.field_name} values must not contain NUL bytes.")
            max_chars = 4000 if info.field_name == "prompt_overrides_by_shot" else 2000
            if len(raw_text) > max_chars:
                raise ValueError(
                    f"{info.field_name} entry for '{key}' must be at most {max_chars} characters."
                )
            cleaned[key] = raw_text
        return cleaned

    @model_validator(mode="after")
    def _rejection_reasons_target_batch_shots(self) -> BatchRegenerateShotsRequest:
        if self.rejection_reasons_by_shot:
            unknown = sorted(set(self.rejection_reasons_by_shot) - set(self.shot_ids))
            if unknown:
                raise ValueError(
                    "rejection_reasons_by_shot keys must be listed in shot_ids: "
                    + ", ".join(unknown[:10])
                )
        return self


class AssembleRequest(StrictSchema):
    force: bool = False
    draft: bool = True
    chapters: list[str] | None = None
    rebuild_cache: bool = False


FinalRenderResolution = Literal["720p", "1080p"]
FinalRenderStatus = Literal["queued", "running", "completed", "failed", "cancelled"]


class StartFinalRenderRequest(StrictSchema):
    resolution: FinalRenderResolution = "720p"
    force_upscale: bool = Field(
        default=False,
        description=(
            "Upscale every clip again, even ones whose earlier upscale is still valid. "
            "Off by default: a re-render only upscales clips that are new or have changed."
        ),
    )


class FinalRenderJob(BaseModel):
    run_id: str | None = None
    status: FinalRenderStatus
    resolution: FinalRenderResolution
    width: int
    height: int
    mode: Literal["upscale", "regenerate"]
    force_upscale: bool = False
    completed_shots: int = 0
    total_shots: int = 0
    current_shot_id: str | None = None
    output_path: str | None = None
    error: str | None = None
    started_at: str
    finished_at: str | None = None


AutopilotCheckpoint = Literal["treatment", "casting", "hero_section", "stills", "screening_room"]
AutopilotStatus = Literal[
    "queued", "running", "paused", "paused_at_checkpoint", "completed", "failed"
]


def _clean_hero_section_name(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("hero_section_name must be a string.")
    if any(
        ord(ch) < 32
        or 0x7F <= ord(ch) <= 0x9F
        or ch in ("\u2028", "\u2029")
        or ch in _BIDI_CONTROL_CHARS
        for ch in value
    ):
        raise ValueError("hero_section_name must not contain control or bidi override characters.")
    cleaned = value.strip()
    return cleaned or None


class StartAutopilotRequest(StrictSchema):
    draft: bool = True
    video_style: VideoStyle | None = None
    mode: ProjectMode | None = None
    checkpoints: list[AutopilotCheckpoint] = Field(default_factory=list, max_length=10)
    hero_section_name: str | None = Field(default=None, max_length=160)
    auto_continue_if_qc_pass_rate_gte: float = Field(
        default=0.85, ge=0.0, le=1.0, allow_inf_nan=False
    )
    auto_prepare_cast_after_plan: bool | None = Field(
        default=None,
        description=(
            "Whether to auto-prepare cast and set previews right after planning. When False "
            "(or omitted on Mix Mode) and 0 cast/set previews are prepared, Autopilot falls back "
            "to pausing at the 'treatment' checkpoint (even if 'treatment' was omitted from "
            "checkpoints) instead of displaying an unprepared 'casting' checkpoint."
        ),
    )

    @field_validator("hero_section_name", mode="before")
    @classmethod
    def _validate_hero_section_name(cls, value: Any) -> Any:
        return _clean_hero_section_name(value)

    @field_validator("auto_continue_if_qc_pass_rate_gte", mode="before")
    @classmethod
    def _no_bool_threshold(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)


class ResumeAutopilotRequest(StrictSchema):
    checkpoints: list[AutopilotCheckpoint] | None = Field(default=None, max_length=10)
    hero_section_name: str | None = Field(default=None, max_length=160)
    auto_continue_if_qc_pass_rate_gte: float | None = Field(
        default=None, ge=0.0, le=1.0, allow_inf_nan=False
    )
    draft: bool | None = None
    auto_prepare_cast_after_plan: bool | None = Field(
        default=None,
        description=(
            "Optional override for auto-preparing cast and set previews when resuming. "
            "When False while resuming from 'treatment' with 0 cast/set previews prepared, "
            "Autopilot skips the unprepared 'casting' checkpoint and continues without looping."
        ),
    )

    @field_validator("hero_section_name", mode="before")
    @classmethod
    def _validate_hero_section_name(cls, value: Any) -> Any:
        return _clean_hero_section_name(value)

    @field_validator("auto_continue_if_qc_pass_rate_gte", mode="before")
    @classmethod
    def _no_bool_threshold(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)


class AutopilotJob(BaseModel):
    status: AutopilotStatus
    draft: bool = True
    current_step: str = "queued"
    step_index: int = 0
    total_steps: int = 6
    completed_shots: int = 0
    total_shots: int = 0
    current_shot_id: str | None = None
    output_path: str | None = None
    error: str | None = None
    started_at: str
    finished_at: str | None = None
    checkpoints: list[AutopilotCheckpoint] = Field(default_factory=list)
    active_checkpoint: AutopilotCheckpoint | None = None
    hero_section_name: str | None = None
    auto_continue_if_qc_pass_rate_gte: float = 0.85
    qc_pass_rate: float | None = None
    stills_qc_pass_rate: float | None = None
    failed_shot_ids: list[str] = Field(default_factory=list)


class LiveProgressOut(BaseModel):
    """Live per-project ComfyUI & stage generation progress (served non-blocking from memory)."""

    active: bool = False
    operation: str | None = None
    label: str | None = None
    shot_id: str | None = None
    attempt: int | None = None
    completed_items: int = 0
    total_items: int = 0
    comfy_state: str | None = None
    step: int | None = None
    total_steps: int | None = None
    percent: float | None = None
    overall_percent: float | None = None
    node: str | None = None
    queue_position: int | None = None
    elapsed_seconds: float = 0.0
    message: str | None = None
    milestones: list[dict[str, Any]] = Field(default_factory=list)


# --- AI Co-Director Assistant -------------------------------------------------


class SuggestedShotFix(BaseModel):
    shot_id: str
    still_prompt: str | None = None
    motion_prompt: str | None = None
    framing: Framing | None = None
    shot_type: ShotType | None = None
    setting: str | None = None
    target_asset: Literal["still", "video", "prompt_only"] = "prompt_only"
    rationale: str = ""
    suggested_bible_rule: str | None = None
    repair_instruction: str | None = None


class AssistantChatRequest(StrictSchema):
    message: str = Field(min_length=1, max_length=4000)
    shot_id: str | None = Field(default=None, max_length=64)
    inspect_media: bool = False
    auto_apply: bool = False


class ApplySuggestedFixRequest(StrictSchema):
    shot_id: str = Field(min_length=1, max_length=64)
    still_prompt: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    motion_prompt: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)
    framing: Framing | None = None
    shot_type: ShotType | None = None
    setting: str | None = Field(default=None, max_length=200)
    target_asset: Literal["still", "video", "prompt_only"] = "prompt_only"
    regenerate_now: bool = False
    rationale: str = Field(default="", max_length=2000)
    suggested_bible_rule: str | None = Field(default=None, max_length=200)
    repair_instruction: str | None = Field(default=None, max_length=2000)

    @field_validator("suggested_bible_rule", "repair_instruction")
    @classmethod
    def _reject_nul_bytes(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError(
                "Suggested bible rules and repair instructions must not contain NUL bytes."
            )
        return value


class ChatMessageOut(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    content: str
    shot_id: str | None = None
    suggested_fix: SuggestedShotFix | None = None
    created_at: str


class AssistantChatResponse(BaseModel):
    message: ChatMessageOut
    on_topic: bool = True
    applied: bool = False
    project: ProjectDetail


# --- Responses ----------------------------------------------------------------


class StemPackItem(BaseModel):
    id: str
    name: str
    role: StemRole
    path: str


class InputsStatus(BaseModel):
    has_mix: bool = False
    mix_path: str | None = None
    has_vocals: bool = False
    has_drums: bool = False
    has_lyrics: bool = False
    has_style: bool = False
    has_tracklist: bool = False
    tracklist_path: str | None = None
    tracklist_text: str = ""
    lyrics_text: str = ""
    style_text: str = ""
    music_style: str = ""
    director_guidance: str = ""
    exclusions: list[str] = Field(default_factory=list)
    style_references: list[str] = Field(default_factory=list)
    style_reference_descriptions: dict[str, str] = Field(default_factory=dict)
    style_reference_notes: str = ""
    max_style_ref_images: int = 10
    stems: list[StemPackItem] = Field(default_factory=list)
    audio_polished: bool = False
    audio_polish_preset: Literal["streaming", "punchy", "warm"] | None = None
    # Integrated loudness of the pre-polish original and the current polished mix,
    # used to loudness-match the Original / Polished A/B comparison.
    audio_original_lufs: float | None = None
    audio_polished_lufs: float | None = None
    # Timestamp of the last polish pass so the A/B player cache-busts only on polish changes.
    audio_polished_at: str | None = None


class PromptClampOut(BaseModel):
    """Explains when a Tier 0 Hard Constraint clamped a shot edit."""

    axis: str
    requested: str
    clamped_to: str
    constraint: str
    reason: str


class ComposedShotPrompts(BaseModel):
    shot_id: str
    composed_still_prompt: str
    composed_motion_prompt: str
    effective_still_scene: str = ""
    effective_motion_action: str = ""
    resolved_framing: str | None = None
    resolved_camera_move: str | None = None
    clamps: list[PromptClampOut] = Field(default_factory=list)


class ProjectSummary(BaseModel):
    id: str
    title: str
    mode: ProjectMode = ProjectMode.STANDARD
    music_style: str
    director_guidance: str
    demo_mode: bool
    stage: ProjectStage
    prompts_approved: bool
    video_prompts_approved: bool
    shot_count: int = 0
    chapter_count: int = 0
    final_render_status: FinalRenderStatus | None = None
    autopilot_status: AutopilotStatus | None = None
    created_at: str
    updated_at: str


# Mirrors mvdirector ``VideoConfig.transition`` (whip_right / dip_black since mvdirector 2.7.0).
TransitionMode = Literal["cut", "blend", "whip", "whip_right", "flash", "dip_black"]
ColorGradePreset = Literal[
    "none",
    "kodak_2383",
    "teal_amber",
    "neon_noir",
    "warm_35mm",
    "bleach_bypass",
    "portra_dusk",
    "cinestill_night",
    "faded_pastel",
    "neutral_film",
]
LipsyncFallbackMode = Literal["performance", "broll"]
VocalsMode = Literal["auto", "solo", "multi"]
AudioListenMode = Literal["auto", "always", "never"]
VideoEncoder = Literal["libx264", "auto", "h264_nvenc", "h264_videotoolbox"]
ReferenceNotation = Literal["prose", "tags"]
ReferenceBackground = Literal["white", "grey"]
ReferenceLayout = Literal["row", "grid", "columns", "headless_3panel"]
LetterboxAspect = Literal["none", "21:9", "2.39:1"]
LlmErrorKind = Literal["", "auth", "quota", "rate_limit", "not_found", "unreachable", "error"]
ComfyAuthType = Literal["none", "bearer", "basic", "header"]
LlmProviderName = str


def _validate_registered_llm_provider(
    value: str | None, *, allow_empty: bool = False
) -> str | None:
    if value is None:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("LLM provider ID must not contain control characters.")
    cleaned = value.strip()
    if allow_empty and cleaned == "":
        return ""
    if not cleaned:
        raise ValueError("LLM provider ID must not be blank.")
    from songfilm_api.core.registry import get_provider_registry

    allowed = get_provider_registry().ids("llm")
    if allowed and cleaned not in allowed:
        raise ValueError(f"Unsupported LLM provider '{cleaned}'.")
    return cleaned


class OptionalLlmConfig(StrictSchema):
    """Per-project auxiliary LLM configuration (Vision QC or native audio listening pass)."""

    provider: LlmProviderName
    model: str | None = Field(default=None, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)
    stream: bool = False

    @field_validator("provider", mode="after")
    @classmethod
    def _validate_provider_id(cls, value: str) -> str:
        validated = _validate_registered_llm_provider(value)
        assert validated is not None
        return validated

    @field_validator("model", "base_url", mode="before")
    @classmethod
    def _clean_optional_text(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"{info.field_name} must be a string.")
        if any(
            ord(ch) < 32
            or 0x7F <= ord(ch) <= 0x9F
            or ch in ("\u2028", "\u2029")
            or ch in _BIDI_CONTROL_CHARS
            for ch in value
        ):
            raise ValueError(
                f"{info.field_name} must not contain control or bidi override characters."
            )
        cleaned = value.strip()
        return cleaned or None


class PipelineSettings(BaseModel):
    """mvdirector 0.8+ audio/sync, finishing, QC/retry, and ComfyUI pipeline settings."""

    # Planning & slicing
    vocals: VocalsMode = "auto"
    closeup_face_panel: bool = False
    reference_background: ReferenceBackground = "white"
    reference_layout: ReferenceLayout = "row"
    llm_stream: bool = False
    llm_max_tokens: int | None = None
    phrase_dp_slicing: bool = False
    prefer_vocal_onset: bool = False
    min_clip_seconds: float = Field(default=2.5, gt=0.0, le=30.0, allow_inf_nan=False)
    broll_min_clip_seconds: float | None = Field(default=None, gt=0.0, le=8.0, allow_inf_nan=False)
    audio_listen: AudioListenMode = "auto"
    audio_llm: OptionalLlmConfig | None = None
    max_props: int = Field(default=3, ge=0, le=30)
    opening_seconds: float = Field(default=8.0, ge=0.0, le=3600.0, allow_inf_nan=False)
    pin_character_details: bool = True
    suppress_polyphonic_lipsync: bool = True
    # Audio & lip-sync precision
    audio_vae_offset_seconds: float = Field(default=0.0, ge=-0.25, le=0.25, allow_inf_nan=False)
    audio_mirror_pad: bool = False
    sync_delay_compensation: bool = False
    lipsync_min_confidence: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    desync_face_fraction_min: float = Field(default=0.05, ge=0.0, le=1.0, allow_inf_nan=False)
    # Assembly finishing & encoding
    transition: TransitionMode = "cut"
    transition_seconds: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    color_grade: ColorGradePreset = "none"
    film_grain: float = Field(default=0.0, ge=0.0, le=25.0, allow_inf_nan=False)
    step_down_fps: int | None = Field(default=None, ge=1, le=60)
    fps_rational: str | None = Field(default=None, max_length=32)
    paper_grain_strength: float = Field(default=0.0, ge=0.0, le=25.0, allow_inf_nan=False)
    letterbox_aspect: LetterboxAspect = "none"
    color_drift_correction: bool = False
    live_action_color_match: bool = True
    strip_metadata: bool = True
    encoder: VideoEncoder = "libx264"
    assembly_workers: int = Field(default=1, ge=1, le=8)
    assembly_intercut: bool = False
    assembly_intercut_min_intensity: float = Field(
        default=0.70, ge=0.0, le=1.0, allow_inf_nan=False
    )
    assembly_intercut_anticipation_frames: int = Field(default=1, ge=0, le=3)
    # QC & retry policies
    qc_llm: OptionalLlmConfig | None = None
    vision_identity: bool = True
    vision_spec: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    vision_artifacts: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    vision_character: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    vision_blind_observer: bool = False
    opening_threshold_margin: float = Field(default=0.0, ge=0.0, le=0.3, allow_inf_nan=False)
    opening_extra_attempts: int = Field(default=2, ge=0, le=20)
    keep_still_on_video_fail: bool = True
    max_still_restarts: int = Field(default=1, ge=0, le=10)
    max_gpu_seconds_per_run: float | None = Field(
        default=None, gt=0.0, le=86400.0, allow_inf_nan=False
    )
    in_place_repair: bool = False
    lipsync_fallback_mode: LipsyncFallbackMode = "performance"
    smart_cutaway_rescue: bool = False
    smart_cutaway_max_correlation: float = Field(default=0.25, ge=0.0, le=1.0, allow_inf_nan=False)
    # None when the installed mvdirector predates the setting (it then cannot be changed).
    keep_vision_passing_lipsync: bool | None = None
    # ComfyUI infrastructure & distilled workflows
    cleanup_after_download: bool | None = None
    reference_notation: ReferenceNotation = "prose"
    still_prompt_cue: str | None = Field(default=None, max_length=240)
    motion_prompt_cue: str | None = Field(default=None, max_length=240)
    skip_lipsync_when_mouth_hidden: bool = True
    enforce_approved_anchors: bool = False
    lipsync_workflow: str | None = None
    upscale_workflow: str | None = None
    hero_video_workflow: str | None = None
    broll_video_workflow: str | None = None
    plates_image_workflow: str | None = None
    draft_video_workflow: str | None = None
    skin_fix_workflow: str | None = None
    i2v_fps: int | None = Field(default=None, ge=1, le=60)
    nag_enabled: bool = False
    cache_enabled: bool = False
    dedup_uploads: bool = False
    sort_batch_for_cache: bool = False
    min_free_vram_gb: float | None = Field(default=None, ge=0.5, le=256.0, allow_inf_nan=False)
    max_prompt_chars: int | None = Field(default=None, ge=120, le=8000)
    # Long-Form Mix / WeaveShift settings
    mix_visual_source: MixVisualSource = "clips"
    mix_visual_pacing: MixVisualPacing = "per_track"
    mix_clips_per_segment: int = Field(default=3, ge=1, le=6)
    mix_clip_seconds: float = Field(default=8.0, ge=4.0, le=8.0, allow_inf_nan=False)
    mix_xfade_seconds: float = Field(default=1.0, ge=0.25, le=3.0, allow_inf_nan=False)
    mix_loop_blend: MixLoopBlend = "xfade"
    mix_beat_pulse: float = Field(default=0.35, ge=0.0, le=1.0, allow_inf_nan=False)
    mix_hud_enabled: bool = True
    mix_hud_show_title: bool = True
    mix_hud_watermark: str = Field(default="", max_length=120)
    mix_hud_show_spectrum: bool = True
    mix_hud_position: MixHudPosition = "bottom_left"


class UpdatePipelineSettingsRequest(StrictSchema):
    vocals: VocalsMode | None = None
    closeup_face_panel: bool | None = None
    reference_background: ReferenceBackground | None = None
    reference_layout: ReferenceLayout | None = None
    llm_stream: bool | None = None
    llm_max_tokens: int | None = Field(default=None, ge=256, le=200000)
    phrase_dp_slicing: bool | None = None
    prefer_vocal_onset: bool | None = None
    broll_min_clip_seconds: float | None = Field(default=None, gt=0.0, le=8.0, allow_inf_nan=False)
    audio_listen: AudioListenMode | None = None
    audio_llm: OptionalLlmConfig | None = None
    max_props: int | None = Field(default=None, ge=0, le=30)
    opening_seconds: float | None = Field(default=None, ge=0.0, le=3600.0, allow_inf_nan=False)
    pin_character_details: bool | None = None
    suppress_polyphonic_lipsync: StrictBool | None = None
    audio_vae_offset_seconds: float | None = Field(
        default=None, ge=-0.25, le=0.25, allow_inf_nan=False
    )
    audio_mirror_pad: bool | None = None
    sync_delay_compensation: bool | None = None
    lipsync_min_confidence: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    desync_face_fraction_min: float | None = Field(
        default=None, ge=0.0, le=1.0, allow_inf_nan=False
    )
    transition: TransitionMode | None = None
    transition_seconds: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    color_grade: ColorGradePreset | None = None
    film_grain: float | None = Field(default=None, ge=0.0, le=25.0, allow_inf_nan=False)
    step_down_fps: int | None = Field(default=None, ge=1, le=60)
    fps_rational: str | None = Field(default=None, max_length=32)
    paper_grain_strength: float | None = Field(default=None, ge=0.0, le=25.0, allow_inf_nan=False)
    letterbox_aspect: LetterboxAspect | None = None
    color_drift_correction: bool | None = None
    live_action_color_match: bool | None = None
    strip_metadata: bool | None = None
    encoder: VideoEncoder | None = None
    assembly_workers: int | None = Field(default=None, ge=1, le=8)
    assembly_intercut: bool | None = None
    assembly_intercut_min_intensity: float | None = Field(
        default=None, ge=0.0, le=1.0, allow_inf_nan=False
    )
    assembly_intercut_anticipation_frames: int | None = Field(default=None, ge=0, le=3)
    qc_llm: OptionalLlmConfig | None = None
    vision_identity: bool | None = None
    vision_spec: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    vision_artifacts: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    vision_character: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    vision_blind_observer: bool | None = None
    opening_threshold_margin: float | None = Field(
        default=None, ge=0.0, le=0.3, allow_inf_nan=False
    )
    opening_extra_attempts: int | None = Field(default=None, ge=0, le=20)
    keep_still_on_video_fail: bool | None = None
    max_still_restarts: int | None = Field(default=None, ge=0, le=10)
    max_gpu_seconds_per_run: float | None = Field(
        default=None, gt=0.0, le=86400.0, allow_inf_nan=False
    )
    in_place_repair: bool | None = None
    lipsync_fallback_mode: LipsyncFallbackMode | None = None
    smart_cutaway_rescue: bool | None = None
    smart_cutaway_max_correlation: float | None = Field(
        default=None, ge=0.0, le=1.0, allow_inf_nan=False
    )
    keep_vision_passing_lipsync: bool | None = None
    cleanup_after_download: bool | None = None
    reference_notation: ReferenceNotation | None = None
    still_prompt_cue: str | None = Field(default=None, max_length=240)
    motion_prompt_cue: str | None = Field(default=None, max_length=240)
    skip_lipsync_when_mouth_hidden: StrictBool | None = None
    enforce_approved_anchors: StrictBool | None = None
    lipsync_workflow: str | None = Field(default=None, max_length=140)
    upscale_workflow: str | None = Field(default=None, max_length=140)
    hero_video_workflow: str | None = Field(default=None, max_length=140)
    broll_video_workflow: str | None = Field(default=None, max_length=140)
    plates_image_workflow: str | None = Field(default=None, max_length=140)
    draft_video_workflow: str | None = Field(default=None, max_length=140)
    skin_fix_workflow: str | None = Field(default=None, max_length=140)
    i2v_fps: int | None = Field(default=None, ge=1, le=60)
    nag_enabled: bool | None = None
    cache_enabled: bool | None = None
    dedup_uploads: bool | None = None
    sort_batch_for_cache: bool | None = None
    min_free_vram_gb: float | None = Field(default=None, ge=0.5, le=256.0, allow_inf_nan=False)
    max_prompt_chars: int | None = Field(default=None, ge=120, le=8000)
    mix_visual_source: MixVisualSource | None = None
    mix_visual_pacing: MixVisualPacing | None = None
    mix_clips_per_segment: int | None = Field(default=None, ge=1, le=6)
    mix_clip_seconds: float | None = Field(default=None, ge=4.0, le=8.0, allow_inf_nan=False)
    mix_xfade_seconds: float | None = Field(default=None, ge=0.25, le=3.0, allow_inf_nan=False)
    mix_loop_blend: MixLoopBlend | None = None
    mix_beat_pulse: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    mix_hud_enabled: bool | None = None
    mix_hud_show_title: bool | None = None
    mix_hud_watermark: str | None = Field(default=None, max_length=120)
    mix_hud_show_spectrum: bool | None = None
    mix_hud_position: MixHudPosition | None = None

    @field_validator(
        "broll_min_clip_seconds",
        "max_props",
        "opening_seconds",
        "opening_threshold_margin",
        "opening_extra_attempts",
        "max_still_restarts",
        "max_gpu_seconds_per_run",
        "audio_vae_offset_seconds",
        "lipsync_min_confidence",
        "desync_face_fraction_min",
        "transition_seconds",
        "film_grain",
        "step_down_fps",
        "paper_grain_strength",
        "assembly_workers",
        "assembly_intercut_min_intensity",
        "assembly_intercut_anticipation_frames",
        "vision_spec",
        "vision_artifacts",
        "vision_character",
        "smart_cutaway_max_correlation",
        "i2v_fps",
        "min_free_vram_gb",
        "max_prompt_chars",
        "mix_clips_per_segment",
        "mix_clip_seconds",
        "mix_xfade_seconds",
        "mix_beat_pulse",
        mode="before",
    )
    @classmethod
    def _no_bool_numbers(cls, value: Any, info: ValidationInfo) -> Any:
        return _reject_bool_for_number(value, info)

    @field_validator("still_prompt_cue", "motion_prompt_cue")
    @classmethod
    def _clean_prompt_cues(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError(f"{info.field_name} must not contain control characters.")
        return validate_prompt_cue(value)


class WorkflowProfileInfoOut(BaseModel):
    """Summary of one workflow profile evaluated against the project's policy."""

    profile_id: str
    bindings_file: str
    description: str = ""
    allowed: bool = True
    rejection_reason: str | None = None
    profile: dict[str, Any] = Field(default_factory=dict)
    source: Literal["project", "bundled"] = "project"


class ProjectProfilesOut(BaseModel):
    """Discovered workflow profiles and effective policy for a project."""

    profiles: list[WorkflowProfileInfoOut] = Field(default_factory=list)
    configured_workflows: dict[str, str] = Field(default_factory=dict)
    configured_profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)
    policy: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class ProjectRoutingConfigOut(BaseModel):
    """Declarative multi-model profiles, routing rules, policy, and retry escalations."""

    profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)
    routing: dict[str, Any] = Field(default_factory=dict)
    policy: dict[str, Any] = Field(default_factory=dict)
    profile_escalations: list[dict[str, Any]] = Field(default_factory=list)


class UpdateProjectRoutingRequest(StrictSchema):
    """Update project-level declarative profiles, routing rules, policy, and escalations."""

    profiles: dict[str, ProfileEntryConfig] | None = None
    routing: RoutingConfig | None = None
    policy: PolicyConfig | None = None
    profile_escalations: list[ProfileEscalationRule] | None = None

    @field_validator("profiles")
    @classmethod
    def _validate_profile_ids(
        cls, value: dict[str, ProfileEntryConfig] | None
    ) -> dict[str, ProfileEntryConfig] | None:
        if value is None:
            return None
        if len(value) > 64:
            raise ValueError("At most 64 named profiles are allowed.")
        for pid in value:
            validate_safe_id(pid, "profile id")
        return value

    @field_validator("routing")
    @classmethod
    def _bound_routing_rules(cls, value: RoutingConfig | None) -> RoutingConfig | None:
        if value is not None and len(value.rules) > 64:
            raise ValueError("At most 64 routing rules are allowed.")
        return value

    @field_validator("profile_escalations")
    @classmethod
    def _bound_escalations(
        cls, value: list[ProfileEscalationRule] | None
    ) -> list[ProfileEscalationRule] | None:
        if value is not None and len(value) > 64:
            raise ValueError("At most 64 profile escalation rules are allowed.")
        return value


class QcReportOut(BaseModel):
    """Structured QC summary report with per-profile breakdown."""

    markdown: str
    by_profile: dict[str, dict[str, Any]] = Field(default_factory=dict)
    attempt_stats: dict[str, Any] = Field(default_factory=dict)


class CalibrateQcRequest(StrictSchema):
    by_profile: StrictBool = False


class CalibrateQcOut(BaseModel):
    by_profile: bool = False
    report: str


class BroadcastAudioReportOut(BaseModel):
    integrated_lufs: float
    true_peak_dbtp: float
    splice_clicks: list[float] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    summary: str = ""
    clean: bool = True


class AudioPolishResultOut(BaseModel):
    preset: Literal["streaming", "punchy", "warm"]
    preset_label: str
    before: BroadcastAudioReportOut | None = None
    after: BroadcastAudioReportOut | None = None
    project: ProjectDetail


class ExtraStatusOut(BaseModel):
    name: str
    installed: bool
    purpose: str


class OllamaProbeOut(BaseModel):
    url: str
    reachable: bool
    models: list[str] = Field(default_factory=list)
    error: str | None = None


class ComfyProbeOut(BaseModel):
    url: str
    reachable: bool
    devices: list[str] = Field(default_factory=list)
    vram_total_gb: float | None = None
    vram_free_gb: float | None = None
    comfy_version: str | None = None
    error: str | None = None


class EnvironmentReportOut(BaseModel):
    python_version: str
    platform_label: str
    ffmpeg_ok: bool
    ffprobe_ok: bool
    tools_ok: bool
    ffmpeg_version: str | None = None
    ffmpeg_compatible: bool = True
    ffmpeg_error: str | None = None
    available_encoders: list[str] = Field(default_factory=list)
    extras: list[ExtraStatusOut] = Field(default_factory=list)
    ollama: OllamaProbeOut
    comfy: ComfyProbeOut


class ComfyWiringIssueOut(BaseModel):
    label: str
    detail: str


class ComfyWiringReportOut(BaseModel):
    url: str
    reachable: bool
    node_count: int | None = None
    comfy_error: str | None = None
    workflows_ok: list[str] = Field(default_factory=list)
    missing_exports: list[str] = Field(default_factory=list)
    issues: list[ComfyWiringIssueOut] = Field(default_factory=list)
    ok: bool = False


class AutoOptimizeRequest(StrictSchema):
    comfy_url: str | None = Field(default=None, max_length=500)
    llm_enabled: bool | None = None
    apply: bool = False
    respect_existing: bool = False


class PullOllamaModelRequest(StrictSchema):
    model: str = Field(min_length=1, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)


class PullOllamaModelResponse(BaseModel):
    ok: bool
    model: str
    detail: str


class ProviderSelectOptionOut(BaseModel):
    value: str
    label: str


class ConfigFieldSchemaOut(BaseModel):
    key: str
    label: str
    field_type: str
    required: bool = False
    placeholder: str = ""
    hint: str = ""
    default: Any = None
    options: list[ProviderSelectOptionOut] = Field(default_factory=list)
    visible_when: dict[str, str | list[str]] | None = None


class ProviderActionSchemaOut(BaseModel):
    id: str
    label: str
    description: str = ""
    input_fields: list[ConfigFieldSchemaOut] = Field(default_factory=list)


class ProviderMetadataOut(BaseModel):
    id: str
    display_name: str
    capability: str
    description: str = ""
    is_local: bool = False
    uses_base_url: bool = False
    requires_base_url: bool = False
    default_base_url_placeholder: str = ""
    model_placeholder: str = ""
    supports_streaming: bool = False
    supports_vision: bool = False
    supports_audio: bool = False
    config_fields: list[ConfigFieldSchemaOut] = Field(default_factory=list)
    actions: list[ProviderActionSchemaOut] = Field(default_factory=list)


class ProviderActionRequest(StrictSchema):
    payload: dict[str, Any] = Field(default_factory=dict)
    base_url: str | None = Field(default=None, max_length=500)

    @field_validator("payload", mode="after")
    @classmethod
    def _bound_payload(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 32:
            raise ValueError("Action payload may contain at most 32 fields.")
        for key in value:
            if not isinstance(key, str) or not key or len(key) > 64:
                raise ValueError("Action payload keys must be 1-64 character strings.")
        return value


class ProviderActionResponse(BaseModel):
    ok: bool
    detail: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class StudioSettingsOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    media_engine_id: str = ""
    provider_configs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    has_secrets: dict[str, dict[str, bool]] = Field(default_factory=dict)
    env_secrets: dict[str, dict[str, bool]] = Field(default_factory=dict)
    env_allowed_hosts: list[str] = Field(default_factory=list)

    llm_provider: LlmProviderName = ""
    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_stream: bool = False
    llm_max_tokens: int | None = None

    qc_llm_provider: LlmProviderName | None = None
    qc_llm_model: str | None = None
    qc_llm_base_url: str | None = None
    qc_llm_stream: bool = False

    audio_listen: AudioListenMode = "auto"
    audio_llm_provider: LlmProviderName | None = None
    audio_llm_model: str | None = None
    audio_llm_base_url: str | None = None
    audio_llm_stream: bool = False


class UpdateStudioSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    def __init__(self, **data: Any) -> None:
        super().__init__(**data)

    media_engine_id: str | None = Field(default=None, max_length=64)
    provider_configs: dict[str, dict[str, Any]] | None = None
    provider_secrets: dict[str, dict[str, str]] | None = None

    llm_provider: LlmProviderName | None = None
    llm_model: str | None = Field(default=None, max_length=200)
    llm_base_url: str | None = Field(default=None, max_length=500)
    llm_stream: bool | None = None
    llm_max_tokens: int | None = Field(default=None, ge=256, le=200000)

    qc_llm_provider: LlmProviderName | Literal[""] | None = None
    qc_llm_model: str | None = Field(default=None, max_length=200)
    qc_llm_base_url: str | None = Field(default=None, max_length=500)
    qc_llm_stream: bool | None = None

    audio_listen: AudioListenMode | None = None
    audio_llm_provider: LlmProviderName | Literal[""] | None = None
    audio_llm_model: str | None = Field(default=None, max_length=200)
    audio_llm_base_url: str | None = Field(default=None, max_length=500)
    audio_llm_stream: bool | None = None

    @field_validator("llm_provider", mode="after")
    @classmethod
    def _validate_primary_llm(cls, value: str | None) -> str | None:
        return _validate_registered_llm_provider(value, allow_empty=False)

    @field_validator("qc_llm_provider", "audio_llm_provider", mode="after")
    @classmethod
    def _validate_aux_llm(cls, value: str | None) -> str | None:
        return _validate_registered_llm_provider(value, allow_empty=True)

    @model_validator(mode="after")
    def _reject_unknown_extra_fields(self) -> UpdateStudioSettingsRequest:
        from songfilm_api.core.registry import get_provider_registry

        if self.provider_secrets is not None:
            if len(self.provider_secrets) > 32:
                raise ValueError("provider_secrets may contain at most 32 providers.")
            for pid, sec_map in self.provider_secrets.items():
                if not pid or len(pid) > 64:
                    raise ValueError("provider_secrets provider IDs must be 1-64 characters.")
                if len(sec_map) > 32:
                    raise ValueError(f"provider_secrets[{pid!r}] has too many entries.")
                for k, v in sec_map.items():
                    if not k or len(k) > 64:
                        raise ValueError("provider_secrets field keys must be 1-64 characters.")
                    if not isinstance(v, str) or len(v) > 2000:
                        raise ValueError(
                            f"provider_secrets[{pid!r}][{k!r}] must be a string "
                            "of at most 2000 characters."
                        )

        if self.provider_configs is not None:
            if len(self.provider_configs) > 32:
                raise ValueError("provider_configs may contain at most 32 providers.")
            for pid, cfg_map in self.provider_configs.items():
                if not pid or len(pid) > 64:
                    raise ValueError("provider_configs provider IDs must be 1-64 characters.")
                if len(cfg_map) > 32:
                    raise ValueError(f"provider_configs[{pid!r}] has too many entries.")
                for k, v in cfg_map.items():
                    if not k or len(k) > 64:
                        raise ValueError("provider_configs field keys must be 1-64 characters.")
                    if isinstance(v, str) and len(v) > 500:
                        raise ValueError(
                            f"provider_configs[{pid!r}][{k!r}] must be at most 500 characters."
                        )
                    elif isinstance(v, list) and (
                        len(v) > 32
                        or not all(isinstance(item, str) and len(item) <= 500 for item in v)
                    ):
                        raise ValueError(
                            f"provider_configs[{pid!r}][{k!r}] must be a list "
                            "of at most 32 strings."
                        )

        extras = self.model_extra or {}
        if not extras:
            return self
        legacy_map = get_provider_registry().legacy_field_map()
        unknown = [k for k in extras if k not in legacy_map]
        if unknown:
            raise ValueError(f"Unknown settings field(s): {', '.join(sorted(unknown))}.")
        for key, val in extras.items():
            if val is None:
                continue
            _pid, field_schema = legacy_map[key]
            if field_schema.field_type == "string_list":
                if (
                    not isinstance(val, list)
                    or len(val) > 32
                    or not all(isinstance(item, str) and len(item) <= 500 for item in val)
                ):
                    raise ValueError(f"{key} must be a list of at most 32 strings.")
            elif field_schema.field_type == "secret":
                if not isinstance(val, str) or len(val) > 2000:
                    raise ValueError(f"{key} must be a string of at most 2000 characters.")
            elif field_schema.field_type == "select":
                if not isinstance(val, str):
                    raise ValueError(f"{key} must be a string.")
                valid_opts = {opt.value for opt in field_schema.options}
                if valid_opts and val not in valid_opts:
                    raise ValueError(f"{key} must be one of: {', '.join(sorted(valid_opts))}.")
            elif not isinstance(val, str) or len(val) > 500:
                raise ValueError(f"{key} must be a string of at most 500 characters.")
        return self


class TestLlmRequest(StrictSchema):
    provider: LlmProviderName | None = None
    model: str | None = Field(default=None, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=2000)
    stream: bool | None = None
    check_vision: bool = True

    @field_validator("provider", mode="after")
    @classmethod
    def _validate_provider(cls, value: str | None) -> str | None:
        return _validate_registered_llm_provider(value, allow_empty=False)

    @field_validator("api_key", mode="after")
    @classmethod
    def _validate_api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in value):
            raise ValueError("api_key must not contain control characters.")
        return value


class TestLlmResponse(BaseModel):
    ok: bool
    provider: str
    model: str
    json_ok: bool = False
    json_detail: str = ""
    json_error_kind: LlmErrorKind = ""
    json_seconds: float = 0.0
    vision: str = "skipped"
    vision_detail: str = ""
    vision_error_kind: LlmErrorKind = ""
    vision_seconds: float = 0.0


class CleanupPlanOut(BaseModel):
    superseded_count: int = 0
    orphaned_count: int = 0
    file_count: int = 0
    size_bytes: int = 0
    files: list[str] = Field(default_factory=list)
    deleted: bool = False


class InterruptComfyResponse(BaseModel):
    interrupted: bool
    demo_mode: bool = False
    detail: str = ""


class TuneAdjustmentOut(BaseModel):
    key: str
    current: Any
    recommended: Any
    reason: str
    applied: bool = True


class WorkflowCapabilitiesOut(BaseModel):
    """Detected mvdirector v0.8.0b2 ComfyUI workflow capabilities for a project."""

    r2v_lipsync: bool = False
    r2v_i2v: bool = False
    upscale_configured: bool = False
    upscale_ready: bool = False
    upscale_latent_refine: bool = False
    available_workflows: list[str] = Field(default_factory=list)


SourcePhotoAuditStatus = Literal[
    "applied",
    "skipped_identity_disabled",
    "not_applicable",
]

PostCompositionAuditStatus = Literal[
    "passed",
    "warning",
    "unverified",
    "skipped",
]


class TurnaroundQCOut(BaseModel):
    """Vision QC sidecar summary for a character turnaround sheet or video."""

    passed: bool
    score: float = 0.0
    issues: list[str] = Field(default_factory=list)
    reason: str = ""
    attempts: int | None = None
    source_photo_audit: SourcePhotoAuditStatus | None = None
    source_photo_count: int = 0
    panels_replaced_post_audit: bool = False
    replaced_panels: list[str] = Field(default_factory=list)
    post_composition_audit: PostCompositionAuditStatus | None = None
    post_composition_passed: bool | None = None


def strip_project_detail_manifest_decorations(value: Any) -> Any:
    """Strip read-only view fields injected by ``ProjectDetail._serialize_manifest``.

    ``Manifest`` uses ``extra="forbid"``; stripping only the serializer-added
    ``is_opening`` and ``turnaround_qc`` presentation keys makes JSON payloads
    produced by ``ProjectDetail.model_dump(mode="json")`` round-trip cleanly
    through ``ProjectDetail.model_validate`` without relaxing strict validation
    for unknown fields or mutating the caller's mapping.
    """
    if not isinstance(value, Mapping):
        return value

    def _clean_character(char_obj: Any) -> tuple[Any, bool]:
        if not isinstance(char_obj, Mapping):
            return char_obj, False
        refs = char_obj.get("references")
        if not isinstance(refs, Mapping):
            return char_obj, False
        new_refs: dict[Any, Any] | None = None
        for ref_key, ref_val in refs.items():
            if isinstance(ref_val, Mapping) and "turnaround_qc" in ref_val:
                if new_refs is None:
                    new_refs = dict(refs)
                new_refs[ref_key] = {k: v for k, v in ref_val.items() if k != "turnaround_qc"}
        if new_refs is None:
            return char_obj, False
        cleaned_char = dict(char_obj)
        cleaned_char["references"] = new_refs
        return cleaned_char, True

    out: dict[Any, Any] | None = None

    raw_shots = value.get("shots")
    if isinstance(raw_shots, list):
        new_shots: list[Any] | None = None
        for idx, shot_item in enumerate(raw_shots):
            if isinstance(shot_item, Mapping) and "is_opening" in shot_item:
                if new_shots is None:
                    new_shots = list(raw_shots)
                new_shots[idx] = {k: v for k, v in shot_item.items() if k != "is_opening"}
        if new_shots is not None:
            out = dict(value)
            out["shots"] = new_shots

    if "character" in value:
        cleaned_char, changed = _clean_character(value["character"])
        if changed:
            if out is None:
                out = dict(value)
            out["character"] = cleaned_char

    raw_chars = value.get("characters")
    if isinstance(raw_chars, Mapping):
        new_chars: dict[Any, Any] | None = None
        for char_id, char_val in raw_chars.items():
            cleaned_char, changed = _clean_character(char_val)
            if changed:
                if new_chars is None:
                    new_chars = dict(raw_chars)
                new_chars[char_id] = cleaned_char
        if new_chars is not None:
            if out is None:
                out = dict(value)
            out["characters"] = new_chars

    return out if out is not None else value


class PhonemeAnchorOut(BaseModel):
    time: float
    relative_time: float
    phoneme: Literal["M", "B", "P", "W"]
    kind: Literal["bilabial_closure", "lip_rounding"]
    word: str


class ShotLipsyncInspectionOut(BaseModel):
    mouth_box: list[float] | None = None
    phoneme_anchors: list[PhonemeAnchorOut] = Field(default_factory=list)
    tail_cutaway_recommended_at_seconds: float | None = None
    vocal_core_correlation: float | None = None
    tail_mouth_drift: float | None = None


class VideoEngineMismatchOut(BaseModel):
    """Read-time mismatch between a shot's current type and its selected clip's engine."""

    shot_id: str
    expected_type: ShotType
    rendered_type: ShotType | None = None
    rendered_without_lipsync: bool = False
    acknowledged: bool = False


TurnaroundPanelSource = Literal["original", "ai_generated"]


class PreplanTurnaroundOut(BaseModel):
    character: str | None = None
    state: str | None = None
    mode: Literal["direct", "generate"] = "generate"
    layout: str = "grid"
    sheet: str | None = None
    panels: dict[str, str] = Field(default_factory=dict)
    panel_sources: dict[str, TurnaroundPanelSource] = Field(default_factory=dict)
    cutouts: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    qc: TurnaroundQCOut | None = None
    staged_at: int | None = None


class ProjectDetail(BaseModel):
    id: str
    title: str
    mode: ProjectMode = ProjectMode.STANDARD
    auto_tune: bool = True
    music_style: str
    director_guidance: str
    exclusions: list[str] = Field(default_factory=list)
    demo_mode: bool
    stage: ProjectStage
    prompts_approved: bool
    video_prompts_approved: bool
    still_approvals: dict[str, str]
    video_approvals: dict[str, str]
    last_events: list[dict[str, Any]]
    assembled_video_path: str | None = None
    assembled_video_version: str | None = Field(
        default=None,
        description=(
            "Opaque cache-busting version token for the cut at assembled_video_path (incorporating "
            "the sidecar build timestamp when present and the cut file's mtime/size); use it as "
            "the media cache key. None when no cut file or selection sidecar is available."
        ),
    )
    assembled_video_stale: bool = Field(
        default=False,
        description=(
            "True when a shot's selected clip, timing, or transition changed after the assembled "
            "cut was built, so the cut no longer matches the current selection."
        ),
    )
    assembled_stale_shot_ids: list[str] = Field(
        default_factory=list,
        description="Shots whose clip, timing, or transition changed since the cut was built.",
    )
    final_render: FinalRenderJob | None = None
    autopilot: AutopilotJob | None = None
    max_lipsync_share: float | None = PlanningConfig.model_fields["max_lipsync_share"].default
    max_broll_share: float | None = None
    video_style: VideoStyle = VideoStyle.LIPSYNC
    section_markers: list[SectionMarkerItem] = Field(default_factory=list)
    unmatched_section_markers: list[str] = Field(default_factory=list)
    pipeline_settings: PipelineSettings = Field(default_factory=PipelineSettings)
    workflow_capabilities: WorkflowCapabilitiesOut = Field(default_factory=WorkflowCapabilitiesOut)
    comfy_url: str = ""
    llm_provider: str = ""
    llm_model: str = ""
    llm_base_url: str | None = None
    llm_enabled: bool = False
    llm_stream: bool = False
    llm_max_tokens: int | None = None
    lipsync_backend: Literal["mediapipe", "stable_syncnet"] = "mediapipe"
    mix_config: MixConfig = Field(default_factory=MixConfig)
    cached_segments_count: int = 0
    chapters_sidecar_path: str | None = None
    youtube_chapters_text: str | None = None
    youtube_chapters_warnings: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str
    inputs: InputsStatus
    analysis: Analysis | None = None
    manifest: Manifest | None = None
    # Identifies the plan the manifest came from; changes on every (re-)plan. Echo it back as
    # ``UpdatePromptsRequest.base_plan_id`` so an edit made against an older plan is refused.
    plan_id: str | None = None
    # Shot id -> when a reviewer last picked that shot's still from its other takes (ISO time).
    # Clips made before then were made from a different frame.
    still_chosen_at: dict[str, str] = Field(default_factory=dict)
    video_engine_mismatches: dict[str, VideoEngineMismatchOut] = Field(default_factory=dict)
    composed_prompts: dict[str, ComposedShotPrompts] = Field(default_factory=dict)
    reference_candidates: list[str] = Field(default_factory=list)
    turnaround_qc: dict[str, TurnaroundQCOut] = Field(default_factory=dict)
    reference_panel_sources: dict[str, dict[str, TurnaroundPanelSource]] = Field(
        default_factory=dict
    )
    reference_turnaround_warnings: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "Creator-facing advisory warnings keyed by reference sheet or candidate relative "
            "path (for example, when Auto restyled all 4 angles for a stylized project or "
            "wardrobe override)."
        ),
    )
    turnaround_auto_preserve_uploaded_angles: bool = Field(
        default=True,
        description=(
            "Backend Auto default for character turnaround synthesis: True when Auto preserves "
            "uploaded portrait angles verbatim (realistic/photographic project styles), False "
            "when Auto restyles all 4 angles to match a stylized/non-photorealistic project."
        ),
    )
    reference_cutouts: dict[str, str] = Field(default_factory=dict)
    preplan_turnarounds: dict[str, PreplanTurnaroundOut] = Field(default_factory=dict)
    plate_candidates: list[str] = Field(default_factory=list)
    prop_candidates: list[str] = Field(default_factory=list)
    opening_shot_ids: list[str] = Field(default_factory=list)
    shot_lipsync_inspection: dict[str, ShotLipsyncInspectionOut] = Field(default_factory=dict)
    qc_report_markdown: str | None = None

    @field_validator("manifest", mode="before")
    @classmethod
    def _strip_manifest_view_fields(cls, value: Any) -> Any:
        return strip_project_detail_manifest_decorations(value)

    @field_serializer("manifest", when_used="json")
    def _serialize_manifest(
        self, value: Manifest | None, _info: SerializationInfo
    ) -> dict[str, Any] | None:
        if value is None:
            return None
        data = value.model_dump(mode="json")
        opening_seconds = self.pipeline_settings.opening_seconds
        shots_by_id = {s.id: s for s in value.shots}
        for shot_dict in data.get("shots", []):
            shot_obj = shots_by_id.get(shot_dict.get("id"))
            if shot_obj is not None:
                shot_dict["is_opening"] = shot_obj.is_opening_at(opening_seconds)
        if self.turnaround_qc:
            self._attach_turnaround_qc(data)
        return data

    def _attach_turnaround_qc(self, manifest_data: dict[str, Any]) -> None:
        def _inject_refs(char_dict: Any) -> None:
            if not isinstance(char_dict, dict):
                return
            refs = char_dict.get("references")
            if not isinstance(refs, dict):
                return
            for ref_dict in refs.values():
                if not isinstance(ref_dict, dict):
                    continue
                vid_path = ref_dict.get("video")
                sheet_path = ref_dict.get("sheet")
                if isinstance(vid_path, str) and vid_path in self.turnaround_qc:
                    ref_dict["turnaround_qc"] = self.turnaround_qc[vid_path].model_dump(mode="json")
                elif isinstance(sheet_path, str) and sheet_path in self.turnaround_qc:
                    ref_dict["turnaround_qc"] = self.turnaround_qc[sheet_path].model_dump(
                        mode="json"
                    )

        _inject_refs(manifest_data.get("character"))
        chars = manifest_data.get("characters")
        if isinstance(chars, dict):
            for ch in chars.values():
                _inject_refs(ch)


AsyncJobOperation = Literal["plan", "analyze", "stills", "videos", "batch_fix", "casting"]


class AsyncJobAcceptedOut(BaseModel):
    job_id: str
    operation: AsyncJobOperation
    status: Literal["queued", "running"] = "queued"
    project: ProjectDetail


class TuneResultOut(BaseModel):
    profile: TrackProfile
    adjustments: list[TuneAdjustmentOut] = Field(default_factory=list)
    applied_to_yaml: bool = False
    report: str = ""
    project: ProjectDetail


class AutoOptimizeResultOut(BaseModel):
    cache_enabled: bool
    dedup_uploads: bool
    sort_batch_for_cache: bool
    min_free_vram_gb: float | None = None
    vision_blind_observer: bool
    in_place_repair: bool
    probed_vram_total_gb: float | None = None
    probed_vram_free_gb: float | None = None
    comfy_reachable: bool = False
    applied: bool = False
    project: ProjectDetail | None = None


class PrepareResultOut(BaseModel):
    tempo_bpm: float
    duration: float
    vocal_windows: int
    transcribed_words: int
    inferred_with_llm: bool
    project: ProjectDetail


ShortsProfileName = Literal["single_song", "short_medium_mix", "full_mix"]
ShortsAspectRatioName = Literal["9:16", "16:9"]
ShortsReframeModeName = Literal["crop", "blur_pad"]
ShortsSourceKindName = Literal["auto", "final_master", "draft_preview"]
ShortsCategoryName = Literal[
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


class ShortSegmentOut(BaseModel):
    start: float
    end: float
    label: str = ""
    chapter_id: str | None = None


class ShortSegmentSpec(StrictSchema):
    start: float = Field(ge=0.0, allow_inf_nan=False)
    end: float = Field(gt=0.0, allow_inf_nan=False)
    label: str = Field(default="", max_length=120)
    chapter_id: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _validate_seg(self) -> ShortSegmentSpec:
        if self.end - self.start < 2.0:
            raise ValueError("Segment end must be at least 2.0 seconds after start.")
        if self.chapter_id is not None:
            self.chapter_id = validate_safe_id(self.chapter_id, "chapter id")
        return self


class ShortsProfileInfoOut(BaseModel):
    id: ShortsProfileName
    label: str
    min_clips: int
    max_clips: int
    scale_max_clips: int
    default_clips: int
    min_seconds: float
    max_seconds: float
    default_reframe: ShortsReframeModeName
    rollout_pacing: str
    strategy_summary: str


class PlannedShortOut(BaseModel):
    id: str
    title: str
    category: ShortsCategoryName
    category_label: str
    reason: str
    start: float
    end: float
    duration: float
    score: float
    section: str | None = None
    chapter_ids: list[str] = Field(default_factory=list)
    lyric_excerpt: str | None = None
    hook_text: str | None = None
    bar_count: int | None = None
    is_loop: bool = False
    rollout_day: int = 1
    segments: list[ShortSegmentOut] = Field(default_factory=list)


class SafeZoneWarningOut(BaseModel):
    platform: str
    platform_name: str
    edge: str
    inset_pct: float
    message: str


class ShortClipOut(PlannedShortOut):
    aspect_ratio: ShortsAspectRatioName
    reframe_mode: ShortsReframeModeName
    video_path: str
    thumbnail_path: str | None = None
    created_at: str
    crop_center_x: float | None = None
    crop_center_y: float | None = None
    face_detected: bool | None = None
    safe_zone_ok: bool | None = None
    safe_zone_warnings: list[SafeZoneWarningOut] = Field(default_factory=list)


class PlanShortsRequest(StrictSchema):
    clip_count: int | None = Field(default=None, ge=1, le=16)
    min_duration: float | None = Field(default=None, ge=5.0, le=59.0, allow_inf_nan=False)
    max_duration: float | None = Field(default=None, ge=5.0, le=59.0, allow_inf_nan=False)
    profile_override: ShortsProfileName | None = None
    source: ShortsSourceKindName = "auto"


class CustomShortClipSpec(StrictSchema):
    start: float = Field(ge=0.0, allow_inf_nan=False)
    end: float = Field(gt=0.0, allow_inf_nan=False)
    title: str = Field(min_length=1, max_length=160)
    category: ShortsCategoryName = "highlight"
    reason: str = Field(default="", max_length=400)
    section: str | None = Field(default=None, max_length=80)
    chapter_ids: list[str] = Field(default_factory=list, max_length=8)
    lyric_excerpt: str | None = Field(default=None, max_length=200)
    hook_text: str | None = Field(default=None, max_length=200)
    bar_count: int | None = Field(default=None, ge=1, le=128)
    is_loop: bool = False
    rollout_day: int = Field(default=1, ge=1, le=90)
    segments: list[ShortSegmentSpec] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def _validate_span(self) -> CustomShortClipSpec:
        if self.end - self.start < 2.0:
            raise ValueError("Clip end must be at least 2.0 seconds after start.")
        self.chapter_ids = [validate_safe_id(ch_id, "chapter id") for ch_id in self.chapter_ids]
        return self


class GenerateShortsRequest(PlanShortsRequest):
    aspect_ratio: ShortsAspectRatioName = "9:16"
    reframe_mode: ShortsReframeModeName | None = None
    clips: list[CustomShortClipSpec] | None = Field(default=None, min_length=1, max_length=16)


class ShortsPlanOut(BaseModel):
    source_kind: Literal["final_master", "draft_preview"]
    source_video_path: str
    source_duration: float
    profile: ShortsProfileInfoOut
    clips: list[PlannedShortOut] = Field(default_factory=list)


class ShortsStateOut(BaseModel):
    available: bool
    source_kind: Literal["final_master", "draft_preview"] | None = None
    source_video_path: str | None = None
    source_duration: float | None = None
    profile: ShortsProfileInfoOut | None = None
    aspect_ratio: ShortsAspectRatioName | None = None
    reframe_mode: ShortsReframeModeName | None = None
    generated_at: str | None = None
    clips: list[ShortClipOut] = Field(default_factory=list)
    crop_center_x: float | None = None
    crop_x_ratio: float | None = None
    face_detected: bool | None = None
    safe_zone_ok: bool | None = None
    safe_zone_warnings: list[SafeZoneWarningOut] = Field(default_factory=list)
    safe_zone_targets: list[str] = Field(default_factory=list)


class MergeOrDeleteShotRequest(StrictSchema):
    """Delete a shot and fold its duration into its preceding or following neighbor."""

    merge_into: Literal["prev", "next"] | None = None
