# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for PR 3: auto-binding cast & singers when toggling a shot to lipsync."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Character,
    Framing,
    Manifest,
    RetryStrategy,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
)

from songfilm_api import assistant, service
from songfilm_api.config import Settings
from songfilm_api.main import create_app


def _make_manifest(
    *,
    still_prompt: str,
    motion_prompt: str = "Camera holds steady on the stage.",
    shot_type: ShotType = ShotType.BROLL,
    characters: list[str] | None = None,
    character: str | None = None,
    roster: dict[str, Character] | None = None,
    still_approved: bool = False,
) -> tuple[Manifest, Shot]:
    still_state = AssetState(attempts_allowed=3)
    if still_approved:
        still_state.status = AssetStatus.PASSED
        still_state.accepted_by_reviewer = True
        still_state.selected_attempt = 1
        still_state.attempts = [
            Attempt(
                number=1,
                strategy=RetryStrategy.INITIAL,
                seed=1,
                prompt=still_prompt,
                path="assets/stills/s01_01.png",
            )
        ]
    shot = Shot(
        id="s01",
        index=0,
        start=0.0,
        end=4.0,
        audio_slice=AudioSlice(path="audio/s01.wav", start=0.0, end=4.0, head_handle=0.0),
        num_frames=96,
        type=shot_type,
        framing=Framing.MEDIUM_CLOSE,
        section="Verse 1",
        setting="Velvet Stage",
        characters=list(characters or []),
        character=character,
        singers=[],
        still_prompt=still_prompt,
        motion_prompt=motion_prompt,
        still=still_state,
        video=AssetState(attempts_allowed=3),
    )
    manifest = Manifest(
        title="Signal Fire",
        duration=120.0,
        fps=24,
        characters=(
            roster
            if roster is not None
            else {
                "lead_a": Character(name="Aria", appearance="Silver blazer"),
                "lead_b": Character(name="Bram", appearance="Charcoal coat"),
                "lead_c": Character(name="Aria Vance", appearance="Crimson vest"),
            }
        ),
        visual_bible=VisualBible(
            concept="Acoustic trio set",
            style="35mm grain",
            palette="amber and slate",
            lighting="warm key",
            settings=[SetDesign(name="Velvet Stage", description="Curtained club stage")],
        ),
        shots=[shot],
    )
    return manifest, shot


def test_autobind_infers_mentioned_characters_in_order_and_respects_longest_name() -> None:
    manifest, shot = _make_manifest(
        still_prompt="Bram leans into the brass mic while Aria Vance stands beside him.",
        shot_type=ShotType.LIPSYNC,
    )
    changed = service._autobind_characters_on_singer_type_toggle(manifest, shot)
    assert changed is True
    assert shot.characters == ["lead_b", "lead_c"]
    assert shot.character == "lead_b"
    assert shot.singers == ["lead_b", "lead_c"]

    # Both "Aria Vance" and standalone "Aria" in the same prompt bind both distinct members.
    manifest_both, shot_both = _make_manifest(
        still_prompt="Aria Vance sings while Aria plays piano behind her.",
        shot_type=ShotType.LIPSYNC,
    )
    assert service._autobind_characters_on_singer_type_toggle(manifest_both, shot_both) is True
    assert shot_both.characters == ["lead_c", "lead_a"]
    assert shot_both.character == "lead_c"
    assert shot_both.singers == ["lead_c", "lead_a"]


def test_autobind_falls_back_to_primary_when_no_character_named_and_skips_broll() -> None:
    manifest, shot = _make_manifest(
        still_prompt="Performer sings an operatic aria under a single amber spotlight.",
        shot_type=ShotType.LIPSYNC,
        roster={
            "lead_a": Character(name="Rowan", appearance="Blue jacket"),
            "lead_b": Character(name="Amber", appearance="Green coat"),
            "lead_c": Character(name="Aria", appearance="Silver blazer"),
        },
    )
    # Lowercase common nouns ("aria", "amber") must not false-bind Amber/Aria;
    # falls back to primary.
    assert service._autobind_characters_on_singer_type_toggle(manifest, shot) is True
    assert shot.characters == ["lead_a"]
    assert shot.character == "lead_a"
    assert shot.singers == ["lead_a"]

    # Performance toggle binds character(s) without populating singers.
    manifest_def, perf_shot = _make_manifest(
        still_prompt="Bram adjusts his guitar strap near the amp.",
        shot_type=ShotType.PERFORMANCE,
    )
    assert service._autobind_characters_on_singer_type_toggle(manifest_def, perf_shot) is True
    assert perf_shot.characters == ["lead_b"]
    assert perf_shot.character == "lead_b"
    assert perf_shot.singers == []

    # B-roll never auto-binds characters.
    _, broll_shot = _make_manifest(
        still_prompt="Empty velvet stage with Bram's guitar case.",
        shot_type=ShotType.BROLL,
    )
    assert service._autobind_characters_on_singer_type_toggle(manifest_def, broll_shot) is False
    assert broll_shot.characters == []
    assert broll_shot.singers == []


