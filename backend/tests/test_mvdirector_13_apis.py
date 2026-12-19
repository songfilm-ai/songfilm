# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""API tests for mvdirector 1.3 features exposed through SongFilm."""

from __future__ import annotations

import io
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from fastapi.testclient import TestClient
from mvdirector.models import (
    Attempt,
    CheckResult,
    CheckStatus,
    QCReport,
    RetryStrategy,
    Review,
    ReviewDecision,
)
from PIL import Image

from songfilm_api import service
from songfilm_api.extensions import (
    NoOpExecutionHook,
    RequestContext,
    SongFilmExtensions,
    set_extensions,
)


def _create_planned_project(client: TestClient, *, demo_mode: bool = True) -> dict[str, Any]:
    created = client.post(
        "/api/projects",
        json={"title": "MVD 1.3 Test", "demo_mode": demo_mode},
    )
    assert created.status_code == 201, created.text
    project = created.json()
    pid = project["id"]
    if demo_mode:
        sample = client.post(f"/api/projects/{pid}/inputs/sample")
        assert sample.status_code == 200, sample.text
        planned = client.post(f"/api/projects/{pid}/plan", json={})
        assert planned.status_code == 200, planned.text
        return planned.json()
    return project


def _write_profile_workflow(
    workflows_dir: Path,
    stem: str,
    *,
    modality: str = "video",
    extensions: dict[str, Any] | None = None,
    vram_class: str = "24gb",
) -> None:
    workflows_dir.mkdir(parents=True, exist_ok=True)
    (workflows_dir / f"{stem}.api.json").write_text(
        json.dumps({"1": {"class_type": "SaveVideo", "inputs": {"prompt": ""}}}),
        encoding="utf-8",
    )
    bindings = {
        "workflow": f"{stem}.api.json",
        "description": f"Test {stem} profile",
        "inputs": {"prompt": [{"node": "1", "field": "prompt"}]},
        "output": {"node": "1"},
        "profile": {
            "id": stem,
            "capabilities": {"modality": modality},
            "resources": {"vram_class": vram_class},
            "extensions": extensions or {},
        },
    }
    (workflows_dir / f"{stem}.bindings.json").write_text(json.dumps(bindings), encoding="utf-8")


def _png_bytes(color: tuple[int, int, int] = (200, 100, 50)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (32, 32), color=color)
    img.save(buf, format="PNG")
    img.close()
    return buf.getvalue()


def test_pipeline_settings_mvdirector_13_knobs(client: TestClient) -> None:
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]

    res = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "step_down_fps": 12,
            "paper_grain_strength": 6.5,
            "still_prompt_cue": "Crisp analog film frame.",
            "motion_prompt_cue": "Measured dolly camera movement.",
            "skip_lipsync_when_mouth_hidden": False,
            "enforce_approved_anchors": True,
        },
    )
    assert res.status_code == 200, res.text
    ps = res.json()["pipeline_settings"]
    assert ps["step_down_fps"] == 12
    assert ps["paper_grain_strength"] == 6.5
    assert ps["still_prompt_cue"] == "Crisp analog film frame."
    assert ps["motion_prompt_cue"] == "Measured dolly camera movement."
    assert ps["skip_lipsync_when_mouth_hidden"] is False
    assert ps["enforce_approved_anchors"] is True

    # Clearing nullable 1.3 settings works cleanly.
    cleared = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "step_down_fps": None,
            "still_prompt_cue": None,
            "motion_prompt_cue": "",
        },
    )
    assert cleared.status_code == 200, cleared.text
    ps2 = cleared.json()["pipeline_settings"]
    assert ps2["step_down_fps"] is None
    assert ps2["still_prompt_cue"] is None
    assert ps2["motion_prompt_cue"] is None

    # Booleans must be rejected for numeric fields.
    bad = client.patch(f"/api/projects/{pid}/settings", json={"step_down_fps": True})
    assert bad.status_code == 422


