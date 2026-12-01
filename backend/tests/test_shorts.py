# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Unit and API tests for intelligent Shorts generation and FFmpeg rendering."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient
from mvdirector.models import (
    Analysis,
    AnalyzedChapter,
    AudioCues,
    AudioSlice,
    LyricLine,
    Manifest,
    MixChapter,
    ProjectMode,
    Shot,
    ShotType,
    TimeSpan,
)

from songfilm_api import service, shorts


def _make_single_song_fixtures(
    duration: float = 240.0,
) -> tuple[Analysis, Manifest]:
    bars = [i * 2.0 for i in range(int(duration // 2))]
    # Craft clear energy profile: verse (0.4), chorus drop (0.95 at 60s),
    # bridge valley (0.25 at 130s), final switch-up peak (0.92 at 175s), outro (0.45)
    bar_intensity: list[float] = []
    for t in bars:
        if 58 <= t <= 95:
            bar_intensity.append(0.92)
        elif 122 <= t <= 152:
            bar_intensity.append(0.24)
        elif 172 <= t <= 205:
            bar_intensity.append(0.94)
        elif 15 <= t <= 55:
            bar_intensity.append(0.48)
        else:
            bar_intensity.append(0.40)

    analysis = Analysis(
        duration=duration,
        tempo_bpm=120.0,
        beats=[i * 0.5 for i in range(int(duration * 2))],
        bars=bars,
        bar_intensity=bar_intensity,
        vocal_windows=[
            TimeSpan(start=16.0, end=52.0),
            TimeSpan(start=60.0, end=92.0),
            TimeSpan(start=124.0, end=150.0),
            TimeSpan(start=176.0, end=204.0),
        ],
        lyric_lines=[
            LyricLine(
                text="Walking through the neon rain tonight",
                section="Verse 1",
                start=18.0,
                end=24.0,
                timing_source="aligned",
            ),
            LyricLine(
                text="Every shadow whispers out your name",
                section="Verse 1",
                start=25.0,
                end=32.0,
                timing_source="aligned",
            ),
            LyricLine(
                text="Hold me when the skyline breaks apart",
                section="Chorus",
                start=62.0,
                end=70.0,
                timing_source="aligned",
            ),
            LyricLine(
                text="Quiet in the eye of the storm",
                section="Bridge",
                start=128.0,
                end=136.0,
                timing_source="aligned",
            ),
        ],
        cues=AudioCues(
            first_lift=18.0,
            main_peak=62.0,
            second_peak=176.0,
            breakdown=132.0,
            confidence="high",
        ),
    )

    def _shot(
        sid: str,
        idx: int,
        start: float,
        end: float,
        shot_type: ShotType,
        section: str,
        intensity: float,
        lyrics: str = "",
    ) -> Shot:
        return Shot(
            id=sid,
            index=idx,
            start=start,
            end=end,
            type=shot_type,
            section=section,
            intensity=intensity,
            lyrics=lyrics,
            audio_slice=AudioSlice(
                path=f"assets/audio/{sid}.wav", start=start, end=end, head_handle=0.0
            ),
            num_frames=max(1, int((end - start) * 24)),
        )

    shots = [
        _shot("s001", 0, 0.0, 16.0, ShotType.BROLL, "Intro", 0.35),
        _shot(
            "s002",
            1,
            16.0,
            54.0,
            ShotType.LIPSYNC,
            "Verse 1",
            0.48,
            "Walking through the neon rain tonight / Every shadow whispers out your name",
        ),
        _shot(
            "s003",
            2,
            54.0,
            96.0,
            ShotType.LIPSYNC,
            "Chorus",
            0.92,
            "Hold me when the skyline breaks apart",
        ),
        _shot(
            "s004",
            3,
            96.0,
            122.0,
            ShotType.PERFORMANCE,
            "Verse 2",
            0.55,
            "Still chasing the glow across the glass",
        ),
        _shot(
            "s005",
            4,
            122.0,
            154.0,
            ShotType.LIPSYNC,
            "Bridge",
            0.25,
            "Quiet in the eye of the storm",
        ),
        _shot(
            "s006",
            5,
            154.0,
            210.0,
            ShotType.LIPSYNC,
            "Final Chorus",
            0.94,
            "Hold me when the skyline breaks apart",
        ),
        _shot("s007", 6, 210.0, duration, ShotType.BROLL, "Outro", 0.38),
    ]
    manifest = Manifest(
        mode=ProjectMode.STANDARD,
        title="Neon Rain",
        duration=duration,
        fps=24,
        shots=shots,
    )
    return analysis, manifest


def _make_mix_fixtures(num_chapters: int, chapter_seconds: float) -> tuple[Analysis, Manifest]:
    duration = num_chapters * chapter_seconds
    genres_cycle = [
        (["deep house"], ["hypnotic", "warm"], 122.0, 0.55, "8A"),
        (["deep house"], ["grooving", "warm"], 123.0, 0.65, "8A"),
        (["melodic techno"], ["driving", "dark"], 126.0, 0.85, "9A"),
        (["melodic techno"], ["euphoric", "peak"], 127.0, 0.92, "9A"),
        (["progressive trance"], ["uplifting", "bright"], 134.0, 0.88, "10A"),
        (["ambient breakbeat"], ["dreamy", "chill"], 116.0, 0.42, "7A"),
    ]
    analyzed_chapters: list[AnalyzedChapter] = []
    manifest_chapters: list[MixChapter] = []
    for i in range(num_chapters):
        g_tags, m_tags, bpm, energy, key = genres_cycle[i % len(genres_cycle)]
        start = i * chapter_seconds
        end = (i + 1) * chapter_seconds
        ch_id = f"ch{i + 1:02d}"
        title = f"Track {i + 1}"
        artist = f"Artist {i + 1}"
        analyzed_chapters.append(
            AnalyzedChapter(
                id=ch_id,
                index=i,
                start=start,
                end=end,
                title=title,
                artist=artist,
                bpm=bpm,
                key=key,
                energy=energy,
                mood_tags=m_tags,
                genre_tags=g_tags,
                cues=AudioCues(
                    first_lift=start + 15.0,
                    main_peak=start + chapter_seconds * 0.5,
                    confidence="high",
                ),
            )
        )
        manifest_chapters.append(
            MixChapter(
                id=ch_id,
                index=i,
                start=start,
                end=end,
                title=title,
                artist=artist,
                bpm=bpm,
                energy=energy,
                mood_tags=m_tags,
                genre_tags=g_tags,
            )
        )

    analysis = Analysis(
        duration=duration,
        tempo_bpm=126.0,
        beats=[],
        bars=[],
        bar_intensity=[],
        vocal_windows=[],
        chapters=analyzed_chapters,
    )
    manifest = Manifest(
        mode=ProjectMode.MIX,
        title="Midnight Session",
        duration=duration,
        fps=24,
        chapters=manifest_chapters,
        shots=[],
    )
    return analysis, manifest


def test_detect_shorts_profile_tiers() -> None:
    spec, count = shorts.detect_shorts_profile(210.0, ProjectMode.STANDARD, 0)
    assert spec.id == "single_song"
    assert 3 <= count <= 5
    assert spec.min_seconds == 15.0 and spec.max_seconds == 35.0

    spec_med, count_med = shorts.detect_shorts_profile(22 * 60.0, ProjectMode.MIX, 6)
    assert spec_med.id == "short_medium_mix"
    assert 5 <= count_med <= 8
    assert spec_med.min_seconds == 25.0 and spec_med.max_seconds == 45.0

    spec_full, count_full = shorts.detect_shorts_profile(58 * 60.0, ProjectMode.MIX, 16)
    assert spec_full.id == "full_mix"
    assert 8 <= count_full <= 12
    assert spec_full.min_seconds == 30.0 and spec_full.max_seconds == 45.0


def test_plan_single_song_structural_contrast() -> None:
    analysis, manifest = _make_single_song_fixtures(duration=240.0)
    spec, default_clips, clips = shorts.plan_shorts(
        duration=240.0,
        mode=ProjectMode.STANDARD,
        analysis=analysis,
        manifest=manifest,
    )
    assert spec.id == "single_song"
    assert default_clips == 5
    assert len(clips) == 5

    categories = {c.category for c in clips}
    assert "drop" in categories
    assert "emotional_lyric" in categories
    assert "seamless_loop" in categories

    # Zero-latency drop starts ~1 bar (~2s) before main_peak (62s), not an 8-bar buildup
    drop_clip = next(c for c in clips if c.category == "drop")
    assert 58.0 <= drop_clip.start <= 62.0
    assert 15.0 <= drop_clip.duration <= 25.0

    # Seamless loop is marked is_loop and phrase-aligned to a multiple of 4 bars
    loop_clip = next(c for c in clips if c.category == "seamless_loop")
    assert loop_clip.is_loop is True
    assert loop_clip.bar_count is not None and loop_clip.bar_count % 4 == 0
    assert 15.0 <= loop_clip.duration <= 20.0

    # Staggered rollout days (Day 1, Day 3, Day 5, ...)
    rollout_days = sorted(c.rollout_day for c in clips)
    assert rollout_days[0] == 1
    assert all(rollout_days[i] - rollout_days[i - 1] >= 2 for i in range(1, len(rollout_days)))

    # Chronological order, bounded durations, bar-aligned, no heavy overlap
    for i, clip in enumerate(clips):
        assert 15.0 <= clip.duration <= 35.0
        assert 0.0 <= clip.start < clip.end <= 240.0
        if i > 0:
            assert clip.start >= clips[i - 1].start
            assert (
                shorts._overlap_ratio(clips[i - 1].start, clips[i - 1].end, clip.start, clip.end)
                <= 0.16
            )


def test_plan_short_medium_mix_moments() -> None:
    analysis, manifest = _make_mix_fixtures(num_chapters=6, chapter_seconds=220.0)
    spec, default_clips, clips = shorts.plan_shorts(
        duration=analysis.duration,
        mode=ProjectMode.MIX,
        analysis=analysis,
        manifest=manifest,
    )
    assert spec.id == "short_medium_mix"
    assert 5 <= default_clips <= 8
    assert len(clips) == default_clips

    categories = {c.category for c in clips}
    assert {"seamless_transition", "peak_drop", "tracklist_reveal", "mini_medley"}.issubset(
        categories
    )
    medley = next(c for c in clips if c.category == "mini_medley")
    assert len(medley.segments) >= 4
    assert medley.hook_text and "→" in medley.hook_text
    for clip in clips:
        assert 20.0 <= clip.duration <= 45.0


def test_plan_full_mix_anchors_handoffs_and_mood_shifts() -> None:
    analysis, manifest = _make_mix_fixtures(num_chapters=14, chapter_seconds=240.0)
    spec, default_clips, clips = shorts.plan_shorts(
        duration=analysis.duration,
        mode=ProjectMode.MIX,
        analysis=analysis,
        manifest=manifest,
    )
    assert spec.id == "full_mix"
    assert 8 <= default_clips <= 12
    assert len(clips) == default_clips

    categories = {c.category for c in clips}
    assert "opening_anchor" in categories
    assert "closing_anchor" in categories
    assert "beat_matched_handoff" in categories
    assert "mood_shift" in categories
    assert "hidden_gem" in categories
    assert "mini_medley" in categories

    gem = next(c for c in clips if c.category == "hidden_gem")
    assert gem.start >= analysis.duration * 0.40
    for clip in clips:
        assert 20.0 <= clip.duration <= 45.0
        assert clip.duration <= shorts.MAX_SHORT_SECONDS


def _create_synthetic_video(dest: Path, duration: float = 24.0) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=640x360:rate=24:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(dest),
        ],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    )


def _probe_dimensions(video_path: Path) -> tuple[int, int]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(video_path),
        ],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    )
    stream = json.loads(proc.stdout)["streams"][0]
    return int(stream["width"]), int(stream["height"])


