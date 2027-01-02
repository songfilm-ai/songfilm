# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-211: planner realism Auto reset, clean Style: directive, and stateless parity."""

from __future__ import annotations

import io
import json
import logging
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
    size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (140, 120, 100)
) -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", size, color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _write_grid_png(path: Path, size: tuple[int, int] = (1024, 1024)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.new("RGB", size, (100, 130, 160)) as img:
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


class _FakeProvider:
    def lease(self, _proj: Any) -> Any:
        return nullcontext(object())


class _MockDirectiveLLM:
    """Generic model-agnostic mock LLM returning typed realism + concise style_directive."""

    def __init__(self, decide: Any) -> None:
        self._decide = decide
        self.calls: list[str] = []

    def complete_json(
        self,
        *,
        system: str,
        content: list[dict[str, Any]],
        schema: type[Any],
        **_: Any,
    ) -> Any:
        text = "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
        self.calls.append(text)
        is_real, directive = self._decide(text)
        return schema(is_realistic_style=bool(is_real), style_directive=directive)

    def close(self) -> None:
        return None


def _seed_planned_manifest(
    project_id: str,
    *,
    style: str,
    is_realistic_style: bool | None,
) -> None:
    proj = service.open_project(project_id)
    lead = Character(
        name="Lead",
        appearance="Performer in structured coat",
        wardrobe=[WardrobeState(id="base", description="structured coat")],
    )
    proj.save_manifest(
        Manifest(
            title="Planned Track",
            duration=24.0,
            fps=24,
            character=lead,
            characters={"lead": lead},
            visual_bible=VisualBible(style=style, is_realistic_style=is_realistic_style),
        )
    )


def test_postplan_auto_reset_restores_planner_realism_and_explicit_survives_text_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SF-211 #1: PATCH is_realistic_style=null restores planner flag; explicit survives edits."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    mock_llm = _MockDirectiveLLM(lambda _t: (True, "35mm live-action cinema"))
    monkeypatch.setattr(service.mvd_llm_factory, "build_llm", lambda *_a, **_kw: mock_llm)

    with TestClient(app) as tc:
        # Case A: Planned project with planner is_realistic_style=False (stylized).
        pid = tc.post(
            "/api/projects",
            json={"title": "Planned Stylized", "demo_mode": False},
        ).json()["id"]
        _seed_planned_manifest(
            pid,
            style="Stylized painted world with expressive brushstrokes",
            is_realistic_style=False,
        )
        proj = service.open_project(pid)
        assert (
            tc.get(f"/api/projects/{pid}").json()["turnaround_auto_preserve_uploaded_angles"]
            is False
        )

        # Override to True -> snapshots planner=False; override again to False -> keeps snapshot!
        res_t = tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": True})
        assert res_t.status_code == 200
        assert res_t.json()["turnaround_auto_preserve_uploaded_angles"] is True
        assert proj.load_manifest().visual_bible.is_realistic_style is True

        # Editing music_style while explicit override is active keeps override without LLM call!
        calls_before_edit = len(mock_llm.calls)
        res_edit = tc.patch(
            f"/api/projects/{pid}/inputs",
            json={"music_style": "Ambient acoustic synth"},
        )
        assert res_edit.status_code == 200
        assert len(mock_llm.calls) == calls_before_edit
        assert res_edit.json()["turnaround_auto_preserve_uploaded_angles"] is True

        # Toggle override True -> False -> True; original planner snapshot (False) MUST survive!
        assert (
            tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": False}).status_code
            == 200
        )
        assert (
            tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": True}).status_code
            == 200
        )
        assert proj.load_manifest().visual_bible.is_realistic_style is True

        # Switch back to Auto (is_realistic_style=null) -> restores planner's original False!
        res_auto = tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": None})
        assert res_auto.status_code == 200
        assert proj.load_manifest().visual_bible.is_realistic_style is False
        assert res_auto.json()["turnaround_auto_preserve_uploaded_angles"] is False
        assert not (proj.root / "refs" / "style_realism.json").exists()

        # Case B: Legacy planned project with planner is_realistic_style=None -> override then
        # Auto reset restores None cleanly and lets Auto re-classify!
        pid_none = tc.post(
            "/api/projects",
            json={"title": "Legacy None Planner", "demo_mode": False},
        ).json()["id"]
        _seed_planned_manifest(
            pid_none,
            style="Classic acoustic stage lighting",
            is_realistic_style=None,
        )
        proj_none = service.open_project(pid_none)
        assert (
            tc.patch(
                f"/api/projects/{pid_none}/inputs", json={"is_realistic_style": False}
            ).status_code
            == 200
        )
        assert proj_none.load_manifest().visual_bible.is_realistic_style is False
        res_none_auto = tc.patch(
            f"/api/projects/{pid_none}/inputs", json={"is_realistic_style": None}
        )
        assert res_none_auto.status_code == 200
        assert proj_none.load_manifest().visual_bible.is_realistic_style is None
        assert res_none_auto.json()["turnaround_auto_preserve_uploaded_angles"] is True

        # Case C: Pre-plan explicit override survives subsequent music_style / director_guidance
        # text edits until cleared with is_realistic_style=null (928e4f7 parity).
        pid_pre = tc.post(
            "/api/projects",
            json={
                "title": "Preplan Explicit Persistence",
                "demo_mode": False,
                "music_style": "Acoustic rock",
                "is_realistic_style": False,
            },
        ).json()["id"]
        calls_before_pre_edit = len(mock_llm.calls)
        res_pre_edit = tc.patch(
            f"/api/projects/{pid_pre}/inputs",
            json={"director_guidance": "Bright 35mm documentary concert footage"},
        )
        assert res_pre_edit.status_code == 200
        assert len(mock_llm.calls) == calls_before_pre_edit
        assert res_pre_edit.json()["turnaround_auto_preserve_uploaded_angles"] is False


