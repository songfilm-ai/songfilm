# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-53: threading source_photos through turnaround synthesis, retry, and .qc.json."""

from __future__ import annotations

import io
import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.workflow import Binding, WorkflowBindings, WorkflowTemplate
from mvdirector.errors import ConfigError, LLMError
from mvdirector.generation import reference as mvd_reference
from mvdirector.models import Character, Manifest, VisualBible
from mvdirector.qc.vision import VisionJudge, VisionVerdict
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


class _StubVisionLLM:
    def __init__(self, verdicts: list[VisionVerdict]) -> None:
        self.verdicts = list(verdicts)
        self.calls: list[list[dict[str, Any]]] = []

    def complete_json(
        self, system: str, content: list[dict[str, Any]], schema: Any, **kwargs: Any
    ) -> VisionVerdict:
        del system, schema, kwargs
        self.calls.append(list(content))
        return self.verdicts[min(len(self.calls) - 1, len(self.verdicts) - 1)]


def test_upload_multi_generate_threads_source_photos_retries_drift_and_persists_qc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-plan upload-multi(mode='generate') passes source photos into audit_reference_sheet."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Source Photo Postplan"}).json()["id"]
        proj = service.open_project(pid)
        lead = Character(name="Aria", appearance="Warm skin tone, dark eyes, wavy hair.")
        proj.save_manifest(
            Manifest(
                title="Source Photo Postplan",
                duration=4.0,
                fps=24,
                character=lead,
                characters={"lead": lead},
                shots=[],
                visual_bible=VisualBible(style="cinematic live action"),
            )
        )

        seed_calls = {"n": 0}

        def _fake_seed_api(
            project: Any, photos: Any, **kwargs: Any
        ) -> mvd_reference.SeedReferenceResult:
            del photos
            seed_calls["n"] += 1
            cand = _write_png(
                project.reference_dir / f"lead_seed_{seed_calls['n']}.png",
                size=(1024, 1024),
                color=(30 * seed_calls["n"], 110, 140),
            )
            return mvd_reference.SeedReferenceResult(
                reference=None,
                sheet=None,
                panels={},
                candidates=[cand],
                mode="generate",
                layout=kwargs.get("layout") or "grid",
            )

        llm = _StubVisionLLM(
            [
                VisionVerdict(
                    observed_summary="Lookalike face with green eyes instead of dark brown.",
                    spec_match=0.90,
                    artifact_free=0.92,
                    character_match=0.35,
                    issues=["Eye color drifted from brown in source photo to green."],
                    fix="Preserve the source photo's dark brown eyes and nose shape.",
                ),
                VisionVerdict(
                    observed_summary="All four panels match the source photo identity.",
                    spec_match=0.93,
                    artifact_free=0.91,
                    character_match=0.94,
                ),
                # SF-135 single-pass post-composition consistency audit after verbatim paste.
                VisionVerdict(
                    observed_summary="Recomposed panels match the source photo uniformly.",
                    spec_match=0.93,
                    artifact_free=0.92,
                    character_match=0.94,
                ),
            ]
        )

        monkeypatch.setattr(service.mvd_api, "seed_reference_from_photos", _fake_seed_api)
        monkeypatch.setattr(
            service,
            "_build_reference_audit_judge",
            lambda _p: VisionJudge(llm),  # type: ignore[arg-type]
        )

        resp = tc.post(
            f"/api/projects/{pid}/references/upload-multi",
            data={"character": "lead", "mode": "generate", "layout": "grid", "lock": "true"},
            files=[("files", ("portrait.png", _png_bytes((256, 256)), "image/png"))],
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()

        # Attempt 1 drifted -> retried -> Attempt 2 passed -> single-pass post-composition audit!
        assert seed_calls["n"] == 2
        assert len(llm.calls) == 3
        for call_content in llm.calls[:2]:
            texts = [blk["text"] for blk in call_content if blk["type"] == "text"]
            assert texts[0] == "UPLOADED SOURCE PHOTO (ground truth identity):"
            assert texts[1] == "CANDIDATE character reference turnaround sheet:"

        # Locked sheet verified post-composition with accurate provenance and source audit metadata.
        locked_sheet = proj.load_manifest().characters["lead"].references["base"].sheet
        assert locked_sheet is not None
        qc = body["turnaround_qc"][locked_sheet]
        assert qc["passed"] is True
        assert qc["attempts"] == 2
        assert qc["source_photo_audit"] == "applied"
        assert qc["source_photo_count"] == 1
        assert qc["panels_replaced_post_audit"] is True
        assert qc["post_composition_audit"] == "passed"
        assert qc["post_composition_passed"] is True
        assert "match the source photo" in qc["reason"]


@pytest.mark.parametrize("attempt2_scores_higher", [True, False])
def test_preplan_turnaround_retains_higher_scoring_candidate_when_attempt2_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attempt2_scores_higher: bool
) -> None:
    """When both attempts fail against source photo, retain higher-scoring image & truthful QC."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post(
            "/api/projects",
            json={"title": f"Double Fail {attempt2_scores_higher}"},
        ).json()["id"]
        proj = service.open_project(pid)

        class _FakeProvider:
            def lease(self, _proj: Any) -> Any:
                return nullcontext(object())

        cand_path = proj.reference_dir / "lead_seed_candidate_01.png"
        seed_calls = {"n": 0}
        colors = {1: (25, 45, 65), 2: (195, 165, 135)}

        def _fake_seed(
            project: Any, manifest: Any, photos: Any, **kwargs: Any
        ) -> mvd_reference.SeedReferenceResult:
            del project, manifest, photos
            seed_calls["n"] += 1
            # Reuse the same candidate filename to verify in-place snapshot/restore too!
            _write_png(cand_path, size=(1024, 1024), color=colors[seed_calls["n"]])
            return mvd_reference.SeedReferenceResult(
                reference=None,
                sheet=None,
                panels={},
                candidates=[cand_path],
                mode="generate",
                layout=kwargs.get("layout") or "grid",
            )

        v1 = VisionVerdict(
            spec_match=0.80,
            artifact_free=0.80,
            character_match=0.50,  # avg 0.70
            issues=["Attempt 1 jawline slightly narrow vs source photo."],
            fix="Widen jawline to match source photo.",
        )
        v2 = (
            VisionVerdict(
                spec_match=0.85,
                artifact_free=0.84,
                character_match=0.62,  # avg 0.77 > 0.70, still failed (< 0.70 char)
                issues=["Attempt 2 eye spacing slightly wide vs source photo."],
                fix="Align eye spacing with source photo.",
            )
            if attempt2_scores_higher
            else VisionVerdict(
                spec_match=0.60,
                artifact_free=0.60,
                character_match=0.30,  # avg 0.50 < 0.70
                issues=["Attempt 2 shifted to a different person."],
                fix="Match source photo identity.",
            )
        )
        llm = _StubVisionLLM([v1, v2])

        monkeypatch.setattr(service, "_comfy_provider", lambda *a, **k: _FakeProvider())
        monkeypatch.setattr(
            service, "load_templates", lambda _p, _n: {"still": _make_ref_still_template()}
        )
        monkeypatch.setattr(
            service,
            "_build_reference_audit_judge",
            lambda _p: VisionJudge(llm),  # type: ignore[arg-type]
        )
        monkeypatch.setattr(mvd_reference, "seed_from_photos", _fake_seed)

        resp = tc.post(
            f"/api/projects/{pid}/references/synthesize-turnaround",
            data={"character": "lead", "state": "base", "layout": "grid"},
            files=[("files", ("portrait.png", _png_bytes((256, 256)), "image/png"))],
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert seed_calls["n"] == 2
        assert len(llm.calls) == 2

        preplan = body["preplan_turnarounds"]["lead:base"]
        qc = preplan["qc"]
        assert qc["passed"] is False
        assert qc["attempts"] == 2
        assert qc["source_photo_audit"] == "applied"
        assert qc["source_photo_count"] == 1

        # Verify winning AI candidate pixels (synthesized profile panel) AND sidecar JSON match
        # the higher-scoring attempt, while SF-54 preserves the uploaded front portrait verbatim.
        locked_sheet = proj.path(preplan["sheet"])
        with Image.open(proj.path(preplan["panels"]["profile"])) as ai_panel:
            px = ai_panel.getpixel((10, 10))
        with Image.open(proj.path(preplan["panels"]["front"])) as front_panel:
            assert front_panel.getpixel((10, 10)) == (90, 130, 180)
        sidecar_raw = json.loads(
            locked_sheet.with_name(f"{locked_sheet.name}.qc.json").read_text(encoding="utf-8")
        )
        if attempt2_scores_higher:
            assert px == colors[2]
            assert "Attempt 2 eye spacing" in qc["reason"]
            assert sidecar_raw["attempts"] == 2
            assert abs(sidecar_raw["character_match"] - 0.62) < 1e-4
        else:
            assert px == colors[1]
            assert "Attempt 1 jawline" in qc["reason"]
            assert sidecar_raw["attempts"] == 2
            assert abs(sidecar_raw["character_match"] - 0.50) < 1e-4


def test_source_photo_audit_gated_off_when_vision_identity_disabled_and_caps_over_4_photos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """qc.vision_identity=False skips source photos (records metadata); >4 photos caps at 4."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Gated & Cap"}).json()["id"]
        proj = service.open_project(pid)
        lead = Character(name="Nova", appearance="Short dark hair.")
        manifest = Manifest(
            title="Gated & Cap",
            duration=4.0,
            fps=24,
            character=lead,
            characters={"lead": lead},
            shots=[],
            visual_bible=VisualBible(style="cinematic"),
        )
        proj.save_manifest(manifest)

        cand = _write_png(proj.reference_dir / "lead_seed_candidate_01.png", size=(1024, 1024))
        sources = [_write_png(tmp_path / f"src_{i}.png", size=(128, 128)) for i in range(6)]
        llm = _StubVisionLLM(
            [
                VisionVerdict(
                    observed_summary="Panels are consistent.",
                    spec_match=0.92,
                    artifact_free=0.91,
                    character_match=0.90,
                )
            ]
        )

        # 1. vision_identity=False -> source_photos NOT sent, sidecar records skipped state.
        proj.config.qc.vision_identity = False
        best, passed, _ = service._audit_reference_candidates(
            proj,
            manifest,
            [cand],
            character_id="lead",
            layout="grid",
            judge=VisionJudge(llm),  # type: ignore[arg-type]
            source_photos=sources[:2],
        )
        assert best == cand and passed is True
        assert len(llm.calls) == 1
        assert [b["type"] for b in llm.calls[0]] == ["text", "image", "text"]
        assert llm.calls[0][0]["text"] == "CANDIDATE character reference turnaround sheet:"
        qc_gated = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_gated is not None
        assert qc_gated.source_photo_audit == "skipped_identity_disabled"
        assert qc_gated.source_photo_count == 0

        # 2. vision_identity=True with 6 photos -> cleanly capped to 4 (no ConfigError!).
        proj.config.qc.vision_identity = True
        llm.calls.clear()
        best2, passed2, _ = service._audit_reference_candidates(
            proj,
            manifest,
            [cand],
            character_id="lead",
            layout="grid",
            judge=VisionJudge(llm),  # type: ignore[arg-type]
            source_photos=sources,
        )
        assert best2 == cand and passed2 is True
        img_blocks = [b for b in llm.calls[0] if b["type"] == "image"]
        assert len(img_blocks) == 5  # 4 capped source photos + 1 candidate sheet
        qc_applied = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_applied is not None
        assert qc_applied.source_photo_audit == "applied"
        assert qc_applied.source_photo_count == 4

        # 3. Angle prioritization picks identity-rich angles first when >4 photos supplied.
        selected = service._select_audit_source_photos(
            sources,
            angles=["back", "side", "front", "profile", "face", "three_quarter"],
        )
        assert selected == [sources[2], sources[4], sources[5], sources[3]]

        # 4. Text-only audit (source_photos=None) writes source_photo_audit="not_applicable".
        llm.calls.clear()
        service._audit_reference_candidates(
            proj,
            manifest,
            [cand],
            character_id="lead",
            layout="grid",
            judge=VisionJudge(llm),  # type: ignore[arg-type]
            source_photos=None,
        )
        qc_na = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_na is not None
        assert qc_na.source_photo_audit == "not_applicable"
        assert qc_na.source_photo_count == 0

        # 5. Symlinked source photo raises ConfigError (not silently swallowed!).
        symlink_src = tmp_path / "symlink_src.png"
        symlink_src.symlink_to(sources[0])
        with pytest.raises(ConfigError, match="symlink"):
            service._audit_reference_candidates(
                proj,
                manifest,
                [cand],
                character_id="lead",
                layout="grid",
                judge=VisionJudge(llm),  # type: ignore[arg-type]
                source_photos=[symlink_src],
            )