def test_autobind_unicode_cjk_epithets_overrides_and_legacy_character() -> None:
    # 1. CJK / Kana / Hangul unspaced text + NFC/NFD accents + parenthetical display names.
    intl_roster = {
        "c_lead": Character(name="Rowan", appearance="Coat"),
        "c_jp": Character(name="美咲", appearance="Jacket"),
        "c_fr": Character(name="Élodie", appearance="Scarf"),
        "c_short": Character(name="Elo", appearance="Hat"),
        "c_epi": Character(name="Sia (Lead)", appearance="Suit"),
    }
    m_jp, s_jp = _make_manifest(
        still_prompt="美咲がステージで歌う", shot_type=ShotType.LIPSYNC, roster=intl_roster
    )
    assert service._autobind_characters_on_singer_type_toggle(m_jp, s_jp) is True
    assert s_jp.characters == ["c_jp"]

    # NFD accented text matches NFC "Élodie" and never falsely binds prefix "Elo".
    m_fr, s_fr = _make_manifest(
        still_prompt="E\u0301lodie sings beneath warm tungsten lights.",
        shot_type=ShotType.LIPSYNC,
        roster=intl_roster,
    )
    assert service._autobind_characters_on_singer_type_toggle(m_fr, s_fr) is True
    assert s_fr.characters == ["c_fr"]

    # Base name before parenthetical epithet ("Sia (Lead)" -> "Sia").
    m_epi, s_epi = _make_manifest(
        still_prompt="Sia steps up to the brass stand.",
        shot_type=ShotType.LIPSYNC,
        roster=intl_roster,
    )
    assert service._autobind_characters_on_singer_type_toggle(m_epi, s_epi) is True
    assert s_epi.characters == ["c_epi"]

    # 2. prompt_override shadows stale still_prompt so old cast is not leaked.
    m_ov, s_ov = _make_manifest(
        still_prompt="Aria stands by the window.",
        shot_type=ShotType.LIPSYNC,
    )
    s_ov.still.prompt_override = "Bram leans into the microphone."
    assert service._autobind_characters_on_singer_type_toggle(m_ov, s_ov) is True
    assert s_ov.characters == ["lead_b"]
    assert s_ov.singers == ["lead_b"]

    # 3. Legacy shot.character preserved when characters==[]; resynced when characters non-empty.
    m_leg, s_leg = _make_manifest(
        still_prompt="Performer sings under warm spotlights.",
        shot_type=ShotType.LIPSYNC,
        characters=[],
        character="lead_b",
    )
    assert service._autobind_characters_on_singer_type_toggle(m_leg, s_leg) is True
    assert s_leg.characters == ["lead_b"]
    assert s_leg.character == "lead_b"
    assert s_leg.singers == ["lead_b"]

    m_sync, s_sync = _make_manifest(
        still_prompt="Performer sings.",
        shot_type=ShotType.LIPSYNC,
        characters=["lead_b"],
        character=None,
    )
    assert service._autobind_characters_on_singer_type_toggle(m_sync, s_sync) is True
    assert s_sync.character == "lead_b"
    assert s_sync.singers == ["lead_b"]


