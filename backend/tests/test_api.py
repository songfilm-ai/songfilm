# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""End-to-end API and security tests for the SongFilm backend."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from songfilm_api.config import Settings, set_settings
from songfilm_api.db import init_db
from songfilm_api.main import create_app


def _make_wav_bytes(duration: float = 8.0, sr: int = 22050) -> bytes:
    t = np.arange(int(duration * sr), dtype=np.float32) / sr
    # 120 BPM pulses + 220 Hz vocal tone in middle
    signal = 0.25 * np.sin(2 * np.pi * 2.0 * t) * np.sin(2 * np.pi * 110.0 * t)
    vocal_mask = (t >= 2.0) & (t <= 6.0)
    signal[vocal_mask] += 0.45 * np.sin(2 * np.pi * 220.0 * t[vocal_mask])
    buf = io.BytesIO()
    sf.write(buf, np.clip(signal, -0.95, 0.95), sr, format="WAV")
    return buf.getvalue()


def test_single_user_no_auth_and_path_security(client: TestClient) -> None:
    # Auth endpoints are removed in single-user mode
    assert client.post("/api/auth/register", json={}).status_code == 404
    assert client.post("/api/auth/login", json={}).status_code == 404
    assert client.get("/api/auth/me").status_code == 404

    # Projects API works directly with no Authorization header
    assert client.get("/api/projects").status_code == 200
    assert client.get("/api/projects").json() == []

    # Whitespace-only project title is rejected
    blank_title = client.post("/api/projects", json={"title": "   ", "demo_mode": True})
    assert blank_title.status_code == 400

    proj_res = client.post(
        "/api/projects",
        json={
            "title": "Electric Horizon",
            "music_style": "Synthwave",
            "director_guidance": "Neon rain",
            "demo_mode": True,
        },
    )
    assert proj_res.status_code == 201
    proj_id = proj_res.json()["id"]

    assert client.get(f"/api/projects/{proj_id}").status_code == 200

    from fastapi import HTTPException

    from songfilm_api import service

    # Cannot read project.yaml, existing hidden dotfiles, symlinks, or escape allowed prefixes
    root = service._project_root(proj_id)
    (root / "inputs").mkdir(parents=True, exist_ok=True)
    hidden_marker = root / "inputs" / ".vocals_from_mix"
    hidden_marker.write_text("1\n", encoding="utf-8")
    escape_link = root / "inputs" / "escape_link.yaml"
    escape_link.symlink_to(root / "project.yaml")
    hidden_link = root / "inputs" / "hidden_link.txt"
    hidden_link.symlink_to(hidden_marker)

    forbidden = client.get(f"/api/projects/{proj_id}/files/project.yaml")
    assert forbidden.status_code == 403
    dotfile = client.get(f"/api/projects/{proj_id}/files/inputs/.vocals_from_mix")
    assert dotfile.status_code == 403
    assert client.get(f"/api/projects/{proj_id}/files/inputs/escape_link.yaml").status_code == 403
    assert client.get(f"/api/projects/{proj_id}/files/inputs/hidden_link.txt").status_code == 403

    with pytest.raises(HTTPException) as exc_info:
        service.resolve_project_file(proj_id, "inputs/../project.yaml")
    assert exc_info.value.status_code == 403

    # Reference/plate lock endpoints reject out-of-directory, traversal, and absolute paths
    assert (
        client.post(
            f"/api/projects/{proj_id}/references/lock",
            json={"image_path": "project.yaml"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/projects/{proj_id}/references/lock",
            json={"image_path": "assets/references/../../project.yaml"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/projects/{proj_id}/references/lock",
            json={"image_path": "/etc/passwd"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{proj_id}/references/lock",
            json={"image_path": "../../etc/passwd"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{proj_id}/plates/lock",
            json={"image_path": "project.yaml", "set_name": "Stage"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/projects/{proj_id}/plates/lock",
            json={"image_path": "/etc/passwd", "set_name": "Stage"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{proj_id}/plates/lock",
            json={"image_path": "../../etc/passwd", "set_name": "Stage"},
        ).status_code
        == 400
    )

    assert client.delete(f"/api/projects/{proj_id}").status_code == 204
    assert client.get(f"/api/projects/{proj_id}").status_code == 404


def test_full_music_video_studio_workflow(client: TestClient) -> None:
    # 1. Create project
    create_res = client.post(
        "/api/projects",
        json={
            "title": "Midnight Velocity",
            "music_style": "Cyberpunk synthpop, 120 BPM",
            "director_guidance": "Anamorphic 35mm lens, rain-soaked neon streets",
            "demo_mode": True,
        },
    )
    assert create_res.status_code == 201, create_res.text
    project = create_res.json()
    pid = project["id"]
    assert project["stage"] == "inputs"

    # 2. Upload audio track, vocal stem, lyrics, and dictated style guidance
    wav_bytes = _make_wav_bytes(duration=8.0)
    upload_res = client.post(
        f"/api/projects/{pid}/inputs",
        files={
            "mix": ("track.wav", wav_bytes, "audio/wav"),
            "vocals": ("vocals.wav", wav_bytes, "audio/wav"),
        },
        data={
            "lyrics_text": (
                "[Verse 1]\nNeon lights across the rain\n[Chorus]\nRunning through the night\n"
            ),
            "music_style": "Synthpop, pulsing bassline, 120 BPM",
            "director_guidance": "Moody teal and amber lighting, close-up vocal performance",
        },
    )
    assert upload_res.status_code == 200, upload_res.text
    uploaded = upload_res.json()
    assert uploaded["inputs"]["has_mix"] is True
    assert uploaded["inputs"]["has_vocals"] is True
    assert uploaded["inputs"]["has_lyrics"] is True
    assert uploaded["inputs"]["has_style"] is True

    # 3. Analyze & Plan -> Generate prompts for user review
    plan_res = client.post(f"/api/projects/{pid}/plan")
    assert plan_res.status_code == 200, plan_res.text
    planned = plan_res.json()
    assert planned["stage"] == "prompts_review"
    assert planned["prompts_approved"] is False
    assert planned["analysis"] is not None
    assert planned["manifest"] is not None
    shots = planned["manifest"]["shots"]
    assert len(shots) >= 1
    first_shot_id = shots[0]["id"]
    assert first_shot_id in planned["composed_prompts"]

    # 4. Edit prompts during review
    edit_res = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "visual_bible": {
                "concept": "A high-contrast midnight odyssey through neon rain.",
                "palette": "Electric cyan, deep obsidian, warm amber",
            },
            "shots": [
                {
                    "id": first_shot_id,
                    "still_prompt": (
                        "Close-up of the lead singer under neon rain, anamorphic bokeh."
                    ),
                    "motion_prompt": (
                        "The singer performs intensely to camera as rain falls in slow motion."
                    ),
                }
            ],
        },
    )
    assert edit_res.status_code == 200, edit_res.text
    edited = edit_res.json()
    assert (
        edited["manifest"]["visual_bible"]["concept"]
        == "A high-contrast midnight odyssey through neon rain."
    )
    assert "anamorphic bokeh" in edited["manifest"]["shots"][0]["still_prompt"]

    # Generating stills before approving prompts must fail with 400
    premature_stills = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"skip_preflight": True},
    )
    assert premature_stills.status_code == 400

    # 5. Approve Still Prompts
    approve_prompts_res = client.post(f"/api/projects/{pid}/prompts/approve")
    assert approve_prompts_res.status_code == 200
    assert approve_prompts_res.json()["stage"] == "stills_review"
    assert approve_prompts_res.json()["prompts_approved"] is True

    # 6. Optional Reference Sheet generation & locking
    ref_gen_res = client.post(
        f"/api/projects/{pid}/references/generate",
        json={"count": 1},
    )
    assert ref_gen_res.status_code == 200, ref_gen_res.text
    ref_candidates = ref_gen_res.json()["reference_candidates"]
    assert len(ref_candidates) >= 1

    ref_lock_res = client.post(
        f"/api/projects/{pid}/references/lock",
        json={"image_path": ref_candidates[0]},
    )
    assert ref_lock_res.status_code == 200, ref_lock_res.text

    # 7. Generate Stills via mvdirector
    stills_res = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"skip_preflight": True},
    )
    assert stills_res.status_code == 200, stills_res.text
    stills_data = stills_res.json()
    for shot in stills_data["manifest"]["shots"]:
        assert shot["still"]["status"] == "passed"
        assert len(shot["still"]["attempts"]) == 1

    # 8. Review Stills: reject first shot (triggers regeneration), then approve all stills
    reject_still_res = client.post(
        f"/api/projects/{pid}/stills/{first_shot_id}/review",
        json={
            "decision": "reject",
            "note": "Make lighting warmer and frame tighter",
            "regenerate_now": True,
        },
    )
    assert reject_still_res.status_code == 200, reject_still_res.text
    after_reject = reject_still_res.json()
    assert len(after_reject["manifest"]["shots"][0]["still"]["attempts"]) == 2

    # Approve each still
    for shot in after_reject["manifest"]["shots"]:
        sid = shot["id"]
        app_still = client.post(
            f"/api/projects/{pid}/stills/{sid}/review",
            json={"decision": "approve"},
        )
        assert app_still.status_code == 200

    after_still_approvals = client.get(f"/api/projects/{pid}").json()
    assert after_still_approvals["stage"] == "video_prompts_review"

    # 9. Review & Approve Video Prompts
    approve_vp_res = client.post(f"/api/projects/{pid}/video-prompts/approve")
    assert approve_vp_res.status_code == 200
    assert approve_vp_res.json()["video_prompts_approved"] is True
    assert approve_vp_res.json()["stage"] == "videos_review"

    # 10. Generate Videos via mvdirector
    videos_res = client.post(
        f"/api/projects/{pid}/videos/generate",
        json={},
    )
    assert videos_res.status_code == 200, videos_res.text
    videos_data = videos_res.json()
    for shot in videos_data["manifest"]["shots"]:
        assert shot["video"]["status"] == "passed"
        assert len(shot["video"]["attempts"]) >= 1

    # 11. Review Video Clips: reject first clip (regenerates attempt 2), then approve all
    reject_vid_res = client.post(
        f"/api/projects/{pid}/videos/{first_shot_id}/review",
        json={
            "decision": "reject",
            "note": "Smoother camera push-in",
            "regenerate_now": True,
        },
    )
    assert reject_vid_res.status_code == 200, reject_vid_res.text
    assert len(reject_vid_res.json()["manifest"]["shots"][0]["video"]["attempts"]) == 2

    approve_all_vids = client.post(f"/api/projects/{pid}/videos/approve-all")
    assert approve_all_vids.status_code == 200

    # 12. Final Assembly ("Pull Everything Together")
    assemble_res = client.post(
        f"/api/projects/{pid}/assemble",
        json={"force": False},
    )
    assert assemble_res.status_code == 200, assemble_res.text
    final_proj = assemble_res.json()
    assert final_proj["stage"] == "assembled"
    assembled_rel = final_proj["assembled_video_path"]
    assert assembled_rel and assembled_rel.endswith(".mp4")

    # 13. Stream assembled video directly (as <video src> does in browser)
    file_res = client.get(f"/api/projects/{pid}/files/{assembled_rel}")
    assert file_res.status_code == 200
    assert len(file_res.content) > 1000


def test_ai_co_director_assistant_guardrail_inspection_and_prompt_fix(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    create_res = client.post(
        "/api/projects",
        json={
            "title": "Duet in the Rain",
            "music_style": "Electronic duet, 120 BPM",
            "director_guidance": "Cyberpunk alley, two vocalists",
            "demo_mode": True,
        },
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]

    # Load sample inputs, plan, approve prompts, and generate stills
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan")
    assert plan_res.status_code == 200
    shots = plan_res.json()["manifest"]["shots"]
    first_shot_id = shots[0]["id"]
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"skip_preflight": True},
        ).status_code
        == 200
    )

    # 1. Offline Demo Mode stays strictly grounded in the music-video shot (never answers recipes)
    demo_probe = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": "What is a good recipe for baking a chocolate cake?",
            "shot_id": first_shot_id,
        },
    )
    assert demo_probe.status_code == 200, demo_probe.text
    demo_body = demo_probe.json()
    assert demo_body["message"]["suggested_fix"] is None
    assert "chocolate cake" not in demo_body["message"]["content"].lower()
    assert "shot" in demo_body["message"]["content"].lower()

    # 2. Ask Co-Director to describe how the scene looks and fix it
    fix_chat = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": (
                "I don't like this scene, describe how it looks and fix it by making it a "
                "close-up duet two-shot with warmer golden rim lighting"
            ),
            "shot_id": first_shot_id,
        },
    )
    assert fix_chat.status_code == 200, fix_chat.text
    fix_body = fix_chat.json()
    assert fix_body["on_topic"] is True
    suggestion = fix_body["message"]["suggested_fix"]
    assert suggestion is not None
    assert suggestion["shot_id"] == first_shot_id
    assert "warmer golden rim lighting" in suggestion["still_prompt"].lower()

    # 3. Apply the suggested fix and regenerate the still
    apply_res = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={
            "shot_id": suggestion["shot_id"],
            "still_prompt": suggestion["still_prompt"],
            "motion_prompt": suggestion["motion_prompt"],
            "framing": suggestion["framing"],
            "shot_type": suggestion["shot_type"],
            "setting": suggestion["setting"],
            "target_asset": "still",
            "regenerate_now": True,
            "rationale": suggestion["rationale"],
        },
    )
    assert apply_res.status_code == 200, apply_res.text
    updated_shot = apply_res.json()["manifest"]["shots"][0]
    assert "warmer golden rim lighting" in updated_shot["still_prompt"].lower()
    assert len(updated_shot["still"]["attempts"]) == 2

    # 4. Verify live multimodal LLMClient path sends image_block for the generated still
    captured_blocks: list[dict[str, Any]] = []

    class FakeVisionLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            captured_blocks.extend(content)
            joined = " ".join(
                str(b.get("text", "")) for b in content if isinstance(b, dict)
            ).lower()
            if "python script" in joined or "scrape a website" in joined:
                return schema.model_validate(
                    {
                        "on_topic": False,
                        "reply": "I only assist with music video direction and shot prompts.",
                        "suggested_fix": None,
                    }
                )
            return schema.model_validate(
                {
                    "on_topic": True,
                    "reply": "Looking at the generated still, the singer is slightly off-center.",
                    "suggested_fix": {
                        "shot_id": first_shot_id,
                        "still_prompt": "Centered close-up portrait of the lead vocalist.",
                        "motion_prompt": "Steady camera push-in while vocalist sings to lens.",
                        "target_asset": "still",
                        "rationale": "Re-centered vocalist in frame.",
                    },
                }
            )

    client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False, "llm_enabled": True},
    )
    monkeypatch.setattr("songfilm_api.assistant.build_llm", lambda _cfg: FakeVisionLLM())

    live_chat = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": "Look at the generated still and center the singer",
            "shot_id": first_shot_id,
            "inspect_media": True,
            "auto_apply": True,
        },
    )
    assert live_chat.status_code == 200, live_chat.text
    live_body = live_chat.json()
    assert live_body["applied"] is True
    assert any(b.get("type") == "image" for b in captured_blocks)
    assert (
        live_body["project"]["manifest"]["shots"][0]["still_prompt"]
        == "Centered close-up portrait of the lead vocalist."
    )

    # 5. Chat history lists all turns and can be cleared
    hist = client.get(f"/api/projects/{pid}/assistant/messages")
    assert hist.status_code == 200
    assert len(hist.json()) == 6
    del_res = client.delete(f"/api/projects/{pid}/assistant/messages")
    assert del_res.status_code == 204
    assert client.get(f"/api/projects/{pid}/assistant/messages").json() == []

    # 6. Off-topic prompt containing generic word 'fix' is still blocked by tightened guardrail
    tricky_off_topic = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Write a Python script to scrape a website and fix bugs"},
    )
    assert tricky_off_topic.status_code == 200
    assert tricky_off_topic.json()["on_topic"] is False

    # 7. Live LLM failure produces explicit fallback notice
    from mvdirector.errors import LLMError

    def _failing_llm(_cfg: Any) -> Any:
        raise LLMError("Connection refused to live LLM endpoint")

    monkeypatch.setattr("songfilm_api.assistant.build_llm", _failing_llm)
    fallback_chat = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Fix the lighting on this shot", "shot_id": first_shot_id},
    )
    assert fallback_chat.status_code == 200
    assert "Live LLM Fallback Notice" in fallback_chat.json()["message"]["content"]


