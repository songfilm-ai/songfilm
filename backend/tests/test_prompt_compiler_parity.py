# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Parity tests for SongFilm v2.0 prompt preview, ShotSpec edits, and overlay hooks."""

from __future__ import annotations

from mvdirector.config import ProjectConfig
from mvdirector.models import (
    AudioSlice,
    CameraMove,
    Character,
    Framing,
    Manifest,
    SetDesign,
    Shot,
    ShotSpec,
    ShotType,
    VisualBible,
    WardrobeState,
)
from mvdirector.planning.renderer import render_motion_prompt, render_still_prompt
from mvdirector.planning.resolver import (
    PRIORITY_SECTION_ARC,
    PromptOverlay,
    ResolveContext,
    resolve_shot_intent,
)
from mvdirector.project import Project

from songfilm_api import service
from songfilm_api.schemas import (
    RawOverrideUpdate,
    ShotPromptUpdate,
    ShotSpecUpdate,
    UpdatePromptsRequest,
)
from songfilm_api.service import _compose_prompts_for_manifest


class _TestOverlayHook:
    def resolve_overlays(self, manifest, shot, context):  # type: ignore[no-untyped-def]
        del manifest, shot, context
        return [
            PromptOverlay(
                source="test_overlay",
                priority=PRIORITY_SECTION_ARC,
                camera_move=CameraMove.SLOW_PUSH_IN,
                still_scene_append="Warm rim light outlines the doorway.",
            )
        ]


def test_compose_prompts_for_manifest_matches_resolver_renderer_and_surfaces_clamps(
    tmp_path,
) -> None:
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    project = Project(proj_dir, ProjectConfig())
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
        type=ShotType.LIPSYNC,
        framing=Framing.WIDE,  # must be clamped to medium_close by Tier 0 lipsync floor
        section="chorus",
        setting="Pier",
        character="lead",
        characters=["lead"],
        singers=["lead"],
        wardrobe="base",
        still_prompt="Lead stands near the railing facing lens.",
        motion_prompt="Lead sings into camera.",
        spec=ShotSpec(
            framing=Framing.WIDE,
            still_scene="Lead stands near the railing facing lens.",
            motion_action="Lead sings expressively.",
        ),
        audio_slice=AudioSlice(path="song.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=96,
    )
    manifest = Manifest(
        title="Parity Test",
        duration=4.0,
        fps=24,
        character=lead,
        characters={"lead": lead},
        visual_bible=VisualBible(
            style="crisp 35mm cinema",
            palette="cobalt and cream",
            lighting="sunlit daylight",
            settings=[
                SetDesign(
                    name="Pier",
                    description="Open wooden boardwalk pier.",
                    is_exterior=True,
                )
            ],
        ),
        shots=[shot],
    )

    hook = _TestOverlayHook()
    preview_map = _compose_prompts_for_manifest(project, manifest, overlay_hook=hook)
    preview = preview_map["s01"]

    # Direct mvdirector resolver+renderer call MUST be byte-identical to Studio preview.
    ctx = ResolveContext(
        pin_character_details=project.config.planning.pin_character_details,
        extra_learned_rules=tuple(project.config.planning.learned_rules),
    )
    resolved = resolve_shot_intent(manifest, shot, overlay_hook=hook, context=ctx)
    direct_still = render_still_prompt(
        resolved, reference_notation=project.config.comfy.reference_notation
    )
    direct_motion = render_motion_prompt(
        resolved, reference_notation=project.config.comfy.reference_notation
    )

    assert preview.composed_still_prompt == direct_still
    assert preview.composed_motion_prompt == direct_motion
    assert preview.resolved_framing == "medium_close"
    assert preview.resolved_camera_move == "slow_push_in"
    assert any(
        c.axis == "framing" and c.constraint == "lipsync_framing_floor" for c in preview.clamps
    )


def test_update_prompts_syncs_legacy_fields_and_shot_spec(client) -> None:
    res_create = client.post("/api/projects", json={"title": "Sync Test", "demo_mode": True})
    assert res_create.status_code == 201, res_create.text
    pid = res_create.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200

    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        s0 = manifest.shots[0]
        s0.spec = ShotSpec(
            framing=s0.framing,
            still_scene="Initial typed still scene.",
            motion_action="Initial typed motion action.",
        )
        sid = s0.id

    # 1. Editing legacy still_prompt / motion_prompt / framing MUST update shot.spec too
    #    so stale spec prose does not silently shadow the user's Studio edit.
    detail = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    framing=Framing.CLOSE_UP,
                    still_prompt="Updated studio still prompt.",
                    motion_prompt="Updated studio motion prompt.",
                )
            ]
        ),
    )
    assert detail.manifest is not None
    updated_shot = next(s for s in detail.manifest.shots if s.id == sid)
    assert updated_shot.spec is not None
    assert updated_shot.spec.framing is Framing.CLOSE_UP
    assert updated_shot.spec.still_scene == "Updated studio still prompt."
    assert updated_shot.spec.motion_action == "Updated studio motion prompt."
    assert "Updated studio still prompt." in detail.composed_prompts[sid].composed_still_prompt

    # 2. Editing spec directly syncs legacy fields & clearing raw_override works.
    detail2 = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    spec=ShotSpecUpdate(
                        still_scene="Spec-driven scene description.",
                        motion_action="Spec-driven action.",
                    ),
                    raw_override=RawOverrideUpdate(
                        still="Exact raw prompt.", bypass_structured_render=True
                    ),
                )
            ]
        ),
    )
    assert detail2.manifest is not None
    s_after = next(s for s in detail2.manifest.shots if s.id == sid)
    assert s_after.still_prompt == "Spec-driven scene description."
    assert s_after.motion_prompt == "Spec-driven action."
    assert s_after.raw_override is not None and s_after.raw_override.still == "Exact raw prompt."

    detail3 = service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id=sid,
                    raw_override=RawOverrideUpdate(
                        still=None, motion=None, bypass_structured_render=False
                    ),
                )
            ]
        ),
    )
    assert detail3.manifest is not None
    s_cleared = next(s for s in detail3.manifest.shots if s.id == sid)
    assert s_cleared.raw_override is None


