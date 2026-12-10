# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for mvdirector 0.8.0b4 studio features, validation, and security boundaries."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from mvdirector.config import ImageQCConfig, VideoQCConfig

from songfilm_api import service
from songfilm_api.config import Settings
from songfilm_api.main import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for var in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "MVD_LLM_KEY",
        "MVD_LLM_URL",
        "COMFY_ORG_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as c:
        yield c


def _create_project(client: TestClient, *, demo_mode: bool = True) -> dict[str, Any]:
    resp = client.post(
        "/api/projects",
        json={
            "title": "Beta4 Feature Check",
            "music_style": "Synthwave",
            "director_guidance": "Neon street rain",
            "demo_mode": demo_mode,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_split_qc_llm_and_audio_listen_settings_roundtrip(client: TestClient) -> None:
    proj = _create_project(client)
    pid = proj["id"]

    ps = proj["pipeline_settings"]
    assert ps["qc_llm"] is None
    assert ps["audio_llm"] is None
    assert ps["audio_listen"] == "auto"
    assert ps["vision_identity"] is True
    assert ps["min_clip_seconds"] == pytest.approx(2.5)

    resp = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "qc_llm": {"provider": "gemini", "model": "gemini-2.5-flash"},
            "audio_listen": "always",
            "audio_llm": {
                "provider": "openai_compatible",
                "model": "qwen2.5-omni",
                "base_url": "http://127.0.0.1:1234/v1",
                "stream": True,
            },
            "vision_identity": False,
        },
    )
    assert resp.status_code == 200, resp.text
    updated_ps = resp.json()["pipeline_settings"]
    assert updated_ps["qc_llm"] == {
        "provider": "gemini",
        "model": "gemini-2.5-flash",
        "base_url": None,
        "stream": False,
    }
    assert updated_ps["audio_listen"] == "always"
    assert updated_ps["audio_llm"] == {
        "provider": "openai_compatible",
        "model": "qwen2.5-omni",
        "base_url": "http://127.0.0.1:1234/v1",
        "stream": True,
    }
    assert updated_ps["vision_identity"] is False

    # Re-open from disk and confirm YAML persisted cleanly.
    reopened = service.open_project(pid)
    assert reopened.config.qc.llm is not None
    assert reopened.config.qc.llm.provider == "gemini"
    assert reopened.config.qc.llm.model == "gemini-2.5-flash"
    assert reopened.config.qc.vision_identity is False
    assert reopened.config.planning.audio_listen == "always"
    assert reopened.config.planning.audio_llm is not None
    assert reopened.config.planning.audio_llm.provider == "openai_compatible"
    assert reopened.config.planning.audio_llm.stream is True

    # Clearing both auxiliary LLMs reverts to null.
    cleared = client.patch(
        f"/api/projects/{pid}/settings",
        json={"qc_llm": None, "audio_llm": None, "audio_listen": "never"},
    )
    assert cleared.status_code == 200, cleared.text
    cleared_ps = cleared.json()["pipeline_settings"]
    assert cleared_ps["qc_llm"] is None
    assert cleared_ps["audio_llm"] is None
    assert cleared_ps["audio_listen"] == "never"


def test_vision_threshold_shorthands_propagate_and_reset(client: TestClient) -> None:
    proj = _create_project(client)
    pid = proj["id"]

    resp = client.patch(
        f"/api/projects/{pid}/settings",
        json={"vision_spec": 0.75, "vision_artifacts": 0.65, "vision_character": 0.55},
    )
    assert resp.status_code == 200, resp.text
    ps = resp.json()["pipeline_settings"]
    assert ps["vision_spec"] == pytest.approx(0.75)
    assert ps["vision_artifacts"] == pytest.approx(0.65)
    assert ps["vision_character"] == pytest.approx(0.55)

    reopened = service.open_project(pid)
    assert reopened.config.qc.image.vision_spec_hard_min == pytest.approx(0.75)
    assert reopened.config.qc.video.vision_spec_hard_min == pytest.approx(0.75)
    assert reopened.config.qc.image.vision_hard_min == pytest.approx(0.65)
    assert reopened.config.qc.video.vision_hard_min == pytest.approx(0.65)
    assert reopened.config.qc.image.vision_character_hard_min == pytest.approx(0.55)
    assert reopened.config.qc.video.vision_character_hard_min == pytest.approx(0.55)

    # Clearing shorthands restores ImageQCConfig / VideoQCConfig defaults.
    reset = client.patch(
        f"/api/projects/{pid}/settings",
        json={"vision_spec": None, "vision_artifacts": None, "vision_character": None},
    )
    assert reset.status_code == 200, reset.text
    reopened_reset = service.open_project(pid)
    assert reopened_reset.config.qc.vision_spec is None
    assert reopened_reset.config.qc.image.vision_spec_hard_min == pytest.approx(
        ImageQCConfig().vision_spec_hard_min
    )
    assert reopened_reset.config.qc.video.vision_spec_hard_min == pytest.approx(
        VideoQCConfig().vision_spec_hard_min
    )
    assert reopened_reset.config.qc.image.vision_hard_min == pytest.approx(0.50)
    assert reopened_reset.config.qc.image.vision_character_hard_min == pytest.approx(0.40)