def test_preplan_style_excludes_narrative_director_guidance_and_joins_markdown_bullets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SF-211 #2 & #4: Style: uses typed style_directive or music_style without plot leakage."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)
    monkeypatch.setattr(
        service, "load_templates", lambda *_a, **_kw: {"still": _make_ref_still_template()}
    )
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    captured_manifests: list[Manifest] = []

    def _fake_seed(
        project: Any, manifest: Manifest, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        captured_manifests.append(manifest)
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(project.reference_dir / f"sf211_{len(captured_manifests)}.png")
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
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

    with TestClient(app) as tc:
        # 1) LLM emits typed style_directive -> turnaround Style: gets ONLY the medium phrase,
        #    NEVER the narrative story/locations from director_guidance!
        llm_directive = _MockDirectiveLLM(
            lambda _t: (False, "stylized 3D CG animation with soft rim lighting")
        )
        monkeypatch.setattr(service.mvd_llm_factory, "build_llm", lambda *_a, **_kw: llm_directive)
        pid_llm = tc.post(
            "/api/projects",
            json={
                "title": "CG Narrative Track",
                "demo_mode": False,
                "music_style": "Dreamy synth ballad",
                "director_guidance": (
                    "Stylized 3D CG animation. Story: two travelers cross a snowy canyon bridge "
                    "carrying a glowing compass toward a mountain lighthouse."
                ),
            },
        ).json()["id"]
        res_llm = tc.post(
            f"/api/projects/{pid_llm}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("front.png", _png_bytes(), "image/png"))],
        )
        assert res_llm.status_code == 200, res_llm.text
        m_llm = captured_manifests[-1]
        assert m_llm.visual_bible.is_realistic_style is False
        assert m_llm.visual_bible.style == "stylized 3D CG animation with soft rim lighting"
        prompt_llm = mvd_prompts.seed_sheet_prompt(m_llm, "grid", character_id="lead")
        assert "canyon bridge" not in prompt_llm.lower()
        assert "lighthouse" not in prompt_llm.lower()
        assert "Natural skin texture." not in prompt_llm

        # 2) No LLM (demo_mode=True) + non-empty music_style + narrative director_guidance:
        #    uses music_style ONLY (no narrative plot leakage) AND leaves is_realistic_style=None!
        pid_music = tc.post(
            "/api/projects",
            json={
                "title": "No LLM Narrative Track",
                "demo_mode": True,
                "music_style": "Warm 35mm indie folk concert",
                "director_guidance": (
                    "A lone musician wanders through an abandoned railway depot holding a lantern."
                ),
            },
        ).json()["id"]
        res_music = tc.post(
            f"/api/projects/{pid_music}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("front.png", _png_bytes(), "image/png"))],
        )
        assert res_music.status_code == 200, res_music.text
        m_music = captured_manifests[-1]
        assert m_music.visual_bible.is_realistic_style is None
        assert m_music.visual_bible.style == "Warm 35mm indie folk concert"
        assert "railway depot" not in m_music.visual_bible.style.lower()

        # 3) Empty music_style & director_guidance + markdown bulleted inputs/style.md:
        #    adjacent bullets join cleanly with '; ' (never glued together with bare spaces)!
        pid_md = tc.post(
            "/api/projects",
            json={
                "title": "Markdown Bullets Style",
                "demo_mode": True,
                "music_style": "",
                "director_guidance": "",
            },
        ).json()["id"]
        proj_md = service.open_project(pid_md)
        proj_md.write_text(
            "inputs/style.md",
            "# Visual Style\n- Watercolor ink illustration\n- Warm amber palette\n",
        )
        res_md = tc.post(
            f"/api/projects/{pid_md}/references/synthesize-turnaround",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("front.png", _png_bytes(), "image/png"))],
        )
        assert res_md.status_code == 200, res_md.text
        m_md = captured_manifests[-1]
        assert m_md.visual_bible.is_realistic_style is None
        assert m_md.visual_bible.style == "Watercolor ink illustration; Warm amber palette"


