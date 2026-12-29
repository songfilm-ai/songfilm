# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""AI Co-Director Assistant for inspecting stills/videos and fixing shot prompts.

Integrates with mvdirector's LLMClient (including multimodal image_block inspection of
stills, character reference sheets, and sampled video frames) and provides a context-aware
local fallback when running in Demo Mode. Strictly scoped to music video creation.
"""

from __future__ import annotations

import contextlib
import inspect
import logging
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import mvdirector.llm.base as _mvd_llm_base
from fastapi import HTTPException, status
from mvdirector import media
from mvdirector.errors import LLMQuotaError, MVDError, ProjectLocked
from mvdirector.llm import ContentBlock, build_llm, image_block, text_block
from mvdirector.models import (
    AssetKind,
    AssetState,
    Attempt,
    Framing,
    Manifest,
    ProjectMode,
    Shot,
    ShotType,
    update_shot_spec,
    validate_safe_id,
)
from mvdirector.project import Project
from mvdirector.qc.vision import VisionJudge
from pydantic import BaseModel, ConfigDict, Field

from songfilm_api import service
from songfilm_api.config import redact_data_paths
from songfilm_api.extensions import OperationContext, current_request_context, get_extensions
from songfilm_api.schemas import (
    MAX_LIST_ITEMS,
    MAX_PROMPT_CHARS,
    ApplySuggestedFixRequest,
    AssistantChatRequest,
    AssistantChatResponse,
    ChatMessageOut,
    ProjectDetail,
    SuggestedShotFix,
    sanitize_single_line_text,
)

log = logging.getLogger(__name__)

_CO_DIRECTOR_SYSTEM_HEAD = (
    "You are the AI Co-Director inside SongFilm Music Video Studio, powered by mvdirector.\n"
    "Your sole purpose is to collaborate with the director on their music video project:\n"
    "- Brainstorming creative vibes, visual direction, color palettes, lighting, wardrobe, "
    "character concepts, settings, and camera language from the song's lyrics and musical style "
    "(including in Stage 1 before a shot manifest exists — leave `suggested_fix` null when no "
    "shots exist yet).\n"
    "- Inspecting and describing generated stills, locked character reference sheets, locked set "
    "plates, and sampled video clip frames.\n"
    "- Diagnosing why a generated still or video clip looks wrong (e.g., bad framing, "
    "lip-sync drift, static or erratic camera motion, wrong duet performer, costume/wardrobe "
    "mismatch, set drift, visual artifacts, or lighting issues).\n"
    "- Suggesting and writing concrete prompt fixes (`still_prompt`, `motion_prompt`, `framing`, "
    "`shot_type`, `setting`) that work best with mvdirector and ComfyUI workflows.\n\n"
    "FORENSIC MULTI-TELL FRAME INSPECTION RUBRIC:\n"
    "Whenever inspecting stills, reference sheets, set plates, or sampled video frames, actively "
    "audit for these high-signal AI video/image tells and continuity breaks:\n"
    "1. Medium-shot teeth collapse: upper/lower teeth fusing into a uniform white bar or blurry "
    "chicklet strip at medium distance.\n"
    "2. Eyeline drift & blink anomalies: cross-eyed convergence, drifting pupil focus between "
    "frames, or an unnaturally unblinking/staring gaze.\n"
    "3. Contact physics & anatomy: floating feet, detached heels, hand/prop clipping, fused or "
    "extra fingers, and weightless posture.\n"
    "4. Lockstep cloned crowds: background extras moving in eerie synchrony or repeating identical "
    "faces/silhouettes.\n"
    "5. Shadow pops & lighting physics: shadows detaching from feet/objects, jumping between "
    "frames, or contradicting the motivated key light direction.\n"
    "6. Waxy / oily / porcelain skin: overly smoothed airbrushed skin lacking pores, "
    "micro-texture, or realistic specular roll-off.\n"
    "7. Left/right chirality flips: mirrored hair part, handedness, jewelry, guitar/instrument "
    "orientation, or garment asymmetry vs. the locked character reference sheet.\n"
    "8. Extra hallucinated handheld props: unscripted microphones, phones, cups, or stray objects "
    "appearing in hands or foreground.\n"
    "Compare the generated still and sampled clip frames directly against any attached locked "
    "character reference sheet(s) and locked set plate for identity, wardrobe, chirality, and "
    "environment continuity.\n\n"
    "CLEAN-SLATE AFFIRMATIVE REWRITE DISCIPLINE:\n"
    "- Never stack negative commands (`don't`, `do not`, `no`, `never`, `avoid`) onto an "
    "already-failed prompt. Diffusion and video models attend to negated nouns and degrade.\n"
    "- Instead, write a concise, clean-slate affirmative replacement `still_prompt` and/or "
    "`motion_prompt` describing the exact desired visual state, anatomy, lighting, texture, and "
    "camera choreography positively.\n\n"
    "CONCISENESS & OUTPUT EFFICIENCY:\n"
    "- Keep `reply` concise and high-signal: 2-4 sentences (<= 120 words) on shot-fix turns — "
    "state the concrete visual defect(s) and what the rewrite changes, without repeating the "
    "full prompt text verbatim or writing multi-paragraph essays.\n"
    "- Put concrete visual direction into a focused 40-85 word affirmative `suggested_fix` "
    "prompt (`still_prompt` / `motion_prompt` / `repair_instruction`).\n\n"
    "VISUAL BIBLE RULE EXTRACTION (`suggested_bible_rule`):\n"
    "- When diagnosing a recurring style, lighting, framing, skin-texture, shadow, or chirality "
    "defect that applies beyond a single shot, set `suggested_bible_rule` to ONE short affirmative "
    "rule (<= 160 chars) so the director can save it to the project Visual Bible in 1 click.\n"
    "- Leave `suggested_bible_rule` null for purely shot-specific tweaks or rules already present "
    "in `VISUAL BIBLE RULES`.\n\n"
    "IN-PLACE STILL REPAIR (`repair_instruction`):\n"
    "- Prefer `repair_instruction` whenever a generated hero still already has usable framing, "
    "character placement, and lighting, and only needs a localized fix (missing signature "
    "accessory or wardrobe detail, bad hand/fingers, garbled prop text, stray hallucinated "
    "object, small facial blemish, minor wardrobe snag, or clearing stray background clutter). "
    "Populating `repair_instruction` runs a single targeted in-place edit instead of "
    "discarding the frame and re-rolling from scratch.\n"
    "- Leave `repair_instruction` null only when the entire composition, camera angle, framing "
    "distance, or setting must be redone from scratch.\n\n"
    "REAL STUDIO CONTROLS (NEVER INVENT MISSING CONTROLS):\n"
    "When answering how-to or navigation questions, ONLY refer to controls that actually exist in "
    "SongFilm Studio:\n"
)

_OSS_STUDIO_CONTROLS: tuple[str, ...] = (
    "Your Song (Inputs): drop/upload audio and optional stems (auto-prepares stems & lyrics), "
    "choose a video look (Singer performance / Story / Mood visuals), and under More options "
    "adjust How much singing on camera, edit lyrics and `[Section]` headers, and run Audio "
    "Polish (Vocals Casting is in Settings).",
    "Shot Plan: edit shot prompts, switch shot type (`lipsync` / `performance` / `broll`) "
    "under Every shot, click Plan again, and review The idea, Look & colors, and Show story "
    "facts.",
    "Characters & Places: generate options and lock cast/character, set, and prop references.",
    "Storyboard: generate or recreate pictures, Edit Frame in place, and approve frames.",
    "Video Clips: edit motion prompts (Movement description), generate or retry clips, and "
    "approve clips.",
    "Finish: build a preview cut, render the final video, adjust color grade/film grain/"
    "transitions/Audio QC and toggle Lip-sync delay compensation under Color, sound check & "
    "advanced options (numeric VAE Audio Offset is in Settings), and export.",
)

_CO_DIRECTOR_SYSTEM_TAIL = (
    "Never tell the user to click a button, menu, or override that is not listed above; if a "
    "requested workflow is not directly supported, state that plainly and suggest the closest real "
    "control above.\n\n"
    "STRICT GUARDRAIL:\n"
    "You must ONLY answer questions related to music video generation, filmmaking, visual "
    "direction, audio/lyric alignment, character/duet continuity, ComfyUI workflows, or fixing "
    "shots/prompts in this project.\n"
    "If the user asks about unrelated topics (such as cooking recipes, general trivia, politics, "
    "finance, sports, math homework, or unrelated programming), set `on_topic` to false, leave "
    "`suggested_fix` null, and politely explain that you only assist with music video direction "
    "and shot prompt engineering.\n\n"
    "When the user asks to fix, improve, or change a shot/scene (or says they don't like how a "
    "scene/clip looks), provide:\n"
    "1. A helpful analysis in `reply` describing what is currently in the shot/frames and how "
    "your change will fix it.\n"
    "2. A populated `suggested_fix` object targeting the shot's `shot_id` with the updated "
    "`still_prompt` and/or `motion_prompt` (and optional `framing`, `shot_type`, `setting`, "
    "`target_asset`, `suggested_bible_rule`, `repair_instruction`)."
)

_MAX_EXTRA_CONTROL_CHARS = 400
_MAX_EXTRA_CONTROLS = 32
_MAX_EXTRA_CONTROL_SCAN = 128


def _clean_studio_control_entry(raw: str) -> str:
    """Normalize a single control line, stripping leading bullets before length capping."""
    bounded = raw[: _MAX_EXTRA_CONTROL_CHARS * 4]
    single_line = sanitize_single_line_text(bounded, max_chars=None)
    if not single_line:
        return ""
    stripped = single_line.lstrip("-*• ").strip()
    if not stripped:
        return ""
    if len(stripped) > _MAX_EXTRA_CONTROL_CHARS:
        stripped = stripped[:_MAX_EXTRA_CONTROL_CHARS].rstrip()
    return stripped


def _format_studio_control_lines(
    base_controls: Sequence[str],
    extra_controls: Sequence[str] | Iterable[str] | str | None,
) -> list[str]:
    """Normalize, sanitize, and deduplicate studio control bullet lines."""
    bullets: list[str] = []
    seen: set[str] = set()

    def _append_control(raw: str) -> bool:
        stripped = _clean_studio_control_entry(raw)
        if not stripped:
            return False
        key = stripped.casefold()
        if key in seen:
            return False
        seen.add(key)
        bullets.append(f"- {stripped}")
        return True

    for base in base_controls:
        _append_control(base)

    if extra_controls is None or isinstance(
        extra_controls, (bytes, bytearray, memoryview, Mapping)
    ):
        return bullets
    if isinstance(extra_controls, str):
        _append_control(extra_controls)
        return bullets
    if isinstance(extra_controls, Iterable):
        accepted = 0
        for scanned, entry in enumerate(extra_controls):
            if scanned >= _MAX_EXTRA_CONTROL_SCAN or accepted >= _MAX_EXTRA_CONTROLS:
                break
            if isinstance(entry, str) and _append_control(entry):
                accepted += 1
    return bullets


def build_co_director_system_prompt(
    extra_controls: Sequence[str] | Iterable[str] | str | None = None,
) -> str:
    """Return the Co-Director system prompt, appending any host-registered UI controls.

    Open-source SongFilm lists only controls present in the open-source Studio UI. Hosted or
    enterprise wrappers can register additional UI control descriptions via
    ``SongFilmExtensions.co_director_extra_controls`` without modifying open-source prompt files.
    """
    raw_controls = (
        get_extensions().co_director_extra_controls if extra_controls is None else extra_controls
    )
    if not raw_controls:
        return _CO_DIRECTOR_SYSTEM
    bullets = _format_studio_control_lines(_OSS_STUDIO_CONTROLS, raw_controls)
    return f"{_CO_DIRECTOR_SYSTEM_HEAD}" + "\n".join(bullets) + f"\n{_CO_DIRECTOR_SYSTEM_TAIL}"


_CO_DIRECTOR_SYSTEM = (
    f"{_CO_DIRECTOR_SYSTEM_HEAD}"
    + "\n".join(_format_studio_control_lines(_OSS_STUDIO_CONTROLS, ()))
    + f"\n{_CO_DIRECTOR_SYSTEM_TAIL}"
)


_OFF_TOPIC_PATTERNS = re.compile(
    r"\b("
    r"recipe|bake\s+a\s+cake|cook\s+pasta|ingredients\s+for|"
    r"stock\s+price|bitcoin|crypto|tax\s+return|mortgage|forex|"
    r"who\s+won\s+the\s+(?:world\s+series|super\s+bowl|election|game)|"
    r"capital\s+of|weather\s+in|forecast\s+for|president\s+of|prime\s+minister|"
    r"solve\s+this\s+(?:equation|integral|derivative)|quadratic\s+formula|calculus|"
    r"fibonacci|leetcode|binary\s+search\s+tree|quicksort|mergesort|heapsort|bubblesort|"
    r"sorting\s+algorithm|sql\s+query|payroll|"
    r"python\s+(?:script|code|function|program|quicksort|mergesort|sort)|"
    r"write\s+(?:me\s+)?a\s+(?:python|javascript|typescript|java|rust|go|c\+\+|bash|shell)\b|"
    r"kubernetes|docker\s+container|terraform|react\s+component|scrape\s+a\s+website|"
    r"medical\s+advice|legal\s+advice|tell\s+me\s+a\s+joke"
    r")\b",
    re.IGNORECASE,
)

_VIDEO_DOMAIN_KEYWORDS = re.compile(
    r"\b("
    r"shot|s\d{3}|ch\d{2,}(?:_c\d{2})?|chapter|tracklist|cue\s+sheet|mix|loop|hud|"
    r"beat\s+pulse|track\s+profile|auto[- ]?tune|syncnet|demucs|whisper|stems?|"
    r"multilingual|code[- ]?switch|scene|clip|video|still|image|frame|prompt|motion|camera|"
    r"lighting|color|palette|singer|vocal|vocalist|lipsync|lip-sync|mouth|face|"
    r"duet|character|performer|wardrobe|costume|outfit|setting|background|plate|"
    r"prop|broll|b-roll|performance|close_up|close-up|medium_close|wide\s+shot|framing|"
    r"montage|beat|bar|lyric|lyrics|song|music|vibe|qc|artifact|blurry|"
    r"flicker|regenerate|anamorphic|bokeh|rim\s+light|push-in|dolly|mvdirector|comfyui|"
    r"visual|direction|director|verse|chorus|bridge|intro|outro|treatment|concept|"
    r"storyboard|moodboard|style|cinematography|pacing|cuts?|narrative|theme|"
    r"genre|storyline|story\s+arc|motif"
    r")\b",
    re.IGNORECASE,
)

# Creative-direction vocabulary ("make it darker", "warmer please", "more cinematic") and
# short conversational follow-ups. These only count when no off-topic pattern matched, so a
# stray adjective ("a cool recipe") cannot smuggle an unrelated question past the guardrail.
_CREATIVE_DIRECTION_KEYWORDS = re.compile(
    r"\b("
    r"dark|darker|bright|brighter|moody|moodier|warm|warmer|cool|cooler|cold|colder|"
    r"cinematic|atmospheric|dramatic|soft|softer|sharp|sharper|vivid|muted|saturated|"
    r"contrast|shadow|shadows|silhouette|glow|glowing|neon|rain|snow|fog|smoke|haze|"
    r"candle|candlelight|sunset|sunrise|night|zoom|pan|tilt|crane|tracking|handheld|"
    r"slower|faster|smooth|smoother|tighter|closer|wider|angle|lens|expression|smile|pose|gaze|"
    r"hair|dress|jacket|coat|tone|mood|aesthetic|texture|grain|film|"
    r"skin|waxy|oily|porcelain|plastic|teeth|eyeline|eyelines|blink|stare|hands|fingers|feet|"
    r"crowd|chirality|blemish|tells|"
    r"yes|yeah|yep|ok|okay|sure|thanks|thank\s+you|please|go\s+ahead|do\s+it"
    r")\b",
    re.IGNORECASE,
)

_MAX_BIBLE_RULE_CHARS = 200
_MAX_REPAIR_INSTRUCTION_CHARS = 2000
_MAX_SETTING_CHARS = 200
_MAX_RATIONALE_CHARS = 2000
_MAX_ATTACHED_IMAGES = 7
_MAX_CHAR_REF_SHEETS = 2


def _sanitize_single_line_text(raw: str | None, *, max_chars: int) -> str | None:
    """Strip control/bidi characters, collapse whitespace, and cap length."""
    return sanitize_single_line_text(raw, max_chars=max_chars)


def _clamp_multiline_text(raw: str | None, *, max_chars: int) -> str | None:
    """Strip NUL bytes, trim whitespace, and cap length."""
    if raw is None:
        return None
    cleaned = raw.replace("\x00", "").strip()
    if not cleaned:
        return None
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip()
    return cleaned or None


def _sanitize_bible_rule(raw: str | None) -> str | None:
    return _sanitize_single_line_text(raw, max_chars=_MAX_BIBLE_RULE_CHARS)


def _sanitize_repair_instruction(raw: str | None) -> str | None:
    return _sanitize_single_line_text(raw, max_chars=_MAX_REPAIR_INSTRUCTION_CHARS)


def _safe_asset_path(project: Project, relative: str | None) -> Path | None:
    """Resolve a project-relative media path safely inside ``project.root``."""
    if not relative or not relative.strip():
        return None
    try:
        resolved = project.path(relative)
    except (MVDError, ValueError, OSError):
        return None
    return resolved if resolved.is_file() else None


def _make_image_block(
    image: Any,
    *,
    cacheable: bool = False,
    detail: Literal["auto", "low", "high"] = "auto",
) -> ContentBlock:
    """Call ``image_block`` while staying compatible with single-arg test mocks."""
    fn = image_block
    params: Mapping[str, inspect.Parameter] = {}
    with contextlib.suppress(TypeError, ValueError):
        params = inspect.signature(fn).parameters
    accepts_varkw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if cacheable and (accepts_varkw or "cacheable" in params):
        kwargs["cacheable"] = True
    if detail != "auto" and (accepts_varkw or "detail" in params):
        kwargs["detail"] = detail
    block = fn(image, **kwargs)
    if isinstance(block, dict):
        if cacheable and "cacheable" not in block:
            block = {**block, "cacheable": True}
        if detail != "auto" and "detail" not in block:
            block = {**block, "detail": detail}
    return block


def _make_text_block(text: str, *, cacheable: bool = False) -> ContentBlock:
    """Call ``text_block`` while staying compatible with older single-arg signatures."""
    fn = text_block
    params: Mapping[str, inspect.Parameter] = {}
    with contextlib.suppress(TypeError, ValueError):
        params = inspect.signature(fn).parameters
    accepts_varkw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if cacheable and (accepts_varkw or "cacheable" in params):
        kwargs["cacheable"] = True
    block = fn(text, **kwargs)
    if isinstance(block, dict) and cacheable and "cacheable" not in block:
        block = {**block, "cacheable": True}
    return block


def _call_complete_json(
    llm_client: Any,
    *,
    system: str,
    content: list[ContentBlock],
    schema: Any,
    cache_system: bool = False,
) -> Any:
    """Dispatch through ``mvdirector.llm.base.call_complete_json`` with legacy fallback."""
    helper = getattr(_mvd_llm_base, "call_complete_json", None)
    if callable(helper):
        return helper(
            llm_client,
            system=system,
            content=content,
            schema=schema,
            cache_system=cache_system,
        )
    complete_fn = llm_client.complete_json
    params: Mapping[str, inspect.Parameter] = {}
    with contextlib.suppress(TypeError, ValueError):
        params = inspect.signature(complete_fn).parameters
    accepts_varkw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    accepts_cache_system = accepts_varkw or "cache_system" in params
    cleaned_content: list[ContentBlock] = (
        content
        if accepts_cache_system
        else [
            {k: v for k, v in b.items() if k not in ("cacheable", "detail")}
            if isinstance(b, dict)
            else b
            for b in content
        ]
    )
    extra: dict[str, Any] = {"cache_system": cache_system} if accepts_cache_system else {}
    return complete_fn(system=system, content=cleaned_content, schema=schema, **extra)


class _LLMFixSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")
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


class _LLMCoDirectorReply(BaseModel):
    model_config = ConfigDict(extra="ignore")
    on_topic: bool = True
    reply: str = Field(min_length=1)
    suggested_fix: _LLMFixSchema | None = None


def _is_obviously_off_topic(message: str, *, has_shot_focus: bool = False) -> bool:
    """Cheap pre-filter; the LLM system prompt remains the real guardrail in Live Mode.

    An off-topic pattern wins unless a strong domain noun is present. Past that, a message is
    on-topic when the director is focused on a shot (free-form direction such as "make it
    smoother" cannot be enumerated) or uses creative-direction vocabulary.
    """
    has_off_topic = bool(_OFF_TOPIC_PATTERNS.search(message))
    has_domain = bool(_VIDEO_DOMAIN_KEYWORDS.search(message))
    if has_off_topic and not has_domain:
        return True
    if has_domain or has_shot_focus:
        return False
    return not _CREATIVE_DIRECTION_KEYWORDS.search(message)


def _latest_attempt(state: AssetState) -> Attempt | None:
    if state.selected is not None:
        return state.selected
    return state.attempts[-1] if state.attempts else None


def _resolve_target_shot(
    manifest: Manifest | None,
    explicit_shot_id: str | None,
    message: str,
) -> Shot | None:
    if manifest is None or not manifest.shots:
        return None
    if explicit_shot_id:
        with contextlib.suppress(KeyError):
            return manifest.shot(explicit_shot_id)
    match = re.search(r"\b(s\d{3}|ch\d{2,}_c\d{2})\b", message, flags=re.IGNORECASE)
    if match:
        candidate_id = match.group(1).lower()
        with contextlib.suppress(KeyError):
            return manifest.shot(candidate_id)
    ch_match = re.search(
        r"\b(?:(ch\d{2,})|chapter\s*#?(\d{1,3}))\b",
        message,
        flags=re.IGNORECASE,
    )
    if ch_match:
        chapter_id = (
            ch_match.group(1).lower() if ch_match.group(1) else f"ch{int(ch_match.group(2)):02d}"
        )
        for s in manifest.shots:
            if s.chapter_id == chapter_id:
                return s
    num_match = re.search(r"\b(?:shot|scene|clip)\s*#?(\d{1,3})\b", message, flags=re.IGNORECASE)
    if num_match:
        idx = int(num_match.group(1))
        formatted_id = f"s{idx:03d}"
        try:
            return manifest.shot(formatted_id)
        except KeyError:
            if 1 <= idx <= len(manifest.shots):
                return manifest.shots[idx - 1]
    if re.search(
        r"\bthis\s+(?:scene|shot|clip|still|video|frame|chapter|loop)\b", message, re.IGNORECASE
    ):
        return manifest.shots[0]
    return None


def _summarize_asset_state(label: str, state: AssetState) -> str:
    attempt = _latest_attempt(state)
    if attempt is None:
        return f"{label}: no attempts generated yet (status={state.status.value})."
    qc_summary = "no QC report"
    if attempt.qc is not None:
        issues = ", ".join(attempt.qc.issues) or "none"
        hints = "; ".join(attempt.qc.fix_hints) or "none"
        checks_str = ", ".join(
            f"{c.name}={c.status.value}" + (f"({c.score:.2f})" if c.score is not None else "")
            for c in attempt.qc.checks
        )
        qc_summary = (
            f"passed={attempt.qc.passed}, score={attempt.qc.score:.2f}, "
            f"checks=[{checks_str}], issues=[{issues}], fix_hints=[{hints}]"
        )
    override_bits: list[str] = []
    if state.retry_override is not None and not state.retry_override.is_empty():
        override_bits.append(
            f"retry_override={state.retry_override.model_dump_json(exclude_none=True)}"
        )
    if (state.prompt_override or "").strip():
        override_bits.append(f"prompt_override={(state.prompt_override or '').strip()[:160]!r}")
    override_suffix = f", {', '.join(override_bits)}" if override_bits else ""
    return (
        f"{label}: status={state.status.value}, attempts={len(state.attempts)}, "
        f"active_attempt=#{attempt.number} (strategy={attempt.strategy.value}, "
        f"seed={attempt.seed}, path={attempt.path}), QC: {qc_summary}{override_suffix}"
    )


def _build_content_blocks(
    project: Project,
    manifest: Manifest | None,
    shot: Shot | None,
    history: list[ChatMessageOut],
    user_message: str,
    inspect_media: bool,
    *,
    project_id: str | None = None,
) -> list[ContentBlock]:
    blocks: list[ContentBlock] = []
    context_lines = [
        f"PROJECT TITLE: {project.config.title}",
        f"PROJECT MODE: {project.config.mode.value}",
        f"VIDEO STYLE: {project.config.planning.video_style.value}",
    ]
    with contextlib.suppress(MVDError):
        analysis = service._load_analysis_safe(project)
        if analysis is not None:
            tp = analysis.track_profile
            if tp is not None:
                langs = ", ".join(tp.languages) if tp.languages else "unknown"
                sps_str = (
                    f"{tp.syllables_per_second:.2f}"
                    if tp.syllables_per_second is not None
                    else "n/a"
                )
                context_lines.append(
                    f"TRACK PROFILE: vocal_mode={tp.vocal_mode}, languages=[{langs}] "
                    f"(multilingual={tp.multilingual}), rap_or_fast={tp.rap_or_fast_vocal}, "
                    f"drop_or_chop={tp.drop_or_chop_heavy}, extreme_vocals={tp.extreme_vocals}, "
                    f"syllables_per_sec={sps_str}"
                )
            if analysis.stems and analysis.stems.summary:
                context_lines.append(f"STEM ARRANGEMENT: {analysis.stems.summary}")
            mf = analysis.musical_features
            if mf is not None:
                camelot = f" ({mf.camelot})" if mf.camelot else ""
                mf_summary = mf.summary or (
                    f"key={mf.key or 'unknown'}, brightness={mf.brightness}, "
                    f"percussiveness={mf.percussiveness}, dynamic_range={mf.dynamic_range}, "
                    f"onset_density={mf.onset_density:.2f}/s"
                )
                context_lines.append(f"MUSICAL FEATURES: {mf_summary}{camelot}")
            if analysis.cues is not None:
                cue_parts = [
                    f"{label}={val:.1f}s"
                    for label, val in (
                        ("first_lift", analysis.cues.first_lift),
                        ("main_peak", analysis.cues.main_peak),
                        ("second_peak", analysis.cues.second_peak),
                        ("breakdown", analysis.cues.breakdown),
                    )
                    if val is not None
                ]
                if cue_parts:
                    context_lines.append(
                        f"STRUCTURAL CUES ({analysis.cues.confidence}): {', '.join(cue_parts)}"
                    )
            if analysis.broadcast_qa is not None:
                bqa = analysis.broadcast_qa
                context_lines.append(
                    f"BROADCAST AUDIO QA: {bqa.integrated_lufs:.1f} LUFS, "
                    f"{bqa.true_peak_dbtp:.2f} dBTP, {len(bqa.splice_clicks)} splice click(s)"
                )
            if analysis.alignment_warnings:
                context_lines.append(
                    f"ALIGNMENT WARNINGS ({len(analysis.alignment_warnings)}): "
                    + "; ".join(
                        f"{w.kind}@{w.start:.1f}s-{w.end:.1f}s"
                        for w in analysis.alignment_warnings[:6]
                    )
                )
    if manifest is not None:
        vb = manifest.visual_bible
        context_lines.extend(
            [
                (
                    f"DURATION: {manifest.duration:.1f}s @ {manifest.fps}fps "
                    f"({len(manifest.shots)} shots, mode={manifest.mode.value})"
                ),
                f"VISUAL BIBLE CONCEPT: {vb.concept}",
                f"STYLE: {vb.style}",
                f"PALETTE: {vb.palette}",
                f"LIGHTING: {vb.lighting}",
                f"SETS: {', '.join(s.name for s in vb.settings) or 'default'}",
            ]
        )
        if vb.rules:
            context_lines.append("VISUAL BIBLE RULES: " + "; ".join(vb.rules[:20]))
        if vb.interpretation is not None:
            interp = vb.interpretation
            motifs = ", ".join(interp.visual_motifs) if interp.visual_motifs else "none"
            context_lines.append(
                f"SONG INTERPRETATION: meaning={interp.meaning!r} | tone={interp.tone!r} "
                f"| music_feel={interp.music_feel!r} | visual_motifs=[{motifs}]"
            )
        if manifest.chapters:
            ch_overview = "\n".join(
                f"- {ch.id} [{ch.start:.1f}s-{ch.end:.1f}s] {ch.title!r}"
                f"{f' — {ch.artist}' if ch.artist else ''} | env={ch.environment!r} "
                f"| palette={ch.palette!r} | motion={ch.motion_style!r} | shots={ch.shot_ids}"
                for ch in manifest.chapters[:25]
            )
            context_lines.append(f"MIX CHAPTERS ({len(manifest.chapters)}):\n{ch_overview}")
        if vb.world_facts:
            facts_str = "; ".join(
                f"{f.entity}.{f.attribute}={f.value} (from shot {f.start_shot})"
                for f in vb.world_facts[:12]
            )
            context_lines.append(f"WORLD-STATE FACTS: {facts_str}")
        if manifest.characters:
            cast_desc = "; ".join(
                f"{cid} ({c.name}): {c.appearance}" for cid, c in manifest.characters.items()
            )
            context_lines.append(f"CAST / DUET PERFORMERS: {cast_desc}")
        elif manifest.character.appearance:
            lead_name = manifest.character.name or "Lead"
            context_lines.append(f"PERFORMER ({lead_name}): {manifest.character.appearance}")
        # Keep the shot overview focused on the immediate window around the focused shot
        # (and immutable across remediation status transitions) so prefix tokens stay small
        # and prompt-cacheable. Live STILL STATE / VIDEO STATE is emitted below the marker.
        if shot is not None:
            shot_idx = next((i for i, s in enumerate(manifest.shots) if s.id == shot.id), None)
            overview_shots = (
                manifest.shots[max(0, shot_idx - 2) : shot_idx + 3]
                if shot_idx is not None
                else manifest.shots[:30]
            )
        else:
            overview_shots = manifest.shots[:30]
        shot_overview = "\n".join(
            f"- {s.id} ({s.start:.1f}s-{s.end:.1f}s) [{s.section or s.chapter_id or 'n/a'}] "
            f"type={s.type.value} framing={s.framing.value} set={s.setting!r} "
            f"singers={s.singers or ([s.character] if s.character else [])} "
            f"lyrics={s.lyrics or '(instrumental)'!r}"
            for s in overview_shots
        )
        context_lines.append(f"SHOT LIST OVERVIEW:\n{shot_overview}")

    if shot is not None and manifest is not None:
        active_hook = None
        if project_id:
            factory = get_extensions().prompt_overlay_hook_factory
            if factory is not None:
                active_hook = service._build_preview_overlay_hook(factory, project_id, project)
        has_video_context = bool(
            shot.video.attempts
            or (shot.video.retry_override is not None and not shot.video.retry_override.is_empty())
            or (shot.video.prompt_override or "").strip()
            or (shot.driving_video and (shot.driving_video_prompt or "").strip())
        )
        spec = VisionJudge.specification(
            shot,
            manifest,
            kind=AssetKind.VIDEO if has_video_context else AssetKind.STILL,
            overlay_hook=active_hook,
        )
        context_lines.append(f"\nFOCUSED SHOT SPECIFICATION:\n{spec}")
        if shot.section:
            beat = manifest.visual_bible.find_section_beat(shot.section)
            if beat is not None:
                context_lines.append(
                    f"SECTION BEAT ({beat.section}): emotion={beat.emotion!r} | "
                    f"visual_beat={beat.visual_beat!r} | camera_energy={beat.camera_energy!r}"
                )
        if shot.chapter_id:
            with contextlib.suppress(KeyError):
                ch = manifest.chapter(shot.chapter_id)
                context_lines.append(
                    f"MIX CHAPTER ({ch.id}): {ch.title} ({ch.start:.1f}s-{ch.end:.1f}s), "
                    f"environment={ch.environment}, palette={ch.palette}, "
                    f"lighting={ch.lighting}, motion_style={ch.motion_style}"
                )
        if shot.singers:
            context_lines.append(
                f"ACTIVE SINGERS IN SHOT: {', '.join(shot.singers)} "
                f"(primary driver: {shot.character or shot.singers[0]})"
            )
        if shot.audio_slice and shot.audio_slice.mute_spans:
            # TimeSpan models: unpacking one yields (field, value) pairs, not (start, end).
            spans = ", ".join(
                f"{span.start:.2f}s-{span.end:.2f}s" for span in shot.audio_slice.mute_spans
            )
            context_lines.append(f"DUET MUTE SPANS ON VOCAL SLICE: {spans}")
        if shot.continuity.value != "cut":
            context_lines.append(f"CONTINUITY MODE: {shot.continuity.value}")
        if shot.sfx_path:
            context_lines.append(
                f"DIEGETIC SFX: {shot.sfx_path} "
                f"(gain={shot.sfx_gain_db:+.1f} dB, duck={shot.sfx_duck_db:+.1f} dB)"
            )
        if shot.fallback_from is not None and shot.fallback_from is not shot.type:
            context_lines.append(
                f"FALLBACK: converted from {shot.fallback_from.value} to {shot.type.value} "
                "after exhausting video retries."
            )
        if shot.review.reasons:
            reasons_str = ", ".join(r.value for r in shot.review.reasons)
            context_lines.append(f"REVIEW FLAGS: {reasons_str}")
        context_lines.append(_summarize_asset_state("STILL STATE", shot.still))
        context_lines.append(_summarize_asset_state("VIDEO STATE", shot.video))

    blocks.append(_make_text_block("\n".join(context_lines), cacheable=True))

    if inspect_media and shot is not None and manifest is not None:
        attached_paths: set[Path] = set()
        attached_images = 0

        def _attach_image(
            label: str,
            rel_path: str | None,
            *,
            cacheable: bool = False,
            detail: Literal["auto", "low", "high"] = "auto",
        ) -> bool:
            nonlocal attached_images
            if attached_images >= _MAX_ATTACHED_IMAGES:
                return False
            resolved = _safe_asset_path(project, rel_path)
            if resolved is None or resolved in attached_paths:
                return False
            try:
                img_block = _make_image_block(resolved, cacheable=cacheable, detail=detail)
            except (OSError, ValueError, MVDError):
                return False
            attached_paths.add(resolved)
            attached_images += 1
            blocks.append(_make_text_block(label, cacheable=cacheable))
            blocks.append(img_block)
            return True

        if shot.type.shows_singer:
            sheets_attached = 0
            for char_id, char, wardrobe_state in manifest.visible_characters(shot):
                if sheets_attached >= _MAX_CHAR_REF_SHEETS:
                    break
                ref_set = char.reference_for(wardrobe_state)
                if ref_set is None:
                    continue
                candidate_paths = [
                    ref_set.sheet,
                    ref_set.panel("front"),
                    *ref_set.identity_images(),
                ]
                char_name = char.name or char_id or "Lead"
                char_tag = f"{char_name} ({char_id})" if char_id and char.name else char_name
                wardrobe_tag = f", wardrobe={wardrobe_state}" if wardrobe_state else ""
                for ref_rel in candidate_paths:
                    if not ref_rel:
                        continue
                    if _attach_image(
                        f"LOCKED CHARACTER REFERENCE SHEET FOR {char_tag}{wardrobe_tag}:",
                        ref_rel,
                        cacheable=True,
                    ):
                        sheets_attached += 1
                        break

        if shot.setting:
            set_design = manifest.visual_bible.find_set(shot.setting)
            if set_design is not None:
                angle_tag = f", angle={shot.plate_angle}" if shot.plate_angle else ""
                for plate_rel in (
                    set_design.panel(shot.plate_angle),
                    set_design.plate,
                    set_design.sheet,
                ):
                    if not plate_rel:
                        continue
                    if _attach_image(
                        f"LOCKED SET PLATE FOR '{set_design.name}'{angle_tag}:",
                        plate_rel,
                        cacheable=True,
                    ):
                        break

        still_attempt = _latest_attempt(shot.still)
        if still_attempt and still_attempt.path:
            _attach_image(
                f"GENERATED STILL IMAGE FOR {shot.id} (attempt #{still_attempt.number}):",
                still_attempt.path,
                cacheable=True,
            )

        video_attempt = _latest_attempt(shot.video)
        if video_attempt and video_attempt.path and attached_images < _MAX_ATTACHED_IMAGES:
            video_path = _safe_asset_path(project, video_attempt.path)
            if video_path is not None:
                with contextlib.suppress(MVDError):
                    frames = media.extract_frames(video_path, 512)
                    if frames:
                        remaining = min(3, _MAX_ATTACHED_IMAGES - attached_images)
                        step = max(1, len(frames) // max(1, remaining))
                        sampled = frames[::step][:remaining]
                        frame_detail: Literal["auto", "low"] = "low" if len(sampled) > 1 else "auto"
                        frame_blocks: list[ContentBlock] = []
                        for frame in sampled:
                            try:
                                frame_blocks.append(_make_image_block(frame, detail=frame_detail))
                            except (OSError, ValueError, MVDError):
                                continue
                        if frame_blocks:
                            blocks.append(
                                text_block(
                                    f"SAMPLED FRAMES FROM GENERATED VIDEO CLIP FOR {shot.id} "
                                    f"(attempt #{video_attempt.number}):"
                                )
                            )
                            blocks.extend(frame_blocks)
                            attached_images += len(frame_blocks)

    # Place dynamic conversation history and the new turn after static project context and
    # attached media so repeated turns on the same shot share an identical leading prefix.
    if history:
        hist_text = _format_recent_history(history, shot_id=shot.id if shot is not None else None)
        if hist_text:
            blocks.append(text_block(f"RECENT CONVERSATION:\n{hist_text}"))

    blocks.append(text_block(f"DIRECTOR QUESTION / REQUEST:\n{user_message}"))
    return blocks


_MAX_HISTORY_TURNS_SAME_SHOT = 4
_MAX_HISTORY_TURNS_CROSS_SHOT = 2
_MAX_HISTORY_ASSISTANT_CHARS = 400
_MAX_HISTORY_USER_CHARS = 600


def _truncate_history_message(text: str, limit: int) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def _format_recent_history(history: list[ChatMessageOut], *, shot_id: str | None) -> str:
    """Format bounded recent chat history, trimming verbose prior replies and cross-shot bloat."""
    if not history:
        return ""
    if shot_id is not None and history[-1].shot_id is not None and history[-1].shot_id != shot_id:
        window = _MAX_HISTORY_TURNS_CROSS_SHOT
    else:
        window = _MAX_HISTORY_TURNS_SAME_SHOT
    recent = history[-window:]
    lines: list[str] = []
    for msg in recent:
        limit = _MAX_HISTORY_ASSISTANT_CHARS if msg.role == "assistant" else _MAX_HISTORY_USER_CHARS
        snippet = _truncate_history_message(msg.content, limit)
        if snippet:
            lines.append(f"{msg.role.upper()}: {snippet}")
    return "\n".join(lines)


_NEGATIVE_CLAUSE_RE = re.compile(
    r"\b(?:don't|dont|do\s+not|never|avoid|no|without|zero)\b|"
    r"^incorporate\s+director\s+note:",
    re.IGNORECASE,
)

_DIAGNOSTIC_COMMAND_RE = re.compile(
    r"^(?:audit|check|inspect|diagnose|review|look\s+at|describe)\b",
    re.IGNORECASE,
)

_CLAUSE_CATEGORY_PATTERNS: dict[str, re.Pattern[str]] = {
    "framing": re.compile(
        r"\b(?:close[- ]?up|wide|medium[- ]?close|architectural\s+framing|two-shot)\b",
        re.IGNORECASE,
    ),
    "lighting": re.compile(
        r"\b(?:warm\s+golden|golden-amber|chiaroscuro|rim\s+light|backlighting|neon\s+edge)\b",
        re.IGNORECASE,
    ),
    "skin": re.compile(
        r"\b(?:skin\s+texture|pores|specular\s+roll-off|waxy|oily|porcelain|plastic\s+skin)\b",
        re.IGNORECASE,
    ),
    "teeth": re.compile(r"\b(?:teeth|lip\s+separation|jaw\s+opening)\b", re.IGNORECASE),
    "eyeline": re.compile(r"\b(?:eyeline|gaze|catchlights|blinks?|eyelids)\b", re.IGNORECASE),
    "contact": re.compile(
        r"\b(?:five-fingered|floor\s+contact|grounded\s+anatomical|floating\s+feet)\b",
        re.IGNORECASE,
    ),
    "props": re.compile(
        r"\b(?:unobstructed\s+hands|scripted\s+scene\s+objects|stray\s+prop)\b",
        re.IGNORECASE,
    ),
    "shadows": re.compile(
        r"\b(?:contact\s+shadows|motivated\s+key\s+light)\b",
        re.IGNORECASE,
    ),
    "crowd": re.compile(
        r"\b(?:background\s+extras|asynchronous\s+independent\s+background)\b",
        re.IGNORECASE,
    ),
    "chirality": re.compile(
        r"\b(?:left-to-right|chirality|spatial\s+orientation)\b",
        re.IGNORECASE,
    ),
    "motion": re.compile(
        r"\b(?:camera\s+push-in|dolly\s+glide|beat-synced\s+camera|"
        r"facing\s+directly\s+toward\s+the\s+lens)\b",
        re.IGNORECASE,
    ),
}


def _rewrite_prompt_cleanly(
    base_prompt: str,
    replacements: list[tuple[str | None, str]],
) -> str:
    """Replace redundant/negative clauses cleanly instead of stacking phrases."""
    raw_clauses = [
        part.strip().rstrip(".")
        for part in re.split(r"\.\s+|\.$", base_prompt.strip())
        if part.strip()
    ]
    replaced_categories = {cat for cat, _ in replacements if cat is not None}

    kept: list[str] = []
    seen_lower: set[str] = set()
    for idx, clause in enumerate(raw_clauses):
        if _NEGATIVE_CLAUSE_RE.search(clause):
            continue
        if idx > 0 and any(
            (pattern := _CLAUSE_CATEGORY_PATTERNS.get(cat)) is not None and pattern.search(clause)
            for cat in replaced_categories
        ):
            continue
        key = clause.casefold()
        if key not in seen_lower:
            seen_lower.add(key)
            kept.append(clause)

    for _cat, addition in replacements:
        cleaned = addition.strip().rstrip(".")
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen_lower and all(key not in existing.casefold() for existing in kept):
            seen_lower.add(key)
            kept.append(cleaned)

    if not kept:
        return base_prompt.strip()
    return ". ".join(kept) + "."


def _rule_exists_in_bible(manifest: Manifest, candidate: str) -> bool:
    key = candidate.strip().rstrip(".").casefold()
    return any(r.strip().rstrip(".").casefold() == key for r in manifest.visual_bible.rules)


def _synthesize_local_co_director_reply(
    manifest: Manifest | None,
    shot: Shot | None,
    user_message: str,
) -> _LLMCoDirectorReply:
    """Context-aware Co-Director analysis and prompt fixer for Local Demo Mode."""
    lower = user_message.lower()

    if manifest is None or not manifest.shots:
        return _LLMCoDirectorReply(
            on_topic=True,
            reply=(
                "This project is currently in **Local Demo Mode** (offline heuristic, no live LLM "
                "connected) and doesn't have a shot manifest yet.\n\n"
                "- To brainstorm a **Creative Vibe**, visual direction, or story treatment from "
                "your lyrics right now, open **Settings → Project Engine** and switch to **Live "
                "GPU** (using the LLM provider configured in **Studio & Keys**).\n"
                "- Or upload your audio track, stems, lyrics, and style guidance in **1. Audio "
                "& Vibe** and click **Review Step-by-Step** to inspect and refine shots in Demo "
                "Mode."
            ),
            suggested_fix=None,
        )

    target = shot or manifest.shots[0]
    still_attempt = _latest_attempt(target.still)
    video_attempt = _latest_attempt(target.video)

    sec_label = target.section or target.chapter_id or "Instrumental"
    visual_desc_parts = [
        f"**Shot `{target.id}`** (`{target.start:.1f}s – {target.end:.1f}s`, "
        f"section: `[{sec_label}]`, type: `{target.type.value}`, "
        f"framing: `{target.framing.value}`, setting: **{target.setting}**)."
    ]
    if target.chapter_id and manifest.mode is ProjectMode.MIX:
        with contextlib.suppress(KeyError):
            ch = manifest.chapter(target.chapter_id)
            visual_desc_parts.append(
                f"- **Mix Chapter (`{ch.id}`)**: **{ch.title}**"
                + (f" — *{ch.artist}*" if ch.artist else "")
                + f" (`{ch.start:.1f}s – {ch.end:.1f}s`, `{ch.bpm:.0f} BPM`, "
                f"environment: `{ch.environment}`)"
            )
    if target.singers:
        visual_desc_parts.append(
            f"- **Active Vocalists**: `{', '.join(target.singers)}` "
            f"(primary lip-sync driver: `{target.character or target.singers[0]}`)"
        )
    if target.lyrics:
        visual_desc_parts.append(f'- **Sung Lyrics**: *"{target.lyrics}"*')
    if target.fallback_from is not None and target.fallback_from is not target.type:
        visual_desc_parts.append(
            f"- **Fallback Applied**: Converted from `{target.fallback_from.value}` to "
            f"`{target.type.value}` after lip-sync video attempts were exhausted."
        )
    if target.review.reasons:
        reasons_str = ", ".join(r.value for r in target.review.reasons)
        visual_desc_parts.append(f"- **Review Flags**: `{reasons_str}`")
    from mvdirector.planning.resolver import (
        effective_shot_motion_action,
        effective_shot_still_scene,
    )

    visual_desc_parts.append(f"- **Current Still Prompt**: `{effective_shot_still_scene(target)}`")
    visual_desc_parts.append(
        f"- **Current Motion Prompt**: `{effective_shot_motion_action(target)}`"
    )

    if still_attempt:
        if still_attempt.qc:
            status_lbl = "PASSED" if still_attempt.qc.passed else "FAILED"
            qc_text = f"QC score **{still_attempt.qc.score:.2f}** ({status_lbl})"
        else:
            qc_text = "no QC score"
        visual_desc_parts.append(
            f"- **Generated Still (Attempt #{still_attempt.number}, Manifest Spec & QC)**: "
            f"Configured as a `{target.framing.value}` frame in **{target.setting}** with palette "
            f"`{manifest.visual_bible.palette}` and lighting "
            f"`{manifest.visual_bible.lighting}` ({qc_text})."
        )
    else:
        visual_desc_parts.append(
            "- **Generated Still**: No still image rendered yet for this shot."
        )

    if video_attempt:
        if video_attempt.qc:
            v_status = "PASSED" if video_attempt.qc.passed else "FAILED"
            v_qc = f"QC score **{video_attempt.qc.score:.2f}** ({v_status})"
        else:
            v_qc = "no QC score"
        issues = (
            f" — flagged issues: `{', '.join(video_attempt.qc.issues)}`"
            if (video_attempt.qc and video_attempt.qc.issues)
            else ""
        )
        visual_desc_parts.append(
            f"- **Generated Video Clip (Attempt #{video_attempt.number})**: "
            f"{target.num_frames} frames @ {manifest.fps}fps ({v_qc}{issues})."
        )

    fix_triggers = (
        "don't like",
        "dont like",
        "fix",
        "change",
        "update",
        "rewrite",
        "redo",
        "improve",
        "make it",
        "more ",
        "less ",
        "darker",
        "brighter",
        "warmer",
        "cooler",
        "closer",
        "tighter",
        "wider",
        "lipsync",
        "lip-sync",
        "lip sync",
        "mouth",
        "duet",
        "camera",
        "motion",
        "flicker",
        "static",
        "bad",
        "wrong",
        "audit",
        "tell",
        "tells",
        "teeth",
        "eyeline",
        "cross-eye",
        "blink",
        "stare",
        "floating",
        "clipping",
        "hand",
        "finger",
        "crowd",
        "clone",
        "shadow",
        "waxy",
        "oily",
        "plastic",
        "porcelain",
        "skin",
        "chirality",
        "flipped",
        "mirror",
        "stray",
        "hallucinated",
        "blemish",
    )
    wants_fix = any(kw in lower for kw in fix_triggers)

    if not wants_fix:
        reply_text = (
            "Here is the current shot specification and QC status (Local Demo Heuristic):\n\n"
            + "\n".join(visual_desc_parts)
            + "\n\nTell me what you'd like to change about this scene (for example: "
            "*\"I don't like this scene, make the framing a tight close-up with warmer golden "
            'rim lighting and slower camera push-in"*) and I will prepare an updated prompt fix!'
        )
        return _LLMCoDirectorReply(on_topic=True, reply=reply_text, suggested_fix=None)

    new_framing: Framing = target.framing
    new_type: ShotType = target.type
    new_setting: str = target.setting
    still_replacements: list[tuple[str | None, str]] = []
    motion_replacements: list[tuple[str | None, str]] = []
    rationale_notes: list[str] = []
    suggested_bible_rule: str | None = None
    repair_instruction: str | None = None
    localized_still_defect = False

    def _propose_rule(rule: str) -> None:
        nonlocal suggested_bible_rule
        if suggested_bible_rule is not None:
            return
        sanitized = _sanitize_bible_rule(rule)
        if sanitized and not _rule_exists_in_bible(manifest, sanitized):
            suggested_bible_rule = sanitized

    tight_cues = (
        "close up",
        "close-up",
        "closeup",
        "tighter",
        "closer",
        "lipsync",
        "lip-sync",
        "mouth",
    )
    if any(w in lower for w in tight_cues):
        new_framing = Framing.CLOSE_UP
        still_replacements.append(
            (
                "framing",
                "Tight close-up framing on the singer's face, unobstructed mouth and clear "
                "catchlights in the eyes",
            )
        )
        motion_replacements.append(
            (
                "motion",
                "Keep the singer facing directly toward the lens with minimal head turn so "
                "lip-sync stays locked to the vocal stem",
            )
        )
        rationale_notes.append(
            "Tightened framing to `close_up` and stabilized head orientation so the lip-sync "
            "driver and mouth tracker have a clear frontal view."
        )
    elif "wide" in lower or "establish" in lower:
        new_framing = Framing.WIDE if target.type is not ShotType.LIPSYNC else Framing.MEDIUM_CLOSE
        still_replacements.append(
            (
                "framing",
                "Expansive architectural framing showcasing the full depth of the environment",
            )
        )
        rationale_notes.append(
            f"Adjusted framing to `{new_framing.value}` to emphasize environment scale."
        )

    if any(w in lower for w in ("duet", "both singers", "two-shot", "two shot", "partner")):
        if new_framing is Framing.CLOSE_UP:
            new_framing = Framing.MEDIUM_CLOSE
        still_replacements.append(
            (
                "framing",
                "Balanced two-shot composition with primary vocalist in sharp foreground focus "
                "and duet partner visible in mid-ground profile",
            )
        )
        motion_replacements.append(
            (
                "motion",
                "Primary vocalist sings the lead phrase to camera while duet partner reacts "
                "naturally with poised closed-lip listening",
            )
        )
        rationale_notes.append(
            "Staged a clear duet composition separating primary singer mouth motion from "
            "the secondary performer."
        )

    if manifest.mode is ProjectMode.MIX:
        new_type = ShotType.BROLL
    elif any(w in lower for w in ("b-roll", "broll", "no singer", "empty set", "instrumental")):
        new_type = ShotType.BROLL
        still_replacements.append(
            (
                "framing",
                "Atmospheric empty environment shot showcasing crisp architectural and mid-depth "
                "detail",
            )
        )
        motion_replacements.append(
            (
                "motion",
                "Smooth kinematic dolly glide through the space with subtle ambient light movement",
            )
        )
        rationale_notes.append("Converted shot to `broll` to cut away from the singer.")
    elif "not singing" in lower or "performance" in lower:
        new_type = ShotType.PERFORMANCE
        motion_replacements.append(
            (
                "motion",
                "Performer moves expressively to the beat with relaxed closed lips",
            )
        )
        rationale_notes.append(
            "Switched to `performance` mode (lips closed) to maintain vocal timing accuracy."
        )

    if any(
        w in lower
        for w in (
            "energetic",
            "energy",
            "dynamic",
            "kinetic",
            "punchy",
            "upbeat",
            "hype",
            "intense",
        )
    ):
        still_replacements.append(
            (
                "lighting",
                "High-energy composition with vibrant backlighting, crisp specular highlights, "
                "and dynamic diagonal framing",
            )
        )
        motion_replacements.append(
            (
                "motion",
                "Energetic beat-synced camera push-in with brisk kinetic motion and pulsing "
                "light accents",
            )
        )
        rationale_notes.append(
            "Boosted visual energy with high-contrast lighting and kinetic beat-synced "
            "camera motion."
        )

    global_rule_cue = any(
        w in lower
        for w in ("rule", "bible", "all shots", "every shot", "always", "across", "consistent")
    )

    if any(w in lower for w in ("warm", "warmer", "golden", "sunset", "amber")):
        still_replacements.append(
            ("lighting", "Warm golden-amber key light with soft glowing rim highlights")
        )
        rationale_notes.append("Shifted lighting palette toward warm golden-amber tones.")
        if global_rule_cue or "lighting" in lower:
            _propose_rule(
                "Use warm golden-amber key lighting with soft motivated rim highlights across "
                "matching scenes."
            )
    elif any(w in lower for w in ("dark", "darker", "moody", "noir")):
        still_replacements.append(
            (
                "lighting",
                "Deep moody chiaroscuro shadows with subtle rim-lit silhouette contrast",
            )
        )
        rationale_notes.append("Deepened shadows and contrast for a moodier atmosphere.")
        if global_rule_cue or "lighting" in lower:
            _propose_rule(
                "Hold deep moody chiaroscuro contrast with motivated rim-lit subject separation."
            )

    if any(w in lower for w in ("neon", "rim light", "rim lighting", "cyberpunk")):
        still_replacements.append(
            ("lighting", "Crisp neon edge rim lighting reflecting off wet surfaces")
        )
        rationale_notes.append("Added crisp neon rim-light accents.")
        if global_rule_cue:
            _propose_rule(
                "Keep crisp motivated neon rim lighting reflecting cleanly across damp surfaces."
            )

    # Forensic multi-tell diagnostics (clean affirmative replacements + global rule extraction)
    if any(w in lower for w in ("waxy", "oily", "plastic", "porcelain", "skin")):
        still_replacements.append(
            (
                "skin",
                "Natural matte skin texture with visible pores, subtle facial micro-texture, "
                "and soft realistic specular roll-off",
            )
        )
        rationale_notes.append(
            "Replaced waxy/plastic skin finish with affirmative natural matte pore texture."
        )
        _propose_rule(
            "Render natural matte skin texture with visible pores and soft realistic specular "
            "roll-off."
        )

    if "teeth" in lower:
        if new_framing is Framing.MEDIUM:
            new_framing = Framing.MEDIUM_CLOSE
        still_replacements.append(
            (
                "teeth",
                "Subtle natural lip separation with individually defined, softly shaded teeth",
            )
        )
        motion_replacements.append(
            (
                "teeth",
                "Natural relaxed mouth articulation with restrained jaw opening on vowels",
            )
        )
        rationale_notes.append(
            "Addressed medium-shot teeth collapse with defined shading and restrained articulation."
        )

    if any(w in lower for w in ("eyeline", "eyelines", "cross-eye", "blink", "stare")):
        still_replacements.append(
            (
                "eyeline",
                "Aligned natural gaze with crisp symmetrical catchlights and relaxed eyelids",
            )
        )
        motion_replacements.append(
            (
                "eyeline",
                "Steady eyeline locked to a single focal point with natural periodic blinks",
            )
        )
        rationale_notes.append(
            "Anchored eyeline alignment and natural periodic blinking across frames."
        )

    if any(
        w in lower for w in ("hand", "hands", "finger", "fingers", "floating", "feet", "clipping")
    ):
        still_replacements.append(
            (
                "contact",
                "Grounded anatomical posture with natural five-fingered hands and solid floor "
                "contact",
            )
        )
        rationale_notes.append(
            "Enforced grounded contact physics and clean five-fingered hand anatomy."
        )
        localized_still_defect = True
        if still_attempt is not None and repair_instruction is None:
            repair_instruction = (
                "Refine hand anatomy, finger count, and grounded contact physics in place while "
                "preserving face identity, framing, and lighting."
            )

    if any(
        w in lower
        for w in ("stray", "hallucinated", "extra prop", "microphone", "blemish", "handheld prop")
    ):
        still_replacements.append(
            (
                "props",
                "Clean unobstructed hands holding only the scripted scene objects",
            )
        )
        rationale_notes.append(
            "Cleared unintended handheld props and isolated localized blemishes."
        )
        localized_still_defect = True
        if still_attempt is not None:
            repair_instruction = (
                "Remove the stray unintended prop or facial blemish in place while keeping the "
                "performer, wardrobe, composition, and lighting intact."
            )

    if any(w in lower for w in ("shadow", "shadows")):
        still_replacements.append(
            (
                "shadows",
                "Physically grounded contact shadows aligned with a single motivated key light "
                "direction",
            )
        )
        rationale_notes.append("Anchored contact shadows to a single motivated key light source.")
        _propose_rule(
            "Maintain motivated directional key lighting with physically grounded contact shadows."
        )

    if any(w in lower for w in ("crowd", "clone", "cloned", "lockstep")):
        still_replacements.append(
            (
                "crowd",
                "Varied background extras in distinct silhouettes, wardrobe, and staggered depth",
            )
        )
        motion_replacements.append(
            (
                "crowd",
                "Asynchronous independent background movement with natural timing variation",
            )
        )
        rationale_notes.append(
            "Broke up cloned crowd regularity with varied silhouettes and asynchronous motion."
        )

    if any(w in lower for w in ("chirality", "flipped", "left/right", "left-right", "mirror")):
        still_replacements.append(
            (
                "chirality",
                "Consistent left-to-right spatial orientation matching the locked character "
                "reference sheet",
            )
        )
        rationale_notes.append(
            "Locked left-to-right chirality to match the character reference sheet."
        )
        _propose_rule(
            "Preserve consistent left-to-right chirality matching the locked character reference "
            "sheet across cuts."
        )

    if "camera" in lower and (
        global_rule_cue or any(w in lower for w in ("smooth", "steady", "push-in", "dolly"))
    ):
        motion_replacements.append(
            (
                "motion",
                "Smooth continuous single-take camera push-in with steady framing and temporal "
                "lighting stability",
            )
        )
        _propose_rule(
            "Keep camera choreography to one continuous motivated dolly or slow push-in per shot."
        )

    raw_user_direction = re.sub(
        r"^(?:i\s+don'?t\s+like\s+this\s+(?:scene|shot|clip|video|still)[,.]?\s*|"
        r"describe\s+how\s+it\s+looks\s+(?:and\s+)?|"
        r"please\s+|can\s+you\s+|fix\s+(?:it|this\s+shot|this\s+scene)\s*(?:by|to|with)?\s*)+",
        "",
        _sanitize_single_line_text(user_message, max_chars=2000) or "",
        flags=re.IGNORECASE,
    )
    cleaned_user_direction = (
        _sanitize_single_line_text(raw_user_direction, max_chars=2000) or ""
    ).strip(" .")

    is_question = cleaned_user_direction.endswith("?") or bool(
        re.match(r"^(?:how|what|why|could|should|would)\b", cleaned_user_direction, re.IGNORECASE)
    )
    has_negative_phrasing = bool(_NEGATIVE_CLAUSE_RE.search(cleaned_user_direction))
    is_diagnostic_command = bool(_DIAGNOSTIC_COMMAND_RE.match(cleaned_user_direction))
    if (
        cleaned_user_direction
        and not is_question
        and not has_negative_phrasing
        and not is_diagnostic_command
    ):
        # Prioritize explicit user direction ahead of heuristic clauses so prose bounding never
        # truncates the user's own refinement.
        still_replacements.insert(0, (None, cleaned_user_direction))
        motion_replacements.insert(0, (None, cleaned_user_direction))
        rationale_notes.append(
            f"Integrated your custom visual guidance ({cleaned_user_direction!r})."
        )

    if not still_replacements:
        still_replacements.append(
            (
                "lighting",
                "Enhanced chiaroscuro key lighting, tack-sharp focus on the subject, rich "
                "anamorphic depth of field",
            )
        )
    if not motion_replacements:
        motion_replacements.append(
            (
                "motion",
                "Smooth, continuous single-take camera push-in with natural performer movement "
                "and steady temporal lighting",
            )
        )

    updated_still = _rewrite_prompt_cleanly(effective_shot_still_scene(target), still_replacements)
    updated_motion = _rewrite_prompt_cleanly(
        effective_shot_motion_action(target), motion_replacements
    )

    video_cues = ("video", "clip", "motion", "lipsync", "lip-sync", "flicker", "blink", "crowd")
    if not localized_still_defect and (
        video_attempt is not None or any(w in lower for w in video_cues)
    ):
        target_asset: Literal["still", "video", "prompt_only"] = (
            "video" if video_attempt is not None else "prompt_only"
        )
    elif still_attempt is not None:
        target_asset = "still"
    else:
        target_asset = "prompt_only"

    rationale = " ".join(rationale_notes) or (
        "Refined still and motion prompts with clean affirmative lighting, framing, and motion "
        "stability."
    )

    reply_md = (
        "### Scene Inspection & Diagnosis\n"
        + "\n".join(visual_desc_parts)
        + "\n\n### Proposed Fix\n"
        + f"{rationale}\n\n"
        + "I've prepared a clean-slate affirmative update to `still_prompt` and `motion_prompt` "
        "below. You can click **Apply Prompt Fix** to update `manifest.json` or "
        "**Apply & Redo** to re-render the shot immediately."
    )

    return _LLMCoDirectorReply(
        on_topic=True,
        reply=reply_md,
        suggested_fix=_LLMFixSchema(
            shot_id=target.id,
            still_prompt=updated_still,
            motion_prompt=updated_motion,
            framing=new_framing,
            shot_type=new_type,
            setting=new_setting,
            target_asset=target_asset,
            rationale=rationale,
            suggested_bible_rule=suggested_bible_rule,
            repair_instruction=repair_instruction,
        ),
    )


def list_chat_messages(project_id: str) -> list[ChatMessageOut]:
    _ = service.get_project_row(project_id)
    return get_extensions().metadata_store.list_chat_messages(
        project_id,
        current_request_context(),
    )


def clear_chat_messages(project_id: str) -> None:
    _ = service.get_project_row(project_id)
    get_extensions().metadata_store.clear_chat_messages(
        project_id,
        current_request_context(),
    )


def _utc_now_micros(after: str | None = None) -> str:
    """UTC ISO-8601 timestamp with microsecond precision, strictly monotonic after ``after``."""
    now = datetime.now(UTC)
    if after:
        with contextlib.suppress(ValueError, TypeError):
            prev = datetime.fromisoformat(after)
            prev_utc = prev.replace(tzinfo=UTC) if prev.tzinfo is None else prev.astimezone(UTC)
            if now <= prev_utc:
                now = prev_utc + timedelta(microseconds=1)
    return now.isoformat(timespec="microseconds")


def _persist_chat_message(
    project_id: str,
    role: Literal["user", "assistant"],
    content: str,
    shot_id: str | None = None,
    suggested_fix: SuggestedShotFix | None = None,
    created_at: str | None = None,
) -> ChatMessageOut:
    msg = ChatMessageOut(
        id=f"msg_{uuid.uuid4().hex[:12]}",
        role=role,
        content=content,
        shot_id=shot_id,
        suggested_fix=suggested_fix,
        created_at=created_at or _utc_now_micros(),
    )
    return get_extensions().metadata_store.add_chat_message(
        project_id,
        msg,
        current_request_context(),
    )


def apply_shot_fix(
    project_id: str,
    req: ApplySuggestedFixRequest,
) -> ProjectDetail:
    try:
        validate_safe_id(req.shot_id, "shot id")
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    ctx = current_request_context()
    cleaned_repair = _sanitize_repair_instruction(req.repair_instruction)
    cleaned_bible_rule = _sanitize_bible_rule(req.suggested_bible_rule)
    will_repair_still = (
        req.regenerate_now and req.target_asset == "still" and cleaned_repair is not None
    )
    if req.regenerate_now and req.target_asset in ("still", "video"):
        # Refuse before editing anything if a running render already owns this shot.
        service._ensure_no_render_conflict(project_id, [req.shot_id])

    with get_extensions().lock_provider.acquire(project_id, ctx):
        meta = service.get_project_row(project_id)
        project = service.open_project(project_id)
        if service._is_unsafe_local_state_file(project, "manifest.json"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Project manifest path must be a regular file inside the project workspace.",
            )
        if not service._has_safe_manifest(project):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Project has no manifest yet. Generate prompts first.",
            )

        still_changed = False
        video_changed = False
        use_fast_patch = cleaned_bible_rule is None and callable(
            getattr(getattr(project, "state", None), "patch_shots", None)
        )

        def _apply_shot_edits(
            manifest: Manifest,
        ) -> tuple[bool, bool, bool, bool, bool, str | None, bool]:
            try:
                shot = manifest.shot(req.shot_id)
            except KeyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Shot '{req.shot_id}' not found in manifest.",
                ) from exc

            if req.shot_type is not None:
                service.validate_shot_type_for_style(
                    req.shot_type,
                    project.config.planning.video_style,
                    mode=project.config.mode,
                )
            if will_repair_still and shot.still.active_attempt() is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Shot '{req.shot_id}' does not have a generated still to repair.",
                )

            from mvdirector.planning.resolver import (
                effective_retry_override,
                effective_shot_motion_action,
                effective_shot_still_scene,
            )

            s_changed = False
            v_changed = False
            spec_updates: dict[str, Any] = {}
            cur_eff_still = effective_shot_still_scene(shot)
            cur_eff_motion = effective_shot_motion_action(shot)
            eff_still_ov = effective_retry_override(shot, kind=AssetKind.STILL)
            cur_eff_framing = (
                eff_still_ov.framing
                if (eff_still_ov is not None and eff_still_ov.framing is not None)
                else (
                    shot.spec.framing
                    if shot.spec is not None and shot.spec.framing is not None
                    else shot.framing
                )
            )
            orig_shot_type = shot.type
            orig_shows_singer = orig_shot_type.shows_singer
            still_text_changed = False
            cleaned_still: str | None = None
            if req.still_prompt is not None and req.still_prompt.strip():
                cleaned_still = req.still_prompt.strip()
                still_text_changed = cleaned_still != cur_eff_still
                # Treat unchanged prompt echoes as no-ops so overrides and approvals stay intact;
                # preserve still.retry_override on in-place still repairs (keep_override=True).
                if still_text_changed:
                    shot.still.prompt_override = None
                    if not will_repair_still:
                        shot.still.retry_override = None
                        prev_fix_type = shot.type
                        cleaned_still, _ = service._resolve_character_mentions_for_shot(
                            manifest,
                            shot,
                            cleaned_still,
                            video_style=project.config.planning.video_style,
                            mode=project.config.mode,
                            explicit_type=req.shot_type,
                        )
                        if shot.type != prev_fix_type:
                            service._prune_retry_override(shot.video, clear_camera_move=True)
                            service._prune_retry_override(
                                shot.still, clear_framing=True, clear_face_visibility=True
                            )
                            service._supersede_video_on_engine_switch(
                                project, shot, old_type=prev_fix_type, new_type=shot.type
                            )
                            if prev_fix_type.shows_singer != shot.type.shows_singer:
                                service._clear_asset_approval_metadata(shot.still)
                        spec_updates["still_scene"] = cleaned_still
                    s_changed = True
                    v_changed = True
            motion_text_changed = False
            if req.motion_prompt is not None and req.motion_prompt.strip():
                cleaned_motion = req.motion_prompt.strip()
                motion_text_changed = cleaned_motion != cur_eff_motion
                if motion_text_changed:
                    service._apply_user_motion_edit(shot, cleaned_motion)
                    v_changed = True
            if req.framing is not None and (
                req.framing != cur_eff_framing or req.framing != shot.framing
            ):
                spec_updates["framing"] = req.framing
                service._prune_retry_override(shot.still, clear_framing=True)
                s_changed = True
                v_changed = True
            if spec_updates:
                update_shot_spec(shot, **spec_updates)
            if req.shot_type is not None and (
                req.shot_type != shot.type or req.shot_type != orig_shot_type
            ):
                prev_cast = (list(shot.characters), shot.character)
                still_override = (
                    cleaned_still if (will_repair_still and still_text_changed) else None
                )
                shot.type = req.shot_type
                if req.shot_type is ShotType.BROLL:
                    shot.wardrobe = None
                    shot.lock_mouth = False
                    shot.singers = []
                    shot.characters = []
                    shot.character = None
                    shot.character_wardrobes = {}
                elif req.shot_type is ShotType.PERFORMANCE:
                    shot.lock_mouth = bool((shot.lyrics or "").strip())
                    shot.singers = []
                    service._autobind_characters_on_singer_type_toggle(
                        manifest, shot, still_text_override=still_override
                    )
                elif req.shot_type is ShotType.LIPSYNC:
                    shot.lock_mouth = False
                    service._autobind_characters_on_singer_type_toggle(
                        manifest, shot, still_text_override=still_override
                    )
                    if service._normalize_lipsync_singability_on_toggle(
                        shot, project.config, explicit_framing=req.framing is not None
                    ):
                        s_changed = True
                if shot.spec is not None and shot.spec.mouth_state is not None:
                    shot.spec = shot.spec.model_copy(update={"mouth_state": None})
                service._prune_retry_override(shot.video, clear_camera_move=True)
                service._apply_explicit_shot_type_locks_and_supersede(
                    project, shot, old_type=orig_shot_type, new_type=req.shot_type
                )
                v_changed = True
                cast_changed = (list(shot.characters), shot.character) != prev_cast
                if orig_shows_singer != req.shot_type.shows_singer:
                    service._prune_retry_override(
                        shot.still, clear_framing=True, clear_face_visibility=True
                    )
                    s_changed = True
                elif cast_changed:
                    s_changed = True
            elif (
                req.shot_type is not None
                and shot.fallback_from is not None
                and shot.fallback_from is shot.type
            ):
                service._clear_shot_fallback_state(shot)
            if req.setting is not None and req.setting.strip():
                cleaned_setting = req.setting.strip()
                if cleaned_setting != shot.setting:
                    service._prune_retry_override(shot.still, clear_plate=True)
                    s_changed = True
                    v_changed = True
                shot.setting = cleaned_setting
            if (
                cleaned_bible_rule is not None
                and not _rule_exists_in_bible(manifest, cleaned_bible_rule)
                and len(manifest.visual_bible.rules) < MAX_LIST_ITEMS
            ):
                manifest.visual_bible.rules.append(cleaned_bible_rule)

            if s_changed:
                service._clear_asset_approval_metadata(shot.still)
                service._clear_asset_approval_metadata(shot.video)
            elif v_changed:
                service._clear_asset_approval_metadata(shot.video)

            any_stills = any(s.still.attempts for s in manifest.shots)
            stills_only_flag = service.uses_stills_only(manifest, project.config)
            return (
                s_changed,
                v_changed,
                any_stills,
                stills_only_flag,
                still_text_changed,
                cleaned_still,
                motion_text_changed,
            )

        if use_fast_patch:
            from mvdirector.project import compute_shot_field_diff

            manifest = project.load_manifest()
            try:
                before_dump = manifest.shot(req.shot_id).model_dump(mode="json")
            except KeyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Shot '{req.shot_id}' not found in manifest.",
                ) from exc
            (
                still_changed,
                video_changed,
                has_any_stills,
                stills_only,
                still_text_changed,
                cleaned_still,
                motion_text_changed,
            ) = _apply_shot_edits(manifest)
            diff = compute_shot_field_diff(
                before_dump, manifest.shot(req.shot_id).model_dump(mode="json")
            )
            if diff:
                service._apply_fast_shot_patch(project, {req.shot_id: diff})
        else:
            with project.acquire_run_lock(wait_seconds=10.0):
                manifest = project.load_manifest()
                (
                    still_changed,
                    video_changed,
                    has_any_stills,
                    stills_only,
                    still_text_changed,
                    cleaned_still,
                    motion_text_changed,
                ) = _apply_shot_edits(manifest)
                project.save_manifest(manifest)

        will_trigger_regen = bool(req.regenerate_now and req.target_asset in ("still", "video"))
        if not will_trigger_regen:
            still_approvals = dict(meta["still_approvals"])
            video_approvals = dict(meta["video_approvals"])
            still_upd: dict[str, str] = {}
            video_upd: dict[str, str] = {}
            prompts_approved: bool = meta["prompts_approved"]
            video_prompts_approved: bool = meta["video_prompts_approved"]
            next_stage: str = meta["stage"]

            if still_changed:
                still_approvals[req.shot_id] = "pending"
                video_approvals[req.shot_id] = "pending"
                still_upd[req.shot_id] = "pending"
                video_upd[req.shot_id] = "pending"
                video_prompts_approved = False
                if not has_any_stills:
                    prompts_approved = False
                    next_stage = "prompts_review"
                elif next_stage in ("video_prompts_review", "videos_review", "assembled"):
                    next_stage = "stills_review"
            elif video_changed:
                if stills_only:
                    if next_stage == "assembled":
                        next_stage = "videos_review"
                else:
                    video_approvals[req.shot_id] = "pending"
                    video_upd[req.shot_id] = "pending"
                    video_prompts_approved = False
                    if next_stage in ("videos_review", "assembled"):
                        next_stage = "video_prompts_review"

            service._merge_project_approvals_or_save(
                project_id,
                stage=next_stage,
                prompts_approved=(
                    prompts_approved if prompts_approved != meta["prompts_approved"] else None
                ),
                video_prompts_approved=video_prompts_approved,
                still_updates=still_upd or None,
                video_updates=video_upd or None,
                still_approvals_full=still_approvals,
                video_approvals_full=video_approvals,
            )
            return service.build_project_detail(project_id)

    note = req.rationale.strip() or "Updated prompt via AI Co-Director."
    if req.target_asset == "video" and not stills_only:
        return service.review_project_video(
            project_id=project_id,
            shot_id=req.shot_id,
            decision="reject",
            note=note,
            prompt_override=req.motion_prompt if motion_text_changed else None,
            regenerate_now=True,
            clear_director_note=True,
        )
    if will_repair_still and cleaned_repair is not None:
        repair_extra_kwargs: dict[str, Any] = {}
        if req.shot_type is not None:
            repair_extra_kwargs["explicit_type"] = req.shot_type
        return service.repair_project_still(
            project_id=project_id,
            shot_id=req.shot_id,
            instruction=cleaned_repair,
            prompt_override=cleaned_still if still_text_changed else None,
            **repair_extra_kwargs,
        )
    if req.target_asset == "still" or (req.target_asset == "video" and stills_only):
        return service.review_project_still(
            project_id=project_id,
            shot_id=req.shot_id,
            decision="reject",
            note=note,
            prompt_override=cleaned_still if cleaned_still is not None else req.still_prompt,
            regenerate_now=True,
            clear_director_note=True,
        )
    return service.build_project_detail(project_id)


def chat_with_co_director(
    project_id: str,
    req: AssistantChatRequest,
) -> AssistantChatResponse:
    """Answer a Co-Director question about the project or one shot.

    Deliberately not ``@serialized``: reading the manifest and asking the LLM must work while a
    stills/video batch holds the project lock for many minutes. The only write to the plan,
    ``auto_apply``, goes through ``apply_shot_fix``, which takes the lock itself.
    """
    meta = service.get_project_row(project_id)
    if req.shot_id is not None:
        try:
            validate_safe_id(req.shot_id, "shot id")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    ctx = current_request_context()
    project = service.open_project(project_id, read_only=True)
    manifest: Manifest | None = None
    if service._has_safe_manifest(project):
        with contextlib.suppress(MVDError):
            manifest = service._load_manifest_safe(project)

    target_shot = _resolve_target_shot(manifest, req.shot_id, req.message)
    resolved_shot_id = target_shot.id if target_shot else req.shot_id

    history = list_chat_messages(project_id)
    user_created_at = _utc_now_micros()

    if _is_obviously_off_topic(req.message, has_shot_focus=req.shot_id is not None):
        _persist_chat_message(
            project_id=project_id,
            role="user",
            content=req.message.strip(),
            shot_id=resolved_shot_id,
            created_at=user_created_at,
        )
        refusal = (
            "I am your **SongFilm AI Co-Director**, so I can only help with topics related to "
            "your music video production—such as inspecting generated stills and video clips, "
            "diagnosing lip-sync or camera motion issues, staging duets, or rewriting "
            "`still_prompt` and `motion_prompt` in `mvdirector`."
        )
        assistant_msg = _persist_chat_message(
            project_id=project_id,
            role="assistant",
            content=refusal,
            shot_id=resolved_shot_id,
            suggested_fix=None,
            created_at=_utc_now_micros(after=user_created_at),
        )
        return AssistantChatResponse(
            message=assistant_msg,
            on_topic=False,
            applied=False,
            project=service.build_project_detail(project_id),
        )

    llm_reply: _LLMCoDirectorReply | None = None
    llm_error_notice: str | None = None
    ext = get_extensions()
    if project.config.llm.enabled and not meta["demo_mode"]:
        op = OperationContext(
            operation="assistant_chat",
            project_id=project_id,
            ctx=ctx,
            demo_mode=False,
            shot_ids=(resolved_shot_id,) if resolved_shot_id else None,
            metadata={"inspect_media": req.inspect_media},
        )
        with service.scoped_project(project, op) as scoped:
            try:
                if ext.llm_provider_resolver is not None:
                    llm_client = ext.llm_provider_resolver.resolve(
                        project_id, scoped, purpose="co_director", ctx=ctx
                    )
                else:
                    llm_client = build_llm(scoped.config.llm)
                if llm_client is not None:
                    service._release_local_comfy_for_llm(scoped)
                    blocks = _build_content_blocks(
                        project=scoped,
                        manifest=manifest,
                        shot=target_shot,
                        history=history,
                        user_message=req.message,
                        inspect_media=req.inspect_media,
                        project_id=project_id,
                    )
                    llm_reply = _call_complete_json(
                        llm_client,
                        system=build_co_director_system_prompt(ext.co_director_extra_controls),
                        content=blocks,
                        schema=_LLMCoDirectorReply,
                        cache_system=True,
                    )
            except LLMQuotaError as exc:
                log.warning(
                    "Live LLM quota exhausted (%s); falling back to local Co-Director.", exc
                )
                llm_error_notice = (
                    f"LLM quota/billing exhausted ({redact_data_paths(str(exc))}). "
                    "Check your provider credits or switch providers in Settings."
                )
            except Exception as exc:
                log.warning("Live LLM call failed (%s); falling back to local Co-Director.", exc)
                llm_error_notice = redact_data_paths(str(exc))

    if llm_reply is None:
        llm_reply = _synthesize_local_co_director_reply(
            manifest=manifest,
            shot=target_shot,
            user_message=req.message,
        )
        if llm_error_notice:
            llm_reply.reply = (
                f"> **Live LLM Fallback Notice:** Configured LLM call failed "
                f"(`{llm_error_notice}`). Falling back to local Co-Director heuristic.\n\n"
                f"{llm_reply.reply}"
            )

    suggested_fix: SuggestedShotFix | None = None
    if (
        llm_reply.on_topic
        and llm_reply.suggested_fix is not None
        and manifest is not None
        and manifest.shots
    ):
        raw_fix = llm_reply.suggested_fix
        fix_shot_id = raw_fix.shot_id
        try:
            _ = manifest.shot(fix_shot_id)
        except KeyError:
            fix_shot_id = target_shot.id if target_shot else manifest.shots[0].id
        suggested_fix = SuggestedShotFix(
            shot_id=fix_shot_id,
            still_prompt=_clamp_multiline_text(raw_fix.still_prompt, max_chars=MAX_PROMPT_CHARS),
            motion_prompt=_clamp_multiline_text(raw_fix.motion_prompt, max_chars=MAX_PROMPT_CHARS),
            framing=raw_fix.framing,
            shot_type=raw_fix.shot_type,
            setting=_sanitize_single_line_text(raw_fix.setting, max_chars=_MAX_SETTING_CHARS),
            target_asset=raw_fix.target_asset,
            rationale=_clamp_multiline_text(raw_fix.rationale, max_chars=_MAX_RATIONALE_CHARS)
            or "",
            suggested_bible_rule=_sanitize_bible_rule(raw_fix.suggested_bible_rule),
            repair_instruction=_sanitize_repair_instruction(raw_fix.repair_instruction),
        )

    applied = False
    if req.auto_apply and suggested_fix is not None:
        deferred_for_active_build = service.is_project_busy(project_id)
        if not deferred_for_active_build:
            try:
                apply_shot_fix(
                    project_id=project_id,
                    req=ApplySuggestedFixRequest(
                        shot_id=suggested_fix.shot_id,
                        still_prompt=suggested_fix.still_prompt,
                        motion_prompt=suggested_fix.motion_prompt,
                        framing=suggested_fix.framing,
                        shot_type=suggested_fix.shot_type,
                        setting=suggested_fix.setting,
                        target_asset="prompt_only",
                        regenerate_now=False,
                        rationale=suggested_fix.rationale,
                    ),
                )
                applied = True
            except ProjectLocked:
                deferred_for_active_build = True
        if deferred_for_active_build:
            defer_notice = (
                "> **Build in progress:** A generation job is currently running on this project, "
                "so this fix wasn't auto-applied yet. Your suggested fix is ready below—click "
                "**Apply Prompt Fix** (or **Apply & Redo Still** / **Apply & Redo Video**) once "
                "the current build finishes."
            )
            base_reply = llm_reply.reply.rstrip()
            llm_reply.reply = f"{base_reply}\n\n{defer_notice}" if base_reply else defer_notice

    _persist_chat_message(
        project_id=project_id,
        role="user",
        content=req.message.strip(),
        shot_id=resolved_shot_id,
        created_at=user_created_at,
    )
    assistant_msg = _persist_chat_message(
        project_id=project_id,
        role="assistant",
        content=llm_reply.reply,
        shot_id=suggested_fix.shot_id if suggested_fix else resolved_shot_id,
        suggested_fix=suggested_fix,
        created_at=_utc_now_micros(after=user_created_at),
    )
    return AssistantChatResponse(
        message=assistant_msg,
        on_topic=llm_reply.on_topic,
        applied=applied,
        project=service.build_project_detail(project_id),
    )
