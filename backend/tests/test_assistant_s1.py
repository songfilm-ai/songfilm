# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for S1: AI Co-Director forensic inspection, clean-slate rewrites,
reference/plate attachment, in-place repair routing, and Visual Bible rule extraction.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.models import Framing, ReferenceSet, SetDesign, ShotType
from PIL import Image

from songfilm_api import assistant, service


def _make_png(path: Any, color: tuple[int, int, int] = (40, 80, 120)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path)


def _planned_project_with_stills(client: TestClient) -> tuple[str, str]:
    created = client.post(
        "/api/projects",
        json={
            "title": "S1 Forensic Studio",
            "music_style": "Dark synth-pop, 118 BPM",
            "director_guidance": "Rainy neon rooftop performance",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan_res.status_code == 200, plan_res.text
    first_shot_id = plan_res.json()["manifest"]["shots"][0]["id"]
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills_res = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"shot_ids": [first_shot_id], "skip_preflight": True},
    )
    assert stills_res.status_code == 200, stills_res.text
    return pid, first_shot_id


def test_co_director_system_prompt_has_forensic_rubric_and_disciplines() -> None:
    prompt = assistant._CO_DIRECTOR_SYSTEM.lower()
    for expected in (
        "teeth collapse",
        "eyeline drift",
        "contact physics",
        "floating feet",
        "cloned crowds",
        "shadow pops",
        "porcelain skin",
        "chirality flips",
        "hallucinated handheld props",
        "clean-slate affirmative",
        "suggested_bible_rule",
        "repair_instruction",
        "strict guardrail",
    ):
        assert expected in prompt, f"Missing {expected!r} in _CO_DIRECTOR_SYSTEM"


def test_sanitize_bible_rule_strips_controls_trims_and_rejects_blank() -> None:
    assert assistant._sanitize_bible_rule(None) is None
    assert assistant._sanitize_bible_rule("   \n\t\r\x00\u202e  ") is None
    cleaned = assistant._sanitize_bible_rule(
        "  Render\tnatural\nmatte\x00\x07\x85\u202eskin   texture.\r\n"
    )
    assert cleaned == "Render natural matte skin texture."
    long_rule = "A" * 260
    trimmed = assistant._sanitize_bible_rule(long_rule)
    assert trimmed is not None
    assert len(trimmed) == 200


def test_build_content_blocks_attaches_locked_char_ref_and_set_plate_safely(
    client: TestClient,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)
    project = service.open_project(pid)

    ref_rel = "assets/reference/lead_sheet.png"
    plate_rel = "assets/plates/rooftop_plate.png"
    _make_png(project.root / ref_rel, (120, 40, 40))
    _make_png(project.root / plate_rel, (40, 120, 40))

    with project.edit_manifest() as manifest:
        manifest.visual_bible.rules = ["Keep motivated rim lighting across rooftop cuts."]
        shot = manifest.shot(shot_id)
        shot.type = ShotType.LIPSYNC
        shot.setting = "Neon Rooftop"
        manifest.visual_bible.settings = [
            SetDesign(name="Neon Rooftop", description="Wet neon rooftop", plate=plate_rel)
        ]
        lead = manifest.character_for(shot.character)
        lead.references[lead.reference_key(shot.wardrobe)] = ReferenceSet(sheet=ref_rel)

    manifest = project.load_manifest()
    shot = manifest.shot(shot_id)

    blocks = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=shot,
        history=[],
        user_message="Audit this shot for continuity.",
        inspect_media=True,
    )
    texts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
    images = [b for b in blocks if b.get("type") == "image"]
    joined = "\n".join(texts)

    assert "VISUAL BIBLE RULES: Keep motivated rim lighting across rooftop cuts." in joined
    assert "LOCKED CHARACTER REFERENCE SHEET" in joined
    assert "LOCKED SET PLATE FOR 'Neon Rooftop'" in joined
    assert f"GENERATED STILL IMAGE FOR {shot_id}" in joined
    # Ref sheet + set plate + generated still = 3 images
    assert len(images) == 3

    # B-roll shots (shows_singer=False) omit character ref sheet but still attach locked set plate
    with project.edit_manifest() as manifest:
        broll_shot = manifest.shot(shot_id)
        broll_shot.type = ShotType.BROLL
    manifest = project.load_manifest()
    broll_blocks = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=manifest.shot(shot_id),
        history=[],
        user_message="Inspect set continuity.",
        inspect_media=True,
    )
    broll_texts = "\n".join(b.get("text", "") for b in broll_blocks if b.get("type") == "text")
    assert "LOCKED CHARACTER REFERENCE SHEET" not in broll_texts
    assert "LOCKED SET PLATE FOR 'Neon Rooftop'" in broll_texts

    # Path traversal in manifest asset paths is safely ignored without raising
    with project.edit_manifest() as manifest:
        manifest.visual_bible.settings[0].plate = "../../etc/passwd"
        s0 = manifest.shot(shot_id)
        s0.type = ShotType.LIPSYNC
        lead = manifest.character_for(s0.character)
        lead.references[lead.reference_key(s0.wardrobe)] = ReferenceSet(sheet="/etc/passwd")
    manifest = project.load_manifest()
    safe_blocks = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=manifest.shot(shot_id),
        history=[],
        user_message="Inspect this shot.",
        inspect_media=True,
    )
    safe_texts = "\n".join(b.get("text", "") for b in safe_blocks if b.get("type") == "text")
    assert "LOCKED CHARACTER REFERENCE SHEET" not in safe_texts
    assert "LOCKED SET PLATE" not in safe_texts


