# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for S2: Studio pass-throughs, ComfyProviderResolver shot_class seam,
canary test shot, driving_video + lock_mouth, workflow overrides, 21:9 letterbox bars,
and turnaround QC metadata.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.provider import ComfyEndpointProvider
from mvdirector.media import MediaInfo
from mvdirector.models import AssetStatus, Framing, ReferenceSet, ShotType
from mvdirector.project import Project

from songfilm_api import service
from songfilm_api.demo import DemoComfyProvider
from songfilm_api.extensions import (
    RequestContext,
    SongFilmExtensions,
    WorkloadKind,
    set_extensions,
)


def _create_planned_project(client: TestClient, *, demo_mode: bool = True) -> dict[str, Any]:
    created = client.post(
        "/api/projects",
        json={
            "title": "S2 Pass-Through Studio",
            "music_style": "Synthwave, 120 BPM",
            "director_guidance": "Neon rooftop choreography",
            "demo_mode": demo_mode,
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan_res.status_code == 200, plan_res.text
    return plan_res.json()


def _make_tiny_mp4(dest: Path, duration: float = 1.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:s=128x128:r=24:d={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(dest),
        ],
        check=True,
        capture_output=True,
    )
    return dest


def test_default_reference_background_layout_and_letterbox_settings(client: TestClient) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    ps = proj["pipeline_settings"]
    assert ps["reference_background"] == "white"
    assert ps["reference_layout"] == "row"
    assert ps["letterbox_aspect"] == "none"

    patch_res = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "reference_background": "grey",
            "reference_layout": "headless_3panel",
            "letterbox_aspect": "21:9",
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    updated_ps = patch_res.json()["pipeline_settings"]
    assert updated_ps["reference_background"] == "grey"
    assert updated_ps["reference_layout"] == "headless_3panel"
    assert updated_ps["letterbox_aspect"] == "21:9"

    # Reload from disk to ensure project.yaml persisted all three fields.
    reloaded = service.open_project(pid, read_only=True)
    assert reloaded.config.reference.background == "grey"
    assert reloaded.config.reference.layout == "headless_3panel"
    assert reloaded.config.video.letterbox_aspect == "21:9"

    # Also verify 2.39:1 and invalid enum rejection.
    anamorphic_res = client.patch(
        f"/api/projects/{pid}/settings",
        json={"letterbox_aspect": "2.39:1"},
    )
    assert anamorphic_res.status_code == 200
    assert anamorphic_res.json()["pipeline_settings"]["letterbox_aspect"] == "2.39:1"

    bad_bg = client.patch(
        f"/api/projects/{pid}/settings",
        json={"reference_background": "black"},
    )
    assert bad_bg.status_code == 422


def test_shot_class_workflow_overrides_set_clear_and_validate(client: TestClient) -> None:
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]
    project = service.open_project(pid)
    wf_dir = project.path(project.config.comfy.workflows_dir)
    wf_dir.mkdir(parents=True, exist_ok=True)
    wf_names = [
        "hero_custom.bindings.json",
        "broll_custom.bindings.json",
        "plates_custom.bindings.json",
        "draft_custom.bindings.json",
        "skin_fix_custom.bindings.json",
    ]
    for name in wf_names:
        (wf_dir / name).write_text('{"workflow": "x.api.json", "inputs": {}}', encoding="utf-8")

    # Demo mode must reject custom workflow overrides.
    demo_res = client.patch(
        f"/api/projects/{pid}/settings",
        json={"hero_video_workflow": "hero_custom.bindings.json"},
    )
    assert demo_res.status_code == 400

    # Switch to live mode and configure all five shot-class overrides.
    mode_res = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False, "auto_optimize": False},
    )
    assert mode_res.status_code == 200, mode_res.text

    set_res = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "hero_video_workflow": "hero_custom.bindings.json",
            "broll_video_workflow": "broll_custom.bindings.json",
            "plates_image_workflow": "plates_custom.bindings.json",
            "draft_video_workflow": "draft_custom.bindings.json",
            "skin_fix_workflow": "skin_fix_custom.bindings.json",
        },
    )
    assert set_res.status_code == 200, set_res.text
    ps = set_res.json()["pipeline_settings"]
    assert ps["hero_video_workflow"] == "hero_custom.bindings.json"
    assert ps["broll_video_workflow"] == "broll_custom.bindings.json"
    assert ps["plates_image_workflow"] == "plates_custom.bindings.json"
    assert ps["draft_video_workflow"] == "draft_custom.bindings.json"
    assert ps["skin_fix_workflow"] == "skin_fix_custom.bindings.json"

    # Reject path traversal filename.
    bad_wf = client.patch(
        f"/api/projects/{pid}/settings",
        json={"hero_video_workflow": "../escape.bindings.json"},
    )
    assert bad_wf.status_code == 400

    # Clearing overrides removes them from comfy.workflows.
    clear_res = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "hero_video_workflow": "",
            "broll_video_workflow": "",
            "plates_image_workflow": "",
            "draft_video_workflow": "",
            "skin_fix_workflow": "",
        },
    )
    assert clear_res.status_code == 200, clear_res.text
    cleared_ps = clear_res.json()["pipeline_settings"]
    assert cleared_ps["hero_video_workflow"] is None
    assert cleared_ps["broll_video_workflow"] is None
    assert cleared_ps["plates_image_workflow"] is None
    assert cleared_ps["draft_video_workflow"] is None
    assert cleared_ps["skin_fix_workflow"] is None


