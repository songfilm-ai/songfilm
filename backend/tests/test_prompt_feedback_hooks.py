# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for Phase 1 songfilm prompt-feedback hooks, user_edit telemetry, and rejection reasons."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast, get_args

import pytest
from mvdirector import api as mvd_api
from mvdirector.config import ProjectMode
from mvdirector.models import (
    AudioSlice,
    CameraAnglePreset,
    CameraMove,
    FaceVisibilityMode,
    Framing,
    IdentityAnchorMode,
    LightingPolarity,
    Manifest,
    MouthStateMode,
    RawPromptOverride,
    Shot,
    ShotSpec,
    ShotType,
)
from mvdirector.planning.telemetry import ALLOWED_REJECTION_REASONS, PromptQualityEvent
from pydantic import ValidationError

from songfilm_api import service
from songfilm_api.extensions import (
    OperationContext,
    PipelineStage,
    RequestContext,
    SongFilmExtensions,
    resolve_stage_kwargs,
    set_extensions,
)
from songfilm_api.schemas import (
    BatchRegenerateShotsRequest,
    RawOverrideUpdate,
    ShotDecisionRequest,
    ShotPromptUpdate,
    ShotRejectionReason,
    ShotSpecUpdate,
    UpdatePromptsRequest,
)


def _make_shot(shot_id: str = "s001") -> Shot:
    return Shot(
        id=shot_id,
        index=0,
        start=0.0,
        end=4.0,
        audio_slice=AudioSlice(path="audio/s001.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=96,
        type=ShotType.LIPSYNC,
        framing=Framing.MEDIUM_CLOSE,
        still_prompt="Performer sings under amber lights.",
        motion_prompt="Subtle head nod.",
        spec=ShotSpec(
            framing=Framing.MEDIUM_CLOSE,
            camera_angle=CameraAnglePreset.EYE_LEVEL,
            camera_move=CameraMove.STATIC,
            mouth_state=MouthStateMode.SINGING,
            face_visibility=FaceVisibilityMode.FRONTAL,
            lighting_override=LightingPolarity.GOLDEN_HOUR,
            identity_anchor_mode=IdentityAnchorMode.MINIMAL,
            still_scene="Performer sings under amber lights.",
            motion_action="Subtle head nod.",
        ),
    )


def test_resolve_stage_kwargs_forwards_prompt_event_sink_to_mvdirector_targets() -> None:
    recorded: list[PromptQualityEvent] = []

    class _SinkHook:
        def prepare_stage_kwargs(
            self,
            stage: PipelineStage,
            project: Any,
            op: OperationContext,
            kwargs: Mapping[str, Any],
        ) -> Mapping[str, Any] | None:
            del project, op, kwargs
            if stage in ("plan", "stills", "videos", "repair_still"):
                return {"prompt_event_sink": recorded.append}
            return None

    set_extensions(SongFilmExtensions(pipeline_stage_hook=_SinkHook()))
    try:
        op = OperationContext(
            operation="plan", project_id="proj_1", ctx=RequestContext(), demo_mode=False
        )
        fake_proj = cast(Any, SimpleNamespace())
        plan_kw = resolve_stage_kwargs("plan", fake_proj, op, {}, target=mvd_api.plan)
        stills_kw = resolve_stage_kwargs(
            "stills", fake_proj, op, {}, target=mvd_api.generate, positional_count=2
        )
        videos_kw = resolve_stage_kwargs(
            "videos", fake_proj, op, {}, target=mvd_api.generate, positional_count=2
        )
        repair_kw = resolve_stage_kwargs(
            "repair_still",
            fake_proj,
            op,
            {},
            target=mvd_api.repair_still,
            positional_count=2,
        )
        assert plan_kw["prompt_event_sink"] == recorded.append
        assert stills_kw["prompt_event_sink"] == recorded.append
        assert videos_kw["prompt_event_sink"] == recorded.append
        assert repair_kw["prompt_event_sink"] == recorded.append
    finally:
        set_extensions(None)


def test_user_edit_snapshot_and_emission_records_only_typed_axes_never_prose() -> None:
    shot = _make_shot()
    before = service._snapshot_shot_typed_axes(shot)

    # Mutate typed axes AND raw prose simultaneously.
    assert shot.spec is not None
    shot.framing = Framing.CLOSE_UP
    shot.spec = shot.spec.model_copy(
        update={
            "framing": Framing.CLOSE_UP,
            "camera_move": CameraMove.SLOW_PUSH_IN,
            "still_scene": "Secret customer lyric prose that must never leak",
            "motion_action": "Another private prose note",
        }
    )
    shot.raw_override = RawPromptOverride(still="Raw private prompt override text")
    after = service._snapshot_shot_typed_axes(shot)

    diffs = [
        (shot.id, shot.type.value, axis, before[axis], after[axis])
        for axis in before
        if before[axis] != after[axis]
    ]
    events: list[PromptQualityEvent] = []
    set_extensions(SongFilmExtensions(prompt_event_sink_factory=lambda _pid: events.append))
    try:
        service._emit_user_edit_prompt_events("proj_1", diffs)
    finally:
        set_extensions(None)

    by_rule = {e.rule_or_check: e for e in events}
    assert set(by_rule) == {
        "user_edit:framing",
        "user_edit:camera_move",
        "user_edit:raw_override_enabled",
    }
    assert by_rule["user_edit:framing"].before_value == "medium_close"
    assert by_rule["user_edit:framing"].after_value == "close_up"
    assert by_rule["user_edit:camera_move"].modality == "motion"
    assert by_rule["user_edit:raw_override_enabled"].before_value == "false"
    assert by_rule["user_edit:raw_override_enabled"].after_value == "true"
    for ev in events:
        assert "Secret" not in ev.before_value
        assert "Secret" not in ev.after_value
        assert "private" not in ev.after_value.lower()


def test_user_edit_emission_is_fail_open_when_factory_or_sink_raises() -> None:
    def _broken_factory(_project_id: str) -> Any:
        raise RuntimeError("telemetry backend unreachable")

    set_extensions(SongFilmExtensions(prompt_event_sink_factory=_broken_factory))
    try:
        service._emit_user_edit_prompt_events(
            "proj_1",
            [("s001", "lipsync", "framing", "medium_close", "close_up")],
        )
    finally:
        set_extensions(None)

    def _broken_sink(_event: PromptQualityEvent) -> None:
        raise RuntimeError("db write timeout")

    set_extensions(SongFilmExtensions(prompt_event_sink_factory=lambda _pid: _broken_sink))
    try:
        service._emit_user_edit_prompt_events(
            "proj_1",
            [("s001", "lipsync", "framing", "medium_close", "close_up")],
        )
    finally:
        set_extensions(None)


def test_update_prompts_emits_user_edit_events_on_commit_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shot = _make_shot()
    manifest = Manifest(title="Test", duration=4.0, fps=24, shots=[shot])

    class _FakeEditCtx:
        def __enter__(self) -> Manifest:
            return manifest

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

    fake_project = SimpleNamespace(
        config=SimpleNamespace(
            mode=ProjectMode.STANDARD,
            planning=SimpleNamespace(video_style="lipsync"),
            inputs=SimpleNamespace(exclusions=[]),
            video=SimpleNamespace(stills_only=False),
        ),
        root=Path("/tmp"),
        state=SimpleNamespace(has_manifest=lambda: True),
        edit_manifest=lambda: _FakeEditCtx(),
        storage=SimpleNamespace(push=lambda: None),
    )
    meta = {
        "still_approvals": {"s001": "approved"},
        "video_approvals": {"s001": "pending"},
        "prompts_approved": True,
        "video_prompts_approved": False,
        "stage": "stills_review",
        "demo_mode": False,
        "music_style": "",
        "director_guidance": "",
    }
    monkeypatch.setattr(service, "get_project_row", lambda _pid: meta)
    monkeypatch.setattr(service, "open_project", lambda _pid: fake_project)
    monkeypatch.setattr(service, "uses_stills_only", lambda _m, _c: False)
    monkeypatch.setattr(service, "_save_project_meta", lambda *_a, **_kw: None)
    monkeypatch.setattr(service, "build_project_detail", lambda _pid: SimpleNamespace(id=_pid))

    events: list[PromptQualityEvent] = []
    set_extensions(SongFilmExtensions(prompt_event_sink_factory=lambda _pid: events.append))
    try:
        req = UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id="s001",
                    spec=ShotSpecUpdate(
                        framing=Framing.CLOSE_UP,
                        still_scene="Confidential lyric line should not be logged",
                    ),
                    raw_override=RawOverrideUpdate(still="Custom raw still prompt"),
                )
            ]
        )
        service.update_prompts("proj_1", req)
        assert len(events) == 2
        assert {e.rule_or_check for e in events} == {
            "user_edit:framing",
            "user_edit:raw_override_enabled",
        }

        # Failed update (missing shot -> 404) must emit zero events.
        events.clear()
        with pytest.raises(Exception):  # noqa: B017
            service.update_prompts(
                "proj_1",
                UpdatePromptsRequest(shots=[ShotPromptUpdate(id="s999", framing=Framing.WIDE)]),
            )
        assert events == []
    finally:
        set_extensions(None)