def test_assembly_intercut_encoder_pacing_and_distilled_knobs(client: TestClient) -> None:
    proj = _create_project(client)
    pid = proj["id"]

    project_before = service.open_project(pid)
    fp_before = service._analysis_fingerprint(project_before)

    resp = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "assembly_intercut": True,
            "assembly_intercut_min_intensity": 0.8,
            "assembly_intercut_anticipation_frames": 2,
            "encoder": "auto",
            "assembly_workers": 4,
            "broll_min_clip_seconds": 1.25,
            "i2v_fps": 12,
            "nag_enabled": True,
        },
    )
    assert resp.status_code == 200, resp.text
    ps = resp.json()["pipeline_settings"]
    assert ps["assembly_intercut"] is True
    assert ps["assembly_intercut_min_intensity"] == pytest.approx(0.8)
    assert ps["assembly_intercut_anticipation_frames"] == 2
    assert ps["encoder"] == "auto"
    assert ps["assembly_workers"] == 4
    assert ps["broll_min_clip_seconds"] == pytest.approx(1.25)
    assert ps["i2v_fps"] == 12
    assert ps["nag_enabled"] is True

    project_after = service.open_project(pid)
    assert service._analysis_fingerprint(project_after) == fp_before

    # Clearing nullable fields works cleanly.
    cleared = client.patch(
        f"/api/projects/{pid}/settings",
        json={"broll_min_clip_seconds": None, "i2v_fps": None},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["pipeline_settings"]["broll_min_clip_seconds"] is None
    assert cleared.json()["pipeline_settings"]["i2v_fps"] is None


def test_plan_endpoint_accepts_broll_floor_and_audio_listen(client: TestClient) -> None:
    proj = _create_project(client)
    pid = proj["id"]
    sample = client.post(f"/api/projects/{pid}/inputs/sample")
    assert sample.status_code == 200, sample.text

    planned = client.post(
        f"/api/projects/{pid}/plan",
        json={"broll_min_clip_seconds": 1.5, "audio_listen": "never"},
    )
    assert planned.status_code == 200, planned.text
    ps = planned.json()["pipeline_settings"]
    assert ps["broll_min_clip_seconds"] == pytest.approx(1.5)
    assert ps["audio_listen"] == "never"

    # Reject broll_min_clip_seconds > min_clip_seconds (2.5s default).
    bad = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "broll_min_clip_seconds": 3.5},
    )
    assert bad.status_code == 400
    assert "broll_min_clip_seconds" in bad.json()["detail"]


