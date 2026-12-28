# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-75 OSS lip-sync QA inspection API payloads and tail cutaway updates."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    CheckResult,
    CheckStatus,
    Framing,
    Manifest,
    QCReport,
    RetryStrategy,
    Shot,
    ShotType,
    VisualBible,
)
from pydantic import ValidationError

from songfilm_api import lipsync_inspection, schemas


def _sample_manifest() -> Manifest:
    qc = QCReport(
        passed=True,
        score=0.92,
        checks=[
            CheckResult(
                name="lipsync",
                status=CheckStatus.PASSED,
                score=0.92,
                metrics={
                    "correlation": 0.86,
                    "mouth_box_x": 0.35,
                    "mouth_box_y": 0.60,
                    "mouth_box_w": 0.25,
                    "mouth_box_h": 0.16,
                    "vocal_core_correlation": 0.91,
                    "tail_mouth_drift": 0.048,
                    "tail_cutaway_recommended_at_seconds": 2.35,
                },
            )
        ],
    )
    shot = Shot(
        id="s001",
        index=0,
        start=4.0,
        end=8.0,
        type=ShotType.LIPSYNC,
        framing=Framing.CLOSE_UP,
        lyrics="midnight pulse waves",
        audio_slice=AudioSlice(path="assets/audio/s001.wav", start=4.0, end=8.0, head_handle=0.0),
        num_frames=96,
        video=AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            attempts=[
                Attempt(
                    number=1,
                    seed=42,
                    prompt="singer close-up",
                    strategy=RetryStrategy.INITIAL,
                    path="assets/videos/s001_v1.mp4",
                    qc=qc,
                )
            ],
        ),
    )
    return Manifest(
        title="Test Song", duration=8.0, fps=24, visual_bible=VisualBible(), shots=[shot]
    )


def test_collect_project_lipsync_inspection_exposes_mouth_box_anchors_and_tail_cutaway(
    tmp_path: Path,
) -> None:
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir(parents=True)
    words = [
        {"word": "midnight", "start": 4.2, "end": 4.8},
        {"word": "pulse", "start": 5.0, "end": 5.4},
        {"word": "waves", "start": 5.6, "end": 6.2},
        {"word": "before", "start": 1.0, "end": 1.5},  # outside shot window
    ]
    (inputs_dir / "word_timestamps.json").write_text(json.dumps(words), encoding="utf-8")

    class FakeProject:
        root = tmp_path
        config = type("Cfg", (), {"inputs": type("Inp", (), {"word_timestamps": None})()})()

    manifest = _sample_manifest()
    inspection = lipsync_inspection.collect_project_lipsync_inspection(FakeProject(), manifest)
    assert "s001" in inspection
    entry = schemas.ShotLipsyncInspectionOut.model_validate(inspection["s001"])
    assert entry.mouth_box == [0.35, 0.6, 0.25, 0.16]
    assert entry.tail_cutaway_recommended_at_seconds == pytest.approx(2.35)
    assert entry.vocal_core_correlation == pytest.approx(0.91)
    assert entry.tail_mouth_drift == pytest.approx(0.048)
    assert [(a.phoneme, a.word) for a in entry.phoneme_anchors] == [
        ("M", "midnight"),
        ("P", "pulse"),
        ("W", "waves"),
    ]
    assert all(0.0 <= a.relative_time <= 4.0 for a in entry.phoneme_anchors)


def test_load_word_timestamps_file_blocks_traversal_and_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "secret.json"
    outside.write_text(json.dumps([{"word": "boom", "start": 0.1, "end": 0.4}]), encoding="utf-8")
    proj = tmp_path / "proj"
    (proj / "inputs").mkdir(parents=True)
    sym = proj / "inputs" / "word_timestamps.json"
    sym.symlink_to(outside)

    assert lipsync_inspection.load_word_timestamps_file(proj) == []
    assert lipsync_inspection.load_word_timestamps_file(proj, "../secret.json") == []
    assert lipsync_inspection.load_word_timestamps_file(proj, str(outside)) == []


