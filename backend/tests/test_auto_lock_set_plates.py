# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for automatic set-plate generation and locking under skip_preflight=True."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from mvdirector.errors import ConfigError
from mvdirector.models import (
    AudioSlice,
    Character,
    Framing,
    Manifest,
    ReferenceSet,
    SetDesign,
    Shot,
    ShotType,
    VisualBible,
    WardrobeState,
)
from mvdirector.project import Project

from songfilm_api import service


def _build_project(client: TestClient, *, locked_first_set: bool = False) -> Project:
    created = client.post("/api/projects", json={"title": "Auto Plate Test", "demo_mode": True})
    assert created.status_code == 201
    proj = service.open_project(created.json()["id"])
    manifest = Manifest(
        title="Auto Plate Test",
        duration=12.0,
        fps=24,
        character=Character(
            name="Lead",
            appearance="Singer",
            wardrobe=[WardrobeState(id="base", description="Denim jacket")],
            references={
                "base": ReferenceSet(
                    sheet="assets/reference/base_sheet.png",
                    panels={"front": "assets/reference/base_front.png"},
                )
            },
        ),
        visual_bible=VisualBible(
            concept="A touring singer crosses three coastal locations.",
            style="35mm film",
            palette="Warm amber and cool teal",
            lighting="Natural light",
            settings=[
                SetDesign(
                    name="Coastal Highway",
                    description="Two-lane coastal highway at dawn.",
                    plate="assets/plates/coastal_highway.png" if locked_first_set else None,
                ),
                SetDesign(
                    name="Brick Studio",
                    description="Warm brick rehearsal studio at night.",
                    plate=None,
                ),
                SetDesign(
                    name="Unused Alley",
                    description="Empty cobblestone alley.",
                    plate=None,
                ),
            ],
        ),
        shots=[
            Shot(
                id="s001",
                index=0,
                start=0.0,
                end=4.0,
                audio_slice=AudioSlice(
                    path="assets/audio/s001.wav", start=0.0, end=4.0, head_handle=0.0
                ),
                num_frames=96,
                type=ShotType.LIPSYNC,
                framing=Framing.MEDIUM_CLOSE,
                setting="Coastal Highway",
                wardrobe="base",
            ),
            Shot(
                id="s002",
                index=1,
                start=4.0,
                end=8.0,
                audio_slice=AudioSlice(
                    path="assets/audio/s002.wav", start=4.0, end=8.0, head_handle=0.0
                ),
                num_frames=96,
                type=ShotType.BROLL,
                framing=Framing.WIDE,
                setting="Brick Studio",
            ),
        ],
    )
    proj.save_manifest(manifest)
    return proj


def test_ensure_reference_auto_locks_missing_used_set_plates(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    proj = _build_project(client, locked_first_set=True)
    plate_file = tmp_path / "brick_plate.png"
    plate_file.write_bytes(b"png")

    plate_gen_calls: list[dict[str, object]] = []
    plate_lock_calls: list[dict[str, object]] = []

    class _FakeTemplate:
        def accepts(self, name: str) -> bool:
            return name in ("reference_image", "set_image")

    def _fake_gen_plates(_p: object, **kwargs: object) -> dict[str, list[Path]]:
        plate_gen_calls.append(kwargs)
        return {str(kwargs["set_name"]): [plate_file]}

    monkeypatch.setattr(service, "load_templates", lambda _p, _names: {"still": _FakeTemplate()})
    monkeypatch.setattr(service.mvd_api, "generate_plates", _fake_gen_plates)
    monkeypatch.setattr(
        service.mvd_api,
        "lock_plate",
        lambda _p, path, **kwargs: plate_lock_calls.append({"path": path, **kwargs}),
    )

    # Targeting only s001 (whose set plate is already locked) generates nothing.
    service._ensure_reference_if_needed(proj, provider=None, skip_preflight=True, shot_ids=["s001"])
    assert plate_gen_calls == []
    assert plate_lock_calls == []

    # Full run generates & locks only missing USED sets (Brick Studio), skipping Coastal Highway
    # (already locked) and Unused Alley (no target shots use it).
    service._ensure_reference_if_needed(proj, provider=None, skip_preflight=True)
    assert len(plate_gen_calls) == 1
    assert plate_gen_calls[0]["set_name"] == "Brick Studio"
    assert plate_gen_calls[0]["count"] == 1
    assert plate_lock_calls == [{"path": plate_file, "set_name": "Brick Studio"}]


def test_ensure_reference_skips_plates_when_preflight_disabled_or_config_error(
    client: TestClient, monkeypatch
) -> None:
    proj = _build_project(client, locked_first_set=False)
    calls: list[str] = []

    class _FakeTemplate:
        def accepts(self, name: str) -> bool:
            return name in ("reference_image", "set_image")

    def _failing_gen_plates(_p: object, **kwargs: object) -> dict[str, list[Path]]:
        calls.append(str(kwargs["set_name"]))
        raise ConfigError("plate workflow missing")

    monkeypatch.setattr(service, "load_templates", lambda _p, _names: {"still": _FakeTemplate()})
    monkeypatch.setattr(service.mvd_api, "generate_plates", _failing_gen_plates)

    # skip_preflight=False never touches plates.
    service._ensure_reference_if_needed(proj, provider=None, skip_preflight=False)
    assert calls == []

    # ConfigError degrades gracefully with a warning rather than crashing still generation.
    service._ensure_reference_if_needed(proj, provider=None, skip_preflight=True)
    assert calls == ["Coastal Highway", "Brick Studio"]
