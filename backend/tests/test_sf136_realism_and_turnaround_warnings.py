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
from mvdirector.errors import LLMError
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible, WardrobeState
from mvdirector.planning import prompts as mvd_prompts
from mvdirector.qc.vision import VisionJudge, VisionVerdict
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
        # No-LLM demo fallback leaves VisualBible.is_realistic_style as None (never stamps a
        # heuristic guess as a typed boolean); mvdirector infers stylized from Style:.
        assert manifest_a.visual_bible.is_realistic_style is None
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
        assert manifest_b.visual_bible.is_realistic_style is None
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
        assert manifest_c.visual_bible.is_realistic_style is None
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


class _MockRealismLLM:
    """Generic model-agnostic mock LLM for structured visual style realism verdicts."""

    def __init__(self, decide: Any, *, raise_error: Exception | None = None) -> None:
        self._decide = decide
        self._raise_error = raise_error
        self.calls: list[str] = []

    def complete_json(
        self,
        *,
        system: str,
        content: list[dict[str, Any]],
        schema: type[Any],
        **_: Any,
    ) -> Any:
        text = "\n".join(str(block.get("text", "")) for block in content if isinstance(block, dict))
        self.calls.append(text)
        if self._raise_error is not None:
            raise self._raise_error
        return schema(is_realistic_style=bool(self._decide(text)))

    def close(self) -> None:
        return None


class _MockTurnaroundJudgeLLM:
    """Generic mock vision LLM that captures turnaround QC prompts sent by VisionJudge."""

    def __init__(self) -> None:
        self.spec_texts: list[str] = []

    def complete_json(
        self,
        *,
        system: str,
        content: list[dict[str, Any]],
        schema: type[Any],
        **_: Any,
    ) -> Any:
        combined = "\n".join(
            str(block.get("text", "")) for block in content if isinstance(block, dict)
        )
        self.spec_texts.append(combined)
        return VisionVerdict(
            spec_match=0.95,
            artifact_free=0.95,
            character_match=0.95,
            issues=[],
            fix="",
        )