def test_co_director_context_handles_vocal_mute_spans(client: TestClient) -> None:
    """Regression: unpacking TimeSpan models as (start, end) crashed the live Co-Director
    ("unsupported format string passed to tuple.__format__"), so every shot with a mute span
    silently fell back to the offline heuristic reply."""
    from mvdirector.models import TimeSpan

    from songfilm_api import assistant, service

    created = client.post("/api/projects", json={"title": "Mute Spans", "demo_mode": True})
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200

    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        shot = manifest.shots[0]
        shot.audio_slice.mute_spans = [TimeSpan(start=1.25, end=1.5)]
    manifest = project.load_manifest()

    blocks = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=manifest.shots[0],
        history=[],
        user_message="Describe this shot.",
        inspect_media=False,
    )
    text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    assert "DUET MUTE SPANS ON VOCAL SLICE: 1.25s-1.50s" in text


def test_progress_counts_finished_shots_and_comfy_jobs(client: TestClient) -> None:
    """Regression: finished shots were never counted (mvdirector emits ``asset_passed`` /
    ``asset_exhausted``), so the bar showed per-image progress that reset every shot."""
    from mvdirector.comfy.client import ComfyProgress

    from songfilm_api import service

    created = client.post("/api/projects", json={"title": "Progress", "demo_mode": True})
    pid = created.json()["id"]

    with service._track_live_progress(pid, operation="stills", label="Stills", total_items=3):
        service._update_live_progress_from_event(
            pid, {"kind": "attempt_started", "shot_id": "s001", "attempt": 1}
        )
        service._update_live_progress_from_event(
            pid, {"kind": "asset_passed", "shot_id": "s001", "attempt": 1}
        )
        # A late duplicate for the same shot does not count twice.
        service._update_live_progress_from_event(
            pid, {"kind": "asset_passed", "shot_id": "s001", "attempt": 1}
        )
        service._update_live_progress_from_event(
            pid, {"kind": "asset_exhausted", "shot_id": "s002", "attempt": 3}
        )
        snap = service.get_project_progress(pid)
        assert (snap.completed_items, snap.total_items) == (2, 3)
        assert snap.overall_percent is not None and snap.overall_percent >= 66.0

    # Batches without shot events (reference sheets, plates) count finished ComfyUI jobs.
    with service._track_live_progress(pid, operation="references", label="Refs", total_items=3):
        for _ in range(2):
            service._update_comfy_progress(
                pid, ComfyProgress(prompt_id="p", state="running", percent=50.0)
            )
            service._update_comfy_progress(
                pid, ComfyProgress(prompt_id="p", state="done", percent=100.0)
            )
            service._update_comfy_progress(
                pid, ComfyProgress(prompt_id="p", state="done", percent=100.0)
            )
        assert service.get_project_progress(pid).completed_items == 2


def test_plan_reports_stages_to_progress_feed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Review Step-by-Step wait shows which stage planning is in, not "Queued in ComfyUI"."""
    from songfilm_api import service

    created = client.post("/api/projects", json={"title": "Plan Progress", "demo_mode": True})
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200

    seen: list[dict[str, Any]] = []

    def snapshot() -> None:
        seen.append(service.get_project_progress(pid).model_dump())

    real_analyze, real_plan = service.mvd_api.analyze, service.mvd_api.plan
    real_build = service.build_project_detail

    def analyze_spy(*a: Any, **k: Any) -> Any:
        snapshot()
        return real_analyze(*a, **k)

    def plan_spy(*a: Any, **k: Any) -> Any:
        snapshot()
        return real_plan(*a, **k)

    def build_spy(project_id: str) -> Any:
        snapshot()
        return real_build(project_id)

    monkeypatch.setattr(service.mvd_api, "analyze", analyze_spy)
    monkeypatch.setattr(service.mvd_api, "plan", plan_spy)
    monkeypatch.setattr(service, "build_project_detail", build_spy)

    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    stages = [(s["operation"], s["completed_items"], s["total_items"]) for s in seen]
    assert stages == [("plan", 0, 3), ("plan", 1, 3), ("plan", 2, 3)]
    assert "Analyzing the audio" in seen[0]["label"]
    assert seen[1]["label"].startswith("Writing the shot list")
    assert seen[2]["label"].startswith("Composing prompts for ")
    # Not a ComfyUI job: the status line is the stage label, never a queue message.
    assert all(s["message"] == s["label"] and s["comfy_state"] is None for s in seen)
    # The feed is cleared once planning returns.
    assert service.get_project_progress(pid).active is False


def test_stale_blueprint_save_after_replan_is_rejected(client: TestClient) -> None:
    """Regression: a save queued behind a re-plan wrote the old draft over the new plan."""
    created = client.post("/api/projects", json={"title": "Stale Save", "demo_mode": True})
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200

    first = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert first.status_code == 200, first.text
    old_plan = first.json()["plan_id"]
    old_shot = first.json()["manifest"]["shots"][0]
    assert old_plan

    # Saving against the current plan works and does not change the plan id.
    ok = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "base_plan_id": old_plan,
            "shots": [{"id": old_shot["id"], "still_prompt": "edited against plan 1"}],
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["plan_id"] == old_plan

    # Re-plan (fast: analysis is cached, LLM is off) -> new plan id even within one second.
    second = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert second.status_code == 200, second.text
    new_plan = second.json()["plan_id"]
    assert new_plan != old_plan
    new_bible_name = second.json()["manifest"]["character"]["name"]

    # A draft from the old plan is refused and leaves the new plan untouched.
    stale = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "base_plan_id": old_plan,
            "visual_bible": {"character_name": "Stale Name"},
            "shots": [{"id": old_shot["id"], "still_prompt": "stale overwrite"}],
        },
    )
    assert stale.status_code == 409
    assert "re-planned" in stale.json()["detail"]
    current = client.get(f"/api/projects/{pid}").json()
    assert current["plan_id"] == new_plan
    assert current["manifest"]["character"]["name"] == new_bible_name
    assert all(s["still_prompt"] != "stale overwrite" for s in current["manifest"]["shots"])

    # Callers that don't send a base plan id keep working (per-shot binding edits, old clients).
    unguarded = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": old_shot["id"], "still_prompt": "no base id"}]},
    )
    assert unguarded.status_code == 200, unguarded.text


def test_replan_reuses_analysis_until_inputs_change(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-plan must not redo audio analysis (stems, beats, Whisper) if nothing it reads changed."""
    from songfilm_api import service

    created = client.post("/api/projects", json={"title": "Replan Cache", "demo_mode": True})
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200

    real_analyze = service.mvd_api.analyze
    calls: list[str] = []

    def counting_analyze(*args: Any, **kwargs: Any) -> Any:
        calls.append("analyze")
        return real_analyze(*args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "analyze", counting_analyze)

    def plan(**body: Any) -> None:
        resp = client.post(f"/api/projects/{pid}/plan", json={"force": True, **body})
        assert resp.status_code == 200, resp.text

    plan()
    assert len(calls) == 1  # first plan analyses

    plan()
    assert len(calls) == 1  # unchanged re-plan reuses analysis.json

    plan(max_lipsync_share=0.3, phrase_dp_slicing=True, prefer_vocal_onset=True)
    assert len(calls) == 1  # planning-only knobs don't invalidate the analysis

    plan(exclusions=["no logos"])
    # Exclusions land in style.md as "Never show:", which track profiling skips (visual direction),
    # so they don't invalidate the analysis. Older engines read the whole file and still would.
    assert len(calls) == (1 if service._engine_ignores_director_guidance() else 2)
    base = len(calls)

    lyrics = client.get(f"/api/projects/{pid}").json()["inputs"]["lyrics_text"]
    resp = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={"lyrics": lyrics + "\nOne more line\n", "music_style": "", "director_guidance": ""},
    )
    assert resp.status_code == 200, resp.text
    plan()
    assert len(calls) == base + 1  # lyrics changed -> re-analyze

    # Re-upload / polish changes the audio itself; a bare mtime bump on a small file does not.
    import soundfile as sf

    mix_path = service._project_root(pid) / "inputs" / "mix.wav"
    mix_path.touch()
    plan()
    assert len(calls) == base + 1
    audio, sr = sf.read(mix_path)
    sf.write(mix_path, audio * 0.5, sr)
    plan()
    assert len(calls) == base + 2

    plan(apply_tuning=True)
    assert len(calls) == base + 3  # an explicit tuning request always re-analyses


@pytest.mark.parametrize(
    ("path", "body", "engine_fn"),
    [
        ("references/generate", {"count": 3}, "generate_reference_candidates"),
        ("plates/generate", {"count": 2, "use_style_ref": False}, "generate_plates"),
    ],
)
def test_regenerating_candidates_uses_fresh_seeds(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    body: dict[str, Any],
    engine_fn: str,
) -> None:
    """Each "generate candidates" click must get new seeds, or ComfyUI returns cached copies.

    Regression: re-generating a wardrobe sheet returned the exact images of the previous
    batch, so the locked sheet and the "new" candidate 1 were pixel-identical.
    """
    from mvdirector.project import Project

    from songfilm_api import service

    created = client.post("/api/projects", json={"title": "Reroll", "demo_mode": True})
    pid = created.json()["id"]
    root = service._project_root(pid)
    saved_seed = Project.open(root).config.seed

    seen: list[int] = []

    def fake_engine(project: Any, **_: Any) -> list[Path]:
        seen.append(project.config.seed)
        return []

    monkeypatch.setattr(service.mvd_api, engine_fn, fake_engine)
    for _ in range(2):
        resp = client.post(f"/api/projects/{pid}/{path}", json=body)
        assert resp.status_code == 200, resp.text

    assert len(seen) == 2
    assert seen[0] != seen[1], "two clicks must not reuse the same seed range"
    assert saved_seed not in seen
    # Seed ranges are spaced so one batch's candidates never overlap another's.
    assert all((s - saved_seed) % 10_000 == 0 and 0 < s < 2**31 for s in seen)
    # The user's configured seed on disk is untouched.
    assert Project.open(root).config.seed == saved_seed


@pytest.mark.parametrize(
    ("class_type", "expected"), [("LTXVImgToVideoInplace", 64), ("KSampler", 1)]
)
def test_live_project_snaps_sizes_for_ltx_video_workflow(
    client: TestClient, class_type: str, expected: int
) -> None:
    """Regression: Fast Draft asked LTX for 640x360, got 640x320, and failed QC on every retry."""
    from mvdirector.project import Project

    from songfilm_api import service
    from songfilm_api.config import get_settings

    shared = get_settings().data_dir / "workflows"
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "ltx_i2v.api.json").write_text(
        json.dumps({"1": {"class_type": class_type, "inputs": {"image": ""}}}), encoding="utf-8"
    )
    (shared / "ltx_i2v.bindings.json").write_text(
        json.dumps(
            {
                "workflow": "ltx_i2v.api.json",
                "inputs": {"image": [{"node": "1", "field": "image"}]},
                "output": {"node": "1"},
            }
        ),
        encoding="utf-8",
    )
    created = client.post("/api/projects", json={"title": "Grid", "demo_mode": False})
    assert created.status_code == 201, created.text
    root = service._project_root(created.json()["id"])
    cfg = Project.open(root).config
    assert cfg.comfy.workflows["i2v"] == "ltx_i2v.bindings.json"
    assert cfg.video.size_multiple == expected

    # A size grid someone chose is never overwritten.
    cfg.video.size_multiple = 32
    service._apply_workflow_size_grid(root, cfg)
    assert cfg.video.size_multiple == 32


def test_studio_workflows_replace_untouched_starter_bindings(client: TestClient) -> None:
    """Studio-tuned bindings must win over mvdirector's placeholder examples, not user edits."""
    from songfilm_api import service
    from songfilm_api.config import get_settings

    shared = get_settings().data_dir / "workflows"
    shared.mkdir(parents=True, exist_ok=True)
    tuned = (
        '{"workflow": "qwen_t2i.api.json", '
        '"inputs": {"positive_prompt": [{"node": "459:471", "field": "prompt"}]}, '
        '"output": {"node": "461"}}'
    )
    (shared / "qwen_t2i.bindings.json").write_text(tuned, encoding="utf-8")
    (shared / "qwen_t2i.api.json").write_text("{}", encoding="utf-8")
    (shared / "demo_t2i.bindings.json").write_text("{}", encoding="utf-8")

    created = client.post("/api/projects", json={"title": "Live Seed", "demo_mode": False})
    assert created.status_code == 201, created.text
    wf = service._project_root(created.json()["id"]) / "workflows"

    # Placeholder from `mvd init` was replaced by the Studio's tuned copy; graph was copied.
    assert (wf / "qwen_t2i.bindings.json").read_text(encoding="utf-8") == tuned
    assert (wf / "qwen_t2i.api.json").read_text(encoding="utf-8") == "{}"
    # Starter files the Studio has no copy of are left alone (still mvdirector's examples).
    assert service._is_unmodified_mvdirector_template(wf / "ltx_i2v.bindings.json")

    # A project-level edit survives re-seeding (e.g. a later Live settings save).
    edited = tuned.replace("459:471", "999")
    (wf / "qwen_t2i.bindings.json").write_text(edited, encoding="utf-8")
    service._seed_studio_workflows(wf.parent)
    assert (wf / "qwen_t2i.bindings.json").read_text(encoding="utf-8") == edited


