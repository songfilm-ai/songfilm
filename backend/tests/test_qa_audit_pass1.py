# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for QA/security audit fixes."""

from __future__ import annotations

import dataclasses
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from mvdirector.models import PropDesign, SetDesign

from songfilm_api import band_photo, body_limit, service, shorts, studio_settings, style_refs
from songfilm_api.extensions import RequestContext, set_extensions
from songfilm_api.mix_profiles import ScoringProfileSchema
from songfilm_api.mix_schemas import PlanSetlistRequest, SendMixToVideoRequest
from songfilm_api.schemas import (
    AutopilotJob,
    BandMemberCommit,
    CropBoxSchema,
    UpdatePromptsRequest,
    UpdateStudioSettingsRequest,
    VisualBibleUpdate,
)
from songfilm_api.schemas import (
    TestLlmRequest as LlmTestReq,
)


def _create_project(client: TestClient, title: str = "QA Audit", **extra: Any) -> str:
    payload: dict[str, Any] = {"title": title, "demo_mode": True}
    payload.update(extra)
    res = client.post("/api/projects", json=payload)
    assert res.status_code == 201, res.text
    return str(res.json()["id"])


def _seed_planned_demo_project(client: TestClient) -> str:
    pid = _create_project(client)
    res = client.post(f"/api/projects/{pid}/inputs/sample")
    assert res.status_code == 200, res.text
    res = client.post(f"/api/projects/{pid}/plan", json={})
    assert res.status_code == 200, res.text
    return pid


# --- 1. Credential Exfiltration & SSRF / Origin Binding ----------------------------------------


@pytest.mark.parametrize(
    ("provider", "secret_field", "env_key"),
    [
        ("openai", "openai_api_key", "OPENAI_API_KEY"),
        ("anthropic", "anthropic_api_key", "ANTHROPIC_API_KEY"),
        ("gemini", "gemini_api_key", "GEMINI_API_KEY"),
    ],
)
def test_llm_connection_does_not_leak_stored_keys_to_custom_base_url(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    secret_field: str,
    env_key: str,
) -> None:
    """Custom base_url overrides in /test-llm must never receive stored cloud API keys."""
    monkeypatch.setenv(env_key, f"host-{provider}-secret")
    if provider == "gemini":
        monkeypatch.setenv("GOOGLE_API_KEY", "host-google-secret")

    service.update_studio_settings(
        UpdateStudioSettingsRequest.model_validate({secret_field: f"stored-{provider}-secret"})
    )

    captured: dict[str, Any] = {}

    def _fake_verify(llm_cfg: Any, *, check_vision: bool, environ: dict[str, str]) -> Any:
        captured["cfg"] = llm_cfg
        captured["environ"] = dict(environ)
        return SimpleNamespace(
            json_ok=True,
            json_detail="ok",
            json_error_kind="",
            json_seconds=0.01,
            vision="skipped",
            vision_detail="",
            vision_error_kind="",
            vision_seconds=0.0,
            missing_model=None,
        )

    with patch("songfilm_api.service.mvd_api.verify_llm_config", side_effect=_fake_verify):
        res = service.test_llm_connection(
            LlmTestReq(
                provider=provider,  # type: ignore[arg-type]
                model="test-model",
                base_url="http://127.0.0.1:19999/v1",
                check_vision=False,
            )
        )

    assert res.ok is True
    env_passed = captured["environ"]
    assert env_key not in env_passed
    if provider == "gemini":
        assert "GOOGLE_API_KEY" not in env_passed
    assert "MVD_LLM_URL" not in env_passed