def test_llm_classified_stylized_mediums_cg_cgi_painterly_and_fingerprint_caching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SF-136: LLM-backed typed realism classifies CG/CGI/painterly & negated live-action."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))

    class _FakeProvider:
        def lease(self, _proj: Any) -> Any:
            return nullcontext(object())

    monkeypatch.setattr(
        service, "load_templates", lambda _p, _k: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    def _classify_prompt(text: str) -> bool:
        low = text.lower()
        if "live action" in low:
            return True
        return not any(tok in low for tok in ("cg", "cgi", "painterly", "oil-on-canvas"))

    mock_llm = _MockRealismLLM(_classify_prompt)
    monkeypatch.setattr(service.mvd_llm_factory, "build_llm", lambda *_a, **_kw: mock_llm)

    captured_manifests: list[Manifest] = []
    captured_prompts: list[str] = []
    judge_llm = _MockTurnaroundJudgeLLM()

    def _fake_seed(
        project: Any,
        manifest: Manifest,
        photos: Any,
        **kwargs: Any,
    ) -> mvd_reference.SeedReferenceResult:
        captured_manifests.append(manifest)
        layout = kwargs.get("layout") or "grid"
        char = next(iter(manifest.characters.values()))
        prompt = mvd_prompts.seed_sheet_prompt(manifest, layout, character_id="lead")
        captured_prompts.append(prompt)
        cand = _write_grid_png(
            project.reference_dir / f"preplan_llm_cand_{len(captured_manifests)}.png",
            size=(1024, 1024),
            color=(110, 140, 175),
        )
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        VisionJudge(judge_llm).judge_reference_sheet(
            cand,
            char,
            manifest,
            layout=layout,
            source_photos=list(photos),
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

    stylized_cases = [
        (
            "CG Director Guidance",
            {"music_style": "", "director_guidance": "Stylized 3D CG animation with warm lighting"},
            None,
            "Stylized 3D CG animation",
        ),
        (
            "CGI Music Style",
            {"music_style": "CGI feature animation, synth pop", "director_guidance": ""},
            None,
            "CGI feature animation",
        ),
        (
            "Painterly Style Doc Only",
            {"music_style": "", "director_guidance": ""},
            "# Visual Style\nPainterly oil-on-canvas illustration with bold brushwork\n",
            "Painterly oil-on-canvas illustration",
        ),
    ]

    with TestClient(app) as tc:
        for title, create_kwargs, style_doc, expected_phrase in stylized_cases:
            calls_before = len(mock_llm.calls)
            resp = tc.post(
                "/api/projects",
                json={"title": title, "demo_mode": False, **create_kwargs},
            )
            assert resp.status_code == 201, resp.text
            pid = resp.json()["id"]
            if style_doc is not None:
                # Write custom inputs/style.md directly (no music_style/director_guidance set).
                proj = service.open_project(pid)
                proj.write_text("inputs/style.md", style_doc)
                assert len(mock_llm.calls) == calls_before
            else:
                assert len(mock_llm.calls) == calls_before + 1
                assert resp.json()["turnaround_auto_preserve_uploaded_angles"] is False

            # Read-only GET must NEVER trigger outbound LLM calls!
            calls_before_get = len(mock_llm.calls)
            tc.get(f"/api/projects/{pid}")
            tc.get(f"/api/projects/{pid}")
            assert len(mock_llm.calls) == calls_before_get

            synth = tc.post(
                f"/api/projects/{pid}/references/synthesize-turnaround",
                data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
                files=[
                    ("files", ("front.png", _png_bytes((256, 256), (220, 70, 50)), "image/png"))
                ],
            )
            assert synth.status_code == 200, synth.text
            # Projects classified at create_project hit the SHA-256 fingerprint cache (0 extra
            # LLM calls); the style.md-only project classifies once on synthesis.
            expected_calls = calls_before + 1
            assert len(mock_llm.calls) == expected_calls

            manifest_used = captured_manifests[-1]
            prompt_used = captured_prompts[-1]
            qc_spec_used = judge_llm.spec_texts[-1]
            assert manifest_used.visual_bible.is_realistic_style is False
            assert expected_phrase in manifest_used.visual_bible.style
            assert f"Style: {manifest_used.visual_bible.style}" in prompt_used
            assert "Natural skin texture." not in prompt_used
            assert "cinematic live action" not in prompt_used.lower()
            assert "Style mode: stylized" in qc_spec_used
            assert "target Look is stylized" in qc_spec_used

            detail = synth.json()
            assert detail["turnaround_auto_preserve_uploaded_angles"] is False
            entry = detail["preplan_turnarounds"]["lead:base"]
            assert all(src == "ai_generated" for src in entry["panel_sources"].values())
            _assert_plain_creator_warnings(entry["warnings"])

        # Negated live-action update invalidates fingerprint cache, classifies once -> True,
        # and saving identical text hits the cache with 0 extra LLM calls!
        pid_cache = tc.post(
            "/api/projects",
            json={
                "title": "Fingerprint Cache Invalidation",
                "demo_mode": False,
                "director_guidance": "Stylized 3D CG animation",
            },
        ).json()["id"]
        assert (
            tc.get(f"/api/projects/{pid_cache}").json()["turnaround_auto_preserve_uploaded_angles"]
            is False
        )
        calls_after_create = len(mock_llm.calls)

        patch_live = tc.patch(
            f"/api/projects/{pid_cache}/inputs",
            json={"director_guidance": "35mm live action, no anime or cartoon elements"},
        )
        assert patch_live.status_code == 200, patch_live.text
        assert patch_live.json()["turnaround_auto_preserve_uploaded_angles"] is True
        assert len(mock_llm.calls) == calls_after_create + 1

        # Re-saving identical text hits the fingerprint cache (0 extra LLM calls).
        patch_same = tc.patch(
            f"/api/projects/{pid_cache}/inputs",
            json={"director_guidance": "35mm live action, no anime or cartoon elements"},
        )
        assert patch_same.status_code == 200
        assert patch_same.json()["turnaround_auto_preserve_uploaded_angles"] is True
        assert len(mock_llm.calls) == calls_after_create + 1

        # Explicit is_realistic_style=False on CreateProjectRequest bypasses LLM (0 calls).
        calls_before_explicit = len(mock_llm.calls)
        res_explicit = tc.post(
            "/api/projects",
            json={
                "title": "Explicit Stylized Flag",
                "demo_mode": False,
                "music_style": "acoustic folk",
                "is_realistic_style": False,
            },
        )
        assert res_explicit.status_code == 201
        assert len(mock_llm.calls) == calls_before_explicit
        assert res_explicit.json()["turnaround_auto_preserve_uploaded_angles"] is False

        # Clearing explicit override (is_realistic_style=None) re-evaluates via LLM cleanly.
        pid_exp = res_explicit.json()["id"]
        res_cleared = tc.patch(
            f"/api/projects/{pid_exp}/inputs",
            json={"is_realistic_style": None},
        )
        assert res_cleared.status_code == 200
        assert len(mock_llm.calls) == calls_before_explicit + 1
        assert res_cleared.json()["turnaround_auto_preserve_uploaded_angles"] is True

        # Demo mode skips outbound LLM calls cleanly and falls back to mvdirector's compact check.
        calls_before_demo = len(mock_llm.calls)
        res_demo = tc.post(
            "/api/projects",
            json={
                "title": "Demo Mode Skips LLM",
                "demo_mode": True,
                "music_style": "anime rock ballad",
            },
        )
        assert res_demo.status_code == 201
        assert len(mock_llm.calls) == calls_before_demo
        assert res_demo.json()["turnaround_auto_preserve_uploaded_angles"] is False

        # Fail-open on LLMError: does not crash, falls back cleanly to mvdirector's compact check.
        failing_llm = _MockRealismLLM(_classify_prompt, raise_error=LLMError("provider timeout"))
        monkeypatch.setattr(service.mvd_llm_factory, "build_llm", lambda *_a, **_kw: failing_llm)
        res_failopen = tc.post(
            "/api/projects",
            json={
                "title": "Fail Open Anime Fallback",
                "demo_mode": False,
                "music_style": "cel-shaded anime synthwave",
            },
        )
        assert res_failopen.status_code == 201
        assert res_failopen.json()["turnaround_auto_preserve_uploaded_angles"] is False


def test_legacy_manifest_all_candidate_warnings_and_preplan_sidecar_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SF-136: Legacy manifest backfill, all-candidate warning sidecars, and pre-plan fallback."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))

    class _FakeProvider:
        def lease(self, _proj: Any) -> Any:
            return nullcontext(object())

    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    mock_llm = _MockRealismLLM(lambda text: "painterly" not in text.lower())
    monkeypatch.setattr(service.mvd_llm_factory, "build_llm", lambda *_a, **_kw: mock_llm)

    def _seed_two_candidates(
        project: Any,
        _photos: Any,
        *,
        character: str | None = None,
        state: str | None = None,
        layout: str = "grid",
        **_: Any,
    ) -> mvd_reference.SeedReferenceResult:
        c_tag = character or "lead"
        s_tag = state or "base"
        c1 = _write_grid_png(
            project.reference_dir / f"{c_tag}_{s_tag}_seed_candidate_01.png",
            size=(1024, 1024),
            color=(80, 110, 150),
        )
        c2 = _write_grid_png(
            project.reference_dir / f"{c_tag}_{s_tag}_seed_candidate_02.png",
            size=(1024, 1024),
            color=(150, 110, 80),
        )
        for cand in (c1, c2):
            mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
                json.dumps({"layout": layout}), encoding="utf-8"
            )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[c1, c2],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(service.mvd_api, "seed_reference_from_photos", _seed_two_candidates)

    with TestClient(app) as tc:
        # 1) Legacy manifest (is_realistic_style=None) with painterly style: LLM classifies False,
        #    backfills manifest, and lock=False writes warning sidecars for ALL candidates!
        pid = tc.post(
            "/api/projects", json={"title": "Legacy Painterly", "demo_mode": False}
        ).json()["id"]
        proj = service.open_project(pid)
        manifest = Manifest(
            title="Legacy Painterly",
            duration=30.0,
            fps=24,
            characters={
                "lead": Character(
                    name="Lead",
                    appearance="Lead performer",
                    wardrobe=[WardrobeState(id="base", description="tailored coat")],
                )
            },
            visual_bible=VisualBible(
                style="Painterly oil-on-canvas illustration",
                is_realistic_style=None,
            ),
        )
        proj.save_manifest(manifest)

        res = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "count": "2",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), (220, 60, 60)), "image/png"))],
        )
        assert res.status_code == 200, res.text
        # Legacy manifest backfilled to typed False on disk.
        assert proj.load_manifest().visual_bible.is_realistic_style is False

        cand1_rel = "assets/reference/lead_base_seed_candidate_01.png"
        cand2_rel = "assets/reference/lead_base_seed_candidate_02.png"
        warnings_map = res.json()["reference_turnaround_warnings"]
        _assert_plain_creator_warnings(warnings_map[cand1_rel])
        _assert_plain_creator_warnings(warnings_map[cand2_rel])

        # Selecting & locking the SECOND candidate preserves its warnings on the locked sheet!
        res_lock = tc.post(
            f"/api/projects/{pid}/references/lock",
            json={"image_path": cand2_rel, "character": "lead", "state": "base"},
        )
        assert res_lock.status_code == 200, res_lock.text
        locked_sheet = proj.load_manifest().characters["lead"].references["base"].sheet
        assert locked_sheet is not None
        _assert_plain_creator_warnings(
            res_lock.json()["reference_turnaround_warnings"][locked_sheet]
        )

        # 2) Transient LLMError on a legacy manifest must NOT poison manifest.is_realistic_style.
        pid_err = tc.post(
            "/api/projects", json={"title": "Legacy LLM Outage", "demo_mode": False}
        ).json()["id"]
        proj_err = service.open_project(pid_err)
        proj_err.save_manifest(manifest)
        monkeypatch.setattr(
            service.mvd_llm_factory,
            "build_llm",
            lambda *_a, **_kw: _MockRealismLLM(lambda _: True, raise_error=LLMError("offline")),
        )
        res_err = tc.post(
            f"/api/projects/{pid_err}/references/upload-multi",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "count": "1",
                "lock": "false",
            },
            files=[("files", ("front.png", _png_bytes((256, 256), (220, 60, 60)), "image/png"))],
        )
        assert res_err.status_code == 200, res_err.text
        assert proj_err.load_manifest().visual_bible.is_realistic_style is None

        # 3) apply_staged_portraits_to_manifest falls back to sidecar warnings when entry.warnings
        #    is empty in staged_portraits.json.
        pid_adopt = tc.post(
            "/api/projects", json={"title": "Preplan Sidecar Fallback", "demo_mode": True}
        ).json()["id"]
        proj_adopt = service.open_project(pid_adopt)
        preplan_dir = proj_adopt.reference_dir / "preplan" / "lead"
        sheet_path = _write_grid_png(preplan_dir / "base_sheet.png")
        panel_paths: dict[str, str] = {}
        for pname in ("front", "three_quarter", "profile", "face"):
            pp = _write_grid_png(preplan_dir / f"base_{pname}.png", size=(512, 512))
            panel_paths[pname] = proj_adopt.rel(pp)
        sidecar_warning = "All 4 turnaround angles were restyled automatically."
        service._write_panel_sources_sidecar(
            proj_adopt,
            sheet_path,
            dict.fromkeys(panel_paths, "ai_generated"),
            warnings=[sidecar_warning],
        )
        staged_meta: dict[str, Any] = {
            "entries": [
                {
                    "character": "lead",
                    "state": None,
                    "mode": "generate",
                    "preplan_layout": "grid",
                    "preplan_sheet": proj_adopt.rel(sheet_path),
                    "preplan_panels": panel_paths,
                    "panel_sources": dict.fromkeys(panel_paths, "ai_generated"),
                    "warnings": [],
                }
            ]
        }
        meta_path = service._staged_portraits_meta_path(proj_adopt)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps(staged_meta), encoding="utf-8")
        proj_adopt.save_manifest(manifest)

        applied = service.apply_staged_portraits_to_manifest(pid_adopt, proj_adopt)
        assert applied == 1
        adopted_sheet = proj_adopt.load_manifest().characters["lead"].references["base"].sheet
        assert adopted_sheet is not None
        detail_adopted = tc.get(f"/api/projects/{pid_adopt}").json()
        assert detail_adopted["reference_turnaround_warnings"][adopted_sheet] == [sidecar_warning]

        # 4) Explicit PATCH /inputs is_realistic_style updates an already-planned manifest too.
        with proj_adopt.edit_manifest() as live_m:
            live_m.visual_bible.is_realistic_style = True
        patched_manifest = tc.patch(
            f"/api/projects/{pid_adopt}/inputs",
            json={"is_realistic_style": False},
        )
        assert patched_manifest.status_code == 200, patched_manifest.text
        assert proj_adopt.load_manifest().visual_bible.is_realistic_style is False
        assert patched_manifest.json()["turnaround_auto_preserve_uploaded_angles"] is False

        # 5) Symlinked refs/style_realism.json pointing outside workspace is refused safely.
        outside_cache = tmp_path / "outside_realism.json"
        outside_cache.write_text('{"is_realistic_style": false, "fingerprint": "x"}', "utf-8")
        cache_file = proj_adopt.root / "refs" / "style_realism.json"
        cache_file.unlink(missing_ok=True)
        cache_file.symlink_to(outside_cache)
        assert service._style_realism_cache_path(proj_adopt) is None
        assert service._read_cached_style_realism(proj_adopt, "x") is None
        assert (
            service._write_cached_style_realism(
                proj_adopt, is_realistic_style=True, fingerprint="y", source="explicit"
            )
            is None
        )
        assert '"fingerprint": "x"' in outside_cache.read_text("utf-8")


