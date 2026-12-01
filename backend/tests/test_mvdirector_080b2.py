# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for mvdirector 0.8.0b2 features in SongFilm Studio."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.errors import LLMQuotaError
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
from PIL import Image

from songfilm_api import assistant as assistant_mod
from songfilm_api import service


def _make_png_bytes(width: int = 128, height: int = 128) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (32, 64, 96)).save(buf, format="PNG")
    return buf.getvalue()


def _create_live_like_project(client: TestClient, title: str = "v0.8.0b2 Test") -> dict[str, Any]:
    created = client.post("/api/projects", json={"title": title, "demo_mode": False})
    assert created.status_code == 201, created.text
    return created.json()


def _write_minimal_api_graph(path: Path, node_ids: list[str], out_node: str = "50") -> None:
    graph: dict[str, Any] = {}
    for nid in node_ids:
        graph[nid] = {
            "class_type": "DummyNode",
            "inputs": {
                "text": "",
                "image": "",
                "audio": "",
                "video": "",
                "seed": 1,
                "width": 512,
                "height": 512,
                "length": 25,
                "duration": 2.0,
                "frame_rate": 24,
                "fps": 24,
            },
        }
    graph[out_node] = {"class_type": "SaveVideo", "inputs": {"fps": 24}}
    path.write_text(json.dumps(graph), encoding="utf-8")