def test_rejection_reason_schemas_accept_allowlist_and_reject_prose() -> None:
    ok_single = ShotDecisionRequest(
        decision="reject", note="too wide", rejection_reason="wrong_framing"
    )
    assert ok_single.rejection_reason == "wrong_framing"

    ok_batch = BatchRegenerateShotsRequest(
        target="still",
        shot_ids=["s001"],
        rejection_reasons_by_shot={"s001": "crowd_cloning"},
    )
    assert ok_batch.rejection_reasons_by_shot == {"s001": "crowd_cloning"}

    with pytest.raises(ValidationError):
        ShotDecisionRequest(decision="reject", rejection_reason="freeform prose")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        BatchRegenerateShotsRequest(
            target="still",
            shot_ids=["s001"],
            rejection_reasons_by_shot={"../etc": "other"},
        )


def test_songfilm_oss_boundary_gate_passes() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "check_oss_model_agnostic.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def _run_boundary_gate(*args: str) -> subprocess.CompletedProcess[str]:
    repo_root = Path(__file__).resolve().parents[2]
    return subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "check_oss_model_agnostic.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_oss_boundary_gate_flags_vendor_tokens_and_missing_targets(tmp_path: Path) -> None:
    (tmp_path / "clean.py").write_text("# Generic provider registry.\n", encoding="utf-8")
    # Assemble the vendor token at runtime so this test file itself passes the gate.
    vendor_token = "run" + "pod"
    (tmp_path / "leaky.py").write_text(f"DEFAULT = '{vendor_token}'\n", encoding="utf-8")

    assert _run_boundary_gate("--root", str(tmp_path), "clean.py").returncode == 0

    leaky = _run_boundary_gate("--root", str(tmp_path), "clean.py", "leaky.py")
    assert leaky.returncode == 1
    assert "leaky.py:1" in leaky.stderr

    # A renamed/deleted target must fail instead of silently passing.
    missing = _run_boundary_gate("--root", str(tmp_path), "renamed.py")
    assert missing.returncode == 1
    assert "target file not found" in missing.stderr