def test_comfy_provider_resolver_backwards_compat_and_shot_class(client: TestClient) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    project = service.open_project(pid)

    # 1. Legacy resolver without shot_class parameter must not raise TypeError.
    legacy_calls: list[dict[str, Any]] = []

    class LegacyResolver:
        def resolve(
            self,
            project_id: str,
            project: Project,
            *,
            demo_mode: bool,
            workload: WorkloadKind,
            shot_ids: list[str] | None,
            ctx: RequestContext,
        ) -> ComfyEndpointProvider | None:
            legacy_calls.append({"project_id": project_id, "workload": workload})
            return DemoComfyProvider()

    set_extensions(SongFilmExtensions(comfy_provider_resolver=LegacyResolver()))  # type: ignore[arg-type]
    provider = service._comfy_provider(
        pid, project, demo_mode=True, workload="video", shot_ids=["shot_001"], shot_class="hero"
    )
    assert provider is not None
    assert len(legacy_calls) == 1

    # 2. Modern resolver with explicit shot_class receives shot_class.
    modern_calls: list[str | None] = []

    class ModernResolver:
        def resolve(
            self,
            project_id: str,
            project: Project,
            *,
            demo_mode: bool,
            workload: WorkloadKind,
            shot_ids: list[str] | None,
            ctx: RequestContext,
            shot_class: str | None = None,
        ) -> ComfyEndpointProvider | None:
            del project_id, project, demo_mode, workload, shot_ids, ctx
            modern_calls.append(shot_class)
            return DemoComfyProvider()

    set_extensions(SongFilmExtensions(comfy_provider_resolver=ModernResolver()))
    service._comfy_provider(
        pid,
        project,
        demo_mode=True,
        workload="video",
        shot_ids=["shot_001"],
        shot_class="driving_video",
    )
    assert modern_calls == ["driving_video"]

    # 3. Resolver accepting **kwargs also receives shot_class.
    kwargs_calls: list[str | None] = []

    class KwargsResolver:
        def resolve(
            self,
            project_id: str,
            project: Project,
            **kwargs: Any,
        ) -> ComfyEndpointProvider | None:
            del project_id, project
            kwargs_calls.append(kwargs.get("shot_class"))
            return DemoComfyProvider()

    set_extensions(SongFilmExtensions(comfy_provider_resolver=KwargsResolver()))  # type: ignore[arg-type]
    service._comfy_provider(
        pid, project, demo_mode=True, workload="video", shot_ids=["shot_001"], shot_class="broll"
    )
    assert kwargs_calls == ["broll"]


