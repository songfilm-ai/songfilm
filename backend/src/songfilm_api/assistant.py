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
import logging
import re
import uuid
from typing import Literal

from fastapi import HTTPException, status
from mvdirector import media
from mvdirector.errors import LLMQuotaError, MVDError
from mvdirector.llm import ContentBlock, build_llm, image_block, text_block
from mvdirector.models import (
    AssetState,
    Attempt,
    Framing,
    Manifest,
    ProjectMode,
    Shot,
    ShotType,
    utc_now,
    validate_safe_id,
)
from mvdirector.project import Project
from mvdirector.qc.vision import VisionJudge
from pydantic import BaseModel, ConfigDict, Field

from songfilm_api import service
from songfilm_api.config import redact_data_paths
from songfilm_api.extensions import OperationContext, current_request_context, get_extensions
from songfilm_api.schemas import (
    ApplySuggestedFixRequest,
    AssistantChatRequest,
    AssistantChatResponse,
    ChatMessageOut,
    ProjectDetail,
    SuggestedShotFix,
)

log = logging.getLogger(__name__)

_CO_DIRECTOR_SYSTEM = (
    "You are the AI Co-Director inside SongFilm Music Video Studio, powered by mvdirector.\n"
    "Your sole purpose is to collaborate with the director on their music video project:\n"
    "- Brainstorming creative vibes, visual direction, color palettes, lighting, wardrobe, "
    "character concepts, settings, and camera language from the song's lyrics and musical style "
    "(including in Stage 1 before a shot manifest exists — leave `suggested_fix` null when no "
    "shots exist yet).\n"
    "- Inspecting and describing generated stills, character reference sheets, and sampled "
    "video clip frames.\n"
    "- Diagnosing why a generated still or video clip looks wrong (e.g., bad framing, "
    "lip-sync drift, static or erratic camera motion, wrong duet performer, costume/wardrobe "
    "mismatch, visual artifacts, or lighting issues).\n"
    "- Suggesting and writing concrete prompt fixes (`still_prompt`, `motion_prompt`, `framing`, "
    "`shot_type`, `setting`) that work best with mvdirector and ComfyUI workflows.\n\n"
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
    "`target_asset`)."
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
    r"storyboard|moodboard|style|cinematography|pacing|cuts?|narrative|theme|fairytale"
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
    r"yes|yeah|yep|ok|okay|sure|thanks|thank\s+you|please|go\s+ahead|do\s+it"
    r")\b",
    re.IGNORECASE,
)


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
    return (
        f"{label}: status={state.status.value}, attempts={len(state.attempts)}, "
        f"active_attempt=#{attempt.number} (strategy={attempt.strategy.value}, "
        f"seed={attempt.seed}, path={attempt.path}), QC: {qc_summary}"
    )


