# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for Batch 2 (#4 @Character injection, #5/#6 preview ref parity)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mvdirector.comfy.workflow import WorkflowTemplate
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Character,
    FaceVisibilityMode,
    Framing,
    Manifest,
    ProjectMode,
    PropDesign,
    QCReport,
    ReferenceSet,
    RetryStrategy,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
    WardrobeState,
    update_shot_spec,
)

from songfilm_api import assistant as oss_assistant
from songfilm_api import service as oss_service
from songfilm_api.schemas import (
    ApplySuggestedFixRequest,
    ShotPromptUpdate,
    UpdatePromptsRequest,
)


def _write_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def _seed_band_project(client: Any) -> tuple[str, Path]:
    created = client.post(
        "/api/projects",
        json={"title": "Studio Ensemble", "demo_mode": True, "video_style": "lipsync"},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    project = oss_service.open_project(pid)

    chars: dict[str, Character] = {}
    for cid, name, app, wardrobe in [
        (
            "vocalist_a",
            "Nadia",
            "Woman with braided dark hair and silver hoop earrings",
            "ivory linen blazer over olive knit top",
        ),
        (
            "vocalist_b",
            "Devon",
            "Tall man with short fade haircut and rectangular eyeglasses",
            "burgundy corduroy overshirt over cream tee",
        ),
    ]:
        front_rel = f"assets/reference/{cid}/front.png"
        face_rel = f"assets/reference/{cid}/face.png"
        sheet_rel = f"assets/reference/{cid}/sheet.png"
        for rel in (front_rel, face_rel, sheet_rel):
            _write_png(project.path(rel))
        chars[cid] = Character(
            name=name,
            appearance=app,
            wardrobe=[WardrobeState(id="base", description=wardrobe)],
            references={
                "base": ReferenceSet(
                    sheet=sheet_rel,
                    panels={"front": front_rel, "face": face_rel},
                )
            },
        )

    plate_rel = "assets/plates/brick_studio.png"
    _write_png(project.path(plate_rel))
    prop_rel = "assets/props/condenser_mic.png"
    _write_png(project.path(prop_rel))
    still_rel = "assets/stills/s01_a1.png"
    _write_png(project.path(still_rel))

    # Install an autogrow multi-image workflow (image0..1 = chars, image7 = set, image8 = prop).
    wf_dir = project.root / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    graph: dict[str, Any] = {
        "1": {"class_type": "PromptNode", "inputs": {"prompt": ""}},
        "2": {"class_type": "NegNode", "inputs": {"prompt": ""}},
        "3": {"class_type": "Sampler", "inputs": {"seed": 0}},
        "10": {"class_type": "LoadImage", "inputs": {"image": ""}},
        "11": {"class_type": "LoadImage", "inputs": {"image": ""}},
        "17": {"class_type": "LoadImage", "inputs": {"image": ""}},
        "18": {"class_type": "LoadImage", "inputs": {"image": ""}},
        "50": {
            "class_type": "MultiImageGen",
            "inputs": {
                "images.image0": ["10", 0],
                "images.image1": ["11", 0],
                "images.image7": ["17", 0],
                "images.image8": ["18", 0],
            },
        },
        "99": {"class_type": "SaveImage", "inputs": {}},
    }
    (wf_dir / "still_auto.api.json").write_text(json.dumps(graph), "utf-8")
    (wf_dir / "still_auto.bindings.json").write_text(
        json.dumps(
            {
                "workflow": "still_auto.api.json",
                "inputs": {
                    "positive_prompt": [{"node": "1", "field": "prompt"}],
                    "negative_prompt": [{"node": "2", "field": "prompt"}],
                    "seed": [{"node": "3", "field": "seed"}],
                    "reference_image": [{"node": "10", "field": "image"}],
                    "reference_image_2": [{"node": "11", "field": "image"}],
                    "set_image": [{"node": "17", "field": "image"}],
                    "prop_image": [{"node": "18", "field": "image"}],
                },
                "required": ["positive_prompt", "seed"],
                "output": {"node": "99", "extensions": [".png"]},
                "profile": {
                    "prompt_dialect": {
                        "identity_anchor_mode": "minimal",
                        "reference_notation": "prose",
                    }
                },
            }
        ),
        "utf-8",
    )
    project.config.comfy.workflows["still"] = "still_auto.bindings.json"
    project.config.reference.closeup_face_panel = True
    oss_service._write_project_config(project.root, project.config)

    shots = [
        Shot(
            id="s01",
            index=0,
            start=0.0,
            end=4.0,
            audio_slice=AudioSlice(
                path="assets/audio/s01.wav", start=0.0, end=4.0, head_handle=0.0
            ),
            num_frames=97,
            type=ShotType.LIPSYNC,
            framing=Framing.CLOSE_UP,
            section="Chorus",
            intensity=0.8,
            setting="Brick Studio",
            lyrics="Keep the melody alive",
            characters=["vocalist_a"],
            singers=["vocalist_a"],
            props=["mic"],
            still_prompt="Nadia sings softly beside the condenser microphone.",
            motion_prompt="Nadia sings into the microphone.",
            still=AssetState(
                status=AssetStatus.PASSED,
                selected_attempt=1,
                attempts=[
                    Attempt(
                        number=1,
                        strategy=RetryStrategy.INITIAL,
                        seed=1,
                        prompt="seed",
                        path=still_rel,
                    )
                ],
            ),
        ),
        Shot(
            id="s02",
            index=1,
            start=4.0,
            end=8.0,
            audio_slice=AudioSlice(
                path="assets/audio/s02.wav", start=4.0, end=8.0, head_handle=0.0
            ),
            num_frames=97,
            type=ShotType.BROLL,
            framing=Framing.MEDIUM,
            section="Bridge",
            intensity=0.5,
            setting="Brick Studio",
            lyrics="We stand together in the glow",
            still_prompt="Empty studio corner bathed in amber lamp light.",
            motion_prompt="Slow subtle camera drift across empty room.",
        ),
    ]
    manifest = Manifest(
        title="Studio Ensemble",
        duration=8.0,
        fps=24,
        character=chars["vocalist_a"],
        characters=chars,
        visual_bible=VisualBible(
            concept="Acoustic loft session",
            style="35mm live-action film",
            palette="warm amber and brick",
            lighting="soft overhead tungsten",
            settings=[
                SetDesign(name="Brick Studio", description="Warm brick loft", plate=plate_rel)
            ],
            props=[
                PropDesign(
                    id="mic",
                    name="Condenser Mic",
                    description="chrome vocal microphone",
                    plate=prop_rel,
                )
            ],
        ),
        shots=shots,
    )
    project.save_manifest(manifest)
    oss_service._save_project_meta(
        pid,
        stage="stills_review",
        prompts_approved=True,
        still_approvals={"s01": "approved", "s02": "pending"},
    )
    return pid, project.root


def test_at_character_mentions_bind_cast_and_inject_appearance_wardrobe_and_count(
    client: Any,
) -> None:
    pid, _ = _seed_band_project(client)

    # 1. Solo frontal close-up with closeup_face_panel=True pairs face (Pic 1) + front (Pic 2).
    initial = oss_service.build_project_detail(pid)
    cu_compiled = initial.composed_prompts["s01"].composed_still_prompt
    assert "Picture 1 defines Nadia's close-up facial features" in cu_compiled
    assert "Picture 2 defines Nadia's appearance and wardrobe" in cu_compiled
    assert "Picture 3 defines the location environment" in cu_compiled

    # 2. Rewrite with @Devon and @Nadia via update_prompts strips '@' and binds both in order (#4)
    updated = oss_service.update_prompts(
        pid,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id="s01",
                    framing=Framing.MEDIUM,
                    still_prompt=(
                        "@Devon and @Nadia rehearse beside the condenser mic; "
                        "contact info@example.com stays untouched and @unknown stays literal."
                    ),
                )
            ]
        ),
    )
    assert updated.manifest is not None
    s01 = next(s for s in updated.manifest.shots if s.id == "s01")
    assert s01.characters == ["vocalist_b", "vocalist_a"]
    assert "@Devon" not in s01.still_prompt
    assert "@Nadia" not in s01.still_prompt
    assert "Devon and Nadia rehearse" in s01.still_prompt
    # Negative boundaries: emails and unknown @tokens are untouched
    assert "info@example.com" in s01.still_prompt
    assert "@unknown" in s01.still_prompt

    # Compiled preview reflects both characters' appearance + wardrobe + count + graph slot order.
    compiled_two = updated.composed_prompts["s01"].composed_still_prompt
    assert "Exactly 2 performers (Devon, Nadia" in compiled_two
    assert "rectangular eyeglasses" in compiled_two
    assert "burgundy corduroy overshirt" in compiled_two
    assert "braided dark hair" in compiled_two
    assert "ivory linen blazer" in compiled_two
    assert "Picture 1 defines Devon's appearance and wardrobe" in compiled_two
    assert "Picture 2 defines Nadia's appearance and wardrobe" in compiled_two
    assert "Picture 3 defines the location environment" in compiled_two
    assert "Picture 4 defines the hero prop (Condenser Mic)" in compiled_two

    # 3. Tagging @Nadia on a Mood (broll) shot via review_project_still switches broll -> lipsync.
    rev = oss_service.review_project_still(
        pid,
        "s02",
        decision="reject",
        note="bring singer in",
        prompt_override="@Nadia leans toward the warm tungsten lamp.",
        regenerate_now=False,
    )
    assert rev.manifest is not None
    s02 = next(s for s in rev.manifest.shots if s.id == "s02")
    assert s02.type is ShotType.LIPSYNC
    assert s02.characters == ["vocalist_a"]
    assert "@Nadia" not in s02.still_prompt
    assert "Nadia leans toward" in s02.still_prompt

    # 4. Assistant apply_shot_fix also resolves @char_id mentions cleanly
    fixed = oss_assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(
            shot_id="s02",
            still_prompt="@vocalist_b adjusts the boom stand beside @Nadia.",
            regenerate_now=False,
        ),
    )
    assert fixed.manifest is not None
    s02_after = next(s for s in fixed.manifest.shots if s.id == "s02")
    assert s02_after.characters == ["vocalist_b", "vocalist_a"]
    assert "Devon adjusts the boom stand beside Nadia." in s02_after.still_prompt