def test_canary_video_generation_selects_single_hero_shot_and_passes_shot_class(
    client: TestClient,
) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    shots = proj["manifest"]["shots"]
    assert len(shots) >= 2

    # Arrange shot 0 as BROLL wide and shot 1 as LIPSYNC close_up so canary picks shot 1!
    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        manifest.shots[0].type = ShotType.BROLL
        manifest.shots[0].framing = Framing.WIDE
        manifest.shots[1].type = ShotType.LIPSYNC
        manifest.shots[1].framing = Framing.CLOSE_UP
        hero_shot_id = manifest.shots[1].id
        broll_shot_id = manifest.shots[0].id

    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"shot_ids": [broll_shot_id, hero_shot_id], "skip_preflight": True},
        ).status_code
        == 200
    )
    for sid in (broll_shot_id, hero_shot_id):
        assert (
            client.post(
                f"/api/projects/{pid}/stills/{sid}/review",
                json={"decision": "approve"},
            ).status_code
            == 200
        )

    # Mark remaining stills approved in DB only? Better: approve all stills on those 2 shots,
    # and mark video_prompts_approved via service meta so we can test canary video generation.
    service._save_project_meta(pid, video_prompts_approved=True, stage="videos_review")

    recorded: list[dict[str, Any]] = []

    class RecordingResolver:
        def resolve(
            self,
            project_id: str,
            project: Project,
            *,
            demo_mode: bool,
            workload: WorkloadKind,
            shot_ids: list[str] | None,
            ctx: RequestContext,
            shot_class: str | None = None,
        ) -> ComfyEndpointProvider | None:
            del project_id, project, demo_mode, ctx
            recorded.append({"workload": workload, "shot_ids": shot_ids, "shot_class": shot_class})
            return DemoComfyProvider()

    set_extensions(SongFilmExtensions(comfy_provider_resolver=RecordingResolver()))

    res = client.post(
        f"/api/projects/{pid}/videos/generate",
        json={"canary": True, "draft": False},
    )
    assert res.status_code == 200, res.text
    detail = res.json()
    by_id = {s["id"]: s for s in detail["manifest"]["shots"]}

    # Exactly 1 hero shot generated; broll shot remains pending with 0 video attempts.
    assert len(by_id[hero_shot_id]["video"]["attempts"]) == 1
    assert len(by_id[broll_shot_id]["video"]["attempts"]) == 0
    assert recorded == [{"workload": "video", "shot_ids": [hero_shot_id], "shot_class": "hero"}]

    # Also test broll shot_class when explicitly targeting only the broll shot (non-draft).
    recorded.clear()
    broll_res = client.post(
        f"/api/projects/{pid}/videos/generate",
        json={"shot_ids": [broll_shot_id], "draft": False},
    )
    assert broll_res.status_code == 200, broll_res.text
    assert recorded == [{"workload": "video", "shot_ids": [broll_shot_id], "shot_class": "broll"}]


