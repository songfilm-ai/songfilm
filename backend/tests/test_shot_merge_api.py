# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""OSS API tests for shot delete/merge (works with both new and older mvdirector)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    ContinuityMode,
    Framing,
    Manifest,
    QCReport,
    RetryStrategy,
    Shot,
    ShotType,
    VisualBible,
)

from songfilm_api import service as oss_service
from songfilm_api.config import Settings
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
        audio_slice=AudioSlice(
            path=f"assets/audio_slices/{shot_id}.wav",
            start=start,
            end=end,
            head_handle=0.0,
        ),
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
