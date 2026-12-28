# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-42 hot-path manifest reuse, QC report rendering, and targeted config push."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector import api as mvd_api
from mvdirector.config import CONFIG_FILENAME
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Manifest,
    QCReport,
    RetryStrategy,
    ReviewDecision,
    Shot,
    ShotType,
    VisualBible,
)
from mvdirector.project import Project

from songfilm_api import service
from songfilm_api.schemas import (
    ShotPromptUpdate,
    UpdatePipelineSettingsRequest,
    UpdatePromptsRequest,
)


def _make_attempt(number: int, rel_path: str, *, passed: bool = True) -> Attempt:
    return Attempt(
        number=number,
        strategy=RetryStrategy.INITIAL,
        seed=100 + number,
        prompt="wide angle acoustic rehearsal room",
        path=rel_path,
        qc=QCReport(passed=passed, score=0.91 if passed else 0.35),
    )


def _seed_studio_project(
    client: TestClient,
    *,
    still_status: AssetStatus = AssetStatus.PASSED,
    video_status: AssetStatus = AssetStatus.PASSED,
    with_manifest: bool = True,
) -> tuple[str, Path]:
    created = client.post(
        "/api/projects",
        json={"title": "Hot Path Reuse Fixture", "demo_mode": True},
    )
    assert created.status_code == 201
    pid = created.json()["id"]
    project = service.open_project(pid)
    if not with_manifest:
        return pid, project.root

    shots: list[Shot] = []
    for idx in range(3):
        sid = f"s{idx + 1:03d}"
        still_rel = f"assets/stills/{sid}_001.png"
        video_rel = f"assets/videos/{sid}_001.mp4"
        for rel in (still_rel, video_rel):
            dest = project.path(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"fixture-media")
        shots.append(
            Shot(
                id=sid,
                index=idx,
                start=float(idx * 3),
                end=float((idx + 1) * 3),
                audio_slice=AudioSlice(
                    path=f"assets/audio_slices/{sid}.wav",
                    start=float(idx * 3),
                    end=float((idx + 1) * 3),
                    head_handle=0.0,
                ),
                num_frames=73,
                type=ShotType.PERFORMANCE if idx % 2 == 0 else ShotType.BROLL,
                setting="Rehearsal Room",
                still_prompt=f"camera frames shot {sid} in warm stage light",
                motion_prompt=f"steady tracking move across shot {sid}",
                still=AssetState(
                    status=still_status if idx == 0 else AssetStatus.PASSED,
                    selected_attempt=1,
                    attempts=[
                        _make_attempt(1, still_rel, passed=(still_status is AssetStatus.PASSED))
                    ],
                ),
                video=AssetState(
                    status=video_status if idx == 0 else AssetStatus.PASSED,
                    selected_attempt=1,
                    attempts=[
                        _make_attempt(1, video_rel, passed=(video_status is AssetStatus.PASSED))
                    ],
                ),
            )
        )

    manifest_kwargs: dict[str, Any] = {
        "title": "Hot Path Reuse Fixture",
        "duration": 9.0,
        "fps": 24,
        "visual_bible": VisualBible(concept="Minimalist live room session"),
        "shots": shots,
    }
    if "approval_schema_version" in Manifest.model_fields:
        manifest_kwargs["approval_schema_version"] = 1
    manifest = Manifest(**manifest_kwargs)
    project.save_manifest(manifest)
    service._save_project_meta(pid, stage="stills_review")
    return pid, project.root


def _install_open_and_load_counters(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, int]:
    counts = {"open_project": 0, "load_manifest": 0}
    orig_open = service.open_project
    orig_load = Project.load_manifest

    def _counted_open(*args: Any, **kwargs: Any) -> Project:
        counts["open_project"] += 1
        return orig_open(*args, **kwargs)

    def _counted_load(self: Project, *args: Any, **kwargs: Any) -> Manifest:
        counts["load_manifest"] += 1
        return orig_load(self, *args, **kwargs)

    monkeypatch.setattr(service, "open_project", _counted_open)
    monkeypatch.setattr(Project, "load_manifest", _counted_load)
    return counts


