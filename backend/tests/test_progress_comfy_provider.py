# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for profile-aware progress-tracking ComfyEndpointProvider wrapping."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from mvdirector import api as mvd_api
from mvdirector.comfy.client import ComfyProgress
from mvdirector.comfy.provider import (
    ComfyEndpointProvider,
    ProfileAwareComfyProvider,
    StaticComfyProvider,
)
from mvdirector.project import Project

from songfilm_api import service
from songfilm_api.extensions import (
    RequestContext,
    SongFilmExtensions,
    WorkloadKind,
    set_extensions,
    use_request_context,
)


class _DummyComfyClient:
    def __init__(self) -> None:
        self.callbacks: list[Callable[[ComfyProgress], None] | None] = []
        self.current_callback: Callable[[ComfyProgress], None] | None = None
        self.free_calls = 0

    def set_progress_callback(self, callback: Callable[[ComfyProgress], None] | None) -> None:
        self.current_callback = callback
        self.callbacks.append(callback)

    def free_memory(self, *, unload_models: bool = True, free_memory: bool = True) -> None:
        del unload_models, free_memory
        self.free_calls += 1


class _RecordingProfileAwareProvider:
    def __init__(self) -> None:
        self.lease_calls: list[Project] = []
        self.profile_calls: list[tuple[Project, str, str]] = []
        self.clients: list[_DummyComfyClient] = []

    @contextmanager
    def lease(self, project: Project) -> Iterator[_DummyComfyClient]:
        self.lease_calls.append(project)
        client = _DummyComfyClient()
        self.clients.append(client)
        yield client

    @contextmanager
    def lease_for_profile(
        self,
        project: Project,
        *,
        profile_id: str,
        vram_class: str,
    ) -> Iterator[_DummyComfyClient]:
        self.profile_calls.append((project, profile_id, vram_class))
        client = _DummyComfyClient()
        self.clients.append(client)
        yield client


class _StaticResolver:
    def __init__(self, resolved: ComfyEndpointProvider | None) -> None:
        self._resolved = resolved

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
        del project_id, project, demo_mode, workload, shot_ids, ctx, shot_class
        return self._resolved


def test_comfy_provider_preserves_profile_aware_protocol_and_forwards_lease(
    tmp_path: Path,
) -> None:
    proj_root = tmp_path / "proj_profile"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    pid = "proj_profile_aware"
    inner = _RecordingProfileAwareProvider()

    set_extensions(SongFilmExtensions(comfy_provider_resolver=_StaticResolver(inner)))  # type: ignore[arg-type]
    try:
        wrapped = service._comfy_provider(
            pid,
            project,
            demo_mode=False,
            workload="still",
            shot_ids=["shot_001"],
        )
        assert isinstance(wrapped, service._ProgressTrackingComfyProvider)
        assert isinstance(wrapped, ProfileAwareComfyProvider)

        run_key = service._active_run_key(pid)
        with service._LIVE_PROGRESS_LOCK:
            service._LIVE_PROGRESS[pid] = {"active": True, "operation": "stills"}

        try:
            with wrapped.lease_for_profile(
                project,
                profile_id="still_tier2",
                vram_class="24gb",
            ) as leased:
                assert isinstance(leased, _DummyComfyClient)
                assert leased.current_callback is not None
                with service._ACTIVE_RUN_LOCK:
                    handle = service._ACTIVE_RUN_CANCELS.get(run_key)
                    assert handle is not None
                    assert id(leased) in handle.clients

                leased.current_callback(
                    ComfyProgress(prompt_id="prompt_1", state="running", percent=42.0)
                )
                with service._LIVE_PROGRESS_LOCK:
                    assert service._LIVE_PROGRESS[pid]["percent"] == 42.0

            assert inner.profile_calls == [(project, "still_tier2", "24gb")]
            assert inner.lease_calls == []
            assert leased.current_callback is None
            assert len(leased.callbacks) == 2
            assert leased.callbacks[-1] is None
            with service._ACTIVE_RUN_LOCK:
                assert service._ACTIVE_RUN_CANCELS.get(run_key) is None
        finally:
            with service._LIVE_PROGRESS_LOCK:
                service._LIVE_PROGRESS.pop(pid, None)
    finally:
        set_extensions(None)


