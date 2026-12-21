# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Choosing one of a shot's other takes (including QC-rejected ones) without re-rendering."""

from __future__ import annotations

import shutil

from fastapi.testclient import TestClient
from mvdirector.models import Attempt, CheckResult, CheckStatus, QCReport, RetryStrategy
from mvdirector.project import Project

from songfilm_api import service


def _videos_approved(client: TestClient) -> tuple[str, Project, str]:
    pid = client.post("/api/projects", json={"title": "Takes", "demo_mode": True}).json()["id"]
    for path, body in (
        ("inputs/sample", None),
        ("plan", {}),
        ("prompts/approve", None),
        ("stills/generate", {}),
        ("stills/approve-all", None),
        ("video-prompts/approve", None),
        ("videos/generate", {}),
        ("videos/approve-all", None),
    ):
        res = client.post(f"/api/projects/{pid}/{path}", json=body)
        assert res.status_code == 200, (path, res.text)
    project = Project.open(service._project_root(pid))
    shot_id = project.load_manifest().shots[0].id
    return pid, project, shot_id


def _add_rejected_take(project: Project, shot_id: str, kind: str) -> int:
    """Copy the current take to a new file and record it as a QC-failed attempt."""
    with project.edit_manifest() as manifest:
        state = getattr(manifest.shot(shot_id), kind)
        current = state.active_attempt()
        assert current is not None and current.path
        number = max(a.number for a in state.attempts) + 1
        src = project.path(current.path)
        dest = src.with_name(f"{shot_id}_rejected_{number}{src.suffix}")
        shutil.copyfile(src, dest)
        state.attempts.append(
            Attempt(
                number=number,
                strategy=RetryStrategy.NEW_SEED,
                seed=7,
                prompt=current.prompt,
                path=str(dest.relative_to(project.root)),
                qc=QCReport(
                    passed=False,
                    score=0.2,
                    checks=[
                        CheckResult(
                            name="face_framing",
                            status=CheckStatus.FAILED,
                            hard=True,
                            detail="face is 26% of frame height; close_up needs 30%",
                        )
                    ],
                ),
            )
        )
    return number


def _choose(client: TestClient, pid: str, shot_id: str, kind: str, attempt: int):
    return client.post(
        f"/api/projects/{pid}/shots/{shot_id}/takes/choose",
        json={"kind": kind, "attempt": attempt},
    )


def test_choosing_a_rejected_still_resets_the_clip_and_needs_approval(client: TestClient) -> None:
    pid, project, shot_id = _videos_approved(client)
    take = _add_rejected_take(project, shot_id, "still")

    res = _choose(client, pid, shot_id, "still", take)
    assert res.status_code == 200, res.text
    body = res.json()
    shot = next(s for s in body["manifest"]["shots"] if s["id"] == shot_id)
    assert shot["still"]["selected_attempt"] == take
    assert shot["still"]["status"] == "passed"
    assert shot["still"]["accepted_by_reviewer"] is True  # it failed QC; a person chose it
    # The clip was rendered from the previous still, so it goes back to pending.
    assert shot["video"]["status"] == "pending"
    assert shot["video"]["selected_attempt"] is None
    assert body["still_approvals"][shot_id] == "pending"
    assert body["video_approvals"][shot_id] == "pending"
    # Other shots still have rendered videos, so Stage 4 remains unlocked.
    assert body["stage"] == "videos_review"
    assert body["video_prompts_approved"] is True
    assert shot_id in body["still_chosen_at"]

    # The chosen take can then be approved as usual.
    approve = client.post(
        f"/api/projects/{pid}/stills/{shot_id}/review", json={"decision": "approve"}
    )
    assert approve.status_code == 200, approve.text
    assert approve.json()["still_approvals"][shot_id] == "approved"