def _build_content_blocks(
    project: Project,
    manifest: Manifest | None,
    shot: Shot | None,
    history: list[ChatMessageOut],
    user_message: str,
    inspect_media: bool,
) -> list[ContentBlock]:
    blocks: list[ContentBlock] = []
    context_lines = [
        f"PROJECT TITLE: {project.config.title}",
        f"PROJECT MODE: {project.config.mode.value}",
        f"VIDEO STYLE: {project.config.planning.video_style.value}",
    ]
    if project.analysis_path.is_file():
        with contextlib.suppress(MVDError):
            analysis = project.load_analysis()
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
        shot_overview = "\n".join(
            f"- {s.id} ({s.start:.1f}s-{s.end:.1f}s) [{s.section or s.chapter_id or 'n/a'}] "
            f"type={s.type.value} framing={s.framing.value} set={s.setting!r} "
            f"singers={s.singers or ([s.character] if s.character else [])} "
            f"still={s.still.status.value} video={s.video.status.value} "
            f"lyrics={s.lyrics or '(instrumental)'!r}"
            for s in manifest.shots[:30]
        )
        context_lines.append(f"SHOT LIST OVERVIEW:\n{shot_overview}")

    if shot is not None and manifest is not None:
        spec = VisionJudge.specification(shot, manifest)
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
        if shot.fallback_from is not None:
            context_lines.append(
                f"FALLBACK: converted from {shot.fallback_from.value} to {shot.type.value} "
                "after exhausting video retries."
            )
        if shot.review.reasons:
            reasons_str = ", ".join(r.value for r in shot.review.reasons)
            context_lines.append(f"REVIEW FLAGS: {reasons_str}")
        context_lines.append(_summarize_asset_state("STILL STATE", shot.still))
        context_lines.append(_summarize_asset_state("VIDEO STATE", shot.video))

    if history:
        recent = history[-6:]
        hist_text = "\n".join(f"{m.role.upper()}: {m.content}" for m in recent)
        context_lines.append(f"\nRECENT CONVERSATION:\n{hist_text}")

    blocks.append(text_block("\n".join(context_lines)))

    if inspect_media and shot is not None and manifest is not None:
        still_attempt = _latest_attempt(shot.still)
        if still_attempt and still_attempt.path:
            still_path = project.path(still_attempt.path)
            if still_path.is_file():
                blocks.append(
                    text_block(
                        f"GENERATED STILL IMAGE FOR {shot.id} (attempt #{still_attempt.number}):"
                    )
                )
                blocks.append(image_block(still_path))

        video_attempt = _latest_attempt(shot.video)
        if video_attempt and video_attempt.path:
            video_path = project.path(video_attempt.path)
            if video_path.is_file():
                with contextlib.suppress(MVDError):
                    frames = media.extract_frames(video_path, 512)
                    if frames:
                        step = max(1, len(frames) // 3)
                        sampled = frames[::step][:3]
                        blocks.append(
                            text_block(
                                f"SAMPLED FRAMES FROM GENERATED VIDEO CLIP FOR {shot.id} "
                                f"(attempt #{video_attempt.number}):"
                            )
                        )
                        for frame in sampled:
                            blocks.append(image_block(frame))

    blocks.append(text_block(f"DIRECTOR QUESTION / REQUEST:\n{user_message}"))
    return blocks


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
    if target.fallback_from is not None:
        visual_desc_parts.append(
            f"- **Fallback Applied**: Converted from `{target.fallback_from.value}` to "
            f"`{target.type.value}` after lip-sync video attempts were exhausted."
        )
    if target.review.reasons:
        reasons_str = ", ".join(r.value for r in target.review.reasons)
        visual_desc_parts.append(f"- **Review Flags**: `{reasons_str}`")
    visual_desc_parts.append(f"- **Current Still Prompt**: `{target.still_prompt}`")
    visual_desc_parts.append(f"- **Current Motion Prompt**: `{target.motion_prompt}`")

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
    still_additions: list[str] = []
    motion_additions: list[str] = []
    rationale_notes: list[str] = []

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
        still_additions.append(
            "Tight close-up framing on the singer's face, unobstructed mouth and clear "
            "catchlights in the eyes"
        )
        motion_additions.append(
            "Keep the singer facing directly toward the lens with minimal head turn so "
            "lip-sync stays locked to the vocal stem"
        )
        rationale_notes.append(
            "Tightened framing to `close_up` and stabilized head orientation so the lip-sync "
            "driver and mouth tracker have a clear frontal view."
        )
    elif "wide" in lower or "establish" in lower:
        new_framing = Framing.WIDE if target.type is not ShotType.LIPSYNC else Framing.MEDIUM_CLOSE
        still_additions.append(
            "Expansive architectural framing showcasing the full depth of the environment"
        )
        rationale_notes.append(
            f"Adjusted framing to `{new_framing.value}` to emphasize environment scale."
        )

    if any(w in lower for w in ("duet", "both singers", "two-shot", "two shot", "partner")):
        if new_framing is Framing.CLOSE_UP:
            new_framing = Framing.MEDIUM_CLOSE
        still_additions.append(
            "Balanced two-shot composition with primary vocalist in sharp foreground focus "
            "and duet partner visible in mid-ground profile"
        )
        motion_additions.append(
            "Primary vocalist sings the lead phrase to camera while duet partner reacts "
            "naturally without competing mouth movement"
        )
        rationale_notes.append(
            "Staged a clear duet composition separating primary singer mouth motion from "
            "the secondary performer."
        )

    if manifest.mode is ProjectMode.MIX:
        new_type = ShotType.BROLL
    elif any(w in lower for w in ("b-roll", "broll", "no singer", "empty set", "instrumental")):
        new_type = ShotType.BROLL
        still_additions.append(
            "Atmospheric environment shot with no performer on camera, sharp mid-depth detail"
        )
        motion_additions.append(
            "Smooth kinematic dolly glide through the space with subtle ambient light movement"
        )
        rationale_notes.append("Converted shot to `broll` to cut away from the singer.")
    elif "not singing" in lower or "performance" in lower:
        new_type = ShotType.PERFORMANCE
        motion_additions.append(
            "Performer moves expressively to the beat with lips closed (not singing)"
        )
        rationale_notes.append(
            "Switched to `performance` mode (lips closed) to avoid lip-sync mismatch."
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
        still_additions.append(
            "High-energy composition with vibrant backlighting, crisp specular highlights, "
            "and dynamic diagonal framing"
        )
        motion_additions.append(
            "Energetic beat-synced camera push-in with brisk kinetic motion and pulsing "
            "light accents"
        )
        rationale_notes.append(
            "Boosted visual energy with high-contrast lighting and kinetic beat-synced "
            "camera motion."
        )

    if any(w in lower for w in ("warm", "warmer", "golden", "sunset", "amber")):
        still_additions.append("Warm golden-amber key light with soft glowing rim highlights")
        rationale_notes.append("Shifted lighting palette toward warm golden-amber tones.")
    elif any(w in lower for w in ("dark", "darker", "moody", "noir", "shadow")):
        still_additions.append(
            "Deep moody chiaroscuro shadows with subtle rim-lit silhouette contrast"
        )
        rationale_notes.append("Deepened shadows and contrast for a moodier atmosphere.")

    if any(w in lower for w in ("neon", "rim light", "rim lighting", "cyberpunk")):
        still_additions.append("Crisp neon edge rim lighting reflecting off wet surfaces")
        rationale_notes.append("Added crisp neon rim-light accents.")

    cleaned_user_direction = re.sub(
        r"^(?:i\s+don'?t\s+like\s+this\s+(?:scene|shot|clip|video|still)[,.]?\s*|"
        r"describe\s+how\s+it\s+looks\s+(?:and\s+)?|"
        r"please\s+|can\s+you\s+|fix\s+(?:it|this\s+shot|this\s+scene)\s*(?:by|to|with)?\s*)+",
        "",
        user_message.strip(),
        flags=re.IGNORECASE,
    ).strip(" .")

    is_question = cleaned_user_direction.endswith("?") or bool(
        re.match(r"^(?:how|what|why|could|should|would)\b", cleaned_user_direction, re.IGNORECASE)
    )
    if cleaned_user_direction and not is_question:
        still_additions.append(cleaned_user_direction)
        motion_additions.append(f"Incorporate director note: {cleaned_user_direction}")
        rationale_notes.append(
            f"Integrated your custom visual guidance ({cleaned_user_direction!r})."
        )

    if not still_additions:
        still_additions.append(
            "Enhanced chiaroscuro key lighting, tack-sharp focus on the subject, rich "
            "anamorphic depth of field"
        )
    if not motion_additions:
        motion_additions.append(
            "Smooth, continuous single-take camera push-in with natural performer movement "
            "and zero flicker"
        )

    base_still = target.still_prompt.rstrip(".")
    base_motion = target.motion_prompt.rstrip(".")
    new_still_parts = [a for a in still_additions if a.lower() not in base_still.lower()]
    new_motion_parts = [a for a in motion_additions if a.lower() not in base_motion.lower()]
    updated_still = (
        f"{base_still}. {'. '.join(new_still_parts)}.".replace("..", ".")
        if new_still_parts
        else f"{base_still}."
    )
    updated_motion = (
        f"{base_motion}. {'. '.join(new_motion_parts)}.".replace("..", ".")
        if new_motion_parts
        else f"{base_motion}."
    )

    video_cues = ("video", "clip", "motion", "lipsync", "lip-sync", "flicker")
    if video_attempt is not None or any(w in lower for w in video_cues):
        target_asset: Literal["still", "video", "prompt_only"] = (
            "video" if video_attempt is not None else "prompt_only"
        )
    elif still_attempt is not None:
        target_asset = "still"
    else:
        target_asset = "prompt_only"

    rationale = " ".join(rationale_notes) or (
        "Refined still and motion prompts with clearer lighting, framing, and motion stability."
    )

    reply_md = (
        "### Scene Inspection & Diagnosis\n"
        + "\n".join(visual_desc_parts)
        + "\n\n### Proposed Fix\n"
        + f"{rationale}\n\n"
        + "I've prepared the updated `still_prompt` and `motion_prompt` below. You can click "
        "**Apply Prompt Fix** to update `manifest.json` or **Apply & Regenerate** to re-render "
        "the shot immediately."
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


def _persist_chat_message(
    project_id: str,
    role: Literal["user", "assistant"],
    content: str,
    shot_id: str | None = None,
    suggested_fix: SuggestedShotFix | None = None,
) -> ChatMessageOut:
    msg = ChatMessageOut(
        id=f"msg_{uuid.uuid4().hex[:12]}",
        role=role,
        content=content,
        shot_id=shot_id,
        suggested_fix=suggested_fix,
        created_at=utc_now(),
    )
    return get_extensions().metadata_store.add_chat_message(
        project_id,
        msg,
        current_request_context(),
    )


@service.serialized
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

    meta = service.get_project_row(project_id)
    project = service.open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project has no manifest yet. Generate prompts first.",
        )

    still_changed = False
    video_changed = False
    with project.edit_manifest() as manifest:
        try:
            shot = manifest.shot(req.shot_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shot '{req.shot_id}' not found in manifest.",
            ) from exc

        if req.still_prompt is not None and req.still_prompt.strip():
            cleaned_still = req.still_prompt.strip()
            if cleaned_still != shot.still_prompt or shot.still.prompt_override is not None:
                still_changed = True
                video_changed = True
            shot.still_prompt = cleaned_still
            shot.still.prompt_override = None
        if req.motion_prompt is not None and req.motion_prompt.strip():
            cleaned_motion = req.motion_prompt.strip()
            if cleaned_motion != shot.motion_prompt or shot.video.prompt_override is not None:
                video_changed = True
            shot.motion_prompt = cleaned_motion
            shot.video.prompt_override = None
        if req.framing is not None and req.framing != shot.framing:
            shot.framing = req.framing
            still_changed = True
            video_changed = True
        if req.shot_type is not None:
            service.validate_shot_type_for_style(req.shot_type, project.config.planning.video_style)
        if req.shot_type is not None and req.shot_type != shot.type:
            shot.type = req.shot_type
            if req.shot_type is ShotType.BROLL:
                shot.wardrobe = None
            still_changed = True
            video_changed = True
        if req.setting is not None and req.setting.strip():
            cleaned_setting = req.setting.strip()
            if cleaned_setting != shot.setting:
                still_changed = True
                video_changed = True
            shot.setting = cleaned_setting

        has_any_stills = any(s.still.attempts for s in manifest.shots)
        stills_only = service.uses_stills_only(manifest, project.config)

    if req.regenerate_now:
        note = req.rationale.strip() or "Updated prompt via AI Co-Director."
        if req.target_asset == "video" and not stills_only:
            return service.review_project_video(
                project_id=project_id,
                shot_id=req.shot_id,
                decision="reject",
                note=note,
                prompt_override=req.motion_prompt,
                regenerate_now=True,
                clear_director_note=True,
            )
        if req.target_asset == "still" or (req.target_asset == "video" and stills_only):
            return service.review_project_still(
                project_id=project_id,
                shot_id=req.shot_id,
                decision="reject",
                note=note,
                prompt_override=req.still_prompt,
                regenerate_now=True,
                clear_director_note=True,
            )

    still_approvals = dict(meta["still_approvals"])
    video_approvals = dict(meta["video_approvals"])
    prompts_approved: bool = meta["prompts_approved"]
    video_prompts_approved: bool = meta["video_prompts_approved"]
    next_stage: str = meta["stage"]

    if still_changed:
        still_approvals[req.shot_id] = "pending"
        video_approvals[req.shot_id] = "pending"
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
            video_prompts_approved = False
            if next_stage in ("videos_review", "assembled"):
                next_stage = "video_prompts_review"

    service._save_project_meta(
        project_id,
        stage=next_stage,
        prompts_approved=prompts_approved,
        video_prompts_approved=video_prompts_approved,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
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
    if project.state.has_manifest():
        with contextlib.suppress(MVDError):
            manifest = project.load_manifest()

    target_shot = _resolve_target_shot(manifest, req.shot_id, req.message)
    resolved_shot_id = target_shot.id if target_shot else req.shot_id

    history = list_chat_messages(project_id)

    if _is_obviously_off_topic(req.message, has_shot_focus=req.shot_id is not None):
        _persist_chat_message(
            project_id=project_id,
            role="user",
            content=req.message.strip(),
            shot_id=resolved_shot_id,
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
                    blocks = _build_content_blocks(
                        project=scoped,
                        manifest=manifest,
                        shot=target_shot,
                        history=history,
                        user_message=req.message,
                        inspect_media=req.inspect_media,
                    )
                    llm_reply = llm_client.complete_json(
                        system=_CO_DIRECTOR_SYSTEM,
                        content=blocks,
                        schema=_LLMCoDirectorReply,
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

    _persist_chat_message(
        project_id=project_id,
        role="user",
        content=req.message.strip(),
        shot_id=resolved_shot_id,
    )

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
    if llm_reply.on_topic and llm_reply.suggested_fix is not None and manifest is not None:
        raw_fix = llm_reply.suggested_fix
        fix_shot_id = raw_fix.shot_id
        try:
            _ = manifest.shot(fix_shot_id)
        except KeyError:
            fix_shot_id = target_shot.id if target_shot else manifest.shots[0].id
        suggested_fix = SuggestedShotFix(
            shot_id=fix_shot_id,
            still_prompt=raw_fix.still_prompt,
            motion_prompt=raw_fix.motion_prompt,
            framing=raw_fix.framing,
            shot_type=raw_fix.shot_type,
            setting=raw_fix.setting,
            target_asset=raw_fix.target_asset,
            rationale=raw_fix.rationale,
        )

    applied = False
    if req.auto_apply and suggested_fix is not None:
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

    assistant_msg = _persist_chat_message(
        project_id=project_id,
        role="assistant",
        content=llm_reply.reply,
        shot_id=suggested_fix.shot_id if suggested_fix else resolved_shot_id,
        suggested_fix=suggested_fix,
    )
    return AssistantChatResponse(
        message=assistant_msg,
        on_topic=llm_reply.on_topic,
        applied=applied,
        project=service.build_project_detail(project_id),
    )
