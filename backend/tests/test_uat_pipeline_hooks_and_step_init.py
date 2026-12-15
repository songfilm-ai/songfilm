# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for live-progress hook publishing, remote audio offload hooks, early persistence,
cooperative plan pause, and initial treatment step assignment.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mvdirector.models import ProjectMode, VideoStyle

from songfilm_api import service as oss_service
from songfilm_api.extensions import NoOpExecutionHook, SongFilmExtensions, set_extensions
from songfilm_api.schemas import AutopilotJob


def test_live_progress_emits_hook_on_enter_stage_and_exit() -> None:
    events: list[tuple[str, dict[str, Any] | None]] = []

    class _Hook(NoOpExecutionHook):
        def on_live_progress(self, project_id: str, snapshot: dict[str, Any] | None) -> None:
            events.append((project_id, dict(snapshot) if snapshot is not None else None))

    prev = oss_service.get_extensions()
    set_extensions(SongFilmExtensions(execution_hook=_Hook()))
    try:
        with oss_service._track_live_progress(
            "proj_hook_test",
            operation="plan",
            label="Starting plan",
            total_items=3,
            comfy_state=None,
        ):
            oss_service._set_live_progress_stage(
                "proj_hook_test",
                label="Separating lead vocals from the mix",
                completed_items=1,
                percent=33.0,
            )
    finally:
        set_extensions(prev)

    assert len(events) == 3
    assert events[0][0] == "proj_hook_test"
    assert events[0][1] is not None and events[0][1]["label"] == "Starting plan"
    assert (
        events[1][1] is not None and events[1][1]["label"] == "Separating lead vocals from the mix"
    )
    assert events[1][1]["percent"] == 33.0
    assert events[2] == ("proj_hook_test", None)


def test_raise_if_plan_paused_aborts_when_pause_event_set() -> None:
    ev = oss_service._get_pause_event("proj_pause_check", reset=True)
    oss_service._raise_if_plan_paused("proj_pause_check")  # no-op when unset
    ev.set()
    with pytest.raises(oss_service.ComfyCancelledError):
        oss_service._raise_if_plan_paused("proj_pause_check")
    ev.clear()


def test_remote_separate_stems_hook_and_early_push(tmp_path: Path) -> None:
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir(parents=True)
    mix_path = inputs_dir / "mix.wav"
    mix_path.write_bytes(b"RIFFmix")
    vocals_path = inputs_dir / "vocals.wav"
    vocals_path.write_bytes(b"RIFFmix")
    marker = inputs_dir / ".vocals_from_mix"
    marker.write_text("1", encoding="utf-8")

    pushed: list[str] = []

    class _Storage:
        def push_file(self, rel: str) -> None:
            pushed.append(rel)

    fake_project = SimpleNamespace(
        root=tmp_path,
        storage=_Storage(),
        config=SimpleNamespace(
            mode=ProjectMode.STANDARD,
            inputs=SimpleNamespace(mix="inputs/mix.wav", vocals="inputs/vocals.wav"),
            prepare=SimpleNamespace(stem_model="htdemucs", stem_device="auto"),
        ),
        path=lambda rel: tmp_path / rel,
    )

    called: list[str] = []

    class _Hook(NoOpExecutionHook):
        def separate_stems(
            self,
            *,
            project_id: str,
            project: Any,
            mix_path: Path,
            vocals_out: Path,
            drums_out: Path | None = None,
            model: str = "htdemucs",
            device: str = "auto",
        ) -> bool:
            del project, mix_path, drums_out, model, device
            called.append(project_id)
            vocals_out.write_bytes(b"RIFFgpu-vocals")
            return True

    prev = oss_service.get_extensions()
    set_extensions(SongFilmExtensions(execution_hook=_Hook()))
    try:
        ok = oss_service._ensure_isolated_vocals_for_lipsync(
            fake_project,  # type: ignore[arg-type]
            demo_mode=False,
            effective_style=VideoStyle.LIPSYNC,
            project_id="proj_remote_stems",
        )
    finally:
        set_extensions(prev)

    assert ok is True
    assert called == ["proj_remote_stems"]
    assert vocals_path.read_bytes() == b"RIFFgpu-vocals"
    assert not marker.exists()
    assert pushed == ["inputs/vocals.wav"]