def test_studio_settings_aux_llms_propagate_without_leaking_secrets(client: TestClient) -> None:
    saved = client.patch(
        "/api/settings",
        json={
            "llm_provider": "anthropic",
            "llm_model": "claude-sonnet-4-20250514",
            "anthropic_api_key": "sk-ant-test-secret",
            "gemini_api_key": "AIza-test-secret",
            "qc_llm_provider": "gemini",
            "qc_llm_model": "gemini-2.5-flash",
            "audio_listen": "always",
            "audio_llm_provider": "gemini",
            "audio_llm_model": "gemini-2.5-flash",
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["qc_llm_provider"] == "gemini"
    assert body["qc_llm_model"] == "gemini-2.5-flash"
    assert body["audio_listen"] == "always"
    assert body["audio_llm_provider"] == "gemini"
    assert body["has_anthropic_api_key"] is True
    assert body["has_gemini_api_key"] is True

    # Creating a live project inherits Studio aux LLMs without writing API keys to project.yaml.
    live_proj = _create_project(client, demo_mode=False)
    live_ps = live_proj["pipeline_settings"]
    assert live_ps["qc_llm"]["provider"] == "gemini"
    assert live_ps["qc_llm"]["model"] == "gemini-2.5-flash"
    assert live_ps["audio_listen"] == "always"
    assert live_ps["audio_llm"]["provider"] == "gemini"

    cfg_text = (service.open_project(live_proj["id"]).root / "project.yaml").read_text(
        encoding="utf-8"
    )
    assert "sk-ant-test-secret" not in cfg_text
    assert "AIza-test-secret" not in cfg_text
    parsed_yaml = yaml.safe_load(cfg_text)
    assert parsed_yaml["qc"]["llm"]["provider"] == "gemini"
    assert parsed_yaml["planning"]["audio_listen"] == "always"
    assert parsed_yaml["planning"]["audio_llm"]["provider"] == "gemini"

    # Switching a demo project to live mode also inherits Studio aux LLMs.
    demo_proj = _create_project(client, demo_mode=True)
    switched = client.patch(
        f"/api/projects/{demo_proj['id']}/mode",
        json={"demo_mode": False, "auto_optimize": False},
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["pipeline_settings"]["qc_llm"]["provider"] == "gemini"
    assert switched.json()["pipeline_settings"]["audio_listen"] == "always"

    # Clearing Studio split LLMs with empty string resets them.
    cleared = client.patch(
        "/api/settings",
        json={"qc_llm_provider": "", "audio_llm_provider": "", "audio_listen": "auto"},
    )
    assert cleared.status_code == 200, cleared.text
    cleared_body = cleared.json()
    assert cleared_body["qc_llm_provider"] is None
    assert cleared_body["qc_llm_model"] is None
    assert cleared_body["audio_llm_provider"] is None
    assert cleared_body["audio_llm_model"] is None
    assert cleared_body["audio_listen"] == "auto"


def test_environment_reports_available_encoders(client: TestClient) -> None:
    resp = client.get("/api/environment")
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert isinstance(env["available_encoders"], list)
    if env["ffmpeg_ok"]:
        assert "libx264" in env["available_encoders"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://metadata.google.internal./v1",
        "http://[::ffff:169.254.169.254]/v1",
        "http://user:pass@127.0.0.1:11434",
        "http://127.0.0.1:11434/v1?secret=1",
    ],
)
def test_ssrf_rejected_on_aux_llm_base_urls(client: TestClient, bad_url: str) -> None:
    proj = _create_project(client)
    pid = proj["id"]

    r1 = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "qc_llm": {
                "provider": "openai_compatible",
                "model": "qwen2.5",
                "base_url": bad_url,
            }
        },
    )
    assert r1.status_code == 400, f"expected 400 for {bad_url}, got {r1.status_code}: {r1.text}"

    r2 = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "audio_llm": {
                "provider": "openai_compatible",
                "model": "qwen2.5-omni",
                "base_url": bad_url,
            }
        },
    )
    assert r2.status_code == 400, f"expected 400 for {bad_url}, got {r2.status_code}: {r2.text}"

    r3 = client.patch(
        "/api/settings",
        json={
            "qc_llm_provider": "openai_compatible",
            "qc_llm_model": "qwen2.5",
            "qc_llm_base_url": bad_url,
        },
    )
    assert r3.status_code == 400, f"expected 400 for {bad_url}, got {r3.status_code}: {r3.text}"


@pytest.mark.parametrize(
    "payload",
    [
        {"assembly_workers": True},
        {"i2v_fps": False},
        {"broll_min_clip_seconds": True},
        {"vision_spec": True},
        {"vision_artifacts": False},
        {"vision_character": True},
        {"assembly_intercut_min_intensity": True},
        {"assembly_intercut_anticipation_frames": True},
    ],
)
def test_booleans_rejected_for_numeric_pipeline_settings(
    client: TestClient, payload: dict[str, Any]
) -> None:
    proj = _create_project(client)
    resp = client.patch(f"/api/projects/{proj['id']}/settings", json=payload)
    assert resp.status_code == 422, (
        f"expected 422 for {payload}, got {resp.status_code}: {resp.text}"
    )