def test_driving_video_upload_lock_mouth_delete_and_validation(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    shot_id = proj["manifest"]["shots"][0]["id"]
    assert proj["manifest"]["shots"][0]["driving_video"] is None
    assert proj["manifest"]["shots"][0]["lock_mouth"] is False

    valid_mp4 = _make_tiny_mp4(tmp_path / "choreo.mp4", duration=1.0)
    mp4_bytes = valid_mp4.read_bytes()

    # Upload valid driving video with lock_mouth=true.
    up_res = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/driving-video",
        files={"file": ("dance_ref.mp4", mp4_bytes, "video/mp4")},
        data={"lock_mouth": "true"},
    )
    assert up_res.status_code == 200, up_res.text
    shot_out = up_res.json()["manifest"]["shots"][0]
    expected_rel = f"inputs/driving_videos/{shot_id}.mp4"
    assert shot_out["driving_video"] == expected_rel
    assert shot_out["lock_mouth"] is True
    project = service.open_project(pid, read_only=True)
    assert (project.root / expected_rel).is_file()

    # Shot class helper classifies driving_video shots as "driving_video".
    assert (
        service._classify_video_shot_class(project.load_manifest(), shot_ids=[shot_id], draft=True)
        == "driving_video"
    )

    # Toggle lock_mouth via PUT /prompts.
    prompt_res = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": shot_id, "lock_mouth": False}]},
    )
    assert prompt_res.status_code == 200, prompt_res.text
    assert prompt_res.json()["manifest"]["shots"][0]["lock_mouth"] is False

    # Reject invalid extension.
    bad_ext = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/driving-video",
        files={"file": ("payload.exe", mp4_bytes, "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    # Reject path traversal in shot_id.
    bad_shot_id = client.post(
        f"/api/projects/{pid}/shots/..evil/driving-video",
        files={"file": ("dance.mp4", mp4_bytes, "video/mp4")},
    )
    assert bad_shot_id.status_code == 400

    # Reject unknown shot_id.
    missing_shot = client.post(
        f"/api/projects/{pid}/shots/shot_999/driving-video",
        files={"file": ("dance.mp4", mp4_bytes, "video/mp4")},
    )
    assert missing_shot.status_code == 404

    # Reject corrupt / non-video payload.
    corrupt_res = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/driving-video",
        files={"file": ("corrupt.mp4", b"not-a-real-mp4-stream", "video/mp4")},
    )
    assert corrupt_res.status_code == 400

    # Reject duration outside [0.2, 30.0] via media.probe check.
    monkeypatch.setattr(
        service.mvd_media,
        "probe",
        lambda _path: MediaInfo(duration=45.0, width=128, height=128, fps=24.0, has_audio=False),
    )
    too_long = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/driving-video",
        files={"file": ("long.mp4", mp4_bytes, "video/mp4")},
    )
    assert too_long.status_code == 400

    # Reject oversized upload (> MAX_DRIVING_VIDEO_BYTES).
    monkeypatch.setattr(service, "MAX_DRIVING_VIDEO_BYTES", 64)
    too_big = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/driving-video",
        files={"file": ("big.mp4", mp4_bytes, "video/mp4")},
    )
    assert too_big.status_code == 413

    # Verify no leftover temporary .drv_* files exist.
    driving_dir = project.root / "inputs" / "driving_videos"
    assert list(driving_dir.glob(".drv_*")) == []

    # Delete driving video clears manifest field and deletes file.
    del_res = client.delete(f"/api/projects/{pid}/shots/{shot_id}/driving-video")
    assert del_res.status_code == 200, del_res.text
    assert del_res.json()["manifest"]["shots"][0]["driving_video"] is None
    assert not (project.root / expected_rel).exists()


