# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Automatic local lyric transcription before analysis/planning when lyrics are missing."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from mvdirector.audio.lyrics import Transcript, TranscriptSegment, Word
from mvdirector.audio.prepare import InferredInputsReply
from mvdirector.models import ProjectMode, VideoStyle

from songfilm_api import service


def _wav_bytes(duration_s: float = 2.0, sr: int = 22050, freq_hz: float = 220.0) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.2 * np.sin(2.0 * np.pi * freq_hz * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def _create_live_project(
    client: TestClient,
    title: str = "Untranscribed Track",
    *,
    video_style: str = "lipsync",
) -> str:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "",
            "director_guidance": "",
            "demo_mode": False,
            "video_style": video_style,
        },
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


def _fake_transcript() -> Transcript:
    words = [
        Word(word="Morning", start=0.2, end=0.5),
        Word(word="trains", start=0.55, end=0.9),
        Word(word="roll", start=0.95, end=1.2),
        Word(word="past", start=1.25, end=1.5),
    ]
    segments = [TranscriptSegment(start=0.2, end=1.5, text="Morning trains roll past")]
    return Transcript(words=words, segments=segments, language="en")


def _stub_faster_whisper_installed(monkeypatch: pytest.MonkeyPatch, *, installed: bool) -> None:
    real_find_spec = service.importlib_util.find_spec

    def _fake_find_spec(name: str, package: str | None = None) -> Any:
        if name == "faster_whisper":
            return object() if installed else None
        return real_find_spec(name, package)

    monkeypatch.setattr(service.importlib_util, "find_spec", _fake_find_spec)


def test_auto_transcribe_populates_lyrics_and_timestamps_without_sending_audio(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _create_live_project(client, title="Commuter Song", video_style="lipsync")
    up = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("song.wav", _wav_bytes(), "audio/wav")},
    )
    assert up.status_code == 200, up.text

    project = service.open_project(pid)
    # Seed unmodified starter placeholder to ensure it is treated as missing lyrics too.
    project.write_text(
        "inputs/lyrics.txt",
        "[Verse 1]\nReplace this file with your lyrics, one line per sung line\n"
        "Section tags in square brackets are kept as labels, not sung\n\n"
        "[Chorus]\nPaste the same lyrics you gave Suno\n",
    )

    _stub_faster_whisper_installed(monkeypatch, installed=True)

    transcribe_calls: list[Path] = []
    infer_audio_paths: list[Path | None] = []

    class _FakeTranscriber:
        def __init__(self, **_: Any) -> None:
            pass

        def transcribe(self, path: Path) -> Transcript:
            transcribe_calls.append(path)
            return _fake_transcript()

    class _DummyLLM:
        def close(self) -> None:
            pass

    def _fake_infer(
        transcript: Transcript,
        summary: Any,
        *,
        llm: Any,
        audio_path: Path | None = None,
    ) -> tuple[InferredInputsReply, bool]:
        infer_audio_paths.append(audio_path)
        return (
            InferredInputsReply(
                lyrics="[Verse 1]\nMorning trains roll past",
                music_style="acoustic folk",
                visual_direction="sunlit station platform",
            ),
            True,
        )

    monkeypatch.setattr(service.mvd_audio_lyrics, "WhisperTranscriber", _FakeTranscriber)
    monkeypatch.setattr(service.mvd_llm_factory, "build_llm", lambda *a, **kw: _DummyLLM())
    monkeypatch.setattr(service.mvd_prepare, "infer_inputs_from_transcript", _fake_infer)

    style_before = (project.root / "inputs" / "style.md").read_text(encoding="utf-8")

    changed = service._ensure_transcribed_lyrics_for_vocal_track(
        project,
        demo_mode=False,
        effective_style=VideoStyle.LIPSYNC,
        project_id=pid,
    )
    assert changed is True
    assert len(transcribe_calls) == 1
    # Privacy invariant: raw audio must NEVER be forwarded to the text LLM.
    assert infer_audio_paths == [None]

    lyrics_written = (project.root / "inputs" / "lyrics.txt").read_text(encoding="utf-8")
    assert "[Verse 1]" in lyrics_written
    assert "Morning trains roll past" in lyrics_written
    # Style brief must remain untouched.
    assert (project.root / "inputs" / "style.md").read_text(encoding="utf-8") == style_before

    # Inferred marker and word timestamps must both be persisted and wired into config.
    marker = service.mvd_prepare.inferred_lyrics_marker(project.root / "inputs" / "lyrics.txt")
    assert marker.is_file()
    reloaded = service.open_project(pid)
    assert reloaded.config.inputs.word_timestamps == "inputs/word_timestamps.json"
    wt = json.loads((project.root / "inputs" / "word_timestamps.json").read_text(encoding="utf-8"))
    assert [w["word"] for w in wt] == ["Morning", "trains", "roll", "past"]

    # Second call must be a no-op because real lyrics are now present.
    changed_again = service._ensure_transcribed_lyrics_for_vocal_track(
        reloaded,
        demo_mode=False,
        effective_style=VideoStyle.LIPSYNC,
        project_id=pid,
    )
    assert changed_again is False
    assert len(transcribe_calls) == 1


