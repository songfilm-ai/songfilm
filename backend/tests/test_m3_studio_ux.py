# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for Milestone M3 backend features: still repair, global exclusions, and shot bindings."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.comfy.provider import ComfyEndpointProvider
from mvdirector.models import ShotType
from mvdirector.project import Project

from songfilm_api import (
    OperationContext,
    RequestContext,
    Settings,
    SongFilmExtensions,
    WorkloadKind,
    set_extensions,
    set_settings,
)
from songfilm_api.db import get_db, init_db
from songfilm_api.demo import DemoComfyProvider
from songfilm_api.main import create_app
from songfilm_api.schemas import ChatMessageOut


def _create_planned_demo_project(
    client: TestClient,
    *,
    title: str = "M3 UX Test",
    exclusions: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": title,
        "music_style": "Dreamy nocturnal synthwave",
        "director_guidance": "Rain-soaked neon rooftops with brass lantern props.",
        "demo_mode": True,
    }
    if exclusions is not None:
        payload["exclusions"] = exclusions
    created = client.post("/api/projects", json=payload)
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    loaded = client.post(f"/api/projects/{pid}/inputs/sample")
    assert loaded.status_code == 200, loaded.text

    planned = client.post(f"/api/projects/{pid}/plan", json={"max_lipsync_share": 0.45})
    assert planned.status_code == 200, planned.text
    body = planned.json()
    shots = body["manifest"]["shots"]
    if not any(s["type"] == ShotType.BROLL.value for s in shots) and len(shots) >= 2:
        updated = client.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": shots[-1]["id"], "type": ShotType.BROLL.value}]},
        )
        assert updated.status_code == 200, updated.text
        return updated.json()
    return body


