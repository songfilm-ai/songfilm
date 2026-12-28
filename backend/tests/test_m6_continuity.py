# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for Milestone M6 Wave 3 continuity endpoints, prompt composition, and schemas."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector import api as mvd_api
from mvdirector.comfy.provider import ComfyEndpointProvider
from mvdirector.models import ShotType, VideoStyle
from mvdirector.project import Project
from PIL import Image

from songfilm_api import (
    OperationContext,
    RequestContext,
    SongFilmExtensions,
    WorkloadKind,
    service,
    set_extensions,
)
from songfilm_api.demo import DemoComfyProvider


def _png_bytes(
    color: tuple[int, int, int] = (80, 120, 200),
    size: tuple[int, int] = (256, 256),
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _create_planned_demo_project(
    client: TestClient,
    *,
    title: str = "M6 Continuity Test",
    video_style: VideoStyle = VideoStyle.LIPSYNC,
) -> dict[str, Any]:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Dreamy nocturnal synthwave",
            "director_guidance": "Rain-soaked neon rooftops with brass lantern props.",
            "demo_mode": True,
            "video_style": video_style.value,
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    loaded = client.post(f"/api/projects/{pid}/inputs/sample")
    assert loaded.status_code == 200, loaded.text

    planned = client.post(f"/api/projects/{pid}/plan", json={"max_lipsync_share": 0.45})
    assert planned.status_code == 200, planned.text
    return planned.json()


def test_upload_multi_references_direct_and_validation_errors(client: TestClient) -> None:
    proj = _create_planned_demo_project(client, title="Multi Ref Direct")
    pid = proj["id"]
    p1 = _png_bytes((200, 40, 40))
    p2 = _png_bytes((40, 200, 40))
    p3 = _png_bytes((40, 40, 200))

    # 1. Direct upload with explicit JSON angles including back view
    resp = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=[
            ("files", ("front.png", p1, "image/png")),
            ("files", ("profile.png", p2, "image/png")),
            ("files", ("back.png", p3, "image/png")),
        ],
        data={
            "angles": json.dumps(["front", "profile", "back"]),
            "mode": "direct",
            "lock": "true",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    char = body["manifest"]["character"]
    ref_key = char["wardrobe"][0]["id"] if char["wardrobe"] else "base"
    ref = char["references"][ref_key]
    assert ref["sheet"].startswith("assets/reference/")
    assert not ref["sheet"].startswith("/")
    # SF-54: direct mode auto-derives the face close-up from the uploaded front photo.
    assert set(ref["panels"].keys()) == {"front", "profile", "back", "face"}
    assert body["reference_panel_sources"][ref["sheet"]] == {
        "front": "original",
        "profile": "original",
        "back": "original",
        "face": "original",
    }
    for panel_path in ref["panels"].values():
        assert panel_path.startswith("assets/reference/")
        assert not panel_path.startswith("/")
        assert client.get(f"/api/projects/{pid}/files/{panel_path}").status_code == 200

    # 2. >5 photos with blank/unassigned angles normalizes cleanly to auto-assignment
    six_files = [
        ("files", (f"img_{i}.png", _png_bytes((30 * i, 90, 140)), "image/png")) for i in range(6)
    ]
    resp_six = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=six_files,
        data={"angles": ["", "", "", "", "", ""], "mode": "direct"},
    )
    assert resp_six.status_code == 200, resp_six.text
    six_char = resp_six.json()["manifest"]["character"]
    six_key = six_char["wardrobe"][0]["id"] if six_char["wardrobe"] else "base"
    panels_six = six_char["references"][six_key]["panels"]
    assert len(panels_six) == 5
    assert "back" in panels_six

    # 3. Validation errors: mixed blank/non-blank, duplicate, mismatch count, >10 files
    mixed = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=[
            ("files", ("a.png", p1, "image/png")),
            ("files", ("b.png", p2, "image/png")),
        ],
        data={"angles": ["front", ""], "mode": "direct"},
    )
    assert mixed.status_code == 400

    dup = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=[
            ("files", ("a.png", p1, "image/png")),
            ("files", ("b.png", p2, "image/png")),
        ],
        data={"angles": "front,front", "mode": "direct"},
    )
    assert dup.status_code == 400

    mismatch = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=[
            ("files", ("a.png", p1, "image/png")),
            ("files", ("b.png", p2, "image/png")),
        ],
        data={"angles": ["front"], "mode": "direct"},
    )
    assert mismatch.status_code == 400

    too_many = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=[("files", (f"p{i}.png", p1, "image/png")) for i in range(11)],
        data={"mode": "direct"},
    )
    assert too_many.status_code == 400

    bad_img = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=[("files", ("bad.png", b"not-an-image", "image/png"))],
        data={"mode": "direct"},
    )
    assert bad_img.status_code == 400

    # 4. Visual (characterless) style rejects multi-photo reference seeding
    visual_proj = _create_planned_demo_project(
        client, title="Visual Multi Ref Reject", video_style=VideoStyle.VISUAL
    )
    vis_resp = client.post(
        f"/api/projects/{visual_proj['id']}/references/upload-multi",
        files=[("files", ("a.png", p1, "image/png"))],
        data={"mode": "direct"},
    )
    assert vis_resp.status_code == 400


