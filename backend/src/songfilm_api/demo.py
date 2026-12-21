# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Demo / Local Mock provider implementing mvdirector's ComfyEndpointProvider protocol.

Allows running the entire mvdirector pipeline (analyze -> plan -> references/plates ->
stills + QC -> videos + QC -> review -> assemble) locally without an external ComfyUI GPU
server or external LLM API keys.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import re
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import soundfile as sf
from mvdirector.audio.lyrics import (
    Transcript,
    TranscriptSegment,
    Word,
    parse_lyrics,
    section_singers,
)
from mvdirector.audio.stems import StemResult
from mvdirector.comfy.client import ComfyClient
from mvdirector.models import (
    CameraMove,
    Character,
    FaceVisibilityMode,
    Manifest,
    MouthStateMode,
    ProjectMode,
    SectionBeat,
    SetDesign,
    ShotType,
    SongInterpretation,
    VideoStyle,
    VisualBible,
    WardrobeState,
    update_shot_spec,
)
from mvdirector.planning import prompts as mvd_prompts
from mvdirector.project import Project
from PIL import Image, ImageDraw

from songfilm_api import compat_legacy as _compat_legacy

SAMPLE_RATE = 22050
DEMO_BPM = 120.0
DEMO_DURATION = 16.0
DEMO_MIX_DURATION = 36.0

DEMO_WORKFLOW_GRAPH: dict[str, Any] = {
    "1": {"class_type": "Prompt", "inputs": {"text": "", "negative": ""}},
    "2": {
        "class_type": "Sampler",
        "inputs": {"seed": 0, "steps": 20, "width": 1280, "height": 720, "length": 0, "fps": 24},
    },
    "3": {
        "class_type": "Load",
        "inputs": {
            "image": "",
            "video": "",
            "audio": "",
            "profile": "",
            "three_quarter": "",
            "face": "",
            "set": "",
            "previous_frame": "",
            "end_image": "",
            "previz_depth": "",
        },
    },
    "9": {"class_type": "Save", "inputs": {"prefix": "out"}},
}


#: Deprecated: the built-in Live-mode fallback map. Live projects use the operator-configured
#: map (``SONGFILM_LIVE_WORKFLOWS`` or ``<data_dir>/workflows/live_workflows.json``) when set.
LIVE_WORKFLOWS_MAP: dict[str, str] = dict(_compat_legacy.LEGACY_LIVE_WORKFLOWS_MAP)

DEMO_WORKFLOWS_MAP: dict[str, str] = {
    "t2i": "demo_t2i.bindings.json",
    "still": "demo_still.bindings.json",
    "lipsync": "demo_lipsync.bindings.json",
    "i2v": "demo_i2v.bindings.json",
}


def _prepare_safe_demo_subdir(project_root: Path, subdir: str, filenames: tuple[str, ...]) -> Path:
    """Validate ``project_root/<subdir>`` and all target files before creating or writing."""
    target_dir = project_root / subdir
    if target_dir.is_symlink() or (target_dir.exists() and not target_dir.is_dir()):
        raise ValueError(f"Refusing to write demo files to unsafe {subdir} directory.")
    for name in filenames:
        dest = target_dir / name
        if dest.is_symlink() or (dest.exists() and not dest.is_file()):
            raise ValueError(f"Refusing to write demo file to unsafe path: {name}")
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def ensure_demo_workflows(project_root: Path) -> dict[str, str]:
    """Ensure dedicated demo workflow JSON and bindings exist in ``project_root/workflows``.

    Uses ``demo_*.bindings.json`` filenames so the starter bindings created by
    ``mvdirector.api.init_project`` are never overwritten.
    """
    specs = {
        "t2i": (DEMO_WORKFLOWS_MAP["t2i"], ".png"),
        "still": (DEMO_WORKFLOWS_MAP["still"], ".png"),
        "lipsync": (DEMO_WORKFLOWS_MAP["lipsync"], ".mp4"),
        "i2v": (DEMO_WORKFLOWS_MAP["i2v"], ".mp4"),
    }
    wf_dir = _prepare_safe_demo_subdir(
        project_root,
        "workflows",
        ("demo_graph.api.json", *(filename for filename, _ in specs.values())),
    )
    graph_path = wf_dir / "demo_graph.api.json"
    graph_path.write_text(json.dumps(DEMO_WORKFLOW_GRAPH, indent=2), encoding="utf-8")
    mapping: dict[str, str] = {}
    for logical_name, (filename, extension) in specs.items():
        bindings: dict[str, Any] = {
            "workflow": "demo_graph.api.json",
            "inputs": {
                "positive_prompt": [{"node": "1", "field": "text"}],
                "negative_prompt": [{"node": "1", "field": "negative"}],
                "seed": [{"node": "2", "field": "seed"}],
                "steps": [{"node": "2", "field": "steps"}],
                "width": [{"node": "2", "field": "width"}],
                "height": [{"node": "2", "field": "height"}],
                "num_frames": [{"node": "2", "field": "length"}],
                "fps": [{"node": "2", "field": "fps"}],
                "image": [{"node": "3", "field": "image"}],
                "reference_image": [{"node": "3", "field": "image"}],
                "set_image": [{"node": "3", "field": "set"}],
                "previous_frame": [{"node": "3", "field": "previous_frame"}],
                "end_image": [{"node": "3", "field": "end_image"}],
                "previz_depth_video": [{"node": "3", "field": "previz_depth"}],
                "audio": [{"node": "3", "field": "audio"}],
            },
            "required": ["positive_prompt", "seed"],
            "output": {"node": "9", "extensions": [extension]},
        }
        (wf_dir / filename).write_text(json.dumps(bindings, indent=2), encoding="utf-8")
        mapping[logical_name] = filename
    return mapping


