# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-136: mvdirector realism check, pre-plan style propagation, and warnings."""

from __future__ import annotations

import io
import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible, WardrobeState
from mvdirector.planning import prompts as mvd_prompts
from PIL import Image

from songfilm_api import service
from songfilm_api.main import app


def _png_bytes(
    size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (180, 120, 90)
) -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", size, color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _write_grid_png(
    path: Path, size: tuple[int, int] = (1024, 1024), color: tuple[int, int, int] = (90, 130, 180)
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.new("RGB", size, color) as img:
        img.save(path, format="PNG")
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


def _assert_plain_creator_warnings(warnings: list[str]) -> None:
    assert warnings, "Expected at least one advisory turnaround warning."
    for w in warnings:
        lower = w.lower()
        assert "preserve_uploaded_angles" not in lower
        assert "=true" not in lower
        assert "=false" not in lower


def test_duplicate_realism_regex_retired_and_warnings_are_creator_friendly() -> None:
    """songfilm retires its duplicate realism regexes and emits plain creator-facing warnings."""
    assert not hasattr(service, "_is_non_photorealistic_style")
    assert not hasattr(service, "_NON_PHOTOREALISTIC_STYLE_RE")
    assert not hasattr(service, "_NEGATED_STYLE_RE")

    # Auto on stylized project -> restyles all 4 angles with plain English warning.
    preserve, warnings = service._resolve_preserve_uploaded_angles(
        requested=None,
        clean_state=None,
        clean_wardrobe=None,
        style_texts=["hand-painted watercolor fable"],
    )
    assert preserve is False
    _assert_plain_creator_warnings(warnings)
    assert "stylized" in warnings[0].lower()

    # Auto on non-base wardrobe override -> restyles all 4 angles with plain English warning.
    preserve_wb, warnings_wb = service._resolve_preserve_uploaded_angles(
        requested=None,
        clean_state="concert_coat",
        clean_wardrobe="metallic stage coat",
        style_texts=["35mm documentary live action"],
    )
    assert preserve_wb is False
    _assert_plain_creator_warnings(warnings_wb)
    assert "wardrobe" in warnings_wb[0].lower()

    # Explicit keep override on stylized project -> preserves + plain English warning.
    preserve_keep, warnings_keep = service._resolve_preserve_uploaded_angles(
        requested=True,
        clean_state=None,
        clean_wardrobe=None,
        style_texts=["stylized 3D render musical"],
        is_realistic_style=False,
    )
    assert preserve_keep is True
    _assert_plain_creator_warnings(warnings_keep)

    # Typed is_realistic_style=True overrides stylized words cleanly -> preserves with 0 warnings.
    preserve_real, warnings_real = service._resolve_preserve_uploaded_angles(
        requested=None,
        clean_state=None,
        clean_wardrobe=None,
        style_texts=["anime watercolor"],
        is_realistic_style=True,
    )
    assert preserve_real is True
    assert warnings_real == []


