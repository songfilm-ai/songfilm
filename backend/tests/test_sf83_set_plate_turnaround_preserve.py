# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-83 OSS API set-plate turnaround preservation and multi-angle fallback."""

from __future__ import annotations

import inspect
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector import api as mvd_api
from mvdirector.models import (
    PLATE_ANGLE_NAMES,
    AudioSlice,
    Character,
    Framing,
    Manifest,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
)
from PIL import Image
from pydantic import ValidationError

from songfilm_api import db as songfilm_db
from songfilm_api import service
from songfilm_api.main import app
from songfilm_api.schemas import GeneratePlateTurnaroundRequest

_SUPPORTS_PANEL_SOURCES = "panel_sources" in SetDesign.model_fields
_SUPPORTS_SET_TURNAROUND_PRESERVE = (
    _SUPPORTS_PANEL_SOURCES
    and "preserve_uploaded_angles"
    in inspect.signature(mvd_api.generate_plate_turnaround).parameters
)


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (128, 72), color).save(buf, format="PNG")
    return buf.getvalue()


def test_generate_plate_turnaround_request_defaults_and_strictness() -> None:
    default_req = GeneratePlateTurnaroundRequest()
    assert default_req.preserve_uploaded_angles is True

    explicit_false = GeneratePlateTurnaroundRequest(preserve_uploaded_angles=False)
    assert explicit_false.preserve_uploaded_angles is False

    with pytest.raises(ValidationError):
        GeneratePlateTurnaroundRequest(unknown_flag=True)  # type: ignore[call-arg]