def _prepare_safe_demo_inputs_dir(project_root: Path, filenames: tuple[str, ...]) -> Path:
    """Validate ``inputs/`` and all target files before creating or writing any demo inputs."""
    return _prepare_safe_demo_subdir(project_root, "inputs", filenames)


def synthesize_demo_inputs(
    project_root: Path,
    title: str,
    music_style: str,
    director_guidance: str,
) -> tuple[str, str]:
    """Create sample mix.wav, vocals.wav, drums.wav, lyrics.txt, and style.md."""
    inputs_dir = _prepare_safe_demo_inputs_dir(
        project_root,
        ("mix.wav", "vocals.wav", "drums.wav", "word_timestamps.json", "lyrics.txt", "style.md"),
    )

    rng = np.random.default_rng(42)
    total_samples = int(DEMO_DURATION * SAMPLE_RATE)
    t = np.arange(total_samples, dtype=np.float32) / SAMPLE_RATE

    # Drum / beat track at 120 BPM
    drums = np.zeros(total_samples, dtype=np.float32)
    decay = np.exp(-np.arange(1200) / 180.0).astype(np.float32)
    for beat_time in np.arange(0.0, DEMO_DURATION - 0.1, 60.0 / DEMO_BPM):
        idx = int(beat_time * SAMPLE_RATE)
        end_idx = min(total_samples, idx + 1200)
        span = end_idx - idx
        burst = (rng.standard_normal(span) * decay[:span]).astype(np.float32)
        drums[idx:end_idx] += burst * 0.6

    # Vocal track active from 2.0s to 14.0s
    vocals = np.zeros(total_samples, dtype=np.float32)
    vocal_spans = [(2.0, 6.0), (6.2, 10.0), (10.2, 14.0)]
    freqs = [220.0, 277.18, 329.63]
    for (start, end), freq in zip(vocal_spans, freqs, strict=True):
        mask = (t >= start) & (t < end)
        envelope = 0.45 * (0.7 + 0.3 * np.sin(2 * np.pi * 3.0 * t[mask]))
        vocals[mask] = (envelope * np.sin(2 * np.pi * freq * t[mask])).astype(np.float32)

    # Pad / synth harmony for mix
    pad = (0.15 * np.sin(2 * np.pi * 110.0 * t) + 0.10 * np.sin(2 * np.pi * 164.81 * t)).astype(
        np.float32
    )
    mix = np.clip(drums + vocals + pad, -0.95, 0.95)

    sf.write(inputs_dir / "mix.wav", mix, SAMPLE_RATE)
    sf.write(inputs_dir / "vocals.wav", vocals, SAMPLE_RATE)
    sf.write(inputs_dir / "drums.wav", drums, SAMPLE_RATE)
    (inputs_dir / "word_timestamps.json").write_text("[]\n", encoding="utf-8")

    lyrics_text = (
        "[Intro]\n"
        "[Verse 1]\n"
        "Neon reflections across the midnight rain\n"
        "Echoes of static calling out your name\n"
        "[Chorus]\n"
        "We are chasing horizons through electric skies\n"
        "Every heartbeat burning where the shadow lies\n"
        "[Outro]\n"
    )
    style_val = music_style.strip() or "Cinematic synthwave, moody electronic pop, 120 BPM"
    guidance_val = (
        director_guidance.strip()
        or "Anamorphic 35mm film look, rain-slicked cyberpunk rooftop and neon transit car, "
        "cyan and amber contrast, dramatic rim lighting."
    )
    style_text = f"# Music Style\n{style_val}\n\n# Director Guidance\n{guidance_val}\n"

    (inputs_dir / "lyrics.txt").write_text(lyrics_text, encoding="utf-8")
    (inputs_dir / "style.md").write_text(style_text, encoding="utf-8")
    return lyrics_text, style_text