def test_auto_transcribe_preserves_user_lyrics_and_skips_whisper(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _create_live_project(client, title="User Lyrics Track")
    up = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("song.wav", _wav_bytes(), "audio/wav")},
        data={"lyrics_text": "[Verse 1]\nKeep my exact words intact\n"},
    )
    assert up.status_code == 200, up.text

    _stub_faster_whisper_installed(monkeypatch, installed=True)
    called = False

    class _FailTranscriber:
        def __init__(self, **_: Any) -> None:
            nonlocal called
            called = True

    monkeypatch.setattr(service.mvd_audio_lyrics, "WhisperTranscriber", _FailTranscriber)
    project = service.open_project(pid)
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project,
            demo_mode=False,
            effective_style=VideoStyle.LIPSYNC,
            project_id=pid,
        )
        is False
    )
    assert called is False
    assert "Keep my exact words intact" in (project.root / "inputs" / "lyrics.txt").read_text(
        encoding="utf-8"
    )


def test_auto_transcribe_skips_demo_mix_visual_and_missing_dependency(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _create_live_project(client, title="Boundary Track")
    up = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("song.wav", _wav_bytes(), "audio/wav")},
    )
    assert up.status_code == 200, up.text
    project = service.open_project(pid)

    _stub_faster_whisper_installed(monkeypatch, installed=True)
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project, demo_mode=True, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is False
    )
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project, demo_mode=False, effective_style=VideoStyle.VISUAL, project_id=pid
        )
        is False
    )
    project.config.mode = ProjectMode.MIX
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project, demo_mode=False, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is False
    )
    project.config.mode = ProjectMode.STANDARD
    _stub_faster_whisper_installed(monkeypatch, installed=False)
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project, demo_mode=False, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is False
    )


def test_auto_transcribe_caches_instrumental_attempt_until_audio_changes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _create_live_project(client, title="Ambient Instrumental", video_style="narrative")
    up = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("inst1.wav", _wav_bytes(freq_hz=220.0), "audio/wav")},
    )
    assert up.status_code == 200, up.text
    _stub_faster_whisper_installed(monkeypatch, installed=True)

    calls: list[Path] = []

    class _EmptyTranscriber:
        def __init__(self, **_: Any) -> None:
            pass

        def transcribe(self, path: Path) -> Transcript:
            calls.append(path)
            return Transcript(words=[], segments=[], language="en")

    monkeypatch.setattr(service.mvd_audio_lyrics, "WhisperTranscriber", _EmptyTranscriber)
    project = service.open_project(pid)
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project, demo_mode=False, effective_style=VideoStyle.NARRATIVE, project_id=pid
        )
        is False
    )
    assert len(calls) == 1

    # Re-running on the identical audio must hit the cached attempt marker and skip Whisper.
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project, demo_mode=False, effective_style=VideoStyle.NARRATIVE, project_id=pid
        )
        is False
    )
    assert len(calls) == 1

    # Uploading a different audio file invalidates the marker and allows transcription again.
    up2 = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("inst2.wav", _wav_bytes(freq_hz=440.0), "audio/wav")},
    )
    assert up2.status_code == 200, up2.text
    project2 = service.open_project(pid)
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project2, demo_mode=False, effective_style=VideoStyle.NARRATIVE, project_id=pid
        )
        is False
    )
    assert len(calls) == 2