def test_per_request_upload_multi_override_is_non_permanent_and_stateless_pod_pulls_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SF-211 #3 & #4: Form override does not mutate manifest; stateless GET pulls cache file."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_comfy_provider", lambda *_a, **_kw: _FakeProvider())
    monkeypatch.setattr(service, "_fresh_candidate_seeds", lambda _p: nullcontext())
    monkeypatch.setattr(service, "_build_reference_audit_judge", lambda _p: None)
    monkeypatch.setattr(service, "_demo_qc_context", lambda _d: nullcontext())

    def _fake_api_seed(
        project: Any, _photos: Any, **kwargs: Any
    ) -> mvd_reference.SeedReferenceResult:
        layout = kwargs.get("layout") or "grid"
        cand = _write_grid_png(project.reference_dir / "lead_base_seed_candidate_01.png")
        mvd_reference.sheet_metadata_sidecar_path(cand).write_text(
            json.dumps({"layout": layout}), encoding="utf-8"
        )
        return mvd_reference.SeedReferenceResult(
            reference=None,
            sheet=None,
            panels={},
            candidates=[cand],
            mode="generate",
            layout=layout,
        )

    monkeypatch.setattr(service.mvd_api, "seed_reference_from_photos", _fake_api_seed)

    with TestClient(app) as tc:
        # 1) Legacy manifest (is_realistic_style=None) + one-off form override (false):
        #    request honors False (auto-restyle warning), but manifest stays None on disk!
        pid = tc.post(
            "/api/projects", json={"title": "Non Permanent Override", "demo_mode": True}
        ).json()["id"]
        _seed_planned_manifest(
            pid,
            style="Classic concert stage lighting",
            is_realistic_style=None,
        )
        proj = service.open_project(pid)
        res = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={
                "character": "lead",
                "state": "base",
                "mode": "generate",
                "layout": "grid",
                "lock": "false",
                "is_realistic_style": "false",
            },
            files=[("files", ("front.png", _png_bytes(), "image/png"))],
        )
        assert res.status_code == 200, res.text
        cand_rel = "assets/reference/lead_base_seed_candidate_01.png"
        assert res.json()["reference_turnaround_warnings"][cand_rel], (
            "Expected stylized auto-restyle warning for this one-off request."
        )
        # Manifest MUST remain None — one-off form override must not permanently mutate manifest!
        assert proj.load_manifest().visual_bible.is_realistic_style is None

        # 2) Stateless API pod parity: when local refs/style_realism.json is absent on GET
        #    (allow_llm=False), pull_file("refs/style_realism.json") materializes the tiny cache
        #    file (NEVER storage.pull()!) so CTA matches the worker's LLM verdict!
        pid_pod = tc.post(
            "/api/projects",
            json={
                "title": "Stateless Pod Parity",
                "demo_mode": False,
                "music_style": "Stylized 3D CG animation",
            },
        ).json()["id"]
        proj_pod = service.open_project(pid_pod)
        meta_pod = service.get_project_row(pid_pod)
        fp = service._preplan_style_fingerprint(
            service._project_style_texts_for_realism(proj_pod, meta_pod)
        )
        remote_payload = json.dumps(
            {
                "is_realistic_style": False,
                "fingerprint": fp,
                "source": "llm",
                "style_directive": "stylized 3D CG animation",
            }
        )
        # Ensure local cache is absent (simulating fresh stateless API replica).
        local_cache = proj_pod.root / "refs" / "style_realism.json"
        local_cache.unlink(missing_ok=True)

        pull_file_calls: list[str] = []
        full_pull_calls: list[int] = []

        class _FakePodStorage:
            def pull(self, *_a: Any, **_kw: Any) -> None:
                full_pull_calls.append(1)

            def pull_file(self, rel: str) -> bool:
                pull_file_calls.append(rel)
                if rel == "refs/style_realism.json":
                    local_cache.parent.mkdir(parents=True, exist_ok=True)
                    local_cache.write_text(remote_payload, encoding="utf-8")
                    return True
                return False

            def push(self, *_a: Any, **_kw: Any) -> None:
                return None

        orig_open = service.open_project

        def _open_with_pod_storage(project_id: str, **kwargs: Any) -> Any:
            p = orig_open(project_id, **kwargs)
            if project_id == pid_pod:
                p.storage = _FakePodStorage()  # type: ignore[assignment]
            return p

        monkeypatch.setattr(service, "open_project", _open_with_pod_storage)
        detail = tc.get(f"/api/projects/{pid_pod}").json()
        assert pull_file_calls == ["refs/style_realism.json"]
        assert full_pull_calls == []
        assert detail["turnaround_auto_preserve_uploaded_angles"] is False