def test_put_prompts_toggle_ordering_echoed_empty_cast_and_multi_singer(tmp_path: Path) -> None:
    """Composed HTTP PUT /api/projects/{id}/prompts covers ordering, echoed [], and multi-cast."""
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        created = tc.post("/api/projects", json={"title": "Signal Fire", "demo_mode": True})
        assert created.status_code == 201, created.text
        pid = created.json()["id"]
        proj_root = tmp_path / "data" / "projects" / pid
        from mvdirector.project import Project

        # Case 1: BROLL -> LIPSYNC + new still_prompt in the SAME PUT request.
        manifest, _ = _make_manifest(
            still_prompt="Empty dark velvet stage.",
            shot_type=ShotType.BROLL,
        )
        Project.open(proj_root).save_manifest(manifest)
        res = tc.put(
            f"/api/projects/{pid}/prompts",
            json={
                "shots": [
                    {
                        "id": "s01",
                        "type": "lipsync",
                        "still_prompt": "Bram sings softly by the upright piano.",
                    }
                ]
            },
        )
        assert res.status_code == 200, res.text
        s1 = Project.open(proj_root).load_manifest().shots[0]
        assert s1.type is ShotType.LIPSYNC
        assert s1.characters == ["lead_b"]
        assert s1.character == "lead_b"
        assert s1.singers == ["lead_b"]

        # Case 2: BROLL -> LIPSYNC with UI-echoed characters: [] + setting update still auto-binds.
        manifest2, _ = _make_manifest(
            still_prompt="Bram steps into the spotlight beside the microphone.",
            shot_type=ShotType.BROLL,
        )
        Project.open(proj_root).save_manifest(manifest2)
        res2 = tc.put(
            f"/api/projects/{pid}/prompts",
            json={
                "shots": [
                    {
                        "id": "s01",
                        "type": "lipsync",
                        "characters": [],
                        "setting": "Velvet Stage",
                    }
                ]
            },
        )
        assert res2.status_code == 200, res2.text
        s2 = Project.open(proj_root).load_manifest().shots[0]
        assert s2.characters == ["lead_b"]
        assert s2.character == "lead_b"
        assert s2.singers == ["lead_b"]

        # Case 3: PERFORMANCE (lead_b) -> LIPSYNC with multi-character update keeps ALL new singers.
        manifest3, _ = _make_manifest(
            still_prompt="Bram strums quietly.",
            shot_type=ShotType.PERFORMANCE,
            characters=["lead_b"],
            character="lead_b",
        )
        Project.open(proj_root).save_manifest(manifest3)
        res3 = tc.put(
            f"/api/projects/{pid}/prompts",
            json={
                "shots": [
                    {
                        "id": "s01",
                        "type": "lipsync",
                        "characters": ["lead_a", "lead_c"],
                    }
                ]
            },
        )
        assert res3.status_code == 200, res3.text
        s3 = Project.open(proj_root).load_manifest().shots[0]
        assert s3.characters == ["lead_a", "lead_c"]
        assert s3.character == "lead_a"
        assert s3.singers == ["lead_a", "lead_c"]

        # Case 4: PERFORMANCE (characters=[], approved still) -> LIPSYNC binds Bram and clears
        # stale still approval in project metadata since cast changed.
        manifest4, _ = _make_manifest(
            still_prompt="Bram leans into the spotlight.",
            shot_type=ShotType.PERFORMANCE,
            characters=[],
            character=None,
            still_approved=True,
        )
        Project.open(proj_root).save_manifest(manifest4)
        service._save_project_meta(pid, still_approvals={"s01": "approved"})
        res4 = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "type": "lipsync"}]},
        )
        assert res4.status_code == 200, res4.text
        s4 = Project.open(proj_root).load_manifest().shots[0]
        assert s4.characters == ["lead_b"]
        assert s4.singers == ["lead_b"]
        assert service.get_project_row(pid)["still_approvals"]["s01"] == "pending"


