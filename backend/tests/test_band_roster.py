# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for band/cast roster CRUD, multi-character Visual Bible sync, and shot pruning."""

from __future__ import annotations

from fastapi.testclient import TestClient
from mvdirector.models import ReferenceSet, ShotType

from songfilm_api import service


def _seed_planned_demo_project(client: TestClient) -> str:
    created = client.post("/api/projects", json={"title": "Band Roster Test", "demo_mode": True})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    loaded = client.post(f"/api/projects/{pid}/inputs/sample")
    assert loaded.status_code == 200, loaded.text
    planned = client.post(f"/api/projects/{pid}/plan", json={"video_style": "lipsync"})
    assert planned.status_code == 200, planned.text
    return pid


def test_character_roster_crud_preserves_refs_and_prunes_shot_bindings(client: TestClient) -> None:
    pid = _seed_planned_demo_project(client)
    proj = service.open_project(pid)

    # Seed a legacy solo character with a locked reference sheet (empty manifest.characters).
    with proj.edit_manifest() as manifest:
        manifest.characters = {}
        manifest.character.name = "Maya Lead"
        manifest.character.appearance = "Lead vocalist."
        manifest.character.references = {
            "base": ReferenceSet(sheet="assets/reference/lead_sheet.png", panels={})
        }

    # Adding a second band member materializes the legacy solo character and preserves her ref.
    res_add = client.post(
        f"/api/projects/{pid}/characters",
        json={
            "id": "guitarist",
            "name": "Guitarist",
            "appearance": "Denim jacket, sunburst guitar.",
            "invariants": "Silver ring.",
            "is_primary": False,
        },
    )
    assert res_add.status_code == 200, res_add.text
    chars = res_add.json()["manifest"]["characters"]
    assert list(chars.keys()) == ["maya_lead", "guitarist"]
    assert chars["maya_lead"]["references"]["base"]["sheet"] == "assets/reference/lead_sheet.png"
    assert chars["guitarist"]["name"] == "Guitarist"

    # Promoting guitarist to primary moves them first and updates manifest.character.
    res_promote = client.post(
        f"/api/projects/{pid}/characters",
        json={
            "id": "guitarist",
            "name": "Lead Guitarist",
            "appearance": "Denim jacket, sunburst guitar.",
            "invariants": "Silver ring.",
            "is_primary": True,
        },
    )
    assert res_promote.status_code == 200, res_promote.text
    promoted_manifest = res_promote.json()["manifest"]
    assert list(promoted_manifest["characters"].keys()) == ["guitarist", "maya_lead"]
    assert promoted_manifest["characters"]["guitarist"]["name"] == "Lead Guitarist"
    assert proj.load_manifest().character.name == "Lead Guitarist"

    # Bind guitarist to a singer shot, then delete guitarist -> shot bindings pruned cleanly.
    with proj.edit_manifest() as manifest:
        singer_shot = next(s for s in manifest.shots if s.type is ShotType.LIPSYNC)
        singer_shot.character = "guitarist"
        singer_shot.characters = ["guitarist", "maya_lead"]
        singer_shot.singers = ["guitarist"]
        target_shot_id = singer_shot.id

    res_del = client.delete(f"/api/projects/{pid}/characters/guitarist")
    assert res_del.status_code == 200, res_del.text
    after_del = res_del.json()["manifest"]
    assert list(after_del["characters"].keys()) == ["maya_lead"]
    updated_shot = next(s for s in after_del["shots"] if s["id"] == target_shot_id)
    assert updated_shot["character"] == "maya_lead"
    assert updated_shot["characters"] == ["maya_lead"]
    assert updated_shot["singers"] == ["maya_lead"]

    # Deleting the last remaining character is rejected.
    res_last = client.delete(f"/api/projects/{pid}/characters/maya_lead")
    assert res_last.status_code == 400

    # Invalid/traversal ID is rejected.
    res_bad = client.post(
        f"/api/projects/{pid}/characters",
        json={"id": "../escape", "name": "Bad", "appearance": "", "invariants": ""},
    )
    assert res_bad.status_code == 422