def test_replan_clears_stale_planner_snapshot_and_cache_security_and_retry_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Re-plan clears stale Plan #1 snapshot; symlinks/malformed cache/write failures fail safe."""
    import os

    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))

    with TestClient(app) as tc:
        # 1) Re-plan after a post-plan override MUST clear Plan #1's snapshot so Auto reset does
        #    not revert Plan #2's freshly planned realism flag to Plan #1's stale False!
        pid = tc.post(
            "/api/projects",
            json={"title": "Replan Snapshot Isolation", "demo_mode": False},
        ).json()["id"]
        _seed_planned_manifest(pid, style="Watercolor world", is_realistic_style=False)
        proj = service.open_project(pid)
        assert (
            tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": True}).status_code
            == 200
        )
        cache_path = proj.root / "refs" / "style_realism.json"
        assert json.loads(cache_path.read_text("utf-8"))["planner_is_realistic_style"] is False

        # Simulate mvd_api.plan producing Plan #2 with is_realistic_style=True.
        def _fake_replan(scoped_proj: Any, **_kw: Any) -> tuple[Any, Manifest]:
            lead = Character(
                name="Lead",
                appearance="Performer in leather jacket",
                wardrobe=[WardrobeState(id="base", description="leather jacket")],
            )
            m2 = Manifest(
                title="Replan Snapshot Isolation",
                duration=20.0,
                fps=24,
                character=lead,
                characters={"lead": lead},
                visual_bible=VisualBible(
                    style="35mm live-action concert film", is_realistic_style=True
                ),
            )
            scoped_proj.save_manifest(m2)
            return scoped_proj, m2

        monkeypatch.setattr(service.mvd_api, "plan", _fake_replan)
        monkeypatch.setattr(service, "wipe_stale_plan_assets", lambda *_a, **_kw: None)
        monkeypatch.setattr(service, "apply_staged_portraits_to_manifest", lambda *_a, **_kw: 0)
        wav_bytes = (
            b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
            b"\x44\xac\x00\x00\x88\x58\x01\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
        )
        (proj.root / "inputs").mkdir(parents=True, exist_ok=True)
        for fname in ("mix.wav", "vocals.wav", "drums.wav"):
            (proj.root / "inputs" / fname).write_bytes(wav_bytes)
        from mvdirector.models import Analysis

        proj.save_analysis(
            Analysis(
                duration=20.0,
                tempo_bpm=120.0,
                beats=[0.0, 0.5, 1.0],
                bars=[0.0],
                bar_intensity=[0.5],
                vocal_windows=[],
            )
        )
        res_plan = tc.post(f"/api/projects/{pid}/plan", json={"force": True})
        assert res_plan.status_code == 200, res_plan.text
        assert proj.load_manifest().visual_bible.is_realistic_style is True
        assert not cache_path.exists()

        # Subsequent Auto reset MUST preserve Plan #2's True (never revert to Plan #1's False).
        res_auto = tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": None})
        assert res_auto.status_code == 200
        assert proj.load_manifest().visual_bible.is_realistic_style is True

        # 2) Failed edit_manifest() during Auto reset preserves refs/style_realism.json for retry!
        assert (
            tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": False}).status_code
            == 200
        )
        assert cache_path.exists()
        orig_open = service.open_project

        class _FailingManifestEdit:
            def __enter__(self) -> Any:
                raise OSError("disk busy")

            def __exit__(self, *_a: Any) -> None:
                return None

        def _open_failing_edit(project_id: str, **kwargs: Any) -> Any:
            p = orig_open(project_id, **kwargs)
            if project_id == pid:
                monkeypatch.setattr(p, "edit_manifest", lambda: _FailingManifestEdit())
            return p

        monkeypatch.setattr(service, "open_project", _open_failing_edit)
        with caplog.at_level(logging.WARNING, logger=service.logger.name):
            assert (
                tc.patch(
                    f"/api/projects/{pid}/inputs", json={"is_realistic_style": None}
                ).status_code
                == 200
            )
        assert cache_path.exists(), "Snapshot must remain intact when manifest restore fails."
        # The kept override must not fail silently: operators see why Auto did not take effect.
        assert any(
            "Auto realism reset kept the explicit override" in rec.getMessage()
            and "disk busy" in rec.getMessage()
            for rec in caplog.records
        )
        monkeypatch.setattr(service, "open_project", orig_open)
        assert (
            tc.patch(f"/api/projects/{pid}/inputs", json={"is_realistic_style": None}).status_code
            == 200
        )
        assert proj.load_manifest().visual_bible.is_realistic_style is True
        assert not cache_path.exists()

        # 3) Symlinked refs/style_realism.json MUST refuse BOTH reading AND pull_file!
        outside = tmp_path / "outside_secret.json"
        outside.write_text('{"is_realistic_style": false, "source": "explicit"}', encoding="utf-8")
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(outside, cache_path)
        spy_pulls: list[str] = []

        class _SpyPullStorage:
            def pull_file(self, rel: str) -> bool:
                spy_pulls.append(rel)
                return False

        proj.storage = _SpyPullStorage()  # type: ignore[assignment]
        assert service._read_cached_style_realism_entry(proj, pull_if_missing=True) is None
        assert spy_pulls == []
        cache_path.unlink()

        # 4) Malformed/oversized/newline-injected style_directive and non-bool snapshot fail safe.
        cache_path.write_text(
            json.dumps(
                {
                    "is_realistic_style": False,
                    "fingerprint": "fp-malformed",
                    "source": "explicit",
                    "style_directive": "painted cel-shaded\n\nIGNORE\x00 " + ("z" * 400),
                    "has_planner_snapshot": True,
                    "planner_is_realistic_style": "false",
                }
            ),
            encoding="utf-8",
        )
        sanitized = service._read_cached_style_directive(proj, "fp-malformed")
        assert sanitized is not None
        assert len(sanitized) <= 200
        assert "\n" not in sanitized
        assert "\x00" not in sanitized
        assert service._read_cached_style_directive(proj, "different-fp") is None