def test_llm_connection_does_not_inherit_base_url_or_model_across_providers(
    client: TestClient,
) -> None:
    """Switching provider in /test-llm must not inherit another provider's base_url/model."""
    service.update_studio_settings(
        UpdateStudioSettingsRequest(
            llm_provider="openai_compatible",
            llm_model="local-custom-model",
            llm_base_url="http://127.0.0.1:11434/v1",
        )
    )

    seen_configs: list[Any] = []

    def _fake_verify(llm_cfg: Any, *, check_vision: bool, environ: dict[str, str]) -> Any:
        seen_configs.append(llm_cfg)
        return SimpleNamespace(
            json_ok=True,
            json_detail="ok",
            json_error_kind="",
            json_seconds=0.01,
            vision="skipped",
            vision_detail="",
            vision_error_kind="",
            vision_seconds=0.0,
            missing_model=None,
        )

    with patch("songfilm_api.service.mvd_api.verify_llm_config", side_effect=_fake_verify):
        # 1) Omitting model does NOT inherit the openai_compatible model ("local-custom-model").
        res_empty = service.test_llm_connection(
            LlmTestReq(provider="openai", api_key="sk-inline", check_vision=False)
        )
        assert res_empty.ok is False
        assert res_empty.model == ""

        # 2) Passing an openai model does NOT inherit the openai_compatible base_url.
        res_ok = service.test_llm_connection(
            LlmTestReq(provider="openai", model="gpt-4o", api_key="sk-inline", check_vision=False)
        )
        assert res_ok.ok is True

    assert len(seen_configs) == 1
    assert seen_configs[0].provider == "openai"
    assert seen_configs[0].base_url is None
    assert seen_configs[0].model == "gpt-4o"


def test_project_mode_rejects_arbitrary_hosted_llm_base_url_override(client: TestClient) -> None:
    """Project-level llm_base_url for hosted providers must match official or Studio origin."""
    pid = _create_project(client)
    res = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": False,
            "llm_enabled": True,
            "llm_provider": "openai",
            "llm_base_url": "http://127.0.0.1:19999/v1",
        },
    )
    assert res.status_code == 400


def test_studio_settings_invalidates_comfy_secrets_on_origin_change(client: TestClient) -> None:
    """Changing or clearing comfy_url without re-entering secrets must wipe old credentials."""
    service.update_studio_settings(
        UpdateStudioSettingsRequest(
            comfy_url="http://127.0.0.1:8188",
            comfy_auth_type="bearer",
            comfy_token="tok-old-secret",
            comfy_org_api_key="org-old-secret",
        )
    )
    loaded = studio_settings.load_studio_settings()
    assert loaded.comfy_token == "tok-old-secret"
    assert loaded.comfy_org_api_key == "org-old-secret"

    service.update_studio_settings(UpdateStudioSettingsRequest(comfy_url="http://127.0.0.1:8189"))
    loaded2 = studio_settings.load_studio_settings()
    assert loaded2.comfy_token is None
    assert loaded2.comfy_password is None
    assert loaded2.comfy_org_api_key is None


def test_validate_comfy_url_rejects_idna_invalid_host_with_400() -> None:
    """Malformed IDNA hosts like http://..:8188 must return 400, not unhandled 500."""
    with pytest.raises(HTTPException) as exc:
        service._validate_comfy_url("http://..:8188")
    assert exc.value.status_code == 400


# --- 2. Request Body Limit Bypass & Input Validation -------------------------------------------