def test_local_fallback_clean_slate_rewrite_and_forensic_tells(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)
    project = service.open_project(pid)

    # Seed a shot with previously stacked negative & warm lighting clauses
    with project.edit_manifest() as manifest:
        shot = manifest.shot(shot_id)
        shot.still_prompt = (
            "Lead vocalist on rainy neon rooftop. "
            "Warm golden-amber key light with soft glowing rim highlights. "
            "Don't make the skin plastic. Never add extra hands."
        )
        shot.motion_prompt = "Slow camera push-in. Avoid flicker. Don't turn away."
        shot.framing = Framing.MEDIUM

    # 1. Forensic skin defect with negative phrasing produces clean affirmative rewrite + bible rule
    res_skin = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": "Don't make her skin oily or plastic, avoid waxy skin and make it darker.",
            "shot_id": shot_id,
        },
    )
    assert res_skin.status_code == 200, res_skin.text
    fix = res_skin.json()["message"]["suggested_fix"]
    assert fix is not None
    still_lower = fix["still_prompt"].lower()
    motion_lower = fix["motion_prompt"].lower()
    for forbidden in ("don't", "do not", "never", "avoid"):
        assert forbidden not in still_lower, f"Negative phrase {forbidden!r} leaked into still"
        assert forbidden not in motion_lower, f"Negative phrase {forbidden!r} leaked into motion"
    # Warm lighting clause was replaced by moody lighting rather than stacked
    assert "warm golden-amber" not in still_lower
    assert "chiaroscuro" in still_lower
    assert "natural matte skin texture" in still_lower
    assert fix["suggested_bible_rule"] is not None
    assert "matte skin" in fix["suggested_bible_rule"].lower()
    assert len(fix["suggested_bible_rule"]) <= 200

    # 2. Save the suggested rule to Visual Bible via existing PATCH /bible
    bible_res = client.patch(
        f"/api/projects/{pid}/bible",
        json={"rules": [fix["suggested_bible_rule"]]},
    )
    assert bible_res.status_code == 200, bible_res.text
    assert fix["suggested_bible_rule"] in bible_res.json()["manifest"]["visual_bible"]["rules"]

    # 3. Forensic quick prompt audits AI tells without pasting the audit command into prompts
    res_audit = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": "Audit this clip for AI tells (teeth, eyelines, skin, hands, shadows)",
            "shot_id": shot_id,
        },
    )
    assert res_audit.status_code == 200, res_audit.text
    audit_fix = res_audit.json()["message"]["suggested_fix"]
    assert audit_fix is not None
    assert "audit this clip" not in audit_fix["still_prompt"].lower()
    assert "teeth" in audit_fix["still_prompt"].lower()
    assert "catchlights" in audit_fix["still_prompt"].lower()
    assert "contact shadows" in audit_fix["still_prompt"].lower()
    assert audit_fix["repair_instruction"] is not None
    # Skin rule is already in Visual Bible, so shadows rule is extracted instead
    assert audit_fix["suggested_bible_rule"] is not None
    assert "shadow" in audit_fix["suggested_bible_rule"].lower()

    # 4. Live LLM strict guardrail blocks medical/unrelated questions even with skin/teeth words
    class _MedicalRefusalLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            assert "STRICT GUARDRAIL:" in system
            return schema.model_validate(
                {
                    "on_topic": False,
                    "reply": "I only assist with music video direction and shot prompts.",
                    "suggested_fix": None,
                }
            )

    client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "llm_enabled": True})
    monkeypatch.setattr("songfilm_api.assistant.build_llm", lambda _cfg: _MedicalRefusalLLM())
    blocked = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Give me medical advice for dry skin and teeth"},
    )
    assert blocked.status_code == 200
    assert blocked.json()["on_topic"] is False
    assert blocked.json()["message"]["suggested_fix"] is None