def test_turnaround_qc_sidecar_passthrough_and_symlink_safety(
    client: TestClient,
    tmp_path: Path,
) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    project = service.open_project(pid)
    ref_dir = project.reference_dir
    ref_dir.mkdir(parents=True, exist_ok=True)

    cand_vid = ref_dir / "base_video_01.mp4"
    cand_vid.write_bytes(b"fake-mp4-bytes")
    cand_sidecar = ref_dir / "base_video_01.mp4.qc.json"
    cand_sidecar.write_text(
        json.dumps(
            {
                "passed": False,
                "score": 0.42,
                "issues": ["Hair silhouette drifts in back view", "Jacket color shifts"],
            }
        ),
        encoding="utf-8",
    )

    locked_vid = ref_dir / "base_video.mp4"
    locked_vid.write_bytes(b"fake-locked-mp4")
    locked_sidecar = ref_dir / "base_video.qc.json"
    locked_sidecar.write_text(
        json.dumps({"passed": True, "score": 0.91, "issues": []}),
        encoding="utf-8",
    )

    # Symlink sidecar escaping project dir must be ignored.
    outside_secret = tmp_path / "outside.qc.json"
    outside_secret.write_text(
        json.dumps({"passed": True, "score": 1.0, "issues": ["SECRET"]}),
        encoding="utf-8",
    )
    sneaky_vid = ref_dir / "sneaky_video_01.mp4"
    sneaky_vid.write_bytes(b"fake")
    (ref_dir / "sneaky_video_01.mp4.qc.json").symlink_to(outside_secret)

    with project.edit_manifest() as manifest:
        char = manifest.character
        assert char is not None
        key = char.reference_key(None)
        char.references[key] = ReferenceSet(video=project.rel(locked_vid))

    res = client.get(f"/api/projects/{pid}")
    assert res.status_code == 200, res.text
    detail = res.json()

    cand_rel = project.rel(cand_vid)
    locked_rel = project.rel(locked_vid)
    sneaky_rel = project.rel(sneaky_vid)

    assert _legacy_qc(detail["turnaround_qc"][cand_rel]) == {
        "passed": False,
        "score": 0.42,
        "issues": ["Hair silhouette drifts in back view", "Jacket color shifts"],
    }
    assert _legacy_qc(detail["turnaround_qc"][locked_rel]) == {
        "passed": True,
        "score": 0.91,
        "issues": [],
    }
    assert sneaky_rel not in detail["turnaround_qc"]

    # Also verify locked ReferenceSet in serialized manifest carries turnaround_qc.
    char_refs = detail["manifest"]["character"]["references"]
    ref_entry = next(iter(char_refs.values()))
    assert _legacy_qc(ref_entry["turnaround_qc"]) == {
        "passed": True,
        "score": 0.91,
        "issues": [],
    }


def _legacy_qc(entry: dict[str, Any]) -> dict[str, Any]:
    """Legacy QC keys; SF-53 adds reason/attempts/source_photo_* alongside them."""
    return {key: entry[key] for key in ("passed", "score", "issues")}


def test_turnaround_qc_sidecar_score_derivation_and_fallbacks(client: TestClient) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    project = service.open_project(pid)
    ref_dir = project.reference_dir
    ref_dir.mkdir(parents=True, exist_ok=True)

    def _write_case(name: str, payload: dict[str, Any]) -> str:
        vid = ref_dir / f"{name}.mp4"
        vid.write_bytes(b"fake-mp4")
        (ref_dir / f"{name}.mp4.qc.json").write_text(json.dumps(payload), encoding="utf-8")
        return project.rel(vid)

    top_rel = _write_case("top_score_01", {"passed": True, "score": 0.87, "issues": []})
    clamped_rel = _write_case("clamped_score_01", {"passed": True, "score": 1.4, "issues": []})
    vision_full_rel = _write_case(
        "vision_full_01",
        {
            "video": "vision_full_01.mp4",
            "passed": True,
            "camera_stable": True,
            "vision": {
                "passed": True,
                "spec_match": 0.9,
                "artifact_free": 0.8,
                "character_match": 0.7,
                "issues": [],
            },
            "issues": [],
        },
    )
    vision_partial_rel = _write_case(
        "vision_partial_01",
        {
            "passed": False,
            "score": None,
            "vision": {
                "passed": False,
                "spec_match": 0.5,
                "artifact_free": 0.4,
                "character_match": None,
            },
            "issues": ["Wardrobe seam shifts"],
        },
    )
    passed_only_true_rel = _write_case(
        "passed_true_01",
        {"passed": True, "vision": {"skipped": True, "error": "timeout"}, "issues": []},
    )
    passed_only_false_rel = _write_case(
        "passed_false_01",
        {"passed": False, "issues": ["Camera drifted"]},
    )

    res = client.get(f"/api/projects/{pid}")
    assert res.status_code == 200, res.text
    qc_map = res.json()["turnaround_qc"]

    assert _legacy_qc(qc_map[top_rel]) == {"passed": True, "score": 0.87, "issues": []}
    assert _legacy_qc(qc_map[clamped_rel]) == {"passed": True, "score": 1.0, "issues": []}
    assert _legacy_qc(qc_map[vision_full_rel]) == {"passed": True, "score": 0.8, "issues": []}
    assert _legacy_qc(qc_map[vision_partial_rel]) == {
        "passed": False,
        "score": 0.45,
        "issues": ["Wardrobe seam shifts"],
    }
    assert _legacy_qc(qc_map[passed_only_true_rel]) == {"passed": True, "score": 1.0, "issues": []}
    assert _legacy_qc(qc_map[passed_only_false_rel]) == {
        "passed": False,
        "score": 0.0,
        "issues": ["Camera drifted"],
    }
    # SF-53 additive fields: legacy sidecars default safely and derive reason from issues.
    assert qc_map[passed_only_false_rel]["reason"] == "Camera drifted"
    assert qc_map[top_rel]["reason"] == ""
    assert qc_map[top_rel]["attempts"] is None
    assert qc_map[top_rel]["source_photo_audit"] is None
    assert qc_map[top_rel]["source_photo_count"] == 0