def test_visual_bible_updates_multi_member_roster_and_syncs_legacy_primary(
    client: TestClient,
) -> None:
    pid = _seed_planned_demo_project(client)
    proj = service.open_project(pid)

    with proj.edit_manifest() as manifest:
        manifest.characters["guitarist"] = manifest.character.model_copy(
            update={
                "name": "Guitarist",
                "appearance": "Old look",
                "references": {
                    "base": ReferenceSet(sheet="assets/reference/guitarist.png", panels={})
                },
            }
        )

    # Batch Visual Bible characters update preserves locked refs on existing members.
    res_batch = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "visual_bible": {
                "characters": [
                    {
                        "id": "lead_vocal",
                        "name": "Lead Vocal",
                        "appearance": "Matte skin, black coat.",
                        "invariants": "Gold hoops.",
                        "is_primary": True,
                    },
                    {
                        "id": "guitarist",
                        "name": "Rhythm Guitarist",
                        "appearance": "New leather vest.",
                        "invariants": "White strap.",
                        "is_primary": False,
                    },
                    {
                        "id": "drummer",
                        "name": "Drummer",
                        "appearance": "Short curls, vintage tee.",
                        "invariants": "Drumsticks.",
                        "is_primary": False,
                    },
                ]
            }
        },
    )
    assert res_batch.status_code == 200, res_batch.text
    chars = res_batch.json()["manifest"]["characters"]
    assert list(chars.keys()) == ["lead_vocal", "guitarist", "drummer"]
    assert chars["guitarist"]["name"] == "Rhythm Guitarist"
    assert chars["guitarist"]["references"]["base"]["sheet"] == "assets/reference/guitarist.png"

    # Legacy single-character update syncs back into manifest.characters[primary_id].
    res_legacy = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "visual_bible": {
                "character_name": "Lead Vocal Updated",
                "character_invariants": "Silver hoops.",
            }
        },
    )
    assert res_legacy.status_code == 200, res_legacy.text
    m = res_legacy.json()["manifest"]
    assert m["characters"]["lead_vocal"]["name"] == "Lead Vocal Updated"
    assert m["characters"]["lead_vocal"]["invariants"] == "Silver hoops."
    assert proj.load_manifest().character.name == "Lead Vocal Updated"


def test_legacy_solo_ref_preserved_when_new_member_promoted_to_primary(
    client: TestClient,
) -> None:
    pid = _seed_planned_demo_project(client)
    proj = service.open_project(pid)

    with proj.edit_manifest() as manifest:
        manifest.characters = {}
        manifest.character.name = "Maya Lead"
        manifest.character.appearance = "Lead vocalist."
        manifest.character.references = {
            "base": ReferenceSet(sheet="assets/reference/maya_only.png", panels={})
        }

    # Add guitarist as primary alongside maya_lead -> maya_lead MUST keep her locked ref!
    res = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "visual_bible": {
                "characters": [
                    {
                        "id": "maya_lead",
                        "name": "Maya Lead",
                        "appearance": "Lead vocalist.",
                        "is_primary": False,
                    },
                    {
                        "id": "guitarist",
                        "name": "Guitarist",
                        "appearance": "Leather jacket.",
                        "is_primary": True,
                    },
                ]
            }
        },
    )
    assert res.status_code == 200, res.text
    chars = res.json()["manifest"]["characters"]
    assert list(chars.keys()) == ["guitarist", "maya_lead"]
    assert chars["maya_lead"]["references"]["base"]["sheet"] == "assets/reference/maya_only.png"
    assert chars["guitarist"]["references"] == {}