def test_shorts_api_end_to_end_and_ffmpeg_render(client: TestClient) -> None:
    create_resp = client.post(
        "/api/projects",
        json={"title": "Shorts Demo Song", "demo_mode": True, "mode": "standard"},
    )
    assert create_resp.status_code == 201
    project_id = create_resp.json()["id"]

    # Before assembly: unavailable, and plan/generate return 400
    state_before = client.get(f"/api/projects/{project_id}/shorts")
    assert state_before.status_code == 200
    assert state_before.json()["available"] is False
    assert client.post(f"/api/projects/{project_id}/shorts/plan").status_code == 400

    # Attach a real 24s synthetic assembled video to the project workspace
    project = service.open_project(project_id)
    final_mp4 = project.root / "output" / "final_preview.mp4"
    _create_synthetic_video(final_mp4, duration=24.0)
    service._save_project_meta(
        project_id, assembled_video_path="output/final_preview.mp4", stage="assembled"
    )

    # Plan shorts
    plan_resp = client.post(
        f"/api/projects/{project_id}/shorts/plan",
        json={"clip_count": 3, "min_duration": 5.0, "max_duration": 8.0},
    )
    assert plan_resp.status_code == 200
    plan_data = plan_resp.json()
    assert plan_data["profile"]["id"] == "single_song"
    assert len(plan_data["clips"]) == 3

    # Generate 2 vertical 9:16 crop shorts with custom specs for fast render
    gen_resp = client.post(
        f"/api/projects/{project_id}/shorts/generate",
        json={
            "aspect_ratio": "9:16",
            "reframe_mode": "crop",
            "clips": [
                {
                    "start": 1.0,
                    "end": 5.0,
                    "title": "Opening Hook",
                    "category": "vocal_hook",
                    "reason": "Hook test",
                },
                {
                    "start": 10.0,
                    "end": 14.0,
                    "title": "Main Drop",
                    "category": "drop",
                    "reason": "Drop test",
                },
            ],
        },
    )
    assert gen_resp.status_code == 200
    state = gen_resp.json()
    assert state["available"] is True
    assert state["aspect_ratio"] == "9:16"
    assert state["reframe_mode"] == "crop"
    assert len(state["clips"]) == 2

    first_clip = state["clips"][0]
    assert first_clip["video_path"].startswith("output/shorts/")
    assert first_clip["thumbnail_path"].startswith("output/shorts/")

    # Verify rendered MP4 dimensions are 1080x1920 and files are servable
    mp4_abs = project.path(first_clip["video_path"])
    assert _probe_dimensions(mp4_abs) == (1080, 1920)
    file_resp = client.get(f"/api/projects/{project_id}/files/{first_clip['video_path']}")
    assert file_resp.status_code == 200
    assert len(file_resp.content) > 1000

    # Blur-pad 9:16 mode + multi-segment Mini-Medley supercut renders cleanly at 1080x1920
    blur_resp = client.post(
        f"/api/projects/{project_id}/shorts/generate",
        json={
            "aspect_ratio": "9:16",
            "reframe_mode": "blur_pad",
            "clips": [
                {
                    "start": 1.0,
                    "end": 10.0,
                    "title": "Mini-Medley Preview",
                    "category": "mini_medley",
                    "hook_text": "0:01 → 0:08 → 0:16",
                    "segments": [
                        {"start": 1.0, "end": 4.0, "label": "0:01 · Track 1"},
                        {"start": 8.0, "end": 11.0, "label": "0:08 · Track 2"},
                        {"start": 16.0, "end": 19.0, "label": "0:16 · Track 3"},
                    ],
                }
            ],
        },
    )
    assert blur_resp.status_code == 200
    blur_clips = blur_resp.json()["clips"]
    assert len(blur_clips) == 1
    assert blur_clips[0]["category"] == "mini_medley"
    assert len(blur_clips[0]["segments"]) == 3
    assert blur_clips[0]["duration"] == 9.0
    assert _probe_dimensions(project.path(blur_clips[0]["video_path"])) == (1080, 1920)
    # Stale short_02.mp4 from the previous 2-clip run should be cleaned up
    assert not (project.root / "output" / "shorts" / "short_02.mp4").exists()

    # Invalid short_id rejected
    bad_del = client.delete(f"/api/projects/{project_id}/shorts/bad..id")
    assert bad_del.status_code == 400

    # Delete single short
    del_resp = client.delete(f"/api/projects/{project_id}/shorts/short_01")
    assert del_resp.status_code == 200
    assert del_resp.json()["clips"] == []
    assert not (project.root / "output" / "shorts" / "short_01.mp4").exists()

    # Clear all shorts is idempotent
    clear_resp = client.delete(f"/api/projects/{project_id}/shorts")
    assert clear_resp.status_code == 200
    assert clear_resp.json()["clips"] == []