def test_live_llm_sanitizes_bible_rule_and_persists_repair_instruction(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)

    class FakeForensicLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            assert "FORENSIC MULTI-TELL" in system
            return schema.model_validate(
                {
                    "on_topic": True,
                    "reply": "Detected waxy skin and a stray handheld mic in the foreground.",
                    "suggested_fix": {
                        "shot_id": shot_id,
                        "still_prompt": "Close-up of vocalist with natural matte skin texture.",
                        "motion_prompt": "Slow steady push-in with natural blinks.",
                        "target_asset": "still",
                        "rationale": "Cleared stray prop and restored pore texture.",
                        "suggested_bible_rule": (
                            "Keep\x00\u202e natural matte skin\nwith visible pores. " + ("x" * 240)
                        ),
                        "repair_instruction": (
                            "Remove\x07 the stray microphone from her right hand."
                        ),
                    },
                }
            )

    client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "llm_enabled": True})
    monkeypatch.setattr("songfilm_api.assistant.build_llm", lambda _cfg: FakeForensicLLM())

    res = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Audit this shot for tells", "shot_id": shot_id, "inspect_media": True},
    )
    assert res.status_code == 200, res.text
    fix = res.json()["message"]["suggested_fix"]
    assert fix is not None
    assert fix["suggested_bible_rule"] is not None
    assert len(fix["suggested_bible_rule"]) <= 200
    assert "\x00" not in fix["suggested_bible_rule"]
    assert "\u202e" not in fix["suggested_bible_rule"]
    assert "\n" not in fix["suggested_bible_rule"]
    assert fix["suggested_bible_rule"].startswith("Keep natural matte skin with visible pores.")
    assert fix["repair_instruction"] == "Remove the stray microphone from her right hand."

    # Verify persistence round-trip via GET /assistant/messages
    hist = client.get(f"/api/projects/{pid}/assistant/messages")
    assert hist.status_code == 200
    assistant_msgs = [m for m in hist.json() if m["role"] == "assistant"]
    last_fix = assistant_msgs[-1]["suggested_fix"]
    assert last_fix["suggested_bible_rule"] == fix["suggested_bible_rule"]
    assert last_fix["repair_instruction"] == fix["repair_instruction"]


def test_apply_shot_fix_routes_in_place_repair_and_preserves_redo_path(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)

    repair_calls: list[dict[str, Any]] = []
    review_calls: list[dict[str, Any]] = []

    def _fake_repair(
        project_id: str,
        shot_id: str,
        *,
        instruction: str = "",
        prompt_override: str | None = None,
        attempts: int | None = None,
        draft: bool = False,
    ) -> Any:
        repair_calls.append(
            {
                "project_id": project_id,
                "shot_id": shot_id,
                "instruction": instruction,
                "prompt_override": prompt_override,
            }
        )
        return service.build_project_detail(project_id)

    orig_review_still = service.review_project_still

    def _spy_review_still(*args: Any, **kwargs: Any) -> Any:
        review_calls.append(kwargs)
        return orig_review_still(*args, **kwargs)

    monkeypatch.setattr(service, "repair_project_still", _fake_repair)
    monkeypatch.setattr(service, "review_project_still", _spy_review_still)

    # 1. repair_instruction + target_asset="still" + regenerate_now=True -> repair_project_still
    res_repair = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={
            "shot_id": shot_id,
            "still_prompt": "Vocalist with natural five-fingered hands on neon rooftop.",
            "target_asset": "still",
            "regenerate_now": True,
            "repair_instruction": "Fix right hand fingers in place while preserving framing.",
        },
    )
    assert res_repair.status_code == 200, res_repair.text
    assert len(repair_calls) == 1
    assert repair_calls[0]["shot_id"] == shot_id
    assert "Fix right hand fingers" in repair_calls[0]["instruction"]
    assert len(review_calls) == 0

    # 2. Without repair_instruction -> existing review_project_still regenerate path
    res_redo = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={
            "shot_id": shot_id,
            "still_prompt": "Vocalist under moody blue rim lighting.",
            "target_asset": "still",
            "regenerate_now": True,
            "rationale": "Full restage.",
        },
    )
    assert res_redo.status_code == 200, res_redo.text
    assert len(repair_calls) == 1
    assert len(review_calls) == 1

    # 3. Validation rejects NUL bytes and oversized suggested_bible_rule
    bad_nul = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={"shot_id": shot_id, "repair_instruction": "Fix\x00hand"},
    )
    assert bad_nul.status_code == 422

    bad_len = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={"shot_id": shot_id, "suggested_bible_rule": "r" * 201},
    )
    assert bad_len.status_code == 422


def test_chat_clamps_oversized_llm_fix_and_handles_empty_shots_manifest(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)

    class OversizedLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            del system, content
            return schema.model_validate(
                {
                    "on_topic": True,
                    "reply": "Prepared an extensive prompt update.",
                    "suggested_fix": {
                        "shot_id": shot_id,
                        "still_prompt": "S" * 12_500,
                        "motion_prompt": "M" * 12_500,
                        "setting": "Neon\nRooftop\u202e " + ("X" * 250),
                        "target_asset": "prompt_only",
                        "rationale": "R" * 3_500,
                    },
                }
            )

    client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "llm_enabled": True})
    monkeypatch.setattr("songfilm_api.assistant.build_llm", lambda _cfg: OversizedLLM())

    # auto_apply=True must clamp fields instead of failing with HTTP 500 ValidationError
    res = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Rewrite this shot", "shot_id": shot_id, "auto_apply": True},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["applied"] is True
    fix = body["message"]["suggested_fix"]
    assert fix is not None
    assert len(fix["still_prompt"]) == 10_000
    assert len(fix["motion_prompt"]) == 10_000
    assert len(fix["setting"]) == 200
    assert "\n" not in fix["setting"]
    assert "\u202e" not in fix["setting"]
    assert len(fix["rationale"]) == 2000

    # Empty manifest.shots must not raise IndexError when LLM emits a suggested_fix
    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        manifest.shots = []

    empty_res = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Fix shot s999", "auto_apply": False},
    )
    assert empty_res.status_code == 200, empty_res.text
    assert empty_res.json()["message"]["suggested_fix"] is None


