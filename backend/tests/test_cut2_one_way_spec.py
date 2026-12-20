# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Cut 2 tests for songfilm: one-way ShotSpec writers, effective prompt API fields, and CI gate."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from mvdirector.config import ProjectConfig
from mvdirector.models import (
    AudioSlice,
    Character,
    Framing,
    Manifest,
    SetDesign,
    Shot,
    ShotSpec,
    ShotType,
    VideoStyle,
    VisualBible,
)
from mvdirector.project import Project

from songfilm_api import demo, service


def test_songfilm_check_prompt_writers_passes_repo_and_catches_direct_write(
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    script = repo_root / "scripts" / "check_prompt_writers.py"
    ok = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=False)
    assert ok.returncode == 0, ok.stdout + ok.stderr

    bad_dir = tmp_path / "backend" / "src" / "songfilm_api"
    bad_dir.mkdir(parents=True)
    (bad_dir / "bad.py").write_text(
        "def mutate(shot):\n    shot.still_prompt = 'nope'\n    shot.framing = 'wide'\n",
        encoding="utf-8",
    )
    bad = subprocess.run(
        [sys.executable, str(script), "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 1
    assert "direct assignment to '.still_prompt'" in bad.stderr
    assert "direct assignment to '.framing'" in bad.stderr


def test_composed_prompts_expose_effective_still_scene_and_motion_action(
    tmp_path: Path,
) -> None:
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    proj = Project(root=proj_dir, config=ProjectConfig(title="Effective Scene"))
    shot = Shot(
        id="s001",
        index=0,
        start=0.0,
        end=4.0,
        type=ShotType.PERFORMANCE,
        framing=Framing.MEDIUM,
        setting="Main Hall",
        still_prompt="Legacy export text",
        motion_prompt="Legacy motion text",
        spec=ShotSpec(
            framing=Framing.MEDIUM,
            still_scene="Authoritative scene prose.",
            motion_action="Authoritative motion prose.",
        ),
        audio_slice=AudioSlice(path="a.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=96,
    )
    manifest = Manifest(
        title="Effective Scene",
        duration=4.0,
        fps=24,
        character=Character(name="Lead", appearance="Coat"),
        visual_bible=VisualBible(
            style="35mm",
            palette="amber",
            lighting="soft",
            settings=[SetDesign(name="Main Hall", description="Brick hall.")],
        ),
        shots=[shot],
    )
    proj.save_manifest(manifest)

    composed = service._compose_prompts_for_manifest(proj, manifest)
    assert composed["s001"].effective_still_scene == "Authoritative scene prose."
    assert composed["s001"].effective_motion_action == "Authoritative motion prose."

    # Active prompt overrides take precedence over base spec prose.
    shot.still.prompt_override = "Retry still scene override."
    shot.video.prompt_override = "Retry motion override."
    composed_ov = service._compose_prompts_for_manifest(proj, manifest)
    assert composed_ov["s001"].effective_still_scene == "Retry still scene override."
    assert composed_ov["s001"].effective_motion_action == "Retry motion override."


def test_demo_enrich_writes_shot_spec_one_way() -> None:
    shot = Shot(
        id="s001",
        index=0,
        start=0.0,
        end=4.0,
        type=ShotType.LIPSYNC,
        framing=Framing.CLOSE_UP,
        lyrics="hold the light",
        audio_slice=AudioSlice(path="a.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=96,
    )
    manifest = Manifest(
        title="Demo Spec",
        duration=4.0,
        fps=24,
        character=Character(name="Lead", appearance="Jacket"),
        shots=[shot],
    )
    demo.enrich_demo_manifest(
        manifest,
        music_style="indie pop",
        director_guidance="warm evening glow",
        video_style=VideoStyle.LIPSYNC,
    )
    assert shot.spec is not None
    assert shot.spec.still_scene == shot.still_prompt
    assert shot.spec.motion_action == shot.motion_prompt
    assert shot.spec.framing is shot.framing
