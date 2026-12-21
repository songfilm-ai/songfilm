# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for Batch 1 workflow & UX improvements (#1 max_broll_share, #2b approval preservation)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Character,
    Framing,
    Manifest,
    MouthStateMode,
    RetryStrategy,
    SetDesign,
    Shot,
    ShotSpec,
    ShotType,
    VisualBible,
    WardrobeState,
)

from songfilm_api import assistant, service
from songfilm_api.schemas import ApplySuggestedFixRequest


def _seed_project_with_approved_stills(client: TestClient) -> tuple[str, Path]:
    created = client.post("/api/projects", json={"title": "Batch1 Test Track", "demo_mode": True})
    assert created.status_code == 201
    project_id = created.json()["id"]
    project = service.open_project(project_id)

    still_rel_1 = "assets/stills/s001/attempt_001.png"
    still_rel_2 = "assets/stills/s002/attempt_001.png"
    still_rel_3 = "assets/stills/s003/attempt_001.png"
    for rel in (still_rel_1, still_rel_2, still_rel_3):
        p = project.path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x89PNG\r\n\x1a\n")

    manifest = Manifest(
        title="Batch1 Test Track",
        duration=12.0,
        fps=24,
        visual_bible=VisualBible(
            style="35mm film",
            settings=[SetDesign(name="Studio", description="Warm rehearsal studio")],
        ),
        character=Character(
            name="Alex",
            appearance="Short brown hair",
            wardrobe=[WardrobeState(id="base", description="Dark jacket")],
        ),
        shots=[
            Shot(
                id="s001",
                index=0,
                start=0.0,
                end=4.0,
                type=ShotType.PERFORMANCE,
                framing=Framing.MEDIUM_CLOSE,
                setting="Studio",
                lyrics="Opening line here",
                lock_mouth=True,
                still_prompt="Alex leans toward the microphone stand in the warm studio.",
                motion_prompt="Subtle sway in rhythm.",
                spec=ShotSpec(
                    framing=Framing.MEDIUM_CLOSE,
                    mouth_state=MouthStateMode.CLOSED,
                    still_scene="Alex leans toward the microphone stand in the warm studio.",
                    motion_action="Subtle sway in rhythm.",
                ),
                audio_slice=AudioSlice(
                    path="assets/audio_slices/s001.wav", start=0.0, end=4.0, head_handle=0.0
                ),
                num_frames=97,
                still=AssetState(
                    status=AssetStatus.PASSED,
                    selected_attempt=1,
                    attempts=[
                        Attempt(
                            number=1,
                            seed=11,
                            path=still_rel_1,
                            strategy=RetryStrategy.INITIAL,
                            prompt="seed",
                        )
                    ],
                ),
            ),
            Shot(
                id="s002",
                index=1,
                start=4.0,
                end=8.0,
                type=ShotType.LIPSYNC,
                framing=Framing.CLOSE_UP,
                setting="Studio",
                lyrics="Second line singing",
                lock_mouth=False,
                still_prompt="Close-up of Alex singing calmly under warm practical lamps.",
                motion_prompt="Singing into camera.",
                spec=ShotSpec(
                    framing=Framing.CLOSE_UP,
                    mouth_state=MouthStateMode.SINGING,
                    still_scene="Close-up of Alex singing calmly under warm practical lamps.",
                    motion_action="Singing into camera.",
                ),
                audio_slice=AudioSlice(
                    path="assets/audio_slices/s002.wav", start=4.0, end=8.0, head_handle=0.0
                ),
                num_frames=97,
                still=AssetState(
                    status=AssetStatus.PASSED,
                    selected_attempt=1,
                    attempts=[
                        Attempt(
                            number=1,
                            seed=22,
                            path=still_rel_2,
                            strategy=RetryStrategy.INITIAL,
                            prompt="seed",
                        )
                    ],
                ),
            ),
            Shot(
                id="s003",
                index=2,
                start=8.0,
                end=12.0,
                type=ShotType.BROLL,
                framing=Framing.MEDIUM,
                setting="Studio",
                lyrics="",
                still_prompt="Warm sunlit amplifier resting on a wooden studio floor.",
                motion_prompt="Slow dolly across the amplifier.",
                audio_slice=AudioSlice(
                    path="assets/audio_slices/s003.wav", start=8.0, end=12.0, head_handle=0.0
                ),
                num_frames=97,
                still=AssetState(
                    status=AssetStatus.PASSED,
                    selected_attempt=1,
                    attempts=[
                        Attempt(
                            number=1,
                            seed=33,
                            path=still_rel_3,
                            strategy=RetryStrategy.INITIAL,
                            prompt="seed",
                        )
                    ],
                ),
            ),
        ],
    )
    project.save_manifest(manifest)
    service._save_project_meta(
        project_id,
        stage="stills_review",
        prompts_approved=True,
        still_approvals={"s001": "approved", "s002": "approved", "s003": "approved"},
        video_approvals={"s001": "approved", "s002": "approved", "s003": "approved"},
    )
    return project_id, project.root