def test_build_content_blocks_handles_corrupt_images_and_falls_back_cleanly(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)
    project = service.open_project(pid)

    bad_sheet_rel = "assets/reference/bad_sheet.png"
    good_front_rel = "assets/reference/good_front.png"
    bad_plate_rel = "assets/plates/bad_plate.png"
    good_sheet_rel = "assets/plates/good_set_sheet.png"
    (project.root / bad_sheet_rel).parent.mkdir(parents=True, exist_ok=True)
    (project.root / bad_sheet_rel).write_bytes(b"corrupt")
    _make_png(project.root / good_front_rel, (180, 60, 60))
    (project.root / bad_plate_rel).parent.mkdir(parents=True, exist_ok=True)
    (project.root / bad_plate_rel).write_bytes(b"corrupt")
    _make_png(project.root / good_sheet_rel, (60, 180, 60))

    orig_image_block = assistant.image_block

    def _flaky_image_block(path: Any) -> Any:
        if "bad_" in str(path):
            raise ValueError("corrupt image")
        return orig_image_block(path)

    monkeypatch.setattr(assistant, "image_block", _flaky_image_block)

    with project.edit_manifest() as manifest:
        shot = manifest.shot(shot_id)
        shot.type = ShotType.LIPSYNC
        shot.setting = "Rainy Alley"
        manifest.visual_bible.settings = [
            SetDesign(
                name="Rainy Alley",
                description="Wet neon alley",
                plate=bad_plate_rel,
                sheet=good_sheet_rel,
            )
        ]
        lead = manifest.character_for(shot.character)
        lead.references[lead.reference_key(shot.wardrobe)] = ReferenceSet(
            sheet=bad_sheet_rel,
            panels={"front": good_front_rel},
        )

    manifest = project.load_manifest()
    blocks = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=manifest.shot(shot_id),
        history=[],
        user_message="Inspect continuity.",
        inspect_media=True,
    )
    texts = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    images = [b for b in blocks if b.get("type") == "image"]

    assert texts.count("LOCKED CHARACTER REFERENCE SHEET") == 1
    assert texts.count("LOCKED SET PLATE FOR 'Rainy Alley'") == 1
    # Fallback char front panel + fallback set sheet + generated still = 3 images
    assert len(images) == 3


def test_apply_shot_fix_validates_still_before_mutation_and_appends_bible_rule(
    client: TestClient,
) -> None:
    pid, first_shot_id = _planned_project_with_stills(client)
    project = service.open_project(pid)
    manifest = project.load_manifest()
    shot_without_still = next(s for s in manifest.shots if not s.still.attempts)
    original_prompt = shot_without_still.still_prompt

    # Repairing a shot with no generated still must fail 400 BEFORE mutating manifest.json
    res = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={
            "shot_id": shot_without_still.id,
            "still_prompt": "Should never be persisted on failed repair",
            "target_asset": "still",
            "regenerate_now": True,
            "repair_instruction": "Fix hand fingers in place.",
            "suggested_bible_rule": "Should never be appended either.",
        },
    )
    assert res.status_code == 400, res.text
    reloaded = project.load_manifest()
    assert reloaded.shot(shot_without_still.id).still_prompt == original_prompt
    assert "Should never be appended either." not in reloaded.visual_bible.rules

    # Applying a fix with suggested_bible_rule appends (sanitized & deduplicated) to Visual Bible
    ok = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={
            "shot_id": first_shot_id,
            "still_prompt": "Updated prompt with natural skin texture.",
            "suggested_bible_rule": "  Keep\nnatural\u202e matte skin texture. ",
        },
    )
    assert ok.status_code == 200, ok.text
    rules = ok.json()["manifest"]["visual_bible"]["rules"]
    assert "Keep natural matte skin texture." in rules
    count_before = len(rules)

    # Re-applying duplicate rule (case-insensitive, trailing period) does not duplicate
    dup = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={
            "shot_id": first_shot_id,
            "suggested_bible_rule": "keep natural matte skin texture",
        },
    )
    assert dup.status_code == 200, dup.text
    assert len(dup.json()["manifest"]["visual_bible"]["rules"]) == count_before