def test_uppercase_character_ids_preserved_and_shot_pruning_invalidates_approvals(
    client: TestClient,
) -> None:
    pid = _seed_planned_demo_project(client)
    proj = service.open_project(pid)

    with proj.edit_manifest() as manifest:
        manifest.characters = {
            "LeadSinger": manifest.character.model_copy(
                update={
                    "name": "Lead Singer",
                    "references": {
                        "base": ReferenceSet(sheet="assets/reference/lead_upper.png", panels={})
                    },
                }
            ),
            "BassPlayer": manifest.character.model_copy(
                update={"name": "Bass Player", "references": {}}
            ),
        }
        singer_shot = next(s for s in manifest.shots if s.type is ShotType.LIPSYNC)
        singer_shot.character = "BassPlayer"
        singer_shot.characters = ["BassPlayer", "LeadSinger"]
        singer_shot.singers = ["BassPlayer", "LeadSinger"]
        singer_shot.character_wardrobes = {"BassPlayer": "base", "LeadSinger": "base"}
        singer_shot_id = singer_shot.id

        broll_shot = next(s for s in manifest.shots if s.type is ShotType.BROLL)
        broll_shot.character = "BassPlayer"
        broll_shot.characters = ["BassPlayer"]
        broll_shot_id = broll_shot.id

    # Mark approvals approved before delete to verify invalidation.
    service._save_project_meta(
        pid,
        still_approvals={singer_shot_id: "approved", broll_shot_id: "approved"},
        video_approvals={singer_shot_id: "approved", broll_shot_id: "approved"},
    )

    # Unbind BassPlayer from singer_shot via update_prompts -> singers/wardrobes pruned too.
    res_edit = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": singer_shot_id, "characters": ["LeadSinger"]}]},
    )
    assert res_edit.status_code == 200, res_edit.text
    edited_shot = next(s for s in res_edit.json()["manifest"]["shots"] if s["id"] == singer_shot_id)
    assert edited_shot["characters"] == ["LeadSinger"]
    assert edited_shot["singers"] == ["LeadSinger"]
    assert edited_shot["character_wardrobes"] == {"LeadSinger": "base"}

    # Re-approve broll_shot and delete BassPlayer (exact uppercase key).
    service._save_project_meta(
        pid,
        still_approvals={broll_shot_id: "approved"},
        video_approvals={broll_shot_id: "approved"},
    )
    res_del = client.delete(f"/api/projects/{pid}/characters/BassPlayer")
    assert res_del.status_code == 200, res_del.text
    after = res_del.json()
    assert list(after["manifest"]["characters"].keys()) == ["LeadSinger"]
    assert (
        after["manifest"]["characters"]["LeadSinger"]["references"]["base"]["sheet"]
        == "assets/reference/lead_upper.png"
    )
    pruned_broll = next(s for s in after["manifest"]["shots"] if s["id"] == broll_shot_id)
    assert pruned_broll["characters"] == []
    assert pruned_broll["character"] is None
    assert after["still_approvals"][broll_shot_id] == "pending"
    assert after["video_approvals"][broll_shot_id] == "pending"


def test_mix_mode_rejects_character_roster_endpoints(client: TestClient) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Mix Mode Project", "mode": "mix", "demo_mode": True},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    res_add = client.post(
        f"/api/projects/{pid}/characters",
        json={"id": "dj", "name": "DJ", "appearance": "", "invariants": ""},
    )
    assert res_add.status_code == 400
    res_del = client.delete(f"/api/projects/{pid}/characters/dj")
    assert res_del.status_code == 400


def _approve_everything(pid: str, stage: str = "videos_review") -> list[str]:
    from mvdirector.models import AssetStatus, Attempt, QCReport, RetryStrategy

    proj = service.open_project(pid)
    with proj.edit_manifest() as manifest:
        sids = [s.id for s in manifest.shots]
        for shot in manifest.shots:
            for state, rel in (
                (shot.still, f"assets/stills/{shot.id}_001.png"),
                (shot.video, f"assets/videos/{shot.id}_001.mp4"),
            ):
                if not state.attempts:
                    state.attempts.append(
                        Attempt(
                            number=1,
                            strategy=RetryStrategy.INITIAL,
                            seed=1,
                            prompt="prompt",
                            path=rel,
                            qc=QCReport(passed=True, score=0.95),
                        )
                    )
                state.status = AssetStatus.PASSED
                state.selected_attempt = state.attempts[-1].number
                service._stamp_asset_approval_metadata(state, shot.type)
    service._save_project_meta(
        pid,
        still_approvals=dict.fromkeys(sids, "approved"),
        video_approvals=dict.fromkeys(sids, "approved"),
        prompts_approved=True,
        video_prompts_approved=True,
        stage=stage,
    )
    return sids