def test_performance_to_lipsync_preserves_still_approval_and_clears_lock_mouth(
    client: TestClient,
) -> None:
    project_id, _ = _seed_project_with_approved_stills(client)

    res = client.put(
        f"/api/projects/{project_id}/prompts",
        json={
            "shots": [
                {"id": "s001", "type": "lipsync"},
                {"id": "s002", "type": "performance"},
            ]
        },
    )
    assert res.status_code == 200
    body = res.json()
    # Both performance <-> lipsync transitions keep existing still approvals intact.
    assert body["still_approvals"]["s001"] == "approved"
    assert body["still_approvals"]["s002"] == "approved"
    # Video approvals reset because the video rendering mode changed.
    assert body["video_approvals"]["s001"] == "pending"
    assert body["video_approvals"]["s002"] == "pending"

    shots_by_id = {s["id"]: s for s in body["manifest"]["shots"]}
    assert shots_by_id["s001"]["type"] == "lipsync"
    assert shots_by_id["s001"]["lock_mouth"] is False
    assert shots_by_id["s001"]["spec"]["mouth_state"] is None
    assert shots_by_id["s002"]["type"] == "performance"
    assert shots_by_id["s002"]["spec"]["mouth_state"] is None


def test_assistant_apply_fix_preserves_still_approval_on_performance_to_lipsync(
    client: TestClient,
) -> None:
    project_id, _ = _seed_project_with_approved_stills(client)

    detail = assistant.apply_shot_fix(
        project_id,
        ApplySuggestedFixRequest(
            shot_id="s001",
            shot_type=ShotType.LIPSYNC,
            regenerate_now=False,
        ),
    )
    assert detail.still_approvals["s001"] == "approved"
    assert detail.video_approvals["s001"] == "pending"
    assert detail.manifest is not None
    shot = detail.manifest.shot("s001")
    assert shot.type is ShotType.LIPSYNC
    assert shot.lock_mouth is False


def test_broll_to_singer_and_singer_to_broll_reset_still_approval(
    client: TestClient,
) -> None:
    project_id, _ = _seed_project_with_approved_stills(client)

    res = client.put(
        f"/api/projects/{project_id}/prompts",
        json={
            "shots": [
                {"id": "s003", "type": "performance"},
                {"id": "s002", "type": "broll"},
            ]
        },
    )
    assert res.status_code == 200
    body = res.json()
    # Crossing broll <-> singer changes whether a performer is in the still, so approval resets.
    assert body["still_approvals"]["s003"] == "pending"
    assert body["still_approvals"]["s002"] == "pending"
    # Unedited shot stays approved.
    assert body["still_approvals"]["s001"] == "approved"


def test_max_broll_share_persists_across_text_patch_and_multipart_inputs(
    client: TestClient,
) -> None:
    created = client.post("/api/projects", json={"title": "No Cutaways Song", "demo_mode": True})
    assert created.status_code == 201
    project_id = created.json()["id"]
    assert created.json()["max_broll_share"] is None

    # Set max_broll_share=0.0 via PATCH /inputs
    res = client.patch(
        f"/api/projects/{project_id}/inputs",
        json={"max_broll_share": 0.0},
    )
    assert res.status_code == 200
    assert res.json()["max_broll_share"] == 0.0

    # Reject boolean coercion on max_broll_share
    bad = client.patch(
        f"/api/projects/{project_id}/inputs",
        json={"max_broll_share": False},
    )
    assert bad.status_code == 422

    # Clear back to null via multipart form
    cleared = client.post(
        f"/api/projects/{project_id}/inputs",
        data={"clear_max_broll_share": "true"},
    )
    assert cleared.status_code == 200
    assert cleared.json()["max_broll_share"] is None

    # Set via PUT /inputs/text
    put_res = client.put(
        f"/api/projects/{project_id}/inputs/text",
        json={
            "lyrics": "[Verse 1]\nKeep performers on camera",
            "music_style": "Live studio folk",
            "director_guidance": "",
            "max_broll_share": 0.0,
        },
    )
    assert put_res.status_code == 200
    assert put_res.json()["max_broll_share"] == 0.0

    # Multipart boundary checks: reject NaN, Inf, and out-of-range values
    for bad_val in ("nan", "inf", "-0.01", "1.01"):
        bad_form = client.post(
            f"/api/projects/{project_id}/inputs",
            data={"max_broll_share": bad_val},
        )
        assert bad_form.status_code == 422


