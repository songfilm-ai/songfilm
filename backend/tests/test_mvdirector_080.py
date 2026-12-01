# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for mvdirector 0.8.0b1 features in SongFilm Studio."""

from __future__ import annotations

import io
from unittest.mock import patch

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
from mvdirector.errors import ComfyResourceError
from mvdirector.setup import ComfyProbe, EnvironmentReport, ExtraStatus, OllamaProbe

from songfilm_api import service


def _make_wav_bytes(duration: float = 0.6, freq: float = 440.0, sr: int = 22050) -> bytes:
    t = np.arange(int(duration * sr), dtype=np.float32) / sr
    samples = (0.25 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="WAV")
    return buf.getvalue()


def _create_planned_project(client: TestClient, title: str = "v0.8 Test Track") -> dict:
    created = client.post(
        "/api/projects",
        json={"title": title, "demo_mode": True},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]

    sample = client.post(f"/api/projects/{project_id}/inputs/sample")
    assert sample.status_code == 200, sample.text

    planned = client.post(
        f"/api/projects/{project_id}/plan",
        json={"phrase_dp_slicing": True, "prefer_vocal_onset": True},
    )
    assert planned.status_code == 200, planned.text
    return planned.json()


def test_pipeline_settings_round_trip_and_validation(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Settings Test", "demo_mode": True})
    assert created.status_code == 201
    project_id = created.json()["id"]

    # Defaults match mvdirector 0.8.0b1
    defaults = created.json()["pipeline_settings"]
    assert defaults["color_grade"] == "none"
    assert defaults["transition"] == "cut"
    assert defaults["strip_metadata"] is True
    assert defaults["cache_enabled"] is False
    assert defaults["min_free_vram_gb"] is None

    # Update every v0.8 knob
    payload = {
        "phrase_dp_slicing": True,
        "prefer_vocal_onset": True,
        "audio_vae_offset_seconds": 0.046,
        "audio_mirror_pad": True,
        "sync_delay_compensation": True,
        "lipsync_min_confidence": 0.6,
        "desync_face_fraction_min": 0.08,
        "transition": "blend",
        "transition_seconds": 0.2,
        "color_grade": "portra_dusk",
        "film_grain": 6.5,
        "color_drift_correction": True,
        "strip_metadata": False,
        "vision_blind_observer": True,
        "in_place_repair": True,
        "lipsync_fallback_mode": "broll",
        "smart_cutaway_rescue": True,
        "smart_cutaway_max_correlation": 0.3,
        "cache_enabled": True,
        "dedup_uploads": True,
        "sort_batch_for_cache": True,
        "min_free_vram_gb": 12.0,
        "max_prompt_chars": 1500,
    }
    res = client.patch(f"/api/projects/{project_id}/settings", json=payload)
    assert res.status_code == 200, res.text
    settings = res.json()["pipeline_settings"]
    for key, expected in payload.items():
        assert settings[key] == expected, f"Mismatch for {key}: {settings[key]} != {expected}"

    # Clearing nullable fields works without touching other fields
    cleared = client.patch(
        f"/api/projects/{project_id}/settings",
        json={"min_free_vram_gb": None, "max_prompt_chars": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["pipeline_settings"]["min_free_vram_gb"] is None
    assert cleared.json()["pipeline_settings"]["max_prompt_chars"] is None
    assert cleared.json()["pipeline_settings"]["color_grade"] == "portra_dusk"

    # Reject invalid values and extra fields
    bad_grade = client.patch(
        f"/api/projects/{project_id}/settings",
        json={"color_grade": "neon_invalid"},
    )
    assert bad_grade.status_code == 422

    bad_extra = client.patch(
        f"/api/projects/{project_id}/settings",
        json={"unknown_knob": True},
    )
    assert bad_extra.status_code == 422


def test_analysis_v08_cues_broadcast_qa_and_audio_qc_endpoint(client: TestClient) -> None:
    detail = _create_planned_project(client, "Analysis v0.8")
    project_id = detail["id"]

    # Plan request flags persisted
    assert detail["pipeline_settings"]["phrase_dp_slicing"] is True
    assert detail["pipeline_settings"]["prefer_vocal_onset"] is True

    # Analysis contains v0.8 fields
    analysis = detail["analysis"]
    assert analysis is not None
    assert "cues" in analysis
    assert "alignment_warnings" in analysis
    assert isinstance(analysis["alignment_warnings"], list)
    assert analysis["broadcast_qa"] is not None
    assert "integrated_lufs" in analysis["broadcast_qa"]
    assert "true_peak_dbtp" in analysis["broadcast_qa"]

    # Standalone GET /audio-qc endpoint works
    qc_res = client.get(f"/api/projects/{project_id}/audio-qc")
    assert qc_res.status_code == 200, qc_res.text
    qc_body = qc_res.json()
    assert isinstance(qc_body["integrated_lufs"], float)
    assert isinstance(qc_body["true_peak_dbtp"], float)
    assert isinstance(qc_body["splice_clicks"], list)
    assert isinstance(qc_body["problems"], list)
    assert isinstance(qc_body["summary"], str) and qc_body["summary"]


def test_world_facts_continuity_and_camera_path_zoom(client: TestClient) -> None:
    detail = _create_planned_project(client, "Continuity & World Facts")
    project_id = detail["id"]
    shots = detail["manifest"]["shots"]
    assert len(shots) >= 2
    s1_id = shots[1]["id"]

    updated = client.put(
        f"/api/projects/{project_id}/prompts",
        json={
            "visual_bible": {
                "world_facts": [
                    {
                        "entity": "rooftop",
                        "attribute": "surface",
                        "value": "rain-soaked",
                        "start_shot": 0,
                        "irreversible": True,
                    }
                ]
            },
            "shots": [
                {
                    "id": s1_id,
                    "continuity": "continue",
                    "camera_path_zoom": 1.35,
                    "sfx_gain_db": -3.0,
                    "sfx_duck_db": -9.0,
                }
            ],
        },
    )
    assert updated.status_code == 200, updated.text
    manifest = updated.json()["manifest"]
    assert len(manifest["visual_bible"]["world_facts"]) == 1
    assert manifest["visual_bible"]["world_facts"][0]["entity"] == "rooftop"
    assert manifest["visual_bible"]["world_facts"][0]["irreversible"] is True

    shot1 = next(s for s in manifest["shots"] if s["id"] == s1_id)
    assert shot1["continuity"] == "continue"
    assert shot1["camera_path_zoom"] == 1.35
    assert shot1["sfx_gain_db"] == -3.0
    assert shot1["sfx_duck_db"] == -9.0

    # Clearing camera_path_zoom back to null works
    cleared = client.put(
        f"/api/projects/{project_id}/prompts",
        json={"shots": [{"id": s1_id, "camera_path_zoom": None}]},
    )
    assert cleared.status_code == 200
    shot1_after = next(s for s in cleared.json()["manifest"]["shots"] if s["id"] == s1_id)
    assert shot1_after["camera_path_zoom"] is None


def test_shot_sfx_upload_validation_and_clear(client: TestClient) -> None:
    detail = _create_planned_project(client, "Diegetic SFX Test")
    project_id = detail["id"]
    shot_id = detail["manifest"]["shots"][0]["id"]

    # Reject invalid extension
    bad_ext = client.post(
        f"/api/projects/{project_id}/shots/{shot_id}/sfx",
        files={"file": ("malware.exe", b"not audio", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    # Reject corrupt WAV bytes
    corrupt = client.post(
        f"/api/projects/{project_id}/shots/{shot_id}/sfx",
        files={"file": ("broken.wav", b"not a real wav", "audio/wav")},
    )
    assert corrupt.status_code == 400

    # Upload valid WAV SFX with custom gain and duck
    wav_bytes = _make_wav_bytes(duration=0.5)
    uploaded = client.post(
        f"/api/projects/{project_id}/shots/{shot_id}/sfx",
        files={"file": ("thunder.wav", wav_bytes, "audio/wav")},
        data={"gain_db": "-2.5", "duck_db": "-8.0"},
    )
    assert uploaded.status_code == 200, uploaded.text
    shot = next(s for s in uploaded.json()["manifest"]["shots"] if s["id"] == shot_id)
    assert shot["sfx_path"] == f"assets/sfx/{shot_id}.wav"
    assert shot["sfx_gain_db"] == -2.5
    assert shot["sfx_duck_db"] == -8.0

    # SFX file is servable via /files/
    served = client.get(f"/api/projects/{project_id}/files/{shot['sfx_path']}")
    assert served.status_code == 200
    assert len(served.content) > 0

    # Clear SFX deletes file and resets fields
    cleared = client.delete(f"/api/projects/{project_id}/shots/{shot_id}/sfx")
    assert cleared.status_code == 200, cleared.text
    shot_after = next(s for s in cleared.json()["manifest"]["shots"] if s["id"] == shot_id)
    assert shot_after["sfx_path"] is None
    assert shot_after["sfx_gain_db"] == 0.0
    assert shot_after["sfx_duck_db"] == -6.0

    served_after = client.get(f"/api/projects/{project_id}/files/assets/sfx/{shot_id}.wav")
    assert served_after.status_code == 404


def test_full_demo_assemble_with_v08_finishing_and_sfx(client: TestClient) -> None:
    detail = _create_planned_project(client, "Full v0.8 Finishing")
    project_id = detail["id"]
    shots = detail["manifest"]["shots"]
    first_id = shots[0]["id"]

    # Attach SFX to first shot & configure v0.8 finishing
    sfx_res = client.post(
        f"/api/projects/{project_id}/shots/{first_id}/sfx",
        files={"file": ("whoosh.wav", _make_wav_bytes(0.4), "audio/wav")},
        data={"gain_db": "-4.0", "duck_db": "-6.0"},
    )
    assert sfx_res.status_code == 200

    settings_res = client.patch(
        f"/api/projects/{project_id}/settings",
        json={
            "color_grade": "portra_dusk",
            "film_grain": 4.0,
            "transition": "blend",
            "transition_seconds": 0.1,
            "color_drift_correction": True,
            "strip_metadata": True,
        },
    )
    assert settings_res.status_code == 200

    # Run full demo pipeline
    assert client.post(f"/api/projects/{project_id}/prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{project_id}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{project_id}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{project_id}/video-prompts/approve").status_code == 200
    assert (
        client.post(f"/api/projects/{project_id}/videos/generate", json={"draft": True}).status_code
        == 200
    )
    assert client.post(f"/api/projects/{project_id}/videos/approve-all").status_code == 200

    assembled = client.post(
        f"/api/projects/{project_id}/assemble",
        json={"force": False, "draft": True},
    )
    assert assembled.status_code == 200, assembled.text
    assert assembled.json()["stage"] == "assembled"
    assert assembled.json()["assembled_video_path"]


def test_environment_diagnostics_and_ssrf_guard(client: TestClient) -> None:
    fake_report = EnvironmentReport(
        python_version="3.13.0",
        platform_label="Darwin arm64",
        ffmpeg_ok=True,
        ffprobe_ok=True,
        extras=[ExtraStatus(name="qc", installed=True, purpose="MediaPipe QC")],
        ollama=OllamaProbe(url="http://127.0.0.1:11434", reachable=True, models=["gemma3:12b"]),
        comfy=ComfyProbe(
            url="http://127.0.0.1:8188",
            reachable=True,
            devices=["Apple M3"],
            vram_total_gb=24.0,
            vram_free_gb=18.5,
            comfy_version="0.3.0",
        ),
    )
    with patch("songfilm_api.service.mvd_api.inspect_environment", return_value=fake_report):
        res = client.get("/api/environment")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["tools_ok"] is True
    assert body["ollama"]["reachable"] is True
    assert body["comfy"]["vram_free_gb"] == 18.5

    # SSRF protection blocks metadata and non-allowlisted private IPs
    blocked_meta = client.get("/api/environment?comfy_url=http://169.254.169.254")
    assert blocked_meta.status_code == 400

    blocked_private = client.get("/api/environment?ollama_url=http://10.0.0.5:11434")
    assert blocked_private.status_code == 400


def test_comfy_resource_error_returns_503(client: TestClient) -> None:
    detail = _create_planned_project(client, "VRAM Guard Test")
    project_id = detail["id"]
    assert client.post(f"/api/projects/{project_id}/prompts/approve").status_code == 200

    with patch.object(
        service.mvd_api,
        "generate",
        side_effect=ComfyResourceError("Insufficient free VRAM (2.1 GB < 8.0 GB)"),
    ):
        res = client.post(f"/api/projects/{project_id}/stills/generate", json={})
    assert res.status_code == 503
    assert "VRAM" in res.json()["detail"]


def test_qa_regressions_world_facts_first_shot_continuity_url_redaction_and_nan(
    client: TestClient,
) -> None:
    detail = _create_planned_project(client, "QA Regression Track")
    project_id = detail["id"]
    first_shot_id = detail["manifest"]["shots"][0]["id"]

    # 1. Whitespace-only or oversized world_facts rejected with 422
    blank_fact = client.put(
        f"/api/projects/{project_id}/prompts",
        json={
            "visual_bible": {
                "world_facts": [
                    {
                        "entity": "   ",
                        "attribute": "surface",
                        "value": "wet",
                        "start_shot": 0,
                        "irreversible": False,
                    }
                ]
            }
        },
    )
    assert blank_fact.status_code == 422

    oversized_fact = client.put(
        f"/api/projects/{project_id}/prompts",
        json={
            "visual_bible": {
                "world_facts": [
                    {
                        "entity": "stage",
                        "attribute": "state",
                        "value": "x" * 600,
                        "start_shot": 0,
                        "irreversible": False,
                    }
                ]
            }
        },
    )
    assert oversized_fact.status_code == 422

    # 2. First shot cannot use continue or reframe continuity
    first_continue = client.put(
        f"/api/projects/{project_id}/prompts",
        json={"shots": [{"id": first_shot_id, "continuity": "continue"}]},
    )
    assert first_continue.status_code == 400
    assert "first shot" in first_continue.json()["detail"]

    # 3. NaN gain_db / duck_db rejected on SFX upload
    nan_sfx = client.post(
        f"/api/projects/{project_id}/shots/{first_shot_id}/sfx",
        files={"file": ("hit.wav", _make_wav_bytes(0.3), "audio/wav")},
        data={"gain_db": "nan"},
    )
    assert nan_sfx.status_code == 422

    # 4. /api/environment redacts embedded credentials in probed URLs
    cred_report = EnvironmentReport(
        python_version="3.13.0",
        platform_label="Darwin arm64",
        ffmpeg_ok=True,
        ffprobe_ok=True,
        extras=[],
        ollama=OllamaProbe(url="http://user:supersecret@127.0.0.1:11434", reachable=False),
        comfy=ComfyProbe(url="https://admin:topsecret@comfy.example.com", reachable=False),
    )
    with patch("songfilm_api.service.mvd_api.inspect_environment", return_value=cred_report):
        env_res = client.get("/api/environment")
    assert env_res.status_code == 200
    body = env_res.json()
    assert "supersecret" not in body["ollama"]["url"]
    assert "topsecret" not in body["comfy"]["url"]

    # 5. ComfyResourceError redacts server data_dir path
    assert client.post(f"/api/projects/{project_id}/prompts/approve").status_code == 200
    data_dir_str = str(service.get_settings().data_dir)
    with patch.object(
        service.mvd_api,
        "generate",
        side_effect=ComfyResourceError(f"Low VRAM while loading {data_dir_str}/projects/x"),
    ):
        vram_res = client.post(f"/api/projects/{project_id}/stills/generate", json={})
    assert vram_res.status_code == 503
    assert data_dir_str not in vram_res.json()["detail"]
    assert "<data>" in vram_res.json()["detail"]
