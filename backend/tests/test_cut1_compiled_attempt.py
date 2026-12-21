# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Cut 1 tests: Assistant & redo ShotSpec sync, overlay Vision spec, and CompiledAttempt preview."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mvdirector.config import ProjectConfig
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    CameraMove,
    Character,
    Framing,
    Manifest,
    RetryStrategy,
    SetDesign,
    Shot,
    ShotSpec,
    ShotType,
    VisualBible,
    WardrobeState,
)
from mvdirector.planning.resolver import PRIORITY_SECTION_ARC, PromptOverlay
from mvdirector.project import Project
from mvdirector.qc.vision import VisionJudge

from songfilm_api import assistant, db, service
from songfilm_api.config import Settings, set_settings
from songfilm_api.extensions import SongFilmExtensions, set_extensions
from songfilm_api.schemas import ApplySuggestedFixRequest


def _make_v2_manifest() -> Manifest:
    lead = Character(
        name="Lead",
        appearance="young vocalist with dark wavy hair",
        wardrobe=[WardrobeState(id="base", description="cobalt jacket")],
    )
    shot = Shot(
        id="s01",
        index=0,
        start=0.0,
        end=4.0,
        type=ShotType.PERFORMANCE,
        framing=Framing.MEDIUM,
        section="verse",
        setting="Studio",
        character="lead",
        characters=["lead"],
        wardrobe="base",
        still_prompt="Original legacy still scene.",
        motion_prompt="Original legacy motion action.",
        spec=ShotSpec(
            framing=Framing.MEDIUM,
            still_scene="Original spec still scene.",
            motion_action="Original spec motion action.",
        ),
        audio_slice=AudioSlice(path="song.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=96,
        still=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                Attempt(
                    number=1,
                    strategy=RetryStrategy.INITIAL,
                    seed=1,
                    prompt="Original legacy still scene.",
                    path="assets/stills/s01_v1.png",
                )
            ],
        ),
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                Attempt(
                    number=1,
                    strategy=RetryStrategy.INITIAL,
                    seed=1,
                    prompt="Original legacy motion action.",
                    path="assets/videos/s01_v1.mp4",
                )
            ],
        ),
    )
    return Manifest(
        title="Cut 1 Test",
        duration=4.0,
        fps=24,
        character=lead,
        characters={"lead": lead},
        visual_bible=VisualBible(
            style="35mm cinema",
            palette="cobalt and amber",
            lighting="warm key",
            settings=[SetDesign(name="Studio", description="Wood-paneled studio room.")],
        ),
        shots=[shot],
    )


def _setup_songfilm_project(tmp_path: Path) -> tuple[str, Project]:
    set_settings(Settings(data_dir=tmp_path / "data"))
    set_extensions(None)
    db.init_db()
    created = service.create_project("Cut 1 Project")
    pid = created.id
    project = service.open_project(pid)
    project.state.save_manifest(_make_v2_manifest())
    return pid, project


def test_assistant_apply_shot_fix_updates_spec_and_compiled_preview(tmp_path: Path) -> None:
    """Assistant prompt and framing edits must sync shot.spec on v2 shots."""
    try:
        pid, project = _setup_songfilm_project(tmp_path)
        req = ApplySuggestedFixRequest(
            shot_id="s01",
            target_asset="still",
            still_prompt="Lead leans beside a brass lamp under amber backlight.",
            motion_prompt="Lead slowly turns toward the lamp.",
            framing=Framing.CLOSE_UP,
            regenerate_now=False,
        )
        assistant.apply_shot_fix(pid, req)

        manifest = project.load_manifest()
        shot = manifest.shot("s01")
        assert shot.spec is not None
        assert shot.spec.still_scene == "Lead leans beside a brass lamp under amber backlight."
        assert shot.spec.motion_action == "Lead slowly turns toward the lamp."
        assert shot.spec.framing is Framing.CLOSE_UP
        assert shot.framing is Framing.CLOSE_UP

        preview = service._compose_prompts_for_manifest(project, manifest)["s01"]
        assert "brass lamp" in preview.composed_still_prompt.lower()
        assert "turns toward the lamp" in preview.composed_motion_prompt.lower()
        assert "close-up" in preview.composed_still_prompt.lower()
    finally:
        set_extensions(None)
        set_settings(None)


def test_redo_still_and_video_override_updates_spec_on_v2_shots(tmp_path: Path) -> None:
    """Reject-with-override on stills and videos must update shot.spec on v2 shots."""
    try:
        pid, project = _setup_songfilm_project(tmp_path)
        service.review_project_still(
            pid,
            "s01",
            decision="reject",
            note="Change scene",
            regenerate_now=False,
            prompt_override="Lead sits by a sunlit studio window.",
        )
        manifest = project.load_manifest()
        shot = manifest.shot("s01")
        assert shot.spec is not None
        assert shot.spec.still_scene == "Lead sits by a sunlit studio window."
        preview_still = service._compose_prompts_for_manifest(project, manifest)["s01"]
        assert "sunlit studio window" in preview_still.composed_still_prompt.lower()

        service.review_project_video(
            pid,
            "s01",
            decision="reject",
            note="Change motion",
            regenerate_now=False,
            prompt_override="Lead lifts eyes slowly toward the window.",
        )
        manifest = project.load_manifest()
        shot = manifest.shot("s01")
        assert shot.spec is not None
        assert shot.spec.motion_action == "Lead lifts eyes slowly toward the window."
        preview_video = service._compose_prompts_for_manifest(project, manifest)["s01"]
        assert "lifts eyes slowly" in preview_video.composed_motion_prompt.lower()
    finally:
        set_extensions(None)
        set_settings(None)


def test_assistant_build_content_blocks_passes_active_overlay_hook(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Assistant context must pass the active overlay_hook into VisionJudge.specification."""

    class _SentinelOverlayHook:
        def resolve_overlays(self, manifest: Any, shot: Any, context: Any) -> list[PromptOverlay]:
            del manifest, shot, context
            return [
                PromptOverlay(
                    source="sentinel",
                    priority=PRIORITY_SECTION_ARC,
                    camera_move=CameraMove.SLOW_PUSH_IN,
                )
            ]

    sentinel_hook = _SentinelOverlayHook()
    seen_hooks: list[Any] = []
    orig_spec = VisionJudge.specification

    def _spy_spec(*args: Any, **kwargs: Any) -> str:
        seen_hooks.append(kwargs.get("overlay_hook"))
        return orig_spec(*args, **kwargs)

    monkeypatch.setattr(VisionJudge, "specification", staticmethod(_spy_spec))
    try:
        set_settings(Settings(data_dir=tmp_path / "data"))
        set_extensions(SongFilmExtensions(prompt_overlay_hook_factory=lambda _pid: sentinel_hook))
        project = Project(tmp_path / "proj", ProjectConfig())
        manifest = _make_v2_manifest()
        shot = manifest.shot("s01")
        assistant._build_content_blocks(
            project,
            manifest,
            shot,
            [],
            "Check shot framing.",
            False,
            project_id="p_overlay",
        )
        assert seen_hooks == [sentinel_hook]
    finally:
        set_extensions(None)
        set_settings(None)