def test_shot_13_fields_and_profile_override_policy_hook(client: TestClient) -> None:
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]
    shot_id = proj["manifest"]["shots"][0]["id"]

    res = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "shots": [
                {
                    "id": shot_id,
                    "image_role": "scene_still",
                    "video_role": "dance_sequence",
                    "palette_mode": "WARM",
                    "anchor_asset_ids": ["anchor_a", "assets/reference/hero.png", "anchor_a"],
                    "requires_audio_input": True,
                    "requires_multi_image_ref": True,
                    "requires_first_last_frame": False,
                    "requires_layout_sketch": True,
                    "image_profile_override": "custom_still",
                    "video_profile_override": "custom_dance",
                    "post_recolor_hex": "#3366FF",
                }
            ]
        },
    )
    assert res.status_code == 200, res.text
    shot = next(s for s in res.json()["manifest"]["shots"] if s["id"] == shot_id)
    assert shot["image_role"] == "scene_still"
    assert shot["video_role"] == "dance_sequence"
    assert shot["palette_mode"] == "warm"
    assert shot["anchor_asset_ids"] == ["anchor_a", "assets/reference/hero.png"]
    assert shot["requires_audio_input"] is True
    assert shot["requires_multi_image_ref"] is True
    assert shot["requires_layout_sketch"] is True
    assert shot["image_profile_override"] == "custom_still"
    assert shot["video_profile_override"] == "custom_dance"
    assert shot["post_recolor_hex"] == "#3366FF"

    # Invalid hex and traversal anchor ids are rejected.
    bad_hex = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": shot_id, "post_recolor_hex": "not-a-color"}]},
    )
    assert bad_hex.status_code == 422

    bad_anchor = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": shot_id, "anchor_asset_ids": ["../escape.png"]}]},
    )
    assert bad_anchor.status_code == 422

    # ExecutionHook policy gate intercepts per-shot profile overrides.
    seen_actions: list[tuple[str, Mapping[str, Any]]] = []

    class _BlockingHook(NoOpExecutionHook):
        def check_policy(
            self, action: str, payload: Mapping[str, Any], ctx: RequestContext
        ) -> None:
            del ctx
            seen_actions.append((action, payload))
            if action == "update_shot_profiles":
                raise HTTPException(status_code=403, detail="Profile override blocked by policy.")

    set_extensions(SongFilmExtensions(execution_hook=_BlockingHook()))
    try:
        blocked = client.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": shot_id, "video_profile_override": "blocked_prof"}]},
        )
        assert blocked.status_code == 403
        assert any(a == "update_shot_profiles" for a, _ in seen_actions)
    finally:
        set_extensions(None)

    # Clearing nullable 1.3 shot fields works.
    cleared = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "shots": [
                {
                    "id": shot_id,
                    "image_role": None,
                    "video_role": None,
                    "palette_mode": None,
                    "image_profile_override": "",
                    "video_profile_override": None,
                    "post_recolor_hex": None,
                }
            ]
        },
    )
    assert cleared.status_code == 200, cleared.text
    shot2 = next(s for s in cleared.json()["manifest"]["shots"] if s["id"] == shot_id)
    assert "image_role" not in shot2
    assert "video_role" not in shot2
    assert "palette_mode" not in shot2
    assert "image_profile_override" not in shot2
    assert "video_profile_override" not in shot2
    assert "post_recolor_hex" not in shot2


def test_shot_recolor_mask_upload_and_clear(client: TestClient) -> None:
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]
    shot_id = proj["manifest"]["shots"][0]["id"]

    up = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/recolor-mask",
        files={"file": ("mask.png", _png_bytes(), "image/png")},
        data={"recolor_hex": "#AA11CC"},
    )
    assert up.status_code == 200, up.text
    shot = next(s for s in up.json()["manifest"]["shots"] if s["id"] == shot_id)
    assert shot["post_recolor_mask"] == f"assets/masks/{shot_id}_recolor_mask.png"
    assert shot["post_recolor_hex"] == "#AA11CC"

    # Saved mask is grayscale PNG.
    project = service.open_project(pid, read_only=True)
    mask_file = project.path(shot["post_recolor_mask"])
    assert mask_file.is_file()
    with Image.open(mask_file) as im:
        assert im.mode == "L"

    # Invalid hex returns 400.
    bad = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/recolor-mask",
        files={"file": ("mask.png", _png_bytes(), "image/png")},
        data={"recolor_hex": "123456"},
    )
    assert bad.status_code == 400

    # Clear mask + hex deletes file cleanly.
    cleared = client.delete(
        f"/api/projects/{pid}/shots/{shot_id}/recolor-mask",
        params={"clear_hex": "true"},
    )
    assert cleared.status_code == 200, cleared.text
    shot2 = next(s for s in cleared.json()["manifest"]["shots"] if s["id"] == shot_id)
    assert "post_recolor_mask" not in shot2
    assert "post_recolor_hex" not in shot2
    assert not mask_file.exists()


