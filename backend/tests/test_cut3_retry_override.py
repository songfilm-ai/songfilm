# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Cut 3 tests in songfilm: ComposedShotPrompts retry_override previews & edit reset behavior."""

from __future__ import annotations

from pathlib import Path

import pytest
from mvdirector.config import ProjectConfig
from mvdirector.models import (
    AudioSlice,
    CameraMove,
    Character,
    Framing,
    Manifest,
    PropDesign,
    RetryOverride,
    SetDesign,
    Shot,
    ShotSpec,
    ShotType,
    VisualBible,
    WardrobeState,
)
from mvdirector.project import Project

from songfilm_api import schemas, service


def _create_project_with_props(tmp_path: Path) -> tuple[str, Project, Manifest]:
    pid = "cut3-preview-test"
    proj_dir = tmp_path / pid
    proj_dir.mkdir(parents=True, exist_ok=True)
    project = Project(root=proj_dir, config=ProjectConfig(title="Cut 3 Preview"))
    (proj_dir / "assets" / "sets").mkdir(parents=True, exist_ok=True)
    (proj_dir / "assets" / "props").mkdir(parents=True, exist_ok=True)
    png_stub = b"\x89PNG\r\n\x1a\n"
    (proj_dir / "assets" / "sets" / "hall_wide.png").write_bytes(png_stub)
    (proj_dir / "assets" / "props" / "lantern.png").write_bytes(png_stub)

    shot = Shot(
        id="s001",
        index=0,
        start=0.0,
        end=3.5,
        num_frames=85,
        section="Verse 1",
        type=ShotType.PERFORMANCE,
        framing=Framing.MEDIUM,
        setting="Stone Hall",
        character="lead",
        characters=["lead"],
        wardrobe="default",
        props=["prop_lantern"],
        still_prompt="Performer stands beside a stone arch.",
        motion_prompt="Performer glances across the hall.",
        spec=ShotSpec(
            framing=Framing.MEDIUM,
            camera_move=CameraMove.SLOW_PUSH_IN,
            still_scene="Performer stands beside a stone arch.",
            motion_action="Performer glances across the hall.",
            prop_focus=["prop_lantern"],
        ),
        audio_slice=AudioSlice(path="assets/audio/s001.wav", start=0.0, end=3.5, head_handle=0.0),
    )
    manifest = Manifest(
        title="Cut 3 Preview",
        duration=12.0,
        fps=24,
        character=Character(
            name="Lead",
            appearance="Short dark hair.",
            wardrobe=[WardrobeState(id="default", description="Charcoal wool coat.")],
        ),
        visual_bible=VisualBible(
            style="35mm naturalistic cinema",
            palette="cool blue and warm amber",
            settings=[
                SetDesign(
                    name="Stone Hall",
                    description="Arched stone hall.",
                    plate="assets/sets/hall_wide.png",
                )
            ],
            props=[
                PropDesign(
                    id="prop_lantern",
                    name="brass lantern",
                    description="Tarnished brass lantern.",
                    plate="assets/props/lantern.png",
                )
            ],
        ),
        shots=[shot],
    )
    project.save_manifest(manifest)
    return pid, project, manifest


def test_composed_prompts_reflect_still_and_video_retry_overrides_and_driving_prompt(
    tmp_path: Path,
) -> None:
    _, project, manifest = _create_project_with_props(tmp_path)
    shot = manifest.shot("s001")

    # Apply still drop_plate + framing override and video camera_move + unbind_props override.
    shot.still.retry_override = RetryOverride(
        drop_plate=True,
        framing=Framing.MEDIUM_CLOSE,
    )
    shot.still.prompt_override = "Performer turns slightly beneath warm stone arches."
    shot.video.retry_override = RetryOverride(
        unbind_props=["prop_lantern"],
        camera_move=CameraMove.STATIC,
    )
    shot.driving_video = "assets/driving/s001.mp4"
    shot.driving_video_prompt = "Relight live driving clip with crisp amber key and cool shadows."

    composed = service._compose_prompts_for_manifest(project, manifest)
    entry = composed["s001"]
    assert entry.resolved_framing == "medium_close"
    assert entry.resolved_camera_move == "static"
    assert entry.effective_still_scene == "Performer turns slightly beneath warm stone arches."
    assert (
        entry.effective_motion_action
        == "Relight live driving clip with crisp amber key and cool shadows."
    )
    # Still preview still includes prop_lantern (only video unbound it); motion omits it.
    assert "brass lantern" in entry.composed_still_prompt.lower()
    assert "brass lantern" not in entry.composed_motion_prompt.lower()
    assert "crisp amber key" in entry.composed_motion_prompt.lower()