def test_bible_rules_only_patch_preserves_approvals_and_sanitizes_controls(
    client: TestClient,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)
    assert (
        client.post(
            f"/api/projects/{pid}/stills/{shot_id}/review",
            json={"decision": "approve"},
        ).status_code
        == 200
    )
    from mvdirector.models import AssetStatus, Attempt, QCReport, RetryStrategy

    proj = service.open_project(pid)
    with proj.edit_manifest() as manifest:
        sh = manifest.shot(shot_id)
        sh.video.attempts.append(
            Attempt(
                number=1,
                strategy=RetryStrategy.INITIAL,
                seed=1,
                prompt="motion",
                path=f"assets/videos/{shot_id}_001.mp4",
                qc=QCReport(passed=True, score=0.95),
            )
        )
        sh.video.status = AssetStatus.PASSED
        sh.video.selected_attempt = 1
        service._stamp_asset_approval_metadata(sh.video, sh.type)
    service._save_project_meta(
        pid,
        stage="videos_review",
        video_prompts_approved=True,
        video_approvals={shot_id: "approved"},
    )

    patch_res = client.patch(
        f"/api/projects/{pid}/bible",
        json={
            "rules": [
                "  Keep\tconsistent\nkey\x00\u202e lighting. ",
                "   \n\x00\u202e  ",
            ]
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    body = patch_res.json()
    assert body["manifest"]["visual_bible"]["rules"] == ["Keep consistent key lighting."]
    assert body["stage"] == "videos_review"
    assert body["still_approvals"][shot_id] == "approved"
    assert body["video_approvals"][shot_id] == "approved"


def test_local_fallback_sanitizes_direction_and_filters_mid_sentence_negatives(
    client: TestClient,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)
    project = service.open_project(pid)
    manifest = project.load_manifest()
    shot = manifest.shot(shot_id)

    reply_neg = assistant._synthesize_local_co_director_reply(
        manifest=manifest,
        shot=shot,
        user_message="Smooth camera push-in with no flicker and without extra props.",
    )
    assert reply_neg.suggested_fix is not None
    assert "with no flicker" not in (reply_neg.suggested_fix.still_prompt or "").lower()
    assert "without extra props" not in (reply_neg.suggested_fix.motion_prompt or "").lower()

    reply_ctrl = assistant._synthesize_local_co_director_reply(
        manifest=manifest,
        shot=shot,
        user_message="Change lighting to warm\namber\x00\u202eglow across the skyline",
    )
    assert reply_ctrl.suggested_fix is not None
    still_out = reply_ctrl.suggested_fix.still_prompt or ""
    assert "\x00" not in still_out
    assert "\u202e" not in still_out
    assert "\n" not in still_out


def test_local_lock_provider_times_out_with_project_locked() -> None:
    import threading

    from mvdirector.errors import ProjectLocked

    from songfilm_api.extensions import DEFAULT_REQUEST_CONTEXT, LocalLockProvider

    lp = LocalLockProvider(wait_timeout_seconds=0.1)
    held = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        with lp.acquire("proj_lock_timeout", DEFAULT_REQUEST_CONTEXT):
            held.set()
            release.wait(timeout=5.0)

    t = threading.Thread(target=_holder, daemon=True)
    t.start()
    try:
        assert held.wait(timeout=2.0)
        with (
            pytest.raises(ProjectLocked),
            lp.acquire("proj_lock_timeout", DEFAULT_REQUEST_CONTEXT),
        ):
            pass
    finally:
        release.set()
        t.join(timeout=2.0)


def test_auto_apply_defers_cleanly_while_build_is_active_or_locked(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mvdirector.errors import ProjectLocked

    pid, shot_id = _planned_project_with_stills(client)

    # 1. Fast path: tracked generation active -> defers without calling apply_shot_fix
    called_apply = False

    def _spy_apply(*args: Any, **kwargs: Any) -> Any:
        nonlocal called_apply
        called_apply = True
        raise AssertionError("apply_shot_fix should not be called while project is busy")

    monkeypatch.setattr(assistant, "apply_shot_fix", _spy_apply)
    with service._track_live_progress(
        pid, operation="videos", label="Generating video clips", total_items=4
    ):
        res_busy = client.post(
            f"/api/projects/{pid}/assistant/chat",
            json={"message": "Make this shot warmer", "shot_id": shot_id, "auto_apply": True},
        )
    assert res_busy.status_code == 200, res_busy.text
    body_busy = res_busy.json()
    assert body_busy["applied"] is False
    assert called_apply is False
    assert body_busy["message"]["suggested_fix"] is not None
    assert "Build in progress" in body_busy["message"]["content"]

    # 2. Fallback path: remote replica holds lock -> ProjectLocked caught, reply still returned
    def _locked_apply(*args: Any, **kwargs: Any) -> Any:
        raise ProjectLocked("Another generation or render job is currently running.")

    monkeypatch.setattr(assistant, "apply_shot_fix", _locked_apply)
    res_locked = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Make this shot brighter", "shot_id": shot_id, "auto_apply": True},
    )
    assert res_locked.status_code == 200, res_locked.text
    body_locked = res_locked.json()
    assert body_locked["applied"] is False
    assert body_locked["message"]["suggested_fix"] is not None
    assert "Build in progress" in body_locked["message"]["content"]


def test_local_lock_provider_rejects_non_finite_timeout_and_handles_concurrent_stress() -> None:
    import math
    import threading

    from mvdirector.errors import ProjectLocked

    from songfilm_api.extensions import DEFAULT_REQUEST_CONTEXT, LocalLockProvider

    for bad_timeout in (float("inf"), float("-inf"), float("nan"), True, False):
        with pytest.raises(ValueError, match="finite"):
            LocalLockProvider(wait_timeout_seconds=bad_timeout)

    lp = LocalLockProvider(wait_timeout_seconds=0.08)

    # Same-thread re-entrancy succeeds without blocking
    with (
        lp.acquire("proj_reentrant", DEFAULT_REQUEST_CONTEXT),
        lp.acquire("proj_reentrant", DEFAULT_REQUEST_CONTEXT),
    ):
        pass

    # Concurrent burst on the same project fails fast with ProjectLocked; other projects unaffected
    held = threading.Event()
    release = threading.Event()
    locked_errors: list[BaseException] = []
    other_project_ok = threading.Event()
    err_lock = threading.Lock()

    def _holder() -> None:
        with lp.acquire("proj_stress", DEFAULT_REQUEST_CONTEXT):
            held.set()
            release.wait(timeout=5.0)

    def _contender() -> None:
        try:
            with lp.acquire("proj_stress", DEFAULT_REQUEST_CONTEXT):
                pass
        except BaseException as exc:
            with err_lock:
                locked_errors.append(exc)

    def _other_project() -> None:
        with lp.acquire("proj_independent", DEFAULT_REQUEST_CONTEXT):
            other_project_ok.set()

    holder = threading.Thread(target=_holder, daemon=True)
    holder.start()
    try:
        assert held.wait(timeout=2.0)
        other = threading.Thread(target=_other_project, daemon=True)
        other.start()
        assert other_project_ok.wait(timeout=2.0)
        other.join(timeout=2.0)

        contenders = [threading.Thread(target=_contender, daemon=True) for _ in range(12)]
        for t in contenders:
            t.start()
        for t in contenders:
            t.join(timeout=3.0)
            assert not t.is_alive()

        assert len(locked_errors) == 12
        assert all(isinstance(e, ProjectLocked) for e in locked_errors)
    finally:
        release.set()
        holder.join(timeout=2.0)

    # Lock is cleanly reusable after holder releases
    with lp.acquire("proj_stress", DEFAULT_REQUEST_CONTEXT):
        pass
    lp.release_project("proj_stress", DEFAULT_REQUEST_CONTEXT)
    assert math.isfinite(lp._wait_timeout_seconds)


def test_is_project_busy_and_format_job_exception_resilience(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    from fastapi import HTTPException

    # Hide any installed songfilm-enterprise sanitizer so the default formatting below is
    # deterministic: a ``None`` entry in sys.modules makes the optional import raise ImportError
    # (otherwise the result depends on the environment and on test order within a worker).
    monkeypatch.setitem(sys.modules, "songfilm_enterprise.support_errors", None)

    pid = "proj_busy_check"
    assert service.is_project_busy(pid) is False
    with (
        pytest.raises(RuntimeError, match="boom"),
        service._track_live_progress(pid, operation="stills", label="Generating", total_items=2),
    ):
        assert service.is_project_busy(pid) is True
        raise RuntimeError("boom")
    assert service.is_project_busy(pid) is False

    # HTTPException dict with message -> extracts message cleanly
    exc_dict = HTTPException(
        status_code=402,
        detail={"code": "teaser_gpu_cap_reached", "message": "  Unlock this song to continue.  "},
    )
    assert service._format_job_exception(exc_dict) == "Unlock this song to continue."

    # HTTPException dict without message -> JSON fallback
    exc_no_msg = HTTPException(status_code=400, detail={"code": "bad_input", "count": 3})
    assert '"bad_input"' in service._format_job_exception(exc_no_msg)

    # Plain string HTTPException and empty generic exception
    assert (
        service._format_job_exception(HTTPException(status_code=400, detail="Bad audio"))
        == "Bad audio"
    )
    assert service._format_job_exception(RuntimeError()) == "RuntimeError"

    # Optional enterprise sanitizer is used when available, and a crash inside it falls back safely
    fake_pkg = types.ModuleType("songfilm_enterprise")
    fake_mod = types.ModuleType("songfilm_enterprise.support_errors")

    def _ok_sanitizer(exc: BaseException) -> str | None:
        return "Friendly support error SF-GPU-402."

    fake_mod.sanitize_job_error = _ok_sanitizer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "songfilm_enterprise", fake_pkg)
    monkeypatch.setitem(sys.modules, "songfilm_enterprise.support_errors", fake_mod)
    assert (
        service._format_job_exception(RuntimeError("raw secret"))
        == "Friendly support error SF-GPU-402."
    )

    def _crashing_sanitizer(exc: BaseException) -> str | None:
        raise KeyError("unexpected sanitizer bug")

    fake_mod.sanitize_job_error = _crashing_sanitizer  # type: ignore[attr-defined]
    assert service._format_job_exception(RuntimeError("fallback msg")) == "fallback msg"


def test_build_content_blocks_places_recent_conversation_after_static_context_and_media(
    client: TestClient,
) -> None:
    """Static context and images precede chat history so multi-turn chats share a stable prefix."""
    from songfilm_api.schemas import ChatMessageOut

    pid, shot_id = _planned_project_with_stills(client)
    project = service.open_project(pid)
    manifest = project.load_manifest()
    shot = manifest.shot(shot_id)

    turn1 = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=shot,
        history=[],
        user_message="Audit this shot.",
        inspect_media=True,
    )
    history = [
        ChatMessageOut(
            id="m1",
            role="user",
            content="Audit this shot.",
            shot_id=shot_id,
            created_at="2026-01-01T00:00:00Z",
        ),
        ChatMessageOut(
            id="m2",
            role="assistant",
            content="Lighting looks clean; try tightening the framing.",
            shot_id=shot_id,
            created_at="2026-01-01T00:00:05Z",
        ),
    ]
    turn2 = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=shot,
        history=history,
        user_message="Rewrite it as a close-up.",
        inspect_media=True,
    )

    assert any(b.get("type") == "image" for b in turn1)
    assert turn2[-2]["type"] == "text"
    assert turn2[-2]["text"].startswith("RECENT CONVERSATION:\n")
    assert turn2[-1]["text"] == "DIRECTOR QUESTION / REQUEST:\nRewrite it as a close-up."
    # Every block before the dynamic conversation/question tail is identical across turns.
    assert turn1[:-1] == turn2[:-2]