def test_profiles_discovery_and_routing_config(client: TestClient) -> None:
    proj = _create_planned_project(client, demo_mode=False)
    pid = proj["id"]
    project = service.open_project(pid)
    wf_dir = project.path(project.config.comfy.workflows_dir)
    _write_profile_workflow(wf_dir, "custom_fast_video", modality="video")
    _write_profile_workflow(
        wf_dir,
        "custom_research_video",
        modality="video",
        extensions={"restricted": True},
        vram_class="80gb",
    )
    _write_profile_workflow(wf_dir, "custom_still_prof", modality="image")

    # List profiles before restricting policy.
    listed = client.get(f"/api/projects/{pid}/profiles", params={"modality": "video"})
    assert listed.status_code == 200, listed.text
    data = listed.json()
    by_id = {p["profile_id"]: p for p in data["profiles"]}
    assert "custom_fast_video" in by_id
    assert "custom_research_video" in by_id
    assert "custom_still_prof" not in by_id
    assert by_id["custom_research_video"]["allowed"] is True

    # Configure routing, profiles, policy, and profile_escalations.
    updated = client.put(
        f"/api/projects/{pid}/routing",
        json={
            "profiles": {
                "fast_vid": {"workflow": "custom_fast_video.bindings.json"},
                "still_prof": {"workflow": "custom_still_prof.bindings.json"},
            },
            "routing": {
                "skip_lipsync_when_mouth_hidden": True,
                "enforce_approved_anchors": True,
                "rules": [
                    {
                        "modality": "video",
                        "roles": ["dance_sequence"],
                        "profile": "fast_vid",
                    }
                ],
            },
            "policy": {
                "max_vram_class": "48gb",
            },
            "profile_escalations": [
                {
                    "from_profile": "lipsync",
                    "on_failed_checks": ["lipsync"],
                    "to_profiles": ["fast_vid"],
                    "min_failures": 1,
                }
            ],
        },
    )
    assert updated.status_code == 200, updated.text
    rc = updated.json()
    assert "fast_vid" in rc["profiles"]
    assert rc["policy"]["max_vram_class"] == "48gb"
    assert rc["routing"]["enforce_approved_anchors"] is True
    assert len(rc["profile_escalations"]) == 1

    # Policy now blocks the 80gb profile when listing profiles.
    listed_after = client.get(f"/api/projects/{pid}/profiles", params={"modality": "video"})
    assert listed_after.status_code == 200
    by_id_after = {p["profile_id"]: p for p in listed_after.json()["profiles"]}
    assert by_id_after["custom_fast_video"]["allowed"] is True
    assert by_id_after["custom_research_video"]["allowed"] is False
    assert by_id_after["custom_research_video"]["rejection_reason"]

    # External ProfileFilterResolver hook can gate on profile.extensions without core changes.
    class _ExtResolver:
        def resolve(self, _pid: str, _proj: Any, _ctx: RequestContext):
            return lambda p: "restricted externally" if p.extensions.get("restricted") else None

    set_extensions(SongFilmExtensions(profile_filter_resolver=_ExtResolver()))
    try:
        client.put(f"/api/projects/{pid}/routing", json={"policy": {"max_vram_class": None}})
        listed_ext = client.get(f"/api/projects/{pid}/profiles", params={"modality": "video"})
        assert listed_ext.status_code == 200
        by_id_ext = {p["profile_id"]: p for p in listed_ext.json()["profiles"]}
        assert by_id_ext["custom_fast_video"]["allowed"] is True
        assert by_id_ext["custom_research_video"]["allowed"] is False
        assert by_id_ext["custom_research_video"]["rejection_reason"] == "restricted externally"
    finally:
        set_extensions(None)
        client.put(f"/api/projects/{pid}/routing", json={"policy": {"max_vram_class": "48gb"}})

    # GET /routing returns persisted config.
    fetched = client.get(f"/api/projects/{pid}/routing")
    assert fetched.status_code == 200
    assert fetched.json()["policy"]["max_vram_class"] == "48gb"

    # Path traversal in profile workflow is rejected.
    bad_path = client.put(
        f"/api/projects/{pid}/routing",
        json={"profiles": {"evil": {"workflow": "../outside.bindings.json"}}},
    )
    assert bad_path.status_code in (400, 422)

    # Routing rule targeting an undefined profile is rejected.
    bad_rule = client.put(
        f"/api/projects/{pid}/routing",
        json={"routing": {"rules": [{"modality": "video", "profile": "missing_profile"}]}},
    )
    assert bad_rule.status_code == 400


