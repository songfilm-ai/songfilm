# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for Batch 2 (#4 @Character injection, #5/#6 preview ref parity)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Character,
    Framing,
    Manifest,
    PropDesign,
    ReferenceSet,
    RetryStrategy,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
    WardrobeState,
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
    assert "Exactly 2 distinct performers in frame (Devon, Nadia" in compiled_two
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
