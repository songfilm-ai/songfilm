# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for folder stem-pack ingestion, prepare lyric sync, and mix polish timeouts."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from songfilm_api import audio_polish, service


def _wav_bytes(duration_s: float = 0.5, sr: int = 22050, freq: float = 220.0) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.2 * np.sin(2.0 * np.pi * freq * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def test_upload_stem_pack_folder_ignores_os_junk_and_separates_master_mix(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Unrelated Project Name", "demo_mode": False},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    lead_wav = _wav_bytes(0.4, freq=440.0)
    drums_wav = _wav_bytes(0.4, freq=110.0)
    bass_wav = _wav_bytes(0.4, freq=80.0)
    keys_wav = _wav_bytes(0.4, freq=330.0)
    master_wav = _wav_bytes(0.4, freq=260.0)

    res = client.post(
        f"/api/projects/{pid}/inputs/stems",
        files=[
            ("files", ("Solar Echoes Stems/.DS_Store", b"junk", "application/octet-stream")),
            ("files", ("Solar Echoes Stems/._0 Lead Vocals.wav", b"appledouble", "audio/wav")),
            ("files", ("Solar Echoes Stems/0 Lead Vocals.wav", lead_wav, "audio/wav")),
            ("files", ("Solar Echoes Stems/1 Drums.wav", drums_wav, "audio/wav")),
            ("files", ("Solar Echoes Stems/2 Bass.wav", bass_wav, "audio/wav")),
            ("files", ("Solar Echoes Stems/3 Keyboard.wav", keys_wav, "audio/wav")),
            ("files", ("Solar Echoes Stems/Solar Echoes.wav", master_wav, "audio/wav")),
        ],
    )
    assert res.status_code == 200, res.text
    detail = res.json()
    assert detail["inputs"]["has_mix"] is True
    assert detail["inputs"]["has_vocals"] is True
    assert detail["inputs"]["has_drums"] is True
    stem_ids = {s["id"] for s in detail["inputs"]["stems"]}
    assert stem_ids == {"lead_vocals", "drums", "bass", "keyboard"}

    # Verify mix.wav came from Solar Echoes.wav (260 Hz) rather than summing on top of stems.
    proj = service.open_project(pid, read_only=True)
    mix_samples, mix_sr = sf.read(str(proj.path(proj.config.inputs.mix)), dtype="float32")
    if mix_samples.ndim > 1:
        mix_samples = mix_samples.mean(axis=1)
    spectrum = np.abs(np.fft.rfft(mix_samples))
    freqs = np.fft.rfftfreq(len(mix_samples), 1.0 / mix_sr)
    peak_freq = float(freqs[int(np.argmax(spectrum))])
    assert abs(peak_freq - 260.0) < 10.0, f"Expected master mix ~260Hz, got {peak_freq}"


def test_prepare_with_preexisting_stems_populates_empty_lyrics_and_config(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Missing Lyrics Stem Track", "demo_mode": False},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    wav = _wav_bytes(0.4, freq=300.0)
    up = client.post(
        f"/api/projects/{pid}/inputs/stems",
        files=[
            ("files", ("0 Lead Vocals.wav", wav, "audio/wav")),
            ("files", ("1 Drums.wav", wav, "audio/wav")),
            ("files", ("2 Bass.wav", wav, "audio/wav")),
        ],
    )
    assert up.status_code == 200, up.text

    # Simulate blank inputs.lyrics in config while vocals/mix exist from stem-pack.
    proj = service.open_project(pid)
    proj.config.inputs.lyrics = None
    service._write_project_config(proj.root, proj.config)
    (proj.root / "inputs" / "lyrics.txt").unlink(missing_ok=True)

    captured_kwargs: list[dict[str, Any]] = []

    def _fake_prepare(scoped: Any, **kwargs: Any) -> Any:
        captured_kwargs.append(kwargs)
        ly = scoped.write_text("inputs/lyrics.txt", "[Verse 1]\nWhispered skyline echoes\n")
        st = scoped.write_text(
            scoped.config.inputs.style,
            "Music style: Atmospheric synth-pop\n\nVisual direction: Rainy rooftop neon.\n",
        )
        return type(
            "PrepRes",
            (),
            {
                "style_path": st,
                "lyrics_path": ly,
                "tempo_bpm": 118.0,
                "duration": 0.4,
                "vocal_windows": 1,
                "transcribed_words": 3,
                "inferred_with_llm": True,
            },
        )()

    monkeypatch.setattr(service.mvd_api, "prepare", _fake_prepare)
    monkeypatch.setattr(
        service,
        "analyze_audio_with_llm",
        lambda **kwargs: service.AudioIntelResult(
            music_style="Atmospheric synth-pop, 118 BPM",
            lyrics="[Verse 1]\nDeduced chorus line from vocal stem\n",
            director_guidance="Rainy rooftop neon.",
            backend="mock:audio",
        ),
    )

    prep = client.post(
        f"/api/projects/{pid}/prepare",
        json={"overwrite": False, "separate_drums": False},
    )
    assert prep.status_code == 200, prep.text
    body = prep.json()
    assert len(captured_kwargs) == 1
    assert isinstance(captured_kwargs[0].get("separator"), service._PreservingStemSeparator)
    assert "Deduced chorus line from vocal stem" in body["project"]["inputs"]["lyrics_text"]
    assert body["project"]["inputs"]["has_lyrics"] is True
    assert body["project"]["music_style"] == "Atmospheric synth-pop, 118 BPM"


def test_audio_polish_timeout_scales_for_long_form_mix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    short_wav = tmp_path / "short.wav"
    sf.write(str(short_wav), np.zeros(8000, dtype=np.float32), 8000, subtype="PCM_16")
    assert audio_polish._ffmpeg_timeout_for_audio(short_wav) == 300

    monkeypatch.setattr(
        audio_polish.sf,
        "info",
        lambda _path: type("Info", (), {"duration": 3624.0})(),
    )
    assert audio_polish._ffmpeg_timeout_for_audio(short_wav) >= 1026

    # Spoofed/corrupt headers claiming absurd durations must clamp to a hard ceiling.
    monkeypatch.setattr(
        audio_polish.sf,
        "info",
        lambda _path: type("Info", (), {"duration": 1e12})(),
    )
    assert audio_polish._ffmpeg_timeout_for_audio(short_wav) == 3600

    monkeypatch.setattr(
        audio_polish.sf,
        "info",
        lambda _path: type("Info", (), {"duration": float("inf")})(),
    )
    assert audio_polish._ffmpeg_timeout_for_audio(short_wav) == 300


def test_partition_master_mix_fallback_when_mvdirector_lacks_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallback partitioning must work when running against mvdirector <= 1.6.0."""
    monkeypatch.delattr(service.mvd_stem_pack, "partition_master_mix_from_stems", raising=False)
    stems = [
        tmp_path / "0 Lead Vocals.wav",
        tmp_path / "1 Drums.wav",
        tmp_path / "2 Bass.wav",
        tmp_path / "3 Keyboard.wav",
    ]
    master = tmp_path / "Solar Echoes.wav"
    found, rest = service._partition_master_mix_from_stems(
        [*stems, master],
        project_title="Unrelated",
        folder_name="Solar Echoes Stems",
    )
    assert found == master
    assert rest == stems


def _build_large_weaveshift_setlist_report(num_tracks: int = 16) -> bytes:
    """Build a realistic >100 KB WeaveShift setlist report containing ranked_candidates."""
    tracks = [
        {
            "title": f"Synthetic Club Track {idx + 1:02d}",
            "artist": f"Artist {idx + 1}",
            "bpm": 124.0 + (idx % 5),
            "key": "8A",
            "path": f"/music/set/track_{idx + 1:02d}.wav",
        }
        for idx in range(num_tracks)
    ]
    transitions = []
    for idx in range(num_tracks - 1):
        ranked = [
            {
                "candidate_id": f"cand_{idx}_{c}",
                "score": round(0.95 - c * 0.005, 4),
                "beat_offset": c * 0.25,
                "harmonic_delta": 0.1,
                "notes": "harmonic transition candidate metadata padding " * 6,
            }
            for c in range(25)
        ]
        transitions.append(
            {
                "from_index": idx,
                "to_index": idx + 1,
                "next_track_source_zero_in_mix_sec": float((idx + 1) * 240),
                "source_b_cue_sec": 8.0,
                "ranked_candidates": ranked,
            }
        )
    payload = {
        "schema_version": "1.0.0",
        "title": "Long-Form Mix Set",
        "output_duration_sec": float(num_tracks * 240),
        "tracks": tracks,
        "transitions": transitions,
    }
    encoded = json.dumps(payload).encode("utf-8")
    assert len(encoded) > 100 * 1024  # Strictly exceeds old 100 KB ceiling
    return encoded


def test_upload_large_weaveshift_tracklist_over_100kb_and_enforce_10mb_cap(
    client: TestClient,
) -> None:
    report_bytes = _build_large_weaveshift_setlist_report(num_tracks=16)

    created_a = client.post(
        "/api/projects",
        json={"title": "Large Tracklist Path A", "demo_mode": False, "mode": "mix"},
    )
    assert created_a.status_code == 201, created_a.text
    pid_a = created_a.json()["id"]

    # Path A: multipart POST /inputs with mix audio + >100 KB WeaveShift report JSON
    res_inputs = client.post(
        f"/api/projects/{pid_a}/inputs",
        data={"mode": "mix"},
        files={
            "mix": ("continuous_set.wav", _wav_bytes(0.4), "audio/wav"),
            "tracklist_file": (
                "set.weaveshift_1_0_0_setlist_report.json",
                report_bytes,
                "application/json",
            ),
        },
    )
    assert res_inputs.status_code == 200, res_inputs.text
    body_a = res_inputs.json()
    assert body_a["mode"] == "mix"
    assert body_a["inputs"]["has_tracklist"] is True

    # >100 KB JSON pasted as tracklist_text also succeeds
    res_text = client.post(
        f"/api/projects/{pid_a}/inputs",
        data={"mode": "mix", "tracklist_text": report_bytes.decode("utf-8")},
    )
    assert res_text.status_code == 200, res_text.text

    # Dedicated POST /inputs/tracklist endpoint accepts >100 KB report too
    res_tl = client.post(
        f"/api/projects/{pid_a}/inputs/tracklist",
        files={
            "file": (
                "set.weaveshift_1_0_0_setlist_report.json",
                report_bytes,
                "application/json",
            )
        },
    )
    assert res_tl.status_code == 200, res_tl.text

    # 10 MB cap is still enforced with HTTP 413
    oversized = b"0:00 Oversized\n" * ((service.MAX_TRACKLIST_BYTES // 15) + 100)
    res_413 = client.post(
        f"/api/projects/{pid_a}/inputs",
        data={"mode": "mix"},
        files={"tracklist_file": ("huge.txt", oversized, "text/plain")},
    )
    assert res_413.status_code == 413
    assert "10 MB" in res_413.json()["detail"]

    # Malformed JSON still fails cleanly with 400
    res_400 = client.post(
        f"/api/projects/{pid_a}/inputs",
        data={"mode": "mix"},
        files={"tracklist_file": ("broken.json", b"{not valid json", "application/json")},
    )
    assert res_400.status_code == 400


def test_upload_inputs_multipart_accepts_tracklist_text_up_to_2m_chars(
    client: TestClient,
) -> None:
    """POST /inputs multipart form must accept tracklist_text up to MAX_TRACKLIST_CHARS (2M)."""
    created = client.post(
        "/api/projects",
        json={"title": "Large Multipart Tracklist", "demo_mode": False, "mode": "mix"},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    lines = [f"{i // 60:02d}:{i % 60:02d} Track Number {i:05d} Extended\n" for i in range(35_000)]
    large_txt = "".join(lines)[:1_200_000].rsplit("\n", 1)[0]
    assert 1_048_576 < len(large_txt) <= 2_000_000

    res = client.post(
        f"/api/projects/{pid}/inputs",
        data={"mode": "mix", "tracklist_text": large_txt},
    )
    assert res.status_code == 200, res.text
    assert res.json()["inputs"]["has_tracklist"] is True