def test_canary_fallback_when_no_lipsync_closeup(client: TestClient) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        for shot in manifest.shots:
            shot.type = ShotType.BROLL
            shot.framing = Framing.WIDE
        manifest.shots[0].still.status = AssetStatus.PENDING
        manifest.shots[1].still.status = AssetStatus.PASSED
        expected_id = manifest.shots[1].id

    picked = service._select_canary_video_shot(
        project.load_manifest(),
        still_approvals={},
    )
    assert picked is not None
    assert picked.id == expected_id


def test_canary_returns_none_and_400_when_no_renderable_stills_and_prefers_hero_over_draft(
    client: TestClient,
) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        for shot in manifest.shots:
            shot.still.status = AssetStatus.PENDING
            shot.still.attempts = []
            shot.still.selected_attempt = None
            shot.still.accepted_by_reviewer = False

    manifest = project.load_manifest()
    assert service._select_canary_video_shot(manifest, still_approvals={}) is None

    service._save_project_meta(pid, video_prompts_approved=True, stage="videos_review")
    res = client.post(f"/api/projects/{pid}/videos/generate", json={"canary": True, "draft": True})
    assert res.status_code == 400
    assert "No renderable shot" in res.json()["detail"]

    # Canary takes precedence over draft=True for hero routing
    assert (
        service._classify_video_shot_class(
            manifest,
            shot_ids=[manifest.shots[0].id],
            draft=True,
            canary=True,
        )
        == "hero"
    )