def test_spoofed_multipart_content_type_on_json_route_enforces_non_multipart_cap(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """JSON routes stay capped at MAX_NON_MULTIPART_BODY_BYTES even with spoofed multipart."""
    monkeypatch.setattr(body_limit, "MAX_NON_MULTIPART_BODY_BYTES", 2048)
    res = client.post(
        "/api/projects",
        content=b"x" * 4096,
        headers={
            "content-type": "multipart/form-data; boundary=fake",
            "content-length": "4096",
        },
    )
    assert res.status_code == 413


def test_mix_profile_rejects_nested_non_finite_floats(client: TestClient) -> None:
    """Nested NaN/Inf values in TOML profile tables must be rejected."""
    for bad_val in ("nan", "inf", "-inf"):
        toml_body = f'name = "bad"\n[weights.nested]\nx = {bad_val}\n'
        with pytest.raises(ValueError, match="finite"):
            ScoringProfileSchema.from_toml(toml_body)
        res = client.post("/api/mix/profiles/validate", json={"toml": toml_body})
        assert res.status_code in (400, 422)


def test_mix_schemas_reject_nan_transition_overrides_and_control_char_titles() -> None:
    """PlanSetlistRequest rejects NaN overrides; SendMixToVideoRequest rejects control chars."""
    with pytest.raises(ValueError, match="finite"):
        PlanSetlistRequest(
            track_ids=["a", "b", "c"],
            transition_overrides=[{"index": 0, "pause_sec": float("nan")}],
        )

    for bad_title in ("Bad\r\nTitle", "Bad\x00Title", "Bad\u202eTitle"):
        with pytest.raises(ValueError, match="control"):
            SendMixToVideoRequest(title=bad_title)


def test_serve_project_file_sets_nosniff_header(client: TestClient) -> None:
    """Project file downloads must carry X-Content-Type-Options: nosniff."""
    pid = _create_project(client)
    res = client.post(f"/api/projects/{pid}/inputs/sample")
    assert res.status_code == 200
    fres = client.get(f"/api/projects/{pid}/files/inputs/mix.wav")
    assert fres.status_code == 200
    assert fres.headers.get("x-content-type-options") == "nosniff"


# --- 3. Visual Bible / Prompt Path Traversal, Stage Regression & Policy Hooks -----------------


def test_update_prompts_rejects_invalid_plate_and_prop_paths(client: TestClient) -> None:
    """Visual Bible plate/prop paths must stay strictly under assets/plates/ and assets/props/."""
    pid = _seed_planned_demo_project(client)
    detail = service.build_project_detail(pid)
    assert detail.manifest is not None

    for bad_path in (
        ".env",
        "project.yaml",
        "../../etc/passwd",
        "inputs/mix.wav",
        "assets/plates",
        "assets/props",
    ):
        with pytest.raises(HTTPException) as exc:
            service.update_prompts(
                pid,
                UpdatePromptsRequest(
                    visual_bible=VisualBibleUpdate(
                        settings=[SetDesign(name="Club", description="Club", plate=bad_path)]
                    )
                ),
            )
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc2:
            service.update_prompts(
                pid,
                UpdatePromptsRequest(
                    visual_bible=VisualBibleUpdate(
                        props=[PropDesign(id="mic", name="Mic", description="Mic", plate=bad_path)]
                    )
                ),
            )
        assert exc2.value.status_code == 400


def test_approve_stills_does_not_regress_advanced_stage(client: TestClient) -> None:
    """Approving still prompts or stills from videos_review/assembled preserves stage."""
    pid = _seed_planned_demo_project(client)
    res_p = client.post(f"/api/projects/{pid}/prompts/approve")
    assert res_p.status_code == 200, res_p.text
    res = client.post(f"/api/projects/{pid}/stills/generate", json={})
    assert res.status_code == 200, res.text

    service._save_project_meta(pid, stage="videos_review")
    detail = service.approve_still_prompts(pid)
    assert detail.stage == "videos_review"

    service._save_project_meta(pid, stage="assembled")
    detail2 = service.approve_all_stills(pid)
    assert detail2.stage == "assembled"


def test_delete_project_checks_policy_and_cleans_up_in_memory_state(client: TestClient) -> None:
    """delete_project must invoke check_policy('delete_project', ...) and evict runtime dicts."""
    pid = _create_project(client)
    seen_actions: list[str] = []

    class _RecordingHook:
        def check_policy(
            self, action: str, payload: dict[str, Any], ctx: RequestContext | None
        ) -> None:
            seen_actions.append(action)

        def on_stage_start(self, project_id: str, stage: str, ctx: RequestContext | None) -> None:
            pass

        def on_stage_complete(
            self,
            project_id: str,
            stage: str,
            usage: dict[str, Any],
            ctx: RequestContext | None,
        ) -> None:
            pass

        def on_stage_error(
            self, project_id: str, stage: str, error: Exception, ctx: RequestContext | None
        ) -> None:
            pass

        def submit_final_render(
            self, project_id: str, runner: Any, ctx: RequestContext | None
        ) -> None:
            pass

        def cancel_final_render(self, project_id: str, ctx: RequestContext | None) -> bool:
            return False

    prev = service.get_extensions()
    set_extensions(dataclasses.replace(prev, execution_hook=_RecordingHook()))  # type: ignore[arg-type]
    try:
        with service._AUTOPILOT_LOCK:
            service._AUTOPILOT_PAUSE_EVENTS[pid] = threading.Event()
        with service._LIVE_PROGRESS_LOCK:
            service._LIVE_PROGRESS[pid] = {"active": True}

        service.delete_project(pid)
        assert "delete_project" in seen_actions
        assert pid not in service._AUTOPILOT_PAUSE_EVENTS
        assert pid not in service._LIVE_PROGRESS
    finally:
        set_extensions(prev)


# --- 4. Subprocess Hardening, Tracklist Bounds, Mix Prepare, Shorts Cap -----------------------


def test_validate_sfx_audio_passes_protocol_whitelist_and_dash_dash(tmp_path: Path) -> None:
    """_validate_sfx_audio must isolate ffprobe with -protocol_whitelist file and --."""
    sample = tmp_path / "-leading-dash.mp3"
    sample.write_bytes(b"ID3")
    seen_cmd: list[str] = []

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_cmd.extend(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout='{"streams":[{"codec_type":"audio"}],"format":{"duration":"2.0"}}',
            stderr="",
        )

    with patch("songfilm_api.service.subprocess.run", side_effect=_fake_run):
        service._validate_sfx_audio(sample)

    assert "-protocol_whitelist" in seen_cmd
    idx = seen_cmd.index("-protocol_whitelist")
    assert seen_cmd[idx + 1] == "file"
    assert "--" in seen_cmd
    assert seen_cmd[seen_cmd.index("--") + 1] == str(sample)


def test_prepare_project_audio_rejects_mix_mode(client: TestClient) -> None:
    """prepare_project_audio (standard vocal extraction) must reject Mix Mode projects."""
    pid = _create_project(client, mode="mix")
    res = client.post(
        f"/api/projects/{pid}/prepare",
        files={"file": ("mix.wav", b"RIFF\x00\x00\x00\x00WAVE", "audio/wav")},
    )
    assert res.status_code == 400
    assert "mix mode" in res.json()["detail"].lower()


def test_upload_tracklist_enforces_size_limit_and_redacts_paths(client: TestClient) -> None:
    """Tracklist uploads must enforce MAX_TRACKLIST_BYTES and avoid leaking internal paths."""
    pid = _create_project(client, mode="mix")
    oversized = b"0:00 Track\n" * ((service.MAX_TRACKLIST_BYTES // 11) + 100)
    res = client.post(
        f"/api/projects/{pid}/inputs/tracklist",
        files={"file": ("setlist.txt", oversized, "text/plain")},
    )
    assert res.status_code == 413

    res2 = client.post(
        f"/api/projects/{pid}/inputs/tracklist",
        files={"file": ("setlist.json", b"{not-valid-json", "application/json")},
    )
    assert res2.status_code == 400
    assert str(service._project_root(pid)) not in res2.json()["detail"]


def test_shorts_medley_rejects_empty_and_caps_total_duration(tmp_path: Path) -> None:
    """_render_medley_clip returns 400 on 0 valid segments and caps at MAX_SHORT_SECONDS."""
    src = tmp_path / "cut.mp4"
    src.write_bytes(b"fake")
    out_mp4 = tmp_path / "out.mp4"
    out_jpg = tmp_path / "out.jpg"

    with pytest.raises(HTTPException) as exc:
        shorts._render_medley_clip(
            src,
            out_mp4,
            out_jpg,
            [
                shorts.ShortSegment(start=10.0, end=5.0, label="bad1"),
                shorts.ShortSegment(start=20.0, end=20.0, label="bad2"),
            ],
            aspect_ratio="9:16",
            reframe_mode="crop",
            has_audio=True,
        )
    assert exc.value.status_code == 400

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"rendered")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("songfilm_api.shorts.subprocess.run", side_effect=_fake_run):
        dur = shorts._render_medley_clip(
            src,
            out_mp4,
            out_jpg,
            [
                shorts.ShortSegment(start=0.0, end=30.0, label="a"),
                shorts.ShortSegment(start=35.0, end=65.0, label="b"),
                shorts.ShortSegment(start=70.0, end=100.0, label="c"),
            ],
            aspect_ratio="9:16",
            reframe_mode="crop",
            has_audio=True,
        )

    assert dur <= shorts.MAX_SHORT_SECONDS + 1e-6


# --- 5. Concurrency & State Machine Fixes ------------------------------------------------------


def test_start_final_render_returns_409_while_autopilot_running(client: TestClient) -> None:
    """Final render cannot start concurrently with an active Autopilot job."""
    pid = _seed_planned_demo_project(client)
    service._save_autopilot_job(
        pid,
        AutopilotJob(
            status="running",
            current_step="stills",
            started_at="2026-01-01T00:00:00Z",
        ),
    )
    with pytest.raises(HTTPException) as exc:
        service.start_final_render(pid)
    assert exc.value.status_code == 409
    assert "Autopilot" in exc.value.detail


def test_commit_band_members_preserves_group_photo_on_invalid_crop(client: TestClient) -> None:
    """An invalid crop box must not delete the uploaded band group photo, allowing retry."""
    pid = _seed_planned_demo_project(client)
    from PIL import Image

    proj = service.open_project(pid)
    img = Image.new("RGB", (64, 64), (100, 120, 140))
    upload_id, group_path = band_photo.save_group_upload(proj, img)
    img.close()

    with pytest.raises(HTTPException) as exc:
        service.commit_band_members(
            pid,
            upload_id=upload_id,
            members=[
                BandMemberCommit(
                    id="singer",
                    name="Singer",
                    crop_box=CropBoxSchema(x1=50, y1=50, x2=10, y2=10),
                )
            ],
        )
    assert exc.value.status_code == 400
    assert group_path.is_file()


def test_shot_prompt_update_enforces_7_simultaneous_member_ceiling() -> None:
    """Simultaneous characters per shot cap at 7 while collective band commits still allow 8+."""
    from pydantic import ValidationError

    from songfilm_api.schemas import CommitBandMembersRequest, ShotPromptUpdate

    ok = ShotPromptUpdate(id="s001", characters=[f"member_{i}" for i in range(1, 8)])
    assert len(ok.characters or []) == 7

    with pytest.raises(ValidationError, match="At most 7 band/cast members"):
        ShotPromptUpdate(id="s001", characters=[f"member_{i}" for i in range(1, 9)])

    # Larger collectives (e.g. 9 members) remain allowed in the project roster.
    collective = CommitBandMembersRequest(
        upload_id="a1b2c3d4e5f60718",
        members=[
            BandMemberCommit(
                id=f"member_{i}",
                name=f"Member {i}",
                crop_box=CropBoxSchema(x1=0, y1=0, x2=32, y2=32),
                is_primary=(i == 1),
            )
            for i in range(1, 10)
        ],
    )
    assert len(collective.members) == 9


def test_pause_autopilot_marks_paused_even_when_worker_raises_on_interrupt(
    client: TestClient,
) -> None:
    """When pause_event is set during ComfyUI interruption, Autopilot must settle as 'paused'."""
    pid = _seed_planned_demo_project(client)
    pause_event = threading.Event()
    pause_event.set()
    with service._AUTOPILOT_LOCK:
        service._AUTOPILOT_PAUSE_EVENTS[pid] = pause_event
    job = AutopilotJob(
        status="running",
        current_step="stills",
        started_at="2026-01-01T00:00:00Z",
    )
    service._save_autopilot_job(pid, job)

    with patch.object(
        service, "generate_project_stills", side_effect=RuntimeError("ComfyUI interrupted")
    ):
        service._run_autopilot_job(
            pid,
            job,
            video_style=None,
            mode=None,
            pause_event=pause_event,
        )

    meta = service.get_project_row(pid)
    ap = meta.get("autopilot") or {}
    assert ap.get("status") == "paused"
    assert ap.get("error") is None
    time.sleep(0.01)
    assert pid not in service._AUTOPILOT_PAUSE_EVENTS


# --- 6. Pass-2 Security, Memory-Leak, & Boundary Hardening -------------------------------------


def test_pause_autopilot_does_not_leak_events_for_missing_or_idle_projects(
    client: TestClient,
) -> None:
    """Calling /autopilot/pause on nonexistent or idle projects must not leak pause events."""
    with service._AUTOPILOT_LOCK:
        service._AUTOPILOT_PAUSE_EVENTS.clear()

    for idx in range(25):
        res = client.post(f"/api/projects/missing_{idx}/autopilot/pause")
        assert res.status_code == 404

    pid = _create_project(client)
    res_idle = client.post(f"/api/projects/{pid}/autopilot/pause")
    assert res_idle.status_code == 200

    with service._AUTOPILOT_LOCK:
        assert len(service._AUTOPILOT_PAUSE_EVENTS) == 0


def test_body_limit_normalizes_repeated_slashes_against_multipart_spoofing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated slashes like //api/projects must still enforce MAX_NON_MULTIPART_BODY_BYTES."""
    monkeypatch.setattr(body_limit, "MAX_NON_MULTIPART_BODY_BYTES", 1024)
    res = client.post(
        "http://testserver//api/projects",
        content=b"x" * 2048,
        headers={
            "content-type": "multipart/form-data; boundary=fake",
            "content-length": "2048",
        },
    )
    assert res.status_code == 413


def test_studio_settings_invalidates_llm_keys_on_origin_change_and_rejects_malformed_hosts(
    client: TestClient,
) -> None:
    """Redirecting LLM base_url to a new non-official origin must wipe stored write-only keys."""
    r1 = client.patch(
        "/api/settings",
        json={
            "llm_provider": "openai",
            "llm_model": "gpt-4o",
            "openai_api_key": "sk-secret-openai",
        },
    )
    assert r1.status_code == 200
    r2 = client.patch(
        "/api/settings",
        json={"llm_provider": "openai", "llm_base_url": "http://127.0.0.1:19999/v1"},
    )
    assert r2.status_code == 200
    assert studio_settings.load_studio_settings().openai_api_key is None

    r3 = client.patch(
        "/api/settings",
        json={
            "llm_provider": "openai_compatible",
            "llm_model": "local-m",
            "llm_base_url": "http://127.0.0.1:11434/v1",
            "openai_compatible_api_key": "sk-secret-compat",
        },
    )
    assert r3.status_code == 200
    r4 = client.patch("/api/settings", json={"llm_base_url": "http://127.0.0.1:19999/v1"})
    assert r4.status_code == 200
    assert studio_settings.load_studio_settings().openai_compatible_api_key is None

    for bad_url in ("http://..:8188", "http://.:8188"):
        r_bad = client.patch("/api/settings", json={"llm_base_url": bad_url})
        assert r_bad.status_code == 400


def test_mix_stream_sets_nosniff_and_profiles_reject_any_table_nan(client: TestClient) -> None:
    """Mix stream endpoints carry nosniff; profile TOML rejects non-finite floats in any table."""
    res_sample = client.post("/api/mix/tracks/sample")
    assert res_sample.status_code == 200
    tid = res_sample.json()[0]["id"]
    res_stream = client.get(f"/api/mix/tracks/{tid}/stream")
    assert res_stream.status_code == 200
    assert res_stream.headers.get("x-content-type-options") == "nosniff"

    toml_any_table = 'name = "bad"\n[extra.nested]\nv = nan\n'
    with pytest.raises(ValueError, match="finite"):
        ScoringProfileSchema.from_toml(toml_any_table)
    res_val = client.post("/api/mix/profiles/validate", json={"toml": toml_any_table})
    assert res_val.status_code == 422


def test_symlink_rejection_before_resolve_for_band_photo_and_style_refs(
    client: TestClient,
) -> None:
    """Intra-directory symlinks must be rejected before .resolve() dereferences them."""
    pid = _create_project(client)
    proj = service.open_project(pid)

    gdir = band_photo.group_uploads_dir(proj)
    gdir.mkdir(parents=True, exist_ok=True)
    real_group = gdir / "aaaaaaaaaaaaaaaa.png"
    real_group.write_bytes(b"png")
    link_group = gdir / "bbbbbbbbbbbbbbbb.png"
    link_group.symlink_to(real_group)
    with pytest.raises(HTTPException) as exc1:
        band_photo.resolve_group_upload(proj, "bbbbbbbbbbbbbbbb")
    assert exc1.value.status_code == 404

    sdir = style_refs.style_refs_dir(proj)
    sdir.mkdir(parents=True, exist_ok=True)
    real_ref = sdir / "ref_real.png"
    real_ref.write_bytes(b"png")
    link_ref = sdir / "ref_link.png"
    link_ref.symlink_to(real_ref)
    with pytest.raises(HTTPException) as exc2:
        style_refs.resolve_style_reference(proj, "ref_link.png")
    assert exc2.value.status_code == 404


def test_transition_mode_tracks_mvdirector_video_transition() -> None:
    """songfilm's TransitionMode must accept every mvdirector VideoConfig.transition value."""
    import typing

    from mvdirector.config import VideoConfig

    from songfilm_api.schemas import TransitionMode

    mvd_modes = set(typing.get_args(VideoConfig.model_fields["transition"].annotation))
    assert mvd_modes <= set(typing.get_args(TransitionMode))