def synthesize_demo_mix_inputs(
    project_root: Path,
    title: str,
    music_style: str,
    director_guidance: str,
) -> tuple[str, str]:
    """Create a 36s 3-chapter continuous demo mix (`inputs/mix.wav`) and `inputs/tracklist.json`."""
    inputs_dir = _prepare_safe_demo_inputs_dir(
        project_root,
        ("mix.wav", "tracklist.json", "style.md"),
    )

    rng = np.random.default_rng(77)
    total_samples = int(DEMO_MIX_DURATION * SAMPLE_RATE)
    t = np.arange(total_samples, dtype=np.float32) / SAMPLE_RATE

    chapters_spec = [
        (0.0, 12.0, 120.0, 0.35, 110.0),
        (12.0, 24.0, 126.0, 0.75, 146.83),
        (24.0, 36.0, 122.0, 0.50, 130.81),
    ]
    mix = np.zeros(total_samples, dtype=np.float32)
    decay = np.exp(-np.arange(1100) / 170.0).astype(np.float32)

    for start_s, end_s, bpm, amp, base_freq in chapters_spec:
        mask = (t >= start_s) & (t < end_s)
        pad = amp * (
            0.35 * np.sin(2 * np.pi * base_freq * t[mask])
            + 0.20 * np.sin(2 * np.pi * (base_freq * 1.5) * t[mask])
        )
        mix[mask] += pad.astype(np.float32)
        for beat_time in np.arange(start_s, end_s - 0.08, 60.0 / bpm):
            idx = int(beat_time * SAMPLE_RATE)
            end_idx = min(total_samples, idx + 1100)
            span = end_idx - idx
            burst = (rng.standard_normal(span) * decay[:span]).astype(np.float32)
            mix[idx:end_idx] += burst * (0.4 + 0.35 * amp)

    mix = np.clip(mix, -0.95, 0.95)
    sf.write(inputs_dir / "mix.wav", mix, SAMPLE_RATE)

    tracklist_payload = {
        "title": title.strip() or "Horizon Set",
        "source": "weaveshift",
        "tracks": [
            {
                "start": "00:00",
                "title": "Opening Horizon",
                "artist": "Aether",
                "bpm": 120.0,
                "mood_tags": ["atmospheric", "deep"],
                "genre_tags": ["melodic house"],
                "lyrics": "Drift above the harbor mist as first light breaks the skyline.",
            },
            {
                "start": "00:12",
                "title": "Kinetic Pulse",
                "artist": "Vortex",
                "bpm": 126.0,
                "mood_tags": ["driving", "hypnotic"],
                "genre_tags": ["progressive techno"],
                "lyrics": "Neon tunnels humming fast, heartbeats locked to the rail.",
            },
            {
                "start": "00:24",
                "title": "Afterglow Drift",
                "artist": "Solstice",
                "bpm": 122.0,
                "mood_tags": ["warm", "expansive"],
                "genre_tags": ["electronica"],
                "lyrics": "Golden haze over quiet glass, letting the midnight echo fade.",
            },
        ],
    }
    tracklist_text = json.dumps(tracklist_payload, indent=2) + "\n"
    (inputs_dir / "tracklist.json").write_text(tracklist_text, encoding="utf-8")

    style_val = (
        music_style.strip()
        or "Continuous progressive electronic & melodic house DJ mix, 120-126 BPM"
    )
    guidance_val = (
        director_guidance.strip()
        or "Uninhabited architectural & atmospheric visual environments with high chapter contrast "
        "and hypnotic loop motion."
    )
    style_text = f"# Music Style\n{style_val}\n\n# Director Guidance\n{guidance_val}\n"
    (inputs_dir / "style.md").write_text(style_text, encoding="utf-8")
    return tracklist_text, style_text


