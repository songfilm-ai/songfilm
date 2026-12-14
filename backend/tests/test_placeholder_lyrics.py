# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests ensuring starter CLI placeholder lyrics never persist or leak in SongFilm."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from songfilm_api import service


def test_create_project_clears_starter_lyrics_placeholder_on_disk(
    client: TestClient,
) -> None:
    resp = client.post(
        "/api/projects",
        json={"title": "Placeholder Guard Track", "demo_mode": True},
    )
    assert resp.status_code == 201, resp.text
    detail = resp.json()
    pid = detail["id"]

    # Frontend receives empty lyrics_text AND disk file has no CLI placeholder text.
    assert detail["inputs"]["lyrics_text"] == ""
    project = service.open_project(pid, read_only=True)
    lyrics_path = project.root / "inputs" / "lyrics.txt"
    assert lyrics_path.is_file()
    on_disk = lyrics_path.read_text(encoding="utf-8")
    assert on_disk == ""
    assert "Replace this file" not in on_disk
    assert "Paste the same lyrics" not in on_disk


def test_is_placeholder_lyrics_detects_template_and_preserves_real_lyrics() -> None:
    starter = (
        "[Verse 1]\n"
        "Replace this file with your lyrics, one line per sung line\n"
        "Section tags in square brackets are kept as labels, not sung\n\n"
        "[Chorus]\n"
        "Paste the same lyrics you gave Suno\n"
    )
    assert service._is_placeholder_lyrics(starter) is True
    assert service._is_placeholder_lyrics("") is False
    assert (
        service._is_placeholder_lyrics("[Verse 1]\nReplace this silence with a brighter chord\n")
        is False
    )


def test_burst_project_creation_never_leaks_placeholder_lyrics(client: TestClient) -> None:
    for idx in range(10):
        resp = client.post(
            "/api/projects",
            json={"title": f"Burst Track {idx}", "demo_mode": True},
        )
        assert resp.status_code == 201, resp.text
        detail = resp.json()
        assert detail["inputs"]["lyrics_text"] == ""
        project = service.open_project(detail["id"], read_only=True)
        assert (project.root / "inputs" / "lyrics.txt").read_text(encoding="utf-8") == ""


_STARTER = (
    "[Verse 1]\n"
    "Replace this file with your lyrics, one line per sung line\n"
    "Section tags in square brackets are kept as labels, not sung\n\n"
    "[Chorus]\n"
    "Paste the same lyrics you gave Suno\n"
)


def test_mix_project_creation_also_clears_placeholder_lyrics(client: TestClient) -> None:
    resp = client.post(
        "/api/projects",
        json={"title": "Mix Placeholder Guard", "demo_mode": True, "mode": "mix"},
    )
    assert resp.status_code == 201, resp.text
    project = service.open_project(resp.json()["id"], read_only=True)
    assert (project.root / "inputs" / "lyrics.txt").read_text(encoding="utf-8") == ""


def test_real_lyrics_below_template_are_not_treated_as_placeholder() -> None:
    # Users who type their lyrics under the template must not have them hidden or overwritten.
    edited = _STARTER + "\n[Verse 2]\nMy own line about the harbor lights\n"
    assert service._is_placeholder_lyrics(edited) is False
    assert service._is_placeholder_lyrics("﻿" + _STARTER.replace("\n", "\r\n")) is True


def test_placeholder_fallback_without_upstream_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(service.mvd_tuning, "is_starter_input_text", raising=False)
    assert service._is_placeholder_lyrics(_STARTER) is True
    assert service._is_placeholder_lyrics("﻿" + _STARTER.replace("\n", "\r\n")) is True
    assert service._is_placeholder_lyrics(_STARTER + "[Bridge]\nA real sung line\n") is False
    assert service._is_placeholder_lyrics("[Verse 1]\nJust my song\n") is False