def test_co_director_prefix_stays_immutable_across_shot_status_transitions(
    client: TestClient,
) -> None:
    """SHOT LIST OVERVIEW must stay byte-identical when shot asset statuses change."""
    from mvdirector.models import AssetStatus

    pid, shot_id = _planned_project_with_stills(client)
    project = service.open_project(pid)
    manifest = project.load_manifest()
    shot = manifest.shot(shot_id)
    marker = "\n\nFOCUSED SHOT SPECIFICATION:\n"

    before_blocks = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=shot,
        history=[],
        user_message="Inspect framing.",
        inspect_media=False,
    )
    prefix_before = before_blocks[0]["text"].split(marker, 1)[0]

    for s in manifest.shots:
        s.still.status = AssetStatus.EXHAUSTED
        s.video.status = AssetStatus.PASSED
    after_blocks = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=shot,
        history=[],
        user_message="Inspect framing.",
        inspect_media=False,
    )
    prefix_after = after_blocks[0]["text"].split(marker, 1)[0]

    assert prefix_before == prefix_after
    assert "still=" not in prefix_before and "video=" not in prefix_before
    assert "STILL STATE:" in after_blocks[0]["text"].split(marker, 1)[1]
    assert "2-4 sentences" in assistant._CO_DIRECTOR_SYSTEM
    assert "<= 120 words" in assistant._CO_DIRECTOR_SYSTEM