def test_comfy_provider_non_profile_aware_does_not_implement_profile_protocol(
    tmp_path: Path,
) -> None:
    proj_root = tmp_path / "proj_static"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)

    set_extensions(
        SongFilmExtensions(comfy_provider_resolver=_StaticResolver(StaticComfyProvider()))
    )
    try:
        wrapped_static = service._comfy_provider(
            "proj_static",
            project,
            demo_mode=False,
            workload="video",
        )
        assert isinstance(wrapped_static, service._ProgressTrackingComfyProvider)
        assert not isinstance(wrapped_static, ProfileAwareComfyProvider)

        set_extensions(SongFilmExtensions(comfy_provider_resolver=_StaticResolver(None)))
        wrapped_default = service._comfy_provider(
            "proj_default",
            project,
            demo_mode=False,
            workload="video",
        )
        assert isinstance(wrapped_default, service._ProgressTrackingComfyProvider)
        assert not isinstance(wrapped_default, ProfileAwareComfyProvider)
    finally:
        set_extensions(None)


def test_lease_for_profile_cleans_up_tracking_and_vram_on_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj_root = tmp_path / "proj_err"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    pid = "proj_profile_err"
    inner = _RecordingProfileAwareProvider()

    prepare_calls = 0

    class _FakeLocalLLMAdapter:
        def prepare_for_media_run(self, *, base_url: str | None = None) -> None:
            nonlocal prepare_calls
            del base_url
            prepare_calls += 1

    monkeypatch.setattr(
        service,
        "_uses_shared_local_vram",
        lambda _p: (True, _FakeLocalLLMAdapter()),
    )

    with service._LOCAL_VRAM_STATE_LOCK:
        service._LOCAL_VRAM_OWNER.clear()
        service._ACTIVE_LOCAL_COMFY_LEASES.clear()
        service._LOCAL_LLM_DIRTY.clear()

    wrapped = service._wrap_progress_comfy_provider(
        pid,
        inner,  # type: ignore[arg-type]
        evict_on_exit=True,
    )
    assert isinstance(wrapped, ProfileAwareComfyProvider)

    with (
        pytest.raises(RuntimeError, match="boom"),
        wrapped.lease_for_profile(
            project,
            profile_id="hero_profile",
            vram_class="48gb",
        ) as leased,
    ):
        assert isinstance(leased, _DummyComfyClient)
        assert leased.current_callback is not None
        raise RuntimeError("boom")

    assert prepare_calls == 1
    assert inner.clients[0].current_callback is None
    assert inner.clients[0].free_calls == 1
    with service._ACTIVE_RUN_LOCK:
        assert service._ACTIVE_RUN_CANCELS.get(service._active_run_key(pid)) is None
    with service._LOCAL_VRAM_STATE_LOCK:
        assert service._ACTIVE_LOCAL_COMFY_LEASES == {}


def test_non_callable_lease_for_profile_and_idempotent_wrapping(tmp_path: Path) -> None:
    proj_root = tmp_path / "proj_boundary"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)

    class _NonCallableAttrProvider:
        lease_for_profile = None

        @contextmanager
        def lease(self, _proj: Project) -> Iterator[_DummyComfyClient]:
            yield _DummyComfyClient()

    class _StringAttrProvider:
        lease_for_profile = "not_a_callable"

        @contextmanager
        def lease(self, _proj: Project) -> Iterator[_DummyComfyClient]:
            yield _DummyComfyClient()

    w1 = service._wrap_progress_comfy_provider("p_nc", _NonCallableAttrProvider())  # type: ignore[arg-type]
    assert not isinstance(w1, ProfileAwareComfyProvider)

    w2 = service._wrap_progress_comfy_provider("p_str", _StringAttrProvider())  # type: ignore[arg-type]
    assert not isinstance(w2, ProfileAwareComfyProvider)

    inner = _RecordingProfileAwareProvider()
    once = service._wrap_progress_comfy_provider("p_idem", inner)  # type: ignore[arg-type]
    twice = service._wrap_progress_comfy_provider("p_idem", once)
    assert twice is once
    assert isinstance(twice, ProfileAwareComfyProvider)

    with twice.lease_for_profile(project, profile_id="p1", vram_class="16gb") as client:
        assert isinstance(client, _DummyComfyClient)
    assert len(inner.profile_calls) == 1


