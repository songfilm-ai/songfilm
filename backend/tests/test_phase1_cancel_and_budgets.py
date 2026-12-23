# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Phase 1 tests: cooperative cancellation, final render cancel, video redo cap, GPU budget."""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.models import AssetKind, AssetStatus

from songfilm_api import service
from songfilm_api.extensions import RequestContext, ThreadJobRunner, get_extensions, set_extensions
from songfilm_api.schemas import FinalRenderJob
from songfilm_api.service import ComfyCancelledError


def _create_planned_project(
    client: TestClient,
    *,
    demo_mode: bool = True,
    with_stills: bool = False,
    with_videos: bool = False,
) -> tuple[str, str]:
    created = client.post(
        "/api/projects",
        json={
            "title": "Phase 1 Guardrails Project",
            "music_style": "Indie electronic rock, 120 BPM",
            "director_guidance": "Moody stage lighting with atmospheric haze",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan_res.status_code == 200, plan_res.text
    shot_id = plan_res.json()["manifest"]["shots"][0]["id"]
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    if with_stills or with_videos:
        stills_res = client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"skip_preflight": True},
        )
        assert stills_res.status_code == 200
        assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    if with_videos:
        assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
        vid_res = client.post(
            f"/api/projects/{pid}/videos/generate",
            json={"draft": True},
        )
        assert vid_res.status_code == 200
        assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200
    if not demo_mode:
        mode_res = client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False})
        assert mode_res.status_code == 200, mode_res.text
    return pid, shot_id


