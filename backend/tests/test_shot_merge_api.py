# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""OSS API tests for shot delete/merge (works with both new and older mvdirector)."""

from __future__ import annotations

import threading
from pathlib import Path

from fastapi.testclient import TestClient
from mvdirector.comfy.profiles import frames_for
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    ContinuityMode,
    DraftGridSheet,
    Framing,
    Manifest,
    QCReport,
    RetryStrategy,
    Shot,
    ShotType,
    TimeSpan,
    VisualBible,
    VocalDynamics,
)

from songfilm_api import service as oss_service
from songfilm_api.config import Settings
from songfilm_api.extensions import DEFAULT_REQUEST_CONTEXT, get_extensions
from songfilm_api.main import create_app


def _approved_asset(path: str) -> AssetState:
    return AssetState(
        status=AssetStatus.PASSED,
        attempts=[
            Attempt(
                number=1,
                strategy=RetryStrategy.INITIAL,
                seed=7,
                prompt="p",
                path=path,
                qc=QCReport(passed=True, score=0.9),
            )
        ],
        attempts_allowed=3,
        selected_attempt=1,
        reviewer_approved=True,
        reviewer_approved_attempt=1,
        reviewer_approved_shot_type=ShotType.PERFORMANCE,
    )


def _shot(shot_id: str, index: int, start: float, end: float, **kw: object) -> Shot:
    audio_slice = kw.pop(
        "audio_slice",
        AudioSlice(
            path=f"assets/audio_slices/{shot_id}.wav",
            start=start,
            end=end,
            head_handle=0.0,
        ),
    )
    return Shot(
        id=shot_id,
        index=index,
        start=start,
        end=end,
        num_frames=max(1, round((end - start) * 24)),
        type=ShotType.PERFORMANCE,
        framing=Framing.MEDIUM,
        section="Verse 1",
        setting="Main Stage",
        audio_slice=audio_slice,  # type: ignore[arg-type]
        still_prompt=f"Still {shot_id}",
        motion_prompt=f"Motion {shot_id}",
        still=_approved_asset(f"assets/stills/{shot_id}_1.png"),
        video=_approved_asset(f"assets/videos/{shot_id}_1.mp4"),
        **kw,  # type: ignore[arg-type]
    )


def test_oss_merge_or_delete_shot_end_to_end(tmp_path: Path) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        created = tc.post("/api/projects", json={"title": "Merge OSS", "demo_mode": True})
        assert created.status_code == 201, created.text
        pid = created.json()["id"]

        project = oss_service.open_project(pid)
        project.state.save_manifest(
            Manifest(
                title="Merge OSS",
                duration=12.0,
                fps=24,
                visual_bible=VisualBible(concept="Stage performance"),
                shots=[
                    _shot("s001", 0, 0.0, 4.0),
                    _shot("s002", 1, 4.0, 7.5),
                    _shot("s003", 2, 7.5, 12.0, continuity=ContinuityMode.CONTINUE),
                ],
            )
        )
        oss_service._save_project_meta(
            pid,
            still_approvals={"s001": "approved", "s002": "approved", "s003": "approved"},
            video_approvals={"s001": "approved", "s002": "approved", "s003": "approved"},
            video_prompts_approved=True,
        )

        # Invalid direction on shot 0 rejected with 400.
        bad_first = tc.post(f"/api/projects/{pid}/shots/s001/merge", json={"merge_into": "prev"})
        assert bad_first.status_code == 400, bad_first.text

        # Invalid merge_into payload rejected with 422.
        bad_val = tc.post(f"/api/projects/{pid}/shots/s002/merge", json={"merge_into": "invalid"})
        assert bad_val.status_code == 422, bad_val.text

        # Traversal and invalid shot_ids rejected cleanly.
        bad_trav = tc.post(f"/api/projects/{pid}/shots/..%2Fetc/merge", json={"merge_into": "prev"})
        assert bad_trav.status_code in (400, 404), bad_trav.text
        bad_id = tc.post(f"/api/projects/{pid}/shots/bad.id/merge", json={"merge_into": "prev"})
        assert bad_id.status_code == 400, bad_id.text

        # Unknown shot_id rejected with 404.
        missing = tc.post(f"/api/projects/{pid}/shots/s999/merge", json={"merge_into": "prev"})
        assert missing.status_code == 404, missing.text

        # Merge middle shot s002 into prev (s001).
        merged = tc.post(f"/api/projects/{pid}/shots/s002/merge", json={"merge_into": "prev"})
        assert merged.status_code == 200, merged.text
        body = merged.json()
        shots = body["manifest"]["shots"]
        assert [s["id"] for s in shots] == ["s001", "s003"]
        assert (shots[0]["start"], shots[0]["end"]) == (0.0, 7.5)
        assert shots[0]["still"]["status"] == "passed"
        assert shots[0]["video"]["status"] == "pending"
        assert shots[0]["video"]["superseded_through"] == 1
        assert shots[1]["continuity"] == "cut"
        assert shots[1]["video"]["status"] == "passed"
        assert "s002" not in body["still_approvals"]
        assert "s002" not in body["video_approvals"]
        assert body["still_approvals"]["s001"] == "approved"
        assert body["video_approvals"]["s001"] == "pending"
        assert body["still_approvals"]["s003"] == "approved"
        assert body["video_approvals"]["s003"] == "approved"
        assert body["video_prompts_approved"] is False

        # Merging the remaining 7.5s + 4.5s = 12.0s succeeds; then deleting the last shot fails.
        merged_last = tc.post(f"/api/projects/{pid}/shots/s003/merge", json={"merge_into": "prev"})
        assert merged_last.status_code == 200, merged_last.text
        assert [s["id"] for s in merged_last.json()["manifest"]["shots"]] == ["s001"]

        cannot_delete_last = tc.post(f"/api/projects/{pid}/shots/s001/merge", json={})
        assert cannot_delete_last.status_code == 400, cannot_delete_last.text