def test_upload_multi_references_generate_mode_filters_seed_input(client: TestClient) -> None:
    recorded_ops: list[OperationContext] = []
    recorded_comfy: list[WorkloadKind] = []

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
            del project_id, project, demo_mode, shot_ids, ctx, shot_class
            recorded_comfy.append(workload)
            return DemoComfyProvider()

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
            execution_hook=_TrackingHook(),
        )
    )

    proj = _create_planned_demo_project(client, title="Multi Ref Generate")
    pid = proj["id"]
    recorded_ops.clear()
    recorded_comfy.clear()
    p1 = _png_bytes((190, 80, 70))
    p2 = _png_bytes((70, 140, 190))

    resp = client.post(
        f"/api/projects/{pid}/references/upload-multi",
        files=[
            ("files", ("front.png", p1, "image/png")),
            ("files", ("profile.png", p2, "image/png")),
        ],
        data={
            "angles": ["front", "profile"],
            "mode": "generate",
            "include_back": "true",
            "count": "1",
            "lock": "true",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert recorded_comfy == ["reference"]
    assert len(recorded_ops) == 1
    assert recorded_ops[0].operation == "reference"
    assert recorded_ops[0].metadata["seed_photos"] == 2

    gen_char = body["manifest"]["character"]
    gen_key = gen_char["wardrobe"][0]["id"] if gen_char["wardrobe"] else "base"
    ref = gen_char["references"][gen_key]
    assert ref["sheet"].endswith("_sheet.png")
    assert "back" in ref["panels"]
    # Internal *_seed_input.png collage must not leak into candidate pickers
    assert not any(cand.endswith("_seed_input.png") for cand in body["reference_candidates"])
    assert any("_seed_candidate_" in cand for cand in body["reference_candidates"])


def test_plate_turnaround_endpoint_with_spaces_and_validation(client: TestClient) -> None:
    proj = _create_planned_demo_project(client, title="Plate Turnaround Test")
    pid = proj["id"]
    settings = proj["manifest"]["visual_bible"]["settings"]
    set_with_spaces = next(s["name"] for s in settings if " " in s["name"])

    # Cannot generate turnaround before primary plate is locked -> 400
    before_lock = client.post(
        f"/api/projects/{pid}/plates/{set_with_spaces}/turnaround",
        json={"count": 1, "lock": True},
    )
    assert before_lock.status_code == 400

    # Unknown set -> 404
    unknown_set = client.post(
        f"/api/projects/{pid}/plates/Nonexistent Set/turnaround",
        json={"count": 1},
    )
    assert unknown_set.status_code == 404

    # Path traversal / invalid control chars -> 400
    bad_set = client.post(
        f"/api/projects/{pid}/plates/bad..set/turnaround",
        json={"count": 1},
    )
    assert bad_set.status_code == 400

    # Generate & lock primary plate for set_with_spaces
    gen_plates = client.post(
        f"/api/projects/{pid}/plates/generate",
        json={"set_name": set_with_spaces, "count": 1},
    )
    assert gen_plates.status_code == 200, gen_plates.text
    cand = gen_plates.json()["plate_candidates"][0]

    locked = client.post(
        f"/api/projects/{pid}/plates/lock",
        json={"image_path": cand, "set_name": set_with_spaces},
    )
    assert locked.status_code == 200, locked.text

    # Generate 4-view turnaround for set name containing spaces
    turnaround = client.post(
        f"/api/projects/{pid}/plates/{set_with_spaces}/turnaround",
        json={"count": 1, "lock": True, "inset": 0.012},
    )
    assert turnaround.status_code == 200, turnaround.text
    t_body = turnaround.json()
    t_set = next(
        s for s in t_body["manifest"]["visual_bible"]["settings"] if s["name"] == set_with_spaces
    )
    assert t_set["sheet"].startswith("assets/plates/")
    assert t_set["sheet"].endswith("_sheet.png")
    assert set(t_set["panels"].keys()) == {"wide", "reverse", "side", "detail"}
    for rel_path in t_set["panels"].values():
        assert rel_path.startswith("assets/plates/")
        assert not rel_path.startswith("/")
        assert client.get(f"/api/projects/{pid}/files/{rel_path}").status_code == 200


def test_shot_sketch_upload_analyze_reset_and_delete(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _create_planned_demo_project(client, title="Shot Sketch Test")
    pid = proj["id"]
    shot_id = proj["manifest"]["shots"][0]["id"]

    # Approve prompts & generate stills first so we can verify reset_still behavior
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200

    # Invalid shot_id -> 400; unknown shot_id -> 404
    assert (
        client.post(
            f"/api/projects/{pid}/shots/bad..id/sketch",
            files={"file": ("sketch.png", _png_bytes(), "image/png")},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/projects/{pid}/shots/shot_999/sketch",
            files={"file": ("sketch.png", _png_bytes(), "image/png")},
        ).status_code
        == 404
    )

    # Upload sketch with reset_still=true
    sketch_bytes = _png_bytes((220, 220, 220), size=(320, 180))
    up = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/sketch",
        files={"file": ("rough.png", sketch_bytes, "image/png")},
        data={"analyze_with_llm": "false", "reset_still": "true"},
    )
    assert up.status_code == 200, up.text
    up_body = up.json()
    up_shot = next(s for s in up_body["manifest"]["shots"] if s["id"] == shot_id)
    assert up_shot["sketch_image"] == f"assets/sketches/{shot_id}.png"
    assert up_shot["still"]["status"] == "pending"
    assert up_shot["still"]["selected_attempt"] is None
    assert up_body["still_approvals"][shot_id] == "pending"
    assert up_body["video_approvals"][shot_id] == "pending"
    assert up_body["video_prompts_approved"] is False
    assert up_body["stage"] == "stills_review"
    assert client.get(f"/api/projects/{pid}/files/{up_shot['sketch_image']}").status_code == 200

    # Non-demo mode analyze_with_llm=true exercises scoped_project + sketch_guidance
    recorded_ops: list[OperationContext] = []

    class _RecordingHook:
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

    set_extensions(SongFilmExtensions(execution_hook=_RecordingHook()))
    patch_mode = client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False})
    assert patch_mode.status_code == 200, patch_mode.text

    def _fake_attach(
        project_dir: Any,
        sid: str,
        image: Path | None = None,
        *,
        clear: bool = False,
        analyze_with_llm: bool = False,
        reset_still: bool = False,
    ) -> Path | None:
        del clear, reset_still
        assert analyze_with_llm is True
        proj_obj = service.open_project(pid)
        assert image is not None and image.is_file()
        dst = proj_obj.sketch_path(sid)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(image.read_bytes())
        with proj_obj.edit_manifest() as m:
            sh = m.shot(sid)
            sh.sketch_image = proj_obj.rel(dst)
            sh.sketch_guidance = "Subject centered at eye level, doorway left."
        return dst

    monkeypatch.setattr(mvd_api, "attach_shot_sketch", _fake_attach)
    up_llm = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/sketch",
        files={"file": ("rough2.png", sketch_bytes, "image/png")},
        data={"analyze_with_llm": "true", "reset_still": "false"},
    )
    assert up_llm.status_code == 200, up_llm.text
    llm_body = up_llm.json()
    llm_shot = next(s for s in llm_body["manifest"]["shots"] if s["id"] == shot_id)
    assert llm_shot["sketch_guidance"] == "Subject centered at eye level, doorway left."
    assert (
        "Subject centered at eye level, doorway left."
        in llm_body["composed_prompts"][shot_id]["composed_still_prompt"]
    )
    assert any(op.metadata.get("sketch_analyze") is True for op in recorded_ops)

    # Restore original attach_shot_sketch and test DELETE /sketch
    monkeypatch.undo()
    sketch_rel = llm_shot["sketch_image"]
    deleted = client.delete(f"/api/projects/{pid}/shots/{shot_id}/sketch?reset_still=true")
    assert deleted.status_code == 200, deleted.text
    del_body = deleted.json()
    del_shot = next(s for s in del_body["manifest"]["shots"] if s["id"] == shot_id)
    assert del_shot["sketch_image"] is None
    assert del_shot["sketch_guidance"] == ""
    assert client.get(f"/api/projects/{pid}/files/{sketch_rel}").status_code == 404