def test_retry_exception_restores_attempt1_transient_errors_dedup_and_sidecar_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retry exceptions restore Attempt 1; transient VLM errors skip cleanly; dups/sidecars safe."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Retry Restore & Bounds"}).json()["id"]
        proj = service.open_project(pid)
        lead = Character(name="Nova", appearance="Short dark hair.")
        manifest = Manifest(
            title="Retry Restore & Bounds",
            duration=4.0,
            fps=24,
            character=lead,
            characters={"lead": lead},
            shots=[],
            visual_bible=VisualBible(style="cinematic"),
        )
        proj.save_manifest(manifest)

        cand = _write_png(
            proj.reference_dir / "lead_seed_candidate_01.png", size=(512, 512), color=(15, 35, 55)
        )
        src = _write_png(tmp_path / "src.png", size=(128, 128))
        fail_llm = _StubVisionLLM(
            [
                VisionVerdict(
                    observed_summary="Jawline drifted vs source photo.",
                    spec_match=0.80,
                    artifact_free=0.80,
                    character_match=0.45,
                    issues=["Jawline drifted vs source photo."],
                )
            ]
        )

        # 1. If retry_fn clobbers Attempt 1 in place and crashes, Attempt 1 image + QC are restored!
        def _clobber_and_crash() -> list[Path]:
            _write_png(cand, size=(512, 512), color=(240, 230, 220))
            raise RuntimeError("transient generator crash")

        with pytest.raises(RuntimeError, match="transient generator crash"):
            service._audit_and_retry_reference_candidates(
                proj,
                manifest,
                [cand],
                character_id="lead",
                layout="grid",
                judge=VisionJudge(fail_llm),  # type: ignore[arg-type]
                source_photos=[src],
                retry_fn=_clobber_and_crash,
            )
        with Image.open(cand) as restored_img:
            assert restored_img.getpixel((5, 5)) == (15, 35, 55)
        restored_qc = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert restored_qc is not None
        assert restored_qc.attempts == 1
        assert restored_qc.passed is False

        # 2. Transient LLMError on Attempt 1 is gracefully skipped (no crash, no retry).
        class _TransientErrLLM:
            def complete_json(self, *a: Any, **k: Any) -> Any:
                raise LLMError("upstream 503")

        retry_ran = {"n": 0}

        def _unexpected_retry() -> list[Path]:
            retry_ran["n"] += 1
            return [cand]

        best_err, passed_err, verdict_err = service._audit_and_retry_reference_candidates(
            proj,
            manifest,
            [cand],
            character_id="lead",
            layout="grid",
            judge=VisionJudge(_TransientErrLLM()),  # type: ignore[arg-type]
            source_photos=[src],
            retry_fn=_unexpected_retry,
        )
        assert best_err == cand and passed_err is None and verdict_err is None
        assert retry_ran["n"] == 0

        # 3. Duplicate source photo paths deduplicate so source_photo_count matches sent blocks (1).
        ok_llm = _StubVisionLLM(
            [
                VisionVerdict(
                    observed_summary="Matched source photo.",
                    spec_match=0.92,
                    artifact_free=0.92,
                    character_match=0.93,
                )
            ]
        )
        service._audit_reference_candidates(
            proj,
            manifest,
            [cand],
            character_id="lead",
            layout="grid",
            judge=VisionJudge(ok_llm),  # type: ignore[arg-type]
            source_photos=[src, src],
        )
        assert len([b for b in ok_llm.calls[0] if b["type"] == "image"]) == 2
        qc_dedup = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_dedup is not None
        assert qc_dedup.source_photo_audit == "applied"
        assert qc_dedup.source_photo_count == 1

        # 4. Adversarial/malformed sidecar fields are sanitized and clamped on read.
        sidecar_path = cand.with_name(f"{cand.name}.qc.json")
        sidecar_path.write_text(
            json.dumps(
                {
                    "passed": True,
                    "score": 0.9,
                    "attempts": True,
                    "source_photo_audit": "skipped_identity_disabled",
                    "source_photo_count": 99,
                    "reason": "Line1\r\nLine2",
                }
            ),
            encoding="utf-8",
        )
        qc_sanitized = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_sanitized is not None
        assert qc_sanitized.attempts is None  # bool rejected
        assert qc_sanitized.source_photo_audit == "skipped_identity_disabled"
        assert qc_sanitized.source_photo_count == 0  # clamped to 0 when skipped
        assert "\n" not in qc_sanitized.reason and "\r" not in qc_sanitized.reason

        sidecar_path.write_text(
            json.dumps(
                {
                    "passed": True,
                    "score": 0.9,
                    "source_photo_audit": "applied",
                    "source_photo_count": 99,
                }
            ),
            encoding="utf-8",
        )
        qc_clamped = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_clamped is not None
        assert qc_clamped.source_photo_count == 4

        sidecar_path.write_text(
            json.dumps(
                {
                    "passed": True,
                    "score": 0.9,
                    "reason": "   \n\t  ",
                    "source_photo_audit": "unknown_evil_value",
                    "source_photo_count": 2,
                }
            ),
            encoding="utf-8",
        )
        qc_unknown = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_unknown is not None
        assert qc_unknown.reason == ""
        assert qc_unknown.source_photo_audit is None
        assert qc_unknown.source_photo_count == 0