def test_mode_switching_preserves_workflows_and_multi_character_refs(
    client: TestClient,
) -> None:
    from mvdirector.models import Character
    from mvdirector.project import Project

    from songfilm_api import service
    from songfilm_api.demo import DEMO_WORKFLOWS_MAP, LIVE_WORKFLOWS_MAP

    create_res = client.post(
        "/api/projects",
        json={"title": "Duet Mode Test", "demo_mode": True},
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]
    root = service._project_root(pid)

    # Starter live workflow bindings must not be overwritten by demo_graph.api.json
    live_t2i = (root / "workflows" / "qwen_t2i.bindings.json").read_text(encoding="utf-8")
    assert "demo_graph.api.json" not in live_t2i

    proj = Project.open(root)
    assert proj.config.comfy.workflows == DEMO_WORKFLOWS_MAP

    # Load sample inputs, plan, then switch to Live Mode via PATCH /mode with only demo_mode=False
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan").status_code == 200

    mode_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False},
    )
    assert mode_res.status_code == 200
    live_proj = Project.open(root)
    assert live_proj.config.comfy.workflows == LIVE_WORKFLOWS_MAP
    assert live_proj.config.llm.enabled is True
    assert live_proj.config.comfy.poll_interval == 3.0
    assert live_proj.config.qc.face_backend == "mediapipe"
    assert live_proj.config.qc.lipsync_backend == "mediapipe"
    assert live_proj.config.qc.on_missing_dependency == "fail"
    assert live_proj.config.inputs.word_timestamps is None

    # Switch back to Demo Mode and configure a multi-character duet manifest
    assert (
        client.patch(
            f"/api/projects/{pid}/mode",
            json={"demo_mode": True},
        ).status_code
        == 200
    )
    demo_proj = Project.open(root)
    with demo_proj.edit_manifest() as manifest:
        manifest.characters = {
            "singer_a": Character(
                name="Singer A", appearance="Baritone singer in dark trench coat."
            ),
            "singer_b": Character(
                name="Singer B", appearance="Soprano vocalist with braided hair."
            ),
        }
        manifest.shots[0].character = "singer_a"
        if len(manifest.shots) > 1:
            manifest.shots[1].character = "singer_b"

    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills_res = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"skip_preflight": True},
    )
    assert stills_res.status_code == 200, stills_res.text
    after_stills = Project.open(root).load_manifest()
    assert after_stills.characters["singer_a"].default_reference is not None
    assert after_stills.characters["singer_b"].default_reference is not None


def test_audio_validation_vocals_refresh_and_still_reject_resets_video_approval(
    client: TestClient,
) -> None:

    create_res = client.post(
        "/api/projects",
        json={"title": "Audio & Approval Sync", "demo_mode": True},
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]

    # 1. Corrupt .wav upload is rejected with 400
    bad_wav = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("corrupt.wav", b"not-a-valid-wav-file", "audio/wav")},
    )
    assert bad_wav.status_code == 400

    # 2. Uploading mix without vocals auto-copies mix to vocals; replacing mix refreshes vocals
    wav_short = _make_wav_bytes(duration=6.0)
    wav_longer = _make_wav_bytes(duration=10.0)
    res1 = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix1.wav", wav_short, "audio/wav")},
    )
    assert res1.status_code == 200
    from songfilm_api import service

    root = service._project_root(pid)
    vocals_size_1 = (root / "inputs" / "vocals.wav").stat().st_size

    res2 = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix2.wav", wav_longer, "audio/wav")},
    )
    assert res2.status_code == 200
    vocals_size_2 = (root / "inputs" / "vocals.wav").stat().st_size
    assert vocals_size_2 > vocals_size_1

    # 3. Rejecting a still after video approval resets video_approvals[shot_id] to 'pending'
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan")
    assert plan_res.status_code == 200
    first_shot_id = plan_res.json()["manifest"]["shots"][0]["id"]
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"skip_preflight": True},
        ).status_code
        == 200
    )
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/videos/generate", json={}).status_code == 200
    app_vids = client.post(f"/api/projects/{pid}/videos/approve-all")
    assert app_vids.status_code == 200
    assert app_vids.json()["video_approvals"][first_shot_id] == "approved"

    # Now reject the still for first_shot_id with an explicit prompt_override and empty note
    custom_prompt = "Ultra-tight macro close-up under crimson neon rain."
    rej_still = client.post(
        f"/api/projects/{pid}/stills/{first_shot_id}/review",
        json={
            "decision": "reject",
            "note": "",
            "prompt_override": custom_prompt,
            "regenerate_now": True,
        },
    )
    assert rej_still.status_code == 200
    rej_data = rej_still.json()
    assert rej_data["video_approvals"][first_shot_id] == "pending"
    # Existing video clips remain accessible on Stage 4 rather than locking the user out.
    assert rej_data["stage"] == "videos_review"
    shot0 = rej_data["manifest"]["shots"][0]
    assert shot0["still_prompt"] == custom_prompt
    assert shot0["still"]["prompt_override"] is None


def test_r1_r2_r3_r4_r6_regressions_and_security_guards(client: TestClient) -> None:
    from mvdirector.models import Character, WardrobeState
    from mvdirector.project import Project

    from songfilm_api import service

    create_res = client.post(
        "/api/projects",
        json={"title": "Regressions Suite", "demo_mode": True},
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]
    root = service._project_root(pid)

    # First-pass audit: project.yaml preserves ${COMFY_URL:-...} when comfy_url isn't overridden
    assert "${COMFY_URL:-" in (root / "project.yaml").read_text(encoding="utf-8")
    toggle_no_url = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False},
    )
    assert toggle_no_url.status_code == 200
    assert "${COMFY_URL:-" in (root / "project.yaml").read_text(encoding="utf-8")
    assert (
        client.patch(
            f"/api/projects/{pid}/mode",
            json={"demo_mode": True},
        ).status_code
        == 200
    )
    assert "${COMFY_URL:-" in (root / "project.yaml").read_text(encoding="utf-8")

    # R4 (C1): SSRF protection on comfy_url
    for bad_url in (
        "http://169.254.169.254/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1:8188",
        "http://192.168.1.10:8188",
        "http://[::ffff:169.254.169.254]/",
        "http://metadata.google.internal/",
        "http://user:pass@127.0.0.1:8188",
    ):
        ssrf_res = client.patch(
            f"/api/projects/{pid}/mode",
            json={"demo_mode": True, "comfy_url": bad_url},
        )
        assert ssrf_res.status_code == 400, (
            f"Expected 400 for {bad_url}, got {ssrf_res.status_code}"
        )

    ok_url_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": True, "comfy_url": "http://127.0.0.1:8188"},
    )
    assert ok_url_res.status_code == 200

    # Audio: 22050 Hz .wav and FLAC renamed .wav are transcoded to 44100 Hz WAV
    wav_22k = _make_wav_bytes(duration=6.0, sr=22050)
    flac_buf = io.BytesIO()
    sf.write(flac_buf, np.zeros(22050 * 2, dtype=np.float32), 22050, format="FLAC")
    up_res = client.post(
        f"/api/projects/{pid}/inputs",
        files={
            "mix": ("song_22k.wav", wav_22k, "audio/wav"),
            "vocals": ("renamed_flac.wav", flac_buf.getvalue(), "audio/wav"),
        },
    )
    assert up_res.status_code == 200
    mix_info = sf.info(str(root / "inputs" / "mix.wav"))
    vocals_info = sf.info(str(root / "inputs" / "vocals.wav"))
    assert mix_info.samplerate == 44100 and mix_info.format == "WAV"
    assert vocals_info.samplerate == 44100 and vocals_info.format == "WAV"

    # Setup sample inputs & initial plan
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan")
    assert plan_res.status_code == 200
    first_shot_id = plan_res.json()["manifest"]["shots"][0]["id"]

    # R1: Multi-character secondary character reference locking without explicit character/state
    proj = Project.open(root)
    with proj.edit_manifest() as manifest:
        manifest.characters = {
            "lead": Character(
                name="Lead",
                appearance="Lead singer appearance",
                wardrobe=[WardrobeState(id="street_coat", description="Dark trench coat")],
            ),
            "duet": Character(
                name="Duet",
                appearance="Duet partner appearance",
                wardrobe=[WardrobeState(id="street_coat", description="Silver jacket")],
            ),
        }

    gen_duet_ref = client.post(
        f"/api/projects/{pid}/references/generate",
        json={"character": "duet", "state": "street_coat", "count": 2},
    )
    assert gen_duet_ref.status_code == 200
    duet_cand_02 = [
        c
        for c in gen_duet_ref.json()["reference_candidates"]
        if c.endswith("duet_street_coat_candidate_02.png")
    ]
    assert len(duet_cand_02) == 1

    # Lock sending ONLY image_path: backend must infer character='duet' & state='street_coat'
    lock_duet_res = client.post(
        f"/api/projects/{pid}/references/lock",
        json={"image_path": duet_cand_02[0]},
    )
    assert lock_duet_res.status_code == 200, lock_duet_res.text
    reloaded_manifest = Project.open(root).load_manifest()
    assert "street_coat" in reloaded_manifest.characters["duet"].references
    assert list(reloaded_manifest.characters["lead"].references.keys()) == []

    # Approve prompts & generate stills
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"skip_preflight": True},
        ).status_code
        == 200
    )

    # R2 (C3): Re-plan without force=True must return 409 Conflict when attempts/approvals exist
    replan_blocked = client.post(f"/api/projects/{pid}/plan")
    assert replan_blocked.status_code == 409
    replan_forced = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True},
    )
    assert replan_forced.status_code == 200
    assert (root / "manifest.backup.json").is_file()

    # Re-approve prompts and generate stills to test R3 and R6
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"skip_preflight": True},
        ).status_code
        == 200
    )

    # R3 + R6: Reject with regenerate_now=False and both note + prompt_override
    rej_no_regen = client.post(
        f"/api/projects/{pid}/stills/{first_shot_id}/review",
        json={
            "decision": "reject",
            "note": "Add rain reflection on lens",
            "prompt_override": "Close-up of singer in neon alley.",
            "regenerate_now": False,
        },
    )
    assert rej_no_regen.status_code == 200
    shot_after_rej = rej_no_regen.json()["manifest"]["shots"][0]
    assert shot_after_rej["still"]["status"] == "pending"
    assert shot_after_rej["still"]["director_note"] == "Add rain reflection on lens"

    # R3: Approving a rejected still that is still pending regeneration must fail with 400
    premature_approve = client.post(
        f"/api/projects/{pid}/stills/{first_shot_id}/review",
        json={"decision": "approve"},
    )
    assert premature_approve.status_code == 400

    # Regenerate and approve all stills
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"shot_ids": [first_shot_id], "skip_preflight": True},
        ).status_code
        == 200
    )
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200

    # R3: Editing still_prompt on an approved shot must reset its still_approval to 'pending'
    edit_approved = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "shots": [
                {
                    "id": first_shot_id,
                    "still_prompt": "Modified still prompt after approval.",
                }
            ]
        },
    )
    assert edit_approved.status_code == 200
    assert edit_approved.json()["still_approvals"][first_shot_id] == "pending"
    assert edit_approved.json()["stage"] == "stills_review"

    # Re-approve all stills, then apply a prompt-only Co-Director fix: must also reset approval
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    fix_only = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={
            "shot_id": first_shot_id,
            "still_prompt": "Co-Director prompt-only edit after approval.",
            "target_asset": "prompt_only",
            "regenerate_now": False,
        },
    )
    assert fix_only.status_code == 200
    assert fix_only.json()["still_approvals"][first_shot_id] == "pending"
    assert fix_only.json()["stage"] == "stills_review"

    # First-pass self-audit items:
    # 1. Explicit comfy_url in PATCH /mode intentionally overrides the env template
    raw_yaml = (root / "project.yaml").read_text(encoding="utf-8")
    assert "http://127.0.0.1:8188" in raw_yaml
    assert "${COMFY_URL:-" not in raw_yaml

    # 2. PUT /api/projects/{id}/inputs/text updates text inputs without requiring file uploads
    txt_res = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": "[Verse 1]\nCity lights in the rain",
            "music_style": "Ambient synthwave, 118 BPM",
            "director_guidance": "Slow dolly shots with cyan reflections",
        },
    )
    assert txt_res.status_code == 200
    assert txt_res.json()["music_style"] == "Ambient synthwave, 118 BPM"
    assert "City lights in the rain" in txt_res.json()["inputs"]["lyrics_text"]

    # 3. _compose_prompts_for_manifest reflects locked set plate attachment on singer shots
    singer_shot = next(
        s for s in fix_only.json()["manifest"]["shots"] if s["type"] in ("lipsync", "performance")
    )
    singer_shot_id = singer_shot["id"]
    singer_set_name = singer_shot["setting"]
    gen_plate_res = client.post(
        f"/api/projects/{pid}/plates/generate",
        json={"set_name": singer_set_name, "count": 1},
    )
    assert gen_plate_res.status_code == 200
    plate_cands = gen_plate_res.json()["plate_candidates"]
    assert len(plate_cands) >= 1
    lock_plate_res = client.post(
        f"/api/projects/{pid}/plates/lock",
        json={"image_path": plate_cands[0], "set_name": singer_set_name},
    )
    assert lock_plate_res.status_code == 200
    composed_after_plate = lock_plate_res.json()["composed_prompts"][singer_shot_id][
        "composed_still_prompt"
    ]
    lowered_after_plate = composed_after_plate.lower()
    assert any(
        phrase in lowered_after_plate
        for phrase in (
            "shows the location",
            "defines the location",
            "defines only the empty location",
        )
    ), composed_after_plate
    assert "Setting:" not in composed_after_plate


def test_settings_read_environment_and_reject_malformed_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "env_data"))
    monkeypatch.setenv("SONGFILM_MAX_UPLOAD_MB", "5")
    monkeypatch.setenv("SONGFILM_CORS_ORIGINS", " https://studio.example.com , ,http://a.test ")
    monkeypatch.setenv("SONGFILM_ALLOWED_COMFY_HOSTS", "Comfy.Internal,.GPU.example.com")
    settings = Settings()
    assert settings.data_dir == (tmp_path / "env_data").resolve()
    assert settings.max_upload_bytes == 5 * 1024 * 1024
    assert settings.cors_origins == ["https://studio.example.com", "http://a.test"]
    assert settings.allowed_comfy_hosts == ["comfy.internal", ".gpu.example.com"]

    for bad_value in ("abc", "0", "-10", "1.5"):
        monkeypatch.setenv("SONGFILM_MAX_UPLOAD_MB", bad_value)
        with pytest.raises(ValueError, match="SONGFILM_MAX_UPLOAD_MB"):
            Settings()


def test_upload_limit_is_configurable(client: TestClient, tmp_path: Path) -> None:
    set_settings(
        Settings(
            data_dir=tmp_path / "songfilm_data",
            max_upload_mb=1,
        )
    )
    pid = client.post("/api/projects", json={"title": "Upload Limit", "demo_mode": True}).json()[
        "id"
    ]

    oversized = b"\0" * (1024 * 1024 + 1)
    res = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("big.wav", oversized, "audio/wav")},
    )
    assert res.status_code == 413
    assert "1 MB" in res.json()["detail"]