def test_minimal_client_and_cleanup_error_do_not_mask_primary_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj_root = tmp_path / "proj_cleanup_err"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    pid = "proj_cleanup_err"

    class _MinimalClient:
        pass

    class _MinimalProvider:
        @contextmanager
        def lease(self, _proj: Project) -> Iterator[_MinimalClient]:
            yield _MinimalClient()

        @contextmanager
        def lease_for_profile(
            self, _proj: Project, *, profile_id: str, vram_class: str
        ) -> Iterator[_MinimalClient]:
            del profile_id, vram_class
            yield _MinimalClient()

    wrapped_min = service._wrap_progress_comfy_provider(pid, _MinimalProvider())  # type: ignore[arg-type]
    assert isinstance(wrapped_min, ProfileAwareComfyProvider)
    with wrapped_min.lease_for_profile(project, profile_id="p", vram_class="8gb") as c:
        assert isinstance(c, _MinimalClient)

    class _BrokenCleanupClient:
        def __init__(self) -> None:
            self.free_called = 0

        def set_progress_callback(self, cb: Any) -> None:
            if cb is None:
                raise OSError("socket closed on clear")

        def free_memory(self, **_kw: Any) -> None:
            self.free_called += 1
            raise ConnectionError("comfy vanished")

    broken = _BrokenCleanupClient()

    class _BrokenProvider:
        @contextmanager
        def lease(self, _proj: Project) -> Iterator[_BrokenCleanupClient]:
            yield broken

        @contextmanager
        def lease_for_profile(
            self, _proj: Project, *, profile_id: str, vram_class: str
        ) -> Iterator[_BrokenCleanupClient]:
            del profile_id, vram_class
            yield broken

    class _FakeLLM:
        def prepare_for_media_run(self, *, base_url: str | None = None) -> None:
            del base_url

    monkeypatch.setattr(service, "_uses_shared_local_vram", lambda _p: (True, _FakeLLM()))
    with service._LOCAL_VRAM_STATE_LOCK:
        service._LOCAL_VRAM_OWNER.clear()
        service._ACTIVE_LOCAL_COMFY_LEASES.clear()
        service._LOCAL_LLM_DIRTY.clear()

    wrapped_broken = service._wrap_progress_comfy_provider(
        pid,
        _BrokenProvider(),  # type: ignore[arg-type]
        evict_on_exit=True,
    )
    assert isinstance(wrapped_broken, ProfileAwareComfyProvider)
    with (
        pytest.raises(ValueError, match="primary failure"),
        wrapped_broken.lease_for_profile(project, profile_id="p", vram_class="24gb"),
    ):
        raise ValueError("primary failure")

    # free_memory still attempted even though set_progress_callback(None) raised,
    # and VRAM owner was NOT erroneously marked as 'llm' after free_memory failed.
    assert broken.free_called == 1
    with service._LOCAL_VRAM_STATE_LOCK:
        assert service._ACTIVE_LOCAL_COMFY_LEASES == {}
        assert (
            service._LOCAL_VRAM_OWNER.get(service._local_vram_key(project.config.comfy.base_url))
            == "comfy"
        )
    with service._ACTIVE_RUN_LOCK:
        assert service._ACTIVE_RUN_CANCELS.get(service._active_run_key(pid)) is None


