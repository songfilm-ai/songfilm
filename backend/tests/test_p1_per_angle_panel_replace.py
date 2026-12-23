# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for PR-W2.3c: per-angle reference panel replacement (pre-plan, during-plan, post-plan)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mvdirector.models import Character, Manifest, VisualBible
from PIL import Image

from songfilm_api import service
from songfilm_api.main import app


def _png_bytes(
    size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (90, 130, 180)
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_replace_reference_panel_preplan_during_plan_and_postplan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Per-angle replace works pre-plan, during Plan, and post-plan while keeping other angles."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Panel Replace"}).json()["id"]
        proj = service.open_project(pid)

        # 1. Pre-plan swap with explicit state="base" normalizes and merges with default/base.
        r1 = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"state": "base", "angle": "profile"},
            files={"file": ("prof.png", _png_bytes((320, 320), (240, 20, 20)), "image/png")},
        )
        assert r1.status_code == 200, r1.text

        # 2. Simulate active Stage 2 Plan -> routes through unlocked stage_early_reference_panel.
        monkeypatch.setattr(service, "is_plan_active", lambda _pid: True)
        r2 = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"character": "default", "state": "base", "angle": "face"},
            files={"file": ("face.png", _png_bytes((280, 280), (20, 240, 20)), "image/png")},
        )
        assert r2.status_code == 200, r2.text
        monkeypatch.setattr(service, "is_plan_active", lambda _pid: False)
        preplan = r2.json()["preplan_turnarounds"]["default:base"]
        assert set(preplan["panels"].keys()) == {"profile", "face"}

        # Invalid angle rejected cleanly with 422.
        r_bad = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"angle": "upside_down"},
            files={"file": ("bad.png", _png_bytes((256, 256)), "image/png")},
        )
        assert r_bad.status_code == 422

        # 3. Post-plan apply locks non-None ReferenceSet.sheet + both panels and cleans preplan/.
        lead = Character(name="Nova", appearance="Short hair")
        proj.save_manifest(
            Manifest(
                title="Panel Replace",
                duration=3.0,
                fps=24,
                character=lead,
                characters={"lead": lead},
                shots=[],
                visual_bible=VisualBible(style="cinematic"),
            )
        )
        assert service.apply_staged_portraits_to_manifest(pid, proj) == 1
        locked = proj.load_manifest().characters["lead"].references["base"]
        assert locked.sheet is not None
        assert set(locked.panels.keys()) == {"profile", "face"}
        with Image.open(proj.path(locked.panels["profile"])) as p_img:
            assert p_img.size == (320, 320)

        # 4. Post-plan swap replaces ONLY 'three_quarter' and preserves 'profile' & 'face'.
        r3 = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"character": "lead", "angle": "three_quarter"},
            files={"file": ("3q.png", _png_bytes((384, 384), (20, 20, 240)), "image/png")},
        )
        assert r3.status_code == 200, r3.text
        post_ref = proj.load_manifest().characters["lead"].references["base"]
        assert set(post_ref.panels.keys()) == {"profile", "face", "three_quarter"}
        with Image.open(proj.path(post_ref.panels["three_quarter"])) as q_img:
            assert q_img.size == (384, 384)
        with Image.open(proj.path(post_ref.panels["profile"])) as p_img2:
            assert p_img2.size == (320, 320)