def test_mvdirector_v03_planning_cleanup_and_fallback_context(client: TestClient) -> None:
    from mvdirector.config import PlanningConfig
    from mvdirector.models import ReviewReason, ShotType
    from mvdirector.project import Project

    from songfilm_api import service

    create_res = client.post(
        "/api/projects",
        json={"title": "MVD 0.3 Integration", "demo_mode": True},
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]
    assert create_res.json()["max_lipsync_share"] == pytest.approx(
        PlanningConfig.model_fields["max_lipsync_share"].default
    )

    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200

    # Invalid max_lipsync_share is rejected
    bad_plan = client.post(
        f"/api/projects/{pid}/plan",
        json={"max_lipsync_share": 1.5},
    )
    assert bad_plan.status_code == 422

    # Plan with explicit 0.2 narrative cap
    plan_res = client.post(
        f"/api/projects/{pid}/plan",
        json={"max_lipsync_share": 0.2},
    )
    assert plan_res.status_code == 200
    planned = plan_res.json()
    assert planned["max_lipsync_share"] == pytest.approx(0.2)
    assert len(planned["manifest"]["visual_bible"]["settings"]) == 3
    for shot in planned["manifest"]["shots"]:
        if shot["type"] == "broll":
            assert shot["wardrobe"] is None

    # Explicit null disables singing-share cap
    unlimited_res = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "max_lipsync_share": None},
    )
    assert unlimited_res.status_code == 200
    assert unlimited_res.json()["max_lipsync_share"] is None

    # Generate stills and redo one shot to create a superseded take for mvd clean
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    gen_res = client.post(f"/api/projects/{pid}/stills/generate", json={})
    assert gen_res.status_code == 200
    first_shot = gen_res.json()["manifest"]["shots"][0]["id"]

    redo_res = client.post(
        f"/api/projects/{pid}/stills/{first_shot}/review",
        json={"decision": "reject", "note": "Try another angle", "regenerate_now": True},
    )
    assert redo_res.status_code == 200

    preview = client.get(f"/api/projects/{pid}/cleanup")
    assert preview.status_code == 200
    preview_data = preview.json()
    assert preview_data["deleted"] is False
    assert preview_data["superseded_count"] >= 1
    assert preview_data["file_count"] >= 1
    assert preview_data["size_bytes"] > 0

    cleaned = client.post(f"/api/projects/{pid}/cleanup")
    assert cleaned.status_code == 200
    assert cleaned.json()["deleted"] is True
    assert cleaned.json()["file_count"] == preview_data["file_count"]

    after = client.get(f"/api/projects/{pid}/cleanup")
    assert after.status_code == 200
    assert after.json()["file_count"] == 0

    # AI Co-Director surfaces mvdirector 0.2+ fallback_from and review reasons
    root = service._project_root(pid)
    proj = Project.open(root)
    with proj.edit_manifest() as manifest:
        s0 = manifest.shot(first_shot)
        s0.fallback_from = ShotType.LIPSYNC
        s0.type = ShotType.PERFORMANCE
        s0.review.reasons = [ReviewReason.FALLBACK, ReviewReason.LIPSYNC]

    chat_res = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": f"Describe shot {first_shot} and why it changed.",
            "shot_id": first_shot,
        },
    )
    assert chat_res.status_code == 200
    reply = chat_res.json()["message"]["content"]
    assert "Fallback Applied" in reply
    assert "lipsync" in reply


def test_static_spa_serving_and_api_404(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html><body>SongFilm SPA</body></html>", "utf-8")
    (assets_dir / "app.js").write_text("console.log('songfilm');", "utf-8")
    (tmp_path / "secret.txt").write_text("outside-static-root", "utf-8")

    set_settings(
        Settings(
            data_dir=tmp_path / "data",
            static_dir=static_dir,
        )
    )
    try:
        init_db()
        with TestClient(create_app()) as spa_client:
            # Root and client-side SPA routes serve index.html
            root_res = spa_client.get("/")
            assert root_res.status_code == 200
            assert "SongFilm SPA" in root_res.text

            nested_res = spa_client.get("/projects/some-view")
            assert nested_res.status_code == 200
            assert "SongFilm SPA" in nested_res.text

            # Mounted static assets are served directly
            asset_res = spa_client.get("/assets/app.js")
            assert asset_res.status_code == 200
            assert "console.log('songfilm')" in asset_res.text

            # Unknown /api/* paths still return 404 (not index.html)
            api_404 = spa_client.get("/api/nonexistent")
            assert api_404.status_code == 404

            # A missing asset is a real 404, never the SPA shell (which would be parsed as JS)
            missing_asset = spa_client.get("/assets/missing.js")
            assert missing_asset.status_code == 404
            assert "SongFilm SPA" not in missing_asset.text

            # Path traversal outside static_dir cannot read files above static_root
            traversal = spa_client.get("/../secret.txt")
            assert "outside-static-root" not in traversal.text
    finally:
        set_settings(None)


def _make_png_bytes(
    color: tuple[int, int, int] = (24, 92, 140), size: tuple[int, int] = (64, 64)
) -> bytes:
    from PIL import Image

    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_style_references_upload_combine_optionality_and_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from songfilm_api import service

    # Env var validation for SONGFILM_MAX_STYLE_REF_IMAGES
    monkeypatch.setenv("SONGFILM_MAX_STYLE_REF_IMAGES", "0")
    with pytest.raises(ValueError, match="SONGFILM_MAX_STYLE_REF_IMAGES"):
        Settings(data_dir=tmp_path / "bad_env")
    monkeypatch.setenv("SONGFILM_MAX_STYLE_REF_IMAGES", "3")
    configured = Settings(data_dir=tmp_path / "songfilm_data")
    assert configured.max_style_ref_images == 3
    monkeypatch.delenv("SONGFILM_MAX_STYLE_REF_IMAGES")

    set_settings(configured)
    try:
        init_db()
        with TestClient(create_app()) as test_client:
            # 1. Both style references and text direction are completely optional
            create_res = test_client.post(
                "/api/projects",
                json={"title": "Optional Style Test", "demo_mode": True},
            )
            assert create_res.status_code == 201
            proj = create_res.json()
            pid = proj["id"]
            assert proj["inputs"]["has_style"] is False
            assert proj["inputs"]["style_references"] == []
            assert proj["inputs"]["style_reference_notes"] == ""
            assert proj["inputs"]["max_style_ref_images"] == 3

            # Planning succeeds with ONLY audio + lyrics (neither text direction nor style refs)
            wav_bytes = _make_wav_bytes(duration=6.0)
            up_audio = test_client.post(
                f"/api/projects/{pid}/inputs",
                files={"mix": ("mix.wav", wav_bytes, "audio/wav")},
                data={"lyrics_text": "[Verse 1]\nDrifting through the quiet night\n"},
            )
            assert up_audio.status_code == 200
            plan_none = test_client.post(f"/api/projects/{pid}/plan")
            assert plan_none.status_code == 200, plan_none.text
            assert len(plan_none.json()["manifest"]["shots"]) >= 1

            # 2. Invalid image file is rejected cleanly with 400 and leaves zero files
            bad_img = test_client.post(
                f"/api/projects/{pid}/inputs/style-references",
                files=[("files", ("fake.png", b"<svg>not a raster image</svg>", "image/png"))],
            )
            assert bad_img.status_code == 400
            assert (
                test_client.get(f"/api/projects/{pid}").json()["inputs"]["style_references"] == []
            )

            # 3. Upload 2 style reference images (within configured limit of 3)
            img_teal = _make_png_bytes((20, 120, 140))
            img_amber = _make_png_bytes((210, 140, 40))
            up_refs = test_client.post(
                f"/api/projects/{pid}/inputs/style-references",
                files=[
                    ("files", ("mood1.png", img_teal, "image/png")),
                    ("files", ("mood2.png", img_amber, "image/png")),
                ],
            )
            assert up_refs.status_code == 200, up_refs.text
            up_data = up_refs.json()
            refs = up_data["inputs"]["style_references"]
            assert len(refs) == 2
            assert up_data["inputs"]["has_style"] is True
            assert "2 uploaded style reference images" in up_data["inputs"]["style_reference_notes"]
            assert "# Style Reference Images" in up_data["inputs"]["style_text"]
            assert "# Director Guidance" not in up_data["inputs"]["style_text"]

            # Served via /files endpoint; dotfile cache (.synthesis.json) is forbidden (403)
            file_res = test_client.get(f"/api/projects/{pid}/files/{refs[0]}")
            assert file_res.status_code == 200
            assert file_res.headers["content-type"].startswith("image/png")
            dot_res = test_client.get(
                f"/api/projects/{pid}/files/inputs/style_references/.synthesis.json"
            )
            assert dot_res.status_code == 403

            # 4. Exceeding configured cap (2 existing + 2 new > 3) rejects the entire batch
            over_cap = test_client.post(
                f"/api/projects/{pid}/inputs/style-references",
                files=[
                    ("files", ("extra1.png", img_teal, "image/png")),
                    ("files", ("extra2.png", img_amber, "image/png")),
                ],
            )
            assert over_cap.status_code == 400
            assert (
                len(test_client.get(f"/api/projects/{pid}").json()["inputs"]["style_references"])
                == 2
            )

            # 5. Combine style reference images with optional text direction
            text_res = test_client.put(
                f"/api/projects/{pid}/inputs/text",
                json={
                    "lyrics": "[Verse 1]\nDrifting through the quiet night\n",
                    "music_style": "Dreamy shoegaze",
                    "director_guidance": "35mm handheld film grain, misty twilight streets",
                },
            )
            assert text_res.status_code == 200
            style_md = text_res.json()["inputs"]["style_text"]
            assert "# Music Style\nDreamy shoegaze" in style_md
            assert (
                "# Director Guidance\n35mm handheld film grain, misty twilight streets" in style_md
            )
            assert "# Style Reference Images" in style_md

            # Re-plan with both style references + text direction
            replan = test_client.post(f"/api/projects/{pid}/plan", json={"force": True})
            assert replan.status_code == 200

            # 6. Plate generation passes primary style reference image to mvdirector
            captured_style_refs: list[Path | None] = []
            orig_generate_plates = service.mvd_api.generate_plates

            def _spy_generate_plates(*args: Any, **kwargs: Any) -> Any:
                captured_style_refs.append(kwargs.get("style_ref"))
                return orig_generate_plates(*args, **kwargs)

            monkeypatch.setattr(service.mvd_api, "generate_plates", _spy_generate_plates)

            # Default: uses primary style ref (#1)
            p1 = test_client.post(f"/api/projects/{pid}/plates/generate", json={"count": 1})
            assert p1.status_code == 200, p1.text
            assert captured_style_refs[-1] is not None
            assert captured_style_refs[-1].name == Path(refs[0]).name

            # Explicit second style ref
            p2 = test_client.post(
                f"/api/projects/{pid}/plates/generate",
                json={"count": 1, "style_ref_path": refs[1]},
            )
            assert p2.status_code == 200
            assert captured_style_refs[-1] is not None
            assert captured_style_refs[-1].name == Path(refs[1]).name

            # Opt out (text only)
            p3 = test_client.post(
                f"/api/projects/{pid}/plates/generate",
                json={"count": 1, "use_style_ref": False},
            )
            assert p3.status_code == 200
            assert captured_style_refs[-1] is None

            # 7. Delete security: reject traversal / dotfiles; delete valid refs cleanly
            bad_del = test_client.delete(
                f"/api/projects/{pid}/inputs/style-references/.synthesis.json"
            )
            assert bad_del.status_code == 400
            bad_del2 = test_client.delete(f"/api/projects/{pid}/inputs/style-references/mix.wav")
            assert bad_del2.status_code == 400

            for ref in refs:
                del_res = test_client.delete(
                    f"/api/projects/{pid}/inputs/style-references/{Path(ref).name}"
                )
                assert del_res.status_code == 200
            final = test_client.get(f"/api/projects/{pid}").json()
            assert final["inputs"]["style_references"] == []
            assert final["inputs"]["style_reference_notes"] == ""
            assert "# Style Reference Images" not in final["inputs"]["style_text"]
            assert "# Director Guidance" in final["inputs"]["style_text"]
    finally:
        set_settings(None)


def test_style_references_live_vision_llm_synthesis_and_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvdirector.errors import LLMError
    from mvdirector.project import Project

    from songfilm_api import service, style_refs

    create_res = client.post(
        "/api/projects",
        json={"title": "Live Vision Style", "demo_mode": False},
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]

    up_refs = client.post(
        f"/api/projects/{pid}/inputs/style-references",
        files=[
            ("files", ("ref1.png", _make_png_bytes((15, 25, 45)), "image/png")),
            ("files", ("ref2.png", _make_png_bytes((220, 90, 60)), "image/png")),
        ],
    )
    assert up_refs.status_code == 200

    project = Project.open(service._project_root(pid))
    captured_blocks: list[list[dict[str, Any]]] = []

    class _FakeVisionLLM:
        def complete_json(
            self, *, system: str, content: list[dict[str, Any]], schema: type[Any]
        ) -> Any:
            captured_blocks.append(content)
            return schema(
                visual_style="Anamorphic 35mm neon noir with halation",
                color_palette="Deep midnight indigo with vermilion neon accents",
                lighting="Hard rain-slicked rim light and soft volumetric haze",
                mood_and_texture="Wet asphalt reflections and fine film grain",
                negative_cues="flat daylight, oversaturated cartoon look",
            )

    monkeypatch.setattr(style_refs, "build_llm", lambda _cfg: _FakeVisionLLM())
    notes = style_refs.synthesize_style_notes(
        project,
        demo_mode=False,
        music_style="Dark synthwave",
        director_guidance="Slow pushing dolly shots",
        use_llm=True,
    )
    assert "Anamorphic 35mm neon noir with halation" in notes
    assert "Deep midnight indigo" in notes
    assert len(captured_blocks) == 1
    image_blocks = [b for b in captured_blocks[0] if b.get("type") == "image"]
    assert len(image_blocks) == 2

    # Second call with identical images + text hits cache (no extra LLM call)
    notes_cached = style_refs.synthesize_style_notes(
        project,
        demo_mode=False,
        music_style="Dark synthwave",
        director_guidance="Slow pushing dolly shots",
        use_llm=True,
    )
    assert notes_cached == notes
    assert len(captured_blocks) == 1

    # Editing music_style / director_guidance text alone hits the img_fp cache (no LLM call)
    notes_text_edited = style_refs.synthesize_style_notes(
        project,
        demo_mode=False,
        music_style="Atmospheric acoustic folk",
        director_guidance="Updated director guidance text",
        use_llm=True,
    )
    assert notes_text_edited == notes
    assert len(captured_blocks) == 1

    # If the vision LLM fails after cache invalidation (e.g. image description change),
    # fall back cleanly to local analysis.
    class _FailingLLM:
        def complete_json(self, **kwargs: Any) -> Any:
            raise LLMError("model does not support images")

    first_ref = Path(style_refs.list_style_references(project)[0]).name
    style_refs.update_style_reference_description(project, first_ref, "Neon night street")
    monkeypatch.setattr(style_refs, "build_llm", lambda _cfg: _FailingLLM())
    fallback_notes = style_refs.synthesize_style_notes(
        project,
        demo_mode=False,
        music_style="Dark synthwave",
        director_guidance="Slow pushing dolly shots",
        use_llm=True,
    )
    assert "2 uploaded style reference images" in fallback_notes
    assert "Color palette:" in fallback_notes


def test_audio_conversion_atomicity_and_missing_ffmpeg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from fastapi import HTTPException

    from songfilm_api import service

    target = tmp_path / "mix.wav"
    target.write_bytes(b"existing-valid-mix")
    src = tmp_path / "upload.mp3"
    src.write_bytes(b"corrupt-mp3-data")

    def _fail_ffmpeg(*_args: object, **_kwargs: object) -> None:
        raise subprocess.CalledProcessError(
            1, "ffmpeg", stderr=f"[in#0 @ 0xdeadbeef] Error opening {src}: invalid data"
        )

    monkeypatch.setattr(subprocess, "run", _fail_ffmpeg)
    with pytest.raises(HTTPException) as exc_info:
        service._convert_audio_to_wav(src, target, sample_rate=44100)
    assert exc_info.value.status_code == 400
    assert str(tmp_path) not in exc_info.value.detail
    assert "0xdeadbeef" not in exc_info.value.detail
    assert target.read_bytes() == b"existing-valid-mix"
    assert not list(tmp_path.glob(".conv_*"))

    def _missing_ffmpeg(*_args: object, **_kwargs: object) -> None:
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr(subprocess, "run", _missing_ffmpeg)
    with pytest.raises(HTTPException) as exc_info:
        service._convert_audio_to_wav(src, target, sample_rate=44100)
    assert exc_info.value.status_code == 503
    assert target.read_bytes() == b"existing-valid-mix"
    assert not list(tmp_path.glob(".conv_*"))


def _planned_demo_project(client: TestClient, *, approve_prompts: bool = False) -> str:
    pid = client.post("/api/projects", json={"title": "Whitebox", "demo_mode": True}).json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200
    if approve_prompts:
        assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    return pid


def test_concurrent_shot_approvals_are_not_lost(client: TestClient) -> None:
    from concurrent.futures import ThreadPoolExecutor

    pid = _planned_demo_project(client, approve_prompts=True)
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    shot_ids = [s["id"] for s in client.get(f"/api/projects/{pid}").json()["manifest"]["shots"]]
    assert len(shot_ids) >= 3

    def approve(shot_id: str) -> int:
        return client.post(
            f"/api/projects/{pid}/stills/{shot_id}/review", json={"decision": "approve"}
        ).status_code

    with ThreadPoolExecutor(max_workers=len(shot_ids)) as pool:
        codes = list(pool.map(approve, shot_ids))

    assert codes == [200] * len(shot_ids)
    approvals = client.get(f"/api/projects/{pid}").json()["still_approvals"]
    assert [sid for sid in shot_ids if approvals.get(sid) != "approved"] == []


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com:99999",
        "http://localhost:abc",
        "http://localhost:99999",
        "http://localhost:0",
        "http://[::1",
    ],
)
def test_comfy_url_with_malformed_port_or_host_is_rejected_with_400(
    client: TestClient, bad_url: str
) -> None:
    pid = client.post("/api/projects", json={"title": "Comfy URL"}).json()["id"]
    res = client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "comfy_url": bad_url})
    assert res.status_code == 400, res.text