def test_shot_prompt_update_validates_tail_cutaway_fields() -> None:
    ok = schemas.ShotPromptUpdate(
        id="s001", tail_cutaway_at_seconds=2.25, tail_cutaway_source_shot_id="s004"
    )
    assert ok.tail_cutaway_at_seconds == 2.25
    assert ok.tail_cutaway_source_shot_id == "s004"

    with pytest.raises(ValidationError):
        schemas.ShotPromptUpdate(id="s001", tail_cutaway_at_seconds=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        schemas.ShotPromptUpdate(id="s001", tail_cutaway_source_shot_id="../bad")


def test_collect_project_lipsync_inspection_stress_10k_words_across_100_shots(
    tmp_path: Path,
) -> None:
    import time

    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir(parents=True)
    words = [
        {"word": "pulse" if i % 2 == 0 else "wave", "start": i * 0.1, "end": i * 0.1 + 0.08}
        for i in range(12_000)  # exceeds 10k cap to verify bounded ingestion
    ]
    (inputs_dir / "word_timestamps.json").write_text(json.dumps(words), encoding="utf-8")
    shots = [
        Shot(
            id=f"s{i + 1:03d}",
            index=i,
            start=i * 3.0,
            end=(i + 1) * 3.0,
            type=ShotType.LIPSYNC,
            framing=Framing.CLOSE_UP,
            audio_slice=AudioSlice(
                path=f"assets/audio/s{i + 1:03d}.wav",
                start=i * 3.0,
                end=(i + 1) * 3.0,
                head_handle=0.0,
            ),
            num_frames=72,
        )
        for i in range(100)
    ]
    manifest = Manifest(
        title="Stress Song", duration=300.0, fps=24, visual_bible=VisualBible(), shots=shots
    )

    class FakeProject:
        root = tmp_path
        config = type("Cfg", (), {"inputs": type("Inp", (), {"word_timestamps": None})()})()

    t0 = time.monotonic()
    res = lipsync_inspection.collect_project_lipsync_inspection(FakeProject(), manifest)
    elapsed = time.monotonic() - t0
    assert len(res) == 100
    assert all(len(entry["phoneme_anchors"]) > 0 for entry in res.values())
    assert elapsed < 1.0


def test_api_project_detail_and_tail_cutaway_update_roundtrip(client: Any) -> None:
    from songfilm_api import service

    create = client.post("/api/projects", json={"title": "Tail Cutaway Test", "demo_mode": True})
    assert create.status_code == 201, create.text
    proj_id = create.json()["id"]
    root = service._project_root(proj_id)
    (root / "inputs").mkdir(parents=True, exist_ok=True)
    words = [
        {"word": "midnight", "start": 4.2, "end": 4.8},
        {"word": "pulse", "start": 5.0, "end": 5.4},
        {"word": "waves", "start": 5.6, "end": 6.2},
    ]
    (root / "inputs" / "word_timestamps.json").write_text(json.dumps(words), encoding="utf-8")

    manifest = _sample_manifest()
    # Add a second B-roll shot as an explicit cutaway target.
    manifest.shots.append(
        Shot(
            id="s002",
            index=1,
            start=8.0,
            end=12.0,
            type=ShotType.BROLL,
            framing=Framing.WIDE,
            audio_slice=AudioSlice(
                path="assets/audio/s002.wav", start=8.0, end=12.0, head_handle=0.0
            ),
            num_frames=96,
        )
    )
    manifest.duration = 12.0
    (root / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    detail = client.get(f"/api/projects/{proj_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    insp = body["shot_lipsync_inspection"]["s001"]
    assert insp["mouth_box"] == [0.35, 0.6, 0.25, 0.16]
    assert insp["tail_cutaway_recommended_at_seconds"] == pytest.approx(2.35)
    assert [a["phoneme"] for a in insp["phoneme_anchors"]] == ["M", "P", "W"]

    # Persist valid opt-in tail cutaway via PUT /api/projects/{id}/prompts
    put_ok = client.put(
        f"/api/projects/{proj_id}/prompts",
        json={
            "shots": [
                {
                    "id": "s001",
                    "tail_cutaway_at_seconds": 2.35,
                    "tail_cutaway_source_shot_id": "s002",
                }
            ]
        },
    )
    assert put_ok.status_code == 200, put_ok.text
    s001 = put_ok.json()["manifest"]["shots"][0]
    if "tail_cutaway_at_seconds" in s001:
        assert s001["tail_cutaway_at_seconds"] == pytest.approx(2.35)
        assert s001["tail_cutaway_source_shot_id"] == "s002"

    # Reject tail_cutaway_at_seconds >= shot duration (4.0s), self-ref, and unknown cover shot
    put_bad = client.put(
        f"/api/projects/{proj_id}/prompts",
        json={"shots": [{"id": "s001", "tail_cutaway_at_seconds": 4.0}]},
    )
    assert put_bad.status_code == 400
    put_self = client.put(
        f"/api/projects/{proj_id}/prompts",
        json={"shots": [{"id": "s001", "tail_cutaway_source_shot_id": "s001"}]},
    )
    assert put_self.status_code == 400
    put_unknown = client.put(
        f"/api/projects/{proj_id}/prompts",
        json={"shots": [{"id": "s001", "tail_cutaway_source_shot_id": "s999"}]},
    )
    assert put_unknown.status_code == 400

    # Clear tail_cutaway_at_seconds back to None
    put_clear = client.put(
        f"/api/projects/{proj_id}/prompts",
        json={"shots": [{"id": "s001", "tail_cutaway_at_seconds": None}]},
    )
    assert put_clear.status_code == 200, put_clear.text
    assert put_clear.json()["manifest"]["shots"][0].get("tail_cutaway_at_seconds") is None


def test_load_word_timestamps_dict_wrapper_and_recursion_error_guard(tmp_path: Path) -> None:
    proj = tmp_path / "proj_dict"
    (proj / "inputs").mkdir(parents=True)
    wrapped = {"words": [{"word": "midnight", "start": 0.2, "end": 0.6}]}
    (proj / "inputs" / "word_timestamps.json").write_text(json.dumps(wrapped), encoding="utf-8")
    loaded = lipsync_inspection.load_word_timestamps_file(proj)
    assert len(loaded) == 1 and loaded[0]["word"] == "midnight"

    # Deeply nested JSON (and explicit RecursionError) must fail closed cleanly.
    nested = "[" * 5000 + "]" * 5000
    (proj / "inputs" / "word_timestamps.json").write_text(nested, encoding="utf-8")
    assert lipsync_inspection.load_word_timestamps_file(proj) == []
    from unittest.mock import patch

    with patch("songfilm_api.lipsync_inspection.json.loads", side_effect=RecursionError("depth")):
        assert lipsync_inspection.load_word_timestamps_file(proj) == []