def test_driving_video_upload_and_clear_sync_approvals_stage_and_policy(
    client: TestClient,
    tmp_path: Path,
) -> None:
    from collections.abc import Mapping
    from contextlib import contextmanager

    from fastapi import HTTPException, status

    proj = _create_planned_project(client)
    pid = proj["id"]
    shot_id = proj["manifest"]["shots"][0]["id"]
    valid_mp4 = _make_tiny_mp4(tmp_path / "sync_choreo.mp4", duration=1.0).read_bytes()

    policy_calls: list[tuple[str, dict[str, Any]]] = []
    deny_clear = False

    class _PolicyHook:
        def check_policy(
            self, action: str, payload: Mapping[str, Any], ctx: RequestContext
        ) -> None:
            del ctx
            policy_calls.append((action, dict(payload)))
            if deny_clear and payload.get("action") == "clear":
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Denied clear")

        @contextmanager
        def operation_scope(self, op: Any) -> Any:
            del op
            yield

        def on_stage_transition(
            self, project_id: str, old_stage: str, new_stage: str, ctx: RequestContext
        ) -> None:
            del project_id, old_stage, new_stage, ctx

    set_extensions(SongFilmExtensions(execution_hook=_PolicyHook()))

    service._save_project_meta(
        pid,
        stage="assembled",
        video_approvals={shot_id: "approved"},
    )
    up_res = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/driving-video",
        files={"file": ("dance.mp4", valid_mp4, "video/mp4")},
    )
    assert up_res.status_code == 200, up_res.text
    assert up_res.json()["stage"] == "videos_review"
    assert up_res.json()["video_approvals"][shot_id] == "pending"

    # Policy check blocks clear when hook denies it
    service._save_project_meta(
        pid,
        stage="assembled",
        video_approvals={shot_id: "approved"},
    )
    deny_clear = True
    denied = client.delete(f"/api/projects/{pid}/shots/{shot_id}/driving-video")
    assert denied.status_code == 403

    # Allowing clear downgrades assembled -> videos_review and resets approval to pending
    deny_clear = False
    del_res = client.delete(f"/api/projects/{pid}/shots/{shot_id}/driving-video")
    assert del_res.status_code == 200, del_res.text
    assert del_res.json()["stage"] == "videos_review"
    assert del_res.json()["video_approvals"][shot_id] == "pending"
    assert any(
        action == "upload_inputs" and payload.get("action") == "clear"
        for action, payload in policy_calls
    )


def test_mvdirector_compat_guards_for_missing_fields_and_layout(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from mvdirector.models import Shot

    proj = _create_planned_project(client)
    pid = proj["id"]
    shot_id = proj["manifest"]["shots"][0]["id"]
    valid_mp4 = _make_tiny_mp4(tmp_path / "compat.mp4", duration=1.0).read_bytes()

    # _classify_video_shot_class tolerates Shot-like objects without driving_video / workflow_class
    legacy_shot = SimpleNamespace(
        id=shot_id,
        type=ShotType.LIPSYNC,
        is_opening_at=lambda _secs: False,
    )
    legacy_manifest = SimpleNamespace(shots=[legacy_shot])
    assert (
        service._classify_video_shot_class(
            legacy_manifest,  # type: ignore[arg-type]
            shot_ids=[shot_id],
            draft=False,
            opening_seconds=5.0,
        )
        is None
    )

    # Simulate older mvdirector without driving_video / lock_mouth on Shot.model_fields
    trimmed_fields = {
        k: v for k, v in Shot.model_fields.items() if k not in {"driving_video", "lock_mouth"}
    }
    monkeypatch.setattr(Shot, "model_fields", trimmed_fields)

    lock_res = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": shot_id, "lock_mouth": True}]},
    )
    assert lock_res.status_code == 400
    assert "newer mvdirector" in lock_res.json()["detail"]

    up_res = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/driving-video",
        files={"file": ("dance.mp4", valid_mp4, "video/mp4")},
    )
    assert up_res.status_code == 400
    assert "newer mvdirector" in up_res.json()["detail"]

    del_res = client.delete(f"/api/projects/{pid}/shots/{shot_id}/driving-video")
    assert del_res.status_code == 400
    assert "newer mvdirector" in del_res.json()["detail"]

    # Simulate older mvdirector without headless_3panel layout
    monkeypatch.setattr(
        service,
        "_supported_reference_layouts",
        lambda _cfg: frozenset({"row", "grid", "columns"}),
    )
    layout_res = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=[("files", ("front.png", b"fake", "image/png"))],
        data={"mode": "direct", "layout": "headless_3panel"},
    )
    assert layout_res.status_code == 400
    assert "newer mvdirector" in layout_res.json()["detail"]