def test_preview_matches_generation_compose_including_project_prompt_cues(tmp_path) -> None:
    """Studio preview must use the same compose path as the generation runner (cues included)."""
    from mvdirector.planning import prompts as mvd_prompts

    proj_dir = tmp_path / "cue_proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    config = ProjectConfig.model_validate(
        {
            "comfy": {
                "still_prompt_cue": "Rendered with crisp detail.",
                "motion_prompt_cue": "Smooth natural motion.",
            }
        }
    )
    project = Project(proj_dir, config)
    lead = Character(name="Lead", appearance="vocalist", wardrobe=[])
    shot = Shot(
        id="s01",
        index=0,
        start=0.0,
        end=4.0,
        type=ShotType.BROLL,
        framing=Framing.WIDE,
        section="verse",
        setting="Pier",
        still_prompt="Gulls wheel above the empty pier at dusk.",
        motion_prompt="Gulls drift across the sky.",
        audio_slice=AudioSlice(path="song.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=96,
    )
    manifest = Manifest(
        title="Cue Parity",
        duration=4.0,
        fps=24,
        character=lead,
        characters={"lead": lead},
        visual_bible=VisualBible(
            style="35mm",
            palette="teal",
            lighting="dusk",
            settings=[SetDesign(name="Pier", description="Wooden pier.", is_exterior=True)],
        ),
        shots=[shot],
    )
    preview = _compose_prompts_for_manifest(project, manifest)["s01"]
    notation = project.config.comfy.reference_notation
    expected_still = mvd_prompts.compose_still_prompt(
        manifest,
        shot,
        reference_notation=notation,
        pin_character_details=project.config.planning.pin_character_details,
        prompt_cue=project.config.comfy.still_prompt_cue,
        extra_learned_rules=project.config.planning.learned_rules,
    )
    expected_motion = mvd_prompts.compose_motion_prompt(
        manifest,
        shot,
        video_config=project.config.video,
        reference_notation=notation,
        pin_character_details=project.config.planning.pin_character_details,
        prompt_cue=project.config.comfy.motion_prompt_cue,
        extra_learned_rules=project.config.planning.learned_rules,
    )
    assert preview.composed_still_prompt == expected_still
    assert preview.composed_motion_prompt == expected_motion
    assert "Rendered with crisp detail." in preview.composed_still_prompt
    assert "Smooth natural motion." in preview.composed_motion_prompt


def test_shot_spec_update_rejects_unknown_axis_values_instead_of_ignoring_them() -> None:
    import pytest
    from pydantic import ValidationError

    for bad in (
        {"face_visibility": "sideways"},
        {"mouth_state": "yelling"},
        {"lighting_override": "purple"},
        {"identity_anchor_mode": "maximum"},
        {"camera_move": "barrel roll"},
        {"camera_angle": "upside down"},
    ):
        with pytest.raises(ValidationError):
            ShotSpecUpdate.model_validate(bad)
    with pytest.raises(ValidationError):
        ShotPromptUpdate.model_validate({"id": "s01", "camera_move": "barrel roll"})

    ok = ShotSpecUpdate.model_validate(
        {"face_visibility": "rear", "camera_move": "slow_push_in", "camera_angle": "low_angle"}
    )
    assert ok.face_visibility is not None and ok.face_visibility.value == "rear"
    assert RawOverrideUpdate.model_validate({"still": "x"}).bypass_structured_render is True


def test_preview_overlay_factory_receives_project_analysis_when_supported(
    tmp_path, monkeypatch
) -> None:
    from mvdirector.models import Analysis

    proj_dir = tmp_path / "an_proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    project = Project(proj_dir, ProjectConfig())
    sentinel = Analysis.model_construct()
    monkeypatch.setattr(Project, "load_analysis", lambda self: sentinel)

    seen: dict[str, object] = {}

    def factory_with_analysis(project_id: str, *, analysis=None):  # type: ignore[no-untyped-def]
        seen["with"] = (project_id, analysis)
        return "hook"

    def legacy_factory(project_id: str):  # type: ignore[no-untyped-def]
        seen["legacy"] = project_id
        return "legacy-hook"

    assert service._build_preview_overlay_hook(factory_with_analysis, "p1", project) == "hook"
    assert seen["with"] == ("p1", sentinel)
    assert service._build_preview_overlay_hook(legacy_factory, "p2", project) == "legacy-hook"
    assert seen["legacy"] == "p2"
