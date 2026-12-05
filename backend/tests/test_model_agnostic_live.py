# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Live-mode workflow configuration comes from operators and bindings metadata, not model names."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from songfilm_api import service
from songfilm_api.config import Settings, get_settings, set_settings, validate_live_workflows

ROOT = Path(__file__).resolve().parents[2]
NEUTRAL_MAP = {
    "t2i": "image.bindings.json",
    "still": "image_edit.bindings.json",
    "lipsync": "talking.bindings.json",
    "i2v": "motion.bindings.json",
}


def _write_workflow(
    shared: Path, stem: str, *, profile: dict[str, Any] | None = None, class_type: str = "Node"
) -> None:
    shared.mkdir(parents=True, exist_ok=True)
    (shared / f"{stem}.api.json").write_text(
        json.dumps({"1": {"class_type": class_type, "inputs": {"image": ""}}}), encoding="utf-8"
    )
    bindings: dict[str, Any] = {
        "workflow": f"{stem}.api.json",
        "inputs": {"image": [{"node": "1", "field": "image"}]},
        "output": {"node": "1"},
    }
    if profile is not None:
        bindings["profile"] = profile
    (shared / f"{stem}.bindings.json").write_text(json.dumps(bindings), encoding="utf-8")


# ------------------------------------------------------------------------ no model names in code

_GENERATION_MODEL_NAMES = re.compile(
    r"(?i)(?<![a-z])(ltx|wan\d|wan[_ -]|qwen|flux\d|klein|minimax|seedance|infinite_?talk|"
    r"longcat|krea\d?|z-?image|hunyuan|lightx2v|magi2|kling|skyreels|multitalk|seedream|"
    r"nano.?banana)"
)


def test_songfilm_code_names_no_generation_models() -> None:
    """Only the deprecated ``compat_legacy`` module may name model families."""
    offenders: list[str] = []
    roots = [ROOT / "backend" / "src" / "songfilm_api", ROOT / "frontend" / "src"]
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.suffix not in {".py", ".ts", ".tsx"} or path.name == "compat_legacy.py":
                continue
            if "node_modules" in path.parts:
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _GENERATION_MODEL_NAMES.search(line):
                    offenders.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()[:110]}")
    assert offenders == [], "Model-specific references:\n" + "\n".join(offenders)


# ------------------------------------------------------------------------------ live workflow map


def test_live_map_from_settings_wins(tmp_path: Path) -> None:
    try:
        set_settings(Settings(data_dir=tmp_path / "data", live_workflows=dict(NEUTRAL_MAP)))
        assert service.live_workflows_map() == NEUTRAL_MAP
    finally:
        set_settings(None)


def test_live_map_from_shared_workflows_file(tmp_path: Path) -> None:
    try:
        set_settings(Settings(data_dir=tmp_path / "data"))
        shared = get_settings().data_dir / "workflows"
        shared.mkdir(parents=True)
        (shared / "live_workflows.json").write_text(json.dumps(NEUTRAL_MAP), encoding="utf-8")
        assert service.live_workflows_map() == NEUTRAL_MAP
    finally:
        set_settings(None)