def test_reference_notation_and_workflow_selectors(client: TestClient) -> None:
    proj = _create_live_like_project(client, "Notation & Workflows")
    pid = proj["id"]

    # Default reference_notation is prose; v0.8.0b2 starter templates appear in available_workflows
    assert proj["pipeline_settings"]["reference_notation"] == "prose"
    avail = proj["workflow_capabilities"]["available_workflows"]
    assert "r2v_audiolock_lipsync.bindings.json" in avail
    assert "latent_refine_upscale.bindings.json" in avail
    assert all(not name.startswith("demo_") for name in avail)

    # Update reference_notation to tags and select R2V + Latent-Refine upscale workflows
    updated = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "reference_notation": "tags",
            "lipsync_workflow": "r2v_audiolock_lipsync.bindings.json",
            "upscale_workflow": "latent_refine_upscale.bindings.json",
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["pipeline_settings"]["reference_notation"] == "tags"
    assert body["pipeline_settings"]["lipsync_workflow"] == "r2v_audiolock_lipsync.bindings.json"
    assert body["pipeline_settings"]["upscale_workflow"] == "latent_refine_upscale.bindings.json"
    caps = body["workflow_capabilities"]
    assert caps["r2v_lipsync"] is True
    assert caps["upscale_configured"] is True
    assert caps["upscale_latent_refine"] is True
    # Exported .api.json does not exist yet
    assert caps["upscale_ready"] is False

    # Clearing upscale_workflow disables upscale cleanly
    cleared = client.patch(
        f"/api/projects/{pid}/settings",
        json={"upscale_workflow": ""},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["pipeline_settings"]["upscale_workflow"] is None
    assert cleared.json()["workflow_capabilities"]["upscale_configured"] is False

    # Invalid reference_notation rejected
    bad_notation = client.patch(
        f"/api/projects/{pid}/settings",
        json={"reference_notation": "xml"},
    )
    assert bad_notation.status_code == 422


def test_workflow_selector_security_boundaries(client: TestClient, tmp_path: Path) -> None:
    proj = _create_live_like_project(client, "Workflow Security")
    pid = proj["id"]
    wf_dir = service._project_root(pid) / "workflows"

    # Path traversal, demo_* override, non-bindings extension, missing file, empty lipsync
    for bad_val in (
        "../project.yaml",
        "/etc/passwd",
        "demo_t2i.bindings.json",
        "evil.api.json",
        "nonexistent.bindings.json",
        "",
    ):
        resp = client.patch(f"/api/projects/{pid}/settings", json={"lipsync_workflow": bad_val})
        assert resp.status_code == 400, f"Expected 400 for {bad_val!r}, got {resp.status_code}"

    # Also verify demo_lipsync.bindings.json is rejected on upscale_workflow
    demo_upscale = client.patch(
        f"/api/projects/{pid}/settings", json={"upscale_workflow": "demo_lipsync.bindings.json"}
    )
    assert demo_upscale.status_code == 400

    # Symlinked bindings file inside workflows/ is rejected
    outside = tmp_path / "outside.bindings.json"
    outside.write_text("{}", encoding="utf-8")
    symlink_wf = wf_dir / "sym_lipsync.bindings.json"
    symlink_wf.symlink_to(outside)
    sym_resp = client.patch(
        f"/api/projects/{pid}/settings",
        json={"lipsync_workflow": "sym_lipsync.bindings.json"},
    )
    assert sym_resp.status_code == 400
    assert (
        "sym_lipsync.bindings.json"
        not in client.get(f"/api/projects/{pid}").json()["workflow_capabilities"][
            "available_workflows"
        ]
    )


def test_r2v_motion_prompt_preview_and_distinct_target_check(client: TestClient) -> None:
    proj_data = _create_live_like_project(client, "R2V Motion Preview")
    pid = proj_data["id"]
    root = service._project_root(pid)
    wf_dir = root / "workflows"

    # Export a dummy r2v_audiolock_lipsync.api.json matching starter bindings node IDs
    _write_minimal_api_graph(
        wf_dir / "r2v_audiolock_lipsync.api.json",
        ["6", "7", "20", "21", "22", "23", "24", "30", "40", "41", "50"],
    )

    # Switch project to tags + R2V lipsync workflow
    res = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "reference_notation": "tags",
            "lipsync_workflow": "r2v_audiolock_lipsync.bindings.json",
        },
    )
    assert res.status_code == 200, res.text

    # Write real character front/face panels + set plate and build a manifest with 1 lipsync shot
    ref_dir = root / "assets" / "reference" / "lead_base"
    ref_dir.mkdir(parents=True, exist_ok=True)
    front_file = ref_dir / "front.png"
    face_file = ref_dir / "face.png"
    front_file.write_bytes(_make_png_bytes())
    face_file.write_bytes(_make_png_bytes())
    plate_file = root / "assets" / "plates" / "neon_alley.png"
    plate_file.parent.mkdir(parents=True, exist_ok=True)
    plate_file.write_bytes(_make_png_bytes())

    project = service.open_project(pid)
    manifest = Manifest(
        title="R2V Motion Preview",
        fps=24,
        duration=4.0,
        character=Character(
            name="Aria",
            appearance="Short dark hair, silver hoop earring",
            wardrobe=[WardrobeState(id="base", description="black trench coat")],
            references={
                "base": ReferenceSet(
                    sheet="assets/reference/lead_base/front.png",
                    panels={
                        "front": "assets/reference/lead_base/front.png",
                        "face": "assets/reference/lead_base/face.png",
                    },
                )
            },
        ),
        visual_bible=VisualBible(
            concept="Rainy city verse",
            style="35mm film",
            palette="cyan and amber",
            lighting="neon rim light",
            settings=[
                SetDesign(
                    name="Neon Alley",
                    sections=["Verse 1"],
                    description="wet cobblestone alley with glowing shop signs",
                    movement="slow push-in",
                    plate="assets/plates/neon_alley.png",
                )
            ],
        ),
        shots=[
            Shot(
                id="s001",
                index=0,
                start=0.0,
                end=4.0,
                num_frames=96,
                type=ShotType.LIPSYNC,
                section="Verse 1",
                framing=Framing.MEDIUM_CLOSE,
                setting="Neon Alley",
                wardrobe="base",
                still_prompt="Aria singing under neon rain",
                motion_prompt="Slow dolly push-in as she sings",
                audio_slice=AudioSlice(
                    path="assets/audio_slices/s001.wav", start=0.0, end=4.0, head_handle=0.0
                ),
            )
        ],
    )
    composed = service._compose_prompts_for_manifest(project, manifest)
    motion_prompt = composed["s001"].composed_motion_prompt
    assert "Animate starting from @image1." in motion_prompt
    assert "@image2 shows" in motion_prompt
    assert "@image3 shows" in motion_prompt
    assert "@image4 shows" in motion_prompt

    # Switch to prose notation and verify prose reference notes appear
    res_prose = client.patch(f"/api/projects/{pid}/settings", json={"reference_notation": "prose"})
    assert res_prose.status_code == 200
    project_prose = service.open_project(pid)
    composed_prose = service._compose_prompts_for_manifest(project_prose, manifest)
    assert (
        "The first attached reference image shows" in composed_prose["s001"].composed_motion_prompt
    )

    # Verify a non-R2V workflow where reference_image shares node+field with image is NOT R2V
    non_r2v_bindings = {
        "workflow": "r2v_audiolock_lipsync.api.json",
        "inputs": {
            "positive_prompt": [{"node": "6", "field": "text"}],
            "image": [{"node": "20", "field": "image"}],
            "reference_image": [{"node": "20", "field": "image"}],
            "audio": [{"node": "24", "field": "audio"}],
            "seed": [{"node": "30", "field": "seed"}],
        },
        "required": ["positive_prompt", "image", "audio", "seed"],
        "output": {"node": "50", "extensions": [".mp4"]},
    }
    (wf_dir / "shared_target.bindings.json").write_text(
        json.dumps(non_r2v_bindings), encoding="utf-8"
    )
    sw = client.patch(
        f"/api/projects/{pid}/settings",
        json={"lipsync_workflow": "shared_target.bindings.json"},
    )
    assert sw.status_code == 200
    assert sw.json()["workflow_capabilities"]["r2v_lipsync"] is False