def test_prepare_for_media_run_failure_does_not_poison_vram_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj_root = tmp_path / "proj_prepare_fail"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    pid = "proj_prepare_fail"
    inner = _RecordingProfileAwareProvider()

    attempts = 0

    class _FlakyLLM:
        def prepare_for_media_run(self, *, base_url: str | None = None) -> None:
            nonlocal attempts
            del base_url
            attempts += 1
            if attempts == 1:
                raise TimeoutError("llm unload timed out")

    monkeypatch.setattr(service, "_uses_shared_local_vram", lambda _p: (True, _FlakyLLM()))
    with service._LOCAL_VRAM_STATE_LOCK:
        service._LOCAL_VRAM_OWNER.clear()
        service._ACTIVE_LOCAL_COMFY_LEASES.clear()
        service._LOCAL_LLM_DIRTY.clear()

    wrapped = service._wrap_progress_comfy_provider(pid, inner)  # type: ignore[arg-type]
    assert isinstance(wrapped, ProfileAwareComfyProvider)
    with (
        pytest.raises(TimeoutError, match="llm unload timed out"),
        wrapped.lease_for_profile(project, profile_id="p1", vram_class="24gb"),
    ):
        pass

    assert inner.profile_calls == []
    with service._LOCAL_VRAM_STATE_LOCK:
        assert service._ACTIVE_LOCAL_COMFY_LEASES == {}
        assert (
            service._LOCAL_VRAM_OWNER.get(service._local_vram_key(project.config.comfy.base_url))
            != "comfy"
        )

    # Next lease must retry prepare_for_media_run instead of skipping it.
    with wrapped.lease_for_profile(project, profile_id="p1", vram_class="24gb"):
        pass
    assert attempts == 2
    assert len(inner.profile_calls) == 1


def test_manual_cm_enter_exit_and_media_adapter_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    proj_root = tmp_path / "proj_cm"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    pid = "proj_cm"
    inner = _RecordingProfileAwareProvider()

    class _FakeAdapter:
        def resolve_provider(self, *, demo_mode: bool) -> ComfyEndpointProvider:
            del demo_mode
            return inner  # type: ignore[return-value]

    # Exercise fallback when comfy_provider_resolver returns None
    set_extensions(SongFilmExtensions(comfy_provider_resolver=_StaticResolver(None)))
    monkeypatch.setattr(service, "_media_engine_adapter", lambda: _FakeAdapter())
    try:
        wrapped = service._comfy_provider(pid, project, demo_mode=False, workload="video")
        assert isinstance(wrapped, ProfileAwareComfyProvider)

        # Mimic mvdirector.generation.runner manual __enter__ / __exit__(*exc_info)
        cm = wrapped.lease_for_profile(project, profile_id="video_hi", vram_class="48gb")
        leased = cm.__enter__()
        assert isinstance(leased, _DummyComfyClient)
        try:
            raise RuntimeError("runner error")
        except RuntimeError:
            cm.__exit__(*sys.exc_info())
    finally:
        set_extensions(None)

    assert inner.clients[0].current_callback is None
    with service._ACTIVE_RUN_LOCK:
        assert service._ACTIVE_RUN_CANCELS.get(service._active_run_key(pid)) is None


