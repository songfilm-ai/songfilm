# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests verifying concurrent shot approvals are preserved across renders."""

from __future__ import annotations

import io
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from songfilm_api import service
from songfilm_api.service import _save_project_meta, get_project_row


def _wav_bytes(duration_s: float = 6.0, sr: int = 22050) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def test_regenerate_batch_preserves_concurrent_approval_on_unrelated_shot(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Approving Shot B while Shot A regenerates must survive batch completion."""
    created = client.post(
        "/api/projects",
        json={
            "title": "Concurrent Merge Track",
            "music_style": "Ambient electronic",
            "director_guidance": "Minimal geometric stage lighting",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])

    prep = client.post(
        f"/api/projects/{pid}/prepare",
        files={"file": ("track.wav", _wav_bytes(6.0), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200, planned.text
    shots = [str(s["id"]) for s in planned.json()["manifest"]["shots"]]
    assert len(shots) >= 2
    shot_a, shot_b = shots[0], shots[1]

    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills = client.post(f"/api/projects/{pid}/stills/generate", json={"draft": True})
    assert stills.status_code == 200, stills.text

    # Simulate an out-of-band concurrent approval of Shot B occurring mid-generation of Shot A
    orig_generate = service.mvd_api.generate

    def _generate_with_concurrent_approval(*args: Any, **kwargs: Any) -> Any:
        row = get_project_row(pid)
        updated_approvals = dict(row["still_approvals"])
        updated_approvals[shot_b] = "approved"
        _save_project_meta(pid, still_approvals=updated_approvals)
        return orig_generate(*args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "generate", _generate_with_concurrent_approval)

    res = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={"target": "still", "shot_ids": [shot_a]},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    # Shot A resets to pending for review, while Shot B's concurrent approval MUST survive!
    assert body["still_approvals"][shot_a] == "pending"
    assert body["still_approvals"][shot_b] == "approved"
