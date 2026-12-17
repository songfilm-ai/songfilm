# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for worker-portable analysis fingerprints and derived-set casting tasks."""

from __future__ import annotations

import os
from pathlib import Path

from mvdirector.config import ProjectConfig
from mvdirector.models import Manifest, SetDesign, VisualBible
from mvdirector.project import Project

from songfilm_api import service


def _make_project(root: Path) -> Project:
    (root / "inputs").mkdir(parents=True, exist_ok=True)
    cfg = ProjectConfig(title="Portable Fingerprint Track")
    cfg.inputs.mix = "inputs/mix.wav"
    proj = Project(root=root, config=cfg)
    return proj


def test_analysis_fingerprint_stable_across_workspace_paths_and_mtimes(tmp_path: Path) -> None:
    """Large audio files moved across worker dirs or touched by R2 pulls keep same fingerprint."""
    proj_a = _make_project(tmp_path / "worker_a" / "proj_1")
    proj_b = _make_project(tmp_path / "worker_b" / "proj_1")

    # >1 MiB payload to exercise the large-file sampled fingerprint branch.
    payload = b"RIFF" + bytes(range(256)) * 5000
    mix_a = proj_a.root / "inputs" / "mix.wav"
    mix_b = proj_b.root / "inputs" / "mix.wav"
    mix_a.write_bytes(payload)
    mix_b.write_bytes(payload)
    os.utime(mix_a, (1_700_000_000, 1_700_000_000))
    os.utime(mix_b, (1_750_000_000, 1_750_000_000))

    fp_a = service._analysis_fingerprint(proj_a)
    fp_b = service._analysis_fingerprint(proj_b)
    assert fp_a == fp_b

    # Mutating middle bytes of the audio file must invalidate the fingerprint.
    mutated = bytearray(payload)
    mutated[len(mutated) // 2] ^= 0xFF
    mix_b.write_bytes(bytes(mutated))
    assert service._analysis_fingerprint(proj_b) != fp_a


def test_analysis_fingerprint_ignores_planning_only_video_fields(tmp_path: Path) -> None:
    """Planning-only video toggles must not invalidate a cached audio analysis."""
    proj = _make_project(tmp_path / "proj_plan_only")
    (proj.root / "inputs" / "mix.wav").write_bytes(b"RIFF" + b"\x00" * 1024)
    before = service._analysis_fingerprint(proj)

    proj.config.video.cut_mode = "phrases"
    proj.config.video.auto_generate_end_frames = not proj.config.video.auto_generate_end_frames
    proj.config.video.max_clip_seconds = 4.0
    after = service._analysis_fingerprint(proj)
    assert after == before


def test_collect_missing_casting_tasks_handles_dangling_parent_and_panel_fallback(
    tmp_path: Path,
) -> None:
    """Dangling parent_set is treated as standalone; panel-only locked parents unblock children."""
    proj = _make_project(tmp_path / "proj_cast")
    (proj.root / "assets" / "plates").mkdir(parents=True, exist_ok=True)
    panel_rel = "assets/plates/hall_wide.png"
    (proj.root / panel_rel).write_bytes(b"\x89PNG\r\n\x1a\n")

    manifest = Manifest(
        title="Casting Sets Test",
        duration=20.0,
        fps=24,
        visual_bible=VisualBible(
            settings=[
                SetDesign(
                    name="Grand Hall",
                    description="Main hall",
                    plate=None,
                    panels={"wide": panel_rel},
                ),
                SetDesign(
                    name="Grand Hall Balcony",
                    description="Upper balcony",
                    parent_set="Grand Hall",
                ),
                SetDesign(
                    name="Orphan Rooftop",
                    description="Rooftop with missing parent",
                    parent_set="Deleted Set",
                ),
                SetDesign(
                    name="Unlocked Base",
                    description="Base not yet locked",
                ),
                SetDesign(
                    name="Derived Waiting",
                    description="Child of unlocked base",
                    parent_set="Unlocked Base",
                ),
            ]
        ),
        shots=[],
    )

    tasks = service._collect_missing_casting_tasks(
        proj,
        manifest,
        include_plates=True,
        include_characters=False,
    )
    by_name = {t.set_name: t for t in tasks}
    # Panel-only parent unblocks its derived child.
    assert "Grand Hall Balcony" in by_name
    assert by_name["Grand Hall Balcony"].has_parent_set is True
    # Dangling parent_set does not skip forever; treated as standalone base set.
    assert "Orphan Rooftop" in by_name
    assert by_name["Orphan Rooftop"].has_parent_set is False
    # Unlocked base is scheduled; its child waits until base is locked.
    assert "Unlocked Base" in by_name
    assert "Derived Waiting" not in by_name
