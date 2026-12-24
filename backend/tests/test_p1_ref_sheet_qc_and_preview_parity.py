# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for PR-W2.3a: 4-tier preview parity and reference-sheet Vision QC gate."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import (
    AssetState,
    AudioSlice,
    Character,
    Framing,
    Manifest,
    PropDesign,
    ReferenceSet,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
)
from mvdirector.qc.vision import VisionVerdict
from PIL import Image

from songfilm_api import service
from songfilm_api.main import app


def _write_png(
    path: Path, size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (80, 120, 160)
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


def _make_aliased_10slot_template() -> WorkflowTemplate:
    return WorkflowTemplate(
        name="aliased_10slot",
        graph={str(n): {} for n in (470, 471, 473, 474, 475, 476, 477, 478, 479, 480)},
        bindings=WorkflowBindings(
            workflow="aliased_10slot.json",
            inputs={
                "reference_image": [Binding(node="470", field="image")],
                "reference_image_2": [Binding(node="471", field="image")],
                "reference_image_3": [Binding(node="476", field="image")],
                "reference_image_4": [Binding(node="477", field="image")],
                "reference_image_5": [Binding(node="478", field="image")],
                "reference_image_6": [Binding(node="479", field="image")],
                "reference_image_7": [Binding(node="480", field="image")],
                "reference_face": [Binding(node="480", field="image")],
                "reference_image_2_face": [Binding(node="479", field="image")],
                "reference_image_3_face": [Binding(node="478", field="image")],
                "set_image": [Binding(node="473", field="image")],
                "prop_image": [Binding(node="474", field="image")],
                "prop_image_2": [Binding(node="475", field="image")],
            },
        ),
    )


def test_preview_bound_reference_pairs_4tier_order_and_asymmetric_face_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preview enforces 4-tier priority (bodies -> set -> props -> faces) matching ShotRunner."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "4-Tier Preview"}).json()["id"]
    proj = service.open_project(pid)

    chars: dict[str, Character] = {}
    for idx in range(1, 6):
        cid = f"c{idx}"
        front = _write_png(proj.reference_dir / f"{cid}_front.png")
        face = _write_png(proj.reference_dir / f"{cid}_face.png")
        sheet = _write_png(proj.reference_dir / f"{cid}_sheet.png")
        chars[cid] = Character(
            name=f"Singer{idx}",
            appearance=f"Distinct outfit {idx}",
            references={
                "base": ReferenceSet(
                    sheet=proj.rel(sheet),
                    panels={"front": proj.rel(front), "face": proj.rel(face)},
                )
            },
        )
    plate = _write_png(proj.plates_dir / "studio.png")
    prop1 = _write_png(proj.props_dir / "mic.png")

    shot = Shot(
        id="s001",
        index=0,
        start=0.0,
        end=3.0,
        type=ShotType.LIPSYNC,
        framing=Framing.MEDIUM,
        section="Chorus",
        setting="Studio",
        character="c1",
        characters=["c1", "c2", "c3", "c4", "c5"],
        props=["mic"],
        still_prompt="All five singers in Studio holding mic.",
        motion_prompt="All five sing.",
        audio_slice=AudioSlice(path="a.wav", start=0.0, end=3.0, head_handle=0.0),
        num_frames=73,
        still=AssetState(),
        video=AssetState(),
    )
    manifest = Manifest(
        title="4-Tier Preview",
        duration=3.0,
        fps=24,
        character=chars["c1"],
        characters=chars,
        shots=[shot],
        visual_bible=VisualBible(
            style="cinematic",
            settings=[SetDesign(name="Studio", plate=proj.rel(plate))],
            props=[
                PropDesign(id="mic", name="mic", description="vintage mic", plate=proj.rel(prop1))
            ],
        ),
    )

    tpl = _make_aliased_10slot_template()
    pairs = service._preview_bound_reference_pairs(proj, manifest, shot, tpl, plate_attached=True)
    params = [p for p, _ in pairs]
    # 5 bodies (470,471,476,477,478) + set (473) + Char 1 face (480) + Char 2 face (479);
    # Char 3 face (478) dropped because Char 5 body already claimed node 478!
    assert "reference_image_5" in params
    assert "set_image" in params
    assert "reference_face" in params
    assert "reference_image_2_face" in params
    assert "reference_image_3_face" not in params

    # Asymmetric face parity: skip reference_face on 2+ char shots without reference_image_2_face.
    tpl_no_face2 = WorkflowTemplate(
        name="no_face2",
        graph={"1": {}, "2": {}, "3": {}},
        bindings=WorkflowBindings(
            workflow="no_face2.json",
            inputs={
                "reference_image": [Binding(node="1", field="image")],
                "reference_image_2": [Binding(node="2", field="image")],
                "reference_face": [Binding(node="3", field="image")],
            },
        ),
    )
    duo_shot = shot.model_copy(update={"characters": ["c1", "c2"], "props": []})
    duo_pairs = service._preview_bound_reference_pairs(
        proj, manifest, duo_shot, tpl_no_face2, plate_attached=False
    )
    assert [p for p, _ in duo_pairs] == ["reference_image", "reference_image_2"]


def test_ref_sheet_vision_qc_retry_restore_sidecar_cleanup_and_ensure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vision QC audits best-of-2 in _ensure_reference_if_needed, preserves Attempt 1 on worse
    in-place retry overwrite, clears stale sidecars on unaudited lock, and rejects symlinks."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Ref Sheet QC"}).json()["id"]
    proj = service.open_project(pid)

    lead = Character(name="Aria", appearance="Curly auburn hair")
    shot = Shot(
        id="s001",
        index=0,
        start=0.0,
        end=3.0,
        type=ShotType.LIPSYNC,
        framing=Framing.CLOSE_UP,
        section="Chorus",
        setting="Studio",
        character="lead",
        characters=["lead"],
        still_prompt="Close-up of Aria singing.",
        motion_prompt="Aria sings.",
        audio_slice=AudioSlice(path="a.wav", start=0.0, end=3.0, head_handle=0.0),
        num_frames=73,
        still=AssetState(),
        video=AssetState(),
    )
    manifest = Manifest(
        title="Ref Sheet QC",
        duration=3.0,
        fps=24,
        character=lead,
        characters={"lead": lead},
        shots=[shot],
        visual_bible=VisualBible(style="cinematic"),
    )
    proj.save_manifest(manifest)

    # 1. C1: Worse in-place retry overwrite restores Attempt 1's PNG and .qc.json sidecar
    cand_path = _write_png(
        proj.reference_dir / "lead_seed_candidate_01.png", (512, 512), (11, 22, 33)
    )
    attempt1_bytes = cand_path.read_bytes()
    calls = {"n": 0}

    def _audit_worse(_p: Path, _m: Any, **kwargs: Any) -> tuple[bool, VisionVerdict]:
        del kwargs
        calls["n"] += 1
        if calls["n"] == 1:
            return False, VisionVerdict(spec_match=0.68, artifact_free=0.68, character_match=0.68)
        return False, VisionVerdict(spec_match=0.25, artifact_free=0.25, character_match=0.25)

    def _retry_overwrite() -> list[Path]:
        _write_png(cand_path, (512, 512), (220, 10, 10))
        return [cand_path]

    monkeypatch.setattr(mvd_reference, "audit_reference_sheet", _audit_worse)
    best, passed, verdict = service._audit_and_retry_reference_candidates(
        proj,
        manifest,
        [cand_path],
        character_id="lead",
        judge=object(),
        retry_fn=_retry_overwrite,
    )
    assert best == cand_path and passed is False
    assert verdict is not None and abs(verdict.spec_match - 0.68) < 1e-6
    assert cand_path.read_bytes() == attempt1_bytes
    qc_out = service._read_turnaround_qc_sidecar(proj, proj.rel(cand_path))
    assert qc_out is not None and abs(qc_out.score - 0.68) < 1e-3

    # 2. H1: Unaudited candidate copy clears stale .qc.json on destination sheet
    audited_sheet = _write_png(proj.reference_dir / "lead_sheet.png")
    service._write_reference_sheet_qc_sidecar(
        proj,
        audited_sheet,
        passed=True,
        verdict=VisionVerdict(spec_match=0.95, artifact_free=0.95, character_match=0.95),
    )
    unaudited = _write_png(proj.reference_dir / "lead_unaudited.png")
    assert audited_sheet.with_name(f"{audited_sheet.name}.qc.json").is_file()
    assert service._copy_reference_qc_sidecar(proj, unaudited, audited_sheet) is None
    assert not audited_sheet.with_name(f"{audited_sheet.name}.qc.json").is_file()

    # 3. _ensure_reference_if_needed upgrades to count=2 when Vision QC active & locks winner
    c1 = _write_png(proj.reference_dir / "lead_candidate_1.png", (512, 512))
    c2 = _write_png(proj.reference_dir / "lead_candidate_2.png", (512, 512))
    captured_count: list[int] = []
    locked_paths: list[Path] = []

    def _fake_gen(_proj: Any, *, count: int = 1, **kwargs: Any) -> list[Path]:
        del kwargs
        captured_count.append(count)
        return [c1, c2][:count]

    def _fake_audit(sheet_path: Path, _m: Any, **kwargs: Any) -> tuple[bool, VisionVerdict]:
        del kwargs
        if sheet_path == c1:
            return False, VisionVerdict(spec_match=0.65, artifact_free=0.65, character_match=0.45)
        return True, VisionVerdict(spec_match=0.95, artifact_free=0.92, character_match=0.94)

    monkeypatch.setattr(
        service, "load_templates", lambda _p, _n: {"still": _make_aliased_10slot_template()}
    )
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: object())
    monkeypatch.setattr(service.mvd_api, "generate_reference_candidates", _fake_gen)
    monkeypatch.setattr(mvd_reference, "audit_reference_sheet", _fake_audit)
    monkeypatch.setattr(
        service.mvd_api, "lock_reference", lambda _p, img, **kw: locked_paths.append(img)
    )
    service._ensure_reference_if_needed(proj, provider=None, skip_preflight=True)
    assert captured_count == [2]
    assert locked_paths == [c2]
    assert c2.with_name(f"{c2.name}.qc.json").is_file()

    # 4. H4: Symlink segment rejected before mkdir/write
    outside = tmp_path / "escape"
    outside.mkdir()
    (proj.reference_dir / "escape_link").symlink_to(outside)
    with pytest.raises(service.HTTPException) as exc_info:
        service._require_contained_ref_dir(proj, "escape_link", "sub", create=True)
    assert exc_info.value.status_code == 403
    assert not (outside / "sub").exists()