def test_assistant_apply_shot_fix_autobinds_and_respects_still_repair_text(tmp_path: Path) -> None:
    """Composed assistant.apply_shot_fix binds cast from updated prompt and invalidates still."""
    from mvdirector.project import Project

    from songfilm_api.schemas import ApplySuggestedFixRequest

    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        created = tc.post("/api/projects", json={"title": "Signal Fire", "demo_mode": True})
        assert created.status_code == 201, created.text
        pid = created.json()["id"]
        proj_root = tmp_path / "data" / "projects" / pid

        # Scenario A: BROLL -> LIPSYNC + new still_prompt (regenerate_now=False).
        manifest, _ = _make_manifest(
            still_prompt="Empty dark velvet stage.",
            shot_type=ShotType.BROLL,
        )
        Project.open(proj_root).save_manifest(manifest)
        assistant.apply_shot_fix(
            pid,
            ApplySuggestedFixRequest(
                shot_id="s01",
                shot_type=ShotType.LIPSYNC,
                still_prompt="Bram sings passionately into the mic.",
                regenerate_now=False,
            ),
        )
        s_a = Project.open(proj_root).load_manifest().shots[0]
        assert s_a.type is ShotType.LIPSYNC
        assert s_a.characters == ["lead_b"]
        assert s_a.character == "lead_b"
        assert s_a.singers == ["lead_b"]

        # Scenario B: PERFORMANCE (characters=[], approved still) -> LIPSYNC invalidates approval.
        manifest_b, _ = _make_manifest(
            still_prompt="Bram steps into the light.",
            shot_type=ShotType.PERFORMANCE,
            characters=[],
            character=None,
            still_approved=True,
        )
        Project.open(proj_root).save_manifest(manifest_b)
        service._save_project_meta(pid, still_approvals={"s01": "approved"})
        assistant.apply_shot_fix(
            pid,
            ApplySuggestedFixRequest(
                shot_id="s01",
                shot_type=ShotType.LIPSYNC,
                regenerate_now=False,
            ),
        )
        s_b = Project.open(proj_root).load_manifest().shots[0]
        assert s_b.characters == ["lead_b"]
        assert s_b.singers == ["lead_b"]
        assert service.get_project_row(pid)["still_approvals"]["s01"] == "pending"

        # Scenario C: will_repair_still=True passes cleaned_still into still_text_override.
        manifest_c, _ = _make_manifest(
            still_prompt="Empty dark velvet stage.",
            shot_type=ShotType.BROLL,
            still_approved=True,
        )
        Project.open(proj_root).save_manifest(manifest_c)
        repaired_calls: list[dict[str, object]] = []

        def _fake_repair(
            project_id: str,
            shot_id: str,
            *,
            instruction: str,
            prompt_override: str | None = None,
            **_kwargs: object,
        ) -> object:
            repaired_calls.append(
                {
                    "project_id": project_id,
                    "shot_id": shot_id,
                    "instruction": instruction,
                    "prompt_override": prompt_override,
                }
            )
            return service.build_project_detail(project_id)

        orig_repair = service.repair_project_still
        service.repair_project_still = _fake_repair  # type: ignore[assignment]
        try:
            assistant.apply_shot_fix(
                pid,
                ApplySuggestedFixRequest(
                    shot_id="s01",
                    shot_type=ShotType.LIPSYNC,
                    still_prompt="Bram leans into the mic on the velvet stage.",
                    repair_instruction="Place Bram singing at the microphone.",
                    target_asset="still",
                    regenerate_now=True,
                ),
            )
        finally:
            service.repair_project_still = orig_repair  # type: ignore[assignment]
        s_c = Project.open(proj_root).load_manifest().shots[0]
        assert s_c.characters == ["lead_b"]
        assert s_c.singers == ["lead_b"]
        assert len(repaired_calls) == 1


def test_broll_to_lipsync_toggle_normalizes_face_visibility_and_wide_framing() -> None:
    """Toggling a wide/face_visibility=none B-roll shot to LIPSYNC resets non-frontal
    face_visibility to FRONTAL and brings wide framing into lipsync_widest_framing."""
    from mvdirector.config import ProjectConfig
    from mvdirector.models import FaceVisibilityMode, update_shot_spec

    manifest, shot = _make_manifest(
        still_prompt="Empty sunlit harbor at dawn.",
        shot_type=ShotType.BROLL,
    )
    update_shot_spec(shot, framing=Framing.WIDE, face_visibility=FaceVisibilityMode.NONE)
    shot.type = ShotType.LIPSYNC

    cfg = ProjectConfig()
    changed = service._normalize_lipsync_singability_on_toggle(shot, cfg)
    assert changed is True
    assert shot.framing is cfg.planning.lipsync_widest_framing
    assert shot.spec is not None
    assert shot.spec.face_visibility is FaceVisibilityMode.FRONTAL

    # Explicit user framing is respected when supplied in the same request.
    update_shot_spec(shot, framing=Framing.WIDE, face_visibility=FaceVisibilityMode.REAR)
    changed_explicit = service._normalize_lipsync_singability_on_toggle(
        shot, cfg, explicit_framing=True, explicit_face_visibility=False
    )
    assert changed_explicit is True
    assert shot.framing is Framing.WIDE
    assert shot.spec.face_visibility is FaceVisibilityMode.FRONTAL


def test_video_attempt_budget_forwards_kind_when_supported() -> None:
    """_video_attempt_budget forwards kind=AssetKind.VIDEO when supported by mvdirector."""
    from mvdirector.models import AssetKind

    seen: list[tuple[float, object]] = []

    class _KindConfig:
        def attempt_budget(self, start: float, *, kind: object = None) -> int:
            seen.append((start, kind))
            return 2 if kind is AssetKind.VIDEO else 4

    class _LegacyConfig:
        def attempt_budget(self, start: float) -> int:
            seen.append((start, "legacy"))
            return 4

    assert service._video_attempt_budget(_KindConfig(), 12.0) == 2  # type: ignore[arg-type]
    assert service._video_attempt_budget(_LegacyConfig(), 12.0) == 4  # type: ignore[arg-type]
    assert seen == [(12.0, AssetKind.VIDEO), (12.0, "legacy")]


