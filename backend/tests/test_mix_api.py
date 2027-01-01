# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""End-to-end API, engine integration, and security tests for the Audio Mix Studio."""

from __future__ import annotations

import io
import time
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from songfilm_api.config import Settings, get_settings, set_settings
from songfilm_api.db import get_db, init_db
from songfilm_api.main import create_app


def _make_stereo_wav(
    duration_sec: float = 12.0,
    sr: int = 44100,
    freq_hz: float = 220.0,
    bpm: float = 120.0,
    subtype: str = "PCM_16",
) -> bytes:
    n = int(duration_sec * sr)
    t = np.arange(n, dtype=np.float32) / sr
    beat_phase = np.mod(t, 60.0 / bpm)
    kick = np.exp(-beat_phase * 20.0) * np.sin(2.0 * np.pi * 60.0 * beat_phase)
    tone = 0.25 * np.sin(2.0 * np.pi * freq_hz * t)
    mono = np.clip(0.35 * kick + tone, -0.9, 0.9)
    stereo = np.stack([mono, mono * 0.95], axis=1)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype=subtype)
    return buf.getvalue()


def _upload_wav(
    client: TestClient,
    filename: str = "track.wav",
    **kwargs: Any,
) -> dict[str, Any]:
    raw = _make_stereo_wav(**kwargs)
    res = client.post(
        "/api/mix/tracks/upload",
        files={"file": (filename, raw, "audio/wav")},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _wait_for_mix_job(client: TestClient, job_id: str, timeout_sec: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        res = client.get(f"/api/mix/jobs/{job_id}")
        assert res.status_code == 200, res.text
        data = res.json()
        if data["status"] in ("done", "failed"):
            return data
        time.sleep(0.1)
    raise AssertionError(f"Mix job {job_id} did not finish within {timeout_sec}s")


def test_capabilities_and_profiles_api(client: TestClient) -> None:
    caps = client.get("/api/mix/capabilities")
    assert caps.status_code == 200
    body = caps.json()
    assert body["demucs_allowed"] is False
    assert body["demucs_available"] is False
    assert len(body["builtin_profiles"]) == 8
    assert "edm" in body["builtin_profiles"]
    assert "cinematic" in body["builtin_profiles"]

    profiles = client.get("/api/mix/profiles/builtin")
    assert profiles.status_code == 200
    names = [p["name"] for p in profiles.json()]
    assert len(names) == 8
    assert "vocal_trance_strict" in names

    edm = client.get("/api/mix/profiles/builtin/edm")
    assert edm.status_code == 200
    assert edm.json()["name"] == "edm"

    # Unknown or traversal profile names are rejected with 404
    assert client.get("/api/mix/profiles/builtin/nonexistent").status_code == 404
    assert client.get("/api/mix/profiles/builtin/..%2F..%2Fetc%2Fpasswd").status_code in (400, 404)

    # Custom TOML validation
    valid_toml = """
    name = "custom_club"
    description = "Tight club transitions"

    [weights]
    vocal_collision = 1.4

    [preferences]
    target_overlap_sec = 4.0
    preferred_overlap_min_sec = 2.0
    preferred_overlap_max_sec = 6.0

    [limits]
    max_tail_trim_sec = 6.0
    """
    ok = client.post("/api/mix/profiles/validate", json={"toml": valid_toml})
    assert ok.status_code == 200
    assert ok.json()["name"] == "custom_club"

    bad_range = """
    name = "broken"
    [preferences]
    preferred_overlap_min_sec = 10.0
    preferred_overlap_max_sec = 4.0
    """
    assert client.post("/api/mix/profiles/validate", json={"toml": bad_range}).status_code == 422

    bad_nan = """
    name = "nan_profile"
    [weights]
    energy = nan
    """
    assert client.post("/api/mix/profiles/validate", json={"toml": bad_nan}).status_code == 422

    bad_syntax = client.post("/api/mix/profiles/validate", json={"toml": "not = [valid toml"})
    assert bad_syntax.status_code == 422

    schema = client.get("/api/mix/profiles/schema")
    assert schema.status_code == 200
    assert "properties" in schema.json()


def test_track_upload_validation_parity_and_security(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "songfilm_data",
        max_upload_mb=1,
        max_mix_track_duration_sec=15,
        max_setlist_total_duration_sec=20,
    )
    set_settings(settings)
    init_db()
    with TestClient(create_app()) as client:
        # Reject unsupported extension before disk write
        bad_ext = client.post(
            "/api/mix/tracks/upload",
            files={"file": ("notes.txt", b"hello world", "text/plain")},
        )
        assert bad_ext.status_code == 422

        # Reject invalid RIFF header masquerading as .wav
        bad_wav = client.post(
            "/api/mix/tracks/upload",
            files={"file": ("fake.wav", b"not actually a wave file", "audio/wav")},
        )
        assert bad_wav.status_code == 422

        # Reject oversized payload (> 1 MB)
        oversized = client.post(
            "/api/mix/tracks/upload",
            files={"file": ("huge.wav", b"0" * (1024 * 1024 + 64), "audio/wav")},
        )
        assert oversized.status_code == 413

        # Reject duration above max_mix_track_duration_sec (15s)
        # Mono 8 kHz 16s WAV stays well under 1 MB while exceeding the 15s duration cap.
        buf = io.BytesIO()
        sf.write(buf, np.zeros((8000 * 16, 1), dtype=np.float32), 8000, format="WAV")
        too_long = client.post(
            "/api/mix/tracks/upload",
            files={"file": ("long.wav", buf.getvalue(), "audio/wav")},
        )
        assert too_long.status_code == 422

        # Upload two compatible 11s 22050 Hz WAVs (~970 KB each < 1 MB)
        t1 = _upload_wav(client, "track_a.wav", duration_sec=6.0, sr=22050)
        t2 = _upload_wav(client, "track_b.wav", duration_sec=6.0, sr=22050)
        t_mismatch = _upload_wav(client, "track_c.wav", duration_sec=6.0, sr=16000)

        assert client.get(f"/api/mix/tracks/{t1['id']}").status_code == 200
        stream = client.get(f"/api/mix/tracks/{t1['id']}/stream")
        assert stream.status_code == 200
        assert stream.content[:4] == b"RIFF"

        # Invalid/traversal track IDs return 404
        assert client.get("/api/mix/tracks/../../etc/passwd").status_code == 404
        assert client.get("/api/mix/tracks/not-a-valid-id/stream").status_code == 404

        ok_set = client.post(
            "/api/mix/tracks/validate-set",
            json={"track_ids": [t1["id"], t2["id"]]},
        )
        assert ok_set.status_code == 200
        assert ok_set.json()["compatible"] is True
        assert ok_set.json()["mismatches"] == []

        bad_set = client.post(
            "/api/mix/tracks/validate-set",
            json={"track_ids": [t1["id"], t_mismatch["id"]]},
        )
        assert bad_set.status_code == 200
        assert bad_set.json()["compatible"] is False
        assert bad_set.json()["mismatches"][0]["field"] == "samplerate"

        # Total setlist duration cap (4 x 6s = 24s > 20s)
        too_long_setlist = client.post(
            "/api/mix/jobs/setlist/plan",
            json={"track_ids": [t1["id"], t2["id"], t1["id"], t2["id"]]},
        )
        assert too_long_setlist.status_code == 422

        # Demucs and auto vocal methods are blocked when allow_demucs=False
        for method in ("demucs", "auto"):
            denied = client.post(
                "/api/mix/jobs/plan",
                json={
                    "track_a_id": t1["id"],
                    "track_b_id": t2["id"],
                    "profile_name": "edm",
                    "vocal_method": method,
                },
            )
            assert denied.status_code == 403

        # Unknown extra JSON fields rejected by StrictSchema
        extra_field = client.post(
            "/api/mix/jobs/plan",
            json={
                "track_a_id": t1["id"],
                "track_b_id": t2["id"],
                "profile_name": "edm",
                "unexpected": True,
            },
        )
        assert extra_field.status_code == 422

        # Delete track removes DB row and disk file
        assert client.delete(f"/api/mix/tracks/{t_mismatch['id']}").status_code == 204
        assert client.get(f"/api/mix/tracks/{t_mismatch['id']}").status_code == 404
    set_settings(None)


def test_two_track_plan_preview_execute_custom_profile_and_bridge(client: TestClient) -> None:
    t1 = _upload_wav(client, "opener_edm.wav", duration_sec=14.0, sr=22050, freq_hz=220.0)
    t2 = _upload_wav(client, "closer_edm.wav", duration_sec=14.0, sr=22050, freq_hz=261.63)

    # Plan with built-in profile in "all" mode so multiple candidates are ranked
    plan_res = client.post(
        "/api/mix/jobs/plan",
        json={
            "track_a_id": t1["id"],
            "track_b_id": t2["id"],
            "profile_name": "edm",
            "mode": "all",
            "vocal_method": "heuristic",
        },
    )
    assert plan_res.status_code == 200, plan_res.text
    plan_job = _wait_for_mix_job(client, plan_res.json()["id"])
    assert plan_job["status"] == "done", plan_job
    result = plan_job["result"]
    assert result["recommended_name"]
    assert len(result["ranked"]) >= 2
    # Server filesystem paths must never leak into API responses
    assert "path" not in result["track_a_info"]
    assert "path" not in result["track_b_info"]

    chosen = result["recommended_name"]

    # Unknown candidate_name is rejected synchronously with 422 before creating a job
    bad_cand = client.post(
        f"/api/mix/jobs/{plan_job['id']}/execute",
        json={"candidate_name": "does_not_exist", "output_format": "wav"},
    )
    assert bad_cand.status_code == 422

    # Non-destructive preview render
    prev_res = client.post(
        f"/api/mix/jobs/{plan_job['id']}/preview",
        json={"candidate_name": chosen},
    )
    assert prev_res.status_code == 200
    prev_job = _wait_for_mix_job(client, prev_res.json()["id"])
    assert prev_job["status"] == "done", prev_job
    snippet_stream = client.get(f"/api/mix/tracks/{prev_job['result']['snippet_file_id']}/stream")
    assert snippet_stream.status_code == 200
    assert snippet_stream.content[:4] == b"RIFF"

    # Execute final render as WAV
    exec_res = client.post(
        f"/api/mix/jobs/{plan_job['id']}/execute",
        json={"candidate_name": chosen, "output_format": "wav"},
    )
    assert exec_res.status_code == 200
    exec_job = _wait_for_mix_job(client, exec_res.json()["id"])
    assert exec_job["status"] == "done", exec_job
    out_id = exec_job["result"]["output_file_id"]
    out_stream = client.get(f"/api/mix/tracks/{out_id}/stream")
    assert out_stream.status_code == 200
    assert out_stream.content[:4] == b"RIFF"

    # Also execute as MP3 (source tracks remain intact for re-export!)
    exec_mp3_res = client.post(
        f"/api/mix/jobs/{plan_job['id']}/execute",
        json={"candidate_name": chosen, "output_format": "mp3"},
    )
    assert exec_mp3_res.status_code == 200
    exec_mp3 = _wait_for_mix_job(client, exec_mp3_res.json()["id"])
    assert exec_mp3["status"] == "done", exec_mp3
    mp3_stream = client.get(f"/api/mix/tracks/{exec_mp3['result']['output_file_id']}/stream")
    assert mp3_stream.status_code == 200
    assert mp3_stream.headers["content-type"].startswith("audio/mpeg")

    # History excludes preview jobs
    history = client.get("/api/mix/jobs").json()
    history_kinds = {item["kind"] for item in history}
    assert "preview_two_track" not in history_kinds
    assert "plan_two_track" in history_kinds
    assert "execute_two_track" in history_kinds

    # Custom profile TOML planning cleans up its temp file
    custom_toml = """
    name = "short_blend"
    description = "Short smooth transitions"
    [preferences]
    target_overlap_sec = 3.0
    preferred_overlap_min_sec = 2.0
    preferred_overlap_max_sec = 4.0
    """
    custom_plan_res = client.post(
        "/api/mix/jobs/plan",
        json={
            "track_a_id": t1["id"],
            "track_b_id": t2["id"],
            "profile_name": "edm",
            "profile_toml": custom_toml,
            "vocal_method": "heuristic",
        },
    )
    assert custom_plan_res.status_code == 200
    custom_plan = _wait_for_mix_job(client, custom_plan_res.json()["id"])
    assert custom_plan["status"] == "done", custom_plan
    assert list(get_settings().mix_dir.glob(".profile_*.toml")) == []

    # Bridge rendered mix straight into a new SongFilm music video project
    bridge_res = client.post(
        f"/api/mix/jobs/{exec_job['id']}/send-to-video",
        json={
            "title": "EDM Two-Track Visual",
            "video_style": "visual",
            "demo_mode": True,
            "include_timeline_in_guidance": True,
            "mix_config": {"visual_pacing": "living_scene", "clips_per_segment": 3},
        },
    )
    assert bridge_res.status_code == 200, bridge_res.text
    proj = bridge_res.json()
    assert proj["title"] == "EDM Two-Track Visual"
    assert proj["video_style"] == "visual"
    assert proj["inputs"]["has_mix"] is True
    assert proj["mix_config"]["visual_pacing"] == "living_scene"
    assert "WeaveShift" in proj["director_guidance"]

    # Confirm the imported mix works directly with SongFilm's mvdirector plan pipeline
    planned = client.post(f"/api/projects/{proj['id']}/plan", json={"video_style": "visual"})
    assert planned.status_code == 200, planned.text
    assert planned.json()["stage"] == "prompts_review"
    assert len(planned.json()["manifest"]["shots"]) >= 1

    # Invalid mix_config on new-project send-to-video returns 400 and leaves no orphan project
    projects_before = len(client.get("/api/projects").json())
    bad_new = client.post(
        f"/api/mix/jobs/{exec_job['id']}/send-to-video",
        json={
            "title": "Orphan Guard Mix",
            "demo_mode": True,
            "mix_config": {"clip_seconds": 4.0, "xfade_seconds": 2.5},
        },
    )
    assert bad_new.status_code == 400
    assert len(client.get("/api/projects").json()) == projects_before

    # Also test bridging into an existing SongFilm project with mix_config + atomicity on 400
    existing = client.post(
        "/api/projects",
        json={"title": "Existing Studio Project", "demo_mode": True, "video_style": "visual"},
    ).json()
    bridge_existing = client.post(
        f"/api/mix/jobs/{exec_job['id']}/send-to-video",
        json={
            "target_project_id": existing["id"],
            "include_timeline_in_guidance": True,
            "mix_config": {"visual_pacing": "unified_pool", "loop_blend": "smoothstep"},
        },
    )
    assert bridge_existing.status_code == 200, bridge_existing.text
    assert bridge_existing.json()["id"] == existing["id"]
    assert bridge_existing.json()["inputs"]["has_mix"] is True
    assert bridge_existing.json()["mix_config"]["visual_pacing"] == "unified_pool"
    assert bridge_existing.json()["mix_config"]["loop_blend"] == "smoothstep"

    # Cross-field invalid mix_config against an existing project must NOT corrupt mix.wav or
    # wipe analysis.json!
    proj_dir = get_settings().projects_dir / existing["id"]
    orig_wav = (proj_dir / "inputs" / "mix.wav").read_bytes()
    analysis_marker = proj_dir / "analysis.json"
    analysis_marker.write_text('{"sentinel": true}\n', encoding="utf-8")
    bad_existing = client.post(
        f"/api/mix/jobs/{exec_job['id']}/send-to-video",
        json={
            "target_project_id": existing["id"],
            "mix_config": {"clip_seconds": 4.0, "xfade_seconds": 2.5},
        },
    )
    assert bad_existing.status_code == 400
    assert (proj_dir / "inputs" / "mix.wav").read_bytes() == orig_wav
    assert analysis_marker.is_file() and '"sentinel": true' in analysis_marker.read_text("utf-8")


def test_sample_setlist_cues_delete_and_restart_recovery(client: TestClient) -> None:
    sample_res = client.post("/api/mix/tracks/sample")
    assert sample_res.status_code == 200, sample_res.text
    tracks = sample_res.json()
    assert len(tracks) == 3
    track_ids = [t["id"] for t in tracks]

    parity = client.post("/api/mix/tracks/validate-set", json={"track_ids": track_ids})
    assert parity.status_code == 200
    assert parity.json()["compatible"] is True

    # Invalid transition_overrides keys and non-scalar values are rejected with 422
    bad_override_key = client.post(
        "/api/mix/jobs/setlist/plan",
        json={
            "track_ids": track_ids,
            "transition_overrides": [{"index": 1, "arbitrary_key": "nope"}],
        },
    )
    assert bad_override_key.status_code == 422

    bad_override_nested = client.post(
        "/api/mix/jobs/setlist/plan",
        json={
            "track_ids": track_ids,
            "transition_overrides": [{"index": 1, "mode": {"nested": True}}],
        },
    )
    assert bad_override_nested.status_code == 422

    # Plan 3-track setlist with a natural transition override on junction 2
    plan_res = client.post(
        "/api/mix/jobs/setlist/plan",
        json={
            "track_ids": track_ids,
            "titles": ["Midnight Pulse", "Neon Drift", "Afterglow Finale"],
            "profile_name": "edm",
            "transition_mode": "profile",
            "vocal_method": "heuristic",
            "transition_overrides": [{"index": 2, "mode": "natural", "pause_sec": 0.5}],
        },
    )
    assert plan_res.status_code == 200, plan_res.text
    plan_job = _wait_for_mix_job(client, plan_res.json()["id"])
    assert plan_job["status"] == "done", plan_job
    junctions = plan_job["result"]["junctions"]
    assert len(junctions) == 2
    assert junctions[1]["selected_candidate"] == "natural"

    # Preview setlist
    prev_res = client.post(f"/api/mix/jobs/{plan_job['id']}/preview-setlist")
    assert prev_res.status_code == 200
    prev_job = _wait_for_mix_job(client, prev_res.json()["id"])
    assert prev_job["status"] == "done", prev_job
    assert len(prev_job["result"]["snippets"]) == 2

    # Execute setlist with per-junction snippets
    exec_res = client.post(
        f"/api/mix/jobs/{plan_job['id']}/execute-setlist",
        json={"make_snippets": True, "output_format": "wav"},
    )
    assert exec_res.status_code == 200
    exec_job = _wait_for_mix_job(client, exec_res.json()["id"])
    assert exec_job["status"] == "done", exec_job
    assert exec_job["result"]["duration_sec"] > 20.0
    assert len(exec_job["result"]["snippets"]) == 2

    # Generate Video Cue Sheet via weaveshift.cues
    cues_res = client.post(f"/api/mix/jobs/{plan_job['id']}/cues", json={})
    assert cues_res.status_code == 200, cues_res.text
    cue_sheet = cues_res.json()
    assert len(cue_sheet["cues"]) == 3
    assert cue_sheet["cues"][0]["title"] == "Midnight Pulse"
    assert cue_sheet["cues"][0]["final_start_sec"] == 0.0
    assert cue_sheet["cues"][0]["transition_out_sec"] is not None

    csv_stream = client.get(f"/api/mix/tracks/{cue_sheet['csv_file_id']}/stream")
    assert csv_stream.status_code == 200
    csv_text = csv_stream.text
    assert "title,path,bpm_manifest" in csv_text
    assert "Midnight Pulse" in csv_text
    assert str(get_settings().mix_dir) not in csv_text

    # Delete execute job cleans up its output files without deleting uploaded tracks
    out_file_id = exec_job["result"]["output_file_id"]
    assert client.delete(f"/api/mix/jobs/{exec_job['id']}").status_code == 204
    assert client.get(f"/api/mix/jobs/{exec_job['id']}").status_code == 404
    assert client.get(f"/api/mix/tracks/{out_file_id}").status_code == 404
    assert client.get(f"/api/mix/tracks/{track_ids[0]}").status_code == 200

    # Startup recovery marks interrupted mix jobs as failed
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO mix_jobs (
                id, kind, status, profile_name, plan_job_id,
                result_json, plan_payload_json, error, created_at, updated_at
            ) VALUES (
                'mixj_0123456789abcdef', 'plan_two_track', 'analyzing', 'edm', NULL,
                NULL, NULL, NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            )
            """
        )
    init_db()
    recovered = client.get("/api/mix/jobs/mixj_0123456789abcdef")
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "failed"
    assert "restarted" in (recovered.json()["error"] or "").lower()
