# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-146: forwarding and preserving reference sheet layout in songfilm."""

from __future__ import annotations

import io
import json
import os
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible, WardrobeState
from mvdirector.store import LocalAssetStorage
from PIL import Image

from songfilm_api import service
from songfilm_api.main import app


def _png_bytes(
    size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (90, 130, 180)
) -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", size, color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _write_grid_sheet(path: Path, size: tuple[int, int] = (1536, 1536)) -> Path:
    """Create a 2x2 four-panel turnaround sheet with distinct quadrants."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    half_w, half_h = w // 2, h // 2
    with Image.new("RGB", size, (240, 240, 240)) as sheet:
        colors = [
            (0, 0, (190, 70, 70)),
            (half_w, 0, (70, 170, 90)),
            (0, half_h, (70, 110, 190)),
            (half_w, half_h, (180, 140, 70)),
        ]
        for ox, oy, rgb in colors:
            with Image.new("RGB", (half_w - 4, half_h - 4), rgb) as tile:
                sheet.paste(tile, (ox + 2, oy + 2))
        sheet.save(path, format="PNG")
    return path


def _write_row_sheet(path: Path, size: tuple[int, int] = (1536, 384)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.new("RGB", size, (130, 150, 170)) as img:
        img.save(path, format="PNG")
    return path


def _seed_manifest(project_id: str) -> None:
    proj = service.open_project(project_id)
    lead = Character(
        name="Lead Vocalist",
        appearance="Performer in late 20s with wavy dark hair.",
        wardrobe=[
            WardrobeState(id="base", description="Structured dark jacket and boots."),
            WardrobeState(id="stage", description="Tailored velvet blazer."),
        ],
    )
    manifest = Manifest(
        title="Layout Contract Track",
        duration=16.0,
        fps=24,
        character=lead,
        characters={"lead": lead},
        visual_bible=VisualBible(style="35mm live-action cinema", is_realistic_style=True),
    )
    proj.save_manifest(manifest)


def _create_planned_row_project(tc: TestClient, title: str) -> str:
    created = tc.post("/api/projects", json={"title": title, "demo_mode": True})
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])
    _seed_manifest(pid)
    proj = service.open_project(pid)
    assert proj.config.reference.layout == "row"
    return pid


def test_lock_1536_grid_candidate_via_api_on_default_row_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Locking a 1536x1536 2x2 grid turnaround succeeds on default 'row' projects."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = _create_planned_row_project(tc, "Grid Lock On Row Project")
        proj = service.open_project(pid)

        # 1) Seeded 1536x1536 grid candidate with .layout.json sidecar locks cleanly with
        #    layout=None and infers (character, state) even with the `_seed_candidate_` suffix.
        cand_grid = _write_grid_sheet(proj.reference_dir / "lead_base_seed_candidate_01.png")
        mvd_reference.sheet_metadata_sidecar_path(cand_grid).write_text(
            json.dumps(
                {"layout": "grid", "panel_names": list(mvd_reference.SEED_GRID_PANEL_NAMES)}
            ),
            encoding="utf-8",
        )
        res_sidecar = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": proj.rel(cand_grid)},
        )
        assert res_sidecar.status_code == 200, res_sidecar.text

        manifest = proj.load_manifest()
        ref = manifest.characters["lead"].references["base"]
        assert ref.layout == "grid"
        assert ref.sheet is not None
        assert list(ref.panels) == ["front", "profile", "back", "face"]
        for panel_rel in ref.panels.values():
            with Image.open(proj.path(panel_rel)) as panel_img:
                pw, ph = panel_img.size
            assert 500 <= pw <= 768
            assert 500 <= ph <= 768
        locked_sheet = proj.path(ref.sheet)
        assert mvd_reference.recorded_sheet_layout(locked_sheet) == "grid"

        # 2) Unannotated 1536x1536 grid sheet locks cleanly when explicit layout="grid" is passed.
        cand_explicit = _write_grid_sheet(proj.reference_dir / "lead_stage_candidate_01.png")
        res_explicit = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={
                "image_path": proj.rel(cand_explicit),
                "character": "lead",
                "state": "stage",
                "layout": "grid",
            },
        )
        assert res_explicit.status_code == 200, res_explicit.text
        manifest_after = proj.load_manifest()
        stage_ref = manifest_after.characters["lead"].references["stage"]
        assert stage_ref.layout == "grid"
        assert list(stage_ref.panels) == ["front", "profile", "three_quarter", "face"]

        # 3) Re-locking the already-locked 1536x1536 grid sheet with layout=None succeeds cleanly.
        res_relock = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": ref.sheet, "character": "lead", "state": "base"},
        )
        assert res_relock.status_code == 200, res_relock.text
        assert proj.load_manifest().characters["lead"].references["base"].layout == "grid"

        # 4) Default 'row' sheet locking remains 100% unchanged.
        cand_row = _write_row_sheet(proj.reference_dir / "lead_base_candidate_02.png")
        res_row = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": proj.rel(cand_row), "character": "lead", "state": "base"},
        )
        assert res_row.status_code == 200, res_row.text
        row_ref = proj.load_manifest().characters["lead"].references["base"]
        assert row_ref.layout == "row"
        assert list(row_ref.panels) == ["front", "profile", "three_quarter", "face"]


def test_unannotated_square_portrait_and_invalid_layouts_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unannotated square portraits and bad aspect ratios still raise errors when split=True."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = _create_planned_row_project(tc, "Strict Layout Validation")
        proj = service.open_project(pid)

        # 1) Unannotated 1536x1536 square portrait with single=False, layout=None MUST fail.
        square = _write_grid_sheet(proj.reference_dir / "solo_portrait.png")
        res_fail = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": proj.rel(square), "character": "lead", "state": "base"},
        )
        assert res_fail.status_code == 400
        assert "row" in res_fail.json()["detail"].lower()

        # 2) Explicit layout="row" on 1536x1536 fails cleanly.
        res_wrong_row = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={
                "image_path": proj.rel(square),
                "character": "lead",
                "state": "base",
                "layout": "row",
            },
        )
        assert res_wrong_row.status_code == 400

        # 3) Invalid layout value is rejected at schema and service layers.
        res_bad_schema = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": proj.rel(square), "layout": "diagonal"},
        )
        assert res_bad_schema.status_code == 422
        with pytest.raises(HTTPException) as exc_info:
            service.lock_reference_sheet(
                pid,
                image_path=proj.rel(square),
                character="lead",
                state="base",
                layout="diagonal",  # type: ignore[arg-type]
            )
        assert exc_info.value.status_code == 400

        # 4) Extreme invalid aspect ratio fails even with layout="auto".
        tall_strip = proj.reference_dir / "tall_strip.png"
        with Image.new("RGB", (120, 960), (90, 90, 120)) as img:
            img.save(tall_strip, format="PNG")
        res_auto_fail = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={
                "image_path": proj.rel(tall_strip),
                "character": "lead",
                "state": "base",
                "layout": "auto",
            },
        )
        assert res_auto_fail.status_code == 400

        # 5) single=True locks a square portrait cleanly and clears stale .layout.json.
        res_grid = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={
                "image_path": proj.rel(square),
                "character": "lead",
                "state": "base",
                "layout": "grid",
            },
        )
        assert res_grid.status_code == 200
        grid_sheet = proj.load_manifest().characters["lead"].references["base"].sheet
        assert grid_sheet is not None
        sheet_path = proj.path(grid_sheet)
        assert mvd_reference.sheet_metadata_sidecar_path(sheet_path).is_file()

        res_single = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={
                "image_path": proj.rel(square),
                "character": "lead",
                "state": "base",
                "single": True,
            },
        )
        assert res_single.status_code == 200
        assert proj.load_manifest().characters["lead"].references["base"].layout is None
        assert not mvd_reference.sheet_metadata_sidecar_path(sheet_path).exists()


def test_upload_reference_sheet_forwards_explicit_grid_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /references/upload honors layout='grid' on single=False without weakening default."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = _create_planned_row_project(tc, "Upload Grid Sheet")
        grid_bytes = _png_bytes((1536, 1536), (110, 140, 170))

        # Without layout, single=False on a 1536x1536 upload fails on a default 'row' project.
        res_no_layout = tc.post(
            f"/api/projects/{pid}/references/upload",
            data={"character": "lead", "state": "base", "single": "false"},
            files={"file": ("turnaround.png", grid_bytes, "image/png")},
        )
        assert res_no_layout.status_code == 400

        # With explicit layout="grid", single=False slices all 4 panels cleanly.
        res_grid = tc.post(
            f"/api/projects/{pid}/references/upload",
            data={"character": "lead", "state": "base", "single": "false", "layout": "grid"},
            files={"file": ("turnaround.png", grid_bytes, "image/png")},
        )
        assert res_grid.status_code == 200, res_grid.text
        proj = service.open_project(pid)
        ref = proj.load_manifest().characters["lead"].references["base"]
        assert ref.layout == "grid"
        assert list(ref.panels) == ["front", "profile", "three_quarter", "face"]


def test_remote_layout_sidecar_push_pull_and_preservation_across_workflows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Synthesized grid candidates push/pull .layout.json and preserve layout across edits."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))

    class _MemoryRemoteStorage(LocalAssetStorage):
        def __init__(self) -> None:
            self.objects: dict[str, bytes] = {}
            self.pushed: list[str] = []
            self.pulled: list[str] = []
            self.deleted: list[str] = []
            self.root: Path | None = None

        def push_file(self, rel_path: str) -> None:
            self.pushed.append(rel_path)
            if self.root is not None:
                p = self.root / rel_path
                if p.is_file():
                    self.objects[rel_path] = p.read_bytes()

        def pull_file(self, rel_path: str) -> bool:
            self.pulled.append(rel_path)
            if self.root is not None and rel_path in self.objects:
                dst = self.root / rel_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(self.objects[rel_path])
                return True
            return False

        def delete_object(self, rel_path: str) -> None:
            self.deleted.append(rel_path)
            self.objects.pop(rel_path, None)

    remote = _MemoryRemoteStorage()

    with TestClient(app) as tc:
        pid = _create_planned_row_project(tc, "Remote Sidecar Grid Flow")
        proj = service.open_project(pid)
        remote.root = proj.root

        real_open = service.open_project

        def _open_with_remote(project_id: str, **kwargs: Any) -> Any:
            opened = real_open(project_id, **kwargs)
            if project_id == pid:
                opened.storage = remote
            return opened

        monkeypatch.setattr(service, "open_project", _open_with_remote)

        # 1) Create a 1536x1536 grid candidate + store its .layout.json ONLY in remote storage.
        cand = _write_grid_sheet(proj.reference_dir / "lead_base_seed_candidate_01.png")
        layout_sc = mvd_reference.sheet_metadata_sidecar_path(cand)
        remote.objects[proj.rel(layout_sc)] = json.dumps({"layout": "grid"}).encode("utf-8")
        assert not layout_sc.exists()

        # Locking with layout=None pulls .layout.json from remote storage, locks cleanly as grid,
        # and pushes the locked sheet's .layout.json back to remote storage!
        res_lock = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": proj.rel(cand), "character": "lead", "state": "base"},
        )
        assert res_lock.status_code == 200, res_lock.text
        assert proj.rel(layout_sc) in remote.pulled
        locked_ref = proj.load_manifest().characters["lead"].references["base"]
        assert locked_ref.layout == "grid"
        assert locked_ref.sheet is not None
        sheet_sc_rel = proj.rel(
            mvd_reference.sheet_metadata_sidecar_path(proj.path(locked_ref.sheet))
        )
        assert sheet_sc_rel in remote.pushed

        # 2) Replacing a single angle panel preserves ReferenceSet.layout == "grid".
        res_replace = tc.post(
            f"/api/projects/{pid}/references/replace-panel",
            data={"angle": "front", "character": "lead", "state": "base"},
            files={"file": ("front.png", _png_bytes((512, 512), (200, 120, 90)), "image/png")},
        )
        assert res_replace.status_code == 200, res_replace.text
        assert proj.load_manifest().characters["lead"].references["base"].layout == "grid"

        # 3) Locking single=True deletes remote <sheet>.layout.json so it cannot resurrect.
        res_single = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={
                "image_path": proj.rel(cand),
                "character": "lead",
                "state": "base",
                "single": True,
            },
        )
        assert res_single.status_code == 200, res_single.text
        assert sheet_sc_rel in remote.deleted


def test_preplan_grid_adoption_and_symlink_sidecar_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-plan direct 1536x1536 grid turnaround adopts layout='grid'; symlink sidecar refused."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        created = tc.post(
            "/api/projects", json={"title": "Preplan Grid Adoption", "demo_mode": True}
        )
        assert created.status_code == 201
        pid = str(created.json()["id"])

        # Pre-plan direct synthesis builds a grid turnaround before manifest.json exists.
        res_pre = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "direct", "layout": "grid"},
            files=[("files", ("front.png", _png_bytes((512, 512), (100, 140, 190)), "image/png"))],
        )
        assert res_pre.status_code == 200, res_pre.text

        # Seed manifest and apply pre-plan turnaround onto default 'row' project.
        _seed_manifest(pid)
        proj = service.open_project(pid)
        applied = service.apply_staged_portraits_to_manifest(pid, proj)
        assert applied == 1

        ref = proj.load_manifest().characters["lead"].references["base"]
        assert ref.layout == "grid"
        assert ref.sheet is not None
        sheet_path = proj.path(ref.sheet)
        assert mvd_reference.recorded_sheet_layout(sheet_path) == "grid"

        # Re-locking the adopted grid sheet with layout=None works cleanly on the 'row' project.
        res_relock = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": ref.sheet, "character": "lead", "state": "base"},
        )
        assert res_relock.status_code == 200, res_relock.text

        # Symlinked .layout.json sidecar pointing outside workspace is refused with HTTP 400.
        outside = tmp_path / "outside.json"
        outside.write_text('{"layout": "grid"}', encoding="utf-8")
        cand_sym = _write_grid_sheet(proj.reference_dir / "sym_test_candidate_01.png")
        os.symlink(outside, mvd_reference.sheet_metadata_sidecar_path(cand_sym))
        res_sym = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": proj.rel(cand_sym), "character": "lead", "state": "base"},
        )
        assert res_sym.status_code == 400
        assert "symlink" in res_sym.json()["detail"].lower()


def test_postplan_generate_grid_turnaround_preserves_layout_in_manifest_and_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-plan upload-multi generate with layout='grid' keeps ReferenceSet.layout == 'grid'."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = _create_planned_row_project(tc, "Postplan Multi Grid")
        proj = service.open_project(pid)

        class _FakeProvider:
            def lease(self, _proj: Any) -> Any:
                return nullcontext(object())

        def _fake_seed(
            project_dir: Any, photos: Any, **kwargs: Any
        ) -> mvd_reference.SeedReferenceResult:
            del photos
            p = (
                service.open_project(pid)
                if not hasattr(project_dir, "reference_dir")
                else project_dir
            )
            cand = _write_grid_sheet(p.reference_dir / "lead_base_seed_candidate_01.png")
            mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
                json.dumps({"layout": "grid"}), encoding="utf-8"
            )
            ref = None
            sheet = None
            panels: dict[str, Path] = {}
            if kwargs.get("lock"):
                ref = mvd_reference.lock_reference(
                    p,
                    p.load_manifest(),
                    cand,
                    state_id=kwargs.get("state"),
                    character_id=kwargs.get("character"),
                    layout="grid",
                )
                with p.edit_manifest() as live_m:
                    mvd_reference.lock_reference(
                        p,
                        live_m,
                        cand,
                        state_id=kwargs.get("state"),
                        character_id=kwargs.get("character"),
                        layout="grid",
                    )
                sheet = p.path(ref.sheet) if ref.sheet else None
                panels = {k: p.path(v) for k, v in ref.panels.items()}
            return mvd_reference.SeedReferenceResult(
                reference=ref,
                sheet=sheet,
                panels=panels,
                candidates=[cand],
                mode="generate",
                layout="grid",
            )

        monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
        monkeypatch.setattr(service, "_build_reference_audit_judge", lambda *_a, **_kw: None)
        monkeypatch.setattr(service.mvd_api, "seed_reference_from_photos", _fake_seed)
        monkeypatch.setattr(
            service,
            "load_templates",
            lambda *_a, **_kw: {
                "still": WorkflowTemplate(
                    name="ref_still",
                    graph={"1": {}},
                    bindings=WorkflowBindings(
                        workflow="ref_still.json",
                        inputs={"reference_image": [Binding(node="1", field="image")]},
                    ),
                )
            },
        )

        # 1) lock=True with preserve_uploaded_angles=True preserves ReferenceSet.layout == "grid".
        res_gen = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "true",
                "preserve_uploaded_angles": "true",
            },
            files=[("files", ("front.png", _png_bytes((512, 512), (160, 120, 90)), "image/png"))],
        )
        assert res_gen.status_code == 200, res_gen.text
        locked_ref = proj.load_manifest().characters["lead"].references["base"]
        assert locked_ref.layout == "grid"
        assert locked_ref.sheet is not None
        assert mvd_reference.recorded_sheet_layout(proj.path(locked_ref.sheet)) == "grid"

        # 2) lock=False generates a 1536x1536 grid candidate with .layout.json that can be locked
        #    cleanly via POST /references/lock with layout=None!
        res_cand = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "stage",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((512, 512), (160, 120, 90)), "image/png"))],
        )
        assert res_cand.status_code == 200, res_cand.text
        res_lock_cand = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={
                "image_path": "assets/reference/lead_base_seed_candidate_01.png",
                "character": "lead",
                "state": "stage",
            },
        )
        assert res_lock_cand.status_code == 200, res_lock_cand.text
        assert proj.load_manifest().characters["lead"].references["stage"].layout == "grid"


def test_audit_and_seeded_candidate_lock_preserve_grid_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit reads .layout.json and seeded candidate lock writes layout + .layout.json."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = _create_planned_row_project(tc, "Audit And Seeded Lock Grid")
        proj = service.open_project(pid)
        manifest = proj.load_manifest()

        cand = _write_grid_sheet(proj.reference_dir / "lead_base_seed_candidate_01.png")
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": "grid"}), encoding="utf-8"
        )

        seen_layouts: list[str] = []

        def _fake_audit(sheet_path: Path, m: Manifest, **kwargs: Any) -> tuple[bool, Any]:
            del sheet_path, m
            seen_layouts.append(str(kwargs.get("layout")))
            from mvdirector.qc.vision import VisionVerdict

            return True, VisionVerdict(spec_match=0.95, artifact_free=0.95, character_match=0.95)

        monkeypatch.setattr(mvd_reference, "audit_reference_sheet", _fake_audit)
        best, passed, _ = service._audit_reference_candidates(
            proj,
            manifest,
            [cand],
            character_id="lead",
            state_id="base",
            judge=object(),
        )
        assert best == cand
        assert passed is True
        assert seen_layouts == ["grid"]

        sheet_path = service._lock_seeded_candidate_to_manifest(
            proj,
            cand,
            layout="grid",
            include_back=True,
            state="base",
            character="lead",
        )
        ref = proj.load_manifest().characters["lead"].references["base"]
        assert ref.layout == "grid"
        assert mvd_reference.recorded_sheet_layout(sheet_path) == "grid"
        assert list(ref.panels) == ["front", "profile", "back", "face"]


def test_layout_sidecar_edge_cases_retry_rollback_seed_ids_and_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify bounded sidecar copy, retry rollback cleanup, _seed IDs, and long names."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = _create_planned_row_project(tc, "Sidecar Edge Cases")
        proj = service.open_project(pid)

        # 1) _copy_reference_layout_sidecar rejects oversized & invalid UTF-8 sidecars safely.
        src_img = _write_grid_sheet(proj.reference_dir / "src_cand.png")
        dst_img = _write_grid_sheet(proj.reference_dir / "dst_sheet.png")
        src_sc = mvd_reference.sheet_metadata_sidecar_path(src_img)
        src_sc.write_bytes(b"\xff\xfe\xfd")
        assert service._copy_reference_layout_sidecar(proj, src_img, dst_img) is None
        src_sc.write_text('{"layout": "' + ("x" * 20_000) + '"}', encoding="utf-8")
        assert service._copy_reference_layout_sidecar(proj, src_img, dst_img) is None

        # 2) _collect_layout_sidecars handles ENAMETOOLONG filenames without crashing.
        assert service._collect_layout_sidecars([proj.reference_dir / ("a" * 300 + ".png")]) == []

        # 3) _audit_and_retry_reference_candidates unlinks Attempt 2's .layout.json on rollback
        #    when Attempt 1 had no .layout.json.
        cand = _write_row_sheet(proj.reference_dir / "lead_base_candidate_01.png")
        cand_sc = mvd_reference.sheet_metadata_sidecar_path(cand)
        assert not cand_sc.exists()

        scores = iter([(False, 0.55), (False, 0.25)])

        def _fake_audit_rollback(sheet_path: Path, m: Manifest, **kwargs: Any) -> tuple[bool, Any]:
            del sheet_path, m, kwargs
            from mvdirector.qc.vision import VisionVerdict

            passed_val, sc_val = next(scores)
            return passed_val, VisionVerdict(spec_match=sc_val, artifact_free=sc_val)

        def _retry_overwrites_with_layout() -> list[Path]:
            _write_grid_sheet(cand)
            cand_sc.write_text(json.dumps({"layout": "grid"}), encoding="utf-8")
            return [cand]

        monkeypatch.setattr(mvd_reference, "audit_reference_sheet", _fake_audit_rollback)
        best, passed, _ = service._audit_and_retry_reference_candidates(
            proj,
            proj.load_manifest(),
            [cand],
            character_id="lead",
            state_id="base",
            judge=object(),
            retry_fn=_retry_overwrites_with_layout,
        )
        assert best == cand
        assert passed is False
        assert not cand_sc.exists()

        # 4) _infer_reference_target preserves IDs legitimately ending in `_seed` while still
        #    resolving `<prefix>_seed_candidate_01.png`.
        seed_char = Character(
            name="Seed Performer",
            appearance="Performer with dark jacket.",
            wardrobe=[
                WardrobeState(id="base", description="Jacket."),
                WardrobeState(id="flower_seed", description="Coat."),
            ],
        )
        m_seed = Manifest(
            title="Seed Names",
            duration=12.0,
            fps=24,
            character=seed_char,
            characters={"apple_seed": seed_char},
            visual_bible=VisualBible(style="35mm live-action"),
        )
        assert service._infer_reference_target(
            m_seed, "assets/reference/apple_seed_flower_seed_candidate_01.png", None, None
        ) == ("apple_seed", "flower_seed")
        assert service._infer_reference_target(
            m_seed, "assets/reference/apple_seed_flower_seed_seed_candidate_01.png", None, None
        ) == ("apple_seed", "flower_seed")
        assert service._infer_reference_target(
            m_seed, "assets/reference/apple_seed_base_seed_candidate_01.png", None, None
        ) == ("apple_seed", "base")
