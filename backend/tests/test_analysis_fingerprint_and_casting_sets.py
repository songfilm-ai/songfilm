# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for worker-portable analysis fingerprints and derived-set casting tasks."""

from __future__ import annotations

import json
import os
from pathlib import Path

from mvdirector.config import ProjectConfig
from mvdirector.models import Analysis, Manifest, SetDesign, VisualBible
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

    # Mutating a single byte at 25% offset (outside old start/mid/end 64 KiB sample windows)
    # without changing file size must still invalidate the full streaming SHA-256 fingerprint.
    mutated = bytearray(payload)
    mutated[len(mutated) // 4] ^= 0xFF
    assert len(mutated) == len(payload)
    mix_b.write_bytes(bytes(mutated))
    assert service._analysis_fingerprint(proj_b) != fp_a


def test_reusable_analysis_migrates_legacy_v154_and_v155_markers_without_reanalysis(
    tmp_path: Path,
) -> None:
    """Legacy pre-v1.5.5 and v1.5.5 markers pass once, upgrade in place, and catch later edits."""
    payload = b"RIFF" + bytes(range(256)) * 6000  # ~1.5 MiB
    analysis = Analysis(
        duration=10.0, tempo_bpm=120.0, beats=[], bars=[], bar_intensity=[], vocal_windows=[]
    )

    for legacy_mode in ("legacy_v154", "legacy_v155"):
        proj = _make_project(tmp_path / f"proj_{legacy_mode}")
        mix_path = proj.root / "inputs" / "mix.wav"
        mix_path.write_bytes(payload)
        proj.save_analysis(analysis)

        marker_path = proj.root / service._ANALYSIS_FINGERPRINT_FILE
        marker_path.write_text(
            json.dumps(
                {
                    "fingerprint": service._analysis_fingerprint(proj, _mode=legacy_mode),
                    "audio_fingerprint": service._analysis_fingerprint(
                        proj, include_style=False, _mode=legacy_mode
                    ),
                }
            ),
            encoding="utf-8",
        )

        # Existing project reuses cached analysis without re-analyzing AND migrates marker format.
        assert service._reusable_analysis(proj) is True
        upgraded = json.loads(marker_path.read_text(encoding="utf-8"))
        assert upgraded["format"] == service._ANALYSIS_FINGERPRINT_FORMAT
        assert upgraded["fingerprint"] == service._analysis_fingerprint(proj)

        # After migration, an in-place same-size edit outside old sampled windows busts the cache.
        mutated = bytearray(payload)
        mutated[len(mutated) // 4] ^= 0xFF
        mix_path.write_bytes(bytes(mutated))
        assert service._reusable_analysis(proj) is False


def test_reusable_analysis_ignore_style_legacy_migration_does_not_stamp_new_style(
    tmp_path: Path,
) -> None:
    """When only audio_fingerprint matches a legacy marker under ignore_style=True,
    migration must upgrade audio_fingerprint without falsely validating the changed style."""
    payload = b"RIFF" + bytes(range(256)) * 6000  # ~1.5 MiB
    analysis = Analysis(
        duration=10.0, tempo_bpm=120.0, beats=[], bars=[], bar_intensity=[], vocal_windows=[]
    )
    proj = _make_project(tmp_path / "proj_style_changed")
    (proj.root / "inputs" / "mix.wav").write_bytes(payload)
    style_path = proj.root / "inputs" / "style.md"
    style_path.write_text("Genre: indie rock\nTempo: 120 BPM\n", encoding="utf-8")
    proj.save_analysis(analysis)

    marker_path = proj.root / service._ANALYSIS_FINGERPRINT_FILE
    marker_path.write_text(
        json.dumps(
            {
                "fingerprint": service._analysis_fingerprint(proj, _mode="legacy_v155"),
                "audio_fingerprint": service._analysis_fingerprint(
                    proj, include_style=False, _mode="legacy_v155"
                ),
            }
        ),
        encoding="utf-8",
    )

    # Mutate style.md while leaving audio untouched.
    style_path.write_text("Genre: ambient jazz\nTempo: 80 BPM\n", encoding="utf-8")

    # Style-ignoring check reuses audio analysis and migrates only audio_fingerprint.
    assert service._reusable_analysis(proj, ignore_style=True) is True
    upgraded = json.loads(marker_path.read_text(encoding="utf-8"))
    assert upgraded["format"] == service._ANALYSIS_FINGERPRINT_FORMAT
    assert upgraded["fingerprint"] is None
    assert upgraded["audio_fingerprint"] == service._analysis_fingerprint(proj, include_style=False)

    # A subsequent style-sensitive check must NOT falsely treat the new style as analyzed.
    assert service._reusable_analysis(proj, ignore_style=False) is False
    # Audio-only reuse still succeeds until audio actually changes.
    assert service._reusable_analysis(proj, ignore_style=True) is True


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


def test_reusable_analysis_treats_corrupt_or_hostile_markers_as_cache_miss(tmp_path: Path) -> None:
    """Malformed markers (wrong types, bad bytes, deeply nested JSON) fall back to re-analysis."""
    proj = _make_project(tmp_path / "proj_hostile")
    (proj.root / "inputs" / "mix.wav").write_bytes(b"RIFF" + bytes(range(256)) * 6000)
    proj.save_analysis(
        Analysis(
            duration=10.0, tempo_bpm=120.0, beats=[], bars=[], bar_intensity=[], vocal_windows=[]
        )
    )
    marker_path = proj.root / service._ANALYSIS_FINGERPRINT_FILE
    hostile = [
        b"[]",
        b"null",
        b'{"format": 5, "fingerprint": 1}',
        b"\xff\xfe\x00not-json",
        b'{"fingerprint": "ab',
        b"[" * 200_000 + b"]" * 200_000,
    ]
    for payload in hostile:
        marker_path.write_bytes(payload)
        assert service._reusable_analysis(proj) is False
        assert service._reusable_analysis(proj, ignore_style=True) is False