def test_source_photo_audit_missing_character_match_triggers_retry_and_penalizes_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Omitted character_match=None with source photos fails closed, records reason, and retries."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Null Identity Score"}).json()["id"]
        proj = service.open_project(pid)
        lead = Character(name="Nova", appearance="Short dark hair.")
        manifest = Manifest(
            title="Null Identity Score",
            duration=4.0,
            fps=24,
            character=lead,
            characters={"lead": lead},
            shots=[],
            visual_bible=VisualBible(style="cinematic"),
        )
        proj.save_manifest(manifest)

        cand = _write_png(
            proj.reference_dir / "lead_seed_candidate_01.png", size=(512, 512), color=(20, 40, 60)
        )
        src = _write_png(tmp_path / "src.png", size=(128, 128))

        # 1. Single attempt without retry: character_match=None fails closed with penalized score
        #    and an explicit fallback reason when issues/summary are empty.
        null_llm = _StubVisionLLM(
            [
                VisionVerdict(
                    observed_summary="",
                    spec_match=0.96,
                    artifact_free=0.90,
                    character_match=None,
                )
            ]
        )
        best_single, passed_single, _ = service._audit_reference_candidates(
            proj,
            manifest,
            [cand],
            character_id="lead",
            layout="grid",
            judge=VisionJudge(null_llm),  # type: ignore[arg-type]
            source_photos=[src],
        )
        assert best_single == cand and passed_single is False
        qc_single = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_single is not None
        assert qc_single.passed is False
        assert qc_single.source_photo_audit == "applied"
        assert abs(qc_single.score - 0.62) < 1e-4  # (0.96 + 0.90 + 0.0) / 3
        assert "omitted" in qc_single.reason.lower()

        # 2. Retry flow: Attempt 2 with an actual identity score (0.65 -> avg 0.75) beats
        #    Attempt 1 whose character_match was omitted (avg 0.62), even though both fail < 0.70.
        retry_llm = _StubVisionLLM(
            [
                VisionVerdict(
                    observed_summary="",
                    spec_match=0.96,
                    artifact_free=0.90,
                    character_match=None,
                ),
                VisionVerdict(
                    observed_summary="",
                    spec_match=0.80,
                    artifact_free=0.80,
                    character_match=0.65,
                    issues=["Subtle cheekbone narrowing vs source photo."],
                ),
            ]
        )
        retry_calls = {"n": 0}

        def _retry_gen() -> list[Path]:
            retry_calls["n"] += 1
            _write_png(cand, size=(512, 512), color=(210, 180, 150))
            return [cand]

        best_retry, passed_retry, verdict_retry = service._audit_and_retry_reference_candidates(
            proj,
            manifest,
            [cand],
            character_id="lead",
            layout="grid",
            judge=VisionJudge(retry_llm),  # type: ignore[arg-type]
            source_photos=[src],
            retry_fn=_retry_gen,
        )
        assert retry_calls["n"] == 1
        assert best_retry == cand and passed_retry is False
        assert verdict_retry is not None and verdict_retry.character_match == 0.65
        with Image.open(cand) as img:
            assert img.getpixel((5, 5)) == (210, 180, 150)
        qc_retry = service._read_turnaround_qc_sidecar(proj, proj.rel(cand))
        assert qc_retry is not None
        assert qc_retry.attempts == 2
        assert abs(qc_retry.score - 0.75) < 1e-4
        assert "cheekbone" in qc_retry.reason.lower()