def test_oss_merge_rejects_exceeding_max_duration(tmp_path: Path) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Too Long", "demo_mode": True}).json()["id"]
        project = oss_service.open_project(pid)
        project.state.save_manifest(
            Manifest(
                title="Too Long",
                duration=14.0,
                fps=24,
                visual_bible=VisualBible(concept="Stage"),
                shots=[
                    _shot("s001", 0, 0.0, 7.0),
                    _shot("s002", 1, 7.0, 14.0),
                ],
            )
        )
        res = tc.post(f"/api/projects/{pid}/shots/s002/merge", json={"merge_into": "prev"})
        assert res.status_code == 400, res.text
        assert "exceeding" in res.json()["detail"].lower()


def test_oss_merge_steps_assembled_stage_back_and_clears_cut_and_final_render(
    tmp_path: Path,
) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Assembled Cut", "demo_mode": True}).json()[
            "id"
        ]
        project = oss_service.open_project(pid)
        project.state.save_manifest(
            Manifest(
                title="Assembled Cut",
                duration=9.0,
                fps=24,
                visual_bible=VisualBible(concept="Stage"),
                shots=[
                    _shot("s001", 0, 0.0, 3.0),
                    _shot("s002", 1, 3.0, 6.0),
                    _shot("s003", 2, 6.0, 9.0),
                ],
            )
        )
        oss_service._save_project_meta(
            pid,
            stage="assembled",
            assembled_video_path="output/final_cut.mp4",
            still_approvals={"s001": "approved", "s002": "approved", "s003": "approved"},
            video_approvals={"s001": "approved", "s002": "approved", "s003": "approved"},
            video_prompts_approved=True,
        )
        get_extensions().metadata_store.update_project(
            pid,
            {
                "final_render": {
                    "run_id": "run-done",
                    "status": "completed",
                    "resolution": "720p",
                    "width": 1280,
                    "height": 720,
                    "mode": "upscale",
                    "total_shots": 3,
                    "completed_shots": 3,
                }
            },
            DEFAULT_REQUEST_CONTEXT,
        )

        res = tc.post(f"/api/projects/{pid}/shots/s002/merge", json={"merge_into": "prev"})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["stage"] == "videos_review"
        assert body["assembled_video_path"] is None
        assert body["final_render"] is None
        assert body["still_approvals"] == {"s001": "approved", "s003": "approved"}
        assert body["video_approvals"] == {"s001": "pending", "s003": "approved"}


