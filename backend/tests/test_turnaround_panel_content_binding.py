# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Turnaround grid crops are rebound by content before they become identity references."""

from __future__ import annotations

from typing import Any

import pytest
from mvdirector.generation import reference as mvd_reference
from PIL import Image

from songfilm_api import service


def _panels() -> dict[str, Image.Image]:
    names = ("front", "profile", "back", "face")
    return {n: Image.new("RGB", (8, 8), (i * 40, 0, 0)) for i, n in enumerate(names)}


def test_grid_panels_use_mvdirector_content_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_assign(panels: dict[str, Image.Image]) -> tuple[dict[str, Image.Image], list[str]]:
        calls.append(panels)
        swapped = dict(panels)
        swapped["face"], swapped["back"] = panels["back"], panels["face"]
        return swapped, ["'face' rebound from the 'back' quadrant"]

    monkeypatch.setattr(mvd_reference, "assign_grid_panels_by_content", fake_assign, raising=False)
    src = _panels()
    out = service._assign_grid_panels_by_content(src, layout="grid")
    assert len(calls) == 1
    assert out["face"] is src["back"]
    assert out["back"] is src["face"]


def test_non_grid_layouts_and_older_mvdirector_keep_positional_panels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = _panels()
    monkeypatch.setattr(
        mvd_reference,
        "assign_grid_panels_by_content",
        lambda _p: pytest.fail("must not run for non-grid layouts"),
        raising=False,
    )
    assert service._assign_grid_panels_by_content(src, layout="row") is src
    monkeypatch.delattr(mvd_reference, "assign_grid_panels_by_content", raising=False)
    assert service._assign_grid_panels_by_content(src, layout="grid") is src
