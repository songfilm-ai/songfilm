# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Gate 2 Challenger regression tests for OSS concurrency & 409 guards."""

from __future__ import annotations

import io
import threading
import time
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from songfilm_api import service


def _wav_bytes(duration_s: float = 4.0, sr: int = 22050) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def test_oss_autopilot_returns_409_when_async_stage_job_is_active(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: POST /autopilot must return 409 when is_project_busy(project_id) is True."""
    created = client.post(
        "/api/projects",
        json={"title": "OSS Autopilot 409 Guard", "demo_mode": True},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert (
        client.post(
            f"/api/projects/{pid}/prepare",
            files={"file": ("track.wav", _wav_bytes(4.0), "audio/wav")},
        ).status_code
        == 200
    )

    started = threading.Event()
    release = threading.Event()
    orig_plan = service.analyze_and_plan_prompts

    def _blocking_plan(*args: Any, **kwargs: Any) -> Any:
        started.set()
        release.wait(timeout=5.0)
        return orig_plan(*args, **kwargs)

    monkeypatch.setattr(service, "analyze_and_plan_prompts", _blocking_plan)

    first = client.post(f"/api/projects/{pid}/plan?async_mode=true", json={"force": True})
    assert first.status_code == 202, first.text
    assert started.wait(timeout=3.0)

    try:
        ap_resp = client.post(
            f"/api/projects/{pid}/autopilot",
            json={"draft": True, "checkpoints": ["casting"]},
        )
        assert ap_resp.status_code == 409, ap_resp.text
    finally:
        release.set()

    deadline = time.monotonic() + 60.0
    while service.is_project_busy(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