def test_cross_field_and_malformed_aux_llm_validation(client: TestClient) -> None:
    proj = _create_project(client)
    pid = proj["id"]

    # broll_min_clip_seconds > min_clip_seconds (2.5)
    r_broll = client.patch(
        f"/api/projects/{pid}/settings",
        json={"broll_min_clip_seconds": 3.0},
    )
    assert r_broll.status_code == 400

    # i2v_fps >= video.fps (24)
    r_fps = client.patch(
        f"/api/projects/{pid}/settings",
        json={"i2v_fps": 24},
    )
    assert r_fps.status_code == 400

    # openai_compatible without base_url
    r_compat = client.patch(
        f"/api/projects/{pid}/settings",
        json={"qc_llm": {"provider": "openai_compatible", "model": "qwen"}},
    )
    assert r_compat.status_code == 400

    # cloud provider without model
    r_nomodel = client.patch(
        f"/api/projects/{pid}/settings",
        json={"qc_llm": {"provider": "gemini"}},
    )
    assert r_nomodel.status_code == 400

    # Control chars in model name
    r_ctrl = client.patch(
        f"/api/projects/{pid}/settings",
        json={"qc_llm": {"provider": "gemini", "model": "gemini-2.5\x00flash"}},
    )
    assert r_ctrl.status_code == 422