def test_invalid_live_map_file_is_reported_and_ignored(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    try:
        set_settings(Settings(data_dir=tmp_path / "data"))
        shared = get_settings().data_dir / "workflows"
        shared.mkdir(parents=True)
        (shared / "live_workflows.json").write_text(
            json.dumps({"t2i": "../escape.bindings.json"}), encoding="utf-8"
        )
        result = service.live_workflows_map()
        assert "Ignoring invalid" in caplog.text
        assert set(result) >= {"t2i", "still", "lipsync", "i2v"}
    finally:
        set_settings(None)


@pytest.mark.parametrize(
    "bad",
    [
        {"t2i": "a.bindings.json"},  # missing roles
        {**NEUTRAL_MAP, "t2i": "a.api.json"},
        {**NEUTRAL_MAP, "Bad Role": "a.bindings.json"},
        {**NEUTRAL_MAP, "t2i": "sub/a.bindings.json"},
        ["not", "a", "mapping"],
    ],
)
def test_live_map_validation(bad: object) -> None:
    with pytest.raises(ValueError):
        validate_live_workflows(bad, "test")


def test_env_live_map_is_parsed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SONGFILM_LIVE_WORKFLOWS", json.dumps(NEUTRAL_MAP))
    assert Settings(data_dir=tmp_path / "data").live_workflows == NEUTRAL_MAP
    monkeypatch.setenv("SONGFILM_LIVE_WORKFLOWS", "{not json")
    with pytest.raises(ValueError, match="SONGFILM_LIVE_WORKFLOWS"):
        Settings(data_dir=tmp_path / "data")


def test_live_project_uses_configured_map(client: TestClient) -> None:
    from mvdirector.project import Project

    shared = get_settings().data_dir / "workflows"
    for stem in ("image", "image_edit", "talking", "motion"):
        _write_workflow(shared, stem)
    (shared / "live_workflows.json").write_text(json.dumps(NEUTRAL_MAP), encoding="utf-8")
    created = client.post("/api/projects", json={"title": "Configured", "demo_mode": False})
    assert created.status_code == 201, created.text
    cfg = Project.open(service._project_root(created.json()["id"])).config
    assert cfg.comfy.workflows == NEUTRAL_MAP


# ------------------------------------------------------------------- declared grids and offsets


@pytest.mark.parametrize(("declared", "expected"), [(64, 64), (32, 32), (None, 1)])
def test_live_project_size_grid_comes_from_bindings_profile(
    client: TestClient, declared: int | None, expected: int
) -> None:
    from mvdirector.project import Project

    shared = get_settings().data_dir / "workflows"
    profile = {"resolution": {"size_multiple": declared}} if declared else None
    for stem in ("image", "image_edit", "talking"):
        _write_workflow(shared, stem)
    _write_workflow(shared, "motion", profile=profile)
    (shared / "live_workflows.json").write_text(json.dumps(NEUTRAL_MAP), encoding="utf-8")
    created = client.post("/api/projects", json={"title": "Grid", "demo_mode": False})
    assert created.status_code == 201, created.text
    root = service._project_root(created.json()["id"])
    cfg = Project.open(root).config
    assert cfg.video.size_multiple == expected

    cfg.video.size_multiple = 16  # a grid someone chose is never overwritten
    service._apply_workflow_size_grid(root, cfg)
    assert cfg.video.size_multiple == 16


def test_declared_lipsync_audio_offset_is_applied(tmp_path: Path) -> None:
    from mvdirector import api as mvd_api
    from mvdirector.project import Project

    root = mvd_api.init_project(tmp_path / "proj")
    _write_workflow(
        root / "workflows", "talking", profile={"temporal": {"audio_vae_offset_seconds": 0.02}}
    )
    cfg = Project.open(root).config
    cfg.comfy.workflows["lipsync"] = "talking.bindings.json"
    service._apply_runtime_lipsync_backend(cfg, project_root=root)
    assert cfg.video.audio_vae_offset_seconds == pytest.approx(0.02)

    # Without a declaration (and without a legacy name) nothing is assumed.
    _write_workflow(root / "workflows", "plain")
    plain = Project.open(root).config
    plain.comfy.workflows["lipsync"] = "plain.bindings.json"
    service._apply_runtime_lipsync_backend(plain, project_root=root)
    assert plain.video.audio_vae_offset_seconds == 0.0

    # A custom offset is kept.
    custom = Project.open(root).config
    custom.comfy.workflows["lipsync"] = "talking.bindings.json"
    custom.video.audio_vae_offset_seconds = 0.01
    service._apply_runtime_lipsync_backend(custom, project_root=root)
    assert custom.video.audio_vae_offset_seconds == pytest.approx(0.01)