def test_shot_decision_rejects_nul_bytes_in_prompt_override(client: TestClient) -> None:
    project_id, _ = _seed_project_with_approved_stills(client)
    res = client.post(
        f"/api/projects/{project_id}/stills/s001/review",
        json={
            "decision": "reject",
            "note": "clean note",
            "prompt_override": "Rewrite with\x00nul byte",
            "regenerate_now": False,
        },
    )
    assert res.status_code == 422


def test_shot_type_toggle_syncs_lock_mouth_and_singers(client: TestClient) -> None:
    project_id, _ = _seed_project_with_approved_stills(client)
    project = service.open_project(project_id)
    manifest = project.load_manifest()
    # Give s001 two characters and non-empty lyrics; give s002 singers + lyrics
    manifest.characters = {
        "a": Character(name="Aria", appearance="Dark hair"),
        "b": Character(name="Bram", appearance="Blond hair"),
    }
    manifest.shot("s001").characters = ["a", "b"]
    manifest.shot("s001").singers = []
    manifest.shot("s001").lyrics = "Harmonize together"
    manifest.shot("s002").characters = ["a"]
    manifest.shot("s002").singers = ["a"]
    manifest.shot("s002").lyrics = "Solo verse line"
    project.save_manifest(manifest)

    # s001 performance -> lipsync populates singers and unlocks mouth;
    # s002 lipsync -> performance clears singers and locks mouth (lyrics present)
    res = client.put(
        f"/api/projects/{project_id}/prompts",
        json={
            "shots": [
                {"id": "s001", "type": "lipsync"},
                {"id": "s002", "type": "performance"},
            ]
        },
    )
    assert res.status_code == 200, res.text
    shots = {s["id"]: s for s in res.json()["manifest"]["shots"]}
    assert shots["s001"]["singers"] == ["a", "b"]
    assert shots["s001"]["lock_mouth"] is False
    assert shots["s002"]["singers"] == []
    assert shots["s002"]["lock_mouth"] is True

    # Switching s001 lipsync -> broll clears singers and unlocks mouth
    res2 = client.put(
        f"/api/projects/{project_id}/prompts",
        json={"shots": [{"id": "s001", "type": "broll"}]},
    )
    assert res2.status_code == 200, res2.text
    s1_broll = next(s for s in res2.json()["manifest"]["shots"] if s["id"] == "s001")
    assert s1_broll["singers"] == []
    assert s1_broll["lock_mouth"] is False


def test_generate_project_stills_scoped_run_preserves_disjoint_concurrent_approvals(
    client: TestClient, monkeypatch: Any
) -> None:
    from mvdirector.api import GenerateResult

    project_id, _ = _seed_project_with_approved_stills(client)
    proj = service.open_project(project_id)

    def _fake_generate(project: Any, kind: Any, **kwargs: Any) -> GenerateResult:
        # Simulate Run A generating attempt #2 for s001 while concurrent Run B ALSO generated
        # attempt #2 for s002 AND the user already approved s002.
        m = project.load_manifest()
        s1 = m.shot("s001")
        s2 = m.shot("s002")
        s1.still.attempts.append(
            Attempt(
                number=2,
                strategy=RetryStrategy.NEW_SEED,
                seed=2,
                prompt="s1 a2",
                path=s1.still.attempts[0].path,
            )
        )
        s2.still.attempts.append(
            Attempt(
                number=2,
                strategy=RetryStrategy.NEW_SEED,
                seed=2,
                prompt="s2 a2",
                path=s2.still.attempts[0].path,
            )
        )
        project.save_manifest(m)
        return GenerateResult(project=project, manifest=m)

    monkeypatch.setattr(service.mvd_api, "generate", _fake_generate)
    detail = service.generate_project_stills(
        project_id, shot_ids=["s001"], draft=True, skip_preflight=True
    )
    # s001 was targeted -> reset to pending; s002 was NOT targeted -> stays approved!
    assert detail.still_approvals["s001"] == "pending"
    assert detail.still_approvals["s002"] == "approved"
    assert proj.load_manifest().shot("s002").still.attempts[-1].number == 2