def test_concurrent_shared_client_and_stress_leases_cleanup(tmp_path: Path) -> None:
    proj_root = tmp_path / "proj_stress"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    pid = "proj_stress"

    shared_client = _DummyComfyClient()

    class _SharedProvider:
        @contextmanager
        def lease(self, _proj: Project) -> Iterator[_DummyComfyClient]:
            yield shared_client

        @contextmanager
        def lease_for_profile(
            self, _proj: Project, *, profile_id: str, vram_class: str
        ) -> Iterator[_DummyComfyClient]:
            del profile_id, vram_class
            yield shared_client

    wrapped = service._wrap_progress_comfy_provider(pid, _SharedProvider())  # type: ignore[arg-type]
    assert isinstance(wrapped, ProfileAwareComfyProvider)

    # 1. Overlapping leases on the SAME shared client must not clear callback or handle early.
    run_key = service._active_run_key(pid)
    with wrapped.lease(project) as c1:
        assert c1 is shared_client
        with wrapped.lease_for_profile(project, profile_id="p_a", vram_class="24gb") as c2:
            assert c2 is shared_client
            assert shared_client.current_callback is not None
        # Inner lease exited, outer lease is STILL active -> callback & handle stay registered.
        assert shared_client.current_callback is not None
        with service._ACTIVE_RUN_LOCK:
            handle = service._ACTIVE_RUN_CANCELS.get(run_key)
            assert handle is not None
            assert id(shared_client) in handle.clients

    # Both exited -> callback cleared and tracking empty.
    assert shared_client.current_callback is None
    with service._ACTIVE_RUN_LOCK:
        assert service._ACTIVE_RUN_CANCELS.get(run_key) is None

    # 2. High-concurrency stress test: 16 threads x 25 mixed lease/lease_for_profile calls
    mixed_inner = _RecordingProfileAwareProvider()
    stress_wrapped = service._wrap_progress_comfy_provider(pid, mixed_inner)  # type: ignore[arg-type]
    assert isinstance(stress_wrapped, ProfileAwareComfyProvider)
    errors: list[BaseException] = []

    def _worker(idx: int) -> None:
        try:
            for step in range(25):
                cm = (
                    stress_wrapped.lease_for_profile(
                        project,
                        profile_id=f"prof_{idx % 4}",
                        vram_class="24gb",
                    )
                    if (idx + step) % 2 == 0
                    else stress_wrapped.lease(project)
                )
                try:
                    with cm as c:
                        if isinstance(c, _DummyComfyClient) and c.current_callback is not None:
                            c.current_callback(
                                ComfyProgress(
                                    prompt_id=f"p_{idx}_{step}",
                                    state="running",
                                    step=step + 1,
                                    total_steps=25,
                                    percent=float((step + 1) * 4),
                                )
                            )
                        if step % 7 == 0:
                            raise RuntimeError("transient worker error")
                except RuntimeError:
                    pass
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        with ThreadPoolExecutor(max_workers=16) as pool:
            futures = [pool.submit(_worker, i) for i in range(16)]
            for fut in futures:
                fut.result(timeout=15.0)
    finally:
        with service._LIVE_PROGRESS_LOCK:
            service._LIVE_PROGRESS.pop(pid, None)

    assert errors == []
    assert len(mixed_inner.profile_calls) + len(mixed_inner.lease_calls) == 16 * 25
    with service._ACTIVE_RUN_LOCK:
        assert service._ACTIVE_RUN_CANCELS.get(run_key) is None
    with service._LOCAL_VRAM_STATE_LOCK:
        assert service._ACTIVE_LOCAL_COMFY_LEASES == {}
    with service._ACTIVE_CLIENT_CALLBACK_LOCK:
        assert id(shared_client) not in service._ACTIVE_CLIENT_CALLBACK_REFS


def test_concurrent_local_vram_handoff_serializes_llm_eviction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj_root = tmp_path / "proj_vram_race"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    pid = "proj_vram_race"
    inner = _RecordingProfileAwareProvider()

    evict_started = threading.Event()
    allow_evict_finish = threading.Event()
    evict_calls = 0
    evict_finished = False
    entered_before_evict_finished = False

    class _SlowLLMAdapter:
        def prepare_for_media_run(self, *, base_url: str | None = None) -> None:
            nonlocal evict_calls, evict_finished
            del base_url
            evict_calls += 1
            evict_started.set()
            assert allow_evict_finish.wait(timeout=5.0)
            evict_finished = True

    class _CheckingProvider(_RecordingProfileAwareProvider):
        @contextmanager
        def lease_for_profile(
            self,
            proj: Project,
            *,
            profile_id: str,
            vram_class: str,
        ) -> Iterator[_DummyComfyClient]:
            nonlocal entered_before_evict_finished
            if not evict_finished:
                entered_before_evict_finished = True
            with super().lease_for_profile(proj, profile_id=profile_id, vram_class=vram_class) as c:
                yield c

    checking_inner = _CheckingProvider()
    monkeypatch.setattr(service, "_uses_shared_local_vram", lambda _p: (True, _SlowLLMAdapter()))
    with service._LOCAL_VRAM_STATE_LOCK:
        service._LOCAL_VRAM_OWNER.clear()
        service._ACTIVE_LOCAL_COMFY_LEASES.clear()
        service._LOCAL_LLM_DIRTY.clear()

    wrapped = service._wrap_progress_comfy_provider(pid, checking_inner)  # type: ignore[arg-type]
    assert isinstance(wrapped, ProfileAwareComfyProvider)

    def _run_lease(prof: str) -> None:
        with wrapped.lease_for_profile(project, profile_id=prof, vram_class="24gb"):
            time.sleep(0.02)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_lease, "prof_1")
        assert evict_started.wait(timeout=5.0)
        f2 = pool.submit(_run_lease, "prof_2")
        time.sleep(0.05)
        allow_evict_finish.set()
        f1.result(timeout=5.0)
        f2.result(timeout=5.0)

    assert evict_calls == 1
    assert entered_before_evict_finished is False
    del inner


