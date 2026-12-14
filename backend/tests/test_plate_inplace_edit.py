# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for OSS SongFilm in-place plate editing and set_dressing support."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from songfilm_api import service
from songfilm_api.main import app
from songfilm_api.schemas import EditPlateRequest


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), (80, 100, 120)).save(buf, format="PNG")
    return buf.getvalue()


def test_edit_plate_request_validation() -> None:
    req = EditPlateRequest(instruction="  Move lamp forward  ", angle="reverse", count=2, lock=True)
    assert req.instruction == "Move lamp forward"
    assert req.angle == "reverse"

    with pytest.raises(ValidationError):
        EditPlateRequest(instruction="   ")

    with pytest.raises(ValidationError):
        EditPlateRequest(instruction="Move chair", angle="overhead")  # type: ignore[arg-type]


def test_edit_plate_endpoint_calls_mvd_edit_plate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("songfilm_api.routers.projects.require_compatible_ffmpeg", lambda: None)

    from songfilm_api import db as songfilm_db

    songfilm_db.init_db()
    with TestClient(app) as client:
        created = client.post(
            "/api/projects",
            json={"title": "Plate Edit OSS", "demo_mode": True},
        )
        assert created.status_code in (200, 201)
        pid = created.json()["id"]

        # Create a minimal manifest with a locked plate on disk.
        proj = service.open_project(pid)
        from mvdirector.models import (
            AudioSlice,
            Character,
            Framing,
            Manifest,
            SetDesign,
            Shot,
            ShotType,
            VisualBible,
        )

        plate_rel = "assets/plates/diner_booth.png"
        plate_abs = proj.path(plate_rel)
        plate_abs.parent.mkdir(parents=True, exist_ok=True)
        plate_abs.write_bytes(_png_bytes())

        manifest = Manifest(
            title="Plate Edit OSS",
            duration=4.0,
            fps=24,
            character=Character(name="Lead", appearance="short hair"),
            visual_bible=VisualBible(
                concept="Diner scene",
                style="35mm film",
                palette="warm amber",
                lighting="tungsten",
                settings=[
                    SetDesign(
                        name="Diner Booth",
                        description="Vinyl booth by window",
                        set_dressing=["ceramic mugs", "chrome napkin holder"],
                        plate=plate_rel,
                    )
                ],
            ),
            shots=[
                Shot(
                    id="s001",
                    index=0,
                    type=ShotType.PERFORMANCE,
                    section="verse_1",
                    start=0.0,
                    end=4.0,
                    framing=Framing.MEDIUM,
                    setting="Diner Booth",
                    still_prompt="Lead seated at booth.",
                    motion_prompt="Subtle breath.",
                    audio_slice=AudioSlice(
                        path="audio/s001.wav", start=0.0, end=4.0, head_handle=0.0
                    ),
                    num_frames=49,
                )
            ],
        )
        proj.save_manifest(manifest)

        captured: dict[str, Any] = {}

        def _fake_edit_plate(
            scoped: Any,
            set_name: str,
            instruction: str,
            **kwargs: Any,
        ) -> Any:
            captured["set_name"] = set_name
            captured["instruction"] = instruction
            captured["kwargs"] = kwargs
            return None

        monkeypatch.setattr(service.mvd_api, "edit_plate", _fake_edit_plate)
        resp = client.post(
            f"/api/projects/{pid}/plates/Diner%20Booth/edit",
            json={"instruction": "Move the tabletop lamp toward the front corner", "count": 1},
        )
        assert resp.status_code == 200, resp.text
        assert captured["set_name"] == "Diner Booth"
        assert captured["instruction"] == "Move the tabletop lamp toward the front corner"
        detail = resp.json()
        assert detail["manifest"]["visual_bible"]["settings"][0]["set_dressing"] == [
            "ceramic mugs",
            "chrome napkin holder",
        ]

        # Black-box boundaries: never reach the image model on invalid input.
        calls_before = dict(captured)
        missing_panel = client.post(
            f"/api/projects/{pid}/plates/Diner%20Booth/edit",
            json={"instruction": "Move lamp", "angle": "reverse"},
        )
        assert missing_panel.status_code == 400
        assert "reverse" in missing_panel.json()["detail"]
        unknown_set = client.post(
            f"/api/projects/{pid}/plates/Nowhere/edit", json={"instruction": "Move lamp"}
        )
        assert unknown_set.status_code == 404
        blank = client.post(
            f"/api/projects/{pid}/plates/Diner%20Booth/edit", json={"instruction": "   "}
        )
        assert blank.status_code == 422
        bad_angle = client.post(
            f"/api/projects/{pid}/plates/Diner%20Booth/edit",
            json={"instruction": "Move lamp", "angle": "../../etc"},
        )
        assert bad_angle.status_code == 422
        too_many = client.post(
            f"/api/projects/{pid}/plates/Diner%20Booth/edit",
            json={"instruction": "Move lamp", "count": 50},
        )
        assert too_many.status_code == 422
        extra_field = client.post(
            f"/api/projects/{pid}/plates/Diner%20Booth/edit",
            json={"instruction": "Move lamp", "mask": "/etc/passwd"},
        )
        assert extra_field.status_code == 422
        assert captured == calls_before


def test_plate_edit_is_a_known_pipeline_stage() -> None:
    from typing import get_args

    from songfilm_api.extensions import PipelineStage

    assert "plate_edit" in get_args(PipelineStage)