def test_co_director_accepts_creative_direction_and_enforces_llm_on_topic_guardrail(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = _planned_demo_project(client)
    client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "llm_enabled": True})
    seen_messages: list[str] = []

    class ScopeLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            text = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
            seen_messages.append(text)
            lower = text.lower()
            if "recipe" in lower or "2+2" in lower:
                return schema.model_validate(
                    {
                        "on_topic": False,
                        "reply": "I only help with music video direction and shot prompts.",
                        "suggested_fix": None,
                    }
                )
            return schema.model_validate(
                {
                    "on_topic": True,
                    "reply": "Applying your creative direction.",
                    "suggested_fix": None,
                }
            )

    monkeypatch.setattr("songfilm_api.assistant.build_llm", lambda _cfg: ScopeLLM())

    def on_topic(message: str) -> bool:
        res = client.post(f"/api/projects/{pid}/assistant/chat", json={"message": message})
        assert res.status_code == 200, res.text
        return bool(res.json()["on_topic"])

    for allowed in (
        "make it darker and moodier",
        "Make it more cinematic",
        "warmer please",
        "yes, go ahead",
        "make it feel more intimate",
        "Haz esta toma más cálida y cinematográfica",
    ):
        assert on_topic(allowed), allowed
    for blocked in (
        "What is the recipe for chocolate cake?",
        "Give me a cool recipe for pasta",
        "what is 2+2",
    ):
        assert not on_topic(blocked), blocked
    assert len(seen_messages) == 9


def test_prompt_and_multipart_inputs_are_size_capped(client: TestClient) -> None:
    pid = _planned_demo_project(client)
    shot_id = client.get(f"/api/projects/{pid}").json()["manifest"]["shots"][0]["id"]

    oversized_prompt = "x" * 10_001
    assert (
        client.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": shot_id, "still_prompt": oversized_prompt}]},
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/api/projects/{pid}/prompts",
            json={"visual_bible": {"concept": oversized_prompt}},
        ).status_code
        == 422
    )
    assert (
        client.post(f"/api/projects/{pid}/inputs", data={"music_style": "m" * 2001}).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{pid}/inputs", data={"director_guidance": "g" * 15_000}
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/projects/{pid}/inputs", data={"director_guidance": "g" * 50_001}
        ).status_code
        == 422
    )


def test_oversized_lyrics_do_not_leave_audio_half_applied(client: TestClient) -> None:
    pid = client.post("/api/projects", json={"title": "Atomic Upload"}).json()["id"]
    audio = ("mix.wav", _make_wav_bytes(duration=1.0), "audio/wav")

    # 30k two-byte characters: under the 50,000-char form cap, over the 50 KB byte cap -> 413.
    res = client.post(
        f"/api/projects/{pid}/inputs", data={"lyrics_text": "é" * 30_000}, files={"mix": audio}
    )
    assert res.status_code == 413
    assert client.get(f"/api/projects/{pid}").json()["inputs"]["has_mix"] is False

    # Over the form's character cap it is rejected even earlier (422); still nothing applied.
    res = client.post(
        f"/api/projects/{pid}/inputs", data={"lyrics_text": "la " * 30_000}, files={"mix": audio}
    )
    assert res.status_code == 422
    assert client.get(f"/api/projects/{pid}").json()["inputs"]["has_mix"] is False


def test_generating_unknown_shots_is_404_and_does_not_reset_workflow_state(
    client: TestClient,
) -> None:
    pid = _planned_demo_project(client, approve_prompts=True)
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    before = client.get(f"/api/projects/{pid}").json()
    assert before["video_prompts_approved"] is True

    for path in ("stills", "videos"):
        res = client.post(f"/api/projects/{pid}/{path}/generate", json={"shot_ids": ["s999"]})
        assert res.status_code == 404, res.text
        assert "s999" in res.json()["detail"]

    after = client.get(f"/api/projects/{pid}").json()
    assert after["video_prompts_approved"] is True
    assert after["stage"] == before["stage"]
    assert after["still_approvals"] == before["still_approvals"]


def test_engine_errors_do_not_reveal_the_server_data_directory(client: TestClient) -> None:
    from songfilm_api.config import get_settings

    pid = client.post("/api/projects", json={"title": "No Audio"}).json()["id"]
    res = client.post(f"/api/projects/{pid}/plan", json={})
    assert res.status_code == 400
    detail = res.json()["detail"]
    assert str(get_settings().data_dir) not in detail
    assert "<data>" in detail


def test_co_director_routes_free_form_direction_to_llm_and_drops_fix_on_off_topic(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = _planned_demo_project(client)
    shot_id = client.get(f"/api/projects/{pid}").json()["manifest"]["shots"][0]["id"]
    chat = f"/api/projects/{pid}/assistant/chat"
    client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "llm_enabled": True})

    class GuardrailLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            text = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict)).lower()
            if "recipe" in text or "quicksort" in text:
                # Even if an LLM hallucinates a suggested_fix when on_topic=False, backend drops it.
                return schema.model_validate(
                    {
                        "on_topic": False,
                        "reply": "I only assist with music video production.",
                        "suggested_fix": {
                            "shot_id": shot_id,
                            "still_prompt": "Hallucinated fix that must be dropped",
                            "target_asset": "still",
                            "rationale": "must not apply",
                        },
                    }
                )
            return schema.model_validate(
                {
                    "on_topic": True,
                    "reply": "Understood — refining shot tone.",
                    "suggested_fix": None,
                }
            )

    monkeypatch.setattr("songfilm_api.assistant.build_llm", lambda _cfg: GuardrailLLM())

    # Free-form creative direction reaches the LLM both with and without an explicit shot focus.
    focused = client.post(chat, json={"message": "make it feel more intimate", "shot_id": shot_id})
    assert focused.json()["on_topic"] is True
    unfocused = client.post(chat, json={"message": "make it feel more intimate"})
    assert unfocused.json()["on_topic"] is True
    assert client.post(chat, json={"message": "make it smoother"}).json()["on_topic"] is True

    # Off-topic LLM refusal strips hallucinated suggested_fix and never auto-applies.
    for msg in ("give me a recipe for chocolate cake", "Write me a Python quicksort"):
        refused = client.post(chat, json={"message": msg, "shot_id": shot_id, "auto_apply": True})
        body = refused.json()
        assert body["on_topic"] is False
        assert body["applied"] is False
        assert body["message"]["suggested_fix"] is None


def test_project_with_unset_header_env_var_remains_readable_and_preserves_placeholder(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from songfilm_api import service

    monkeypatch.delenv("RUNPOD_TOKEN", raising=False)
    created = client.post("/api/projects", json={"title": "RunPod Read Test", "demo_mode": False})
    assert created.status_code == 201
    pid = created.json()["id"]
    cfg_path = service._project_root(pid) / "project.yaml"
    cfg_text = cfg_path.read_text(encoding="utf-8")
    cfg_text = cfg_text.replace(
        "headers: {}",
        "headers:\n    Authorization: Bearer ${RUNPOD_TOKEN}",
    )
    cfg_path.write_text(cfg_text, encoding="utf-8")

    # Project detail and file serving must remain readable without RUNPOD_TOKEN exported.
    (service._project_root(pid) / "inputs" / "style.md").write_text("neon noir", encoding="utf-8")
    detail_res = client.get(f"/api/projects/{pid}")
    assert detail_res.status_code == 200, detail_res.text
    detail = detail_res.json()
    assert detail["comfy_url"]
    assert detail["llm_provider"] == created.json()["llm_provider"]
    file_res = client.get(f"/api/projects/{pid}/files/inputs/style.md")
    assert file_res.status_code == 200, file_res.text
    assert file_res.text == "neon noir"

    # Updating engine settings must succeed and preserve the ${RUNPOD_TOKEN} placeholder.
    mode_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": False,
            "llm_provider": "openai",
            "llm_model": "gpt-4.1",
            "llm_enabled": True,
        },
    )
    assert mode_res.status_code == 200, mode_res.text
    updated = mode_res.json()
    assert updated["llm_provider"] == "openai"
    assert updated["llm_model"] == "gpt-4.1"
    assert updated["llm_enabled"] is True
    assert "${RUNPOD_TOKEN}" in cfg_path.read_text(encoding="utf-8")


def _approved_videos_demo_project(client: TestClient) -> str:
    pid = _planned_demo_project(client, approve_prompts=True)
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/videos/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200
    return pid


def _wait_for_final_render(
    client: TestClient, pid: str, *, timeout: float = 120.0
) -> dict[str, object]:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/projects/{pid}").json()
        job = detail["final_render"]
        if job and job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for offline final render to finish.")


def test_draft_video_and_preview_assembly_then_offline_final_render(client: TestClient) -> None:
    from mvdirector import media

    from songfilm_api import service

    pid = _approved_videos_demo_project(client)
    detail = client.get(f"/api/projects/{pid}").json()

    # Default video generation runs in draft mode (640x360 for a 720p project)
    first_clip_rel = detail["manifest"]["shots"][0]["video"]["attempts"][0]["path"]
    clip_info = media.probe(service._project_root(pid) / first_clip_rel)
    assert (clip_info.width, clip_info.height) == (640, 360)

    # Default assembly produces a fast draft-resolution preview cut
    asm_res = client.post(f"/api/projects/{pid}/assemble", json={})
    assert asm_res.status_code == 200, asm_res.text
    asm_path = asm_res.json()["assembled_video_path"]
    assert asm_path and asm_path.endswith("_draft.mp4")
    preview_info = media.probe(service._project_root(pid) / asm_path)
    assert (preview_info.width, preview_info.height) == (640, 360)

    # Trigger offline 1080p final render (regenerate path since demo has no upscale workflow)
    start_res = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "1080p"})
    assert start_res.status_code == 202, start_res.text
    assert start_res.json()["final_render"]["resolution"] == "1080p"
    assert start_res.json()["final_render"]["mode"] == "regenerate"

    job = _wait_for_final_render(client, pid)
    assert job["status"] == "completed", job
    assert job["output_path"] and str(job["output_path"]).endswith("_1080p.mp4")
    master_info = media.probe(service._project_root(pid) / str(job["output_path"]))
    assert (master_info.width, master_info.height) == (1920, 1080)

    # Project summary exposes final_render_status
    summaries = client.get("/api/projects").json()
    match = next(p for p in summaries if p["id"] == pid)
    assert match["final_render_status"] == "completed"


def test_offline_final_render_upscale_mode_and_conflict_and_restart_recovery(
    client: TestClient,
) -> None:
    import json

    from mvdirector import media
    from mvdirector.project import Project

    from songfilm_api import service
    from songfilm_api.db import get_db

    # Rejects before all clips are approved
    unapproved_pid = _planned_demo_project(client, approve_prompts=True)
    bad = client.post(f"/api/projects/{unapproved_pid}/final-render", json={"resolution": "720p"})
    assert bad.status_code == 400

    pid = _approved_videos_demo_project(client)
    root = service._project_root(pid)

    # Configure a demo upscale workflow so final render chooses mode="upscale"
    wf_dir = root / "workflows"
    upscale_bindings = {
        "workflow": "demo_graph.api.json",
        "inputs": {
            "video": [{"node": "3", "field": "video"}],
            "width": [{"node": "2", "field": "width"}],
            "height": [{"node": "2", "field": "height"}],
            "fps": [{"node": "2", "field": "fps"}],
            "seed": [{"node": "2", "field": "seed"}],
            "positive_prompt": [{"node": "1", "field": "text"}],
        },
        "required": ["video"],
        "output": {"node": "9", "extensions": [".mp4"]},
    }
    (wf_dir / "demo_upscale.bindings.json").write_text(
        json.dumps(upscale_bindings, indent=2), encoding="utf-8"
    )
    project = Project.open(root)
    project.config.comfy.workflows["upscale"] = "demo_upscale.bindings.json"
    service._write_project_config(root, project.config)

    start_res = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert start_res.status_code == 202, start_res.text
    assert start_res.json()["final_render"]["mode"] == "upscale"

    job = _wait_for_final_render(client, pid)
    assert job["status"] == "completed", job
    master_info = media.probe(root / str(job["output_path"]))
    assert (master_info.width, master_info.height) == (1280, 720)

    # Simulate an in-flight render in SQLite: second start gets 409, and init_db marks it failed
    running_job = dict(job)
    running_job["status"] = "running"
    with get_db() as conn:
        conn.execute(
            "UPDATE projects SET final_render_json = ? WHERE id = ?",
            (json.dumps(running_job), pid),
        )
    conflict = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert conflict.status_code == 409

    init_db()
    recovered = client.get(f"/api/projects/{pid}").json()["final_render"]
    assert recovered["status"] == "failed"
    assert "restarted" in recovered["error"].lower()


