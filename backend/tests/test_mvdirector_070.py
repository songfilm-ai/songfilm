# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for mvdirector 0.7.0 features: multi-stem pack ingestion and non-lipsync video styles."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient


def _make_tone_wav(
    freq_hz: float, *, duration: float = 6.0, sr: int = 22050, amp: float = 0.35
) -> bytes:
    t = np.arange(int(duration * sr), dtype=np.float32) / sr
    wave = (amp * np.sin(2 * np.pi * freq_hz * t)).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def _make_drums_wav(*, duration: float = 6.0, sr: int = 22050) -> bytes:
    rng = np.random.default_rng(7)
    n = int(duration * sr)
    drums = np.zeros(n, dtype=np.float32)
    decay = np.exp(-np.arange(1000) / 150.0).astype(np.float32)
    for beat_t in np.arange(0.0, duration - 0.1, 0.5):
        idx = int(beat_t * sr)
        end = min(n, idx + 1000)
        drums[idx:end] += (rng.standard_normal(end - idx) * decay[: end - idx]).astype(
            np.float32
        ) * 0.6
    buf = io.BytesIO()
    sf.write(buf, np.clip(drums, -0.95, 0.95), sr, format="WAV")
    return buf.getvalue()


def _make_stem_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_stem_pack_zip_ingestion_routing_and_analysis(client: TestClient) -> None:
    proj = client.post(
        "/api/projects",
        json={
            "title": "Suno Stems Demo",
            "music_style": "Dreamy synthwave",
            "director_guidance": "Neon midnight highway",
            "demo_mode": True,
        },
    ).json()
    proj_id = proj["id"]

    pack_zip = _make_stem_zip(
        {
            "01 Lead Vocals.wav": _make_tone_wav(261.63),
            "02 Backing Vocals.wav": _make_tone_wav(329.63, amp=0.15),
            "03 Drums.wav": _make_drums_wav(),
            "04 Bass.wav": _make_tone_wav(82.41, amp=0.3),
            "05 Synth.wav": _make_tone_wav(440.0, amp=0.25),
        }
    )

    res = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[("files", ("suno_stems.zip", pack_zip, "application/zip"))],
    )
    assert res.status_code == 200, res.text
    detail = res.json()

    # All 5 stems classified and persisted into inputs/stems/
    roles = {item["role"] for item in detail["inputs"]["stems"]}
    assert roles == {"lead_vocals", "backing_vocals", "drums", "bass", "synth"}
    assert detail["inputs"]["has_mix"] is True
    assert detail["inputs"]["has_vocals"] is True
    assert detail["inputs"]["has_drums"] is True

    # Add lyrics and run Analyze & Plan -> Analysis.stems should be populated
    txt_res = client.put(
        f"/api/projects/{proj_id}/inputs/text",
        json={
            "lyrics": "[Verse 1]\nChasing headlights through the rain\n[Chorus]\nHold the signal\n",
            "music_style": "Dreamy synthwave",
            "director_guidance": "Neon midnight highway",
        },
    )
    assert txt_res.status_code == 200

    plan_res = client.post(f"/api/projects/{proj_id}/plan", json={"force": True})
    assert plan_res.status_code == 200, plan_res.text
    planned = plan_res.json()
    assert planned["analysis"] is not None
    assert planned["analysis"]["stems"] is not None
    assert len(planned["analysis"]["stems"]["stems"]) == 5
    assert planned["analysis"]["stems"]["summary"]

    # Clearing stem pack removes extracted stems AND the stem-synthesized mix.wav
    clr = client.delete(f"/api/projects/{proj_id}/inputs/stems")
    assert clr.status_code == 200
    assert clr.json()["inputs"]["stems"] == []
    assert clr.json()["inputs"]["has_mix"] is False