def test_plate_turnaround_endpoint_threads_preserve_uploaded_angles_and_panel_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turnaround endpoint accepts panel-only sets and threads preserve_uploaded_angles."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("songfilm_api.routers.projects.require_compatible_ffmpeg", lambda: None)

    songfilm_db.init_db()
    with TestClient(app) as client:
        created = client.post(
            "/api/projects",
            json={"title": "Multi-Angle Set OSS", "demo_mode": True},
        )
        assert created.status_code in (200, 201)
        pid = created.json()["id"]

        proj = service.open_project(pid)
        rev_rel = "assets/plates/rehearsal_room/rehearsal_room_reverse.png"
        rev_abs = proj.path(rev_rel)
        rev_abs.parent.mkdir(parents=True, exist_ok=True)
        rev_abs.write_bytes(_png_bytes((30, 180, 60)))

        set_payload: dict[str, Any] = {
            "name": "Rehearsal Room",
            "description": "Compact studio room",
            "plate": None,
            "plate_is_user_photo": True,
            "panels": {"reverse": rev_rel},
        }
        if _SUPPORTS_PANEL_SOURCES:
            set_payload["panel_sources"] = {"reverse": "original"}

        manifest = Manifest(
            title="Multi-Angle Set OSS",
            duration=4.0,
            fps=24,
            character=Character(name="Lead", appearance="short hair"),
            visual_bible=VisualBible(
                concept="Studio performance",
                style="live-action",
                palette="warm tungsten",
                lighting="practical lamps",
                settings=[
                    SetDesign.model_validate(set_payload),
                    SetDesign(
                        name="Empty Stage",
                        description="Unplated stage",
                        plate=None,
                        panels={},
                    ),
                    SetDesign(
                        name="Missing Panel Room",
                        description="Room with dangling panel path",
                        plate=None,
                        panels={"reverse": "assets/plates/missing_room/missing_reverse.png"},
                    ),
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
                    setting="Rehearsal Room",
                    still_prompt="Performer in room.",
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

        def _fake_generate_plate_turnaround(
            scoped: Any,
            set_name: str,
            **kwargs: Any,
        ) -> Any:
            captured["set_name"] = set_name
            captured["kwargs"] = kwargs
            return None

        monkeypatch.setattr(
            service.mvd_api, "generate_plate_turnaround", _fake_generate_plate_turnaround
        )
        resp = client.post(
            f"/api/projects/{pid}/plates/Rehearsal%20Room/turnaround",
            json={"count": 1, "lock": True},
        )
        assert resp.status_code == 200, resp.text
        assert captured["set_name"] == "Rehearsal Room"
        assert captured["kwargs"]["preserve_uploaded_angles"] is True

        resp_false = client.post(
            f"/api/projects/{pid}/plates/Rehearsal%20Room/turnaround",
            json={"count": 1, "lock": True, "preserve_uploaded_angles": False},
        )
        assert resp_false.status_code == 200, resp_false.text
        assert captured["kwargs"]["preserve_uploaded_angles"] is False

        # Empty body still defaults to preserve_uploaded_angles=True with explicit signature.
        explicit_captured: dict[str, Any] = {}

        def _fake_explicit_new_mvd(
            scoped: Any,
            set_name: str,
            *,
            count: int = 1,
            lock: bool = True,
            inset: float = 0.012,
            preserve_uploaded_angles: bool = True,
            comfy_provider: Any = None,
            cancel_event: Any = None,
            max_gpu_seconds: float | None = None,
        ) -> Any:
            explicit_captured["set_name"] = set_name
            explicit_captured["preserve_uploaded_angles"] = preserve_uploaded_angles
            return None

        monkeypatch.setattr(service.mvd_api, "generate_plate_turnaround", _fake_explicit_new_mvd)
        resp_empty = client.post(f"/api/projects/{pid}/plates/Rehearsal%20Room/turnaround")
        assert resp_empty.status_code == 200, resp_empty.text
        assert explicit_captured == {
            "set_name": "Rehearsal Room",
            "preserve_uploaded_angles": True,
        }

        # Older mvdirector signature (no preserve_uploaded_angles and no **kwargs) must not crash.
        legacy_captured: dict[str, Any] = {}

        def _fake_legacy_mvd(
            scoped: Any,
            set_name: str,
            *,
            count: int = 1,
            lock: bool = True,
            inset: float = 0.012,
            comfy_provider: Any = None,
            cancel_event: Any = None,
            max_gpu_seconds: float | None = None,
        ) -> Any:
            legacy_captured["set_name"] = set_name
            legacy_captured["count"] = count
            legacy_captured["lock"] = lock
            return None

        monkeypatch.setattr(service.mvd_api, "generate_plate_turnaround", _fake_legacy_mvd)
        resp_legacy = client.post(
            f"/api/projects/{pid}/plates/Rehearsal%20Room/turnaround",
            json={"count": 1, "lock": True, "preserve_uploaded_angles": False},
        )
        assert resp_legacy.status_code == 200, resp_legacy.text
        assert legacy_captured == {"set_name": "Rehearsal Room", "count": 1, "lock": True}

        # Boundary: sets with no seed plate/panel or missing panel file fail fast with 400.
        legacy_before = dict(legacy_captured)
        no_seed = client.post(f"/api/projects/{pid}/plates/Empty%20Stage/turnaround", json={})
        assert no_seed.status_code == 400
        missing_file = client.post(
            f"/api/projects/{pid}/plates/Missing%20Panel%20Room/turnaround", json={}
        )
        assert missing_file.status_code == 400
        assert legacy_captured == legacy_before


@pytest.mark.skipif(
    not _SUPPORTS_SET_TURNAROUND_PRESERVE,
    reason="Requires mvdirector with SetDesign.panel_sources and preserve_uploaded_angles",
)
def test_plate_turnaround_endpoint_direct_bypass_when_all_four_angles_uploaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When all 4 angles are original photos, turnaround composes sheet with zero GPU calls."""
    monkeypatch.setenv("SONGFILM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("songfilm_api.routers.projects.require_compatible_ffmpeg", lambda: None)

    songfilm_db.init_db()
    with TestClient(app) as client:
        pid = client.post(
            "/api/projects",
            json={"title": "Direct 4-Angle Set", "demo_mode": False},
        ).json()["id"]

        proj = service.open_project(pid)
        colors = {
            "wide": (200, 30, 30),
            "reverse": (30, 200, 30),
            "side": (30, 30, 200),
            "detail": (210, 190, 30),
        }
        panels: dict[str, str] = {}
        for angle in PLATE_ANGLE_NAMES:
            rel = f"assets/plates/loft/loft_{angle}.png"
            dest = proj.path(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(_png_bytes(colors[angle]))
            panels[angle] = rel

        loft_payload: dict[str, Any] = {
            "name": "Loft",
            "description": "Bright loft",
            "plate": panels["wide"],
            "plate_is_user_photo": True,
            "panels": panels,
            "panel_sources": {angle: "original" for angle in PLATE_ANGLE_NAMES},
        }
        manifest = Manifest(
            title="Direct 4-Angle Set",
            duration=4.0,
            fps=24,
            character=Character(name="Lead", appearance="jacket"),
            visual_bible=VisualBible(
                concept="Room",
                style="live-action",
                palette="natural",
                lighting="daylight",
                settings=[SetDesign.model_validate(loft_payload)],
            ),
            shots=[
                Shot(
                    id="s001",
                    index=0,
                    type=ShotType.PERFORMANCE,
                    section="verse_1",
                    start=0.0,
                    end=4.0,
                    framing=Framing.WIDE,
                    setting="Loft",
                    still_prompt="Wide room shot.",
                    motion_prompt="Slow drift.",
                    audio_slice=AudioSlice(
                        path="audio/s001.wav", start=0.0, end=4.0, head_handle=0.0
                    ),
                    num_frames=49,
                )
            ],
        )
        proj.save_manifest(manifest)

        class _FailIfLeasedProvider:
            def lease(self, _project: Any) -> Any:
                raise AssertionError("GPU provider must not be leased when all 4 angles are real")

        monkeypatch.setattr(
            service, "_comfy_provider", lambda *args, **kwargs: _FailIfLeasedProvider()
        )
        resp = client.post(f"/api/projects/{pid}/plates/Loft/turnaround", json={"lock": True})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        set_out = body["manifest"]["visual_bible"]["settings"][0]
        assert set_out["sheet"] is not None
        sheet_path = proj.path(set_out["sheet"])
        assert sheet_path.is_file()
        assert set_out["plate_is_user_photo"] is True
        assert set_out["panel_sources"] == {angle: "original" for angle in PLATE_ANGLE_NAMES}

        # Verify each 2x2 quadrant preserves its corresponding uploaded original angle.
        with Image.open(sheet_path) as sheet_img:
            rgb = sheet_img.convert("RGB")
            w, h = rgb.size
            quadrant_centers = {
                "wide": (w // 4, h // 4),
                "reverse": (3 * w // 4, h // 4),
                "side": (w // 4, 3 * h // 4),
                "detail": (3 * w // 4, 3 * h // 4),
            }
            for angle, pos in quadrant_centers.items():
                assert rgb.getpixel(pos) == colors[angle]