def test_co_director_history_bounds_verbose_replies_and_cross_shot_window(
    client: TestClient,
) -> None:
    """Long assistant essays are trimmed and switching shots narrows cross-shot history."""
    from songfilm_api.schemas import ChatMessageOut

    pid, shot_id = _planned_project_with_stills(client)
    project = service.open_project(pid)
    manifest = project.load_manifest()
    other_shot_id = next((s.id for s in manifest.shots if s.id != shot_id), "s999")
    shot = manifest.shot(shot_id)

    verbose_reply = "Detailed analysis sentence. " * 100
    same_shot_history = [
        ChatMessageOut(
            id=f"m{i}",
            role="user" if i % 2 == 0 else "assistant",
            content=f"Turn {i}" if i % 2 == 0 else verbose_reply,
            shot_id=shot_id,
            created_at=f"2026-01-01T00:00:0{i}Z",
        )
        for i in range(6)
    ]
    blocks_same = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=shot,
        history=same_shot_history,
        user_message="Tighten framing.",
        inspect_media=False,
    )
    hist_same = blocks_same[-2]["text"].removeprefix("RECENT CONVERSATION:\n").splitlines()
    assert len(hist_same) == 4
    assistant_lines = [line for line in hist_same if line.startswith("ASSISTANT: ")]
    assert assistant_lines and all(
        len(line.removeprefix("ASSISTANT: ")) <= assistant._MAX_HISTORY_ASSISTANT_CHARS
        and line.endswith("…")
        for line in assistant_lines
    )

    cross_shot_history = [
        ChatMessageOut(
            id=f"c{i}",
            role="user" if i % 2 == 0 else "assistant",
            content=f"Other shot turn {i}",
            shot_id=other_shot_id,
            created_at=f"2026-01-01T00:01:0{i}Z",
        )
        for i in range(6)
    ]
    blocks_cross = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=shot,
        history=cross_shot_history,
        user_message="Now inspect this shot.",
        inspect_media=False,
    )
    hist_cross = blocks_cross[-2]["text"].removeprefix("RECENT CONVERSATION:\n").splitlines()
    assert len(hist_cross) == 2