class DemoStemSeparator:
    """Deterministic local DSP StemSeparator for `mvd prepare` in Demo Mode (no Demucs/GPU)."""

    def separate(
        self,
        mix_path: Path,
        vocals_out: Path,
        *,
        drums_out: Path | None = None,
    ) -> StemResult:
        samples, sr = sf.read(str(mix_path), dtype="float32", always_2d=True)
        mono = samples.mean(axis=1).astype(np.float32)
        total = len(mono)
        dur = total / max(1, sr)
        t = np.arange(total, dtype=np.float32) / max(1, sr)

        # Smooth vocal-band envelope active across the body of the track so vocal activity
        # detection finds distinct sung phrases even on arbitrary uploaded audio.
        win_start = min(1.0, dur * 0.1)
        win_end = max(win_start + 0.5, dur * 0.9)
        active = ((t >= win_start) & (t <= win_end)).astype(np.float32)
        phrase_gate = (np.sin(2 * np.pi * (0.35 / max(1.0, dur / 12.0)) * t) > -0.35).astype(
            np.float32
        )
        vocals = np.clip(mono * 0.75 * active * phrase_gate, -0.95, 0.95)
        if np.max(np.abs(vocals)) < 0.05 and total > 0:
            tone = 0.35 * np.sin(2 * np.pi * 220.0 * t) * active
            vocals = np.clip(tone.astype(np.float32), -0.95, 0.95)

        vocals_out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(vocals_out), vocals, sr)

        written_drums: Path | None = None
        if drums_out is not None:
            diff = np.diff(mono, prepend=mono[:1])
            drums = np.clip(diff * 1.4, -0.95, 0.95).astype(np.float32)
            drums_out.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(drums_out), drums, sr)
            written_drums = drums_out

        return StemResult(vocals=vocals_out, drums=written_drums)


class DemoTranscriber:
    """Deterministic local Transcriber for `mvd prepare` in Demo Mode (no faster-whisper model)."""

    def __init__(self, lyrics_hint: str = "") -> None:
        self._lyrics_hint = lyrics_hint

    def transcribe(self, audio_path: Path) -> Transcript:
        info = sf.info(str(audio_path))
        duration = max(2.0, float(info.duration))

        parsed_lines = [
            ln.text.strip() for ln in parse_lyrics(self._lyrics_hint) if ln.text.strip()
        ]
        if not parsed_lines:
            parsed_lines = [
                "Neon reflections across the midnight rain",
                "Echoes of static calling out your name",
                "We are chasing horizons through electric skies",
                "Every heartbeat burning where the shadow lies",
            ]

        span_start = min(1.0, duration * 0.08)
        span_end = max(span_start + 1.0, duration * 0.92)
        usable = max(1.0, span_end - span_start)
        seg_count = len(parsed_lines)
        slot = usable / seg_count

        segments: list[TranscriptSegment] = []
        words: list[Word] = []
        for idx, line in enumerate(parsed_lines):
            # Leave a 3.2s pause before the midpoint chorus so format_transcript_as_lyrics
            # groups verses and choruses into distinct [Section] blocks when possible.
            s0 = round(span_start + idx * slot, 3)
            s1 = round(min(duration, s0 + max(0.5, slot * 0.82)), 3)
            segments.append(TranscriptSegment(text=line, start=s0, end=s1))
            tokens = [tok for tok in line.split() if tok]
            if tokens:
                w_slot = (s1 - s0) / len(tokens)
                for w_idx, tok in enumerate(tokens):
                    w0 = round(s0 + w_idx * w_slot, 3)
                    w1 = round(min(s1, w0 + max(0.08, w_slot * 0.9)), 3)
                    words.append(Word(word=tok, start=w0, end=w1))

        return Transcript(
            segments=segments,
            words=words,
            language="en",
            multilingual=False,
        )