def test_turnaround_qc_sidecar_caps_and_sanitizes_issues(client: TestClient) -> None:
    proj = _create_planned_project(client)
    pid = proj["id"]
    project = service.open_project(pid)
    ref_dir = project.reference_dir
    ref_dir.mkdir(parents=True, exist_ok=True)

    vid = ref_dir / "capped_01.mp4"
    vid.write_bytes(b"fake-mp4")
    noisy_issues = [f"Issue #{i}\n\x00\u202e " + ("Z" * 400) for i in range(30)]
    (ref_dir / "capped_01.mp4.qc.json").write_text(
        json.dumps({"passed": False, "score": 0.3, "issues": noisy_issues}),
        encoding="utf-8",
    )

    res = client.get(f"/api/projects/{pid}")
    assert res.status_code == 200, res.text
    qc = res.json()["turnaround_qc"][project.rel(vid)]
    assert len(qc["issues"]) == 20
    for issue in qc["issues"]:
        assert len(issue) <= 300
        assert "\x00" not in issue
        assert "\u202e" not in issue
        assert "\n" not in issue


def test_rational_timebase_and_live_action_color_match_settings(client: TestClient) -> None:
    from mvdirector.config import VideoConfig

    proj = _create_planned_project(client)
    pid = proj["id"]
    ps = proj["pipeline_settings"]
    assert ps["fps_rational"] is None
    assert ps["live_action_color_match"] is True

    supports_fields = {"fps_rational", "live_action_color_match"} <= set(VideoConfig.model_fields)
    if not supports_fields:
        # Older mvdirector release tag (e.g. v1.3.1): PATCH must return a clean 400 compat error.
        for payload in ({"fps_rational": "23.976"}, {"live_action_color_match": False}):
            res = client.patch(f"/api/projects/{pid}/settings", json=payload)
            assert res.status_code == 400, res.text
            assert "newer mvdirector" in res.json()["detail"]
        return

    # Set 23.976 preset -> canonicalized to 24000/1001 and persisted; disable color match.
    res = client.patch(
        f"/api/projects/{pid}/settings",
        json={"fps_rational": "23.976", "live_action_color_match": False},
    )
    assert res.status_code == 200, res.text
    updated_ps = res.json()["pipeline_settings"]
    assert updated_ps["fps_rational"] == "24000/1001"
    assert updated_ps["live_action_color_match"] is False

    reloaded = service.open_project(pid, read_only=True)
    assert getattr(reloaded.config.video, "fps_rational", None) == "24000/1001"
    assert getattr(reloaded.config.video, "live_action_color_match", None) is False

    # Conflicting nominal rate (29.97 or integer 25/1 on a 24fps project) is rejected with 400.
    bad_conflict = client.patch(
        f"/api/projects/{pid}/settings",
        json={"fps_rational": "29.97"},
    )
    assert bad_conflict.status_code == 400

    bad_integer_conflict = client.patch(
        f"/api/projects/{pid}/settings",
        json={"fps_rational": "25/1"},
    )
    assert bad_integer_conflict.status_code == 400

    # Malformed / control-char / injection strings are rejected with 400.
    for bad_raw in ("24000/0", "24000/1001\n", "24000/1001;whoami", "-24000/1001"):
        bad_syntax = client.patch(
            f"/api/projects/{pid}/settings",
            json={"fps_rational": bad_raw},
        )
        assert bad_syntax.status_code == 400, f"expected 400 for {bad_raw!r}"

    # Matching integer ratio (24/1 on a 24fps project) canonicalizes cleanly to None.
    matched_integer = client.patch(
        f"/api/projects/{pid}/settings",
        json={"fps_rational": "24/1"},
    )
    assert matched_integer.status_code == 200, matched_integer.text
    assert matched_integer.json()["pipeline_settings"]["fps_rational"] is None

    # Clearing back to integer 24.000fps works cleanly.
    cleared = client.patch(
        f"/api/projects/{pid}/settings",
        json={"fps_rational": None, "live_action_color_match": True},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["pipeline_settings"]["fps_rational"] is None
    assert cleared.json()["pipeline_settings"]["live_action_color_match"] is True