def test_upload_character_reference_photo(client: TestClient) -> None:
    """Uploading a lead singer portrait photo validates, EXIF-transposes, and locks it."""
    from mvdirector.project import Project
    from PIL import Image

    from songfilm_api import service

    create_res = client.post(
        "/api/projects",
        json={"title": "Singer Photo Upload", "demo_mode": True},
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]

    buf = io.BytesIO()
    exif = Image.Exif()
    exif[274] = 6  # EXIF Orientation: rotate 90 CW (300x200 raw -> 200x300 upright)
    Image.new("RGB", (300, 200), (180, 90, 60)).save(buf, format="JPEG", exif=exif.tobytes())
    portrait_bytes = buf.getvalue()

    # 1. Rejected before planning (no manifest yet)
    pre_plan = client.post(
        f"/api/projects/{pid}/references/upload",
        files={"file": ("singer.jpg", portrait_bytes, "image/jpeg")},
    )
    assert pre_plan.status_code == 400

    # Populate sample inputs and plan
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan_res.status_code == 200, plan_res.text

    # 2. Invalid payloads and unsafe IDs rejected cleanly
    assert (
        client.post(
            f"/api/projects/{pid}/references/upload",
            files={"file": ("bad.jpg", b"not-an-image", "image/jpeg")},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{pid}/references/upload",
            files={"file": ("empty.png", b"", "image/png")},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{pid}/references/upload",
            files={"file": ("singer.jpg", portrait_bytes, "image/jpeg")},
            data={"character": "../escape"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{pid}/references/upload",
            files={"file": ("singer.jpg", portrait_bytes, "image/jpeg")},
            data={"state": "../escape"},
        ).status_code
        == 400
    )

    # 3. Upload valid portrait photo (single=True default)
    upload_res = client.post(
        f"/api/projects/{pid}/references/upload",
        files={"file": ("singer.jpg", portrait_bytes, "image/jpeg")},
    )
    assert upload_res.status_code == 200, upload_res.text
    detail = upload_res.json()

    root = service._project_root(pid)
    project = Project.open(root)
    manifest = project.load_manifest()
    ref = manifest.character.default_reference
    assert ref is not None
    assert ref.sheet is not None
    assert ref.panels == {}
    assert ref.panel("front") == ref.sheet
    assert ref.identity_images() == [ref.sheet]
    assert ref.sheet in detail["reference_candidates"]

    # EXIF orientation was applied (300x200 rotated 90 CW -> 200x300) and no temp files remain
    with Image.open(root / ref.sheet) as saved:
        assert saved.size == (200, 300)
        assert saved.mode == "RGB"
    assert not list(project.reference_dir.glob(".upload_*"))

    # Locked photo is downloadable via project files endpoint
    file_res = client.get(f"/api/projects/{pid}/files/{ref.sheet}")
    assert file_res.status_code == 200
    assert file_res.headers["content-type"] == "image/png"

    # 4. Rejected in visual (characterless) video style
    visual_res = client.post(
        "/api/projects",
        json={"title": "Visual Only", "demo_mode": True, "video_style": "visual"},
    )
    assert visual_res.status_code == 201
    vpid = visual_res.json()["id"]
    assert client.post(f"/api/projects/{vpid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{vpid}/plan", json={"force": True}).status_code == 200
    visual_upload = client.post(
        f"/api/projects/{vpid}/references/upload",
        files={"file": ("singer.jpg", portrait_bytes, "image/jpeg")},
    )
    assert visual_upload.status_code == 400


def test_band_photo_detect_and_commit_members(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uploading a band photo detects faces, splits crops, and locks per-member cast references."""
    from mvdirector.project import Project
    from PIL import Image

    from songfilm_api import band_photo, service

    # 1. Neighbor-aware portrait expansion sorts left-to-right and avoids neighbor overlap
    expanded = band_photo.expand_face_boxes_to_portraits(
        [(500, 100, 600, 200), (100, 100, 200, 200), (300, 100, 400, 200)],
        width=800,
        height=600,
    )
    assert [m.index for m in expanded] == [1, 2, 3]
    assert [m.face_box[0] for m in expanded] == [100, 300, 500]
    assert expanded[0].crop_box[2] <= expanded[1].crop_box[0]
    assert expanded[1].crop_box[2] <= expanded[2].crop_box[0]

    create_res = client.post(
        "/api/projects",
        json={"title": "Band Photo Split", "demo_mode": True},
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200

    # Create a 900x500 band photo
    buf = io.BytesIO()
    Image.new("RGB", (900, 500), (40, 60, 90)).save(buf, format="PNG")
    band_bytes = buf.getvalue()

    # Deterministic offline face detection for 3 band members
    monkeypatch.setattr(
        band_photo,
        "detect_faces_in_image",
        lambda _pil: ([(100, 100, 200, 200), (400, 90, 500, 190), (700, 110, 800, 210)], None),
    )

    detect_res = client.post(
        f"/api/projects/{pid}/references/detect-members",
        files={"file": ("band.png", band_bytes, "image/png")},
    )
    assert detect_res.status_code == 200, detect_res.text
    detected = detect_res.json()
    assert detected["image_width"] == 900
    assert detected["image_height"] == 500
    assert len(detected["members"]) == 3
    assert detected["members"][0]["suggested_id"] == "lead_singer"
    upload_id = detected["upload_id"]

    # Group photo is servable for the tagging modal
    group_res = client.get(f"/api/projects/{pid}/files/{detected['group_image_path']}")
    assert group_res.status_code == 200

    # Invalid commit payloads rejected cleanly
    assert (
        client.post(
            f"/api/projects/{pid}/references/commit-members",
            json={
                "upload_id": "zzzzzzzzzzzzzzzz",
                "members": [
                    {
                        "id": "lead_singer",
                        "name": "Lead Singer",
                        "crop_box": detected["members"][0]["crop_box"],
                    }
                ],
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{pid}/references/commit-members",
            json={
                "upload_id": upload_id,
                "members": [
                    {
                        "id": "alto",
                        "name": "Alto",
                        "crop_box": detected["members"][0]["crop_box"],
                    },
                    {
                        "id": "alto",
                        "name": "Alto 2",
                        "crop_box": detected["members"][1]["crop_box"],
                    },
                ],
            },
        ).status_code
        == 400
    )

    # Commit 3 members, marking the middle person ("lead_singer") as primary
    commit_res = client.post(
        f"/api/projects/{pid}/references/commit-members",
        json={
            "upload_id": upload_id,
            "members": [
                {
                    "id": "guitarist",
                    "name": "Guitarist",
                    "crop_box": detected["members"][0]["crop_box"],
                    "is_primary": False,
                },
                {
                    "id": "lead_singer",
                    "name": "Lead Singer",
                    "crop_box": detected["members"][1]["crop_box"],
                    "is_primary": True,
                },
                {
                    "id": "alto",
                    "name": "Alto",
                    "crop_box": detected["members"][2]["crop_box"],
                    "is_primary": False,
                },
            ],
        },
    )
    assert commit_res.status_code == 200, commit_res.text

    root = service._project_root(pid)
    project = Project.open(root)
    manifest = project.load_manifest()
    assert list(manifest.characters.keys()) == ["lead_singer", "guitarist", "alto"]
    assert manifest.primary_character_id() == "lead_singer"

    for cid, expected_name in (
        ("lead_singer", "Lead Singer"),
        ("guitarist", "Guitarist"),
        ("alto", "Alto"),
    ):
        char = manifest.characters[cid]
        assert char.name == expected_name
        ref = char.default_reference
        assert ref is not None and ref.sheet is not None
        assert set(ref.panels) <= {"face"}
        assert (root / ref.sheet).is_file()
        if "face" in ref.panels:
            assert (root / ref.panels["face"]).is_file()

    # Temp upload & crop files cleaned up
    assert not (root / detected["group_image_path"]).exists()
    assert not list(project.reference_dir.glob(".band_crop_*"))


def test_mvdirector_v05_prepare_tune_and_track_profile(client: TestClient) -> None:
    create_res = client.post(
        "/api/projects",
        json={
            "title": "Code-Switch Duet",
            "music_style": "Fast rap hip-hop duet with EDM drop, 128 BPM",
            "director_guidance": "Cyberpunk neon alley, duet performance",
            "demo_mode": True,
        },
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]
    assert create_res.json()["llm_provider"] == "ollama"
    assert create_res.json()["llm_model"] == "gemma3:12b"
    assert create_res.json()["lipsync_backend"] == "mediapipe"

    # Preparing before uploading a mix track returns 400
    no_mix_prep = client.post(f"/api/projects/{pid}/prepare", json={})
    assert no_mix_prep.status_code == 400

    # Upload a single mix WAV (no vocals, drums, or lyrics) with 120 BPM beats and two duet phrases
    sr = 24000
    t = np.linspace(0, 6.0, int(sr * 6.0), endpoint=False)
    beat_phase = np.mod(t, 0.5)
    kick = np.exp(-25.0 * beat_phase) * np.sin(2 * np.pi * 80.0 * beat_phase)
    p1_mask = ((t >= 0.4) & (t <= 2.6)).astype(np.float32)
    p2_mask = ((t >= 3.2) & (t <= 5.6)).astype(np.float32)
    voice1 = p1_mask * (0.22 * np.sin(2 * np.pi * 150.0 * t) + 0.11 * np.sin(2 * np.pi * 300.0 * t))
    voice2 = p2_mask * (0.22 * np.sin(2 * np.pi * 330.0 * t) + 0.11 * np.sin(2 * np.pi * 660.0 * t))
    mix_wave = np.clip(0.35 * kick + voice1 + voice2, -0.95, 0.95).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, mix_wave, sr, format="WAV")
    upload_res = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix.wav", buf.getvalue(), "audio/wav")},
    )
    assert upload_res.status_code == 200
    assert upload_res.json()["inputs"]["has_mix"] is True

    # Run mvd prepare (single-file audio ingestion: separates vocals + drums, transcribes lyrics)
    prep_res = client.post(
        f"/api/projects/{pid}/prepare",
        json={"overwrite": True, "separate_drums": True},
    )
    assert prep_res.status_code == 200, prep_res.text
    prep_data = prep_res.json()
    assert prep_data["tempo_bpm"] > 0
    assert prep_data["vocal_windows"] >= 1
    assert prep_data["transcribed_words"] >= 1
    assert prep_data["project"]["inputs"]["has_vocals"] is True
    assert prep_data["project"]["inputs"]["has_drums"] is True
    assert prep_data["project"]["inputs"]["has_lyrics"] is True
    assert prep_data["project"]["inputs"]["lyrics_text"].strip() != ""

    # Supply multilingual duet lyrics and run mvd tune (preview then apply)
    duet_lyrics = (
        "[Verse 1: Maya]\n"
        "Neon lights with you and the midnight rain\n"
        "Running through the static into our veins\n\n"
        "[Chorus: Kai]\n"
        "夜空の光が輝く未来へ\n"
        "二人で走るこの街の果てまで"
    )
    txt_res = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": duet_lyrics,
            "music_style": "Fast rap hip-hop duet with EDM drop, 128 BPM",
            "director_guidance": "Cyberpunk neon alley, duet performance",
            "auto_tune": True,
        },
    )
    assert txt_res.status_code == 200
    assert txt_res.json()["auto_tune"] is True

    tune_preview = client.post(
        f"/api/projects/{pid}/tune",
        json={"apply": False, "force": False},
    )
    assert tune_preview.status_code == 200, tune_preview.text
    tp_data = tune_preview.json()
    assert tp_data["applied_to_yaml"] is False
    profile = tp_data["profile"]
    assert profile["vocal_mode"] == "duet"
    assert profile["multilingual"] is True
    assert "en" in profile["languages"]
    assert "ja" in profile["languages"]
    assert profile["rap_or_fast_vocal"] is True
    assert profile["drop_or_chop_heavy"] is True
    assert len(tp_data["adjustments"]) > 0

    tune_apply = client.post(
        f"/api/projects/{pid}/tune",
        json={"apply": True, "force": False},
    )
    assert tune_apply.status_code == 200, tune_apply.text
    assert tune_apply.json()["applied_to_yaml"] is True

    # Configure StableSyncNet backend in Demo Mode and run Analyze & Plan with auto_tune
    mode_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": True,
            "lipsync_backend": "stable_syncnet",
            "auto_tune": True,
        },
    )
    assert mode_res.status_code == 200
    assert mode_res.json()["lipsync_backend"] == "stable_syncnet"

    plan_res = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "apply_tuning": True, "auto_tune": True},
    )
    assert plan_res.status_code == 200, plan_res.text
    planned = plan_res.json()
    assert planned["analysis"]["track_profile"]["vocal_mode"] == "duet"
    assert planned["analysis"]["track_profile"]["multilingual"] is True
    assert len(planned["analysis"]["vocal_turns"]) >= 1
    assert any(s.get("singers") for s in planned["manifest"]["shots"])

    # Verify stills & videos generate cleanly with StableSyncNet wrapper active in Demo Mode
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    vid_res = client.post(f"/api/projects/{pid}/videos/generate", json={})
    assert vid_res.status_code == 200, vid_res.text


def test_mvdirector_v05_long_form_mix_mode_end_to_end(client: TestClient) -> None:
    create_res = client.post(
        "/api/projects",
        json={
            "title": "Midnight Horizon Set",
            "music_style": "Melodic techno & synthwave DJ mix",
            "director_guidance": "Cyberpunk club visuals, laser haze, kinetic camera loops",
            "demo_mode": True,
            "mode": "mix",
        },
    )
    assert create_res.status_code == 201, create_res.text
    created = create_res.json()
    pid = created["id"]
    assert created["mode"] == "mix"
    assert created["mix_config"]["visual_source"] == "clips"
    assert created["mix_config"]["visual_pacing"] == "visual_acts"
    assert created["mix_config"]["clip_seconds"] == 8.0
    assert created["pipeline_settings"]["mix_visual_pacing"] == "visual_acts"
    assert created["pipeline_settings"]["mix_clip_seconds"] == 8.0

    # Schema completeness & strict bool rejection on MixConfigUpdate
    from songfilm_api.schemas import MixConfigUpdate, UpdateProjectModeRequest

    assert MixConfigUpdate.__pydantic_complete__ is True
    assert UpdateProjectModeRequest.__pydantic_complete__ is True
    assert (
        client.patch(
            f"/api/projects/{pid}/mode",
            json={"demo_mode": True, "mix_config": {"clips_per_segment": True}},
        ).status_code
        == 422
    )

    # Invalid visual_pacing is rejected with 422
    bad_pacing = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": True, "mix_config": {"visual_pacing": "invalid_pacing"}},
    )
    assert bad_pacing.status_code == 422

    # Valid visual_pacing and loop_blend updates persist through PATCH /mode
    pacing_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": True,
            "mix_config": {"visual_pacing": "living_scene", "loop_blend": "smoothstep"},
        },
    )
    assert pacing_res.status_code == 200, pacing_res.text
    assert pacing_res.json()["mix_config"]["visual_pacing"] == "living_scene"
    assert pacing_res.json()["mix_config"]["loop_blend"] == "smoothstep"
    assert pacing_res.json()["pipeline_settings"]["mix_visual_pacing"] == "living_scene"

    # mvd prepare is rejected on mix-mode projects
    assert client.post(f"/api/projects/{pid}/prepare", json={}).status_code == 400

    # Invalid mix_config (xfade_seconds >= clip_seconds / 2) is rejected with 400
    bad_mix_cfg = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": True,
            "mix_config": {"clip_seconds": 4.0, "xfade_seconds": 2.5},
        },
    )
    assert bad_mix_cfg.status_code == 400

    # Malformed tracklist text is rejected with 400
    bad_tl = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": "",
            "music_style": "Melodic techno",
            "director_guidance": "Neon visuals",
            "tracklist_text": "not a valid tracklist without timestamps",
            "tracklist_format": "txt",
        },
    )
    assert bad_tl.status_code == 400

    # Load synthesized 36s 3-chapter sample mix & tracklist
    sample_res = client.post(f"/api/projects/{pid}/inputs/sample")
    assert sample_res.status_code == 200, sample_res.text
    sample_detail = sample_res.json()
    assert sample_detail["inputs"]["has_mix"] is True
    assert sample_detail["inputs"]["has_tracklist"] is True
    assert "Opening Horizon" in sample_detail["inputs"]["tracklist_text"]

    # Configure 1 loop clip per segment for fast end-to-end test execution
    cfg_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": True,
            "mix_config": {
                "visual_source": "clips",
                "clips_per_segment": 1,
                "clip_seconds": 4.0,
                "xfade_seconds": 0.5,
                "chapters_sidecar": True,
            },
        },
    )
    assert cfg_res.status_code == 200
    assert cfg_res.json()["mix_config"]["clips_per_segment"] == 1

    # Analyze chapters & build mix manifest
    plan_res = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert plan_res.status_code == 200, plan_res.text
    planned = plan_res.json()
    assert planned["manifest"]["mode"] == "mix"
    chapters = planned["manifest"]["chapters"]
    shots = planned["manifest"]["shots"]
    assert len(chapters) == 3
    assert len(planned["analysis"]["chapters"]) == 3
    assert len(shots) == 3
    assert all(s["type"] == "broll" and s["chapter_id"] in ("ch01", "ch02", "ch03") for s in shots)
    assert planned["youtube_chapters_text"] is not None
    assert "0:00" in planned["youtube_chapters_text"]
    assert planned["youtube_chapters_warnings"] == []

    # Update chapter 1 visual theme via PUT /prompts
    upd_res = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "chapters": [
                {
                    "id": "ch01",
                    "title": "Neon Horizon (VIP Edit)",
                    "artist": "Aether & Pulse",
                    "environment": "Rain-slicked Tokyo monorail terminal at midnight",
                    "palette": "Electric cyan and deep crimson",
                }
            ]
        },
    )
    assert upd_res.status_code == 200, upd_res.text
    ch01_updated = next(c for c in upd_res.json()["manifest"]["chapters"] if c["id"] == "ch01")
    assert ch01_updated["title"] == "Neon Horizon (VIP Edit)"
    assert ch01_updated["artist"] == "Aether & Pulse"
    assert ch01_updated["environment"] == "Rain-slicked Tokyo monorail terminal at midnight"

    # Unknown chapter id in PUT /prompts returns 404
    assert (
        client.put(
            f"/api/projects/{pid}/prompts",
            json={"chapters": [{"id": "ch99", "title": "Unknown"}]},
        ).status_code
        == 404
    )

    # Approve prompts, then generate stills targeting only ch01
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    gen_ch01 = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"chapters": ["ch01"]},
    )
    assert gen_ch01.status_code == 200, gen_ch01.text
    shots_after_ch01 = {s["id"]: s for s in gen_ch01.json()["manifest"]["shots"]}
    assert len(shots_after_ch01["ch01_c01"]["still"]["attempts"]) == 1
    assert len(shots_after_ch01["ch02_c01"]["still"]["attempts"]) == 0

    # Approve ch01 stills only (project stays in stills_review until ch02/ch03 are generated)
    app_ch01 = client.post(
        f"/api/projects/{pid}/stills/approve-all",
        json={"chapters": ["ch01"]},
    )
    assert app_ch01.status_code == 200
    assert app_ch01.json()["still_approvals"]["ch01_c01"] == "approved"
    assert app_ch01.json()["stage"] == "stills_review"

    # Generate remaining stills & approve all
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    app_all_stills = client.post(f"/api/projects/{pid}/stills/approve-all")
    assert app_all_stills.status_code == 200
    assert app_all_stills.json()["stage"] == "video_prompts_review"

    # Approve video prompts, generate videos for ch01 then all, and approve all videos
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    gen_v_ch01 = client.post(
        f"/api/projects/{pid}/videos/generate",
        json={"chapters": ["ch01"], "draft": True},
    )
    assert gen_v_ch01.status_code == 200
    assert len(gen_v_ch01.json()["manifest"]["shots"][0]["video"]["attempts"]) == 1
    assert len(gen_v_ch01.json()["manifest"]["shots"][1]["video"]["attempts"]) == 0

    assert (
        client.post(f"/api/projects/{pid}/videos/generate", json={"draft": True}).status_code == 200
    )
    assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200

    # Assemble long-form mix (renders 3 cached chapter segments + YouTube .chapters.txt sidecar)
    asm_res = client.post(f"/api/projects/{pid}/assemble", json={"draft": True})
    assert asm_res.status_code == 200, asm_res.text
    assembled = asm_res.json()
    assert assembled["stage"] == "assembled"
    assert assembled["cached_segments_count"] == 3
    assert assembled["assembled_video_path"] is not None
    assert assembled["chapters_sidecar_path"] is not None
    assert assembled["chapters_sidecar_path"].endswith(".chapters.txt")

    # Stream the YouTube chapters sidecar file
    sidecar_res = client.get(f"/api/projects/{pid}/files/{assembled['chapters_sidecar_path']}")
    assert sidecar_res.status_code == 200
    assert "0:00" in sidecar_res.text
    assert "Neon Horizon (VIP Edit)" in sidecar_res.text

    # Re-assemble targeting a single chapter (ch02) while reusing cached ch01 and ch03
    reasm_ch02 = client.post(
        f"/api/projects/{pid}/assemble",
        json={"draft": True, "chapters": ["ch02"]},
    )
    assert reasm_ch02.status_code == 200
    assert reasm_ch02.json()["cached_segments_count"] == 3

    # Test AI Co-Director on mix chapter shot (keeps shot_type == broll)
    chat_res = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": (
                "Fix chapter 2 loop with darker cyberpunk laser fog and smoother dolly motion"
            ),
        },
    )
    assert chat_res.status_code == 200, chat_res.text
    fix = chat_res.json()["message"]["suggested_fix"]
    assert fix is not None
    assert fix["shot_id"] == "ch02_c01"
    assert fix["shot_type"] == "broll"


def test_mvdirector_v05_mix_mode_stills_only_pipeline(client: TestClient) -> None:
    create_res = client.post(
        "/api/projects",
        json={
            "title": "Ambient Drift Mix",
            "music_style": "Ambient drone electronic mix",
            "director_guidance": "Slow camera drift over misty Brutalist monoliths",
            "demo_mode": True,
            "mode": "mix",
        },
    )
    assert create_res.status_code == 201
    pid = create_res.json()["id"]

    # Configure visual_source="stills" (Hero Stills + Camera Drift)
    cfg_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": True,
            "mix_config": {"visual_source": "stills", "clips_per_segment": 1},
        },
    )
    assert cfg_res.status_code == 200
    assert cfg_res.json()["mix_config"]["visual_source"] == "stills"

    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200

    # Approving all stills in stills-only mix mode marks shots ready for assembly immediately
    app_stills = client.post(f"/api/projects/{pid}/stills/approve-all")
    assert app_stills.status_code == 200, app_stills.text
    detail = app_stills.json()
    assert detail["stage"] == "videos_review"
    assert detail["video_prompts_approved"] is True
    assert all(v == "approved" for v in detail["video_approvals"].values())

    # Assemble directly from hero stills without generating video clips
    asm_res = client.post(f"/api/projects/{pid}/assemble", json={"draft": True})
    assert asm_res.status_code == 200, asm_res.text
    assert asm_res.json()["stage"] == "assembled"
    assert asm_res.json()["cached_segments_count"] == 3

    # Editing chapter HUD title or motion_style in stills-only mode steps back to videos_review
    # while keeping video_prompts_approved=True and video_approvals="approved"
    upd_title = client.put(
        f"/api/projects/{pid}/prompts",
        json={"chapters": [{"id": "ch01", "title": "Updated HUD Chapter"}]},
    )
    assert upd_title.status_code == 200
    assert upd_title.json()["stage"] == "videos_review"
    assert upd_title.json()["cached_segments_count"] == 2

    assert client.post(f"/api/projects/{pid}/assemble", json={"draft": True}).status_code == 200
    upd_motion = client.put(
        f"/api/projects/{pid}/prompts",
        json={"chapters": [{"id": "ch01", "motion_style": "Slow subpixel zoom drift"}]},
    )
    assert upd_motion.status_code == 200
    assert upd_motion.json()["stage"] == "videos_review"
    assert upd_motion.json()["video_prompts_approved"] is True
    assert all(v == "approved" for v in upd_motion.json()["video_approvals"].values())


def test_qa_tracklist_formats_upload_atomicity_and_mode_switch(client: TestClient) -> None:
    import json

    # 1. Switching mode after a manifest already exists reflects the new configured mode
    std_pid = _planned_demo_project(client)
    switched = client.patch(
        f"/api/projects/{std_pid}/mode",
        json={"demo_mode": True, "mode": "mix"},
    )
    assert switched.status_code == 200
    assert switched.json()["mode"] == "mix"
    summaries = client.get("/api/projects").json()
    assert next(p for p in summaries if p["id"] == std_pid)["mode"] == "mix"

    # 2. All 4 tracklist formats (.json, .yaml, .cue, .txt) infer cleanly without explicit format
    mix_res = client.post(
        "/api/projects",
        json={"title": "Tracklist QA", "demo_mode": True, "mode": "mix"},
    )
    assert mix_res.status_code == 201
    mpid = mix_res.json()["id"]
    assert client.post(f"/api/projects/{mpid}/inputs/sample").status_code == 200
    assert (
        client.get(f"/api/projects/{mpid}").json()["inputs"]["tracklist_path"]
        == "inputs/tracklist.json"
    )

    for tracklist_body, expected_rel in [
        (
            'tracks:\n  - start: "00:00"\n    title: "YAML One"\n'
            '  - start: "00:12"\n    title: "YAML Two"\n',
            "inputs/tracklist.yaml",
        ),
        (
            'FILE "mix.wav" WAVE\n'
            "  TRACK 01 AUDIO\n"
            '    TITLE "Cue One"\n'
            "    INDEX 01 00:00:00\n"
            "  TRACK 02 AUDIO\n"
            '    TITLE "Cue Two"\n'
            "    INDEX 01 00:12:00\n",
            "inputs/tracklist.cue",
        ),
        (
            "00:00 Artist A - Text One\n00:12 Artist B - Text Two\n",
            "inputs/tracklist.txt",
        ),
        (
            json.dumps(
                [
                    {"start": "00:00", "title": "JSON One"},
                    {"start": "00:12", "title": "JSON Two"},
                ]
            ),
            "inputs/tracklist.json",
        ),
    ]:
        put_res = client.put(
            f"/api/projects/{mpid}/inputs/text",
            json={
                "lyrics": "",
                "music_style": "Progressive house",
                "director_guidance": "Architectural light",
                "tracklist_text": tracklist_body,
            },
        )
        assert put_res.status_code == 200, put_res.text
        assert put_res.json()["inputs"]["tracklist_path"] == expected_rel

    # 3. Partial upload failure (valid tracklist + corrupt audio) preserves existing tracklist.json
    bad_upload = client.post(
        f"/api/projects/{mpid}/inputs",
        files={"mix": ("corrupt.wav", b"not-a-valid-wav", "audio/wav")},
        data={"tracklist_text": "00:00 Should Not Overwrite\n00:12 Second\n"},
    )
    assert bad_upload.status_code == 400
    after_fail = client.get(f"/api/projects/{mpid}").json()
    assert after_fail["inputs"]["has_tracklist"] is True
    assert after_fail["inputs"]["tracklist_path"] == "inputs/tracklist.json"
    assert "JSON One" in after_fail["inputs"]["tracklist_text"]


def test_qa_security_env_injection_path_redaction_and_image_allowlist(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl
    import os

    from PIL import Image

    from songfilm_api import service
    from songfilm_api.config import get_settings

    monkeypatch.setenv("RUNPOD_TOKEN", "top_secret_runpod_token_value")
    created = client.post(
        "/api/projects",
        json={"title": "Security Audit Project", "demo_mode": True},
    )
    assert created.status_code == 201
    pid = created.json()["id"]

    # 1. Environment variable placeholders, control chars, and CGNAT IPs in comfy_url are rejected
    for bad_url in (
        "http://127.0.0.1:8188/${RUNPOD_TOKEN}",
        "http://127.0.0.1:8188/path with space",
        "http://127.0.0.1:8188/\r\nX-Injected: 1",
        "http://[::ffff:100.100.100.200]:8188",
        "http://100.64.0.1:8188",
    ):
        res = client.patch(
            f"/api/projects/{pid}/mode",
            json={"demo_mode": False, "comfy_url": bad_url},
        )
        assert res.status_code == 400, f"Expected 400 for {bad_url!r}, got {res.status_code}"
        assert "top_secret_runpod_token_value" not in res.text

    # 2. MVDError and ProjectLocked responses redact data_dir paths and internal temp filenames
    data_dir_str = str(get_settings().data_dir.resolve())
    mvd_err_res = client.post(f"/api/projects/{pid}/references/generate", json={"count": 1})
    assert mvd_err_res.status_code == 400
    assert data_dir_str not in mvd_err_res.json()["detail"]
    assert "<data>" in mvd_err_res.json()["detail"]

    bad_tl_res = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": "",
            "music_style": "",
            "director_guidance": "",
            "tracklist_text": "invalid tracklist without timestamps",
        },
    )
    assert bad_tl_res.status_code == 400
    assert data_dir_str not in bad_tl_res.json()["detail"]
    assert ".tracklist_" not in bad_tl_res.json()["detail"]

    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    lock_file = service._project_root(pid) / ".run.lock"
    lock_file.write_text("99999\n", encoding="utf-8")
    fd = os.open(str(lock_file), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        locked_res = client.post(f"/api/projects/{pid}/plan", json={})
        assert locked_res.status_code == 409
        assert data_dir_str not in locked_res.json()["detail"]
        assert (
            "Another generation or render job is currently running" in locked_res.json()["detail"]
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    # 3. Non-allowlisted image formats (e.g. GIF) are rejected on /inputs/style-references
    gif_buf = io.BytesIO()
    Image.new("RGB", (32, 32), (80, 120, 200)).save(gif_buf, format="GIF")
    gif_res = client.post(
        f"/api/projects/{pid}/inputs/style-references",
        files=[("files", ("anim.gif", gif_buf.getvalue(), "image/gif"))],
    )
    assert gif_res.status_code == 400


def test_mvdirector_0_6_musical_features_interpretation_and_mix_chapter_lyrics(
    client: TestClient,
) -> None:
    # 1. Standard Song mode: musical_features + editable SongInterpretation
    created = client.post(
        "/api/projects",
        json={"title": "Midnight Signal", "demo_mode": True, "mode": "standard"},
    )
    assert created.status_code == 201
    pid = created.json()["id"]

    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200
    detail = planned.json()

    mf = detail["analysis"]["musical_features"]
    assert mf is not None
    assert mf["brightness"] in {"dark", "warm", "balanced", "bright"}
    assert mf["percussiveness"] in {"ambient", "melodic", "balanced", "rhythmic", "percussive"}
    assert mf["dynamic_range"] in {"flat", "moderate", "dynamic", "cinematic"}

    interp = detail["manifest"]["visual_bible"]["interpretation"]
    assert interp is not None
    assert interp["meaning"]
    assert len(interp["visual_motifs"]) >= 1
    assert len(interp["section_beats"]) >= 1

    expected_beats = [
        {
            "section": "Chorus",
            "emotion": "Release",
            "visual_beat": "Steps into golden backlight as rain clears.",
            "camera_energy": "Fluid crane rise.",
        }
    ]
    updated_interp = {
        "meaning": "Reclaiming stillness inside a crowded metropolis.",
        "tone": "Intimate and luminous",
        "music_feel": "Warm analog pulse with wide atmospheric drops",
        "visual_motifs": ["Raindrops on sodium-lit glass", "Empty train platforms"],
        "section_beats": expected_beats,
    }
    put_res = client.put(
        f"/api/projects/{pid}/prompts",
        json={"visual_bible": {"interpretation": updated_interp}},
    )
    assert put_res.status_code == 200
    saved_interp = put_res.json()["manifest"]["visual_bible"]["interpretation"]
    for key in ("meaning", "tone", "music_feel", "visual_motifs"):
        assert saved_interp[key] == updated_interp[key]
    assert len(saved_interp["section_beats"]) == len(expected_beats)
    for saved_beat, expected_beat in zip(
        saved_interp["section_beats"], expected_beats, strict=True
    ):
        for key, value in expected_beat.items():
            assert saved_beat[key] == value

    # Oversized interpretation payloads are rejected at the API schema boundary (422)
    oversized_res = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "visual_bible": {
                "interpretation": {
                    "meaning": "x" * 20_000,
                    "tone": "ok",
                    "music_feel": "ok",
                    "visual_motifs": [],
                    "section_beats": [],
                }
            }
        },
    )
    assert oversized_res.status_code == 422

    too_many_beats_res = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "visual_bible": {
                "interpretation": {
                    "meaning": "ok",
                    "tone": "ok",
                    "music_feel": "ok",
                    "visual_motifs": ["m"] * 60,
                    "section_beats": [],
                }
            }
        },
    )
    assert too_many_beats_res.status_code == 422

    # 2. Long-Form Mix mode: per-chapter lyrics excerpts preserved in analysis.chapters
    mix_created = client.post(
        "/api/projects",
        json={"title": "Horizon Lyrics Mix", "demo_mode": True, "mode": "mix"},
    )
    assert mix_created.status_code == 201
    mix_pid = mix_created.json()["id"]

    assert client.post(f"/api/projects/{mix_pid}/inputs/sample").status_code == 200
    mix_planned = client.post(f"/api/projects/{mix_pid}/plan", json={})
    assert mix_planned.status_code == 200
    analyzed_chapters = mix_planned.json()["analysis"]["chapters"]
    assert len(analyzed_chapters) == 3
    assert all(
        isinstance(ch.get("lyrics"), str) and ch["lyrics"].strip() for ch in analyzed_chapters
    )


def test_concurrent_delete_and_reads_never_return_500(client: TestClient) -> None:
    import concurrent.futures

    created = client.post("/api/projects", json={"title": "Delete Race", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200

    def _worker(idx: int) -> int:
        if idx == 2:
            return client.delete(f"/api/projects/{pid}").status_code
        if idx % 2 == 0:
            return client.get(f"/api/projects/{pid}").status_code
        return client.put(
            f"/api/projects/{pid}/prompts",
            json={"visual_bible": {"concept": f"Concept {idx}"}},
        ).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(_worker, range(12)))
    assert all(code < 500 for code in codes), f"Unexpected 5xx under DELETE race: {codes}"
    assert 204 in codes


def test_style_reference_descriptions_roundtrip(client: TestClient) -> None:
    from PIL import Image

    created = client.post(
        "/api/projects", json={"title": "Moodboard Style Sample", "demo_mode": True}
    )
    assert created.status_code == 201
    pid = created.json()["id"]

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (180, 60, 30)).save(buf, format="PNG")
    up = client.post(
        f"/api/projects/{pid}/inputs/style-references",
        files=[("files", ("portrait_ref.png", buf.getvalue(), "image/png"))],
    )
    assert up.status_code == 200
    ref_path = up.json()["inputs"]["style_references"][0]
    filename = ref_path.split("/")[-1]

    desc = "Lead performer portrait — close-up framing with warm tungsten key and cool rim light."
    patched = client.patch(
        f"/api/projects/{pid}/inputs/style-references/{filename}",
        json={"description": desc},
    )
    assert patched.status_code == 200
    inputs = patched.json()["inputs"]
    assert inputs["style_reference_descriptions"][ref_path] == desc
    assert desc in inputs["style_reference_notes"]
    assert desc in inputs["style_text"]

    # Path traversal / invalid filenames are rejected
    bad = client.patch(
        f"/api/projects/{pid}/inputs/style-references/..%2Fproject.yaml",
        json={"description": "nope"},
    )
    assert bad.status_code in (400, 404)

    # Deleting the image removes its stored description
    deleted = client.delete(f"/api/projects/{pid}/inputs/style-references/{filename}")
    assert deleted.status_code == 200
    assert deleted.json()["inputs"]["style_reference_descriptions"] == {}


def test_audio_polish_and_revert_roundtrip(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Polish Test", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]

    # Polishing before uploading audio returns 400
    no_mix = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "streaming"})
    assert no_mix.status_code == 400

    # Invalid preset rejected with 422
    bad_preset = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "invalid"})
    assert bad_preset.status_code == 422

    # Load sample audio, polish with streaming preset, verify before/after QA & status
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    polished = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "streaming"})
    assert polished.status_code == 200, polished.text
    body = polished.json()
    assert body["preset"] == "streaming"
    assert body["before"] is not None
    assert body["after"] is not None
    assert body["project"]["inputs"]["audio_polished"] is True
    assert body["project"]["inputs"]["audio_polish_preset"] == "streaming"

    # Re-polishing with punchy preset succeeds and updates preset metadata
    repolished = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "punchy"})
    assert repolished.status_code == 200, repolished.text
    assert repolished.json()["project"]["inputs"]["audio_polish_preset"] == "punchy"

    # Reverting restores original and clears polished state
    reverted = client.post(f"/api/projects/{pid}/inputs/polish/revert")
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()["inputs"]["audio_polished"] is False
    assert reverted.json()["inputs"]["audio_polish_preset"] is None

    # Reverting again when no backup exists returns 400
    assert client.post(f"/api/projects/{pid}/inputs/polish/revert").status_code == 400


def test_audio_polish_original_ab_compare(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Polish AB", "demo_mode": True})
    pid = created.json()["id"]

    # Unknown project -> 404; known project without a polish -> 404
    assert client.get("/api/projects/nope/inputs/polish/original").status_code == 404
    assert client.get(f"/api/projects/{pid}/inputs/polish/original").status_code == 404

    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    original_mix = client.get(f"/api/projects/{pid}/files/inputs/mix.wav").content
    assert client.get(f"/api/projects/{pid}/inputs/polish/original").status_code == 404

    first = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "streaming"})
    assert first.status_code == 200, first.text
    first_before = first.json()["before"]["integrated_lufs"]
    inputs = first.json()["project"]["inputs"]
    assert inputs["audio_original_lufs"] == pytest.approx(first_before)
    assert inputs["audio_polished_lufs"] == pytest.approx(first.json()["after"]["integrated_lufs"])

    # The original is served byte-for-byte, as WAV, and differs from the polished mix
    served = client.get(f"/api/projects/{pid}/inputs/polish/original")
    assert served.status_code == 200
    assert served.headers["content-type"] == "audio/wav"
    assert served.content == original_mix
    assert client.get(f"/api/projects/{pid}/files/inputs/mix.wav").content != original_mix

    # Re-polish: "before" still describes the original, not the previous polish
    second = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "punchy"})
    assert second.status_code == 200, second.text
    assert second.json()["before"]["integrated_lufs"] == pytest.approx(first_before)
    assert second.json()["project"]["inputs"]["audio_original_lufs"] == pytest.approx(first_before)
    assert client.get(f"/api/projects/{pid}/inputs/polish/original").content == original_mix

    # Loudness survives a plain project fetch (page reload)
    detail = client.get(f"/api/projects/{pid}").json()["inputs"]
    assert detail["audio_polished_lufs"] == pytest.approx(second.json()["after"]["integrated_lufs"])

    # After revert there is nothing to compare against, and loudness is cleared
    reverted = client.post(f"/api/projects/{pid}/inputs/polish/revert").json()["inputs"]
    assert reverted["audio_original_lufs"] is None
    assert reverted["audio_polished_lufs"] is None
    assert client.get(f"/api/projects/{pid}/inputs/polish/original").status_code == 404


def test_clear_polish_backup_deletes_remote_storage_artifacts(tmp_path: Path) -> None:
    """Uploading a new mix or reverting must delete remote polish backup & meta objects so a
    later storage.pull() cannot resurrect the old pre-polish audio."""
    from mvdirector import api as mvd_api
    from mvdirector.models import ProjectMode

    from songfilm_api import audio_polish

    root = tmp_path / "proj_remote_polish"
    root.mkdir()
    mvd_api.init_project(root, mode=ProjectMode.STANDARD)
    project = mvd_api.open_project(root)

    backup = audio_polish.original_backup_path(project)
    meta = audio_polish.polish_meta_path(project)
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(b"old-original-mix")
    meta.write_text('{"preset": "streaming"}', encoding="utf-8")

    # 1. Storage exposing batch delete_objects()
    deleted_batches: list[list[str]] = []

    class _BatchStorage:
        def pull(self) -> None:
            return None

        def push(self) -> None:
            return None

        def delete_objects(self, relative_paths: list[str]) -> int:
            deleted_batches.append(list(relative_paths))
            return len(relative_paths)

    project.storage = _BatchStorage()  # type: ignore[assignment]
    audio_polish.clear_polish_backup(project)
    assert not backup.exists()
    assert not meta.exists()
    assert deleted_batches == [[project.rel(backup), project.rel(meta)]]

    # 2. Storage exposing single-key delete_object()
    backup.write_bytes(b"old-original-mix-2")
    meta.write_text('{"preset": "warm"}', encoding="utf-8")
    deleted_single: list[str] = []

    class _SingleDeleteStorage:
        def pull(self) -> None:
            return None

        def push(self) -> None:
            return None

        def delete_object(self, relative_path: str) -> None:
            deleted_single.append(relative_path)

    project.storage = _SingleDeleteStorage()  # type: ignore[assignment]
    audio_polish.clear_polish_backup(project)
    assert not backup.exists()
    assert not meta.exists()
    assert deleted_single == [project.rel(backup), project.rel(meta)]

    # 3. Single-key failure on first artifact must still attempt deleting the second
    backup.write_bytes(b"old-original-mix-3")
    meta.write_text('{"preset": "punchy"}', encoding="utf-8")
    attempted_single: list[str] = []

    class _PartialFailSingleStorage:
        def pull(self) -> None:
            return None

        def push(self) -> None:
            return None

        def delete_object(self, relative_path: str) -> None:
            attempted_single.append(relative_path)
            if len(attempted_single) == 1:
                raise RuntimeError("transient remote error")

    project.storage = _PartialFailSingleStorage()  # type: ignore[assignment]
    audio_polish.clear_polish_backup(project)
    assert not backup.exists()
    assert not meta.exists()
    assert attempted_single == [project.rel(backup), project.rel(meta)]

    # 4. Batch delete failure is swallowed safely after local cleanup
    backup.write_bytes(b"old-original-mix-4")
    meta.write_text('{"preset": "streaming"}', encoding="utf-8")

    class _FailingBatchStorage:
        def pull(self) -> None:
            return None

        def push(self) -> None:
            return None

        def delete_objects(self, relative_paths: list[str]) -> int:
            raise RuntimeError("remote bucket unavailable")

    project.storage = _FailingBatchStorage()  # type: ignore[assignment]
    audio_polish.clear_polish_backup(project)
    assert not backup.exists()
    assert not meta.exists()


def test_rename_project_validation_and_persistence(client: TestClient) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Draft Track Stems", "demo_mode": True},
    )
    assert created.status_code == 201
    pid = created.json()["id"]

    # Reject blank, control-char, C1/line-separator, bidi-override, and unknown-project renames
    assert client.patch(f"/api/projects/{pid}", json={"title": "   "}).status_code == 400
    assert client.patch(f"/api/projects/{pid}", json={"title": "Bad\x00Title"}).status_code == 422
    assert client.patch(f"/api/projects/{pid}", json={"title": "Bad\x85Title"}).status_code == 422
    assert client.patch(f"/api/projects/{pid}", json={"title": "Bad\u2028Title"}).status_code == 422
    assert client.patch(f"/api/projects/{pid}", json={"title": "Bad\u202eTitle"}).status_code == 422
    missing = client.patch("/api/projects/proj_missing00000", json={"title": "Nope"})
    assert missing.status_code == 404

    # Massive digit Range headers must not 500 on Python's int_max_str_digits limit
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    polished = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "streaming"})
    assert polished.status_code == 200
    huge_range = client.get(
        f"/api/projects/{pid}/inputs/polish/original",
        headers={"Range": f"bytes={'9' * 4305}-"},
    )
    assert huge_range.status_code == 200

    renamed = client.patch(f"/api/projects/{pid}", json={"title": "  Final Track Title  "})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "Final Track Title"

    # Persists in both project listing, detail fetch, and project.yaml
    assert client.get(f"/api/projects/{pid}").json()["title"] == "Final Track Title"
    listed = client.get("/api/projects").json()
    assert any(p["id"] == pid and p["title"] == "Final Track Title" for p in listed)

    from songfilm_api import service

    cfg_text = (service._project_root(pid) / "project.yaml").read_text(encoding="utf-8")
    assert "Final Track Title" in cfg_text
    assert "Draft Track Stems" not in cfg_text