def test_build_project_detail_loads_manifest_once_and_matches_qc_report(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """build_project_detail renders qc_report from the single loaded manifest."""
    pid, _ = _seed_studio_project(client)
    expected_qc = mvd_api.qc_report(
        service.open_project(pid, read_only=True), markdown=True, by_profile=True
    )

    counts = _install_open_and_load_counters(monkeypatch)
    detail = service.build_project_detail(pid)

    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 1
    assert detail.manifest is not None
    assert len(detail.manifest.shots) == 3
    assert detail.qc_report_markdown == expected_qc


def test_build_project_detail_honors_monkeypatched_qc_report_and_load_status(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Custom mvd_api.qc_report or mvd_api.load_status hooks remain honored."""
    pid, _ = _seed_studio_project(client)
    qc_calls: list[bool] = []
    status_calls: list[bool] = []
    orig_load_status = mvd_api.load_status

    def _custom_qc(_project: Any, *, markdown: bool = False, by_profile: bool = False) -> str:
        qc_calls.append(markdown and by_profile)
        return "custom-qc-summary"

    def _custom_load_status(project_dir: Any, *args: Any, **kwargs: Any) -> Any:
        status_calls.append(True)
        return orig_load_status(project_dir, *args, **kwargs)

    monkeypatch.setattr(mvd_api, "qc_report", _custom_qc)
    monkeypatch.setattr(mvd_api, "load_status", _custom_load_status)

    proj = service.open_project(pid, read_only=True)
    pre_manifest = proj.load_manifest()
    with service._preloaded_project_detail(pid, project=proj, manifest=pre_manifest):
        detail = service.build_project_detail(pid)

    assert detail.qc_report_markdown == "custom-qc-summary"
    assert qc_calls == [True]
    assert status_calls == [True]


def test_build_project_detail_handles_missing_and_symlinked_manifest_safely(
    client: TestClient, tmp_path: Path
) -> None:
    """Missing manifest returns None cleanly and symlinked manifest.json is refused."""
    pid_empty, _ = _seed_studio_project(client, with_manifest=False)
    empty_detail = service.build_project_detail(pid_empty)
    assert empty_detail.manifest is None
    assert empty_detail.qc_report_markdown is None

    pid_sym, root_sym = _seed_studio_project(client)
    outside = tmp_path / "outside_manifest.json"
    outside.write_text((root_sym / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    (root_sym / "manifest.json").unlink()
    (root_sym / "manifest.json").symlink_to(outside)

    sym_detail = service.build_project_detail(pid_sym)
    assert sym_detail.manifest is None
    assert sym_detail.qc_report_markdown is None


def test_review_still_and_video_approve_reuse_single_manifest_load(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Approving PASSED stills and videos avoids redundant reloads and reuses open project state."""
    pid, _ = _seed_studio_project(client)

    counts = _install_open_and_load_counters(monkeypatch)
    still_detail = service.review_project_still(pid, "s001", decision="approve")
    assert still_detail.still_approvals["s001"] == "approved"
    assert still_detail.manifest is not None
    assert getattr(still_detail.manifest.shot("s001").still, "reviewer_approved", False) is True
    assert counts["open_project"] == 1
    # LocalStateStore merge_shot_updates performs 1 locked read-modify-write; 0 redundant reloads.
    assert counts["load_manifest"] == 2

    # Idempotent re-approve performs 0 writes and exactly 1 manifest load.
    counts["open_project"] = 0
    counts["load_manifest"] = 0
    still_repeat = service.review_project_still(pid, "s001", decision="approve")
    assert still_repeat.still_approvals["s001"] == "approved"
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 1

    counts["open_project"] = 0
    counts["load_manifest"] = 0
    video_detail = service.review_project_video(pid, "s001", decision="approve")
    assert video_detail.video_approvals["s001"] == "approved"
    assert video_detail.manifest is not None
    s1_vid = video_detail.manifest.shot("s001")
    assert getattr(s1_vid.video, "reviewer_approved", False) is True
    assert s1_vid.review.decision is ReviewDecision.APPROVED
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 2

    counts["open_project"] = 0
    counts["load_manifest"] = 0
    video_repeat = service.review_project_video(pid, "s001", decision="approve")
    assert video_repeat.video_approvals["s001"] == "approved"
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 1


def test_review_approve_with_patch_shots_state_store_loads_manifest_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When state.patch_shots succeeds (no local reload), first-time approve loads manifest once."""
    pid, _ = _seed_studio_project(client)
    patched: list[dict[str, Any]] = []
    orig_open = service.open_project
    counts = {"open_project": 0, "load_manifest": 0}
    orig_load = Project.load_manifest

    def _spied_load(self: Project, *args: Any, **kwargs: Any) -> Manifest:
        counts["load_manifest"] += 1
        return orig_load(self, *args, **kwargs)

    def _spied_open(*args: Any, **kwargs: Any) -> Project:
        counts["open_project"] += 1
        proj = orig_open(*args, **kwargs)

        def _fake_patch_shots(
            shot_updates: dict[str, dict[str, Any]], **_kw: Any
        ) -> tuple[bool, None]:
            patched.append(dict(shot_updates))
            return True, None

        monkeypatch.setattr(proj.state, "patch_shots", _fake_patch_shots, raising=False)
        return proj

    monkeypatch.setattr(service, "open_project", _spied_open)
    monkeypatch.setattr(Project, "load_manifest", _spied_load)

    detail = service.review_project_still(pid, "s001", decision="approve")
    assert detail.still_approvals["s001"] == "approved"
    assert detail.manifest is not None
    assert getattr(detail.manifest.shot("s001").still, "reviewer_approved", False) is True
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 1
    assert len(patched) == 1
    assert "s001" in patched[0]


def test_review_exhausted_still_and_video_promote_and_reflect_fresh_manifest(
    client: TestClient,
) -> None:
    """Exhausted promotions via mvd_api.approve reload fresh manifest state accurately."""
    pid, _ = _seed_studio_project(
        client,
        still_status=AssetStatus.EXHAUSTED,
        video_status=AssetStatus.EXHAUSTED,
    )
    still_detail = service.review_project_still(pid, "s001", decision="approve")
    assert still_detail.manifest is not None
    assert still_detail.manifest.shot("s001").still.status is AssetStatus.PASSED
    assert still_detail.manifest.shot("s001").still.accepted_by_reviewer is True

    video_detail = service.review_project_video(pid, "s001", decision="approve")
    assert video_detail.manifest is not None
    assert video_detail.manifest.shot("s001").video.accepted_by_reviewer is True


def test_approve_all_stills_reuses_single_manifest_load_when_all_passed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """approve_all_stills avoids redundant manifest reloads when no exhausted promotions occur."""
    pid, _ = _seed_studio_project(client)
    counts = _install_open_and_load_counters(monkeypatch)

    detail = service.approve_all_stills(pid)
    assert detail.manifest is not None
    for sid in ("s001", "s002", "s003"):
        assert detail.still_approvals[sid] == "approved"
        assert getattr(detail.manifest.shot(sid).still, "reviewer_approved", False) is True
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 2

    counts["open_project"] = 0
    counts["load_manifest"] = 0
    repeat_detail = service.approve_all_stills(pid)
    assert repeat_detail.manifest is not None
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 1


def test_update_prompts_reuses_single_manifest_load_and_rejects_unplanned_project(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """update_prompts loads manifest once on fast shot edits and rejects missing manifests."""
    pid_empty, _ = _seed_studio_project(client, with_manifest=False)
    with pytest.raises(service.HTTPException) as exc_info:
        service.update_prompts(
            pid_empty,
            UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", still_prompt="new scene")]),
        )
    assert exc_info.value.status_code == 400

    pid, _ = _seed_studio_project(client)
    counts = _install_open_and_load_counters(monkeypatch)
    detail = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(id="s001", still_prompt="close framing under warm tungsten lamp")
            ]
        ),
    )
    assert detail.manifest is not None
    assert "warm tungsten lamp" in detail.manifest.shot("s001").still_prompt
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 1


def test_update_pipeline_settings_uses_targeted_config_push_and_reuses_project(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """update_pipeline_settings pushes only config.yaml when push_paths succeeds and opens once."""
    pid, _ = _seed_studio_project(client)
    pushed_paths: list[list[str]] = []
    full_pushes: list[str] = []
    orig_open = service.open_project
    open_calls = 0

    def _spied_open(*args: Any, **kwargs: Any) -> Project:
        nonlocal open_calls
        open_calls += 1
        proj = orig_open(*args, **kwargs)
        orig_push = proj.storage.push

        def _spy_push_paths(paths: list[str]) -> bool:
            pushed_paths.append(list(paths))
            return True

        def _spy_push() -> None:
            full_pushes.append("push")
            orig_push()

        monkeypatch.setattr(proj.storage, "push_paths", _spy_push_paths, raising=False)
        monkeypatch.setattr(proj.storage, "push", _spy_push)
        return proj

    monkeypatch.setattr(service, "open_project", _spied_open)

    detail = service.update_pipeline_settings(
        pid,
        UpdatePipelineSettingsRequest(prefer_vocal_onset=True),
    )
    assert detail.pipeline_settings.prefer_vocal_onset is True
    assert open_calls == 1
    assert pushed_paths == [[CONFIG_FILENAME]]
    assert full_pushes == []


def test_update_pipeline_settings_falls_back_to_full_push_when_targeted_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When storage.push_paths returns False (targeted sync disabled), full push() runs."""
    pid, _ = _seed_studio_project(client)
    full_pushes: list[str] = []
    orig_open = service.open_project

    def _spied_open(*args: Any, **kwargs: Any) -> Project:
        proj = orig_open(*args, **kwargs)
        orig_push = proj.storage.push

        def _spy_push() -> None:
            full_pushes.append("push")
            orig_push()

        monkeypatch.setattr(proj.storage, "push_paths", lambda _paths: False, raising=False)
        monkeypatch.setattr(proj.storage, "push", _spy_push)
        return proj

    monkeypatch.setattr(service, "open_project", _spied_open)

    detail = service.update_pipeline_settings(
        pid,
        UpdatePipelineSettingsRequest(prefer_vocal_onset=True),
    )
    assert detail.pipeline_settings.prefer_vocal_onset is True
    assert full_pushes == ["push"]


def test_preloaded_detail_context_is_single_use_project_scoped_and_thread_isolated(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preloaded detail state is consumed once, ignores other projects, and is thread-local."""
    pid_a, _ = _seed_studio_project(client)
    pid_b, _ = _seed_studio_project(client)
    proj_a = service.open_project(pid_a, read_only=True)
    manifest_a = proj_a.load_manifest()

    counts = _install_open_and_load_counters(monkeypatch)

    # Mismatched project_id must NOT consume or receive pid_a's preloaded state.
    with service._preloaded_project_detail(pid_a, project=proj_a, manifest=manifest_a):
        detail_b = service.build_project_detail(pid_b)
        assert detail_b.id == pid_b
        assert counts["open_project"] == 1
        assert counts["load_manifest"] == 1

        # First call for pid_a consumes preloaded state (0 extra opens/loads).
        detail_a1 = service.build_project_detail(pid_a)
        assert detail_a1.id == pid_a
        assert counts["open_project"] == 1
        assert counts["load_manifest"] == 1

        # Second call inside the same context must NOT reuse consumed state.
        detail_a2 = service.build_project_detail(pid_a)
        assert detail_a2.id == pid_a
        assert counts["open_project"] == 2
        assert counts["load_manifest"] == 2

    # Exception inside context resets ContextVar cleanly.
    with (
        pytest.raises(RuntimeError, match="boom"),
        service._preloaded_project_detail(pid_a, project=proj_a, manifest=manifest_a),
    ):
        raise RuntimeError("boom")
    assert service._PRELOADED_DETAIL_STATE.get() is None

    # Concurrent threads have isolated ContextVars.
    barrier = threading.Barrier(4)
    results: list[tuple[str, bool]] = []
    lock = threading.Lock()

    def _worker(target_pid: str) -> None:
        p = service.open_project(target_pid, read_only=True)
        m = p.load_manifest()
        with service._preloaded_project_detail(target_pid, project=p, manifest=m):
            barrier.wait(timeout=5.0)
            det = service.build_project_detail(target_pid)
        with lock:
            results.append((det.id, service._PRELOADED_DETAIL_STATE.get() is None))

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(_worker, pid_a if i % 2 == 0 else pid_b) for i in range(4)]
        for f in futs:
            f.result()

    assert sorted(r[0] for r in results) == sorted([pid_a, pid_b, pid_a, pid_b])
    assert all(r[1] is True for r in results)


def test_update_prompts_preserves_corrupt_manifest_error_and_rejects_symlink(
    client: TestClient, tmp_path: Path
) -> None:
    """Corrupt manifest raises ConfigError instead of 'unplanned', and symlinks return 400."""
    from mvdirector.errors import ConfigError

    pid_bad, root_bad = _seed_studio_project(client)
    (root_bad / "manifest.json").write_text("{not-valid-json", encoding="utf-8")
    with pytest.raises(ConfigError):
        service.update_prompts(
            pid_bad,
            UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", still_prompt="edited scene")]),
        )

    pid_sym, root_sym = _seed_studio_project(client)
    outside = tmp_path / "external_manifest.json"
    outside.write_text((root_sym / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    (root_sym / "manifest.json").unlink()
    (root_sym / "manifest.json").symlink_to(outside)
    with pytest.raises(service.HTTPException) as exc_info:
        service.update_prompts(
            pid_sym,
            UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", still_prompt="edited scene")]),
        )
    assert exc_info.value.status_code == 400


def test_http_hot_path_end_to_end_flows_avoid_redundant_manifest_loads(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Composed HTTP routes reuse open project/manifest state end-to-end."""
    pid, _ = _seed_studio_project(client)
    counts = _install_open_and_load_counters(monkeypatch)

    resp_get = client.get(f"/api/projects/{pid}")
    assert resp_get.status_code == 200
    assert resp_get.json()["qc_report_markdown"]
    assert counts == {"open_project": 1, "load_manifest": 1}

    counts["open_project"] = 0
    counts["load_manifest"] = 0
    resp_prompts = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": "s002", "still_prompt": "medium shot in dim acoustic loft"}]},
    )
    assert resp_prompts.status_code == 200
    assert "dim acoustic loft" in resp_prompts.json()["manifest"]["shots"][1]["still_prompt"]
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 1

    counts["open_project"] = 0
    counts["load_manifest"] = 0
    resp_still = client.post(
        f"/api/projects/{pid}/stills/s001/review",
        json={"decision": "approve"},
    )
    assert resp_still.status_code == 200
    assert resp_still.json()["still_approvals"]["s001"] == "approved"
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 2

    counts["open_project"] = 0
    counts["load_manifest"] = 0
    resp_settings = client.patch(
        f"/api/projects/{pid}/settings",
        json={"prefer_vocal_onset": True},
    )
    assert resp_settings.status_code == 200
    assert resp_settings.json()["pipeline_settings"]["prefer_vocal_onset"] is True
    assert counts["open_project"] == 1
    assert counts["load_manifest"] == 1


def test_update_prompts_fast_shot_patch_skips_has_manifest_and_preserves_error_semantics(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Fast shot patch skips has_manifest() on normal edits while keeping error handling exact."""
    from mvdirector.errors import ConfigError
    from mvdirector.store import LocalStateStore

    patched_calls: list[dict[str, Any]] = []
    has_manifest_calls = 0
    orig_has_manifest = LocalStateStore.has_manifest

    def _counted_has_manifest(self: LocalStateStore) -> bool:
        nonlocal has_manifest_calls
        has_manifest_calls += 1
        return orig_has_manifest(self)

    def _fake_patch_shots(
        self: LocalStateStore, shot_updates: dict[str, dict[str, Any]], **_kw: Any
    ) -> tuple[bool, None]:
        patched_calls.append(dict(shot_updates))
        return True, None

    monkeypatch.setattr(LocalStateStore, "has_manifest", _counted_has_manifest)
    monkeypatch.setattr(LocalStateStore, "patch_shots", _fake_patch_shots, raising=False)

    pid, _ = _seed_studio_project(client)
    counts = _install_open_and_load_counters(monkeypatch)
    has_manifest_calls = 0

    detail = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[ShotPromptUpdate(id="s001", still_prompt="close view on studio mic")]
        ),
    )
    assert detail.manifest is not None
    assert "studio mic" in detail.manifest.shot("s001").still_prompt
    assert has_manifest_calls == 0
    assert counts == {"open_project": 1, "load_manifest": 1}
    assert len(patched_calls) == 1 and "s001" in patched_calls[0]

    pid_empty, _ = _seed_studio_project(client, with_manifest=False)
    with pytest.raises(service.HTTPException) as missing_exc:
        service.update_prompts(
            pid_empty,
            UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", still_prompt="edited")]),
        )
    assert missing_exc.value.status_code == 400

    pid_bad, root_bad = _seed_studio_project(client)
    (root_bad / "manifest.json").write_text("{corrupt-json", encoding="utf-8")
    with pytest.raises(ConfigError):
        service.update_prompts(
            pid_bad,
            UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", still_prompt="edited")]),
        )

    pid_sym, root_sym = _seed_studio_project(client)
    outside = tmp_path / "fast_patch_outside_manifest.json"
    outside.write_text((root_sym / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    (root_sym / "manifest.json").unlink()
    (root_sym / "manifest.json").symlink_to(outside)
    with pytest.raises(service.HTTPException) as sym_exc:
        service.update_prompts(
            pid_sym,
            UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s001", still_prompt="edited")]),
        )
    assert sym_exc.value.status_code == 400


def test_choose_take_and_approve_still_prompts_reuse_open_state(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """approve_still_prompts and choose_project_take (no-op and change) reuse open project state."""
    pid, _ = _seed_studio_project(client)
    project = service.open_project(pid)
    alt_rel = "assets/stills/s001_002.png"
    alt_path = project.path(alt_rel)
    alt_path.parent.mkdir(parents=True, exist_ok=True)
    alt_path.write_bytes(b"fixture-media-alt")
    manifest = project.load_manifest()
    manifest.shot("s001").still.attempts.append(_make_attempt(2, alt_rel, passed=True))
    project.save_manifest(manifest)

    counts = _install_open_and_load_counters(monkeypatch)
    approved_detail = service.approve_still_prompts(pid)
    assert approved_detail.prompts_approved is True
    assert counts == {"open_project": 1, "load_manifest": 1}

    counts["open_project"] = 0
    counts["load_manifest"] = 0
    noop_detail = service.choose_project_take(pid, "s001", kind="still", attempt=1)
    assert noop_detail.manifest is not None
    assert noop_detail.manifest.shot("s001").still.selected_attempt == 1
    assert counts == {"open_project": 1, "load_manifest": 1}

    counts["open_project"] = 0
    counts["load_manifest"] = 0
    changed_detail = service.choose_project_take(pid, "s001", kind="still", attempt=2)
    assert changed_detail.manifest is not None
    assert changed_detail.manifest.shot("s001").still.selected_attempt == 2
    assert counts == {"open_project": 1, "load_manifest": 1}


def test_approve_all_stills_promotes_exhausted_shots_and_reflects_fresh_state(
    client: TestClient,
) -> None:
    """approve_all_stills reloads manifest after promoting exhausted shots via mvd_api.approve."""
    pid, _ = _seed_studio_project(client, still_status=AssetStatus.EXHAUSTED)
    detail = service.approve_all_stills(pid)
    assert detail.manifest is not None
    s1 = detail.manifest.shot("s001")
    assert s1.still.status is AssetStatus.PASSED
    assert s1.still.accepted_by_reviewer is True
    for sid in ("s001", "s002", "s003"):
        assert detail.still_approvals[sid] == "approved"
        assert getattr(detail.manifest.shot(sid).still, "reviewer_approved", False) is True


def test_update_pipeline_settings_falls_back_to_full_push_when_push_paths_unsupported(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When storage lacks push_paths, update_pipeline_settings falls back to storage.push()."""
    pid, _ = _seed_studio_project(client)
    full_pushes: list[str] = []
    open_calls = 0
    orig_open = service.open_project

    def _spied_open(*args: Any, **kwargs: Any) -> Project:
        nonlocal open_calls
        open_calls += 1
        proj = orig_open(*args, **kwargs)
        assert not hasattr(proj.storage, "push_paths")
        orig_push = proj.storage.push

        def _spy_push() -> None:
            full_pushes.append("push")
            orig_push()

        monkeypatch.setattr(proj.storage, "push", _spy_push)
        return proj

    monkeypatch.setattr(service, "open_project", _spied_open)

    detail = service.update_pipeline_settings(
        pid,
        UpdatePipelineSettingsRequest(prefer_vocal_onset=True),
    )
    assert detail.pipeline_settings.prefer_vocal_onset is True
    assert open_calls == 1
    assert full_pushes == ["push"]


def test_single_arg_build_project_detail_wrapper_remains_compatible(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Single-argument build_project_detail wrappers stay compatible with preloaded detail reuse."""
    pid, _ = _seed_studio_project(client)
    wrapper_calls: list[str] = []
    orig_detail = service.build_project_detail

    def _single_arg_wrapper(project_id: str) -> Any:
        wrapper_calls.append(project_id)
        return orig_detail(project_id)

    monkeypatch.setattr(service, "build_project_detail", _single_arg_wrapper)
    counts = _install_open_and_load_counters(monkeypatch)

    detail = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[ShotPromptUpdate(id="s001", still_prompt="low angle stage light")]
        ),
    )
    assert detail.manifest is not None
    assert "low angle stage light" in detail.manifest.shot("s001").still_prompt
    assert wrapper_calls == [pid]
    assert counts == {"open_project": 1, "load_manifest": 1}
