# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for PR-W2.3b: pre-plan-safe character turnaround synthesis and plan lifecycle."""

from __future__ import annotations

import io
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible
from mvdirector.qc.vision import VisionVerdict
from PIL import Image

from songfilm_api import service
from songfilm_api.main import app


def _png_bytes(
    size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (90, 130, 180)
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _write_png(
    path: Path, size: tuple[int, int] = (1024, 1024), color: tuple[int, int, int] = (80, 120, 160)
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


def _make_ref_still_template() -> WorkflowTemplate:
    return WorkflowTemplate(
        name="ref_still",
        graph={"1": {}},
        bindings=WorkflowBindings(
            workflow="ref_still.json",
            inputs={"reference_image": [Binding(node="1", field="image")]},
        ),
    )


def test_preplan_turnaround_synthesis_drift_retry_replan_wipe_and_fast_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-plan turnaround works before Plan, retries on drift, survives replan wipe, and locks."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Preplan Synthesis"}).json()["id"]
        proj = service.open_project(pid)
        assert not proj.state.has_manifest()

        class _FakeProvider:
            def lease(self, _proj: Any) -> Any:
                return nullcontext(object())

        seed_calls = {"n": 0}

        def _fake_seed(
            project: Any, manifest: Any, photos: Any, **kwargs: Any
        ) -> mvd_reference.SeedReferenceResult:
            del manifest, photos
            seed_calls["n"] += 1
            cand = _write_png(
                project.reference_dir / f"lead_seed_{seed_calls['n']}.png",
                size=(1024, 1024),
                color=(20 * seed_calls["n"], 100, 150),
            )
            return mvd_reference.SeedReferenceResult(
                reference=None,
                sheet=None,
                panels={},
                candidates=[cand],
                mode="generate",
                layout=kwargs.get("layout") or "grid",
            )

        audit_calls = {"n": 0}

        def _fake_audit(
            sheet_path: Path, manifest: Any, **kwargs: Any
        ) -> tuple[bool, VisionVerdict]:
            del sheet_path, manifest, kwargs
            audit_calls["n"] += 1
            if audit_calls["n"] == 1:
                return False, VisionVerdict(
                    spec_match=0.80,
                    artifact_free=0.80,
                    character_match=0.40,
                    issues=["eye color drifted"],
                    fix="keep consistent eye color",
                )
            return True, VisionVerdict(spec_match=0.93, artifact_free=0.91, character_match=0.92)

        class _PassingPostCompJudge:
            def audit_post_composition_sheet(self, *_a: Any, **_kw: Any) -> VisionVerdict:
                return VisionVerdict(spec_match=0.93, artifact_free=0.92, character_match=0.92)

        monkeypatch.setattr(service, "_comfy_provider", lambda *a, **k: _FakeProvider())
        monkeypatch.setattr(
            service, "load_templates", lambda _p, _n: {"still": _make_ref_still_template()}
        )
        monkeypatch.setattr(
            service, "_build_reference_audit_judge", lambda _p: _PassingPostCompJudge()
        )
        monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)
        monkeypatch.setattr(mvd_reference, "audit_reference_sheet", _fake_audit)

        # 1. Pre-plan synthesis works BEFORE Stage 2 Plan (no has_manifest 400!), retries once.
        resp = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "character_name": "Nova", "state": "base", "layout": "grid"},
            files=[("files", ("portrait.png", _png_bytes((256, 256)), "image/png"))],
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert seed_calls["n"] == 2
        assert audit_calls["n"] == 2
        preplan = body["preplan_turnarounds"]["lead:base"]
        assert set(preplan["panels"].keys()) >= {"front", "profile", "three_quarter", "face"}
        assert preplan["qc"]["passed"] is True
        assert preplan["sheet"] in body["turnaround_qc"]

        # 2. Re-plan stale wipe preserves preplan/ when preserve_staged_portraits=True.
        service.wipe_stale_plan_assets(proj, phase="full", preserve_staged_portraits=True)
        assert proj.path(preplan["sheet"]).is_file()
        assert not service._is_remote_path_stale_for_plan(
            preplan["sheet"],
            dir_prefixes=("assets/stills/",),
            exact_files=frozenset(),
            clear_world=True,
            preserve_staged_portraits=True,
        )

        # 3. Post-plan apply locks sheet+panels with zero redundant GPU synthesis & cleans preplan/
        lead_char = Character(name="Nova", appearance="Short silver hair")
        proj.save_manifest(
            Manifest(
                title="Preplan Synthesis",
                duration=3.0,
                fps=24,
                character=lead_char,
                characters={"singer_1": lead_char},  # different id -> resolves via character_name!
                shots=[],
                visual_bible=VisualBible(style="cinematic"),
            )
        )
        applied = service.apply_staged_portraits_to_manifest(pid, proj)
        assert applied == 1
        assert seed_calls["n"] == 2
        locked = proj.load_manifest().characters["singer_1"].references["base"]
        assert locked.sheet is not None
        assert set(locked.panels.keys()) >= {"front", "profile", "three_quarter", "face"}
        assert not (proj.reference_dir / "preplan").exists()