def test_oss_merge_omitted_body_defaults_boundaries_and_ref_cleanup(tmp_path: Path) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        # Unknown project returns 404.
        missing_proj = tc.post("/api/projects/nonexistent/shots/s001/merge")
        assert missing_proj.status_code == 404, missing_proj.text

        pid = tc.post("/api/projects", json={"title": "Defaults", "demo_mode": True}).json()["id"]

        # Merging before manifest exists returns 400.
        no_manifest = tc.post(f"/api/projects/{pid}/shots/s001/merge")
        assert no_manifest.status_code == 400, no_manifest.text

        project = oss_service.open_project(pid)
        project.state.save_manifest(
            Manifest(
                title="Defaults",
                duration=9.0,
                fps=24,
                visual_bible=VisualBible(concept="Stage"),
                shots=[
                    _shot("s001", 0, 0.0, 3.0),
                    _shot(
                        "s002",
                        1,
                        3.0,
                        6.0,
                        continuity=ContinuityMode.CONTINUE,
                        transition_in="blend",
                    ),
                    _shot(
                        "s003",
                        2,
                        6.0,
                        9.0,
                        tail_cutaway_at_seconds=1.5,
                        tail_cutaway_source_shot_id="s001",
                    ),
                ],
                draft_grids=[
                    DraftGridSheet(
                        id="grid_v1",
                        section="Verse 1",
                        sheet_path="assets/grids/grid_v1.png",
                        shot_ids=["s001", "s002", "s003"],
                        panel_paths={
                            "s001": "assets/grids/p1.png",
                            "s002": "assets/grids/p2.png",
                        },
                    )
                ],
            )
        )

        # Extra unknown fields rejected by StrictSchema.
        extra_field = tc.post(
            f"/api/projects/{pid}/shots/s002/merge",
            json={"merge_into": "prev", "unexpected": True},
        )
        assert extra_field.status_code == 422, extra_field.text

        # Explicit merge_into='next' on the last shot is rejected with 400.
        bad_last = tc.post(f"/api/projects/{pid}/shots/s003/merge", json={"merge_into": "next"})
        assert bad_last.status_code == 400, bad_last.text

        # Omitted request body on shot 0 defaults to merge_into='next', clears shot 0 continuity
        # and transition_in, and scrubs dangling references to s001.
        merged_first = tc.post(f"/api/projects/{pid}/shots/s001/merge")
        assert merged_first.status_code == 200, merged_first.text
        manifest_out = merged_first.json()["manifest"]
        shots = manifest_out["shots"]
        assert [s["id"] for s in shots] == ["s002", "s003"]
        assert (shots[0]["start"], shots[0]["end"]) == (0.0, 6.0)
        assert shots[0]["index"] == 0
        assert shots[0]["continuity"] == "cut"
        assert shots[0]["transition_in"] is None
        assert shots[1]["index"] == 1
        assert shots[1].get("tail_cutaway_source_shot_id") is None
        assert manifest_out["draft_grids"][0]["shot_ids"] == ["s002", "s003"]
        assert "s001" not in manifest_out["draft_grids"][0]["panel_paths"]


def test_oss_merge_conflicts_with_active_render_lock_final_render_and_autopilot(
    tmp_path: Path,
) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Conflicts", "demo_mode": True}).json()["id"]
        project = oss_service.open_project(pid)
        project.state.save_manifest(
            Manifest(
                title="Conflicts",
                duration=8.0,
                fps=24,
                visual_bible=VisualBible(concept="Stage"),
                shots=[_shot("s001", 0, 0.0, 4.0), _shot("s002", 1, 4.0, 8.0)],
            )
        )

        # 1. Active lock-free render claim in another thread -> 409.
        acquired = threading.Event()
        release = threading.Event()

        def _hold_claim() -> None:
            with oss_service._claim_render_targets(pid, ["s002"]):
                acquired.set()
                release.wait(timeout=5.0)

        t = threading.Thread(target=_hold_claim)
        t.start()
        try:
            assert acquired.wait(timeout=2.0)
            res_claim = tc.post(f"/api/projects/{pid}/shots/s002/merge")
            assert res_claim.status_code == 409, res_claim.text
        finally:
            release.set()
            t.join(timeout=2.0)

        # 2. Held cross-process project.run_lock() -> 409 (ProjectLocked).
        with project.run_lock():
            res_lock = tc.post(f"/api/projects/{pid}/shots/s002/merge")
            assert res_lock.status_code == 409, res_lock.text

        # 3. Active offline final_render -> 409 (and final_render is not wiped).
        store = get_extensions().metadata_store
        store.update_project(
            pid,
            {"final_render": {"run_id": "fr-live", "status": "running", "resolution": "720p"}},
            DEFAULT_REQUEST_CONTEXT,
        )
        res_fr = tc.post(f"/api/projects/{pid}/shots/s002/merge")
        assert res_fr.status_code == 409, res_fr.text
        row = store.get_project(pid, DEFAULT_REQUEST_CONTEXT)
        assert row is not None and row["final_render"]["run_id"] == "fr-live"
        store.update_project(pid, {"final_render": None}, DEFAULT_REQUEST_CONTEXT)

        # 4. Active autopilot -> 409.
        store.update_project(
            pid,
            {"autopilot": {"run_id": "ap-live", "status": "running"}},
            DEFAULT_REQUEST_CONTEXT,
        )
        res_ap = tc.post(f"/api/projects/{pid}/shots/s002/merge")
        assert res_ap.status_code == 409, res_ap.text
        store.update_project(pid, {"autopilot": None}, DEFAULT_REQUEST_CONTEXT)

        # Manifest remains untouched after all 409 conflicts.
        assert [s.id for s in project.load_manifest().shots] == ["s001", "s002"]