def test_approve_all_stills_persists_reviewer_approved_on_passed_stills(tmp_path: Path) -> None:
    """Approving QC-passed stills in Studio sets reviewer_approved=True on the manifest when
    supported by mvdirector, while preserving accepted_by_reviewer=False."""
    from mvdirector.models import AssetState, AssetStatus, Attempt, QCReport, RetryStrategy
    from mvdirector.project import Project

    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        created = tc.post("/api/projects", json={"title": "Harbor Lights", "demo_mode": True})
        assert created.status_code == 201, created.text
        pid = created.json()["id"]
        proj_root = tmp_path / "data" / "projects" / pid

        manifest, shot = _make_manifest(
            still_prompt="Aria at a vintage studio microphone.",
            shot_type=ShotType.LIPSYNC,
            characters=["lead_a"],
            still_approved=False,
        )
        shot.singers = ["lead_a"]
        shot.still = AssetState(
            status=AssetStatus.PASSED,
            selected_attempt=1,
            accepted_by_reviewer=False,
            attempts=[
                Attempt(
                    number=1,
                    strategy=RetryStrategy.INITIAL,
                    seed=1,
                    prompt=shot.still_prompt,
                    path="assets/stills/s01_01.png",
                    qc=QCReport(passed=True, score=0.92, checks=[]),
                )
            ],
        )
        Project.open(proj_root).save_manifest(manifest)
        service.approve_all_stills(pid)
        reloaded = Project.open(proj_root).load_manifest().shots[0]
        assert reloaded.still.accepted_by_reviewer is False
        if "reviewer_approved" in AssetState.model_fields:
            assert getattr(reloaded.still, "reviewer_approved", False) is True
        assert service.get_project_row(pid)["still_approvals"]["s01"] == "approved"


