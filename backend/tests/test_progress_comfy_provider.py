# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for profile-aware progress-tracking ComfyEndpointProvider wrapping."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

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
from songfilm_api.extensions import RequestContext, SongFilmExtensions, WorkloadKind, set_extensions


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
