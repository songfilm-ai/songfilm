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