def test_preplan_temp_manifest_propagates_style_and_realism_from_guidance_and_style_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty music_style propagates director_guidance/style.md without live-action fallback."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))

    class _FakeProvider:
        def lease(self, _proj: Any) -> Any:
            return nullcontext(object())

    captured_manifests: list[Manifest] = []

    def _fake_seed(
        project: Any, manifest: Manifest, photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        del photos
        captured_manifests.append(manifest)
        cand = _write_grid_png(
            project.reference_dir / f"lead_seed_{len(captured_manifests)}.png",
            size=(1024, 1024),
        )
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": kwargs.get("layout") or "grid"}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=kwargs.get("layout") or "grid",
        )

    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

    with TestClient(app) as tc:
        # Case A: music_style is empty; stylized look lives ONLY in director_guidance.
        pid_guidance = tc.post(
            "/api/projects",
            json={
                "title": "Stylized Guidance Project",
                "music_style": "",
                "director_guidance": (
                    "Stylized 3D render animated fantasy with expressive cel highlights"
                ),
            },
        ).json()["id"]
        detail_before = tc.get(f"/api/projects/{pid_guidance}").json()
        assert detail_before["turnaround_auto_preserve_uploaded_angles"] is False

        res_a = tc.post(
            f"/api/projects/{pid_guidance}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid"},
            files=[("files", ("front.png", _png_bytes((256, 256), (220, 40, 40)), "image/png"))],
        )
        assert res_a.status_code == 200, res_a.text
        body_a = res_a.json()
        assert body_a["turnaround_auto_preserve_uploaded_angles"] is False
        pre_a = body_a["preplan_turnarounds"]["lead:base"]
        assert all(src == "ai_generated" for src in pre_a["panel_sources"].values())
        _assert_plain_creator_warnings(pre_a["warnings"])
        assert body_a["reference_turnaround_warnings"][pre_a["sheet"]] == pre_a["warnings"]

        manifest_a = captured_manifests[-1]
        assert manifest_a.visual_bible.is_realistic_style is False
        assert "cinematic live action" not in manifest_a.visual_bible.style.lower()
        assert "3d render" in manifest_a.visual_bible.style.lower()
        # Verify mvdirector v2.19.0's seed_sheet_prompt honors Style: & skips Natural skin texture.
        prompt_a = mvd_prompts.seed_sheet_prompt(manifest_a, "grid", character_id="lead")
        assert "Style:" in prompt_a
        assert "cinematic live action" not in prompt_a.lower()
        assert "Natural skin texture." not in prompt_a

        # Case B: music_style AND director_guidance are empty; stylized look lives ONLY in style.md.
        pid_md = tc.post(
            "/api/projects",
            json={"title": "Style MD Only Project", "music_style": "", "director_guidance": ""},
        ).json()["id"]
        proj_md = service.open_project(pid_md)
        style_md = proj_md.root / "inputs" / "style.md"
        style_md.parent.mkdir(parents=True, exist_ok=True)
        style_md.write_text(
            "# Visual Style\n"
            "Hand-painted watercolor botanical illustration with warm ink outlines\n",
            encoding="utf-8",
        )
        assert (
            tc.get(f"/api/projects/{pid_md}").json()["turnaround_auto_preserve_uploaded_angles"]
            is False
        )

        res_b = tc.post(
            f"/api/projects/{pid_md}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid"},
            files=[("files", ("front.png", _png_bytes((256, 256), (40, 200, 80)), "image/png"))],
        )
        assert res_b.status_code == 200, res_b.text
        manifest_b = captured_manifests[-1]
        assert manifest_b.visual_bible.is_realistic_style is False
        assert "watercolor" in manifest_b.visual_bible.style.lower()
        assert "cinematic live action" not in manifest_b.visual_bible.style.lower()
        prompt_b = mvd_prompts.seed_sheet_prompt(manifest_b, "grid", character_id="lead")
        assert "Natural skin texture." not in prompt_b

        # Case C: Realistic live-action project -> Auto preserves verbatim with 0 warnings.
        pid_real = tc.post(
            "/api/projects",
            json={
                "title": "Realistic Concert Project",
                "music_style": "35mm live-action acoustic concert film",
                "director_guidance": "Handheld documentary lens, natural daylight",
            },
        ).json()["id"]
        assert (
            tc.get(f"/api/projects/{pid_real}").json()["turnaround_auto_preserve_uploaded_angles"]
            is True
        )
        res_c = tc.post(
            f"/api/projects/{pid_real}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid"},
            files=[("files", ("front.png", _png_bytes((256, 256), (240, 50, 50)), "image/png"))],
        )
        assert res_c.status_code == 200, res_c.text
        pre_c = res_c.json()["preplan_turnarounds"]["lead:base"]
        assert pre_c["panel_sources"]["front"] == "original"
        assert pre_c["warnings"] == []
        manifest_c = captured_manifests[-1]
        assert manifest_c.visual_bible.is_realistic_style is True
        assert "Natural skin texture." in mvd_prompts.seed_sheet_prompt(
            manifest_c, "grid", character_id="lead"
        )