def test_shot_prompt_update_singers_validation_and_section_vocalist_sync(
    tmp_path: Path, monkeypatch
) -> None:
    """SF-18 cross-repo tests: ShotPromptUpdate.singers, solo-verse toggles, unison chorus/finale
    expansion, explicit overrides, stale singer cleanup, and unlabeled sections."""
    import pytest
    from mvdirector.models import MAX_SIMULTANEOUS_MEMBERS
    from mvdirector.project import Project
    from pydantic import ValidationError

    from songfilm_api.schemas import ShotPromptUpdate

    # 1. Schema validation on ShotPromptUpdate.singers mirrors characters validation.
    valid = ShotPromptUpdate(id="s01", singers=[" lead_a ", "lead_b", "lead_a"])
    assert valid.singers == ["lead_a", "lead_b"]
    assert ShotPromptUpdate(id="s01", singers=[]).singers == []
    for bad in (
        [""],
        ["../escape"],
        ["bad\x00id"],
        ["lead_a\n"],
        ["\tlead_a"],
        ["lead_a\r"],
        ["\x1flead_a"],
        ["lead\x7fa"],
        [f"m{i}" for i in range(MAX_SIMULTANEOUS_MEMBERS + 1)],
    ):
        with pytest.raises(ValidationError):
            ShotPromptUpdate(id="s01", singers=bad)
    with pytest.raises(ValidationError):
        ShotPromptUpdate(id="s01", characters=["lead_a\n"])

    trio_roster = {
        "lead_a": Character(name="Aria", appearance="Silver blazer"),
        "lead_b": Character(name="Bram", appearance="Charcoal coat"),
        "lead_c": Character(name="Claire", appearance="Emerald trench"),
    }

    # 2. Solo-verse toggles & @mention edits bind ONLY the declared section vocalist, not all cast.
    m_solo, s_solo = _make_manifest(
        still_prompt="Aria stands beside Bram under tungsten spotlights.",
        shot_type=ShotType.PERFORMANCE,
        characters=["lead_a", "lead_b"],
        character="lead_a",
        roster=trio_roster,
    )
    s_solo.section = "Verse 1: Aria"
    s_solo.type = ShotType.LIPSYNC
    assert service._autobind_characters_on_singer_type_toggle(m_solo, s_solo) is True
    assert s_solo.characters == ["lead_a", "lead_b"]
    assert s_solo.singers == ["lead_a"]

    # @mention on a solo verse binds both cast members visually but keeps singers aligned to Aria.
    m_at, s_at = _make_manifest(
        still_prompt="Aria stands under warm lamps.",
        shot_type=ShotType.LIPSYNC,
        characters=["lead_a"],
        character="lead_a",
        roster=trio_roster,
    )
    s_at.section = "Verse 1: Aria"
    s_at.singers = ["lead_a"]
    cleaned, changed = service._resolve_character_mentions_for_shot(
        m_at,
        s_at,
        "@lead_a sings softly while @lead_b listens in side profile.",
    )
    assert changed is True
    assert "@" not in cleaned
    assert s_at.characters == ["lead_a", "lead_b"]
    assert s_at.singers == ["lead_a"]

    # 3. Unison chorus/finale expansion on BROLL/PERFORMANCE -> LIPSYNC toggle (both modern
    #    mvdirector resolve_section_vocalists and legacy fallback).
    for unison_header in ("Final Chorus: Unison", "Chorus: All", "Final Chorus: Both"):
        m_uni, s_uni = _make_manifest(
            still_prompt="Warm spotlight over the stage.",
            shot_type=ShotType.PERFORMANCE,
            characters=["lead_a"],
            character="lead_a",
            roster=trio_roster,
        )
        s_uni.section = unison_header
        s_uni.type = ShotType.LIPSYNC
        assert service._autobind_characters_on_singer_type_toggle(m_uni, s_uni) is True
        assert s_uni.characters == ["lead_a", "lead_b", "lead_c"]
        assert s_uni.singers == ["lead_a", "lead_b", "lead_c"]

    # Verify legacy mvdirector fallback path (when resolve_section_vocalists is absent).
    from mvdirector.planning import planner as mvd_planner

    with monkeypatch.context() as mp:
        mp.delattr(mvd_planner, "resolve_section_vocalists", raising=False)
        for header in ("Final Chorus: Unison", "Final Chorus: Full Band + Horns"):
            m_leg, s_leg = _make_manifest(
                still_prompt="Stage lights swell.",
                shot_type=ShotType.BROLL,
                roster=trio_roster,
            )
            s_leg.section = header
            s_leg.type = ShotType.LIPSYNC
            assert service._autobind_characters_on_singer_type_toggle(m_leg, s_leg) is True
            assert s_leg.characters == ["lead_a", "lead_b", "lead_c"]
            assert s_leg.singers == ["lead_a", "lead_b", "lead_c"]

        # Instrumental/arrangement phrasing with "quartet"/"trio" must not false-match unison.
        m_inst, s_inst = _make_manifest(
            still_prompt="Aria steps toward the mic.",
            shot_type=ShotType.PERFORMANCE,
            characters=["lead_a"],
            character="lead_a",
            roster=trio_roster,
        )
        s_inst.section = "Bridge: String Quartet Swell"
        s_inst.type = ShotType.LIPSYNC
        assert service._autobind_characters_on_singer_type_toggle(m_inst, s_inst) is True
        assert s_inst.characters == ["lead_a"]
        assert s_inst.singers == ["lead_a"]

    # 4. Composed HTTP PUT /api/projects/{id}/prompts scenarios:
    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        created = tc.post("/api/projects", json={"title": "Trio Session", "demo_mode": True})
        assert created.status_code == 201, created.text
        pid = created.json()["id"]
        proj_root = tmp_path / "data" / "projects" / pid

        # 4a. Solo-verse stale singer cleanup on character edit: stale singers=["lead_b"] on
        #     "Verse 1: Aria" updates to ["lead_a"] when lead_a is added to characters.
        m_stale, s_stale = _make_manifest(
            still_prompt="Bram stands near the mic.",
            shot_type=ShotType.LIPSYNC,
            characters=["lead_b"],
            character="lead_b",
            roster=trio_roster,
        )
        s_stale.section = "Verse 1: Aria"
        s_stale.singers = ["lead_b"]
        Project.open(proj_root).save_manifest(m_stale)
        res_stale = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "characters": ["lead_a", "lead_b"]}]},
        )
        assert res_stale.status_code == 200, res_stale.text
        s_stale_after = Project.open(proj_root).load_manifest().shots[0]
        assert s_stale_after.characters == ["lead_a", "lead_b"]
        assert s_stale_after.singers == ["lead_a"]

        # 4b. Unison finale character edit expands stale 1-singer singers to full unison cast.
        m_fin, s_fin = _make_manifest(
            still_prompt="Aria leads the finale.",
            shot_type=ShotType.LIPSYNC,
            characters=["lead_a"],
            character="lead_a",
            roster=trio_roster,
        )
        s_fin.section = "Final Chorus: Unison"
        s_fin.singers = ["lead_a"]
        Project.open(proj_root).save_manifest(m_fin)
        res_fin = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "characters": ["lead_a", "lead_b", "lead_c"]}]},
        )
        assert res_fin.status_code == 200, res_fin.text
        s_fin_after = Project.open(proj_root).load_manifest().shots[0]
        assert s_fin_after.singers == ["lead_a", "lead_b", "lead_c"]

        # 4c. Explicit singers override takes precedence over section header & syncs cast.
        m_ov, s_ov = _make_manifest(
            still_prompt="Aria and Bram share the frame.",
            shot_type=ShotType.LIPSYNC,
            characters=["lead_a"],
            character="lead_a",
            roster=trio_roster,
        )
        s_ov.section = "Verse 1: Aria"
        s_ov.singers = ["lead_a"]
        Project.open(proj_root).save_manifest(m_ov)
        res_ov = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "singers": ["lead_b"]}]},
        )
        assert res_ov.status_code == 200, res_ov.text
        s_ov_after = Project.open(proj_root).load_manifest().shots[0]
        assert s_ov_after.singers == ["lead_b"]
        assert "lead_b" in s_ov_after.characters

        # 4d. Contradictory explicit characters + singers (both changed and unchanged characters),
        #     unknown singer ID, and >8-member cap overflow all reject cleanly with 400.
        res_conflict = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "characters": ["lead_a"], "singers": ["lead_b"]}]},
        )
        assert res_conflict.status_code == 400

        # Unchanged echoed characters=["lead_a", "lead_b"] + conflicting singers=["lead_c"] -> 400.
        res_conflict_unchanged = tc.put(
            f"/api/projects/{pid}/prompts",
            json={
                "shots": [{"id": "s01", "characters": ["lead_a", "lead_b"], "singers": ["lead_c"]}]
            },
        )
        assert res_conflict_unchanged.status_code == 400

        res_unknown = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "singers": ["ghost_member"]}]},
        )
        assert res_unknown.status_code == 400

        # Exceeding MAX_SIMULTANEOUS_MEMBERS when adding an unframed singer rejects with 400.
        extra_idx = MAX_SIMULTANEOUS_MEMBERS + 1
        oversized_roster = {
            f"m{i}": Character(name=f"Member {i}", appearance=f"Performer {i}")
            for i in range(1, extra_idx + 1)
        }
        m_cap, s_cap = _make_manifest(
            still_prompt="Ensemble on stage.",
            shot_type=ShotType.LIPSYNC,
            characters=[f"m{i}" for i in range(1, extra_idx)],
            character="m1",
            roster=oversized_roster,
        )
        s_cap.singers = ["m1"]
        Project.open(proj_root).save_manifest(m_cap)
        res_cap = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "singers": [f"m{extra_idx}"]}]},
        )
        assert res_cap.status_code == 400

        # BROLL -> LIPSYNC with explicit singers override must bind ONLY the requested singer
        # (never dragging section/unison cast in or tripping the frame cap).
        m_broll_ov, s_broll_ov = _make_manifest(
            still_prompt="Warm spotlight over the empty stage.",
            shot_type=ShotType.BROLL,
            roster=oversized_roster,
        )
        s_broll_ov.section = "Final Chorus: Unison"
        Project.open(proj_root).save_manifest(m_broll_ov)
        res_broll_ov = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "type": "lipsync", "singers": [f"m{extra_idx}"]}]},
        )
        assert res_broll_ov.status_code == 200, res_broll_ov.text
        s_broll_ov_after = Project.open(proj_root).load_manifest().shots[0]
        assert s_broll_ov_after.characters == [f"m{extra_idx}"]
        assert s_broll_ov_after.character == f"m{extra_idx}"
        assert s_broll_ov_after.singers == [f"m{extra_idx}"]

        # Explicit unchanged characters=["lead_a"] on a unison toggle must NOT expand cast.
        m_keep, s_keep = _make_manifest(
            still_prompt="Aria steps forward into the beam.",
            shot_type=ShotType.PERFORMANCE,
            characters=["lead_a"],
            character="lead_a",
            roster=trio_roster,
        )
        s_keep.section = "Final Chorus: Unison"
        Project.open(proj_root).save_manifest(m_keep)
        res_keep = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "type": "lipsync", "characters": ["lead_a"]}]},
        )
        assert res_keep.status_code == 200, res_keep.text
        s_keep_after = Project.open(proj_root).load_manifest().shots[0]
        assert s_keep_after.characters == ["lead_a"]
        assert s_keep_after.singers == ["lead_a"]

        # Legacy empty-roster manifest must still reject unknown singer IDs with 400, and
        # an existing LIPSYNC shot with explicit characters=[] + singers=["lead_a"] rejects 400.
        m_empty_roster, s_empty_roster = _make_manifest(
            still_prompt="Solo silhouette under stage haze.",
            shot_type=ShotType.LIPSYNC,
            roster={},
        )
        Project.open(proj_root).save_manifest(m_empty_roster)
        res_empty_roster = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "singers": ["ghost_member"]}]},
        )
        assert res_empty_roster.status_code == 400

        m_empty_cast, _ = _make_manifest(
            still_prompt="Stage lights glow.",
            shot_type=ShotType.LIPSYNC,
            characters=[],
            character=None,
            roster=trio_roster,
        )
        Project.open(proj_root).save_manifest(m_empty_cast)
        res_empty_cast = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "characters": [], "singers": ["lead_a"]}]},
        )
        assert res_empty_cast.status_code == 400

        # 4g. Full-manifest edit path (use_fast_shot_patch=False via base_plan_id + roster edit)
        #     persists explicit singers and re-syncs singers when a roster member is removed.
        m_full, s_full = _make_manifest(
            still_prompt="Aria and Bram share the mic.",
            shot_type=ShotType.LIPSYNC,
            characters=["lead_a", "lead_b"],
            character="lead_a",
            roster=trio_roster,
        )
        s_full.section = "Verse 1: Aria"
        s_full.singers = ["lead_a"]
        Project.open(proj_root).save_manifest(m_full)
        detail = tc.get(f"/api/projects/{pid}").json()
        res_full_ov = tc.put(
            f"/api/projects/{pid}/prompts",
            json={
                "base_plan_id": detail["plan_id"],
                "shots": [{"id": "s01", "singers": ["lead_b"]}],
            },
        )
        assert res_full_ov.status_code == 200, res_full_ov.text
        assert Project.open(proj_root).load_manifest().shots[0].singers == ["lead_b"]

        res_full_rm = tc.put(
            f"/api/projects/{pid}/prompts",
            json={
                "visual_bible": {
                    "characters": [
                        {
                            "id": "lead_a",
                            "name": "Aria",
                            "appearance": "Silver blazer",
                            "is_primary": True,
                        },
                        {
                            "id": "lead_c",
                            "name": "Claire",
                            "appearance": "Emerald trench",
                            "is_primary": False,
                        },
                    ]
                },
                "shots": [{"id": "s01", "singers": ["lead_b"]}],
            },
        )
        assert res_full_rm.status_code == 200, res_full_rm.text
        s_full_rm = Project.open(proj_root).load_manifest().shots[0]
        assert s_full_rm.characters == ["lead_a"]
        assert s_full_rm.singers == ["lead_a"]

        # 4e. Non-LIPSYNC toggle clears singers even if echoed in payload; toggling back to LIPSYNC
        #     with UI-echoed singers=[] still binds the section vocalist cleanly.
        m_echo, s_echo = _make_manifest(
            still_prompt="Aria stands beside Bram under tungsten spotlights.",
            shot_type=ShotType.PERFORMANCE,
            characters=["lead_a", "lead_b"],
            character="lead_a",
            roster=trio_roster,
        )
        s_echo.section = "Verse 1: Aria"
        Project.open(proj_root).save_manifest(m_echo)
        res_echo_toggle = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "type": "lipsync", "singers": []}]},
        )
        assert res_echo_toggle.status_code == 200, res_echo_toggle.text
        s_echo_after = Project.open(proj_root).load_manifest().shots[0]
        assert s_echo_after.singers == ["lead_a"]

        res_perf = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "type": "performance", "singers": ["lead_a"]}]},
        )
        assert res_perf.status_code == 200, res_perf.text
        s_perf_after = Project.open(proj_root).load_manifest().shots[0]
        assert s_perf_after.type is ShotType.PERFORMANCE
        assert s_perf_after.singers == []

        # 4f. Unlabeled section preserves multi-cast lipsync without fabricating a solo split.
        m_unlab, s_unlab = _make_manifest(
            still_prompt="Aria and Bram stand by the glowing amp.",
            shot_type=ShotType.PERFORMANCE,
            characters=["lead_a", "lead_b"],
            character="lead_a",
            roster=trio_roster,
        )
        s_unlab.section = "Verse 1"
        Project.open(proj_root).save_manifest(m_unlab)
        res_unlab = tc.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": "s01", "type": "lipsync"}]},
        )
        assert res_unlab.status_code == 200, res_unlab.text
        s_unlab_after = Project.open(proj_root).load_manifest().shots[0]
        assert s_unlab_after.characters == ["lead_a", "lead_b"]
        assert s_unlab_after.singers == ["lead_a", "lead_b"]