def enrich_demo_manifest(
    manifest: Manifest,
    music_style: str,
    director_guidance: str,
    *,
    video_style: VideoStyle = VideoStyle.LIPSYNC,
    preserve_bible: bool = False,
) -> None:
    """Populate a rich VisualBible and descriptive shot prompts when running without an LLM."""
    if manifest.mode is ProjectMode.MIX:
        return
    style_clean = music_style.strip() or "Atmospheric synthwave pop"
    guidance_clean = (
        director_guidance.strip()
        or "Cinematic anamorphic lens, moody teal and warm amber lighting, shallow depth of field"
    )

    default_wardrobe = [
        WardrobeState(
            id="street_coat",
            description=(
                "Structured charcoal trench coat over obsidian turtleneck, silver collar pin."
            ),
        ),
        WardrobeState(
            id="stage_leather",
            description=("Cropped matte-black leather jacket with crimson lining, no trench coat."),
        ),
    ]

    if video_style is VideoStyle.VISUAL:
        manifest.characters = {}
        if hasattr(manifest, "primary_character"):
            manifest.primary_character = None
        manifest.character = Character()
    else:
        named_singer_keys: list[str] = []
        for shot in manifest.shots:
            cues = section_singers(shot.section)
            if cues:
                for cue in sorted(cues):
                    slug = re.sub(r"[^a-z0-9_]+", "_", cue.lower()).strip("_") or "lead"
                    if slug not in named_singer_keys:
                        named_singer_keys.append(slug)

        if len(named_singer_keys) >= 2 and len(manifest.characters) < 2:
            manifest.characters = {
                slug: Character(
                    name=slug.replace("_", " ").title(),
                    appearance=(
                        f"Charismatic vocalist ({slug.replace('_', ' ').title()}) in their "
                        "mid-20s, expressive dark eyes, sharp cheekbones, textured hair with "
                        "rain sheen."
                    ),
                    invariants="Silver ear cuff on left ear, expressive eyes.",
                    wardrobe=list(default_wardrobe),
                )
                for slug in named_singer_keys
            }
            if hasattr(manifest, "primary_character"):
                manifest.primary_character = named_singer_keys[0]
        elif not manifest.character.appearance:
            char_name = "Protagonist" if video_style is VideoStyle.NARRATIVE else "Lead Vocalist"
            manifest.character = Character(
                name=char_name,
                appearance=(
                    "Charismatic performer in their mid-20s, expressive dark eyes, sharp "
                    "cheekbones, textured dark hair with subtle rain sheen."
                ),
                invariants="Silver ear cuff on left ear, expressive eyes.",
                wardrobe=list(default_wardrobe),
                references=manifest.character.references,
            )

    settings = manifest.visual_bible.settings or [
        SetDesign(
            name="Neon Rooftop Overlook",
            sections=["Intro", "Verse 1"],
            description=(
                f"Rain-slicked concrete rooftop overlooking blurred city towers, vintage steel "
                f"microphone stand at mid-depth, {guidance_clean}."
            ),
            movement="Slow dolly push-in and subtle handheld drift with rain backlight.",
        ),
        SetDesign(
            name="Subway Prism Corridor",
            sections=["Chorus"],
            description=(
                f"Vaulted glass corridor lined with warm amber tube lights and wet tile "
                f"reflections, {style_clean} aesthetic."
            ),
            movement="Dynamic tracking camera moving alongside the performer.",
        ),
        SetDesign(
            name="Rainy Glass Overpass",
            sections=["Bridge", "Outro"],
            description=(
                f"Elevated pedestrian skybridge with blurred headlight bokeh streaking below "
                f"wet floor-to-ceiling windows, {guidance_clean}."
            ),
            movement="Measured lateral glide across rain-streaked glass.",
        ),
    ]

    interpretation = manifest.visual_bible.interpretation or SongInterpretation(
        meaning=(
            f"A nocturnal journey through isolation and electric release, turning {manifest.title} "
            "into a tactile urban fable."
        ),
        tone="Wistful yet defiant, shifting from quiet introspection to kinetic catharsis",
        music_feel=f"{style_clean} driving steady rhythmic cuts and luminous nocturnal contrast",
        visual_motifs=[
            "Rain-slicked reflections doubling city lights",
            "Warm amber sodium lamps cutting through midnight cyan haze",
            "Passing headlight streaks framing moments of stillness",
        ],
        section_beats=[
            SectionBeat(
                section="Verse 1",
                emotion="Restless anticipation",
                visual_beat="Solitary rooftop silhouette emerging from rain mist into key light.",
                camera_energy="Measured slow push-in with steady breathing room.",
            ),
            SectionBeat(
                section="Chorus",
                emotion="Electric release",
                visual_beat="Full-frame kinetic movement down the glowing prism corridor.",
                camera_energy="Dynamic tracking motion locked to the beat.",
            ),
            SectionBeat(
                section="Outro",
                emotion="Quiet afterglow",
                visual_beat="Reflective stillness behind rain-streaked overpass glass.",
                camera_energy="Gentle lateral glide easing into stillness.",
            ),
        ],
    )
    rules = [
        "Maintain consistent 35mm anamorphic film grain and shallow depth of field.",
        "Single continuous camera movement per shot with no internal jump cuts.",
    ]
    if video_style is VideoStyle.VISUAL:
        rules.insert(1, "Keep every frame 100% characterless with no people or silhouettes.")
    elif video_style is VideoStyle.NARRATIVE:
        rules.insert(
            1,
            "Visual storytelling with natural acting; never sing or lip-sync to camera.",
        )
    else:
        rules.insert(
            1, "Keep the lead vocalist's face clearly lit with warm key light against cool sets."
        )

    if (
        guidance_clean.lower() == style_clean.lower()
        or style_clean.lower() in guidance_clean.lower()
    ):
        concept_text = f"{manifest.title}: {guidance_clean}."
    else:
        concept_text = f"{manifest.title}: {guidance_clean} set to {style_clean}."

    existing_exclusions = list(manifest.visual_bible.exclusions)
    if preserve_bible and (manifest.visual_bible.concept or manifest.visual_bible.settings):
        if not manifest.visual_bible.settings:
            manifest.visual_bible.settings = settings
        if manifest.visual_bible.interpretation is None:
            manifest.visual_bible.interpretation = interpretation
        settings = manifest.visual_bible.settings
    else:
        manifest.visual_bible = VisualBible(
            interpretation=interpretation,
            concept=concept_text,
            style=f"35mm anamorphic film photograph, {guidance_clean}",
            palette=(
                "Deep midnight cyan, sodium-vapor amber, obsidian black, soft silver highlights"
            ),
            lighting="High-contrast chiaroscuro key light with volumetric rain-mist rim light",
            negative_prompt=(
                "watermark, subtitles, text overlay, cartoon, CGI plastic skin, extra limbs, blurry"
            ),
            settings=settings,
            props=manifest.visual_bible.props,
            exclusions=existing_exclusions,
            rules=rules,
        )
    mvd_prompts.sync_bible_exclusions(manifest.visual_bible)

    wardrobe_ids = [w.id for w in manifest.character.wardrobe] or ["base"]
    midpoint = max(1, (len(manifest.shots) + 1) // 2)
    char_keys = list(manifest.characters.keys())

    for idx, shot in enumerate(manifest.shots):
        chosen_set = settings[idx % len(settings)]
        shot.setting = chosen_set.name
        if shot.type.shows_singer and video_style is not VideoStyle.VISUAL:
            shot.wardrobe = wardrobe_ids[0] if idx < midpoint else wardrobe_ids[-1]
            if not shot.singers and char_keys:
                cues = section_singers(shot.section)
                if cues is None and len(char_keys) >= 2:
                    matched = list(char_keys)
                elif cues:
                    matched = [
                        slug
                        for cue in sorted(cues)
                        if (slug := re.sub(r"[^a-z0-9_]+", "_", cue.lower()).strip("_"))
                        in manifest.characters
                    ]
                else:
                    matched = []
                if not matched:
                    matched = [
                        shot.character
                        if shot.character in manifest.characters
                        else char_keys[idx % len(char_keys)]
                    ]
                shot.character = matched[0]
                shot.characters = list(matched)
                if shot.type is ShotType.LIPSYNC or len(char_keys) >= 2:
                    shot.singers = list(matched)
        else:
            shot.wardrobe = None
        lyric_cue = f' singing "{shot.lyrics}"' if shot.lyrics else ""
        if shot.type is ShotType.LIPSYNC and video_style is VideoStyle.LIPSYNC:
            update_shot_spec(
                shot,
                framing=shot.framing,
                camera_move=CameraMove.SLOW_PUSH_IN,
                face_visibility=FaceVisibilityMode.FRONTAL,
                mouth_state=MouthStateMode.SINGING,
                still_scene=(
                    f"The lead vocalist in {chosen_set.name}{lyric_cue}, "
                    f"emotive eye contact with the lens, {guidance_clean}."
                ),
                motion_action=(
                    f"The vocalist sings the line expressively to camera{lyric_cue} "
                    "through atmospheric light."
                ),
            )
        elif shot.type is ShotType.PERFORMANCE and video_style is not VideoStyle.VISUAL:
            subject = (
                "the protagonist" if video_style is VideoStyle.NARRATIVE else "the lead vocalist"
            )
            update_shot_spec(
                shot,
                framing=shot.framing,
                camera_move=CameraMove.TRACK_LATERAL,
                face_visibility=FaceVisibilityMode.SILHOUETTE,
                mouth_state=MouthStateMode.CLOSED,
                still_scene=(
                    f"{subject.capitalize()} moving through {chosen_set.name}, "
                    f"dramatic silhouette and rim light, {guidance_clean}."
                ),
                motion_action=(
                    f"{subject.capitalize()} moves naturally with the rhythm across the set."
                ),
            )
        else:
            update_shot_spec(
                shot,
                framing=shot.framing,
                camera_move=CameraMove.PAN_RIGHT,
                face_visibility=FaceVisibilityMode.NONE,
                mouth_state=MouthStateMode.NONE,
                still_scene=(
                    f"Establishing view of {chosen_set.name}, empty atmospheric space, "
                    f"{guidance_clean}."
                ),
                motion_action=(
                    f"Rain droplets and light reflections shimmer in shallow focus across "
                    f"{chosen_set.name}."
                ),
            )


def render_demo_png(prompt: str, seed: int, width: int, height: int) -> bytes:
    """Render a high-sharpness cinematic storyboard image so ImageQC passes cleanly."""
    w = max(256, int(width or 1280))
    h = max(256, int(height or 720))

    digest = hashlib.sha256(f"{seed}:{prompt}".encode()).digest()
    rng = np.random.default_rng(int.from_bytes(digest[:8], "big"))

    # Base gradient + high-frequency film grain so Laplacian sharpness > 250
    y_grad = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    x_grad = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]

    r_base = int(25 + (digest[0] % 70))
    g_base = int(30 + (digest[1] % 80))
    b_base = int(55 + (digest[2] % 110))

    r_chan = np.clip(r_base + 70 * (1.0 - y_grad) + 45 * x_grad, 0, 255)
    g_chan = np.clip(g_base + 55 * y_grad + 35 * (1.0 - x_grad), 0, 255)
    b_chan = np.clip(b_base + 95 * (1.0 - 0.5 * y_grad) + 20 * x_grad, 0, 255)

    rgb = np.stack([r_chan, g_chan, b_chan], axis=-1).astype(np.float32)
    # Structured micro-texture ensures crisp Laplacian variance for ImageQC sharpness check
    checker = (((np.arange(h)[:, None] % 4 < 2) ^ (np.arange(w)[None, :] % 4 < 2)) * 18.0).astype(
        np.float32
    )
    grain = rng.normal(0.0, 14.0, size=(h, w, 3)).astype(np.float32)
    rgb = np.clip(rgb + grain + checker[:, :, None], 0, 255).astype(np.uint8)

    img = Image.fromarray(rgb, mode="RGB")
    draw = ImageDraw.Draw(img)

    accent = (
        int(180 + (digest[3] % 70)),
        int(140 + (digest[4] % 90)),
        int(90 + (digest[5] % 120)),
    )

    is_ref_sheet = "four-panel" in prompt.lower() or "turnaround" in prompt.lower()
    if is_ref_sheet:
        panel_w = w // 4
        labels = ["FRONT", "PROFILE", "3/4 VIEW", "FACE MACRO"]
        for i in range(4):
            x0 = i * panel_w + 12
            x1 = (i + 1) * panel_w - 12
            draw.rectangle([x0, 16, x1, h - 16], outline=accent, width=3)
            cx = (x0 + x1) // 2
            cy = h // 2 - 20
            head_r = min(panel_w, h) // (5 if i < 3 else 3)
            draw.ellipse(
                [cx - head_r, cy - head_r, cx + head_r, cy + head_r],
                fill=(45, 52, 72),
                outline=(235, 215, 190),
                width=3,
            )
            if i < 3:
                shoulder_w = head_r * 2
                draw.rounded_rectangle(
                    [cx - shoulder_w, cy + head_r + 6, cx + shoulder_w, h - 40],
                    radius=16,
                    fill=(32, 38, 54),
                    outline=accent,
                    width=2,
                )
            draw.text((x0 + 14, 26), labels[i], fill=(245, 245, 250))
    else:
        # Cinematic rule-of-thirds grid & focal subject
        for frac in (1 / 3, 2 / 3):
            gx = int(w * frac)
            gy = int(h * frac)
            draw.line([(gx, 0), (gx, h)], fill=(255, 255, 255), width=1)
            draw.line([(0, gy), (w, gy)], fill=(255, 255, 255), width=1)

        # Horizon & stage lighting beams
        horizon_y = int(h * 0.65)
        draw.line([(0, horizon_y), (w, horizon_y)], fill=accent, width=2)
        cx, cy = w // 2, int(h * 0.45)
        radius = min(w, h) // 5
        draw.ellipse(
            [cx - radius, cy - radius, cx + radius, cy + radius],
            fill=(30, 36, 52),
            outline=accent,
            width=4,
        )
        draw.rounded_rectangle(
            [cx - int(radius * 1.6), cy + radius + 8, cx + int(radius * 1.6), horizon_y + 60],
            radius=20,
            fill=(24, 28, 42),
            outline=(220, 225, 240),
            width=2,
        )

        # Slate bar at bottom
        draw.rectangle([0, h - 78, w, h], fill=(12, 15, 24))
        draw.line([(0, h - 78), (w, h - 78)], fill=accent, width=2)
        clean_prompt = " ".join(prompt.split())
        line1 = clean_prompt[:110] + ("..." if len(clean_prompt) > 110 else "")
        line2 = f"SONGFILM STUDIO FRAME  |  SEED {seed}  |  {w}x{h}"
        draw.text((20, h - 64), line2, fill=accent)
        draw.text((20, h - 38), line1, fill=(235, 238, 245))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@functools.lru_cache(maxsize=32)