def test_shot_rejection_reason_literal_matches_telemetry_allowlist() -> None:
    assert set(get_args(ShotRejectionReason)) == set(ALLOWED_REJECTION_REASONS)


def test_rejection_reason_schemas_reject_inconsistent_combinations() -> None:
    with pytest.raises(ValidationError, match="only allowed when decision is 'reject'"):
        ShotDecisionRequest(decision="approve", rejection_reason="wrong_framing")

    with pytest.raises(ValidationError, match="must be listed in shot_ids"):
        BatchRegenerateShotsRequest(
            target="video",
            shot_ids=["s001"],
            rejection_reasons_by_shot={"s002": "camera_motion"},
        )

    # Padded keys normalize before the subset check.
    ok = BatchRegenerateShotsRequest(
        target="video",
        shot_ids=[" s001 "],
        rejection_reasons_by_shot={" s001": "camera_motion"},
    )
    assert ok.rejection_reasons_by_shot == {"s001": "camera_motion"}


@pytest.mark.parametrize(("target", "modality"), [("still", "still"), ("video", "motion")])
def test_shot_rejection_events_are_typed_and_skip_unknown_shots(
    target: Literal["still", "video"], modality: str
) -> None:
    manifest = Manifest(title="Test", duration=4.0, fps=24, shots=[_make_shot()])
    events: list[PromptQualityEvent] = []
    set_extensions(SongFilmExtensions(prompt_event_sink_factory=lambda _pid: events.append))
    try:
        service._emit_shot_rejection_prompt_events(
            "proj_1",
            manifest,
            target=target,
            reasons_by_shot={"s001": "identity_drift", "ghost": "other"},
        )
    finally:
        set_extensions(None)

    assert len(events) == 1
    ev = events[0]
    assert ev.stage == "shot_review"
    assert ev.modality == modality
    assert ev.shot_id == "s001"
    assert ev.shot_type == "lipsync"
    assert ev.action_taken == "rejected"
    assert ev.rule_or_check == "shot_rejected:identity_drift"
    assert ev.after_value == "identity_drift"