def test_final_render_requires_exported_upscale_api_json(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = client.post("/api/projects", json={"title": "Upscale Mode Check", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan").status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/videos/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200

    # Switch to Live GPU before configuring custom upscale workflow
    sw_live = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False, "auto_optimize": False},
    )
    assert sw_live.status_code == 200, sw_live.text

    # Configure latent_refine_upscale.bindings.json WITHOUT exporting its .api.json
    upd = client.patch(
        f"/api/projects/{pid}/settings",
        json={"upscale_workflow": "latent_refine_upscale.bindings.json"},
    )
    assert upd.status_code == 200
    assert upd.json()["workflow_capabilities"]["upscale_configured"] is True
    assert upd.json()["workflow_capabilities"]["upscale_ready"] is False

    # Prevent background thread from running during mode assertion
    started_jobs: list[str] = []

    class _NoopThread:
        def __init__(self, target: Any, args: tuple[Any, ...] = (), **_kwargs: Any) -> None:
            started_jobs.append(str(args))

        def start(self) -> None:
            pass

    monkeypatch.setattr(service.threading, "Thread", _NoopThread)

    # Without exported .api.json, start_final_render must safely pick "regenerate"
    r1 = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert r1.status_code == 202, r1.text
    assert r1.json()["final_render"]["mode"] == "regenerate"

    # Mark previous render completed and export latent_refine_upscale.api.json
    completed_job = r1.json()["final_render"]
    completed_job["status"] = "completed"
    service._save_final_render_job(pid, service.FinalRenderJob.model_validate(completed_job))
    wf_dir = service._project_root(pid) / "workflows"
    _write_minimal_api_graph(
        wf_dir / "latent_refine_upscale.api.json", ["10", "12", "13", "20", "30", "50"]
    )
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["workflow_capabilities"]["upscale_ready"] is True
    assert detail["workflow_capabilities"]["upscale_latent_refine"] is True

    r2 = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "1080p"})
    assert r2.status_code == 202, r2.text
    assert r2.json()["final_render"]["mode"] == "upscale"


