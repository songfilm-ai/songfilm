# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for lock-free concurrent edits during OSS renders."""

from __future__ import annotations

import functools
import inspect
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from songfilm_api import service
from songfilm_api.config import Settings, set_settings
from songfilm_api.main import create_app


def _make_client(tmp_path: Path) -> TestClient:
    set_settings(Settings(data_dir=tmp_path / "data"))
    return TestClient(create_app())


def test_apply_fix_and_cleanup_preview_succeed_while_stills_render_in_flight(
    tmp_path: Path, monkeypatch
) -> None:
    """Fast edits (Co-Director apply-fix, cleanup preview) must not 409 during stills."""
    try:
        with _make_client(tmp_path) as client:
            create_res = client.post(
                "/api/projects",
                json={"title": "Concurrent Render Track", "demo_mode": True},
            )
            assert create_res.status_code in (200, 201), create_res.text
            pid = create_res.json()["id"]

            assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
            assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200
            assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200

            detail = client.get(f"/api/projects/{pid}").json()
            shots = detail["manifest"]["shots"]
            assert len(shots) >= 2
            s0, s1 = shots[0]["id"], shots[1]["id"]

            entered = threading.Event()
            release = threading.Event()
            orig_generate = service.mvd_api.generate
            supports_lock_free = "hold_project_lock" in inspect.signature(orig_generate).parameters

            @functools.wraps(orig_generate)
            def _gated_generate(*args, **kwargs):
                if supports_lock_free:
                    assert kwargs.get("hold_project_lock") is False
                entered.set()
                release.wait(10.0)
                return orig_generate(*args, **kwargs)

            monkeypatch.setattr(service.mvd_api, "generate", _gated_generate)

            gen_errors: list[BaseException] = []

            def _run_stills() -> None:
                try:
                    res = client.post(
                        f"/api/projects/{pid}/stills/generate",
                        json={"shot_ids": [s0]},
                    )
                    assert res.status_code == 200, res.text
                except BaseException as exc:
                    gen_errors.append(exc)

            worker = threading.Thread(target=_run_stills)
            worker.start()
            try:
                assert entered.wait(10.0), "stills generation did not reach mvd_api.generate"

                # 1. Co-Director Apply Fix (prompt-only) on s1 succeeds immediately (200, NOT 409!)
                fix_res = client.post(
                    f"/api/projects/{pid}/assistant/apply-fix",
                    json={
                        "shot_id": s1,
                        "still_prompt": "Warm sunset silhouette across rooftop stage",
                        "target_asset": "prompt_only",
                        "regenerate_now": False,
                    },
                )
                assert fix_res.status_code == 200, fix_res.text

                # 2. Dry-run GET /cleanup succeeds without acquiring the write lock.
                clean_res = client.get(f"/api/projects/{pid}/cleanup")
                assert clean_res.status_code == 200, clean_res.text

                # 3. Deleting assets mid-render could remove files the render has written but
                # not recorded yet, so it is refused.
                delete_res = client.post(f"/api/projects/{pid}/cleanup")
                assert delete_res.status_code == 409, delete_res.text

                # 4. A second render of the shot already rendering is refused before any edit.
                clash_res = client.post(
                    f"/api/projects/{pid}/assistant/apply-fix",
                    json={
                        "shot_id": s0,
                        "still_prompt": "Clashing prompt that must not be saved",
                        "target_asset": "still",
                        "regenerate_now": True,
                    },
                )
                assert clash_res.status_code == 409, clash_res.text
            finally:
                release.set()
                worker.join(15.0)

            assert not gen_errors, gen_errors
            after = client.get(f"/api/projects/{pid}").json()
            shots_by_id = {s["id"]: s for s in after["manifest"]["shots"]}
            assert shots_by_id[s1]["still_prompt"] == "Warm sunset silhouette across rooftop stage"
            assert shots_by_id[s0]["still_prompt"] != "Clashing prompt that must not be saved"
            # Once the render finishes, deletion is allowed again.
            assert client.post(f"/api/projects/{pid}/cleanup").status_code == 200
    finally:
        set_settings(None)


def test_live_progress_stack_preserves_parallel_runs() -> None:
    """Exiting one concurrent _track_live_progress context must keep the sibling run visible."""
    pid = "proj_parallel_progress_stack"
    with service._track_live_progress(pid, operation="stills", label="Shot 1", shot_id="s001"):
        assert service._LIVE_PROGRESS[pid]["shot_id"] == "s001"
        with service._track_live_progress(
            pid, operation="repair_still", label="Shot 2", shot_id="s002"
        ):
            assert service._LIVE_PROGRESS[pid]["shot_id"] == "s002"
        # After s002 exits, s001 must remain active in _LIVE_PROGRESS.
        assert pid in service._LIVE_PROGRESS
        assert service._LIVE_PROGRESS[pid]["shot_id"] == "s001"
    assert pid not in service._LIVE_PROGRESS


def _claim_in_thread(project_id: str, shot_ids, *, exclusive: bool = False) -> int | None:
    """Try a claim from a fresh thread (separate context); return the HTTP status on refusal."""
    outcome: list[int | None] = []

    def _attempt() -> None:
        try:
            with service._claim_render_targets(project_id, shot_ids, exclusive=exclusive):
                outcome.append(None)
        except HTTPException as exc:
            outcome.append(exc.status_code)

    worker = threading.Thread(target=_attempt)
    worker.start()
    worker.join(5.0)
    return outcome[0]


def test_render_claims_allow_disjoint_shots_and_refuse_overlaps() -> None:
    pid = "proj_render_claims"
    with service._claim_render_targets(pid, ["s001", "s002"]):
        assert _claim_in_thread(pid, ["s003"]) is None
        assert _claim_in_thread(pid, ["s002", "s004"]) == 409
        assert _claim_in_thread(pid, None) == 409
        # An assemble-style claim reserves no shots but still blocks deletion.
        assert _claim_in_thread(pid, []) is None
        assert _claim_in_thread(pid, None, exclusive=True) == 409
        # Nested work in the same context reuses the outer claim instead of deadlocking.
        with service._claim_render_targets(pid, ["s001"]):
            service._ensure_no_render_conflict(pid, ["s001"])
    assert pid not in service._RENDER_CLAIMS
    assert _claim_in_thread(pid, None, exclusive=True) is None


def test_whole_project_claim_blocks_everything_and_releases_on_error() -> None:
    pid = "proj_render_claims_whole"
    with pytest.raises(RuntimeError), service._claim_render_targets(pid, None):
        assert _claim_in_thread(pid, ["s001"]) == 409
        assert _claim_in_thread(pid, []) is None
        raise RuntimeError("render failed")
    assert pid not in service._RENDER_CLAIMS
    assert _claim_in_thread(pid, ["s001"]) is None