def test_profiles_listing_isolates_bad_files_and_ignores_symlinks(
    client: TestClient, tmp_path: Path
) -> None:
    """One malformed bindings file must not hide the rest, and symlinks are never followed."""
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]
    project = service.open_project(pid)
    wf_dir = project.path(project.config.comfy.workflows_dir)
    _write_profile_workflow(wf_dir, "good_video", modality="video")

    # Sorts before the good file so an abort-on-first-error scan would drop everything.
    (wf_dir / "aaa_broken.bindings.json").write_text("{not json\r\n\x1b[31m", encoding="utf-8")
    (wf_dir / "bad_utf8.bindings.json").write_bytes(b"\xff\xfe\xfd")
    (wf_dir / "bad_schema.bindings.json").write_text(
        '{"profile": "not-an-object"}', encoding="utf-8"
    )
    # Filenames containing ".." must be ignored even when their JSON is valid.
    (wf_dir / "..bindings.json").write_text(
        (wf_dir / "good_video.bindings.json").read_text(encoding="utf-8"), encoding="utf-8"
    )

    # A valid-looking bindings file outside the project, reached through a symlink.
    outside_dir = tmp_path / "outside"
    _write_profile_workflow(outside_dir, "leaked_secret")
    (wf_dir / "zz_link.bindings.json").symlink_to(outside_dir / "leaked_secret.bindings.json")

    # Oversized bindings files are skipped with a warning instead of being read whole.
    (wf_dir / "huge.bindings.json").write_bytes(b" " * (300 * 1024))

    res = client.get(f"/api/projects/{pid}/profiles", params={"modality": "video"})
    assert res.status_code == 200, res.text
    data = res.json()
    ids = {p["profile_id"] for p in data["profiles"]}
    assert "good_video" in ids
    assert "leaked_secret" not in ids
    assert all(p["bindings_file"] != "zz_link.bindings.json" for p in data["profiles"])
    assert all(p["bindings_file"] != "..bindings.json" for p in data["profiles"])
    warnings = " ".join(data["warnings"])
    assert "aaa_broken.bindings.json" in warnings
    assert "bad_utf8.bindings.json" in warnings
    assert "bad_schema.bindings.json" in warnings
    assert "huge.bindings.json" in warnings
    assert all(all(0x20 <= ord(ch) != 0x7F for ch in w) for w in data["warnings"])
    assert str(tmp_path) not in warnings


def test_profiles_listing_handles_unreadable_workflows_dir(
    client: TestClient, monkeypatch: Any
) -> None:
    """An unreadable workflows folder must degrade to a sanitized warning instead of HTTP 500."""
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]
    project = service.open_project(pid)
    wf_dir = project.path(project.config.comfy.workflows_dir)
    wf_dir.mkdir(parents=True, exist_ok=True)

    real_iterdir = Path.iterdir

    def _failing_iterdir(self: Path) -> Any:
        if self == wf_dir:
            raise PermissionError(13, "Permission denied", str(self))
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _failing_iterdir)
    res = client.get(f"/api/projects/{pid}/profiles")
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["profiles"] == []
    warnings = " ".join(data["warnings"])
    assert "Permission denied" in warnings
    assert str(wf_dir) not in warnings


