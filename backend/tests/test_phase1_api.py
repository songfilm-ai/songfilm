# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for Phase 1 studio APIs: prepare, autopilot, mix/WeaveShift mode, and auto-optimization."""

from __future__ import annotations

import io
import json
import time

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from songfilm_api import service


def _wav_bytes(duration_s: float = 4.0, sr: int = 22050) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def test_prepare_audio_one_file_and_validation(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "One File Song", "demo_mode": True})
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]

    # Rejects unsupported extension.
    bad = client.post(
        f"/api/projects/{project_id}/prepare",
        files={"file": ("notes.txt", b"not audio", "text/plain")},
    )
    assert bad.status_code == 400

    # Valid audio populates mix, vocals, and starter lyrics in Demo Mode.
    ok = client.post(
        f"/api/projects/{project_id}/prepare",
        files={"file": ("track.wav", _wav_bytes(3.0), "audio/wav")},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["inputs"]["has_mix"] is True
    assert body["inputs"]["has_vocals"] is True
    assert body["inputs"]["has_lyrics"] is True


def test_prepare_audio_live_preserves_existing_custom_style_brief(
    client: TestClient, monkeypatch
) -> None:
    created = client.post(
        "/api/projects",
        json={
            "title": "Live Prepare Style Preserve",
            "demo_mode": False,
            "music_style": "Nocturnal electro-pop",
            "director_guidance": "Dark neon cinema with cyan rim light",
        },
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]

    # Simulate pre-existing user-authored style.md and lyrics.txt written during Stage 1 setup.
    proj = service.open_project(project_id)
    assert proj.config.inputs.style is not None
    assert proj.config.inputs.lyrics is not None
    style_path = proj.path(proj.config.inputs.style)
    lyrics_path = proj.path(proj.config.inputs.lyrics)
    custom_style = (
        "Music style: Nocturnal electro-pop\n\n"
        "Visual direction: Dark neon cinema with cyan rim light\n"
    )
    custom_lyrics = "[Verse 1]\nUser authored lyric line\n"
    style_path.write_text(custom_style, encoding="utf-8")
    lyrics_path.write_text(custom_lyrics, encoding="utf-8")

    captured: dict[str, object] = {}

    def _fake_prepare(scoped, audio_path, **kwargs):
        captured["overwrite"] = kwargs.get("overwrite")
        # Simulate mvdirector writing inferred lyrics & overwriting style.md.
        ly = scoped.write_text(scoped.config.inputs.lyrics, "[Verse 1]\nInferred overwrite\n")
        (ly.parent / f".{ly.name}.inferred.json").write_text("{}", encoding="utf-8")
        st = scoped.write_text(
            scoped.config.inputs.style, "Music style: Generic\n\nVisual direction: Overwritten\n"
        )
        (st.parent / f".{st.name}.inferred.json").write_text("{}", encoding="utf-8")
        return type("PrepRes", (), {"style_path": st})()

    monkeypatch.setattr(service.mvd_api, "prepare", _fake_prepare)
    monkeypatch.setattr(
        service, "_convert_audio_to_wav", lambda src, dst: dst.write_bytes(src.read_bytes())
    )

    res = client.post(
        f"/api/projects/{project_id}/prepare",
        files={"file": ("track.wav", _wav_bytes(2.0), "audio/wav")},
    )
    assert res.status_code == 200, res.text
    assert captured["overwrite"] is True
    assert style_path.read_text(encoding="utf-8") == custom_style
    assert lyrics_path.read_text(encoding="utf-8") == custom_lyrics
    assert not (style_path.parent / f".{style_path.name}.inferred.json").exists()
    assert not (lyrics_path.parent / f".{lyrics_path.name}.inferred.json").exists()

    # Also confirm custom style & lyrics survive even if mvd_api.prepare raises mid-run.
    def _failing_prepare(scoped, audio_path, **kwargs):
        scoped.write_text(scoped.config.inputs.style, "Overwritten before crash")
        scoped.write_text(scoped.config.inputs.lyrics, "Overwritten lyrics before crash")
        raise RuntimeError("Simulated mid-prepare crash")

    monkeypatch.setattr(service.mvd_api, "prepare", _failing_prepare)
    with pytest.raises(RuntimeError, match="Simulated mid-prepare crash"):
        client.post(
            f"/api/projects/{project_id}/prepare",
            files={"file": ("track.wav", _wav_bytes(2.0), "audio/wav")},
        )
    assert style_path.read_text(encoding="utf-8") == custom_style
    assert lyrics_path.read_text(encoding="utf-8") == custom_lyrics


def test_prepare_from_audio_json_preserves_custom_style_and_lyrics(
    client: TestClient, monkeypatch
) -> None:
    """JSON prepare_project_from_audio with overwrite=False preserves custom style & lyrics."""
    created = client.post(
        "/api/projects",
        json={
            "title": "JSON Prepare Style Preserve",
            "demo_mode": False,
            "music_style": "Nocturnal electro-pop",
            "director_guidance": "Dark neon cinema with cyan rim light",
        },
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]

    proj = service.open_project(project_id)
    assert proj.config.inputs.style is not None
    assert proj.config.inputs.lyrics is not None
    mix_path = proj.path(proj.config.inputs.mix)
    mix_path.parent.mkdir(parents=True, exist_ok=True)
    mix_path.write_bytes(_wav_bytes(2.0))
    style_path = proj.path(proj.config.inputs.style)
    lyrics_path = proj.path(proj.config.inputs.lyrics)
    custom_style = (
        "Music style: Nocturnal electro-pop\n\n"
        "Visual direction: Dark neon cinema with cyan rim light\n"
    )
    custom_lyrics = "[Verse 1]\nUser authored lyric line\n"
    style_path.write_text(custom_style, encoding="utf-8")
    lyrics_path.write_text(custom_lyrics, encoding="utf-8")

    captured: list[bool] = []

    def _fake_prepare(scoped, **kwargs):
        captured.append(bool(kwargs.get("overwrite")))
        ly = scoped.write_text(scoped.config.inputs.lyrics, "[Verse 1]\nInferred overwrite\n")
        (ly.parent / f".{ly.name}.inferred.json").write_text("{}", encoding="utf-8")
        st = scoped.write_text(
            scoped.config.inputs.style, "Music style: Generic\n\nVisual direction: Overwritten\n"
        )
        (st.parent / f".{st.name}.inferred.json").write_text("{}", encoding="utf-8")
        return type(
            "PrepRes",
            (),
            {
                "style_path": st,
                "lyrics_path": ly,
                "tempo_bpm": 124.0,
                "duration": 2.0,
                "vocal_windows": 1,
                "transcribed_words": 4,
                "inferred_with_llm": False,
            },
        )()

    monkeypatch.setattr(service.mvd_api, "prepare", _fake_prepare)
    monkeypatch.setattr(service, "analyze_audio_with_llm", lambda **kwargs: None)

    out = service.prepare_project_from_audio(project_id, overwrite=False, separate_drums=False)
    assert captured == [True]
    assert style_path.read_text(encoding="utf-8") == custom_style
    assert lyrics_path.read_text(encoding="utf-8") == custom_lyrics
    assert not (style_path.parent / f".{style_path.name}.inferred.json").exists()
    assert not (lyrics_path.parent / f".{lyrics_path.name}.inferred.json").exists()
    assert out.project.music_style == "Nocturnal electro-pop"
    assert out.project.director_guidance == "Dark neon cinema with cyan rim light"

    # Mid-prepare failure must still restore custom style & lyrics in finally.
    def _crashing_prepare(scoped, **kwargs):
        scoped.write_text(scoped.config.inputs.style, "Corrupted before crash")
        scoped.write_text(scoped.config.inputs.lyrics, "Corrupted lyrics before crash")
        raise RuntimeError("Simulated mid-prepare crash")

    monkeypatch.setattr(service.mvd_api, "prepare", _crashing_prepare)
    with pytest.raises(RuntimeError, match="Simulated mid-prepare crash"):
        service.prepare_project_from_audio(project_id, overwrite=False, separate_drums=False)
    assert style_path.read_text(encoding="utf-8") == custom_style
    assert lyrics_path.read_text(encoding="utf-8") == custom_lyrics

    # Explicit overwrite=True still updates style & lyrics.
    monkeypatch.setattr(service.mvd_api, "prepare", _fake_prepare)
    out_ow = service.prepare_project_from_audio(project_id, overwrite=True, separate_drums=False)
    assert "Generic" in style_path.read_text(encoding="utf-8")
    assert "Inferred overwrite" in lyrics_path.read_text(encoding="utf-8")
    assert out_ow.project.music_style == "Generic"


def test_prepare_from_audio_real_pipeline_preserves_uploaded_vocals_and_inputs(
    client: TestClient,
) -> None:
    """Real mvd_api.prepare in demo mode preserves uploaded vocals, style, and lyrics."""
    created = client.post(
        "/api/projects",
        json={
            "title": "Real Prepare Preserve",
            "demo_mode": True,
            "music_style": "Dark synthwave 120 BPM",
            "director_guidance": "Moody rain-slicked neon cinema.",
        },
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]

    proj = service.open_project(project_id)
    assert proj.config.inputs.style is not None
    assert proj.config.inputs.lyrics is not None
    assert proj.config.inputs.vocals is not None
    mix_bytes = _wav_bytes(2.0)
    proj.path(proj.config.inputs.mix).write_bytes(mix_bytes)
    custom_vocals = _wav_bytes(1.5)
    vocals_path = proj.path(proj.config.inputs.vocals)
    vocals_path.write_bytes(custom_vocals)
    (proj.root / "inputs" / ".vocals_from_mix").unlink(missing_ok=True)
    custom_lyrics = "[Verse 1]\nKeep these exact user lyrics\n"
    lyrics_path = proj.path(proj.config.inputs.lyrics)
    lyrics_path.write_text(custom_lyrics, encoding="utf-8")
    style_path = proj.path(proj.config.inputs.style)
    style_before = style_path.read_text(encoding="utf-8")

    resp = client.post(f"/api/projects/{project_id}/prepare", json={"overwrite": False})
    assert resp.status_code == 200, resp.text
    assert vocals_path.read_bytes() == custom_vocals
    assert lyrics_path.read_text(encoding="utf-8") == custom_lyrics
    assert style_path.read_text(encoding="utf-8") == style_before
    assert not (style_path.parent / f".{style_path.name}.inferred.json").exists()
    assert not (lyrics_path.parent / f".{lyrics_path.name}.inferred.json").exists()

    # With overwrite=True, DemoStemSeparator replaces vocals.wav cleanly.
    resp_ow = client.post(f"/api/projects/{project_id}/prepare", json={"overwrite": True})
    assert resp_ow.status_code == 200, resp_ow.text
    assert vocals_path.read_bytes() != custom_vocals


def test_ensure_reference_auto_locks_missing_secondary_wardrobe_sheets(
    client: TestClient, monkeypatch, tmp_path
) -> None:
    from mvdirector.models import (
        AudioSlice,
        Character,
        Framing,
        Manifest,
        ReferenceSet,
        Shot,
        ShotType,
        VisualBible,
        WardrobeState,
    )

    created = client.post(
        "/api/projects", json={"title": "Wardrobe Auto Sheets", "demo_mode": True}
    )
    assert created.status_code == 201
    project_id = created.json()["id"]
    proj = service.open_project(project_id)

    manifest = Manifest(
        title="Wardrobe Auto Sheets",
        duration=12.0,
        fps=24,
        visual_bible=VisualBible(style="Nocturnal realism", palette="Dark"),
        character=Character(
            appearance="Woman in her mid-twenties.",
            wardrobe=[
                WardrobeState(id="base_jacket", description="Black bomber jacket"),
                WardrobeState(id="jacket_off", description="Sleeveless ribbed top"),
                WardrobeState(id="unused_state", description="Silver trench coat"),
            ],
            references={
                "base_jacket": ReferenceSet(
                    sheet="assets/ref/base.png", panels={"front": "assets/ref/base_front.png"}
                )
            },
        ),
        shots=[
            Shot(
                id="s001",
                index=0,
                section="Verse 1",
                start=0.0,
                end=4.0,
                audio_slice=AudioSlice(
                    path="assets/audio/s001.wav", start=0.0, end=4.0, head_handle=0.0
                ),
                num_frames=96,
                type=ShotType.LIPSYNC,
                framing=Framing.MEDIUM,
                wardrobe="base_jacket",
            ),
            Shot(
                id="s002",
                index=1,
                section="Chorus",
                start=4.0,
                end=8.0,
                audio_slice=AudioSlice(
                    path="assets/audio/s002.wav", start=4.0, end=8.0, head_handle=0.0
                ),
                num_frames=96,
                type=ShotType.PERFORMANCE,
                framing=Framing.MEDIUM,
                wardrobe="jacket_off",
            ),
            Shot(
                id="s003",
                index=2,
                section="Outro",
                start=8.0,
                end=12.0,
                audio_slice=AudioSlice(
                    path="assets/audio/s003.wav", start=8.0, end=12.0, head_handle=0.0
                ),
                num_frames=96,
                type=ShotType.BROLL,
                framing=Framing.WIDE,
                wardrobe="unused_state",
            ),
        ],
    )
    proj.save_manifest(manifest)

    gen_calls: list[dict[str, object]] = []
    lock_calls: list[dict[str, object]] = []
    cand_file = tmp_path / "cand.png"
    cand_file.write_bytes(b"png")

    class _FakeTemplate:
        def accepts(self, name: str) -> bool:
            return name == "reference_image"

    def _fake_gen(_p: object, **kwargs: object) -> list[object]:
        gen_calls.append(kwargs)
        return [cand_file]

    monkeypatch.setattr(service, "load_templates", lambda _p, _names: {"still": _FakeTemplate()})
    monkeypatch.setattr(service.mvd_api, "generate_reference_candidates", _fake_gen)
    monkeypatch.setattr(
        service.mvd_api,
        "lock_reference",
        lambda _p, path, **kwargs: lock_calls.append({"path": path, **kwargs}),
    )

    # Targeting only s001 (base_jacket) must NOT generate unrelated secondary wardrobe sheets.
    service._ensure_reference_if_needed(proj, provider=None, skip_preflight=True, shot_ids=["s001"])
    assert gen_calls == []

    service._ensure_reference_if_needed(proj, provider=None, skip_preflight=True)

    # Base sheet was already locked; only used secondary singer wardrobe state is auto-generated.
    assert len(gen_calls) == 1
    assert gen_calls[0]["state"] == "jacket_off"
    assert gen_calls[0]["count"] == 1
    assert len(lock_calls) == 1
    assert lock_calls[0]["state"] == "jacket_off"
    assert lock_calls[0]["path"] == cand_file


def test_update_mode_auto_optimizes_local_vs_remote_comfy(client: TestClient, monkeypatch) -> None:
    created = client.post("/api/projects", json={"title": "Opt Test", "demo_mode": True})
    assert created.status_code == 201
    project_id = created.json()["id"]

    # Local ComfyUI -> dedup_uploads=False, cache_enabled=True, sort_batch_for_cache=True.
    local_res = client.patch(
        f"/api/projects/{project_id}/mode",
        json={
            "demo_mode": False,
            "comfy_url": "http://127.0.0.1:8188",
            "llm_provider": "ollama",
            "llm_model": "gemma3:12b",
        },
    )
    assert local_res.status_code == 200, local_res.text
    ps_local = local_res.json()["pipeline_settings"]
    assert ps_local["dedup_uploads"] is False
    assert ps_local["cache_enabled"] is True
    assert ps_local["sort_batch_for_cache"] is True
    assert ps_local["in_place_repair"] is True

    # Remote ComfyUI -> dedup_uploads=True automatically.
    monkeypatch.setattr(service, "_validate_comfy_url", lambda raw: raw.rstrip("/"))
    remote_res = client.patch(
        f"/api/projects/{project_id}/mode",
        json={
            "demo_mode": False,
            "comfy_url": "https://gpu.example.com:8188",
            "llm_provider": "ollama",
            "llm_model": "gemma3:12b",
        },
    )
    assert remote_res.status_code == 200, remote_res.text
    assert remote_res.json()["pipeline_settings"]["dedup_uploads"] is True

    # auto_optimize=False preserves existing dedup_uploads setting.
    no_opt = client.patch(
        f"/api/projects/{project_id}/mode",
        json={
            "demo_mode": False,
            "comfy_url": "http://127.0.0.1:8188",
            "auto_optimize": False,
        },
    )
    assert no_opt.status_code == 200, no_opt.text
    assert no_opt.json()["pipeline_settings"]["dedup_uploads"] is True


def test_weaveshift_tracklist_and_mix_settings(client: TestClient) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Sample Mix Set", "demo_mode": True, "mode": "standard"},
    )
    assert created.status_code == 201
    project_id = created.json()["id"]

    # Rejects unsupported format.
    bad_ext = client.post(
        f"/api/projects/{project_id}/inputs/tracklist",
        files={"file": ("setlist.exe", b"nope", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    # Rejects malformed JSON tracklist.
    bad_json = client.post(
        f"/api/projects/{project_id}/inputs/tracklist",
        files={"file": ("setlist.json", b"{not valid json", "application/json")},
    )
    assert bad_json.status_code == 400

    # Valid WeaveShift JSON setlist switches project to mix mode.
    setlist = {
        "title": "Sample Mix Set",
        "source": "weaveshift",
        "tracks": [
            {"start": "00:00", "title": "Opening Horizon", "bpm": 120.0},
            {"start": "00:05", "title": "Kinetic Pulse", "bpm": 124.0},
        ],
    }
    ok = client.post(
        f"/api/projects/{project_id}/inputs/tracklist",
        files={
            "file": (
                "setlist.json",
                json.dumps(setlist).encode("utf-8"),
                "application/json",
            )
        },
    )
    assert ok.status_code == 200, ok.text
    detail = ok.json()
    assert detail["mode"] == "mix"
    assert detail["inputs"]["has_tracklist"] is True
    assert detail["inputs"]["tracklist_path"] == "inputs/tracklist.json"

    # Update Mix HUD & loop settings via PATCH /settings.
    upd = client.patch(
        f"/api/projects/{project_id}/settings",
        json={
            "mix_visual_source": "stills",
            "mix_visual_pacing": "unified_pool",
            "mix_loop_blend": "smoothstep",
            "mix_beat_pulse": 0.5,
            "mix_hud_watermark": "STUDIO VOL 2",
            "mix_hud_show_spectrum": False,
        },
    )
    assert upd.status_code == 200, upd.text
    ps = upd.json()["pipeline_settings"]
    assert ps["mix_visual_source"] == "stills"
    assert ps["mix_visual_pacing"] == "unified_pool"
    assert upd.json()["mix_config"]["visual_pacing"] == "unified_pool"
    assert ps["mix_loop_blend"] == "smoothstep"
    assert ps["mix_beat_pulse"] == 0.5
    assert ps["mix_hud_watermark"] == "STUDIO VOL 2"
    assert ps["mix_hud_show_spectrum"] is False

    bad_pacing_setting = client.patch(
        f"/api/projects/{project_id}/settings",
        json={"mix_visual_pacing": "bogus_mode"},
    )
    assert bad_pacing_setting.status_code == 422

    # Clear tracklist.
    cleared = client.delete(f"/api/projects/{project_id}/inputs/tracklist")
    assert cleared.status_code == 200
    assert cleared.json()["inputs"]["has_tracklist"] is False


def test_autopilot_end_to_end_and_validation(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Autopilot Song", "demo_mode": True})
    assert created.status_code == 201
    project_id = created.json()["id"]

    # Rejects autopilot when no audio mix exists yet.
    no_audio = client.post(f"/api/projects/{project_id}/autopilot", json={"draft": True})
    assert no_audio.status_code == 400

    # Load sample inputs and run 1-click Autopilot.
    sample = client.post(f"/api/projects/{project_id}/inputs/sample")
    assert sample.status_code == 200

    started = client.post(f"/api/projects/{project_id}/autopilot", json={"draft": True})
    assert started.status_code == 202, started.text
    assert started.json()["autopilot"]["status"] in ("queued", "running", "completed")

    # Poll until autopilot completes (generous budget for --real-audio under pytest -n auto).
    deadline = time.monotonic() + 120.0
    final_body = started.json()
    while time.monotonic() < deadline:
        polled = client.get(f"/api/projects/{project_id}")
        assert polled.status_code == 200
        final_body = polled.json()
        ap = final_body.get("autopilot")
        if ap and ap["status"] in ("completed", "failed", "paused"):
            break
        time.sleep(0.15)

    assert final_body["autopilot"]["status"] == "completed", final_body["autopilot"]
    assert final_body["assembled_video_path"]
    assert final_body["autopilot"]["output_path"] == final_body["assembled_video_path"]

    # Pause endpoint works cleanly on an idle/completed project without error.
    paused = client.post(f"/api/projects/{project_id}/autopilot/pause")
    assert paused.status_code == 200


def test_live_progress_endpoint_tracks_comfy_steps(client: TestClient) -> None:
    from mvdirector.comfy.client import ComfyProgress

    from songfilm_api import service

    created = client.post("/api/projects", json={"title": "Progress Test", "demo_mode": True})
    assert created.status_code == 201
    project_id = created.json()["id"]

    # Idle state returns active=False cleanly.
    idle = client.get(f"/api/projects/{project_id}/progress")
    assert idle.status_code == 200
    assert idle.json()["active"] is False

    # Active tracked generation with ComfyUI step progress reports exact % and message.
    with service._track_live_progress(
        project_id,
        operation="stills",
        label="Generating storyboard stills",
        total_items=4,
        shot_id="s001",
    ):
        service._update_comfy_progress(
            project_id,
            ComfyProgress(
                prompt_id="p-99",
                state="running",
                step=12,
                total_steps=20,
                percent=60.0,
                node="14",
                elapsed_seconds=8.5,
            ),
        )
        live = client.get(f"/api/projects/{project_id}/progress")
        assert live.status_code == 200
        body = live.json()
        assert body["active"] is True
        assert body["shot_id"] == "s001"
        assert body["step"] == 12
        assert body["total_steps"] == 20
        assert body["percent"] == 60.0
        assert body["overall_percent"] == 15.0  # 0.6 / 4 items = 15%
        assert "Step 12/20 (60%)" in body["message"]

    # After exiting the context, progress resets to idle.
    after = client.get(f"/api/projects/{project_id}/progress")
    assert after.status_code == 200
    assert after.json()["active"] is False