def test_repair_still_endpoint_demo_mode_singer_and_broll(
    client: TestClient,
) -> None:
    recorded_ops: list[OperationContext] = []
    recorded_comfy: list[tuple[WorkloadKind, list[str] | None]] = []
    recorded_events: list[dict[str, Any]] = []

    class _TrackingResolver:
        def resolve(
            self,
            project_id: str,
            project: Project,
            *,
            demo_mode: bool,
            workload: WorkloadKind,
            shot_ids: list[str] | None,
            ctx: RequestContext,
            shot_class: str | None = None,
        ) -> ComfyEndpointProvider | None:
            del project_id, project, demo_mode, ctx, shot_class
            recorded_comfy.append((workload, shot_ids))
            return DemoComfyProvider()

    class _TrackingPublisher:
        def publish_run_event(
            self, project_id: str, event: dict[str, Any], ctx: RequestContext
        ) -> None:
            del project_id, ctx
            recorded_events.append(event)

        def publish_project_event(
            self,
            project_id: str,
            event_type: str,
            payload: Mapping[str, Any],
            ctx: RequestContext,
        ) -> None:
            del project_id, event_type, payload, ctx

    class _TrackingHook:
        def check_policy(
            self, action: str, payload: Mapping[str, Any], ctx: RequestContext
        ) -> None:
            del action, payload, ctx

        @contextmanager
        def operation_scope(self, op: OperationContext) -> Iterator[None]:
            recorded_ops.append(op)
            yield

        def on_stage_transition(
            self, project_id: str, old_stage: str, new_stage: str, ctx: RequestContext
        ) -> None:
            del project_id, old_stage, new_stage, ctx

    set_extensions(
        SongFilmExtensions(
            comfy_provider_resolver=_TrackingResolver(),
            event_publisher=_TrackingPublisher(),
            execution_hook=_TrackingHook(),
        )
    )

    proj = _create_planned_demo_project(client, title="Repair Still Demo")
    pid = proj["id"]
    shots = proj["manifest"]["shots"]
    singer_shot = next(s for s in shots if s["type"] in ("lipsync", "performance"))
    broll_shot = next(s for s in shots if s["type"] == ShotType.BROLL.value)

    approved_prompts = client.post(f"/api/projects/{pid}/prompts/approve")
    assert approved_prompts.status_code == 200

    generated = client.post(f"/api/projects/{pid}/stills/generate", json={})
    assert generated.status_code == 200, generated.text

    approved_stills = client.post(f"/api/projects/{pid}/stills/approve-all")
    assert approved_stills.status_code == 200
    assert approved_stills.json()["stage"] == "video_prompts_review"

    recorded_ops.clear()
    recorded_comfy.clear()
    recorded_events.clear()

    # 1. Repair singer shot
    repaired_singer = client.post(
        f"/api/projects/{pid}/shots/{singer_shot['id']}/repair-still",
        json={"instruction": "Warm up rim light and fix hand fingers"},
    )
    assert repaired_singer.status_code == 200, repaired_singer.text
    body = repaired_singer.json()
    assert body["stage"] == "stills_review"
    assert body["video_prompts_approved"] is False
    assert body["still_approvals"][singer_shot["id"]] == "pending"
    assert body["video_approvals"][singer_shot["id"]] == "pending"
    updated_singer = next(s for s in body["manifest"]["shots"] if s["id"] == singer_shot["id"])
    assert len(updated_singer["still"]["attempts"]) == 2
    latest_attempt = updated_singer["still"]["attempts"][-1]
    assert latest_attempt["strategy"] == "repair_still"
    assert (
        "Apply ONLY this edit: Warm up rim light and fix hand fingers" in latest_attempt["prompt"]
    )

    # Extensions called properly
    assert any(
        op.operation == "stills"
        and op.shot_ids == (singer_shot["id"],)
        and op.metadata.get("repair") is True
        for op in recorded_ops
    )
    assert ("still", [singer_shot["id"]]) in recorded_comfy
    assert len(recorded_events) > 0

    # 2. Repair b-roll shot
    repaired_broll = client.post(
        f"/api/projects/{pid}/shots/{broll_shot['id']}/repair-still",
        json={"instruction": "Deepen wet pavement reflections"},
    )
    assert repaired_broll.status_code == 200, repaired_broll.text
    updated_broll = next(
        s for s in repaired_broll.json()["manifest"]["shots"] if s["id"] == broll_shot["id"]
    )
    assert len(updated_broll["still"]["attempts"]) == 2
    assert updated_broll["still"]["attempts"][-1]["strategy"] == "repair_still"
    assert (
        "Apply ONLY this edit: Deepen wet pavement reflections"
        in updated_broll["still"]["attempts"][-1]["prompt"]
    )