def test_at_mention_handles_solo_character_project_and_inpaint_append() -> None:
    solo_char = Character(
        name="Sora",
        appearance="Short jet-black bob haircut",
        wardrobe=[WardrobeState(id="base", description="cobalt wool coat")],
    )
    solo_shot = Shot(
        id="s01",
        index=0,
        start=0.0,
        end=4.0,
        audio_slice=AudioSlice(path="assets/audio/s01.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=97,
        type=ShotType.BROLL,
        framing=Framing.MEDIUM,
        section="Verse 1",
        intensity=0.5,
        setting="Hallway",
        lyrics="Footsteps echo down the corridor",
        still_prompt="Empty hallway.",
        motion_prompt="Slow push in.",
    )
    solo_manifest = Manifest(
        title="Solo Track",
        duration=4.0,
        fps=24,
        character=solo_char,
        characters={},
        visual_bible=VisualBible(settings=[SetDesign(name="Hallway", description="Dim hall")]),
        shots=[solo_shot],
    )
    cleaned, changed = oss_service._resolve_character_mentions_for_shot(
        solo_manifest, solo_shot, "@Sora turns toward the frosted glass window."
    )
    assert cleaned == "Sora turns toward the frosted glass window."
    assert changed is True
    assert solo_shot.type is ShotType.LIPSYNC
    assert solo_shot.characters == []

    # Inpaint append mode preserves existing shot cast while adding newly tagged performer
    duo_manifest = Manifest(
        title="Duo Track",
        duration=4.0,
        fps=24,
        character=solo_char,
        characters={
            "a": solo_char,
            "b": Character(name="Kai", appearance="Curly brown hair"),
        },
        visual_bible=VisualBible(settings=[SetDesign(name="Hallway", description="Dim hall")]),
        shots=[
            solo_shot.model_copy(
                update={"type": ShotType.PERFORMANCE, "characters": ["a"], "character": "a"}
            )
        ],
    )
    duo_shot = duo_manifest.shots[0]
    cleaned_edit, edit_changed = oss_service._resolve_character_mentions_for_shot(
        duo_manifest,
        duo_shot,
        "Add @Kai leaning against the door frame on the right.",
        explicit_characters=list(duo_shot.characters),
    )
    assert cleaned_edit == "Add Kai leaning against the door frame on the right."
    assert edit_changed is True
    assert duo_shot.characters == ["a", "b"]


def test_at_mention_adversarial_metachars_unicode_cap_and_instrumental_switch() -> None:
    import time

    from mvdirector.models import MAX_SIMULTANEOUS_MEMBERS

    chars: dict[str, Character] = {
        "c_short": Character(name="Al"),
        "c_mid": Character(name="Alex"),
        "c_long": Character(name="Alexander"),
        "c_regex": Character(name="Dr. (C++) [Lead]* $?"),
        "c_uni": Character(name="Élodie"),
        "c_jp": Character(name="田中"),
    }
    for i in range(44):
        chars[f"member_{i:02d}"] = Character(name=f"Performer {i} (V{i})")
    instrumental_broll = Shot(
        id="s01",
        index=0,
        start=0.0,
        end=4.0,
        audio_slice=AudioSlice(path="assets/audio/s01.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=97,
        type=ShotType.BROLL,
        framing=Framing.MEDIUM,
        section="Bridge",
        intensity=0.6,
        setting="Hall",
        lyrics="",  # no lyrics -> must switch broll -> PERFORMANCE (not LIPSYNC)
        still_prompt="Empty hall.",
        motion_prompt="Slow drift.",
    )
    manifest = Manifest(
        title="Ensemble QA",
        duration=4.0,
        fps=24,
        character=chars["c_long"],
        characters=chars,
        visual_bible=VisualBible(settings=[SetDesign(name="Hall", description="Bright hall")]),
        shots=[instrumental_broll],
    )
    text = (
        "@Alexander, @Alex's guitar, @Al, @Dr. (C++) [Lead]* $?, @Élodie, @田中, "
        "@member_00, and @member_01 share the stage; email alex@alex.com stays literal."
    )
    cleaned, changed = oss_service._resolve_character_mentions_for_shot(
        manifest, instrumental_broll, text
    )
    assert changed is True
    assert instrumental_broll.type is ShotType.PERFORMANCE
    assert "alex@alex.com" in cleaned
    assert "Alexander, Alex's guitar, Al, Dr. (C++) [Lead]* $?, Élodie, 田中" in cleaned
    assert len(instrumental_broll.characters) == MAX_SIMULTANEOUS_MEMBERS
    assert (
        instrumental_broll.characters[:6]
        == [
            "c_long",
            "c_mid",
            "c_short",
            "c_regex",
            "c_uni",
            "c_jp",
        ][:MAX_SIMULTANEOUS_MEMBERS]
    )

    # ReDoS guard: 50-character roster against 10KB adversarial '@' input finishes well under 250ms
    spam = ("@Alx @Alexand @Dr. (C++) [Lead " * 320) + " @Alex"
    t0 = time.perf_counter()
    cleaned_spam, _ = oss_service._resolve_character_mentions_for_shot(
        manifest, instrumental_broll.model_copy(deep=True), spam
    )
    assert (time.perf_counter() - t0) < 0.25
    assert cleaned_spam.endswith(" Alex")


def test_peer_review_batch2_video_style_mixed_cast_unicode_and_repair_rollback(
    client: Any, monkeypatch: Any
) -> None:
    """Regression suite for songfilm Batch 2 peer-review findings (B6, B8, H6, H7, M4)."""
    from mvdirector import api as mvd_api
    from mvdirector.models import VideoStyle

    pid, _ = _seed_band_project(client)

    # B6: NARRATIVE flips BROLL -> PERFORMANCE (never LIPSYNC); VISUAL never flips or binds;
    # explicit_type=BROLL is never silently overridden.
    proj = oss_service.open_project(pid)
    manifest = proj.load_manifest()
    s_broll = manifest.shot("s02")

    s_nar = s_broll.model_copy(deep=True)
    cleaned_nar, changed_nar = oss_service._resolve_character_mentions_for_shot(
        manifest, s_nar, "@Nadia enters quietly.", video_style=VideoStyle.NARRATIVE
    )
    assert changed_nar is True
    assert cleaned_nar == "Nadia enters quietly."
    assert s_nar.type is ShotType.PERFORMANCE
    assert s_nar.singers == []

    s_vis = s_broll.model_copy(deep=True)
    cleaned_vis, changed_vis = oss_service._resolve_character_mentions_for_shot(
        manifest, s_vis, "@Nadia enters quietly.", video_style=VideoStyle.VISUAL
    )
    assert changed_vis is False
    assert cleaned_vis == "@Nadia enters quietly."
    assert s_vis.type is ShotType.BROLL
    assert s_vis.characters == []

    s_exp = s_broll.model_copy(deep=True)
    _, changed_exp = oss_service._resolve_character_mentions_for_shot(
        manifest,
        s_exp,
        "@Nadia poster on the studio wall.",
        video_style=VideoStyle.LIPSYNC,
        explicit_type=ShotType.BROLL,
    )
    assert changed_exp is False
    assert s_exp.type is ShotType.BROLL
    assert s_exp.characters == []

    # B8: Mixed plain-name + @mention preserves still-named cast in prompt order,
    # while replacing cast no longer named in the rewrite.
    s_mixed = manifest.shot("s01").model_copy(deep=True)
    assert s_mixed.characters == ["vocalist_a"]
    cleaned_mixed, _ = oss_service._resolve_character_mentions_for_shot(
        manifest, s_mixed, "Nadia passes the microphone to @Devon."
    )
    assert cleaned_mixed == "Nadia passes the microphone to Devon."
    assert s_mixed.characters == ["vocalist_a", "vocalist_b"]

    s_replace = manifest.shot("s01").model_copy(deep=True)
    oss_service._resolve_character_mentions_for_shot(
        manifest, s_replace, "@Devon performs a solo verse."
    )
    assert s_replace.characters == ["vocalist_b"]

    # M4: Unicode boundary prevents @Élo matching inside @Éloïse or @田中 inside @田中さん,
    # and canonical cid takes precedence over another character's display name.
    u_chars = {
        "elo": Character(name="Élo"),
        "jp": Character(name="田中"),
        "a_cid": Character(name="b_cid"),
        "b_cid": Character(name="Real B"),
    }
    u_manifest = Manifest(
        title="Unicode Guard",
        duration=4.0,
        fps=24,
        character=u_chars["elo"],
        characters=u_chars,
        visual_bible=VisualBible(settings=[SetDesign(name="Stage", description="Stage")]),
        shots=[s_broll.model_copy(deep=True)],
    )
    u_shot = u_manifest.shots[0]
    u_cleaned, _ = oss_service._resolve_character_mentions_for_shot(
        u_manifest,
        u_shot,
        "@Éloïse and @田中さん walk past @b_cid.",
        video_style=VideoStyle.LIPSYNC,
    )
    assert "@Éloïse" in u_cleaned
    assert "@田中さん" in u_cleaned
    assert "Real B" in u_cleaned
    assert u_shot.characters == ["b_cid"]

    # H7: repair_project_still injects inline Visual Bible traits for newly added @Character
    # AND rolls back manifest mention bindings when repair fails with 0 new attempts.
    captured_instructions: list[str] = []

    def _failing_repair(_scoped: Any, _sid: str, **kwargs: Any) -> Any:
        captured_instructions.append(str(kwargs.get("instruction") or ""))
        raise RuntimeError("simulated repair failure")

    monkeypatch.setattr(mvd_api, "repair_still", _failing_repair)
    try:
        oss_service.repair_project_still(
            pid,
            "s01",
            instruction="Add @Devon standing on the right side.",
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("Expected RuntimeError from failing repair_still")

    assert len(captured_instructions) == 1
    assert "Devon" in captured_instructions[0]
    assert "rectangular eyeglasses" in captured_instructions[0]
    assert "burgundy corduroy overshirt" in captured_instructions[0]
    # Failed repair with 0 new attempts MUST revert s01.characters back to ["vocalist_a"]
    after_fail = oss_service.open_project(pid).load_manifest().shot("s01")
    assert after_fail.characters == ["vocalist_a"]

    # M4: Director Note @Character mention resolves in review_project_still (append mode)
    rev_note = oss_service.review_project_still(
        pid,
        "s01",
        decision="reject",
        note="Bring @Devon into frame on the right",
        regenerate_now=False,
    )
    assert rev_note.manifest is not None
    s01_after_note = next(s for s in rev_note.manifest.shots if s.id == "s01")
    assert s01_after_note.characters == ["vocalist_a", "vocalist_b"]
    assert "@Devon" not in (s01_after_note.still.director_note or "")
    assert "Bring Devon into frame" in (s01_after_note.still.director_note or "")


def test_r2_songfilm_batch2_hardening(
    client: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2 regressions: SF-B2 echoed characters, SF-H3 MIX/short-cid/Big-Al/legacy-char,
    SF-H4 0-attempt repair rollback & 2000-char cap & solo details, SF-H6 preview parity,
    SF-H7 review note not re-adding removed cast & assistant explicit_type."""
    from mvdirector import api as mvd_api
    from mvdirector.review.policy import MAX_REVIEW_NOTE_CHARS

    project_id, _ = _seed_band_project(client)

    # SF-B2: Echoed unchanged characters=["vocalist_a"] must NOT stop @Devon from replacing it
    upd_echo = oss_service.update_prompts(
        project_id,
        UpdatePromptsRequest(
            shots=[
                ShotPromptUpdate(
                    id="s01",
                    characters=["vocalist_a"],
                    still_prompt="Close-up of @Devon tuning a bass under warm tungsten light.",
                )
            ]
        ),
    )
    assert upd_echo.manifest is not None
    s01_echo = next(s for s in upd_echo.manifest.shots if s.id == "s01")
    assert s01_echo.characters == ["vocalist_b"]
    assert s01_echo.character == "vocalist_b"

    # SF-H7a: review_project_still with prompt_override + note mentioning removed cast must NOT
    # re-add the removed cast member while still stripping @ from note
    rev_replace = oss_service.review_project_still(
        project_id,
        "s01",
        decision="reject",
        prompt_override="Portrait of @Nadia beside the stage microphone.",
        note="Replace @Devon with @Nadia",
        regenerate_now=False,
    )
    assert rev_replace.manifest is not None
    s01_rep = next(s for s in rev_replace.manifest.shots if s.id == "s01")
    assert s01_rep.characters == ["vocalist_a"]
    assert "@" not in (s01_rep.review.note or "")
    assert "Replace Devon with Nadia" in (s01_rep.review.note or "")

    # SF-H3: ProjectMode.MIX no-op, cid="a" non-match, "@Big Al" masking, legacy shot.character
    proj = oss_service.open_project(project_id)
    m_h3 = proj.load_manifest()
    m_h3.characters["a"] = Character(name="Elena", appearance="Curly dark hair")
    m_h3.characters["al"] = Character(name="Al", appearance="Short faded buzzcut")
    m_h3.characters["big_al"] = Character(name="Big Al", appearance="Tall bass player with beard")

    sh_mix = m_h3.shot("s02").model_copy(deep=True)
    cleaned_mix, changed_mix = oss_service._resolve_character_mentions_for_shot(
        m_h3, sh_mix, "Add @Devon here", mode=ProjectMode.MIX
    )
    assert (
        cleaned_mix == "Add @Devon here" and changed_mix is False and sh_mix.type is ShotType.BROLL
    )

    sh_short_cid = m_h3.shot("s01").model_copy(deep=True)
    sh_short_cid.characters = ["a"]
    sh_short_cid.character = "a"
    _, _ = oss_service._resolve_character_mentions_for_shot(
        m_h3, sh_short_cid, "@Devon holds a brass horn."
    )
    assert sh_short_cid.characters == ["vocalist_b"]

    sh_big_al = m_h3.shot("s01").model_copy(deep=True)
    sh_big_al.characters = ["al"]
    sh_big_al.character = "al"
    cleaned_ba, _ = oss_service._resolve_character_mentions_for_shot(
        m_h3, sh_big_al, "@Big Al steps onto the dimly lit stage."
    )
    assert cleaned_ba == "Big Al steps onto the dimly lit stage."
    assert sh_big_al.characters == ["big_al"]

    sh_legacy = m_h3.shot("s01").model_copy(deep=True)
    sh_legacy.characters = []
    sh_legacy.character = "vocalist_a"
    sh_legacy.type = ShotType.LIPSYNC
    _, _ = oss_service._resolve_character_mentions_for_shot(
        m_h3, sh_legacy, "Nadia harmonizes with @Devon under warm lights."
    )
    assert sh_legacy.characters == ["vocalist_a", "vocalist_b"]

    # SF-H4a: repair_project_still 0-attempt normal return rolls back mention_diff cleanly
    # and caps injected Character details to <= MAX_REVIEW_NOTE_CHARS
    captured_inst: list[str] = []

    def _zero_attempt_repair(
        scoped_proj: Any,
        shot_id: str,
        *,
        instruction: str = "",
        **_kwargs: Any,
    ) -> Any:
        captured_inst.append(instruction)
        return SimpleNamespace(manifest=scoped_proj.load_manifest(), budget_message=None)

    with proj.edit_manifest() as ed_m:
        sh2 = ed_m.shot("s02")
        sh2.type = ShotType.BROLL
        sh2.characters = []
        sh2.character = None
        sh2.still.attempts = [
            Attempt(
                number=1,
                path="assets/stills/s02_001.png",
                prompt="Empty studio",
                seed=1,
                strategy=RetryStrategy.INITIAL,
                qc=QCReport(passed=True, score=0.9),
            )
        ]
        sh2.still.selected_attempt = 1
        sh2.still.status = AssetStatus.PASSED
        _write_png(proj.path("assets/stills/s02_001.png"))

    long_inst = ("Adjust warm spotlight carefully. " * 59) + "Add @Devon near window."
    assert 1950 < len(long_inst) < MAX_REVIEW_NOTE_CHARS
    with monkeypatch.context() as mp:
        mp.setattr(mvd_api, "repair_still", _zero_attempt_repair)
        oss_service.repair_project_still(project_id, "s02", instruction=long_inst)
    assert captured_inst and len(captured_inst[0]) <= MAX_REVIEW_NOTE_CHARS
    assert "(Character details:" in captured_inst[0]
    reverted_s02 = oss_service.open_project(project_id).load_manifest().shot("s02")
    assert reverted_s02.type is ShotType.BROLL
    assert reverted_s02.characters == []

    # SF-H7b: assistant.apply_shot_fix respects explicit shot_type=BROLL on @mention
    fix_res = oss_assistant.apply_shot_fix(
        project_id,
        ApplySuggestedFixRequest(
            shot_id="s02",
            still_prompt="Empty hallway where @Devon hung a coat.",
            shot_type=ShotType.BROLL,
            regenerate_now=False,
        ),
    )
    assert fix_res.manifest is not None
    s02_fixed = next(s for s in fix_res.manifest.shots if s.id == "s02")
    assert s02_fixed.type is ShotType.BROLL
    assert "@Devon" not in (s02_fixed.spec.still_scene if s02_fixed.spec else "")

    # SF-H6: _preview_bound_reference_pairs parity on WIDE multi-char & R2V hands_detail
    wf_dir = tmp_path / "wf_h6"
    wf_dir.mkdir(parents=True, exist_ok=True)
    h6_graph: dict[str, Any] = {
        "1": {"class_type": "PromptNode", "inputs": {"prompt": ""}},
        "2": {"class_type": "Sampler", "inputs": {"seed": 0}},
        "10": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
        "11": {"class_type": "LoadImage", "inputs": {"image": "b.png"}},
        "12": {"class_type": "LoadImage", "inputs": {"image": "bf.png"}},
        "17": {"class_type": "LoadImage", "inputs": {"image": "s.png"}},
        "30": {
            "class_type": "MultiImg",
            "inputs": {
                "images.image_1": ["10", 0],
                "images.image_2": ["11", 0],
                "images.image_3": ["12", 0],
                "images.image_4": ["17", 0],
            },
        },
        "99": {"class_type": "SaveImage", "inputs": {}},
    }
    (wf_dir / "h6.api.json").write_text(json.dumps(h6_graph), "utf-8")
    (wf_dir / "h6.bindings.json").write_text(
        json.dumps(
            {
                "workflow": "h6.api.json",
                "inputs": {
                    "positive_prompt": [{"node": "1", "field": "prompt"}],
                    "seed": [{"node": "2", "field": "seed"}],
                    "reference_image": [{"node": "10", "field": "image"}],
                    "reference_image_2": [{"node": "11", "field": "image"}],
                    "reference_image_2_face": [{"node": "12", "field": "image"}],
                    "set_image": [{"node": "17", "field": "image"}],
                },
                "required": ["positive_prompt", "seed"],
                "output": {"node": "99", "extensions": [".png"]},
            }
        ),
        "utf-8",
    )
    h6_tpl = WorkflowTemplate.load("h6", wf_dir / "h6.bindings.json")
    m_h6 = oss_service.open_project(project_id).load_manifest()
    # WIDE multi-char drops reference_image_2_face
    sh_wide = m_h6.shot("s01").model_copy(deep=True)
    sh_wide.characters = ["vocalist_a", "vocalist_b"]
    update_shot_spec(sh_wide, framing=Framing.WIDE, still_scene="Wide shot of Nadia and Devon.")
    wide_pairs = oss_service._preview_bound_reference_pairs(
        proj, m_h6, sh_wide, h6_tpl, plate_attached=True
    )
    assert not any(p == "reference_image_2_face" for p, _ in wide_pairs)
    # R2V hands_detail (require_primary_reference=False) omits portrait refs
    sh_hands = m_h6.shot("s01").model_copy(deep=True)
    sh_hands.type = ShotType.PERFORMANCE
    sh_hands.characters = ["vocalist_a"]
    update_shot_spec(
        sh_hands,
        framing=Framing.CLOSE_UP,
        face_visibility=FaceVisibilityMode.HANDS_DETAIL,
        still_scene="Extreme close-up of hands adjusting strings on a vintage guitar.",
    )
    hands_r2v_pairs = oss_service._preview_bound_reference_pairs(
        proj,
        m_h6,
        sh_hands,
        h6_tpl,
        plate_attached=False,
        require_primary_reference=False,
    )
    assert not any(p == "reference_image" for p, _ in hands_r2v_pairs)

    # SF-R3-H2: Legacy BROLL shot with stale shot.characters neither resurrects ghost cast
    # on append_only @mention nor skips Visual Bible trait injection in repair_project_still.
    stale_broll = m_h6.shot("s02").model_copy(deep=True)
    stale_broll.type = ShotType.BROLL
    stale_broll.characters = ["vocalist_a"]
    stale_broll.character = "vocalist_a"
    _, changed_sb = oss_service._resolve_character_mentions_for_shot(
        m_h6, stale_broll, "Add @Devon by the window", append_only=True
    )
    assert changed_sb is True
    assert stale_broll.characters == ["vocalist_b"]
    assert stale_broll.character == "vocalist_b"

    with proj.edit_manifest() as ed_m2:
        sh2_stale = ed_m2.shot("s02")
        sh2_stale.type = ShotType.BROLL
        sh2_stale.characters = ["vocalist_a"]
        sh2_stale.character = "vocalist_a"
        sh2_stale.still.attempts = [
            Attempt(
                number=1,
                path="assets/stills/s02_001.png",
                prompt="Empty studio",
                seed=1,
                strategy=RetryStrategy.INITIAL,
                qc=QCReport(passed=True, score=0.9),
            )
        ]
        sh2_stale.still.selected_attempt = 1
        sh2_stale.still.status = AssetStatus.PASSED

    captured_r3: list[str] = []

    def _cap_repair(scoped_proj: Any, shot_id: str, *, instruction: str = "", **_kw: Any) -> Any:
        captured_r3.append(instruction)
        return SimpleNamespace(manifest=scoped_proj.load_manifest(), budget_message=None)

    with monkeypatch.context() as mp:
        mp.setattr(mvd_api, "repair_still", _cap_repair)
        oss_service.repair_project_still(project_id, "s02", instruction="Add @Nadia by the window")
    assert captured_r3 and "(Character details:" in captured_r3[0]
    assert "braided dark hair" in captured_r3[0]

    # SF-R3-M2: repair_project_still with prompt_override + instruction mentioning removed cast
    # must NOT re-add removed cast, AND @cid expansion must stay <= MAX_REVIEW_NOTE_CHARS.
    with proj.edit_manifest() as ed_m3:
        ed_m3.characters["a"] = Character(
            name="Alexandra Montgomery-Vance",
            appearance="Tall vocalist with silver earrings",
        )
        sh1_m2 = ed_m3.shot("s01")
        sh1_m2.characters = ["vocalist_b"]
        sh1_m2.character = "vocalist_b"
        sh1_m2.still.attempts = [
            Attempt(
                number=1,
                path="assets/stills/s01_a1.png",
                prompt="Devon portrait",
                seed=1,
                strategy=RetryStrategy.INITIAL,
                qc=QCReport(passed=True, score=0.9),
            )
        ]
        sh1_m2.still.selected_attempt = 1
        sh1_m2.still.status = AssetStatus.PASSED

    captured_m2_chars: list[list[str]] = []
    captured_m2_inst: list[str] = []

    def _cap_repair_m2(scoped_proj: Any, shot_id: str, *, instruction: str = "", **_kw: Any) -> Any:
        captured_m2_chars.append(list(scoped_proj.load_manifest().shot(shot_id).characters))
        captured_m2_inst.append(instruction)
        return SimpleNamespace(manifest=scoped_proj.load_manifest(), budget_message=None)

    expand_inst = ("x" * 1990) + " @a @Devon"
    assert len(expand_inst) == MAX_REVIEW_NOTE_CHARS
    with monkeypatch.context() as mp:
        mp.setattr(mvd_api, "repair_still", _cap_repair_m2)
        oss_service.repair_project_still(
            project_id,
            "s01",
            instruction=expand_inst,
            prompt_override="Portrait of @Nadia beside the stage microphone.",
        )
    assert captured_m2_chars == [["vocalist_a"]]
    assert captured_m2_inst and len(captured_m2_inst[0]) <= MAX_REVIEW_NOTE_CHARS

    # SF-R3-M1: _compose_prompts_for_manifest drops stale plate_attached=True on tight inserts
    proj_m1 = oss_service.open_project(project_id)
    (proj_m1.root / "workflows").mkdir(parents=True, exist_ok=True)
    (proj_m1.root / "workflows" / "h6.api.json").write_text(json.dumps(h6_graph), "utf-8")
    (proj_m1.root / "workflows" / "h6.bindings.json").write_text(
        (wf_dir / "h6.bindings.json").read_text("utf-8"), "utf-8"
    )
    proj_m1.config.comfy.workflows["still"] = "h6.bindings.json"
    m_m1 = proj_m1.load_manifest()
    sh_insert = m_m1.shot("s01")
    sh_insert.type = ShotType.PERFORMANCE
    sh_insert.characters = ["vocalist_a"]
    sh_insert.setting = "Brick Studio"
    update_shot_spec(
        sh_insert,
        framing=Framing.CLOSE_UP,
        face_visibility=FaceVisibilityMode.HANDS_DETAIL,
        still_scene="Macro detail of hands strumming acoustic guitar strings.",
    )
    composed_m1 = oss_service._compose_prompts_for_manifest(proj_m1, m_m1)
    still_preview_m1 = composed_m1["s01"].composed_still_prompt
    assert "attached location plate defines" not in still_preview_m1.lower()


def test_r4_plain_override_note_binding_and_assistant_repair_mention_deferral(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SF-R4-M1 & SF-R4-M2 regressions:
    - Plain-text prompt_override (zero @mentions) does NOT suppress @Character binding from note
      in review_project_still or regenerate_project_shots_batch.
    - assistant.apply_shot_fix defers @mention resolution to repair_project_still on in-place
      repairs so Visual Bible traits are injected and replaced cast is not re-added.
    """
    from mvdirector import api as mvd_api

    project_id, _ = _seed_band_project(client)
    proj = oss_service.open_project(project_id)
    still_rel = "assets/stills/s01_a1.png"
    with proj.edit_manifest() as editable:
        sh0 = editable.shot("s01")
        sh0.type = ShotType.BROLL
        sh0.characters = []
        sh0.character = None
        sh0.lyrics = ""
        sh0.still.status = AssetStatus.PASSED
        sh0.still.selected_attempt = 1
        update_shot_spec(sh0, still_scene="Empty brick rehearsal room with sunlit floor.")

    # SF-R4-M1 (review_project_still): plain-text prompt_override + @Devon in note binds Devon
    # and promotes BROLL -> PERFORMANCE.
    oss_service.review_project_still(
        project_id,
        "s01",
        decision="reject",
        note="Bring @Devon into frame on the right.",
        prompt_override="Warm golden rim light across the brick rehearsal room.",
        regenerate_now=False,
        clear_director_note=False,
    )
    sh_rev = oss_service.open_project(project_id).load_manifest().shot("s01")
    assert sh_rev.type is ShotType.PERFORMANCE
    assert sh_rev.characters == ["vocalist_b"]
    assert sh_rev.still.director_note == "Bring Devon into frame on the right."
    assert sh_rev.still_prompt == "Warm golden rim light across the brick rehearsal room."

    # SF-R4-M1 (regenerate_project_shots_batch): plain-text prompt_override + @Nadia in note
    # appends vocalist_a onto existing cast [vocalist_b].
    with monkeypatch.context() as mp:
        mp.setattr(
            mvd_api,
            "generate",
            lambda p, *a, **kw: SimpleNamespace(manifest=p.load_manifest(), budget_message=None),
        )
        oss_service.regenerate_project_shots_batch(
            project_id,
            target="still",
            shot_ids=["s01"],
            notes_by_shot={"s01": "Add @Nadia singing beside the microphone."},
            prompt_overrides_by_shot={
                "s01": "Warm golden rim light in the brick studio with microphone stand."
            },
        )
    sh_batch = oss_service.open_project(project_id).load_manifest().shot("s01")
    assert sh_batch.characters == ["vocalist_b", "vocalist_a"]
    assert sh_batch.still.director_note == "Add Nadia singing beside the microphone."

    # SF-R4-M2 (assistant.apply_shot_fix with will_repair_still=True): replacing @Nadia with
    # @Devon injects Devon's Visual Bible details into repair instruction and does NOT re-add
    # Nadia from "Replace @Nadia with @Devon."
    with proj.edit_manifest() as editable:
        sh = editable.shot("s01")
        sh.type = ShotType.PERFORMANCE
        sh.characters = ["vocalist_a"]
        sh.character = "vocalist_a"
        sh.still.status = AssetStatus.PASSED
        sh.still.selected_attempt = 1
        update_shot_spec(sh, still_scene="Portrait of Nadia under amber studio lamps.")

    captured_repair_chars: list[list[str]] = []
    captured_repair_inst: list[str] = []
    captured_repair_override: list[str | None] = []

    def _fake_mvd_repair(
        scoped_proj: Any,
        sid: str,
        *,
        instruction: str = "",
        prompt_override: str | None = None,
        **kwargs: Any,
    ) -> Any:
        m = scoped_proj.load_manifest()
        s = m.shot(sid)
        captured_repair_chars.append(list(s.characters))
        captured_repair_inst.append(instruction)
        captured_repair_override.append(prompt_override)
        if prompt_override:
            update_shot_spec(s, still_scene=prompt_override)
        s.still.attempts.append(
            Attempt(
                number=len(s.still.attempts) + 1,
                strategy=RetryStrategy.REPAIR_STILL,
                seed=77,
                prompt=instruction,
                path=still_rel,
            )
        )
        scoped_proj.save_manifest(m)
        return SimpleNamespace(manifest=m, budget_message=None)

    with monkeypatch.context() as mp:
        mp.setattr(mvd_api, "repair_still", _fake_mvd_repair)
        oss_assistant.apply_shot_fix(
            project_id,
            ApplySuggestedFixRequest(
                shot_id="s01",
                target_asset="still",
                still_prompt="Close-up of @Devon leaning over the studio piano.",
                repair_instruction="Replace @Nadia with @Devon at the keyboard.",
                regenerate_now=True,
            ),
        )

    assert captured_repair_chars == [["vocalist_b"]]
    assert captured_repair_override == ["Close-up of Devon leaning over the studio piano."]
    assert len(captured_repair_inst) == 1
    assert "Replace Nadia with Devon at the keyboard." in captured_repair_inst[0]
    assert "Character details: Devon:" in captured_repair_inst[0]
    assert "short fade haircut" in captured_repair_inst[0]
    assert "Nadia:" not in captured_repair_inst[0]
    sh_after = oss_service.open_project(project_id).load_manifest().shot("s01")
    assert sh_after.characters == ["vocalist_b"]
    assert sh_after.still_prompt == "Close-up of Devon leaning over the studio piano."
