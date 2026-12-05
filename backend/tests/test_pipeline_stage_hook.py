# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for PipelineStageHook, public extension helpers, and scoped assembly."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from mvdirector.config import ProjectConfig
from mvdirector.models import AssetState, AssetStatus, AudioSlice, Manifest, Shot, ShotType
from mvdirector.project import Project

from songfilm_api import (
    OperationContext,
    PipelineStage,
    PipelineStageHook,
    RequestContext,
    Settings,
    SongFilmExtensions,
    resolve_stage_kwargs,
    service,
    set_extensions,
    set_settings,
)
from songfilm_api.routers import projects as projects_router


class _RecordingStageHook:
    def __init__(self, extra: Mapping[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self._extra = extra

    def prepare_stage_kwargs(
        self,
        stage: PipelineStage,
        project: Project,
        op: OperationContext,
        kwargs: Mapping[str, Any],
    ) -> Mapping[str, Any] | None:
        del project
        self.calls.append((stage, op.operation, dict(kwargs)))
        return self._extra


@pytest.fixture(autouse=True)
def _reset_extensions_after_test() -> Iterator[None]:
    yield
    set_extensions(None)
    set_settings(None)


def test_public_extension_helpers_exported() -> None:
    assert callable(service.resolve_comfy_provider)
    assert service.resolve_comfy_provider is service._comfy_provider
    assert callable(projects_router.bind_request_context)
    assert projects_router.bind_request_context is projects_router._bind_request_context
    assert callable(projects_router.parse_form_exclusions)
    assert projects_router.parse_form_exclusions is projects_router._parse_form_exclusions


def test_resolve_stage_kwargs_filters_protected_and_unknown_params(tmp_path: Path) -> None:
    def _strict_target(
        project: Project,
        assets: list[str],
        *,
        draft: bool = True,
        new_knob: int = 1,
    ) -> None:
        del project, assets, draft, new_knob

    hook = _RecordingStageHook(
        extra={
            "project": "evil_swap",
            "assets": ["evil_swap"],
            "self": "evil",
            "cls": "evil",
            "_private": True,
            "not valid": 123,
            "unknown_future_param": "ignored_for_older_mvd",
            "new_knob": 42,
            "draft": False,
        }
    )
    assert isinstance(hook, PipelineStageHook)
    set_extensions(SongFilmExtensions(pipeline_stage_hook=hook))

    project = Project(tmp_path, ProjectConfig())
    op = OperationContext(
        operation="videos",
        project_id="proj_1",
        ctx=RequestContext(),
        demo_mode=True,
    )
    resolved = resolve_stage_kwargs(
        "videos",
        project,
        op,
        {"draft": True},
        target=_strict_target,
        positional_count=2,
    )
    assert resolved == {"draft": False, "new_knob": 42}
    assert hook.calls == [("videos", "videos", {"draft": True})]


def test_resolve_stage_kwargs_allows_var_keyword_targets(tmp_path: Path) -> None:
    def _var_kw_target(project: Project, **kwargs: Any) -> None:
        del project, kwargs

    hook = _RecordingStageHook(extra={"project": "blocked", "brand_new_flag": True, "_hidden": 1})
    set_extensions(SongFilmExtensions(pipeline_stage_hook=hook))

    project = Project(tmp_path, ProjectConfig())
    op = OperationContext(
        operation="plan",
        project_id="proj_2",
        ctx=RequestContext(),
        demo_mode=False,
    )
    resolved = resolve_stage_kwargs(
        "plan",
        project,
        op,
        {"overwrite": True},
        target=_var_kw_target,
    )
    assert resolved == {"overwrite": True, "brand_new_flag": True}


def test_assemble_project_video_uses_project_scoper_and_stage_hook(tmp_path: Path) -> None:
    set_settings(Settings(data_dir=tmp_path / "data"))
    scoper_ops: list[str] = []

    class _RecordingScoper:
        @contextmanager
        def scope(self, project: Project, op: OperationContext) -> Iterator[Project]:
            scoper_ops.append(op.operation)
            cfg = project.config.model_copy(deep=True)
            cfg.video.color_grade = "portra_dusk"
            yield Project(project.root, cfg, state=project.state, storage=project.storage)

    stage_hook = _RecordingStageHook(extra={"draft": False})
    extensions = SongFilmExtensions(
        project_scoper=_RecordingScoper(),
        pipeline_stage_hook=stage_hook,
    )
    set_extensions(extensions)
    extensions.metadata_store.init()
    created = service.create_project(title="Scoped Assemble Test", demo_mode=True)
    project_id = created.id
    project = service.open_project(project_id)

    shot = Shot(
        id="shot_001",
        index=0,
        start=0.0,
        end=4.0,
        num_frames=96,
        audio_slice=AudioSlice(
            path="audio_slices/shot_001.wav",
            start=0.0,
            end=4.0,
            head_handle=0.0,
        ),
        type=ShotType.BROLL,
        lyrics="",
        still=AssetState(status=AssetStatus.PENDING),
        video=AssetState(status=AssetStatus.PENDING),
    )
    manifest = Manifest(title="Scoped Assemble Test", duration=4.0, fps=24, shots=[shot])
    project.save_manifest(manifest)

    captured_grade: list[str] = []
    captured_draft: list[bool] = []
    fake_output = project.output_dir / "scoped.mp4"
    fake_output.parent.mkdir(parents=True, exist_ok=True)
    fake_output.write_bytes(b"mp4")

    def _fake_assemble(
        scoped_proj: Project,
        *,
        force: bool = False,
        draft: bool = True,
        chapters: list[str] | None = None,
        rebuild_cache: bool = False,
    ) -> Path:
        del force, chapters, rebuild_cache
        captured_grade.append(scoped_proj.config.video.color_grade)
        captured_draft.append(draft)
        return fake_output

    with patch("songfilm_api.service.mvd_api.assemble", side_effect=_fake_assemble):
        service.assemble_project_video(project_id, force=True, draft=True)

    assert scoper_ops == ["assemble"]
    assert captured_grade == ["portra_dusk"]
    assert captured_draft == [False]
    assert any(stage == "assemble" for stage, _, _ in stage_hook.calls)