def test_qa_r1_studio_provider_switch_clears_stale_fields_and_blocks_ssrf(
    client: TestClient,
) -> None:
    # Configure openai_compatible with base_url and stream=True.
    r1 = client.patch(
        "/api/settings",
        json={
            "qc_llm_provider": "openai_compatible",
            "qc_llm_model": "qwen2.5-vl",
            "qc_llm_base_url": "http://127.0.0.1:1234/v1",
            "qc_llm_stream": True,
        },
    )
    assert r1.status_code == 200, r1.text

    # Switching to gemini clears stale base_url and stream.
    r2 = client.patch(
        "/api/settings",
        json={"qc_llm_provider": "gemini", "qc_llm_model": "gemini-2.5-flash"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["qc_llm_base_url"] is None
    assert r2.json()["qc_llm_stream"] is False

    # Switching to openai without supplying a new model does NOT reuse gemini's model.
    r3 = client.patch("/api/settings", json={"qc_llm_provider": "openai"})
    assert r3.status_code == 400

    # Clear qc_llm, then verify SSRF base_url is still rejected even when provider is None.
    assert client.patch("/api/settings", json={"qc_llm_provider": ""}).status_code == 200
    r_ssrf = client.patch(
        "/api/settings",
        json={"qc_llm_base_url": "http://169.254.169.254/latest/meta-data"},
    )
    assert r_ssrf.status_code == 400

    # Control characters rejected in primary llm_model and test-llm.
    assert client.patch("/api/settings", json={"llm_model": "gemma3\x00bad"}).status_code == 400
    assert (
        client.post(
            "/api/settings/test-llm",
            json={"provider": "gemini", "model": "gemini\x00bad"},
        ).status_code
        == 400
    )


def test_qa_r1_noop_null_vision_shorthand_preserves_hand_tuned_thresholds(
    client: TestClient,
) -> None:
    proj = _create_project(client)
    pid = proj["id"]
    p_obj = service.open_project(pid)
    p_obj.config.qc.image.vision_spec_hard_min = 0.88
    service._write_project_config(p_obj.root, p_obj.config)

    # Sending vision_spec=None when shorthand was already None must NOT clobber 0.88.
    resp = client.patch(f"/api/projects/{pid}/settings", json={"vision_spec": None})
    assert resp.status_code == 200, resp.text
    reloaded = service.open_project(pid)
    assert reloaded.config.qc.image.vision_spec_hard_min == pytest.approx(0.88)


def test_qa_r2_bidi_c1_runtime_creds_and_unset_placeholder_read(client: TestClient) -> None:
    from songfilm_api.extensions import OperationContext

    proj = _create_project(client, demo_mode=False)
    pid = proj["id"]

    # 1. Reject C1 control, YAML NEL, line separator, and bidi override in model names.
    for bad_model in ("gemini\u202eflash", "gemini\x85flash", "gemini\u2028flash"):
        assert (
            client.patch(
                f"/api/projects/{pid}/settings",
                json={"qc_llm": {"provider": "gemini", "model": bad_model}},
            ).status_code
            == 422
        )
        assert client.patch("/api/settings", json={"llm_model": bad_model}).status_code == 400

    # 2. Primary llm_provider switch clears stale llm_base_url and llm_stream.
    assert (
        client.patch(
            "/api/settings",
            json={
                "llm_provider": "openai_compatible",
                "llm_model": "local-vlm",
                "llm_base_url": "http://127.0.0.1:1234/v1",
                "llm_stream": True,
            },
        ).status_code
        == 200
    )
    switched = client.patch(
        "/api/settings",
        json={"llm_provider": "gemini", "llm_model": "gemini-2.5-flash"},
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["llm_base_url"] is None
    assert switched.json()["llm_stream"] is False

    # 3. scoped_project injects & restores MVD_LLM_KEY on qc.llm and planning.audio_llm too.
    assert (
        client.patch(
            f"/api/projects/{pid}/settings",
            json={
                "qc_llm": {
                    "provider": "openai_compatible",
                    "model": "qwen2.5-vl",
                    "base_url": "http://127.0.0.1:1234/v1",
                },
                "audio_llm": {
                    "provider": "openai_compatible",
                    "model": "qwen2.5-omni",
                    "base_url": "http://127.0.0.1:1234/v1",
                },
            },
        ).status_code
        == 200
    )
    # Save openai_compatible_api_key AFTER configuring project's aux LLMs.
    assert (
        client.patch(
            "/api/settings", json={"openai_compatible_api_key": "late-compat-key"}
        ).status_code
        == 200
    )
    loaded = service.open_project(pid, read_only=True)
    assert loaded.config.qc.llm is not None and loaded.config.qc.llm.api_key_env is None
    assert loaded.config.planning.audio_llm is not None
    assert loaded.config.planning.audio_llm.api_key_env is None
    op = OperationContext(
        operation="stills",
        project_id=pid,
        ctx=service.current_request_context(),
        demo_mode=False,
    )
    with service.scoped_project(loaded, op) as scoped:
        assert scoped.config.qc.llm is not None
        assert scoped.config.qc.llm.api_key_env == "MVD_LLM_KEY"
        assert scoped.config.planning.audio_llm is not None
        assert scoped.config.planning.audio_llm.api_key_env == "MVD_LLM_KEY"
    assert loaded.config.qc.llm.api_key_env is None
    assert loaded.config.planning.audio_llm.api_key_env is None

    # 4. Read-only GET /projects/{id} tolerates unset ${MVD_...} placeholders in qc.llm.base_url.
    cfg_path = loaded.root / "project.yaml"
    doc = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    doc["qc"]["llm"]["base_url"] = "${MVD_UNSET_QC_URL}"
    doc["planning"]["audio_llm"]["base_url"] = "${MVD_UNSET_AUDIO_URL}"
    cfg_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    r_get = client.get(f"/api/projects/{pid}")
    assert r_get.status_code == 200, r_get.text


def test_qa_r3_demo_mode_suppresses_aux_llms_and_rejects_stripped_control_chars(
    client: TestClient,
) -> None:
    # 1. Pure whitespace-like control chars (\r\n, \x85, \u2028) must be rejected before .strip().
    for bad in ("\x00", "\r\n", "\x85", "\u2028", "\u202e"):
        assert client.patch("/api/settings", json={"qc_llm_model": bad}).status_code == 400
        assert client.patch("/api/settings", json={"llm_model": bad}).status_code == 400
        assert client.patch("/api/settings", json={"qc_llm_base_url": bad}).status_code == 400

    # 2. Demo Mode pipeline runs end-to-end (plan -> stills -> videos -> assemble) even when
    #    qc_llm / audio_llm are set with no API keys exported, without invoking external LLMs.
    proj = _create_project(client, demo_mode=True)
    pid = proj["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert (
        client.patch(
            f"/api/projects/{pid}/settings",
            json={
                "qc_llm": {"provider": "gemini", "model": "gemini-2.5-flash"},
                "audio_listen": "always",
                "audio_llm": {"provider": "gemini", "model": "gemini-2.5-flash"},
                "broll_min_clip_seconds": 1.25,
                "encoder": "auto",
                "assembly_workers": 2,
                "assembly_intercut": True,
                "assembly_intercut_min_intensity": 0.65,
                "assembly_intercut_anticipation_frames": 2,
            },
        ).status_code
        == 200
    )
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills_resp = client.post(f"/api/projects/{pid}/stills/generate", json={"draft": True})
    assert stills_resp.status_code == 200, stills_resp.text
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    vids_resp = client.post(f"/api/projects/{pid}/videos/generate", json={"draft": True})
    assert vids_resp.status_code == 200, vids_resp.text
    assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200
    asm_resp = client.post(
        f"/api/projects/{pid}/assemble",
        json={"draft": True, "force": True},
    )
    assert asm_resp.status_code == 200, asm_resp.text
    assert asm_resp.json()["assembled_video_path"]
    # Saved qc_llm and audio_llm remain intact in project.yaml after Demo runs.
    reopened = service.open_project(pid)
    assert reopened.config.qc.llm is not None and reopened.config.qc.llm.provider == "gemini"
    assert (
        reopened.config.planning.audio_llm is not None
        and reopened.config.planning.audio_llm.provider == "gemini"
    )