def test_draft_grid_modes_and_prompt_plate_angle_persistence(client: TestClient) -> None:
    proj = _create_planned_demo_project(client, title="Draft Grid & Plate Angle")
    pid = proj["id"]
    shots = proj["manifest"]["shots"]
    first_shot_id = shots[0]["id"]
    set_name = shots[0]["setting"]

    # Generate & lock plate + turnaround so composed_prompts exercises plate_angle selection
    gen_plate = client.post(
        f"/api/projects/{pid}/plates/generate", json={"set_name": set_name, "count": 1}
    )
    assert gen_plate.status_code == 200
    plate_cand = gen_plate.json()["plate_candidates"][0]
    assert (
        client.post(
            f"/api/projects/{pid}/plates/lock",
            json={"image_path": plate_cand, "set_name": set_name},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/projects/{pid}/plates/{set_name}/turnaround", json={"count": 1}
        ).status_code
        == 200
    )

    # PUT /prompts persists plate_angle and clears on explicit null, preserves when omitted
    set_angle = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": first_shot_id, "plate_angle": "reverse"}]},
    )
    assert set_angle.status_code == 200, set_angle.text
    assert set_angle.json()["manifest"]["shots"][0]["plate_angle"] == "reverse"

    omit_angle = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": first_shot_id, "framing": "medium"}]},
    )
    assert omit_angle.status_code == 200
    assert omit_angle.json()["manifest"]["shots"][0]["plate_angle"] == "reverse"

    clear_angle = client.put(
        f"/api/projects/{pid}/prompts",
        json={"shots": [{"id": first_shot_id, "plate_angle": None}]},
    )
    assert clear_angle.status_code == 200
    assert clear_angle.json()["manifest"]["shots"][0]["plate_angle"] is None

    # draft-grid stills requires prompts_approved
    unapproved = client.post(f"/api/projects/{pid}/draft-grid", json={"mode": "stills"})
    assert unapproved.status_code == 400

    # draft-grid sheet mode works even before prompts_approved
    sheet_only = client.post(
        f"/api/projects/{pid}/draft-grid",
        json={"mode": "sheet", "layout": "2x2", "shots": [s["id"] for s in shots[:2]]},
    )
    assert sheet_only.status_code == 200, sheet_only.text
    sheet_body = sheet_only.json()
    assert len(sheet_body["manifest"]["draft_grids"]) >= 1
    grid = sheet_body["manifest"]["draft_grids"][0]
    assert grid["sheet_path"].startswith("assets/draft_grids/")
    assert client.get(f"/api/projects/{pid}/files/{grid['sheet_path']}").status_code == 200

    # Approve prompts -> draft-grid stills slices into shot still attempts
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills_grid = client.post(
        f"/api/projects/{pid}/draft-grid",
        json={
            "mode": "stills",
            "layout": "auto",
            "shots": [s["id"] for s in shots[:2]],
            "overwrite": True,
        },
    )
    assert stills_grid.status_code == 200, stills_grid.text
    stills_body = stills_grid.json()
    assert stills_body["stage"] == "stills_review"
    for sid in [s["id"] for s in shots[:2]]:
        sh = next(item for item in stills_body["manifest"]["shots"] if item["id"] == sid)
        assert len(sh["still"]["attempts"]) == 1
        assert sh["draft_grid_sheet"] is not None
        assert sh["draft_grid_sheet"].startswith("assets/draft_grids/")
        assert stills_body["still_approvals"][sid] == "pending"

    # draft-grid r2v generates multi-cut video clips & transitions to videos_review
    r2v_grid = client.post(
        f"/api/projects/{pid}/draft-grid",
        json={"mode": "r2v", "layout": "2x2", "shots": [s["id"] for s in shots[:2]]},
    )
    assert r2v_grid.status_code == 200, r2v_grid.text
    r2v_body = r2v_grid.json()
    assert r2v_body["stage"] == "videos_review"
    for sid in [s["id"] for s in shots[:2]]:
        sh = next(item for item in r2v_body["manifest"]["shots"] if item["id"] == sid)
        assert sh["allow_cuts"] is True
        assert len(sh["video"]["attempts"]) == 1
        assert r2v_body["video_approvals"][sid] == "pending"

    # Unknown shot id -> 404
    bad_shot = client.post(
        f"/api/projects/{pid}/draft-grid",
        json={"mode": "stills", "shots": ["nonexistent_shot"]},
    )
    assert bad_shot.status_code == 404

    # BROLL shot type with no still_tpl set_image still handles sketch prompt composition
    broll_id = next(
        (s["id"] for s in shots if s["type"] == ShotType.BROLL.value),
        shots[-1]["id"],
    )
    assert (
        client.put(
            f"/api/projects/{pid}/prompts",
            json={"shots": [{"id": broll_id, "type": "broll"}]},
        ).status_code
        == 200
    )
    broll_sketch = client.post(
        f"/api/projects/{pid}/shots/{broll_id}/sketch",
        files={"file": ("broll_sketch.png", _png_bytes((150, 150, 150)), "image/png")},
    )
    assert broll_sketch.status_code == 200, broll_sketch.text
    broll_prompt = broll_sketch.json()["composed_prompts"][broll_id][
        "composed_still_prompt"
    ].lower()
    assert "rough" in broll_prompt and "sketch" in broll_prompt