def test_r2_batch_text_limits_mix_mode_guard_and_broll_to_lipsync_singers(
    client: TestClient,
) -> None:
    """R2 regressions: ENT-B1 (2000/4000 caps), SF-H5 (MIX rejects singer), SF-M8 (singers sync)."""
    import pytest
    from pydantic import ValidationError

    from songfilm_api.schemas import BatchRegenerateShotsRequest

    # ENT-B1: BatchRegenerateShotsRequest accepts ShotDecisionRequest-sized notes (<=2000) and
    # prompt overrides (<=4000) so offloaded single-shot reviews never crash with ValidationError.
    req_ok = BatchRegenerateShotsRequest(
        target="still",
        shot_ids=["s001"],
        notes_by_shot={"s001": "n" * 1800},
        prompt_overrides_by_shot={"s001": "p" * 3500},
    )
    assert req_ok.notes_by_shot is not None
    assert req_ok.prompt_overrides_by_shot is not None
    assert len(req_ok.notes_by_shot["s001"]) == 1800
    assert len(req_ok.prompt_overrides_by_shot["s001"]) == 3500
    with pytest.raises(ValidationError):
        BatchRegenerateShotsRequest(
            target="still",
            shot_ids=["s001"],
            notes_by_shot={"s001": "n" * 2001},
        )
    with pytest.raises(ValidationError):
        BatchRegenerateShotsRequest(
            target="still",
            shot_ids=["s001"],
            prompt_overrides_by_shot={"s001": "p" * 4001},
        )

    # SF-M8: Switching broll -> lipsync with characters in the SAME request populates singers
    project_id, _ = _seed_project_with_approved_stills(client)
    proj = service.open_project(project_id)
    with proj.edit_manifest() as m:
        m.characters = {
            "a": m.character,
            "b": m.character.model_copy(update={"name": "CoSinger"}),
        }
        s2 = m.shot("s002")
        s2.type = ShotType.BROLL
        s2.characters = []
        s2.singers = []
    res = client.put(
        f"/api/projects/{project_id}/prompts",
        json={"shots": [{"id": "s002", "type": "lipsync", "characters": ["a", "b"]}]},
    )
    assert res.status_code == 200, res.text
    s2_out = next(s for s in res.json()["manifest"]["shots"] if s["id"] == "s002")
    assert s2_out["type"] == "lipsync"
    assert s2_out["characters"] == ["a", "b"]
    assert s2_out["singers"] == ["a", "b"]

    # SF-R4-M3: Switching a shot to broll while echoing/sending characters must NOT re-write
    # characters back onto the broll shot (and sending non-empty characters on an existing broll
    # shot without changing type must also be ignored).
    res_broll = client.put(
        f"/api/projects/{project_id}/prompts",
        json={"shots": [{"id": "s002", "type": "broll", "characters": ["a", "b"]}]},
    )
    assert res_broll.status_code == 200, res_broll.text
    s2_broll = next(s for s in res_broll.json()["manifest"]["shots"] if s["id"] == "s002")
    assert s2_broll["type"] == "broll"
    assert s2_broll["characters"] == []
    assert s2_broll["character"] is None
    assert s2_broll["singers"] == []
    assert s2_broll["character_wardrobes"] == {}

    res_broll_again = client.put(
        f"/api/projects/{project_id}/prompts",
        json={"shots": [{"id": "s002", "characters": ["a"]}]},
    )
    assert res_broll_again.status_code == 200, res_broll_again.text
    s2_broll_again = next(
        s for s in res_broll_again.json()["manifest"]["shots"] if s["id"] == "s002"
    )
    assert s2_broll_again["type"] == "broll"
    assert s2_broll_again["characters"] == []
    assert s2_broll_again["character"] is None

    # SF-H5: ProjectMode.MIX rejects non-broll shot types even when video_style is lipsync
    from fastapi import HTTPException
    from mvdirector.models import ProjectMode, VideoStyle

    with pytest.raises(HTTPException) as exc_info:
        service.validate_shot_type_for_style(
            ShotType.LIPSYNC, VideoStyle.LIPSYNC, mode=ProjectMode.MIX
        )
    assert exc_info.value.status_code == 400