def test_stem_pack_preserves_explicit_master_mix(client: TestClient, tmp_path: Path) -> None:
    proj = client.post(
        "/api/projects",
        json={"title": "Master Mix Preserved", "demo_mode": True},
    ).json()
    proj_id = proj["id"]

    # Upload an explicit master mix first
    explicit_mix = _make_tone_wav(196.0, duration=4.0, sr=44100)
    up = client.post(
        f"/api/projects/{proj_id}/inputs",
        files={"mix": ("master_mix.wav", explicit_mix, "audio/wav")},
    )
    assert up.status_code == 200

    mix_path = tmp_path / "songfilm_data" / "projects" / proj_id / "inputs" / "mix.wav"
    mix_hash_before = hashlib.sha256(mix_path.read_bytes()).hexdigest()

    # Now upload loose stems -> explicit master mix must NOT be overwritten
    stems_res = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[
            ("files", ("Lead Vocals.wav", _make_tone_wav(261.63, duration=4.0), "audio/wav")),
            ("files", ("Drums.wav", _make_drums_wav(duration=4.0), "audio/wav")),
        ],
    )
    assert stems_res.status_code == 200, stems_res.text
    mix_hash_after = hashlib.sha256(mix_path.read_bytes()).hexdigest()
    assert mix_hash_after == mix_hash_before
    assert {s["role"] for s in stems_res.json()["inputs"]["stems"]} == {"lead_vocals", "drums"}


def test_stem_pack_preserves_explicit_vocals_and_clear_keeps_them(
    client: TestClient, tmp_path: Path
) -> None:
    proj = client.post("/api/projects", json={"title": "Explicit Vocals", "demo_mode": True}).json()
    proj_id = proj["id"]
    inputs_dir = tmp_path / "songfilm_data" / "projects" / proj_id / "inputs"

    explicit_vocals = _make_tone_wav(300.0, duration=4.0, sr=44100)
    up = client.post(
        f"/api/projects/{proj_id}/inputs",
        files={"vocals": ("my_vocals.wav", explicit_vocals, "audio/wav")},
    )
    assert up.status_code == 200
    vocals_before = hashlib.sha256((inputs_dir / "vocals.wav").read_bytes()).hexdigest()

    stems = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[
            ("files", ("Lead Vocals.wav", _make_tone_wav(261.63, duration=4.0), "audio/wav")),
            ("files", ("Drums.wav", _make_drums_wav(duration=4.0), "audio/wav")),
        ],
    )
    assert stems.status_code == 200, stems.text
    assert hashlib.sha256((inputs_dir / "vocals.wav").read_bytes()).hexdigest() == vocals_before
    assert stems.json()["inputs"]["has_drums"] is True

    cleared = client.delete(f"/api/projects/{proj_id}/inputs/stems")
    assert cleared.status_code == 200
    detail = cleared.json()
    assert detail["inputs"]["has_vocals"] is True  # explicit upload survives
    assert detail["inputs"]["has_drums"] is False  # stem-derived drums removed
    assert detail["inputs"]["stems"] == []


def test_stem_pack_security_rejects_traversal_and_invalid_extensions(
    client: TestClient, tmp_path: Path
) -> None:
    proj = client.post(
        "/api/projects",
        json={"title": "Stem Security", "demo_mode": True},
    ).json()
    proj_id = proj["id"]

    # Unsupported extension -> 400
    bad_ext = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[("files", ("malware.exe", b"MZ\x90\x00", "application/octet-stream"))],
    )
    assert bad_ext.status_code == 400

    # Zip-slip traversal -> rejected by mvdirector.audio.stem_pack
    evil_zip = _make_stem_zip({"../escape.wav": _make_tone_wav(220.0, duration=1.0)})
    bad_zip = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[("files", ("evil.zip", evil_zip, "application/zip"))],
    )
    assert bad_zip.status_code >= 400
    proj_dir = tmp_path / "songfilm_data" / "projects" / proj_id
    assert not (proj_dir / "inputs" / "escape.wav").exists()
    assert not (proj_dir / "escape.wav").exists()