def test_explicit_realism_choice_survives_style_text_edits_until_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit creator realism choice outranks LLM reclassification after style edits."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    # The mock LLM always answers "realistic", so a stylized answer can only come from the
    # creator's explicit choice.
    mock_llm = _MockRealismLLM(lambda _text: True)
    monkeypatch.setattr(service.mvd_llm_factory, "build_llm", lambda *_a, **_kw: mock_llm)

    with TestClient(app) as tc:
        created = tc.post(
            "/api/projects",
            json={
                "title": "Explicit Choice Sticks",
                "demo_mode": False,
                "music_style": "acoustic folk",
                "is_realistic_style": False,
            },
        )
        assert created.status_code == 201, created.text
        pid = created.json()["id"]
        assert created.json()["turnaround_auto_preserve_uploaded_angles"] is False
        calls_before = len(mock_llm.calls)

        edited = tc.patch(
            f"/api/projects/{pid}/inputs",
            json={"director_guidance": "Warm golden-hour palette, slow dolly moves"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["turnaround_auto_preserve_uploaded_angles"] is False
        assert len(mock_llm.calls) == calls_before
        assert (
            tc.get(f"/api/projects/{pid}").json()["turnaround_auto_preserve_uploaded_angles"]
            is False
        )

        cleared = tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": None})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["turnaround_auto_preserve_uploaded_angles"] is True
        assert len(mock_llm.calls) == calls_before + 1

        # After clearing, LLM verdicts are fingerprint-keyed again: an edit re-classifies once.
        reedited = tc.patch(
            f"/api/projects/{pid}/inputs",
            json={"director_guidance": "Handheld 16mm concert footage"},
        )
        assert reedited.status_code == 200, reedited.text
        assert len(mock_llm.calls) == calls_before + 2