def test_checkpoint_autopilot_sets_initial_step_to_treatment_not_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved_steps: list[str | None] = []

    fake_project = SimpleNamespace(
        config=SimpleNamespace(
            mode=ProjectMode.STANDARD,
            planning=SimpleNamespace(video_style=VideoStyle.LIPSYNC),
        ),
        state=SimpleNamespace(has_manifest=lambda: False),
        load_manifest=lambda: None,
    )

    monkeypatch.setattr(oss_service, "get_project_row", lambda _pid: {"stage": "inputs"})
    monkeypatch.setattr(oss_service, "open_project", lambda _pid, read_only=True: fake_project)
    monkeypatch.setattr(
        oss_service,
        "analyze_and_plan_prompts",
        lambda _pid, **_kw: SimpleNamespace(stage="prompts", manifest=None),
    )
    monkeypatch.setattr(oss_service, "_save_autopilot_job", lambda _pid, _job: None)
    monkeypatch.setattr(oss_service, "_publish_project_event", lambda *_a, **_kw: None)

    job = AutopilotJob(
        status="queued",
        current_step="queued",
        started_at="2026-12-15T00:00:00Z",
        checkpoints=["treatment", "casting", "screening_room"],
    )

    def _save() -> None:
        saved_steps.append(job.current_step)

    oss_service._run_checkpoint_autopilot_job(
        "proj_step_order",
        job,
        pause_event=oss_service._get_pause_event("proj_step_order", reset=True),
        autopilot_cancel_event=oss_service.threading.Event(),
        save_fn=_save,
        check_paused_fn=lambda: False,
    )

    assert saved_steps == ["treatment"]
    assert job.status == "paused_at_checkpoint"
    assert job.active_checkpoint == "treatment"


def test_remote_separate_stems_pause_cancellation_is_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user pause raised by the GPU hook must abort, not fall back to slow local Demucs."""
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir(parents=True)
    (inputs_dir / "mix.wav").write_bytes(b"RIFFmix")
    (inputs_dir / "vocals.wav").write_bytes(b"RIFFmix")
    (inputs_dir / ".vocals_from_mix").write_text("1", encoding="utf-8")

    fake_project = SimpleNamespace(
        root=tmp_path,
        storage=None,
        config=SimpleNamespace(
            mode=ProjectMode.STANDARD,
            inputs=SimpleNamespace(mix="inputs/mix.wav", vocals="inputs/vocals.wav"),
            prepare=SimpleNamespace(stem_model="htdemucs", stem_device="auto"),
        ),
        path=lambda rel: tmp_path / rel,
    )

    class _Hook(NoOpExecutionHook):
        def separate_stems(self, **_kwargs: Any) -> bool:
            raise oss_service.ComfyCancelledError("Audio preprocessing paused by user.")

    local_demucs_used: list[bool] = []

    class _ForbiddenDemucs:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            local_demucs_used.append(True)

        def separate(self, *_a: Any, **_kw: Any) -> None:
            local_demucs_used.append(True)

    monkeypatch.setattr(oss_service.mvd_stems, "DemucsSeparator", _ForbiddenDemucs)
    prev = oss_service.get_extensions()
    set_extensions(SongFilmExtensions(execution_hook=_Hook()))
    try:
        with pytest.raises(oss_service.ComfyCancelledError):
            oss_service._ensure_isolated_vocals_for_lipsync(
                fake_project,  # type: ignore[arg-type]
                demo_mode=False,
                effective_style=VideoStyle.LIPSYNC,
                project_id="proj_pause_gpu",
            )
    finally:
        set_extensions(prev)

    assert local_demucs_used == []
    assert (inputs_dir / ".vocals_from_mix").exists()