def _render_cached_demo_mp4(w: int, h: int, rate: int, duration_tenths: int) -> bytes:
    duration = duration_tenths / 10.0
    with tempfile.TemporaryDirectory() as tmpdir:
        out_path = Path(tmpdir) / "demo_clip.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc2=s={w}x{h}:r={rate}:d={duration}",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                str(out_path),
            ],
            check=True,
            timeout=30,
        )
        return out_path.read_bytes()


def render_demo_mp4(width: int, height: int, fps: int, num_frames: int) -> bytes:
    """Render a valid H.264 MP4 clip with smooth motion that passes VideoQC."""
    w = max(256, int(width or 1280))
    h = max(256, int(height or 720))
    rate = max(12, int(fps or 24))
    frames = max(rate * 2, int(num_frames or rate * 5))
    duration = round(max(2.0, frames / rate + 0.5), 2)
    return _render_cached_demo_mp4(w, h, rate, int(duration * 10))


class _DemoComfyServer:
    """In-memory mock ComfyUI HTTP handler compatible with mvdirector.comfy.client.ComfyClient."""

    def __init__(self) -> None:
        self.queued: dict[str, dict[str, Any]] = {}
        self.uploads: list[str] = []
        self._counter = 0

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={"system": {"os": "darwin", "demo": True}})
        if path == "/free":
            return httpx.Response(200, json={})
        if path == "/upload/image":
            name = f"upload_{len(self.uploads)}.png"
            self.uploads.append(name)
            match = re.search(rb'filename="([^"]+)"', request.content)
            if match:
                name = match.group(1).decode("utf-8", errors="ignore")
            return httpx.Response(200, json={"name": name, "subfolder": "mvdirector"})
        if path == "/prompt":
            body = json.loads(request.content)
            self._counter += 1
            prompt_id = f"demo_job_{self._counter}"
            self.queued[prompt_id] = body.get("prompt", {})
            return httpx.Response(200, json={"prompt_id": prompt_id})
        if path == "/history" and request.method == "POST":
            # mvdirector deletes a prompt's history once its output is downloaded
            # (comfy.cleanup_after_download); forget the graph as ComfyUI would.
            try:
                body = json.loads(request.content or b"{}")
            except ValueError:
                return httpx.Response(400)
            if not isinstance(body, dict):
                return httpx.Response(400)
            if body.get("clear") is True:
                self.queued.clear()
            for prompt_id in body.get("delete") or []:
                if isinstance(prompt_id, str):
                    self.queued.pop(prompt_id, None)
            return httpx.Response(200)
        if path.startswith("/history/"):
            prompt_id = path.rsplit("/", 1)[1]
            graph = self.queued.get(prompt_id, {})
            sampler_inputs = graph.get("2", {}).get("inputs", {})
            load_inputs = graph.get("3", {}).get("inputs", {})
            is_video = bool(sampler_inputs.get("length", 0)) or bool(load_inputs.get("video"))
            ext = ".mp4" if is_video else ".png"
            entry = {
                "status": {"status_str": "success", "completed": True},
                "outputs": {
                    "9": {
                        "images": [
                            {
                                "filename": f"{prompt_id}{ext}",
                                "subfolder": "",
                                "type": "output",
                            }
                        ]
                    }
                },
            }
            return httpx.Response(200, json={prompt_id: entry})
        if path == "/view":
            filename = request.url.params.get("filename", "out.png")
            prompt_id = filename.rsplit(".", 1)[0]
            graph = self.queued.get(prompt_id, {})
            prompt_inputs = graph.get("1", {}).get("inputs", {})
            sampler_inputs = graph.get("2", {}).get("inputs", {})
            text = str(prompt_inputs.get("text", "SongFilm frame"))
            seed = int(sampler_inputs.get("seed", 1234))
            width = int(sampler_inputs.get("width", 1280) or 1280)
            height = int(sampler_inputs.get("height", 720) or 720)
            fps = int(sampler_inputs.get("fps", 24) or 24)
            length = int(sampler_inputs.get("length", 0) or 0)
            if filename.endswith(".mp4"):
                content = render_demo_mp4(width, height, fps, length)
            else:
                content = render_demo_png(text, seed, width, height)
            return httpx.Response(200, content=content)
        return httpx.Response(404)


class DemoComfyProvider:
    """ComfyEndpointProvider that yields an in-memory Demo ComfyClient."""

    def __init__(self) -> None:
        self._server = _DemoComfyServer()

    @contextmanager
    def lease(self, project: Project) -> Iterator[ComfyClient]:
        client = ComfyClient(
            project.config.comfy,
            transport=self._server.transport(),
            sleep=lambda _: None,
        )
        try:
            yield client
        finally:
            client.close()