def test_batch_regenerate_shots_parallel_stills_videos_dedup_and_security(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batch regenerate runs one concurrent mvd_api.generate call and validates inputs strictly."""
    from mvdirector.models import AssetKind, AssetStatus

    pid, first_shot = _planned_project_with_stills(client)
    project = service.open_project(pid)
    manifest = project.load_manifest()
    shot_ids = [s.id for s in manifest.shots[:2]]
    assert len(shot_ids) == 2
    s1, s2 = shot_ids

    # Adversarial and boundary checks before any mutation
    assert (
        client.post(
            f"/api/projects/{pid}/shots/regenerate",
            json={"target": "still", "shot_ids": []},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{pid}/shots/regenerate",
            json={"target": "still", "shot_ids": [f"s{i:03d}" for i in range(201)]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{pid}/shots/regenerate",
            json={"target": "still", "shot_ids": ["../etc/passwd"]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{pid}/shots/regenerate",
            json={"target": "still", "shot_ids": [f"{s1}\x00"]},
        ).status_code
        == 422
    )
    # Unknown shot id fails atomically without mutating valid shot s1
    assert (
        client.post(
            f"/api/projects/{pid}/shots/regenerate",
            json={"target": "still", "shot_ids": [s1, "s999"]},
        ).status_code
        == 404
    )
    assert project.load_manifest().shot(s1).still.status is not AssetStatus.PENDING

    # Pre-reject s1 with regenerate_now=False; leave s2 non-pending so batch handles both cleanly.
    rej = client.post(
        f"/api/projects/{pid}/stills/{s1}/review",
        json={"decision": "reject", "note": "Fix framing.", "regenerate_now": False},
    )
    assert rej.status_code == 200
    s1_budget_before = project.load_manifest().shot(s1).still.attempts_allowed

    gen_calls: list[tuple[list[AssetKind], dict]] = []

    def _fake_generate(proj, assets, **kwargs):
        gen_calls.append((list(assets), dict(kwargs)))
        return proj.load_manifest()

    monkeypatch.setattr(service.mvd_api, "generate", _fake_generate)

    # Duplicate s1 is deduplicated preserving order; one parallel generate call runs for [s1, s2]
    resp = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={"target": "still", "shot_ids": [s1, s2, s1]},
    )
    assert resp.status_code == 200
    assert len(gen_calls) == 1
    assets, kwargs = gen_calls[0]
    assert assets == [AssetKind.STILL]
    assert kwargs["shots"] == [s1, s2]
    assert kwargs["max_concurrency"] == service.ENFORCED_COMFY_MAX_CONCURRENCY
    assert kwargs["skip_preflight"] is True
    # Pre-rejected s1 was NOT double-rejected
    assert project.load_manifest().shot(s1).still.attempts_allowed == s1_budget_before
    # Non-pending s2 was rejected to PENDING before generate
    assert project.load_manifest().shot(s2).still.status is AssetStatus.PENDING
    detail = resp.json()
    assert detail["still_approvals"][s1] == "pending"
    assert detail["still_approvals"][s2] == "pending"

    # Parallel video batch regeneration forwards draft flag and concurrency
    gen_calls.clear()
    v_resp = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={"target": "video", "shot_ids": [s2, s1, s2], "draft": True},
    )
    assert v_resp.status_code == 200
    assert len(gen_calls) == 1
    v_assets, v_kwargs = gen_calls[0]
    assert AssetKind.VIDEO in v_assets
    assert v_kwargs["shots"] == [s2, s1]
    assert v_kwargs["draft"] is True
    assert v_kwargs["max_concurrency"] == service.ENFORCED_COMFY_MAX_CONCURRENCY
    v_detail = v_resp.json()
    assert v_detail["video_approvals"][s1] == "pending"
    assert v_detail["video_approvals"][s2] == "pending"


def test_assistant_timestamps_strictly_order_user_before_assistant_and_avoid_orphans(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _planned_project_with_stills(client)

    res = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Describe how this shot looks right now.", "shot_id": shot_id},
    )
    assert res.status_code == 200, res.text
    msgs = client.get(f"/api/projects/{pid}/assistant/messages").json()
    assert len(msgs) == 2
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["created_at"] < msgs[1]["created_at"]

    # If auto_apply raises unexpectedly before persistence, neither row is orphaned in history.
    def _boom_apply(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("transient manifest write error")

    monkeypatch.setattr(assistant, "apply_shot_fix", _boom_apply)
    with pytest.raises(RuntimeError, match="transient manifest write error"):
        client.post(
            f"/api/projects/{pid}/assistant/chat",
            json={"message": "Make this shot warmer", "shot_id": shot_id, "auto_apply": True},
        )
    msgs_after = client.get(f"/api/projects/{pid}/assistant/messages").json()
    assert len(msgs_after) == 2
    assert [m["role"] for m in msgs_after] == ["user", "assistant"]


def test_utc_now_micros_handles_naive_offset_malformed_and_burst_monotonicity() -> None:
    """_utc_now_micros handles naive/malformed timestamps and stays monotonic under burst."""
    # Naive future timestamp must not raise TypeError and must advance monotonically.
    naive_future = "2099-01-01T00:00:00"
    nxt = assistant._utc_now_micros(after=naive_future)
    assert nxt > "2099-01-01T00:00:00+00:00"

    # Non-UTC offset is normalized to UTC cleanly.
    offset_future = "2099-01-01T05:00:00+05:00"
    nxt_off = assistant._utc_now_micros(after=offset_future)
    assert nxt_off > "2099-01-01T00:00:00+00:00"

    # Malformed string falls back cleanly to current UTC timestamp.
    fallback = assistant._utc_now_micros(after="not-a-timestamp")
    assert "+" in fallback or fallback.endswith("Z")

    # 1,000-call burst stays strictly increasing.
    prev = assistant._utc_now_micros()
    for _ in range(1000):
        cur = assistant._utc_now_micros(after=prev)
        assert cur > prev
        prev = cur