def test_repair_still_validation_and_error_mapping(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unknown project -> 404
    missing_proj = client.post(
        "/api/projects/proj_does_not_exist/shots/s001/repair-still",
        json={"instruction": "Fix hand"},
    )
    assert missing_proj.status_code == 404

    # Created project without manifest -> 400
    created = client.post("/api/projects", json={"title": "Unplanned Repair"})
    assert created.status_code == 201
    pid = created.json()["id"]
    unplanned = client.post(
        f"/api/projects/{pid}/shots/s001/repair-still",
        json={"instruction": "Fix hand"},
    )
    assert unplanned.status_code == 400

    # Plan project (no stills generated yet) -> 400
    client.post(f"/api/projects/{pid}/inputs/sample")
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200
    first_shot_id = planned.json()["manifest"]["shots"][0]["id"]

    no_still = client.post(
        f"/api/projects/{pid}/shots/{first_shot_id}/repair-still",
        json={"instruction": "Fix hand"},
    )
    assert no_still.status_code == 400

    # Unknown shot -> 404
    unknown_shot = client.post(
        f"/api/projects/{pid}/shots/s999/repair-still",
        json={"instruction": "Fix hand"},
    )
    assert unknown_shot.status_code == 404

    # Invalid shot_id -> 400
    bad_shot_id = client.post(
        f"/api/projects/{pid}/shots/bad..id/repair-still",
        json={"instruction": "Fix hand"},
    )
    assert bad_shot_id.status_code == 400

    # NUL byte in instruction -> 422
    nul_instruction = client.post(
        f"/api/projects/{pid}/shots/{first_shot_id}/repair-still",
        json={"instruction": "Bad\x00instruction"},
    )
    assert nul_instruction.status_code == 422

    # Generate stills & approve all, then test budget-0 and missing reference_image
    client.post(f"/api/projects/{pid}/prompts/approve")
    client.post(f"/api/projects/{pid}/stills/generate", json={})
    client.post(f"/api/projects/{pid}/stills/approve-all")

    # Budget exhaustion with 0 attempts: approvals must remain "approved"
    from mvdirector.errors import BudgetExceeded
    from mvdirector.generation.runner import ShotRunner

    from songfilm_api import service

    def _raise_budget(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise BudgetExceeded("Generation budget limit (0/run) reached.")

    with monkeypatch.context() as mp:
        mp.setattr(ShotRunner, "run", _raise_budget)
        budget_fail = client.post(
            f"/api/projects/{pid}/shots/{first_shot_id}/repair-still",
            json={"instruction": "Warm lighting"},
        )
    assert budget_fail.status_code == 400
    assert "budget" in budget_fail.text.lower()
    after_budget = client.get(f"/api/projects/{pid}").json()
    assert after_budget["still_approvals"][first_shot_id] == "approved"
    assert after_budget["stage"] == "video_prompts_review"

    # Workflow lacking reference_image -> 400 ConfigError with redacted data paths
    project = service.open_project(pid)
    for wf_name in ("demo_still.bindings.json", "demo_t2i.bindings.json"):
        wf_path = project.root / "workflows" / wf_name
        bindings = json.loads(wf_path.read_text(encoding="utf-8"))
        bindings["inputs"].pop("reference_image", None)
        wf_path.write_text(json.dumps(bindings), encoding="utf-8")

    missing_ref_cap = client.post(
        f"/api/projects/{pid}/shots/{first_shot_id}/repair-still",
        json={"instruction": "Warm lighting"},
    )
    assert missing_ref_cap.status_code == 400
    assert "songfilm_data" not in missing_ref_cap.text


def test_global_exclusions_stage1_inputs_and_plan_forwarding(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Create with exclusions
    created = client.post(
        "/api/projects",
        json={
            "title": "Exclusions Stage 1",
            "music_style": "Synthwave",
            "director_guidance": "Neon street",
            "exclusions": ["no modern smartphones", "  No Logos  ", "no logos"],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["exclusions"] == ["no modern smartphones", "No Logos"]
    assert body["inputs"]["exclusions"] == ["no modern smartphones", "No Logos"]
    assert "Never show: no modern smartphones, No Logos" in body["inputs"]["style_text"]
    pid = body["id"]

    # 2. Create with do_not_show alias
    aliased = client.post(
        "/api/projects",
        json={"title": "Alias Project", "do_not_show": "crowd faces; daylight"},
    )
    assert aliased.status_code == 201, aliased.text
    assert aliased.json()["exclusions"] == ["crowd faces", "daylight"]

    # 3. PUT /inputs/text preserves exclusions when omitted, updates when provided
    put_omit = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": "[Verse 1]\nNeon rain",
            "music_style": "Synthwave",
            "director_guidance": "Neon street",
        },
    )
    assert put_omit.status_code == 200, put_omit.text
    assert put_omit.json()["exclusions"] == ["no modern smartphones", "No Logos"]

    put_update = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": "[Verse 1]\nNeon rain",
            "music_style": "Synthwave",
            "director_guidance": "Neon street",
            "exclusions": ["text overlays", "subtitles"],
        },
    )
    assert put_update.status_code == 200, put_update.text
    assert put_update.json()["exclusions"] == ["text overlays", "subtitles"]

    # 4. PATCH /inputs partial update preserves lyrics & music_style
    patched = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"do_not_show": ["neon signs", "text overlays"]},
    )
    assert patched.status_code == 200, patched.text
    p_body = patched.json()
    assert p_body["exclusions"] == ["neon signs", "text overlays"]
    assert "Neon rain" in p_body["inputs"]["lyrics_text"]
    assert p_body["music_style"] == "Synthwave"

    # 5. POST /inputs multipart form (JSON array & comma-separated string)
    form_json = client.post(
        f"/api/projects/{pid}/inputs",
        data={"exclusions": json.dumps(["modern cars", "wristwatches"])},
    )
    assert form_json.status_code == 200, form_json.text
    assert form_json.json()["exclusions"] == ["modern cars", "wristwatches"]

    form_csv = client.post(
        f"/api/projects/{pid}/inputs",
        data={"exclusions": "bright sun, modern cars"},
    )
    assert form_csv.status_code == 200, form_csv.text
    assert form_csv.json()["exclusions"] == ["bright sun", "modern cars"]
    assert "Never show: bright sun, modern cars" in form_csv.json()["inputs"]["style_text"]

    # 6. Plan in Demo Mode propagates exclusions through enrich_demo_manifest
    client.post(f"/api/projects/{pid}/inputs/sample")
    # Re-apply exclusions after sample inputs
    client.patch(
        f"/api/projects/{pid}/inputs",
        json={"exclusions": ["ghost face", "modern phones"]},
    )
    planned_demo = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned_demo.status_code == 200, planned_demo.text
    vb_demo = planned_demo.json()["manifest"]["visual_bible"]
    assert vb_demo["exclusions"] == ["ghost face", "modern phones"]
    assert any("ghost face" in r.lower() for r in vb_demo["rules"])
    assert "ghost face" in vb_demo["negative_prompt"].lower()
    assert "modern phones" in vb_demo["negative_prompt"].lower()

    # 7. Plan forwarding check with mocked mvdirector.api.plan (Live-like path)
    captured_plan_kwargs: dict[str, Any] = {}
    from mvdirector import api as mvd_api

    real_plan = mvd_api.plan

    def _spy_plan(project_dir: Any, **kwargs: Any) -> Any:
        captured_plan_kwargs.update(kwargs)
        return real_plan(project_dir, **kwargs)

    monkeypatch.setattr(mvd_api, "plan", _spy_plan)
    replanned = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "exclusions": ["bright daylight"]},
    )
    assert replanned.status_code == 200, replanned.text
    assert captured_plan_kwargs.get("exclusions") == ["bright daylight"]
    assert replanned.json()["manifest"]["visual_bible"]["exclusions"] == ["bright daylight"]

    # 8. SQLite migration on older DB missing exclusions_json column
    legacy_db_dir = tmp_path / "legacy_data"
    set_settings(Settings(data_dir=legacy_db_dir))
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE projects (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                music_style TEXT NOT NULL DEFAULT '',
                director_guidance TEXT NOT NULL DEFAULT '',
                demo_mode INTEGER NOT NULL DEFAULT 1,
                stage TEXT NOT NULL DEFAULT 'inputs',
                prompts_approved INTEGER NOT NULL DEFAULT 0,
                video_prompts_approved INTEGER NOT NULL DEFAULT 0,
                still_approvals_json TEXT NOT NULL DEFAULT '{}',
                video_approvals_json TEXT NOT NULL DEFAULT '{}',
                last_events_json TEXT NOT NULL DEFAULT '[]',
                assembled_video_path TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO projects (id, title, created_at, updated_at)
            VALUES ('proj_legacy', 'Legacy', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """
        )
    init_db()
    with get_db() as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
        assert "exclusions_json" in cols
        row = conn.execute(
            "SELECT exclusions_json FROM projects WHERE id = 'proj_legacy'"
        ).fetchone()
        assert row is not None and json.loads(row["exclusions_json"]) == []


def test_global_exclusions_stage2_bible_patch_and_shot_bindings(client: TestClient) -> None:
    proj = _create_planned_demo_project(
        client,
        title="Stage 2 Exclusions & Bindings",
        exclusions=["lens flare"],
    )
    pid = proj["id"]
    first_shot = proj["manifest"]["shots"][0]

    # Approve prompts & stills to test dirty reset on Visual Bible change
    client.post(f"/api/projects/{pid}/prompts/approve")
    client.post(f"/api/projects/{pid}/stills/generate", json={})
    approved = client.post(f"/api/projects/{pid}/stills/approve-all")
    assert approved.json()["stage"] == "video_prompts_review"

    # 1. PATCH /bible adding a new exclusion -> dirties bible & resets approvals
    patched_bible = client.patch(
        f"/api/projects/{pid}/bible",
        json={"exclusions": ["lens flare", "crowd silhouettes"]},
    )
    assert patched_bible.status_code == 200, patched_bible.text
    b_body = patched_bible.json()
    assert b_body["stage"] == "stills_review"
    assert b_body["still_approvals"][first_shot["id"]] == "pending"
    assert b_body["exclusions"] == ["lens flare", "crowd silhouettes"]
    assert b_body["manifest"]["visual_bible"]["exclusions"] == ["lens flare", "crowd silhouettes"]
    assert "crowd silhouettes" in b_body["manifest"]["visual_bible"]["negative_prompt"].lower()
    assert any(
        "crowd silhouettes" in r.lower() for r in b_body["manifest"]["visual_bible"]["rules"]
    )
    assert "Never show: lens flare, crowd silhouettes" in b_body["inputs"]["style_text"]

    # 2. Re-approving stills, then re-sending identical exclusions -> does NOT dirty approvals
    client.post(f"/api/projects/{pid}/stills/approve-all")
    noop_bible = client.patch(
        f"/api/projects/{pid}/bible",
        json={"exclusions": ["lens flare", "crowd silhouettes"]},
    )
    assert noop_bible.status_code == 200
    assert noop_bible.json()["stage"] == "video_prompts_review"
    assert noop_bible.json()["still_approvals"][first_shot["id"]] == "approved"

    # 3. Removing an exclusion via PUT /prompts strips auto-generated rule/token, keeps user rules
    user_rule = "Keep 35mm grain subtle."
    with_user_rule = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "visual_bible": {
                "rules": [*noop_bible.json()["manifest"]["visual_bible"]["rules"], user_rule],
                "exclusions": ["lens flare"],
            }
        },
    )
    assert with_user_rule.status_code == 200, with_user_rule.text
    w_vb = with_user_rule.json()["manifest"]["visual_bible"]
    assert w_vb["exclusions"] == ["lens flare"]
    assert user_rule in w_vb["rules"]
    assert all("crowd silhouettes" not in r.lower() for r in w_vb["rules"])
    assert "crowd silhouettes" not in w_vb["negative_prompt"].lower()
    assert "lens flare" in w_vb["negative_prompt"].lower()

    # 4. Clearing all exclusions
    cleared = client.patch(f"/api/projects/{pid}/bible", json={"exclusions": []})
    assert cleared.status_code == 200
    c_vb = cleared.json()["manifest"]["visual_bible"]
    assert c_vb["exclusions"] == []
    assert user_rule in c_vb["rules"]
    assert all("lens flare" not in r.lower() for r in c_vb["rules"])
    assert "lens flare" not in c_vb["negative_prompt"].lower()
    assert cleared.json()["exclusions"] == []

    # 5. ShotPromptUpdate characters & props persistence. Character-free Mood (``broll``) shots
    # ignore cast edits, so bind on the first shot that can show cast and check b-roll separately.
    cast_shot = next(s for s in proj["manifest"]["shots"] if s["type"] != "broll")
    updated_shot = client.put(
        f"/api/projects/{pid}/prompts",
        json={
            "shots": [
                {
                    "id": cast_shot["id"],
                    "still_prompt": "Lead vocalist holds brass lantern on Neon Rooftop.",
                    "characters": ["lead_vocalist", "guest_vocalist"],
                    "props": ["brass_lantern", "vintage mic"],
                }
            ]
        },
    )
    assert updated_shot.status_code == 200, updated_shot.text
    s0 = next(s for s in updated_shot.json()["manifest"]["shots"] if s["id"] == cast_shot["id"])
    assert s0["characters"] == ["lead_vocalist", "guest_vocalist"]
    assert s0["character"] == "lead_vocalist"
    assert s0["props"] == ["brass_lantern", "vintage mic"]

    broll_shot = next(
        (s for s in updated_shot.json()["manifest"]["shots"] if s["type"] == "broll"), None
    )
    if broll_shot is not None:
        broll_update = client.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": broll_shot["id"], "characters": ["lead_vocalist"]}]},
        )
        assert broll_update.status_code == 200, broll_update.text
        b0 = next(
            s for s in broll_update.json()["manifest"]["shots"] if s["id"] == broll_shot["id"]
        )
        assert b0["characters"] == broll_shot["characters"]


def test_extensions_backwards_compatibility_with_metadata_store_without_exclusions(
    tmp_path: Path,
) -> None:
    """Simulate TenantPostgresMetadataStore before M4: rejects 'exclusions' in update_project."""

    class _LegacyTenantStore:
        _ALLOWED = {
            "title",
            "music_style",
            "director_guidance",
            "demo_mode",
            "stage",
            "prompts_approved",
            "video_prompts_approved",
            "still_approvals",
            "video_approvals",
            "last_events",
            "assembled_video_path",
            "final_render",
            "autopilot",
            "updated_at",
        }

        def __init__(self) -> None:
            self._rows: dict[str, dict[str, Any]] = {}
            self._chats: dict[str, list[ChatMessageOut]] = {}

        def init(self) -> None:
            pass

        def list_projects(self, ctx: RequestContext) -> list[dict[str, Any]]:
            del ctx
            return [copy.deepcopy(r) for r in self._rows.values()]

        def get_project(self, project_id: str, ctx: RequestContext) -> dict[str, Any] | None:
            del ctx
            row = self._rows.get(project_id)
            return copy.deepcopy(row) if row is not None else None

        def create_project(self, meta: dict[str, Any], ctx: RequestContext) -> dict[str, Any]:
            del ctx
            allowed_keys = self._ALLOWED | {"id", "created_at"}
            stored = {k: copy.deepcopy(v) for k, v in meta.items() if k in allowed_keys}
            self._rows[stored["id"]] = stored
            return copy.deepcopy(stored)

        def update_project(
            self, project_id: str, fields: Mapping[str, Any], ctx: RequestContext
        ) -> dict[str, Any] | None:
            del ctx
            row = self._rows.get(project_id)
            if row is None:
                return None
            for k, v in fields.items():
                if k not in self._ALLOWED:
                    raise ValueError(f"Unsupported project metadata field: {k!r}")
                row[k] = copy.deepcopy(v)
            return copy.deepcopy(row)

        def save_final_render(
            self, project_id: str, job: dict[str, Any], updated_at: str, ctx: RequestContext
        ) -> None:
            del ctx
            if project_id in self._rows:
                self._rows[project_id]["final_render"] = copy.deepcopy(job)
                self._rows[project_id]["updated_at"] = updated_at

        def delete_project(self, project_id: str, ctx: RequestContext) -> bool:
            del ctx
            return self._rows.pop(project_id, None) is not None

        def list_chat_messages(self, project_id: str, ctx: RequestContext) -> list[ChatMessageOut]:
            del ctx
            return list(self._chats.get(project_id, []))

        def add_chat_message(
            self, project_id: str, msg: ChatMessageOut, ctx: RequestContext
        ) -> ChatMessageOut:
            del ctx
            self._chats.setdefault(project_id, []).append(msg)
            return msg

        def clear_chat_messages(self, project_id: str, ctx: RequestContext) -> None:
            del ctx
            self._chats.pop(project_id, None)

    set_settings(Settings(data_dir=tmp_path / "ext_compat_data"))
    set_extensions(SongFilmExtensions(metadata_store=_LegacyTenantStore()))
    app = create_app()
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/projects",
                json={"title": "Legacy Store", "exclusions": ["no watermarks"]},
            )
            assert created.status_code == 201, created.text
            pid = created.json()["id"]
            assert created.json()["exclusions"] == ["no watermarks"]

            patched_in = client.patch(
                f"/api/projects/{pid}/inputs",
                json={"exclusions": ["no text"]},
            )
            assert patched_in.status_code == 200, patched_in.text
            assert patched_in.json()["exclusions"] == ["no text"]

            client.post(f"/api/projects/{pid}/inputs/sample")
            planned = client.post(f"/api/projects/{pid}/plan", json={})
            assert planned.status_code == 200, planned.text

            patched_bible = client.patch(
                f"/api/projects/{pid}/bible",
                json={"exclusions": ["no text", "no logos"]},
            )
            assert patched_bible.status_code == 200, patched_bible.text
            assert patched_bible.json()["exclusions"] == ["no text", "no logos"]

            client.post(f"/api/projects/{pid}/prompts/approve")
            client.post(f"/api/projects/{pid}/stills/generate", json={})
            shot_id = patched_bible.json()["manifest"]["shots"][0]["id"]
            repaired = client.post(
                f"/api/projects/{pid}/shots/{shot_id}/repair-still",
                json={"instruction": "Brighten key light"},
            )
            assert repaired.status_code == 200, repaired.text
    finally:
        set_extensions(None)
        set_settings(None)


def test_do_not_show_null_preserves_exclusions_while_empty_list_clears(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Null Alias Test", "exclusions": ["keep me"], "demo_mode": True},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    # Sample inputs without style refs should still keep Never show in style.md
    sampled = client.post(f"/api/projects/{pid}/inputs/sample")
    assert sampled.status_code == 200, sampled.text
    assert sampled.json()["exclusions"] == ["keep me"]
    assert "Never show: keep me" in sampled.json()["inputs"]["style_text"]

    # Stage 1 & planning endpoints: {"do_not_show": null} preserves existing exclusions
    patched_in = client.patch(f"/api/projects/{pid}/inputs", json={"do_not_show": None})
    assert patched_in.status_code == 200, patched_in.text
    assert patched_in.json()["exclusions"] == ["keep me"]

    put_in = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={"lyrics": "[Verse 1]\nKeep exclusions", "do_not_show": None},
    )
    assert put_in.status_code == 200, put_in.text
    assert put_in.json()["exclusions"] == ["keep me"]

    briefed = client.post(
        f"/api/projects/{pid}/brief",
        json={"idea": "Rainy rooftop performance at midnight", "do_not_show": None},
    )
    assert briefed.status_code == 200, briefed.text
    assert briefed.json()["exclusions"] == ["keep me"]

    planned = client.post(f"/api/projects/{pid}/plan", json={"do_not_show": None})
    assert planned.status_code == 200, planned.text
    assert planned.json()["exclusions"] == ["keep me"]
    assert planned.json()["manifest"]["visual_bible"]["exclusions"] == ["keep me"]

    # Stage 2 endpoints: {"do_not_show": null} preserves existing exclusions
    patched_bible = client.patch(f"/api/projects/{pid}/bible", json={"do_not_show": None})
    assert patched_bible.status_code == 200, patched_bible.text
    assert patched_bible.json()["exclusions"] == ["keep me"]
    assert patched_bible.json()["manifest"]["visual_bible"]["exclusions"] == ["keep me"]

    put_prompts = client.put(
        f"/api/projects/{pid}/prompts",
        json={"visual_bible": {"exclusions": None, "do_not_show": None}},
    )
    assert put_prompts.status_code == 200, put_prompts.text
    assert put_prompts.json()["exclusions"] == ["keep me"]
    assert put_prompts.json()["manifest"]["visual_bible"]["exclusions"] == ["keep me"]

    # Explicit empty list via do_not_show or exclusions clears them
    cleared_bible = client.patch(f"/api/projects/{pid}/bible", json={"do_not_show": []})
    assert cleared_bible.status_code == 200, cleared_bible.text
    assert cleared_bible.json()["exclusions"] == []
    assert cleared_bible.json()["manifest"]["visual_bible"]["exclusions"] == []

    # Re-seed, then verify PUT /prompts and PATCH /inputs clear with []
    client.patch(f"/api/projects/{pid}/inputs", json={"exclusions": ["still here"]})
    cleared_inputs = client.patch(f"/api/projects/{pid}/inputs", json={"do_not_show": []})
    assert cleared_inputs.status_code == 200, cleared_inputs.text
    assert cleared_inputs.json()["exclusions"] == []

    client.patch(f"/api/projects/{pid}/bible", json={"exclusions": ["still here"]})
    cleared_prompts = client.put(
        f"/api/projects/{pid}/prompts",
        json={"visual_bible": {"exclusions": []}},
    )
    assert cleared_prompts.status_code == 200, cleared_prompts.text
    assert cleared_prompts.json()["exclusions"] == []
    assert cleared_prompts.json()["manifest"]["visual_bible"]["exclusions"] == []


def test_comma_containing_exclusion_removal_cleans_negative_prompt(client: TestClient) -> None:
    proj = _create_planned_demo_project(
        client,
        title="Comma Exclusion Cleanup",
        exclusions=[],
    )
    pid = proj["id"]
    base_neg = proj["manifest"]["visual_bible"]["negative_prompt"]

    added = client.patch(
        f"/api/projects/{pid}/bible",
        json={
            "negative_prompt": f"{base_neg}, extra_artifact",
            "exclusions": ["logos, watermarks"],
        },
    )
    assert added.status_code == 200, added.text
    added_neg = added.json()["manifest"]["visual_bible"]["negative_prompt"]
    assert "extra_artifact" in added_neg
    assert "logos" in added_neg.lower()
    assert "watermarks" in added_neg.lower()

    # Narrowing ["logos, watermarks"] -> ["watermarks"] removes "logos" but keeps "watermarks"
    narrowed = client.put(
        f"/api/projects/{pid}/prompts",
        json={"visual_bible": {"exclusions": ["watermarks"]}},
    )
    assert narrowed.status_code == 200, narrowed.text
    narrowed_tokens = [
        tok.strip().lower()
        for tok in narrowed.json()["manifest"]["visual_bible"]["negative_prompt"].split(",")
        if tok.strip()
    ]
    assert "logos" not in narrowed_tokens
    assert "watermarks" in narrowed_tokens
    assert "extra_artifact" in narrowed_tokens

    # Removing ["logos, watermarks"] completely via PATCH /bible cleans both tokens
    client.patch(f"/api/projects/{pid}/bible", json={"exclusions": ["logos, watermarks"]})
    cleared = client.patch(f"/api/projects/{pid}/bible", json={"exclusions": []})
    assert cleared.status_code == 200, cleared.text
    cleared_tokens = [
        tok.strip().lower()
        for tok in cleared.json()["manifest"]["visual_bible"]["negative_prompt"].split(",")
        if tok.strip()
    ]
    assert "logos" not in cleared_tokens
    assert "watermarks" not in cleared_tokens
    assert "extra_artifact" in cleared_tokens