def test_prompt_event_emission_skips_invalid_specs_and_none_sink() -> None:
    events: list[PromptQualityEvent] = []
    set_extensions(SongFilmExtensions(prompt_event_sink_factory=lambda _pid: events.append))
    try:
        service._emit_prompt_events(
            "proj_1",
            [
                {"stage": "not_a_stage", "modality": "still", "shot_id": "s1"},
                {
                    "stage": "shot_review",
                    "modality": "still",
                    "shot_id": "s1",
                    "rule_or_check": "shot_rejected:other",
                    "action_taken": "rejected",
                    "after_value": "multi word prose",
                },
            ],
        )
    finally:
        set_extensions(None)
    assert len(events) == 1
    assert events[0].after_value == ""

    set_extensions(SongFilmExtensions(prompt_event_sink_factory=lambda _pid: None))
    try:
        service._emit_shot_rejection_prompt_events(
            "proj_1",
            Manifest(title="T", duration=4.0, fps=24, shots=[_make_shot()]),
            target="still",
            reasons_by_shot={"s001": "other"},
        )
    finally:
        set_extensions(None)


def _fake_review_project(manifest: Manifest) -> SimpleNamespace:
    class _EditCtx:
        def __enter__(self) -> Manifest:
            return manifest

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

    return SimpleNamespace(
        config=SimpleNamespace(
            retry=SimpleNamespace(interactive_redo_attempts=2, keep_still_on_video_fail=True),
        ),
        load_manifest=lambda: manifest,
        edit_manifest=lambda: _EditCtx(),
    )


@pytest.mark.parametrize(
    ("review_fn", "modality"),
    [("review_project_still", "still"), ("review_project_video", "motion")],
)
def test_single_shot_review_emits_rejection_reason_after_persisting(
    monkeypatch: pytest.MonkeyPatch, review_fn: str, modality: str
) -> None:
    manifest = Manifest(title="Test", duration=4.0, fps=24, shots=[_make_shot()])
    meta = {
        "still_approvals": {"s001": "approved"},
        "video_approvals": {"s001": "approved"},
        "video_prompts_approved": True,
        "last_events": [],
        "stage": "videos_review",
        "demo_mode": False,
    }
    order: list[str] = []
    monkeypatch.setattr(service, "get_project_row", lambda _pid: meta)
    monkeypatch.setattr(service, "open_project", lambda _pid: _fake_review_project(manifest))
    monkeypatch.setattr(service, "uses_stills_only", lambda _m, _c: False)
    monkeypatch.setattr(service, "_save_project_meta", lambda *_a, **_kw: order.append("persist"))
    monkeypatch.setattr(service, "build_project_detail", lambda pid: SimpleNamespace(id=pid))
    monkeypatch.setattr(service.mvd_api, "reject", lambda *_a, **_kw: None)

    def _sink(event: PromptQualityEvent) -> None:
        order.append(f"event:{event.modality}:{event.after_value}")

    set_extensions(SongFilmExtensions(prompt_event_sink_factory=lambda _pid: _sink))
    try:
        fn = getattr(service, review_fn)
        fn(
            "proj_1",
            "s001",
            decision="reject",
            note="Private reviewer prose",
            regenerate_now=False,
            rejection_reason="wrong_framing",
        )
        assert order[0] == "persist"
        assert order.count(f"event:{modality}:wrong_framing") == 1

        # No reason selected -> no rejection telemetry.
        order.clear()
        fn("proj_1", "s001", decision="reject", regenerate_now=False)
        assert all(not entry.startswith("event:") for entry in order)
    finally:
        set_extensions(None)


def test_review_routes_forward_rejection_reasons(monkeypatch: pytest.MonkeyPatch) -> None:
    from songfilm_api.routers import projects as projects_router

    captured: dict[str, dict[str, Any]] = {}

    def _capture(name: str) -> Any:
        def _fn(**kwargs: Any) -> Any:
            captured[name] = kwargs
            return SimpleNamespace()

        return _fn

    for name in ("review_project_still", "review_project_video", "regenerate_project_shots_batch"):
        monkeypatch.setattr(service, name, _capture(name))

    reject = ShotDecisionRequest(decision="reject", rejection_reason="bad_lipsync")
    projects_router.review_still("proj_1", "s001", reject)
    projects_router.review_video("proj_1", "s001", reject)
    projects_router.regenerate_shots_batch(
        "proj_1",
        BatchRegenerateShotsRequest(
            target="still",
            shot_ids=["s001", "s002"],
            rejection_reasons_by_shot={"s002": "style_mismatch"},
        ),
        async_mode=False,
    )

    assert captured["review_project_still"]["rejection_reason"] == "bad_lipsync"
    assert captured["review_project_video"]["rejection_reason"] == "bad_lipsync"
    assert captured["regenerate_project_shots_batch"]["rejection_reasons_by_shot"] == {
        "s002": "style_mismatch"
    }