def test_postplan_warnings_propagate_and_project_detail_exposes_auto_preserve_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-plan synthesis propagates warnings (lock=True/False) and Auto preserve flag."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))

    class _FakeProvider:
        def lease(self, _proj: Any) -> Any:
            return nullcontext(object())

    def _seed_project_manifest(
        project_id: str, *, style: str, is_realistic_style: bool | None
    ) -> None:
        proj = service.open_project(project_id)
        lead = Character(
            name="Lead Artist",
            appearance="Performer with dark jacket.",
            wardrobe=[
                WardrobeState(id="base", description="Structured dark jacket."),
                WardrobeState(id="encore", description="Silver sequined stage coat."),
            ],
        )
        proj.save_manifest(
            Manifest(
                title="Postplan Signal Track",
                duration=16.0,
                fps=24,
                character=lead,
                characters={"lead": lead},
                visual_bible=VisualBible(style=style, is_realistic_style=is_realistic_style),
            )
        )

    def _make_fake_seed(pid: str) -> Any:
        def _fake_seed(
            project_dir: Any, photos: Any, **kwargs: Any
        ) -> mvd_reference.SeedReferenceResult:
            del photos
            p = (
                service.open_project(pid)
                if not hasattr(project_dir, "reference_dir")
                else project_dir
            )
            st = kwargs.get("state") or "base"
            cand = _write_grid_png(
                p.reference_dir / f"lead_{st}_seed_candidate_01.png", size=(1024, 1024)
            )
            mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
                json.dumps({"layout": "grid"}), encoding="utf-8"
            )
            ref = None
            sheet = None
            panels: dict[str, Path] = {}
            if kwargs.get("lock"):
                with p.edit_manifest() as live_m:
                    ref = mvd_reference.lock_reference(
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

        return _fake_seed

    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )

    with TestClient(app) as tc:
        # 1) Stylized post-plan manifest (typed is_realistic_style=False even with prose).
        pid_stylized = tc.post("/api/projects", json={"title": "Stylized Postplan"}).json()["id"]
        _seed_project_manifest(
            pid_stylized,
            style="Expressive painted cinema with sculptural lighting",
            is_realistic_style=False,
        )
        monkeypatch.setattr(
            service.mvd_api, "seed_reference_from_photos", _make_fake_seed(pid_stylized)
        )

        # ProjectDetail immediately exposes Auto preservation signal = False (typed-first).
        assert (
            tc.get(f"/api/projects/{pid_stylized}").json()[
                "turnaround_auto_preserve_uploaded_angles"
            ]
            is False
        )

        # Post-plan upload-multi with lock=True and omitted preserve_uploaded_angles -> Auto
        # restyles all 4 angles and surfaces plain creator-facing warning on ProjectDetail!
        res_locked = tc.post(
            f"/api/projects/{pid_stylized}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "true",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), (230, 60, 60)), "image/png"))],
        )
        assert res_locked.status_code == 200, res_locked.text
        proj_s = service.open_project(pid_stylized)
        base_sheet = proj_s.load_manifest().characters["lead"].references["base"].sheet
        assert base_sheet is not None
        body_locked = res_locked.json()
        assert all(
            src == "ai_generated"
            for src in body_locked["reference_panel_sources"][base_sheet].values()
        )
        _assert_plain_creator_warnings(body_locked["reference_turnaround_warnings"][base_sheet])

        # Reloading GET /api/projects/{pid} still returns the persisted warning cleanly.
        reloaded = tc.get(f"/api/projects/{pid_stylized}").json()
        assert (
            reloaded["reference_turnaround_warnings"][base_sheet]
            == (body_locked["reference_turnaround_warnings"][base_sheet])
        )

        # 2) Post-plan upload-multi with lock=False persists warning on candidate, and
        #    subsequently locking that candidate carries the warning onto the locked sheet!
        res_cand = tc.post(
            f"/api/projects/{pid_stylized}/references/upload-multi",
            data={
                "character": "lead",
                "state": "encore",
                "mode": "generate",
                "layout": "grid",
                "include_back": "false",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), (230, 60, 60)), "image/png"))],
        )
        assert res_cand.status_code == 200, res_cand.text
        cand_rel = "assets/reference/lead_encore_seed_candidate_01.png"
        _assert_plain_creator_warnings(res_cand.json()["reference_turnaround_warnings"][cand_rel])

        res_lock_cand = tc.post(
            f"/api/projects/{pid_stylized}/references/lock",
            json={"image_path": cand_rel, "character": "lead", "state": "encore"},
        )
        assert res_lock_cand.status_code == 200, res_lock_cand.text
        encore_sheet = proj_s.load_manifest().characters["lead"].references["encore"].sheet
        assert encore_sheet is not None
        _assert_plain_creator_warnings(
            res_lock_cand.json()["reference_turnaround_warnings"][encore_sheet]
        )

        # 3) Typed is_realistic_style=True overrides stylized words in manifest prose.
        pid_typed_real = tc.post(
            "/api/projects", json={"title": "Typed Realistic Override"}
        ).json()["id"]
        _seed_project_manifest(
            pid_typed_real,
            style="Live-action cosplay inspired by anime motifs",
            is_realistic_style=True,
        )
        assert (
            tc.get(f"/api/projects/{pid_typed_real}").json()[
                "turnaround_auto_preserve_uploaded_angles"
            ]
            is True
        )