def test_choosing_the_current_take_changes_nothing(client: TestClient) -> None:
    pid, project, shot_id = _videos_approved(client)
    current = project.load_manifest().shot(shot_id).still.active_attempt()
    assert current is not None

    res = _choose(client, pid, shot_id, "still", current.number)
    assert res.status_code == 200
    assert res.json()["still_approvals"][shot_id] == "approved"
    assert res.json()["video_approvals"][shot_id] == "approved"
    assert res.json()["still_chosen_at"] == {}


def test_choosing_a_rejected_clip_keeps_the_still(client: TestClient) -> None:
    pid, project, shot_id = _videos_approved(client)
    take = _add_rejected_take(project, shot_id, "video")

    res = _choose(client, pid, shot_id, "video", take)
    assert res.status_code == 200, res.text
    body = res.json()
    shot = next(s for s in body["manifest"]["shots"] if s["id"] == shot_id)
    assert shot["video"]["selected_attempt"] == take
    assert shot["video"]["accepted_by_reviewer"] is True
    assert body["still_approvals"][shot_id] == "approved"
    assert body["video_approvals"][shot_id] == "pending"
    assert shot_id not in body["still_chosen_at"]


def test_choose_take_rejects_unknown_missing_or_escaping_takes(client: TestClient) -> None:
    pid, project, shot_id = _videos_approved(client)
    assert _choose(client, pid, shot_id, "still", 99).status_code == 404
    assert _choose(client, pid, "s999", "still", 1).status_code == 404
    assert _choose(client, pid, shot_id, "audio", 1).status_code == 422

    take = _add_rejected_take(project, shot_id, "still")
    with project.edit_manifest() as manifest:
        attempt = manifest.shot(shot_id).still.attempts[-1]
        assert attempt.path is not None
        project.path(attempt.path).unlink()
    assert _choose(client, pid, shot_id, "still", take).status_code == 410

    with project.edit_manifest() as manifest:
        manifest.shot(shot_id).still.attempts[-1].path = "../../outside.png"
    (project.root.parent.parent / "outside.png").write_bytes(b"x")
    # mvdirector's Project.path refuses paths outside the project before the file check.
    assert _choose(client, pid, shot_id, "still", take).status_code == 400


def test_choosing_active_exhausted_take_promotes_resets_video_approval_and_pushes_storage(
    client: TestClient, monkeypatch: object
) -> None:
    from mvdirector.models import AssetStatus

    pid, project, shot_id = _videos_approved(client)
    # Mark shot as EXHAUSTED with selected_attempt=None (active_attempt() returns latest attempt).
    with project.edit_manifest() as manifest:
        shot = manifest.shot(shot_id)
        latest = shot.still.attempts[-1]
        latest.qc = QCReport(
            passed=False,
            score=0.2,
            checks=[
                CheckResult(
                    name="sharpness",
                    status=CheckStatus.FAILED,
                    hard=True,
                    detail="too blurry",
                )
            ],
        )
        shot.still.selected_attempt = None
        shot.still.status = AssetStatus.EXHAUSTED
        shot.still.accepted_by_reviewer = False
        active_num = latest.number

    push_calls: list[str] = []
    orig_open = service.open_project

    def _spy_open(project_id: str, *, read_only: bool = False) -> Project:
        proj = orig_open(project_id, read_only=read_only)
        orig_push = proj.storage.push

        def _counting_push() -> None:
            push_calls.append(project_id)
            orig_push()

        proj.storage.push = _counting_push  # type: ignore[method-assign]
        return proj

    monkeypatch.setattr(service, "open_project", _spy_open)  # type: ignore[attr-defined]

    res = _choose(client, pid, shot_id, "still", active_num)
    assert res.status_code == 200, res.text
    body = res.json()
    shot_out = next(s for s in body["manifest"]["shots"] if s["id"] == shot_id)
    assert shot_out["still"]["status"] == "passed"
    assert shot_out["still"]["selected_attempt"] == active_num
    assert shot_out["still"]["accepted_by_reviewer"] is True
    assert shot_out["video"]["status"] == "pending"
    assert body["video_prompts_approved"] is True
    assert body["stage"] == "videos_review"
    assert shot_id in body["still_chosen_at"]
    # storage.push() was called both inside edit_manifest() and after _record_still_choice().
    assert len(push_calls) >= 2