def test_visual_video_style_end_to_end_without_vocals_or_lyrics(
    client: TestClient, tmp_path: Path
) -> None:
    proj = client.post(
        "/api/projects",
        json={
            "title": "Ambient Visual Piece",
            "music_style": "Ambient electronica",
            "director_guidance": "Architectural light beams over misty ocean",
            "demo_mode": True,
            "video_style": "visual",
        },
    ).json()
    proj_id = proj["id"]
    assert proj["video_style"] == "visual"

    # Upload ONLY mix.wav -> in visual mode, SongFilm must NOT synthesize a phantom vocals.wav
    up = client.post(
        f"/api/projects/{proj_id}/inputs",
        files={"mix": ("ambient.wav", _make_tone_wav(110.0, duration=6.0), "audio/wav")},
    )
    assert up.status_code == 200
    assert up.json()["inputs"]["has_vocals"] is False
    lyrics_path = tmp_path / "songfilm_data" / "projects" / proj_id / "inputs" / "lyrics.txt"
    lyrics_path.unlink(missing_ok=True)

    # Plan in visual style (no vocals, no lyrics)
    planned = client.post(
        f"/api/projects/{proj_id}/plan",
        json={"video_style": "visual"},
    )
    assert planned.status_code == 200, planned.text
    detail = planned.json()
    assert detail["video_style"] == "visual"
    assert detail["manifest"] is not None
    shots = detail["manifest"]["shots"]
    assert len(shots) > 0
    assert all(s["type"] == "broll" for s in shots)
    assert all(s["wardrobe"] is None for s in shots)
    assert detail["manifest"]["character"]["appearance"] == ""
    assert detail["manifest"].get("characters") in ({}, None)

    # Character reference sheets and non-broll shot types are rejected in visual style
    ref_res = client.post(f"/api/projects/{proj_id}/references/generate", json={"count": 1})
    assert ref_res.status_code == 400
    bad_type = client.put(
        f"/api/projects/{proj_id}/prompts",
        json={"shots": [{"id": shots[0]["id"], "type": "lipsync"}]},
    )
    assert bad_type.status_code == 400
    bad_fix = client.post(
        f"/api/projects/{proj_id}/assistant/apply-fix",
        json={"shot_id": shots[0]["id"], "shot_type": "performance"},
    )
    assert bad_fix.status_code == 400

    # Complete full pipeline: prompts -> stills -> video prompts -> videos -> assemble
    assert client.post(f"/api/projects/{proj_id}/prompts/approve").status_code == 200
    assert (
        client.post(
            f"/api/projects/{proj_id}/stills/generate", json={"skip_preflight": True}
        ).status_code
        == 200
    )
    assert client.post(f"/api/projects/{proj_id}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{proj_id}/video-prompts/approve").status_code == 200
    assert (
        client.post(f"/api/projects/{proj_id}/videos/generate", json={"draft": True}).status_code
        == 200
    )
    for s in shots:
        rev = client.post(
            f"/api/projects/{proj_id}/videos/{s['id']}/review",
            json={"decision": "approve"},
        )
        assert rev.status_code == 200

    asm = client.post(f"/api/projects/{proj_id}/assemble", json={"force": False, "draft": True})
    assert asm.status_code == 200, asm.text
    assert asm.json()["stage"] == "assembled"
    assert asm.json()["assembled_video_path"]


def test_narrative_video_style_without_lyrics(client: TestClient, tmp_path: Path) -> None:
    proj = client.post(
        "/api/projects",
        json={
            "title": "Midnight Chase Narrative",
            "music_style": "Dark orchestral synth",
            "director_guidance": "Lone runner crossing rain-slicked bridges",
            "demo_mode": True,
        },
    ).json()
    proj_id = proj["id"]
    assert proj["video_style"] == "lipsync"

    up = client.post(
        f"/api/projects/{proj_id}/inputs",
        files={"mix": ("score.wav", _make_tone_wav(146.83, duration=6.0), "audio/wav")},
    )
    assert up.status_code == 200
    (tmp_path / "songfilm_data" / "projects" / proj_id / "inputs" / "vocals.wav").unlink(
        missing_ok=True
    )
    (tmp_path / "songfilm_data" / "projects" / proj_id / "inputs" / "lyrics.txt").unlink(
        missing_ok=True
    )

    # Switch to narrative at plan time without vocals or lyrics
    planned = client.post(
        f"/api/projects/{proj_id}/plan",
        json={"video_style": "narrative"},
    )
    assert planned.status_code == 200, planned.text
    detail = planned.json()
    assert detail["video_style"] == "narrative"
    shots = detail["manifest"]["shots"]
    assert len(shots) > 0
    assert all(s["type"] != "lipsync" for s in shots)
    assert detail["manifest"]["character"]["appearance"] != ""

    # Narrative style rejects lipsync shot edits
    bad_narrative_type = client.put(
        f"/api/projects/{proj_id}/prompts",
        json={"shots": [{"id": shots[0]["id"], "type": "lipsync"}]},
    )
    assert bad_narrative_type.status_code == 400