def _member(cid: str, **kw: object) -> dict[str, object]:
    return {"id": cid, "name": cid.title(), "appearance": "", "invariants": "", **kw}


def test_upsert_look_change_invalidates_only_shots_rendering_that_member(
    client: TestClient,
) -> None:
    pid = _seed_planned_demo_project(client)
    added = client.post(f"/api/projects/{pid}/characters", json=_member("drummer"))
    assert added.status_code == 200, added.text
    proj = service.open_project(pid)
    with proj.edit_manifest() as manifest:
        primary_id = manifest.primary_character_id()
        assert primary_id is not None
        singer_shots = [s for s in manifest.shots if s.type.shows_singer]
        drum_shot = singer_shots[0]
        drum_shot.character = primary_id
        drum_shot.characters = [primary_id, "drummer"]
        solo_shot = singer_shots[1]
        solo_shot.character = primary_id
        solo_shot.characters = [primary_id]
    _approve_everything(pid)

    # Re-sending identical content is a no-op for approvals.
    stored = proj.load_manifest().characters["drummer"]
    same = client.post(
        f"/api/projects/{pid}/characters",
        json=_member("drummer", name=stored.name, appearance=stored.appearance),
    )
    assert same.status_code == 200
    assert same.json()["still_approvals"][drum_shot.id] == "approved"
    assert same.json()["stage"] == "videos_review"

    res = client.post(
        f"/api/projects/{pid}/characters",
        json=_member("drummer", appearance="Red mohawk, sleeveless denim."),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["still_approvals"][drum_shot.id] == "pending"
    assert body["video_approvals"][drum_shot.id] == "pending"
    assert body["still_approvals"][solo_shot.id] == "approved"
    assert body["video_prompts_approved"] is False
    assert body["stage"] in ("prompts_review", "stills_review")


def test_promoting_a_new_primary_invalidates_implicitly_bound_singer_shots(
    client: TestClient,
) -> None:
    pid = _seed_planned_demo_project(client)
    added = client.post(f"/api/projects/{pid}/characters", json=_member("drummer"))
    assert added.status_code == 200, added.text
    proj = service.open_project(pid)
    with proj.edit_manifest() as manifest:
        implicit = next(s for s in manifest.shots if s.type.shows_singer)
        implicit.character = None
        implicit.characters = []
        implicit.singers = []
    _approve_everything(pid)

    res = client.post(f"/api/projects/{pid}/characters", json=_member("drummer", is_primary=True))
    assert res.status_code == 200, res.text
    assert res.json()["still_approvals"][implicit.id] == "pending"

    # Deleting the (new) primary hands implicit shots to someone else: invalidate them too.
    _approve_everything(pid)
    res = client.delete(f"/api/projects/{pid}/characters/drummer")
    assert res.status_code == 200, res.text
    assert res.json()["still_approvals"][implicit.id] == "pending"


def test_unedited_blueprint_save_of_legacy_solo_project_keeps_approvals(
    client: TestClient,
) -> None:
    pid = _seed_planned_demo_project(client)
    proj = service.open_project(pid)
    with proj.edit_manifest() as manifest:
        manifest.characters = {}
        manifest.character.name = "Maya Lead"
        legacy = manifest.character.model_copy(deep=True)
    sids = _approve_everything(pid)

    # Mirrors BlueprintView.handleSave: the roster is always sent, with the legacy solo
    # character under its frontend slug id (extractManifestRoster).
    res = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "visual_bible": {
                "character_name": legacy.name,
                "character_appearance": legacy.appearance,
                "character_invariants": legacy.invariants,
                "wardrobe": [w.model_dump() for w in legacy.wardrobe],
                "characters": [
                    {
                        "id": "maya_lead",
                        "name": legacy.name,
                        "appearance": legacy.appearance,
                        "invariants": legacy.invariants,
                        "wardrobe": [w.model_dump() for w in legacy.wardrobe],
                        "is_primary": True,
                    }
                ],
            }
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["stage"] == "videos_review"
    assert all(body["still_approvals"][sid] == "approved" for sid in sids)
    assert list(body["manifest"]["characters"]) == ["maya_lead"]