def test_oss_merge_quantizes_handles_frames_preserves_budget_and_clears_stale_metadata(
    tmp_path: Path,
) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Parity", "demo_mode": True}).json()["id"]
        project = oss_service.open_project(pid)
        vcfg = project.config.video
        project.state.save_manifest(
            Manifest(
                title="Parity",
                duration=12.0,
                fps=24,
                visual_bible=VisualBible(concept="Stage"),
                shots=[
                    _shot(
                        "s001",
                        0,
                        0.0,
                        3.0,
                        audio_slice=AudioSlice(
                            path="assets/audio_slices/s001.wav",
                            start=0.0,
                            end=3.5,
                            head_handle=0.0,
                            mute_spans=[TimeSpan(start=3.0, end=3.5)],
                        ),
                    ),
                    _shot(
                        "s002",
                        1,
                        3.0,
                        6.0,
                        coverage_group="cov_a",
                        tail_cutaway_at_seconds=1.5,
                        tail_cutaway_source_shot_id="s003",
                        vocal_dynamics=VocalDynamics(pre_onset_silence_seconds=0.45),
                    ),
                    _shot("s003", 2, 6.0, 9.5, coverage_group="cov_b"),
                ],
            )
        )

        # Merge s001 into next (s002): verifies handle quantization, frame grid, positive retry
        # budget, duet inner-handle mute isolation, and unconditional cutaway/coverage/pre-onset
        # cleanup across both mvdirector#305 and base-wave3 compat paths.
        res = tc.post(f"/api/projects/{pid}/shots/s001/merge", json={"merge_into": "next"})
        assert res.status_code == 200, res.text
        merged_s002 = res.json()["manifest"]["shots"][0]
        assert merged_s002["id"] == "s002"
        assert (merged_s002["start"], merged_s002["end"]) == (0.0, 6.0)
        expected_slice_end = round(min(12.0, 6.0 + vcfg.handle_seconds), 4)
        assert merged_s002["audio_slice"]["start"] == 0.0
        assert merged_s002["audio_slice"]["end"] == expected_slice_end
        assert merged_s002["audio_slice"]["head_handle"] == 0.0
        assert merged_s002["audio_slice"]["mute_spans"] == []
        assert merged_s002["num_frames"] == frames_for(
            expected_slice_end - 0.0, 24, vcfg.frame_multiple, vcfg.frame_offset
        )
        assert merged_s002["video"]["attempts_allowed"] > len(merged_s002["video"]["attempts"])
        assert merged_s002.get("coverage_group") is None
        assert merged_s002.get("tail_cutaway_at_seconds") is None
        assert merged_s002.get("tail_cutaway_source_shot_id") is None
        assert merged_s002["vocal_dynamics"].get("pre_onset_silence_seconds") is None

        # Pairwise overlapping adjacent shots are rejected with 400.
        project.state.save_manifest(
            Manifest(
                title="Overlap",
                duration=8.0,
                fps=24,
                visual_bible=VisualBible(concept="Stage"),
                shots=[
                    _shot("s001", 0, 0.0, 4.5),
                    _shot("s002", 1, 3.5, 8.0),
                ],
            )
        )
        overlap_res = tc.post(f"/api/projects/{pid}/shots/s002/merge", json={"merge_into": "prev"})
        assert overlap_res.status_code == 400, overlap_res.text
        assert "overlap" in overlap_res.json()["detail"].lower()