def test_stem_pack_replace_and_failed_upload_preserves_existing(client: TestClient) -> None:
    proj = client.post("/api/projects", json={"title": "Pack Replace", "demo_mode": True}).json()
    proj_id = proj["id"]

    # Pack A: vocals + drums + bass
    pack_a = _make_stem_zip(
        {
            "Lead Vocals.wav": _make_tone_wav(261.63, duration=3.0),
            "Drums.wav": _make_drums_wav(duration=3.0),
            "Bass.wav": _make_tone_wav(82.41, duration=3.0),
        }
    )
    res_a = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[("files", ("pack_a.zip", pack_a, "application/zip"))],
    )
    assert res_a.status_code == 200
    assert {s["role"] for s in res_a.json()["inputs"]["stems"]} == {
        "lead_vocals",
        "drums",
        "bass",
    }
    assert res_a.json()["inputs"]["has_vocals"] is True

    # Failed upload (empty / non-audio zip) must NOT clobber Pack A
    bad_zip = _make_stem_zip({"README.txt": b"no audio here"})
    bad_res = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[("files", ("empty.zip", bad_zip, "application/zip"))],
    )
    assert bad_res.status_code == 400
    after_bad = client.get(f"/api/projects/{proj_id}").json()
    assert {s["role"] for s in after_bad["inputs"]["stems"]} == {
        "lead_vocals",
        "drums",
        "bass",
    }
    assert after_bad["inputs"]["has_vocals"] is True

    # Pack B (instrumental): replaces Pack A completely and removes stale stem-derived vocals
    pack_b = _make_stem_zip(
        {
            "Drums.wav": _make_drums_wav(duration=3.0),
            "Synth.wav": _make_tone_wav(440.0, duration=3.0),
        }
    )
    res_b = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[("files", ("pack_b.zip", pack_b, "application/zip"))],
    )
    assert res_b.status_code == 200, res_b.text
    detail_b = res_b.json()
    assert {s["role"] for s in detail_b["inputs"]["stems"]} == {"drums", "synth"}
    assert detail_b["inputs"]["has_vocals"] is False
    assert detail_b["inputs"]["has_drums"] is True
    assert detail_b["inputs"]["has_mix"] is True


def test_sample_inputs_clear_stem_markers(client: TestClient) -> None:
    proj = client.post(
        "/api/projects", json={"title": "Sample After Stems", "demo_mode": True}
    ).json()
    proj_id = proj["id"]

    pack = _make_stem_zip(
        {
            "Lead Vocals.wav": _make_tone_wav(261.63, duration=3.0),
            "Drums.wav": _make_drums_wav(duration=3.0),
        }
    )
    assert (
        client.post(
            f"/api/projects/{proj_id}/inputs/stems",
            files=[("files", ("pack.zip", pack, "application/zip"))],
        ).status_code
        == 200
    )

    # Loading sample inputs must clear stale stem pack & stem markers
    sample_res = client.post(f"/api/projects/{proj_id}/inputs/sample")
    assert sample_res.status_code == 200
    assert sample_res.json()["inputs"]["stems"] == []

    # Calling Clear Stems afterwards must NOT delete the sample's mix, vocals, or drums
    cleared = client.delete(f"/api/projects/{proj_id}/inputs/stems")
    assert cleared.status_code == 200
    inp = cleared.json()["inputs"]
    assert inp["has_mix"] is True
    assert inp["has_vocals"] is True
    assert inp["has_drums"] is True


def test_stem_pack_aggregate_size_cap(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from mvdirector.audio import stem_pack as mvd_stem_pack

    proj = client.post("/api/projects", json={"title": "Size Cap", "demo_mode": True}).json()
    proj_id = proj["id"]

    wav_a = _make_tone_wav(220.0, duration=1.0)
    wav_b = _make_tone_wav(440.0, duration=1.0)
    monkeypatch.setattr(mvd_stem_pack, "MAX_TOTAL_STEM_BYTES", len(wav_a) + 10)

    res = client.post(
        f"/api/projects/{proj_id}/inputs/stems",
        files=[
            ("files", ("Lead Vocals.wav", wav_a, "audio/wav")),
            ("files", ("Drums.wav", wav_b, "audio/wav")),
        ],
    )
    assert res.status_code == 413