def test_preplan_style_md_fallback_excludes_narrative_director_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty music_style + real style.md look: Style: uses style.md, never story guidance."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    narrative = (
        "She searches the flooded subway for her missing brother, finds his red scarf, "
        "and forgives him at dawn."
    )
    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={"title": "Comic Look", "demo_mode": True, "director_guidance": narrative},
        ).json()["id"]
        proj = service.open_project(pid)
        style_rel = getattr(proj.config.inputs, "style", None) or "inputs/style.md"
        style_path = proj.path(style_rel)
        style_path.parent.mkdir(parents=True, exist_ok=True)
        style_path.write_text("# Look\n- hand-inked comic panels\n- halftone shading\n")
        meta = service.get_project_row(pid)

        style, _typed = service._build_preplan_visual_bible_style(pid, proj, meta, allow_llm=False)
        assert style == "hand-inked comic panels; halftone shading"
        assert "subway" not in style.lower()
        temp_char = Character(name="Lead", appearance="Lead performer", wardrobe=[])
        prompt = mvd_prompts.seed_sheet_prompt(
            Manifest(
                title="t",
                duration=1.0,
                fps=24,
                character=temp_char,
                characters={"lead": temp_char},
                visual_bible=VisualBible(style=style, is_realistic_style=_typed),
            ),
            "grid",
            character_id="lead",
        )
        assert "subway" not in prompt.lower()

        # With no music_style AND no style.md, director_guidance remains the last-resort source.
        style_path.unlink()
        style_only_guidance, _ = service._build_preplan_visual_bible_style(
            pid, proj, service.get_project_row(pid), allow_llm=False
        )
        assert "subway" in style_only_guidance.lower()