def test_profiles_listing_unreadable_file_warning_omits_path(
    client: TestClient, monkeypatch: Any
) -> None:
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]
    project = service.open_project(pid)
    wf_dir = project.path(project.config.comfy.workflows_dir)
    _write_profile_workflow(wf_dir, "good_video", modality="video")
    (wf_dir / "racy.bindings.json").write_text("{}", encoding="utf-8")

    real_open = service.os.open

    def _fake_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if str(path).endswith("racy.bindings.json"):
            raise OSError(62, "Too many levels of symbolic links", str(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(service.os, "open", _fake_open)
    res = client.get(f"/api/projects/{pid}/profiles", params={"modality": "video"})
    assert res.status_code == 200, res.text
    data = res.json()
    assert "good_video" in {p["profile_id"] for p in data["profiles"]}
    warning = next(w for w in data["warnings"] if "racy.bindings.json" in w)
    assert "Too many levels of symbolic links" in warning
    assert str(wf_dir) not in warning


def test_qc_report_and_calibrate_by_profile(client: TestClient) -> None:
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]

    # Calibrate with no labeled attempts returns 400 cleanly.
    no_labels = client.post(f"/api/projects/{pid}/qc/calibrate", json={"by_profile": True})
    assert no_labels.status_code == 400

    # Inject labeled attempts with profile_id into manifest and verify QC report + calibrate.
    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        s0 = manifest.shots[0]
        s0.still.attempts.append(
            Attempt(
                number=1,
                seed=42,
                prompt="test prompt",
                path="assets/stills/s01_a1.png",
                strategy=RetryStrategy.INITIAL,
                profile_id="still_alpha",
                render_seconds=2.5,
                qc=QCReport(
                    passed=True,
                    score=0.92,
                    checks=[
                        CheckResult(
                            name="vision_spec",
                            status=CheckStatus.PASSED,
                            score=0.92,
                            detail="looks great",
                            metrics={"spec_match": 0.92},
                        )
                    ],
                ),
            )
        )
        s0.still.selected_attempt = 1
        s0.review = Review(decision=ReviewDecision.APPROVED)

        s1 = manifest.shots[1]
        s1.still.attempts.append(
            Attempt(
                number=1,
                seed=43,
                prompt="test prompt 2",
                path="assets/stills/s02_a1.png",
                strategy=RetryStrategy.INITIAL,
                profile_id="still_alpha",
                render_seconds=3.5,
                qc=QCReport(
                    passed=False,
                    score=0.41,
                    checks=[
                        CheckResult(
                            name="vision_spec",
                            status=CheckStatus.FAILED,
                            score=0.41,
                            detail="drift",
                            metrics={"spec_match": 0.41},
                        )
                    ],
                ),
            )
        )
        s1.still.selected_attempt = 1
        s1.review = Review(decision=ReviewDecision.REJECTED)

    rep = client.get(f"/api/projects/{pid}/qc-report", params={"by_profile": "true"})
    assert rep.status_code == 200, rep.text
    rep_data = rep.json()
    assert "still_alpha" in rep_data["by_profile"]
    assert rep_data["by_profile"]["still_alpha"]["attempts"] == 2
    assert "still_alpha" in rep_data["markdown"]

    cal = client.post(f"/api/projects/{pid}/qc/calibrate", json={"by_profile": True})
    assert cal.status_code == 200, cal.text
    cal_data = cal.json()
    assert cal_data["by_profile"] is True
    assert "still_alpha" in cal_data["report"]


def test_qa_audit_strict_bools_control_chars_and_bounds(client: TestClient) -> None:
    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]
    shot_id = proj["manifest"]["shots"][0]["id"]

    # StrictBool rejects string/int coercion on shot flags, settings toggles, and calibrate.
    assert (
        client.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": shot_id, "requires_audio_input": "true"}]},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/projects/{pid}/settings",
            json={"skip_lipsync_when_mouth_hidden": "false"},
        ).status_code
        == 422
    )
    assert (
        client.post(f"/api/projects/{pid}/qc/calibrate", json={"by_profile": "true"}).status_code
        == 422
    )

    # Control characters (newline, NUL) rejected BEFORE stripping across all new string inputs.
    for payload in (
        {"shots": [{"id": shot_id, "anchor_asset_ids": ["valid_id\n"]}]},
        {"shots": [{"id": shot_id, "video_profile_override": "fast_vid\n"}]},
        {"shots": [{"id": shot_id, "palette_mode": "warm\n"}]},
    ):
        assert client.put(f"/api/projects/{pid}/prompts", json=payload).status_code == 422

    assert (
        client.patch(
            f"/api/projects/{pid}/settings",
            json={"still_prompt_cue": "hello\x00world"},
        ).status_code
        == 422
    )

    # Bound checks: >64 routing rules rejected, invalid mask uploads rejected cleanly.
    assert (
        client.put(
            f"/api/projects/{pid}/routing",
            json={"routing": {"rules": [{"profile": "i2v"}] * 65}},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{pid}/shots/{shot_id}/recolor-mask",
            files={"file": ("mask.svg", b"<svg onload=alert(1)/>", "image/svg+xml")},
        ).status_code
        == 400
    )


def test_qa_audit_concurrent_recolor_mask_and_prompt_stress(client: TestClient) -> None:
    import concurrent.futures

    proj = _create_planned_project(client, demo_mode=True)
    pid = proj["id"]
    shot_id = proj["manifest"]["shots"][0]["id"]
    png = _png_bytes((120, 120, 120))

    def _op(i: int) -> int:
        if i % 3 == 0:
            return client.post(
                f"/api/projects/{pid}/shots/{shot_id}/recolor-mask",
                files={"file": ("m.png", png, "image/png")},
                data={"recolor_hex": f"#{i:02x}1122"},
            ).status_code
        if i % 3 == 1:
            return client.put(
                f"/api/projects/{pid}/prompts",
                json={"shots": [{"id": shot_id, "palette_mode": "warm"}]},
            ).status_code
        return client.get(f"/api/projects/{pid}/qc-report").status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(_op, range(24)))
    assert statuses == [200] * 24