def test_replan_clears_stale_still_choices_and_video_choice_keeps_video_prompt_approval(
    client: TestClient,
) -> None:
    pid, project, shot_id = _videos_approved(client)
    # Choosing a video take keeps video_prompts_approved=True.
    v_take = _add_rejected_take(project, shot_id, "video")
    v_res = _choose(client, pid, shot_id, "video", v_take)
    assert v_res.status_code == 200, v_res.text
    assert v_res.json()["video_prompts_approved"] is True

    # Choosing a still take records .songfilm_still_choices.json and keeps Stage 4 when clips exist.
    s_take = _add_rejected_take(project, shot_id, "still")
    s_res = _choose(client, pid, shot_id, "still", s_take)
    assert s_res.status_code == 200, s_res.text
    assert s_res.json()["video_prompts_approved"] is True
    assert shot_id in s_res.json()["still_chosen_at"]

    # A full re-plan removes stale still_chosen_at timestamps.
    replan = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert replan.status_code == 200, replan.text
    assert replan.json()["still_chosen_at"] == {}
    assert not (project.root / service._STILL_CHOICES_FILE).exists()


def test_repair_project_still_defaults_to_newly_generated_image_over_approved_take(
    client: TestClient, monkeypatch: object
) -> None:
    """In-place still repair shows the newly generated image by default even when QC rejects it."""
    from mvdirector.api import GenerateResult
    from mvdirector.models import AssetStatus, Attempt, RetryStrategy

    pid, project, shot_id = _videos_approved(client)
    with project.edit_manifest() as manifest:
        shot = manifest.shot(shot_id)
        shot.still.selected_attempt = 1
        shot.still.accepted_by_reviewer = True
        shot.still.status = AssetStatus.PASSED
        existing_rel = shot.still.attempts[0].path
        assert existing_rel is not None

    # 1. New renderable repair fails QC while mvdirector keeps selected_attempt=1 -> selects #2.
    def _fake_regressed_repair(
        scoped_proj: Project, target_id: str, **_kw: object
    ) -> GenerateResult:
        with scoped_proj.edit_manifest() as editable:
            s = editable.shot(target_id)
            next_num = max(a.number for a in s.still.attempts) + 1
            new_rel = f"assets/stills/{target_id}_repair_{next_num}.png"
            dst = scoped_proj.path(new_rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(scoped_proj.path(existing_rel).read_bytes())
            s.still.attempts.append(
                Attempt(
                    number=next_num,
                    seed=77,
                    prompt=s.still_prompt,
                    strategy=RetryStrategy.REPAIR_STILL,
                    path=new_rel,
                    regressed=True,
                    qc=QCReport(
                        passed=False,
                        score=0.45,
                        checks=[
                            CheckResult(
                                name="sharpness",
                                status=CheckStatus.FAILED,
                                hard=False,
                                detail="soft edge",
                            )
                        ],
                    ),
                )
            )
            s.still.selected_attempt = 1
            s.still.accepted_by_reviewer = True
            s.still.status = AssetStatus.EXHAUSTED
        return GenerateResult(scoped_proj, scoped_proj.load_manifest())

    monkeypatch.setattr(service.mvd_api, "repair_still", _fake_regressed_repair)  # type: ignore[attr-defined]
    detail = service.repair_project_still(pid, shot_id, instruction="Warm up the background glow")
    assert detail.manifest is not None
    repaired_shot = next(s for s in detail.manifest.shots if s.id == shot_id)
    assert repaired_shot.still.selected_attempt == 2
    assert repaired_shot.still.accepted_by_reviewer is False
    assert [a.number for a in repaired_shot.still.attempts] == [1, 2]
    assert detail.still_approvals[shot_id] == "pending"

    # 2. Failed repair without a generated image path must NOT clobber selected_attempt.
    def _fake_errored_repair(scoped_proj: Project, target_id: str, **_kw: object) -> GenerateResult:
        with scoped_proj.edit_manifest() as editable:
            s = editable.shot(target_id)
            next_num = max(a.number for a in s.still.attempts) + 1
            s.still.attempts.append(
                Attempt(
                    number=next_num,
                    seed=88,
                    prompt=s.still_prompt,
                    strategy=RetryStrategy.REPAIR_STILL,
                    path=None,
                    error="worker timeout",
                )
            )
            s.still.selected_attempt = 2
            s.still.status = AssetStatus.EXHAUSTED
        return GenerateResult(scoped_proj, scoped_proj.load_manifest())

    monkeypatch.setattr(service.mvd_api, "repair_still", _fake_errored_repair)  # type: ignore[attr-defined]
    detail_err = service.repair_project_still(pid, shot_id, instruction="Add subtle haze")
    assert detail_err.manifest is not None
    errored_shot = next(s for s in detail_err.manifest.shots if s.id == shot_id)
    assert errored_shot.still.selected_attempt == 2

    # 3. Multi-attempt repair that already selected a new attempt (> before_max) preserves it.
    def _fake_multi_repair(scoped_proj: Project, target_id: str, **_kw: object) -> GenerateResult:
        with scoped_proj.edit_manifest() as editable:
            s = editable.shot(target_id)
            base_num = max(a.number for a in s.still.attempts)
            for offset, score in ((1, 0.85), (2, 0.55)):
                n = base_num + offset
                new_rel = f"assets/stills/{target_id}_repair_{n}.png"
                dst = scoped_proj.path(new_rel)
                dst.write_bytes(scoped_proj.path(existing_rel).read_bytes())
                s.still.attempts.append(
                    Attempt(
                        number=n,
                        seed=90 + offset,
                        prompt=s.still_prompt,
                        strategy=RetryStrategy.REPAIR_STILL,
                        path=new_rel,
                        qc=QCReport(passed=False, score=score, checks=[]),
                    )
                )
            s.still.selected_attempt = base_num + 1
            s.still.status = AssetStatus.EXHAUSTED
        return GenerateResult(scoped_proj, scoped_proj.load_manifest())

    monkeypatch.setattr(service.mvd_api, "repair_still", _fake_multi_repair)  # type: ignore[attr-defined]
    detail_multi = service.repair_project_still(
        pid, shot_id, instruction="Increase contrast", attempts=2
    )
    assert detail_multi.manifest is not None
    multi_shot = next(s for s in detail_multi.manifest.shots if s.id == shot_id)
    assert multi_shot.still.selected_attempt == 4


def test_new_still_selection_waits_out_a_brief_concurrent_manifest_lock(
    client: TestClient,
) -> None:
    """A lock-free render's micro-lock must not turn a finished repair into ProjectLocked."""
    import threading
    import time

    pid, project, shot_id = _videos_approved(client)
    new_num = _add_rejected_take(project, shot_id, "still")
    with project.edit_manifest() as manifest:
        manifest.shot(shot_id).still.selected_attempt = 1
        manifest.shot(shot_id).still.accepted_by_reviewer = True

    held = threading.Event()

    def _hold_lock() -> None:
        with Project.open(service._project_root(pid)).run_lock():
            held.set()
            time.sleep(0.4)

    holder = threading.Thread(target=_hold_lock)
    holder.start()
    assert held.wait(5)
    try:
        assert service._select_new_still_attempt_if_needed(
            Project.open(service._project_root(pid)), shot_id, new_num - 1
        )
    finally:
        holder.join()
    shot = project.load_manifest().shot(shot_id)
    assert shot.still.selected_attempt == new_num
    assert shot.still.accepted_by_reviewer is False