def test_worker_thread_preserves_tenant_isolation_and_handles_nonfinite_progress(
    tmp_path: Path,
) -> None:
    proj_root = tmp_path / "proj_sec"
    mvd_api.init_project(proj_root)
    project = Project.open(proj_root)
    pid = "proj_sec_tenant"
    inner = _RecordingProfileAwareProvider()

    set_extensions(SongFilmExtensions(comfy_provider_resolver=_StaticResolver(inner)))  # type: ignore[arg-type]
    ctx_a = RequestContext(tenant_id="tenant_alpha", user_id="u_a")
    ctx_b = RequestContext(tenant_id="tenant_beta", user_id="u_b")
    try:
        with use_request_context(ctx_a):
            wrapped = service._comfy_provider(
                pid,
                project,
                demo_mode=False,
                workload="still",
                shot_ids=["shot_001"],
            )
        assert isinstance(wrapped, ProfileAwareComfyProvider)

        entered = threading.Event()
        release = threading.Event()
        worker_errors: list[BaseException] = []

        def _raw_thread_without_contextvars() -> None:
            try:
                with wrapped.lease_for_profile(
                    project,
                    profile_id="still_hi",
                    vram_class="24gb",
                ) as leased:
                    assert isinstance(leased, _DummyComfyClient)
                    assert leased.current_callback is not None
                    # Adversarial non-finite progress values must not crash GET /progress
                    leased.current_callback(
                        ComfyProgress(
                            prompt_id="p_nan",
                            state="running",
                            step=3,
                            total_steps=10,
                            percent=float("nan"),
                            elapsed_seconds=float("inf"),
                        )
                    )
                    leased.current_callback(
                        ComfyProgress(
                            prompt_id="p_inf",
                            state="running",
                            step=4,
                            total_steps=10,
                            percent=float("inf"),
                            elapsed_seconds=-5.0,
                        )
                    )
                    entered.set()
                    assert release.wait(timeout=5.0)
            except BaseException as exc:  # noqa: BLE001
                worker_errors.append(exc)
                entered.set()

        t = threading.Thread(target=_raw_thread_without_contextvars)
        t.start()
        try:
            assert entered.wait(timeout=5.0)
            with service._ACTIVE_RUN_LOCK:
                assert service._ACTIVE_RUN_CANCELS.get(("tenant_alpha", pid)) is not None
                assert service._ACTIVE_RUN_CANCELS.get(("default", pid)) is None
                assert service._ACTIVE_RUN_CANCELS.get(("tenant_beta", pid)) is None
            with service._LIVE_PROGRESS_LOCK:
                state = dict(service._LIVE_PROGRESS[pid])
                msg = service._format_progress_message(state)
                assert isinstance(msg, str)
                assert "Step 4/10" in msg
                assert "percent" not in state or math.isfinite(float(state["percent"]))
                assert math.isfinite(float(state["elapsed_seconds"]))
        finally:
            release.set()
            t.join(timeout=5.0)

        assert worker_errors == []
        assert ctx_b.tenant_id == "tenant_beta"
    finally:
        with service._LIVE_PROGRESS_LOCK:
            service._LIVE_PROGRESS.pop(pid, None)
        set_extensions(None)