def test_auto_transcribe_falls_back_to_heuristic_when_llm_fails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _create_live_project(client, title="Fallback Track")
    up = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("song.wav", _wav_bytes(), "audio/wav")},
    )
    assert up.status_code == 200, up.text
    _stub_faster_whisper_installed(monkeypatch, installed=True)

    class _FakeTranscriber:
        def __init__(self, **_: Any) -> None:
            pass

        def transcribe(self, path: Path) -> Transcript:
            return _fake_transcript()

    class _BrokenLLM:
        def close(self) -> None:
            pass

    real_infer = service.mvd_prepare.infer_inputs_from_transcript

    def _fail_when_llm(
        transcript: Transcript,
        summary: Any,
        *,
        llm: Any,
        audio_path: Path | None = None,
    ) -> tuple[InferredInputsReply, bool]:
        assert audio_path is None
        if llm is not None:
            raise RuntimeError("transient llm timeout")
        return real_infer(transcript, summary, llm=None, audio_path=None)

    monkeypatch.setattr(service.mvd_audio_lyrics, "WhisperTranscriber", _FakeTranscriber)
    monkeypatch.setattr(service.mvd_llm_factory, "build_llm", lambda *a, **kw: _BrokenLLM())
    monkeypatch.setattr(service.mvd_prepare, "infer_inputs_from_transcript", _fail_when_llm)

    project = service.open_project(pid)
    changed = service._ensure_transcribed_lyrics_for_vocal_track(
        project, demo_mode=False, effective_style=VideoStyle.LIPSYNC, project_id=pid
    )
    assert changed is True
    assert "Morning trains roll past" in (project.root / "inputs" / "lyrics.txt").read_text(
        encoding="utf-8"
    )


def test_auto_transcribe_rejects_symlinked_lyrics_target(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _create_live_project(client, title="Symlink Security")
    up = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("song.wav", _wav_bytes(), "audio/wav")},
    )
    assert up.status_code == 200, up.text
    project = service.open_project(pid)
    outside = tmp_path / "outside.txt"
    outside.write_text("", encoding="utf-8")
    lyrics_path = project.root / "inputs" / "lyrics.txt"
    lyrics_path.unlink(missing_ok=True)
    lyrics_path.symlink_to(outside)

    _stub_faster_whisper_installed(monkeypatch, installed=True)
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            project, demo_mode=False, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is False
    )
    assert outside.read_text(encoding="utf-8") == ""


def test_replacing_audio_clears_word_timestamps_config_field(client: TestClient) -> None:
    pid = _create_live_project(client, title="Replace Audio Track")
    up = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("song1.wav", _wav_bytes(freq_hz=220.0), "audio/wav")},
    )
    assert up.status_code == 200, up.text

    project = service.open_project(pid)
    project.write_text("inputs/word_timestamps.json", "[]\n")
    project.config.inputs.word_timestamps = "inputs/word_timestamps.json"
    service._write_project_config(project.root, project.config)

    up2 = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("song2.wav", _wav_bytes(freq_hz=330.0), "audio/wav")},
    )
    assert up2.status_code == 200, up2.text

    reloaded = service.open_project(pid)
    assert reloaded.config.inputs.word_timestamps is None
    assert not (reloaded.root / "inputs" / "word_timestamps.json").exists()