def test_llm_quota_error_returns_http_402_and_redacts_paths(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = client.post("/api/projects", json={"title": "Quota 402 Test", "demo_mode": True})
    pid = created.json()["id"]

    def _raise_quota(*_args: Any, **_kwargs: Any) -> Any:
        data_dir = service.get_settings().data_dir
        raise LLMQuotaError(f"Insufficient credits while reading {data_dir}/secret.yaml")

    monkeypatch.setattr(service, "run_brief_draft", _raise_quota)
    resp = client.post(f"/api/projects/{pid}/brief", json={"idea": "Neon synthwave night"})
    assert resp.status_code == 402, resp.text
    assert "<data>" in resp.json()["detail"]
    assert str(service.get_settings().data_dir) not in resp.json()["detail"]


def test_codirector_surfaces_llm_quota_exhaustion_clearly(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = client.post("/api/projects", json={"title": "Quota Chat Test", "demo_mode": True})
    pid = created.json()["id"]
    # Mark project as non-demo with LLM enabled so handle_chat invokes build_llm
    service._save_project_meta(pid, demo_mode=False)
    proj = service.open_project(pid)
    proj.config.llm.enabled = True
    service._write_project_config(proj.root, proj.config)

    class _QuotaClient:
        def complete_json(self, **_kwargs: Any) -> Any:
            raise LLMQuotaError("Your credit balance is too low")

    monkeypatch.setattr(assistant_mod, "build_llm", lambda _cfg: _QuotaClient())

    resp = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Suggest a moody neon visual direction for this verse"},
    )
    assert resp.status_code == 200, resp.text
    content = resp.json()["message"]["content"]
    assert "LLM quota/billing exhausted" in content


def test_shot_review_rejects_nul_byte_in_note(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Review Note NUL", "demo_mode": True})
    pid = created.json()["id"]
    resp = client.post(
        f"/api/projects/{pid}/stills/s001/review",
        json={"decision": "reject", "note": "bad\x00note"},
    )
    assert resp.status_code == 422


def test_demo_mode_blocks_custom_workflow_override(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Demo Guard", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    resp = client.patch(
        f"/api/projects/{pid}/settings",
        json={"lipsync_workflow": "r2v_audiolock_lipsync.bindings.json"},
    )
    assert resp.status_code == 400
    assert "Live GPU" in resp.json()["detail"]


def test_symlinked_workflows_dir_rejected(client: TestClient, tmp_path: Path) -> None:
    proj = _create_live_like_project(client, "Symlinked Wf Dir")
    pid = proj["id"]
    wf_dir = service._project_root(pid) / "workflows"
    outside_dir = tmp_path / "outside_wf"
    outside_dir.mkdir()
    (outside_dir / "escape.bindings.json").write_text("{}", encoding="utf-8")
    for child in list(wf_dir.iterdir()):
        child.unlink()
    wf_dir.rmdir()
    wf_dir.symlink_to(outside_dir)

    resp = client.patch(
        f"/api/projects/{pid}/settings",
        json={"lipsync_workflow": "escape.bindings.json"},
    )
    assert resp.status_code == 400


def test_comfy_wiring_redacts_server_data_paths(client: TestClient) -> None:
    proj = _create_live_like_project(client, "Wiring Path Redact")
    pid = proj["id"]
    # Delete a bindings file so check_comfy_wiring reports an issue containing its path
    missing_bindings = service._project_root(pid) / "workflows" / "qwen_t2i.bindings.json"
    if missing_bindings.exists():
        missing_bindings.unlink()
    resp = client.get(f"/api/projects/{pid}/comfy-wiring")
    assert resp.status_code == 200, resp.text
    assert str(service.get_settings().data_dir) not in resp.text
    issues = resp.json()["issues"]
    assert any("<data>" in item["detail"] for item in issues)


def test_ensure_isolated_vocals_separates_mix_copy_for_live_lipsync(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvdirector.models import VideoStyle

    proj = _create_live_like_project(client, "Auto Demucs Isolation")
    pid = proj["id"]
    root = service._project_root(pid)
    inputs_dir = root / "inputs"
    mix_path = inputs_dir / "mix.wav"
    vocals_path = inputs_dir / "vocals.wav"
    marker = inputs_dir / ".vocals_from_mix"
    mix_path.write_bytes(b"MIX_AUDIO")
    vocals_path.write_bytes(b"MIX_AUDIO")
    marker.write_text("1\n", encoding="utf-8")

    calls: list[tuple[Path, Path]] = []

    class _FakeDemucs:
        def __init__(self, model: str = "htdemucs", device: str = "auto") -> None:
            self.model = model
            self.device = device

        def separate(self, mix: Path, vocals_out: Path, **_kwargs: Any) -> Any:
            calls.append((mix, vocals_out))
            vocals_out.write_bytes(b"ISOLATED_VOCALS")
            return None

    monkeypatch.setattr(service.importlib_util, "find_spec", lambda name: object())
    monkeypatch.setattr(service.mvd_stems, "DemucsSeparator", _FakeDemucs)

    project = service.open_project(pid)
    # Skipped in demo mode and for non-lipsync styles
    assert (
        service._ensure_isolated_vocals_for_lipsync(
            project, demo_mode=True, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is False
    )
    assert (
        service._ensure_isolated_vocals_for_lipsync(
            project, demo_mode=False, effective_style=VideoStyle.VISUAL, project_id=pid
        )
        is False
    )
    assert calls == []
    assert marker.is_file()

    # Runs for live LIPSYNC, writes isolated vocals, and clears .vocals_from_mix
    assert (
        service._ensure_isolated_vocals_for_lipsync(
            project, demo_mode=False, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is True
    )
    assert len(calls) == 1
    assert vocals_path.read_bytes() == b"ISOLATED_VOCALS"
    assert not marker.exists()

    # Subsequent call is a no-op because .vocals_from_mix was cleared
    assert (
        service._ensure_isolated_vocals_for_lipsync(
            project, demo_mode=False, effective_style=VideoStyle.LIPSYNC, project_id=pid
        )
        is False
    )
    assert len(calls) == 1
