# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for mvdirector post-v0.8.0b1 & pilot-audit leverage in SongFilm Studio."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from mvdirector.llm.check import LLMCheckResult
from mvdirector.models import (
    AudioSlice,
    Character,
    Framing,
    Manifest,
    ReferenceSet,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
    WardrobeState,
)
from mvdirector.setup import ComfyProbe, ComfyWiringReport
from PIL import Image

from songfilm_api import band_photo, service
from songfilm_api.audio_intel import analyze_audio_with_llm
from songfilm_api.config import Settings


def _make_png_bytes(
    width: int = 256,
    height: int = 384,
    color: tuple[int, int, int] = (40, 80, 140),
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _create_planned_demo_project(
    client: TestClient,
    title: str = "Pilot Leverage Test",
) -> dict[str, Any]:
    created = client.post("/api/projects", json={"title": title, "demo_mode": True})
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    sample = client.post(f"/api/projects/{project_id}/inputs/sample")
    assert sample.status_code == 200, sample.text
    planned = client.post(f"/api/projects/{project_id}/plan", json={"vocals": "solo"})
    assert planned.status_code == 200, planned.text
    return planned.json()


# --- Phase 1: Compatibility & Single-Concurrency Enforcement ------------------


def test_nullable_inputs_vocals_and_lyrics_handled_cleanly(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Instrumental Track", "demo_mode": True})
    assert created.status_code == 201
    project_id = created.json()["id"]

    # Simulate an instrumental project.yaml where inputs.vocals and inputs.lyrics are null.
    cfg_path = service._project_root(project_id) / "project.yaml"
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["inputs"]["vocals"] = None
    raw["inputs"]["lyrics"] = None
    cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    detail = client.get(f"/api/projects/{project_id}")
    assert detail.status_code == 200, detail.text
    inputs = detail.json()["inputs"]
    assert inputs["has_vocals"] is False
    assert inputs["has_lyrics"] is False

    # Clearing stems should not crash when inputs.vocals is None.
    cleared = client.delete(f"/api/projects/{project_id}/inputs/stems")
    assert cleared.status_code == 200, cleared.text

    # Writing lyrics text restores inputs.lyrics cleanly.
    updated = client.put(
        f"/api/projects/{project_id}/inputs/text",
        json={
            "lyrics": "[Verse 1]\nInstrumental with a whisper\n",
            "music_style": "Ambient synth",
            "director_guidance": "Slow fog over water",
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["inputs"]["has_lyrics"] is True

    # Rule-based brief draft also succeeds when inputs.lyrics is reset to None.
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["inputs"]["lyrics"] = None
    cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    briefed = client.post(
        f"/api/projects/{project_id}/brief",
        json={"idea": "Midnight rooftop synthesizer jam"},
    )
    assert briefed.status_code == 200, briefed.text
    assert briefed.json()["inputs"]["has_lyrics"] is True


def test_max_concurrency_is_rejected_in_api_and_clamped_to_one(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _create_planned_demo_project(client, title="Concurrency Lock Test")
    project_id = proj["id"]

    # API strictly forbids setting max_concurrency to anything (extra="forbid").
    bad_high = client.patch(f"/api/projects/{project_id}/settings", json={"max_concurrency": 4})
    assert bad_high.status_code == 422
    bad_low = client.patch(f"/api/projects/{project_id}/settings", json={"max_concurrency": 0})
    assert bad_low.status_code == 422

    # Even if project.yaml is hand-edited to max_concurrency: 4, config writes reset it to 1.
    cfg_path = service._project_root(project_id) / "project.yaml"
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["comfy"]["max_concurrency"] = 4
    cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    patched = client.patch(f"/api/projects/{project_id}/settings", json={"cache_enabled": True})
    assert patched.status_code == 200
    saved = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert saved["comfy"]["max_concurrency"] == 1

    # Restore hand-edited max_concurrency: 4 and verify generate forces max_concurrency=1.
    raw["comfy"]["max_concurrency"] = 4
    cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    approved = client.post(f"/api/projects/{project_id}/prompts/approve")
    assert approved.status_code == 200

    seen_calls: list[dict[str, Any]] = []
    real_generate = service.mvd_api.generate

    def _spy_generate(project_ref: Any, *args: Any, **kwargs: Any) -> Any:
        seen_calls.append(
            {
                "kw_max_concurrency": kwargs.get("max_concurrency"),
                "cfg_max_concurrency": project_ref.config.comfy.max_concurrency,
            }
        )
        return real_generate(project_ref, *args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "generate", _spy_generate)
    shot_id = proj["manifest"]["shots"][0]["id"]
    gen = client.post(f"/api/projects/{project_id}/stills/generate", json={"shot_ids": [shot_id]})
    assert gen.status_code == 200, gen.text
    assert seen_calls
    assert all(c["kw_max_concurrency"] == 1 for c in seen_calls)
    assert all(c["cfg_max_concurrency"] == 1 for c in seen_calls)


def test_composed_prompt_preview_matches_dual_panel_and_multi_member_binding(
    client: TestClient,
) -> None:
    created = client.post("/api/projects", json={"title": "Band & Dual Panel", "demo_mode": True})
    assert created.status_code == 201
    project_id = created.json()["id"]
    project = service.open_project(project_id)

    # Create a custom still workflow template exposing reference_image, _2, _3.
    wf_dir = project.root / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "2": {"class_type": "LoadImage", "inputs": {"image": ""}},
        "3": {"class_type": "LoadImage", "inputs": {"image": ""}},
        "4": {"class_type": "LoadImage", "inputs": {"image": ""}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
    }
    (wf_dir / "multi_still.api.json").write_text(json.dumps(graph), encoding="utf-8")
    bindings = {
        "workflow": "multi_still.api.json",
        "inputs": {
            "positive_prompt": [{"node": "1", "field": "text"}],
            "reference_image": [{"node": "2", "field": "image"}],
            "reference_image_2": [{"node": "3", "field": "image"}],
            "reference_image_3": [{"node": "4", "field": "image"}],
        },
        "required": ["positive_prompt"],
        "output": {"node": "9", "extensions": [".png"]},
    }
    (wf_dir / "multi_still.bindings.json").write_text(json.dumps(bindings), encoding="utf-8")
    project.config.comfy.workflows["still"] = "multi_still.bindings.json"
    service._write_project_config(project.root, project.config)

    # Write real PNG files for 3 characters + lead face crop.
    ref_dir = project.reference_dir
    ref_dir.mkdir(parents=True, exist_ok=True)
    for name in ("lead_front.png", "lead_face.png", "guitar_front.png", "drums_front.png"):
        (ref_dir / name).write_bytes(_make_png_bytes(64, 64))

    lead = Character(
        name="Nova",
        appearance="Woman with silver hair.",
        wardrobe=[WardrobeState(id="w1", description="Black leather jacket.")],
        references={
            "w1": ReferenceSet(
                sheet="assets/reference/lead_front.png",
                panels={
                    "front": "assets/reference/lead_front.png",
                    "face": "assets/reference/lead_face.png",
                },
            )
        },
    )
    guitar = Character(
        name="Kai",
        appearance="Man with dark curls.",
        references={"base": ReferenceSet(sheet="assets/reference/guitar_front.png")},
    )
    drums = Character(
        name="Rina",
        appearance="Woman with short bob.",
        references={"base": ReferenceSet(sheet="assets/reference/drums_front.png")},
    )
    manifest = Manifest(
        title="Band & Dual Panel",
        duration=12.0,
        fps=24,
        character=lead,
        characters={"lead": lead, "guitar": guitar, "drums": drums},
        visual_bible=VisualBible(
            style="Neon cinema",
            palette="Cyan and amber",
            lighting="Rim light",
            settings=[SetDesign(name="Stage", description="Dark club stage.")],
        ),
        shots=[
            Shot(
                id="s001",
                index=0,
                start=0.0,
                end=4.0,
                num_frames=97,
                type=ShotType.LIPSYNC,
                framing=Framing.MEDIUM_CLOSE,
                audio_slice=AudioSlice(
                    path="assets/audio/s001.wav", start=0.0, end=4.0, head_handle=0.0
                ),
                character="lead",
                characters=["lead"],
                wardrobe="w1",
                setting="Stage",
                still_prompt="Nova sings at the mic.",
            ),
            Shot(
                id="s002",
                index=1,
                start=4.0,
                end=8.0,
                num_frames=97,
                type=ShotType.PERFORMANCE,
                framing=Framing.WIDE,
                audio_slice=AudioSlice(
                    path="assets/audio/s002.wav", start=4.0, end=8.0, head_handle=0.0
                ),
                character="lead",
                characters=["lead"],
                wardrobe="w1",
                setting="Stage",
                still_prompt="Nova stands at center stage, back to the camera.",
            ),
            Shot(
                id="s003",
                index=2,
                start=8.0,
                end=12.0,
                num_frames=97,
                type=ShotType.PERFORMANCE,
                framing=Framing.WIDE,
                audio_slice=AudioSlice(
                    path="assets/audio/s003.wav", start=8.0, end=12.0, head_handle=0.0
                ),
                character="lead",
                characters=["lead", "guitar", "drums"],
                wardrobe="w1",
                setting="Stage",
                still_prompt="Nova, Kai, and Rina perform together on stage.",
            ),
        ],
    )

    reopened = service.open_project(project_id)
    composed = service._compose_prompts_for_manifest(reopened, manifest)

    # Solo shot routes lead's face panel into Picture 2 (reference_face role).
    s1_prompt = composed["s001"].composed_still_prompt
    assert "Picture 2 defines Nova's close-up facial features" in s1_prompt
    # Rear-view performance shot skips dual-panel face fallback.
    assert "close-up facial features" not in composed["s002"].composed_still_prompt
    # 3-member band shot disambiguates Picture 1, Picture 2, and Picture 3.
    s3_prompt = composed["s003"].composed_still_prompt
    assert "Picture 1 defines Nova's appearance" in s3_prompt
    assert "Picture 2 defines Kai's appearance" in s3_prompt
    assert "Picture 3 defines Rina's appearance" in s3_prompt


# --- Phase 2: planning.vocals, reference.closeup_face_panel, llm.stream -------


def test_phase2_knobs_round_trip_across_studio_project_and_plan(client: TestClient) -> None:
    # Studio-level llm_stream persists and flows into new Live projects.
    studio = client.patch(
        "/api/settings",
        json={
            "llm_provider": "openai_compatible",
            "llm_model": "qwen3-vl",
            "llm_base_url": "http://127.0.0.1:8000/v1",
            "llm_stream": True,
        },
    )
    assert studio.status_code == 200, studio.text
    assert studio.json()["llm_stream"] is True

    live_proj = client.post("/api/projects", json={"title": "Stream Live", "demo_mode": False})
    assert live_proj.status_code == 201, live_proj.text
    assert live_proj.json()["llm_stream"] is True
    assert live_proj.json()["pipeline_settings"]["llm_stream"] is True

    project_id = live_proj.json()["id"]
    patched = client.patch(
        f"/api/projects/{project_id}/settings",
        json={
            "vocals": "solo",
            "closeup_face_panel": True,
            "llm_stream": False,
        },
    )
    assert patched.status_code == 200, patched.text
    ps = patched.json()["pipeline_settings"]
    assert ps["vocals"] == "solo"
    assert ps["closeup_face_panel"] is True
    assert ps["llm_stream"] is False
    assert patched.json()["llm_stream"] is False

    # Mode update also toggles llm_stream.
    mode_resp = client.patch(
        f"/api/projects/{project_id}/mode",
        json={"demo_mode": False, "llm_stream": True, "auto_optimize": False},
    )
    assert mode_resp.status_code == 200, mode_resp.text
    assert mode_resp.json()["llm_stream"] is True

    # Plan endpoint persists planning.vocals.
    planned = _create_planned_demo_project(client, title="Solo Plan Check")
    assert planned["pipeline_settings"]["vocals"] == "solo"


# --- Phase 3: ComfyUI Wiring, LLM ErrorKind, Unified Auto-Optimize ------------


def test_comfy_wiring_endpoint_demo_and_live_auth(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    demo_proj = client.post("/api/projects", json={"title": "Wiring Demo", "demo_mode": True})
    assert demo_proj.status_code == 201
    demo_id = demo_proj.json()["id"]

    wiring_demo = client.get(f"/api/projects/{demo_id}/comfy-wiring")
    assert wiring_demo.status_code == 200, wiring_demo.text
    body = wiring_demo.json()
    assert body["reachable"] is True
    assert body["ok"] is True
    assert "t2i" in body["workflows_ok"]

    # Live mode injects Studio ComfyUI auth headers via transport and reports wiring issues.
    client.patch(
        "/api/settings",
        json={
            "comfy_url": "http://127.0.0.1:8188",
            "comfy_auth_type": "bearer",
            "comfy_token": "tok-secret-123",
        },
    )
    live_proj = client.post("/api/projects", json={"title": "Wiring Live", "demo_mode": False})
    assert live_proj.status_code == 201
    live_id = live_proj.json()["id"]

    captured: dict[str, Any] = {}

    def _fake_check_comfy_wiring(
        project_dir: Path, *, comfy_transport: Any = None
    ) -> ComfyWiringReport:
        captured["project_dir"] = project_dir
        captured["transport"] = comfy_transport
        return ComfyWiringReport(
            url="http://127.0.0.1:8188",
            reachable=True,
            node_count=412,
            workflows_ok=["t2i", "still"],
            missing_exports=["lipsync"],
            issues=[("workflow 'i2v'", "Missing node LTXVSampler")],
        )

    monkeypatch.setattr(service.mvd_setup, "check_comfy_wiring", _fake_check_comfy_wiring)
    wiring_live = client.get(f"/api/projects/{live_id}/comfy-wiring")
    assert wiring_live.status_code == 200, wiring_live.text
    live_body = wiring_live.json()
    assert live_body["reachable"] is True
    assert live_body["node_count"] == 412
    assert live_body["workflows_ok"] == ["t2i", "still"]
    assert live_body["missing_exports"] == ["lipsync"]
    assert live_body["issues"] == [
        {"label": "workflow 'i2v'", "detail": "Missing node LTXVSampler"}
    ]
    assert live_body["ok"] is False
    assert isinstance(captured["transport"], service._HeaderInjectingTransport)


def test_llm_diagnostics_surface_error_kind_and_stream(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[bool, str]] = []

    def _fake_verify(cfg: Any, *, check_vision: bool = True, environ: Any = None) -> LLMCheckResult:
        seen.append((cfg.stream, cfg.model))
        return LLMCheckResult(
            json_ok=False,
            json_detail="model 'qwen3:14b' not found",
            json_error_kind="not_found",
            json_seconds=0.12,
            vision="skipped",
            vision_detail="skipped because the JSON check failed",
            vision_error_kind="",
            vision_seconds=0.0,
        )

    monkeypatch.setattr(service.mvd_api, "verify_llm_config", _fake_verify)
    resp = client.post(
        "/api/settings/test-llm",
        json={
            "provider": "ollama",
            "model": "qwen3:14b",
            "stream": True,
            "check_vision": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["json_error_kind"] == "not_found"
    assert seen == [(True, "qwen3:14b")]


def test_auto_optimize_uses_real_vram_probe_and_respects_apply(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    live_proj = client.post("/api/projects", json={"title": "Optimize Probe", "demo_mode": False})
    assert live_proj.status_code == 201
    project_id = live_proj.json()["id"]

    monkeypatch.setattr(
        service.mvd_setup,
        "probe_comfy",
        lambda url, headers=None, timeout=3.0: ComfyProbe(
            url=url,
            reachable=True,
            devices=["RTX 4090"],
            vram_total_gb=24.0,
            vram_free_gb=21.5,
        ),
    )

    preview = client.post(
        f"/api/projects/{project_id}/auto-optimize",
        json={"comfy_url": "http://127.0.0.1:8188", "llm_enabled": True, "apply": False},
    )
    assert preview.status_code == 200, preview.text
    p_body = preview.json()
    assert p_body["comfy_reachable"] is True
    assert p_body["probed_vram_total_gb"] == 24.0
    assert p_body["min_free_vram_gb"] == 6.0
    assert p_body["cache_enabled"] is True
    assert p_body["dedup_uploads"] is False
    assert p_body["applied"] is False
    assert p_body["project"] is None

    applied = client.post(
        f"/api/projects/{project_id}/auto-optimize",
        json={"comfy_url": "http://127.0.0.1:8188", "llm_enabled": True, "apply": True},
    )
    assert applied.status_code == 200, applied.text
    a_body = applied.json()
    assert a_body["applied"] is True
    assert a_body["project"]["pipeline_settings"]["min_free_vram_gb"] == 6.0
    assert a_body["project"]["pipeline_settings"]["cache_enabled"] is True


# --- Phase 4: Vocal Register Hint, Ollama Pull, Auto Face-Panel Crop ----------


def test_audio_intel_includes_vocal_register_hint_in_prompt(tmp_path: Path) -> None:
    mix_path = tmp_path / "mix.wav"
    mix_path.write_bytes(b"RIFF")
    captured_payload: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "music_style": "Dark indie baritone rock, 92 BPM",
                                    "lyrics": "[Verse 1]\nHold the line",
                                    "director_guidance": "Moody tungsten spotlight.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    settings = Settings(
        data_dir=tmp_path / "data",
        audio_intel_mode="local",
        audio_llm_base_url="http://127.0.0.1:9000/v1",
        audio_llm_model="audio-test-model",
    )
    result = analyze_audio_with_llm(
        mix_path=mix_path,
        vocals_path=None,
        whisper_lyrics="Hold the line",
        tempo_bpm=92.0,
        settings=settings,
        vocal_register_hint="low male vocal register (baritone/bass, ~140 Hz median pitch)",
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(_handler)),
        audio_encoder=lambda _: "ZmFrZQ==",
    )
    assert result is not None
    text_blocks = [
        item["text"]
        for item in captured_payload["messages"][0]["content"]
        if item.get("type") == "text"
    ]
    assert any("Measured vocal register: low male vocal register" in t for t in text_blocks)


def test_pull_ollama_model_endpoint_and_ssrf_guard(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str]] = []

    def _fake_pull(model: str, *, base_url: str = "") -> tuple[bool, str]:
        seen.append((model, base_url))
        return True, f"Pulled Ollama model '{model}'."

    monkeypatch.setattr(service.mvd_setup, "pull_ollama_model", _fake_pull)

    ok_resp = client.post(
        "/api/settings/pull-ollama-model",
        json={"model": "gemma3:12b", "base_url": "http://127.0.0.1:11434"},
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json()["ok"] is True
    assert seen == [("gemma3:12b", "http://127.0.0.1:11434")]

    # SSRF metadata IP is blocked.
    ssrf_resp = client.post(
        "/api/settings/pull-ollama-model",
        json={"model": "gemma3:12b", "base_url": "http://169.254.169.254"},
    )
    assert ssrf_resp.status_code == 400


def test_single_photo_upload_auto_crops_face_panel(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _create_planned_demo_project(client, title="Auto Face Crop")
    project_id = proj["id"]

    # Simulate a full-body/mid-shot portrait (256x384) with a face box (96..160, 48..128).
    monkeypatch.setattr(
        band_photo,
        "detect_faces_in_image",
        lambda _pil: ([(96, 48, 160, 128)], None),
    )

    resp = client.post(
        f"/api/projects/{project_id}/references/upload",
        data={"single": "true"},
        files={"file": ("singer.png", _make_png_bytes(256, 384), "image/png")},
    )
    assert resp.status_code == 200, resp.text
    manifest = resp.json()["manifest"]
    primary_char = manifest.get("character") or next(iter(manifest["characters"].values()))
    first_ref = next(iter(primary_char["references"].values()))
    face_rel = first_ref["panels"].get("face")
    assert face_rel is not None
    assert face_rel.endswith("_face.png")
    project = service.open_project(project_id, read_only=True)
    assert project.path(face_rel).is_file()

    # Already-tight face close-up (>= 65% height) should skip redundant crop.
    monkeypatch.setattr(
        band_photo,
        "detect_faces_in_image",
        lambda _pil: ([(20, 20, 236, 300)], None),
    )
    tight_crop = band_photo.crop_primary_face_panel(Image.new("RGB", (256, 384), (20, 20, 20)))
    assert tight_crop is None