def test_interrupt_project_comfy_cancels_active_event_and_leased_client_prompts(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, _ = _create_planned_project(client, demo_mode=False)

    cancelled_prompts: list[str] = []
    fallback_interrupts: list[str] = []
    base_url_opened: list[str] = []

    class _FakeLeasedClient:
        def set_progress_callback(self, _cb: Any) -> None:
            return None

        def active_prompt_ids(self) -> list[str]:
            return ["prompt-111", "prompt-222"]

        def cancel_prompt(self, prompt_id: str) -> None:
            cancelled_prompts.append(prompt_id)

        def interrupt(self) -> None:
            fallback_interrupts.append("leased")

        def free_memory(self, **_kwargs: Any) -> None:
            return None

    class _FakeBaseComfyClient:
        def __init__(self, cfg: Any) -> None:
            base_url_opened.append(cfg.base_url)

        def __enter__(self) -> _FakeBaseComfyClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def interrupt(self) -> None:
            fallback_interrupts.append("base_url")

    class _FakeProvider:
        @contextmanager
        def lease(self, _project: Any) -> Iterator[_FakeLeasedClient]:
            yield _FakeLeasedClient()

    class _FakeResolver:
        def resolve(self, *_args: Any, **_kwargs: Any) -> _FakeProvider:
            return _FakeProvider()

    monkeypatch.setattr(service, "ComfyClient", _FakeBaseComfyClient)

    started = threading.Event()
    observed_cancel_set = threading.Event()

    def _fake_generate(scoped: Any, kinds: Any, **kwargs: Any) -> Any:
        cancel_ev = kwargs.get("cancel_event")
        assert isinstance(cancel_ev, threading.Event)
        provider = kwargs["comfy_provider"]
        with provider.lease(scoped):
            started.set()
            assert cancel_ev.wait(timeout=5.0)
            observed_cancel_set.set()
            raise ComfyCancelledError("cancelled")

    monkeypatch.setattr(service.mvd_api, "generate", _fake_generate)

    status_holder: list[int] = []
    prev_ext = get_extensions()
    set_extensions(dataclasses.replace(prev_ext, comfy_provider_resolver=_FakeResolver()))  # type: ignore[arg-type]
    try:

        def _worker() -> None:
            res = client.post(
                f"/api/projects/{pid}/stills/generate",
                json={"skip_preflight": False},
            )
            status_holder.append(res.status_code)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        assert started.wait(timeout=5.0)

        interrupt_res = client.post(f"/api/projects/{pid}/comfy/interrupt")
        assert interrupt_res.status_code == 200
        assert interrupt_res.json()["interrupted"] is True
        assert observed_cancel_set.wait(timeout=5.0)
        t.join(timeout=5.0)
    finally:
        set_extensions(prev_ext)

    assert cancelled_prompts == ["prompt-111", "prompt-222"]
    assert fallback_interrupts == []
    assert base_url_opened == []
    # ComfyCancelledError must be handled cleanly as 4xx, never an unhandled 500.
    assert status_holder == [400]


def test_interrupt_project_comfy_falls_back_to_client_interrupt_when_no_prompt_ids(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, _ = _create_planned_project(client, demo_mode=False)
    leased_interrupts: list[str] = []
    base_url_opened: list[str] = []

    class _NoPromptIdClient:
        def set_progress_callback(self, _cb: Any) -> None:
            return None

        def active_prompt_ids(self) -> list[str]:
            return []

        def interrupt(self) -> None:
            leased_interrupts.append("interrupt")

        def free_memory(self, **_kwargs: Any) -> None:
            return None

    class _BaseComfyClient:
        def __init__(self, cfg: Any) -> None:
            base_url_opened.append(cfg.base_url)

        def __enter__(self) -> _BaseComfyClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def interrupt(self) -> None:
            return None

    monkeypatch.setattr(service, "ComfyClient", _BaseComfyClient)
    provider = service._ProgressTrackingComfyProvider(
        pid, _StaticDummyProvider(_NoPromptIdClient())
    )
    with service._register_active_run_cancel(pid) as ev, provider.lease(service.open_project(pid)):
        res = client.post(f"/api/projects/{pid}/comfy/interrupt")
        assert res.status_code == 200
        assert ev.is_set()

    assert leased_interrupts == ["interrupt"]
    assert base_url_opened == []


class _StaticDummyProvider:
    def __init__(self, client_obj: Any) -> None:
        self._client = client_obj

    @contextmanager
    def lease(self, _project: Any) -> Iterator[Any]:
        yield self._client


def test_pause_autopilot_cancels_active_stage_mid_run(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, _ = _create_planned_project(client, demo_mode=True)
    in_stills = threading.Event()
    saw_cancel = threading.Event()

    def _blocking_generate(scoped: Any, kinds: Any, **kwargs: Any) -> Any:
        cancel_ev = kwargs.get("cancel_event")
        assert isinstance(cancel_ev, threading.Event)
        in_stills.set()
        if cancel_ev.wait(timeout=5.0):
            saw_cancel.set()
            raise ComfyCancelledError("paused mid-stage")
        raise AssertionError("cancel_event was not set by pause_autopilot")

    monkeypatch.setattr(service.mvd_api, "generate", _blocking_generate)

    start_res = client.post(f"/api/projects/{pid}/autopilot", json={"draft": True})
    assert start_res.status_code == 202, start_res.text
    assert in_stills.wait(timeout=10.0)

    pause_res = client.post(f"/api/projects/{pid}/autopilot/pause")
    assert pause_res.status_code == 200, pause_res.text
    assert pause_res.json()["autopilot"]["status"] == "paused"
    assert saw_cancel.wait(timeout=5.0)

    deadline = time.monotonic() + 5.0
    while service._autopilot_worker_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not service._autopilot_worker_alive(pid)

    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["autopilot"]["status"] == "paused"
    assert detail["autopilot"]["error"] is None


def test_thread_job_runner_cancel_and_final_render_cancel_lifecycle(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = ThreadJobRunner()
    ctx = RequestContext(tenant_id="default", user_id="u1")
    assert runner.cancel_final_render("missing-proj", ctx) is False

    pid, _ = _create_planned_project(client, demo_mode=True, with_videos=True)

    # Idle cancel is a safe no-op that does not fail or call interrupt_project_comfy.
    interrupt_calls: list[str] = []
    monkeypatch.setattr(service, "interrupt_project_comfy", lambda p: interrupt_calls.append(p))
    idle_cancel = client.post(f"/api/projects/{pid}/final-render/cancel")
    assert idle_cancel.status_code == 200
    assert interrupt_calls == []

    # Active final render cancellation propagates cancel_event and never overwrites "cancelled".
    render_started = threading.Event()
    allow_exit = threading.Event()
    saved_before = {s.id: s.video.status for s in service.open_project(pid).load_manifest().shots}

    def _blocking_generate(proj: Any, kinds: Any, **kwargs: Any) -> Any:
        cancel_ev = kwargs.get("cancel_event")
        assert isinstance(cancel_ev, threading.Event)
        render_started.set()
        assert cancel_ev.wait(timeout=5.0)
        allow_exit.wait(timeout=5.0)
        raise ComfyCancelledError("final render cancelled")

    monkeypatch.setattr(service.mvd_api, "generate", _blocking_generate)

    start_res = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert start_res.status_code == 202, start_res.text
    assert render_started.wait(timeout=5.0)

    cancel_res = client.post(f"/api/projects/{pid}/final-render/cancel")
    assert cancel_res.status_code == 200, cancel_res.text
    assert cancel_res.json()["final_render"]["status"] == "cancelled"
    allow_exit.set()

    # Wait briefly to verify background thread finishes without flipping "cancelled" to "failed".
    time.sleep(0.15)
    after = client.get(f"/api/projects/{pid}").json()
    assert after["final_render"]["status"] == "cancelled"
    assert after["final_render"]["error"] is None

    # Unfinished video states are restored instead of stranded in PENDING.
    after_manifest = service.open_project(pid).load_manifest()
    for shot in after_manifest.shots:
        assert shot.video.status is saved_before[shot.id]


def test_queued_final_render_cancelled_before_worker_starts_stays_cancelled(
    client: TestClient,
) -> None:
    pid, _ = _create_planned_project(client, demo_mode=True, with_videos=True)
    queued_targets: list[Callable[[], None]] = []
    cancelled_calls: list[str] = []

    class _DeferredJobRunner:
        def submit_final_render(
            self,
            project_id: str,
            job: FinalRenderJob,
            target: Callable[[], None],
            ctx: RequestContext,
        ) -> None:
            del project_id, job, ctx
            queued_targets.append(target)

        def cancel_final_render(self, project_id: str, ctx: RequestContext) -> bool:
            del ctx
            cancelled_calls.append(project_id)
            return True

    prev = get_extensions()
    set_extensions(dataclasses.replace(prev, job_runner=_DeferredJobRunner()))
    try:
        start_res = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
        assert start_res.status_code == 202
        assert len(queued_targets) == 1

        cancel_res = client.post(f"/api/projects/{pid}/final-render/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["final_render"]["status"] == "cancelled"
        assert cancelled_calls == [pid]

        # Deferred worker target must exit without flipping back to running/completed.
        queued_targets[0]()
        assert client.get(f"/api/projects/{pid}").json()["final_render"]["status"] == "cancelled"
    finally:
        set_extensions(prev)


def test_start_final_render_rejects_while_cancelled_worker_unwinds_and_fences_stale_worker(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, _ = _create_planned_project(client, demo_mode=True, with_videos=True)

    # Part 1: ThreadJobRunner tracks active unwinding worker and rejects restart with 409.
    unwinding_started = threading.Event()
    allow_old_exit = threading.Event()

    def _slow_unwind_generate(proj: Any, kinds: Any, **kwargs: Any) -> Any:
        del proj, kinds
        cancel_ev = kwargs.get("cancel_event")
        assert isinstance(cancel_ev, threading.Event)
        unwinding_started.set()
        assert cancel_ev.wait(timeout=5.0)
        allow_old_exit.wait(timeout=5.0)
        raise ComfyCancelledError("slow unwind complete")

    monkeypatch.setattr(service.mvd_api, "generate", _slow_unwind_generate)

    r1 = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert r1.status_code == 202, r1.text
    assert unwinding_started.wait(timeout=5.0)

    c1 = client.post(f"/api/projects/{pid}/final-render/cancel")
    assert c1.status_code == 200, c1.text
    assert c1.json()["final_render"]["status"] == "cancelled"

    # While old worker is still blocked unwinding, starting a new render must return 409.
    conflict = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert conflict.status_code == 409
    assert "still finishing" in conflict.json()["detail"]

    allow_old_exit.set()
    ctx = RequestContext(tenant_id="default")
    runner = get_extensions().job_runner
    deadline = time.monotonic() + 5.0
    while getattr(runner, "is_final_render_active", lambda *_a: False)(pid, ctx):
        if time.monotonic() >= deadline:
            raise AssertionError("Old final render worker did not exit in time")
        time.sleep(0.02)

    # Once the old worker finishes unwinding, restarting succeeds (202).
    monkeypatch.setattr(service.mvd_api, "generate", lambda proj, *_a, **_kw: proj.load_manifest())
    r_retry = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
    assert r_retry.status_code == 202, r_retry.text
    wait_deadline = time.monotonic() + 5.0
    while getattr(runner, "is_final_render_active", lambda *_a: False)(pid, ctx):
        if time.monotonic() >= wait_deadline:
            raise AssertionError("Restarted final render worker did not exit in time")
        time.sleep(0.02)
    assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200

    # Part 2: Even with a custom runner lacking is_final_render_active, run_id fencing prevents
    # a late-exiting old worker from mutating the newer render's status or manifest video states.
    submitted_targets: list[Callable[[], None]] = []

    class _NoActiveCheckRunner:
        def submit_final_render(
            self,
            project_id: str,
            job: FinalRenderJob,
            target: Callable[[], None],
            ctx: RequestContext,
        ) -> None:
            del project_id, job, ctx
            submitted_targets.append(target)

        def cancel_final_render(self, project_id: str, ctx: RequestContext) -> bool:
            del project_id, ctx
            return True

    old_entered = threading.Event()
    old_release = threading.Event()
    call_idx = 0

    def _fenced_generate(proj: Any, kinds: Any, **kwargs: Any) -> Any:
        nonlocal call_idx
        del kinds, kwargs
        call_idx += 1
        if call_idx == 1:
            old_entered.set()
            old_release.wait(timeout=5.0)
            raise RuntimeError("stale worker late failure")
        return proj.load_manifest()

    monkeypatch.setattr(service.mvd_api, "generate", _fenced_generate)
    prev = get_extensions()
    set_extensions(dataclasses.replace(prev, job_runner=_NoActiveCheckRunner()))
    try:
        r_old = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
        assert r_old.status_code == 202
        old_run_id = r_old.json()["final_render"]["run_id"]
        assert old_run_id

        old_thread = threading.Thread(target=submitted_targets[0], daemon=True)
        old_thread.start()
        assert old_entered.wait(timeout=5.0)

        c_old = client.post(f"/api/projects/{pid}/final-render/cancel")
        assert c_old.status_code == 200
        assert c_old.json()["final_render"]["status"] == "cancelled"

        # Start a new render while old_thread is still unwinding inside _fenced_generate.
        r_new = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "1080p"})
        assert r_new.status_code == 202
        new_run_id = r_new.json()["final_render"]["run_id"]
        assert new_run_id and new_run_id != old_run_id

        # Simulate the new render resetting a shot to PENDING before the stale worker exits.
        proj = service.open_project(pid)
        with proj.edit_manifest() as editable:
            first_shot_id = editable.shots[0].id
            editable.shots[0].video.status = AssetStatus.PENDING

        # Let the stale worker exit with an exception; it must not touch r_new or restore PASSED.
        old_release.set()
        old_thread.join(timeout=5.0)

        after_stale = client.get(f"/api/projects/{pid}").json()["final_render"]
        assert after_stale["run_id"] == new_run_id
        assert after_stale["status"] == "queued"
        assert after_stale["resolution"] == "1080p"
        assert service.open_project(pid).load_manifest().shot(first_shot_id).video.status is (
            AssetStatus.PENDING
        )
    finally:
        set_extensions(prev)


def test_cancel_final_render_handles_legacy_job_runner_without_cancel_method(
    client: TestClient,
) -> None:
    pid, _ = _create_planned_project(client, demo_mode=True, with_videos=True)

    class _LegacyRunner:
        def submit_final_render(
            self,
            project_id: str,
            job: FinalRenderJob,
            target: Callable[[], None],
            ctx: RequestContext,
        ) -> None:
            del project_id, job, target, ctx

    prev = get_extensions()
    set_extensions(dataclasses.replace(prev, job_runner=_LegacyRunner()))  # type: ignore[arg-type]
    try:
        start_res = client.post(f"/api/projects/{pid}/final-render", json={"resolution": "720p"})
        assert start_res.status_code == 202
        cancel_res = client.post(f"/api/projects/{pid}/final-render/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["final_render"]["status"] == "cancelled"
    finally:
        set_extensions(prev)


def test_interactive_video_redo_uses_interactive_redo_attempts_and_legacy_fallback(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _create_planned_project(client, demo_mode=True, with_videos=True)
    project = service.open_project(pid)
    before_attempts = len(project.load_manifest().shot(shot_id).video.attempts)
    expected_interactive = getattr(project.config.retry, "interactive_redo_attempts", 2)

    observed_allowed: list[int] = []

    def _fake_generate(scoped: Any, kinds: Any, **kwargs: Any) -> Any:
        observed_allowed.append(scoped.load_manifest().shot(shot_id).video.attempts_allowed)
        return scoped.load_manifest()

    monkeypatch.setattr(service.mvd_api, "generate", _fake_generate)

    res = client.post(
        f"/api/projects/{pid}/videos/{shot_id}/review",
        json={
            "decision": "reject",
            "note": "Keep subject movement steady through the chorus.",
            "regenerate_now": True,
            "draft": True,
        },
    )
    assert res.status_code == 200, res.text
    assert observed_allowed == [before_attempts + expected_interactive]

    # Legacy mvdirector fallback (reject without `attempts` kwarg) still caps video attempts.
    orig_reject = service.mvd_api.reject

    def _legacy_reject(
        project_dir: Any,
        sid: str,
        note: str,
        target: Any = AssetKind.VIDEO,
        *,
        remember: bool = False,
    ) -> None:
        orig_reject(project_dir, sid, note, target, remember=remember)

    monkeypatch.setattr(service.mvd_api, "reject", _legacy_reject)
    before_legacy = len(project.load_manifest().shot(shot_id).video.attempts)
    service.review_project_video(
        pid,
        shot_id,
        decision="reject",
        note="Tighten camera motion",
        regenerate_now=True,
        draft=True,
    )
    assert observed_allowed[-1] == before_legacy + expected_interactive

    # Deferred reject (regenerate_now=False) preserves full autonomous attempt budget.
    monkeypatch.setattr(service.mvd_api, "reject", orig_reject)
    before_deferred = len(project.load_manifest().shot(shot_id).video.attempts)
    service.review_project_video(
        pid,
        shot_id,
        decision="reject",
        note="Regenerate in next batch",
        regenerate_now=False,
    )
    refreshed = project.load_manifest().shot(shot_id)
    assert refreshed.video.attempts_allowed == (
        before_deferred + service._video_attempt_budget(project.config, refreshed.start)
    )


def test_max_gpu_seconds_per_run_settings_validation_and_propagation(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _create_planned_project(client, demo_mode=True, with_videos=True)

    # Default is None
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["pipeline_settings"]["max_gpu_seconds_per_run"] is None

    # Validation rejects non-positive, out-of-range, and bool values
    for bad_val in (0, -10.0, 86401.0, True):
        bad = client.patch(
            f"/api/projects/{pid}/settings",
            json={"max_gpu_seconds_per_run": bad_val},
        )
        assert bad.status_code == 422, f"Expected 422 for {bad_val!r}, got {bad.status_code}"

    from mvdirector.config import RetryConfig

    if "max_gpu_seconds_per_run" not in RetryConfig.model_fields:
        unsupported = client.patch(
            f"/api/projects/{pid}/settings",
            json={"max_gpu_seconds_per_run": 120.5},
        )
        assert unsupported.status_code == 400
        return

    # Valid setting persists to project.config.retry.max_gpu_seconds_per_run
    ok = client.patch(
        f"/api/projects/{pid}/settings",
        json={"max_gpu_seconds_per_run": 120.5},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["pipeline_settings"]["max_gpu_seconds_per_run"] == 120.5
    reopened = service.open_project(pid)
    assert getattr(reopened.config.retry, "max_gpu_seconds_per_run", None) == 120.5

    # Propagates into mvd_api.generate and mvd_api.upscale
    seen_gpu_budgets: list[tuple[str, Any]] = []
    real_generate = service.mvd_api.generate

    def _spy_generate(proj: Any, kinds: Any, **kwargs: Any) -> Any:
        seen_gpu_budgets.append(("generate", kwargs.get("max_gpu_seconds")))
        forwarded = {
            k: v for k, v in kwargs.items() if service._mvd_target_accepts(real_generate, k)
        }
        return real_generate(proj, kinds, **forwarded)

    monkeypatch.setattr(service.mvd_api, "generate", _spy_generate)
    gen_res = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"shot_ids": [shot_id], "skip_preflight": True},
    )
    assert gen_res.status_code == 200, gen_res.text
    assert ("generate", 120.5) in seen_gpu_budgets

    # Clearing setting back to null works cleanly
    cleared = client.patch(
        f"/api/projects/{pid}/settings",
        json={"max_gpu_seconds_per_run": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["pipeline_settings"]["max_gpu_seconds_per_run"] is None
    assert getattr(service.open_project(pid).config.retry, "max_gpu_seconds_per_run", None) is None