def test_studio_prompt_edit_clears_stale_retry_override(tmp_path: Path, monkeypatch) -> None:
    pid, project, manifest = _create_project_with_props(tmp_path)
    shot = manifest.shot("s001")
    shot.still.retry_override = RetryOverride(drop_plate=True, framing=Framing.CLOSE_UP)
    shot.still.prompt_override = "Old retry still prose"
    shot.video.retry_override = RetryOverride(camera_move=CameraMove.STATIC)
    shot.video.prompt_override = "Old retry motion prose"
    project.save_manifest(manifest)

    monkeypatch.setattr(service, "open_project", lambda _pid: project)
    monkeypatch.setattr(
        service,
        "get_project_row",
        lambda _pid: {
            "id": pid,
            "stage": "prompts_review",
            "still_approvals": {},
            "video_approvals": {},
            "prompts_approved": False,
            "video_prompts_approved": False,
        },
    )
    monkeypatch.setattr(service, "_save_project_meta", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(service, "build_project_detail", lambda _pid: {"ok": True})

    req = schemas.UpdatePromptsRequest(
        shots=[
            schemas.ShotPromptUpdate(
                id="s001",
                still_prompt="Fresh director still description.",
                motion_prompt="Fresh director motion description.",
            )
        ]
    )
    service.update_prompts(pid, req)
    reloaded = project.load_manifest().shot("s001")
    assert reloaded.still.prompt_override is None
    assert reloaded.still.retry_override is None
    assert reloaded.video.prompt_override is None
    assert reloaded.video.retry_override is None
    assert reloaded.spec is not None
    assert reloaded.spec.still_scene == "Fresh director still description."
    assert reloaded.spec.motion_action == "Fresh director motion description."


def test_echoing_effective_prompts_is_not_an_edit(tmp_path: Path, monkeypatch) -> None:
    """The Prompts editor round-trips effective text; saving unrelated fields must keep overrides.

    Regression: the draft loads ``effective_still_scene`` / ``effective_motion_action`` (the
    prompt_override or relight prompt), so a plain re-save used to look like an edit of every
    such shot, clearing overrides, promoting them into the spec, and resetting approvals.
    """
    pid, project, manifest = _create_project_with_props(tmp_path)
    shot = manifest.shot("s001")
    original_scene = shot.spec.still_scene if shot.spec is not None else shot.still_prompt
    shot.still.retry_override = RetryOverride(drop_plate=True)
    shot.still.prompt_override = "Redo override still prose."
    shot.driving_video = "assets/driving/s001.mp4"
    shot.driving_video_prompt = "Relight with a crisp amber key."
    project.save_manifest(manifest)

    saved: dict[str, object] = {}
    monkeypatch.setattr(service, "open_project", lambda _pid: project)
    monkeypatch.setattr(
        service,
        "get_project_row",
        lambda _pid: {
            "id": pid,
            "stage": "videos_review",
            "still_approvals": {"s001": "approved"},
            "video_approvals": {"s001": "approved"},
            "prompts_approved": True,
            "video_prompts_approved": True,
        },
    )
    monkeypatch.setattr(service, "_save_project_meta", lambda *_a, **kw: saved.update(kw))
    monkeypatch.setattr(service, "build_project_detail", lambda _pid: {"ok": True})

    req = schemas.UpdatePromptsRequest(
        shots=[
            schemas.ShotPromptUpdate(
                id="s001",
                still_prompt="Redo override still prose.",
                motion_prompt="Relight with a crisp amber key.",
            )
        ]
    )
    service.update_prompts(pid, req)

    reloaded = project.load_manifest().shot("s001")
    assert reloaded.still.prompt_override == "Redo override still prose."
    assert reloaded.still.retry_override is not None and reloaded.still.retry_override.drop_plate
    assert reloaded.driving_video_prompt == "Relight with a crisp amber key."
    assert reloaded.spec is not None
    assert reloaded.spec.still_scene == original_scene
    assert saved.get("still_approvals") == {"s001": "approved"}
    assert saved.get("video_approvals") == {"s001": "approved"}
    assert saved.get("stage") == "videos_review"


def test_motion_edit_on_relit_shot_updates_driving_video_prompt(
    tmp_path: Path, monkeypatch
) -> None:
    """Relit shots display driving_video_prompt as motion; an edit must change what renders."""
    pid, project, manifest = _create_project_with_props(tmp_path)
    shot = manifest.shot("s001")
    shot.driving_video = "assets/driving/s001.mp4"
    shot.driving_video_prompt = "Relight with a crisp amber key."
    project.save_manifest(manifest)

    monkeypatch.setattr(service, "open_project", lambda _pid: project)
    monkeypatch.setattr(
        service,
        "get_project_row",
        lambda _pid: {
            "id": pid,
            "stage": "prompts_review",
            "still_approvals": {},
            "video_approvals": {},
            "prompts_approved": False,
            "video_prompts_approved": False,
        },
    )
    monkeypatch.setattr(service, "_save_project_meta", lambda *_a, **_kw: None)
    monkeypatch.setattr(service, "build_project_detail", lambda _pid: {"ok": True})

    req = schemas.UpdatePromptsRequest(
        shots=[schemas.ShotPromptUpdate(id="s001", motion_prompt="Relight with soft teal dusk.")]
    )
    service.update_prompts(pid, req)

    from mvdirector.planning.resolver import effective_shot_motion_action

    reloaded = project.load_manifest().shot("s001")
    assert reloaded.driving_video_prompt == "Relight with soft teal dusk."
    assert effective_shot_motion_action(reloaded) == "Relight with soft teal dusk."


def test_qa_audit_pass1_untouched_override_preservation_axis_pruning_and_ast_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass 1 /qa-audit regressions for songfilm#80 service, driving_video_prompt, and AST gate."""
    from mvdirector.models import FaceVisibilityMode

    from songfilm_api import assistant as assistant_mod

    project_id, project, manifest = _create_project_with_props(tmp_path)
    meta_store: dict[str, object] = {
        "id": project_id,
        "stage": "prompts_review",
        "still_approvals": {"s001": "approved"},
        "video_approvals": {"s001": "approved"},
        "prompts_approved": False,
        "video_prompts_approved": False,
    }
    monkeypatch.setattr(service, "open_project", lambda _pid: project)
    monkeypatch.setattr(service, "get_project_row", lambda _pid: meta_store)
    monkeypatch.setattr(
        service,
        "_save_project_meta",
        lambda _pid, **kwargs: meta_store.update(kwargs),
    )
    monkeypatch.setattr(service, "build_project_detail", lambda _pid: {"ok": True})

    # Seed shot s001 with active overrides + approved still + driving_video_prompt.
    sh = manifest.shot("s001")
    sh.still.prompt_override = "Retry prose scene."
    sh.still.retry_override = RetryOverride(
        framing=Framing.CLOSE_UP,
        face_visibility=FaceVisibilityMode.PROFILE,
        drop_plate=True,
        unbind_props=["prop_lantern"],
    )
    sh.driving_video = "inputs/driving_videos/s001.mp4"
    sh.driving_video_prompt = "Neon amber relight pass."
    sh.video.retry_override = RetryOverride(camera_move=CameraMove.STATIC)
    project.save_manifest(manifest)

    # 1. Echoing effective prompts unchanged must NOT clobber overrides or invalidate approvals.
    service.update_prompts(
        project_id,
        schemas.UpdatePromptsRequest(
            shots=[
                schemas.ShotPromptUpdate(
                    id="s001",
                    still_prompt="Retry prose scene.",
                    motion_prompt="Neon amber relight pass.",
                )
            ]
        ),
    )
    sh1 = project.load_manifest().shot("s001")
    assert sh1.still.retry_override is not None and sh1.still.retry_override.drop_plate is True
    assert sh1.video.retry_override is not None
    assert meta_store["still_approvals"] == {"s001": "approved"}

    # 2. Reverting framing back to base MEDIUM clears still.retry_override.framing; editing
    #    motion on a relit driving_video shot updates driving_video_prompt.
    service.update_prompts(
        project_id,
        schemas.UpdatePromptsRequest(
            shots=[
                schemas.ShotPromptUpdate(
                    id="s001",
                    framing=Framing.MEDIUM,
                    motion_prompt="Warm tungsten relight pass.",
                )
            ]
        ),
    )
    sh2 = project.load_manifest().shot("s001")
    assert sh2.still.retry_override is not None
    assert sh2.still.retry_override.framing is None
    assert sh2.still.retry_override.drop_plate is True
    assert sh2.driving_video_prompt == "Warm tungsten relight pass."
    assert sh2.video.retry_override is None

    # 3. Reverting still_prompt back to original base text clears prompt_override & retry_override.
    service.update_prompts(
        project_id,
        schemas.UpdatePromptsRequest(
            shots=[schemas.ShotPromptUpdate(id="s001", still_prompt=sh2.still_prompt)]
        ),
    )
    sh3 = project.load_manifest().shot("s001")
    assert sh3.still.prompt_override is None
    assert sh3.still.retry_override is None

    # 4. clear_shot_driving_video clears driving_video_prompt too.
    service.clear_shot_driving_video(project_id, "s001")
    sh4 = project.load_manifest().shot("s001")
    assert sh4.driving_video is None
    assert sh4.driving_video_prompt is None

    # 5. assistant.apply_shot_fix preserves overrides on unchanged prompt echoes.
    m_fix = project.load_manifest()
    m_fix.shot("s001").still.retry_override = RetryOverride(drop_plate=True)
    m_fix.shot("s001").video.retry_override = RetryOverride(camera_move=CameraMove.STATIC)
    project.save_manifest(m_fix)
    meta_store["still_approvals"] = {"s001": "approved"}
    meta_store["video_approvals"] = {"s001": "approved"}
    assistant_mod.apply_shot_fix(
        project_id,
        schemas.ApplySuggestedFixRequest(
            shot_id="s001",
            target_asset="prompt_only",
            still_prompt=sh4.still_prompt,
            motion_prompt=sh4.motion_prompt,
            regenerate_now=False,
        ),
    )
    sh5 = project.load_manifest().shot("s001")
    assert sh5.still.retry_override is not None and sh5.still.retry_override.drop_plate is True
    assert sh5.video.retry_override is not None
    assert sh5.video.retry_override.camera_move is CameraMove.STATIC
    assert meta_store["still_approvals"] == {"s001": "approved"}
    assert meta_store["video_approvals"] == {"s001": "approved"}

    # 5b. service.update_prompts: explicit plate_angle prunes still plate override; relit
    #     spec.motion_action edit sanitizes driving_video_prompt without dirtying approved still.
    m_relit = project.load_manifest()
    m_relit.shot("s001").driving_video = "inputs/driving_videos/s001.mp4"
    m_relit.shot("s001").driving_video_prompt = "Warm tungsten glow."
    project.save_manifest(m_relit)
    meta_store["still_approvals"] = {"s001": "approved"}
    service.update_prompts(
        project_id,
        schemas.UpdatePromptsRequest(
            shots=[
                schemas.ShotPromptUpdate(
                    id="s001",
                    spec=schemas.ShotSpecUpdate(motion_action="Cool\x00blue haze across the lens."),
                )
            ]
        ),
    )
    sh5b = project.load_manifest().shot("s001")
    assert sh5b.driving_video_prompt is not None and "\x00" not in sh5b.driving_video_prompt
    assert meta_store["still_approvals"] == {"s001": "approved"}

    service.update_prompts(
        project_id,
        schemas.UpdatePromptsRequest(
            shots=[
                schemas.ShotPromptUpdate(
                    id="s001",
                    motion_prompt="Oversize\x00relight " + ("glow " * 600),
                )
            ]
        ),
    )
    sh5b_cap = project.load_manifest().shot("s001")
    assert sh5b_cap.driving_video_prompt is not None
    assert "\x00" not in sh5b_cap.driving_video_prompt
    assert len(sh5b_cap.driving_video_prompt) <= 2000
    assert meta_store["still_approvals"] == {"s001": "approved"}

    service.update_prompts(
        project_id,
        schemas.UpdatePromptsRequest(
            shots=[schemas.ShotPromptUpdate(id="s001", plate_angle="wide")]
        ),
    )
    sh5c = project.load_manifest().shot("s001")
    assert sh5c.plate_angle == "wide"
    assert sh5c.still.retry_override is None

    # 6. AST gate catches AugAssign and tuple unpacking while allowing spec.model_copy().
    import importlib.util

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "check_prompt_writers.py"
    spec = importlib.util.spec_from_file_location("sf_check_prompt_writers", script_path)
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)

    bad_file = tmp_path / "bad_writer.py"
    bad_file.write_text(
        "def f(shot, spec):\n"
        "    shot.still_prompt += ' x'\n"
        "    shot.framing, shot.motion_prompt = None, 'y'\n"
        "    spec.model_copy(update={'framing': None})\n",
        encoding="utf-8",
    )
    violations = gate._check_file(bad_file, "bad_writer.py")
    assert len(violations) == 3
    assert not any("model_copy" in v for v in violations)
