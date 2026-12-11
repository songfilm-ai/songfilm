# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""``POST /api/projects/{id}/analyze``: analysis before planning, reused by a later plan."""

from __future__ import annotations

import io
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


def _wait_until(predicate: Any, *, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for the analyze job.")


def _create_project(
    client: TestClient,
    title: str = "Analyze Only",
    *,
    guidance: str = "Moody night rooftops",
) -> str:
    created = client.post(
        "/api/projects",
        json={
            "title": title,
            "music_style": "Indie synthwave",
            "director_guidance": guidance,
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


def _upload_song(client: TestClient, project_id: str) -> None:
    prep = client.post(
        f"/api/projects/{project_id}/prepare",
        files={"file": ("track.wav", _wav_bytes(), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text


@pytest.fixture()
def analyze_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count real ``mvdirector.api.analyze`` runs so reuse can be asserted."""
    calls: list[int] = []
    real = service.mvd_api.analyze

    def _spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "analyze", _spy)
    return calls


def test_analyze_without_a_song_is_a_409(client: TestClient) -> None:
    pid = _create_project(client)
    res = client.post(f"/api/projects/{pid}/analyze")
    assert res.status_code == 409, res.text
    assert "song" in res.json()["detail"].lower()


def test_analyze_returns_analysis_without_planning(
    client: TestClient, analyze_calls: list[int]
) -> None:
    pid = _create_project(client)
    _upload_song(client, pid)
    stage_before = client.get(f"/api/projects/{pid}").json()["stage"]

    res = client.post(f"/api/projects/{pid}/analyze")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["id"] == pid
    assert "job_id" not in body
    assert body["analysis"] is not None
    assert body["analysis"]["tempo_bpm"] > 0
    assert body["analysis"]["duration"] > 0
    assert body["manifest"] is None, "analyze must not plan shots"
    assert body["stage"] == stage_before
    assert len(analyze_calls) == 1


def test_plan_reuses_analysis_when_inputs_are_unchanged(
    client: TestClient, analyze_calls: list[int]
) -> None:
    pid = _create_project(client)
    _upload_song(client, pid)
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
    assert len(analyze_calls) == 1

    plan = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan.status_code == 200, plan.text
    assert plan.json()["stage"] == "prompts_review"
    assert len(analyze_calls) == 1, "plan must reuse the earlier analysis"


def test_plan_reanalyzes_when_lyrics_change_after_analysis(
    client: TestClient, analyze_calls: list[int]
) -> None:
    pid = _create_project(client)
    _upload_song(client, pid)
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
    assert len(analyze_calls) == 1

    lyrics = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={"lyrics": "[Verse]\nHello world\n[Chorus]\nSing it out"},
    )
    assert lyrics.status_code == 200, lyrics.text

    plan = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan.status_code == 200, plan.text
    assert len(analyze_calls) == 2, "changed lyrics must invalidate the cached analysis"


def test_analyze_twice_reuses_the_cached_result(
    client: TestClient, analyze_calls: list[int]
) -> None:
    pid = _create_project(client)
    _upload_song(client, pid)
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
    assert len(analyze_calls) == 1


def test_analyze_async_reports_job_lifecycle(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    orig_pub = service._publish_project_event

    def _capture(project_id: str, event_type: str, payload: Any, ctx: Any) -> None:
        events.append((event_type, dict(payload)))
        orig_pub(project_id, event_type, payload, ctx)

    monkeypatch.setattr(service, "_publish_project_event", _capture)

    pid = _create_project(client)
    _upload_song(client, pid)
    res = client.post(f"/api/projects/{pid}/analyze?async_mode=true")
    assert res.status_code == 202, res.text
    accepted = res.json()
    assert accepted["operation"] == "analyze"
    assert accepted["project"]["id"] == pid
    job_id = accepted["job_id"]

    _wait_until(
        lambda: any(
            ev == "job_updated" and p.get("job_id") == job_id and p.get("status") == "completed"
            for ev, p in events
        )
    )
    statuses = [
        p.get("status") for ev, p in events if ev == "job_updated" and p.get("job_id") == job_id
    ]
    assert statuses == ["queued", "running", "completed"]
    assert client.get(f"/api/projects/{pid}").json()["analysis"] is not None


def test_analyze_after_planning_is_a_noop(client: TestClient, analyze_calls: list[int]) -> None:
    pid = _create_project(client)
    _upload_song(client, pid)
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    ran = len(analyze_calls)
    res = client.post(f"/api/projects/{pid}/analyze")
    assert res.status_code == 200, res.text
    assert len(analyze_calls) == ran
    assert res.json()["manifest"] is not None


def _set_text(client: TestClient, pid: str, **fields: str) -> None:
    """Update some text inputs; the endpoint replaces all of them, so resend the rest."""
    current = client.get(f"/api/projects/{pid}").json()
    body = {
        "lyrics": current["inputs"].get("lyrics_text") or "",
        "music_style": current.get("music_style") or "",
        "director_guidance": current.get("director_guidance") or "",
    }
    body.update(fields)
    res = client.put(f"/api/projects/{pid}/inputs/text", json=body)
    assert res.status_code == 200, res.text


@pytest.mark.skipif(
    not service._engine_ignores_director_guidance(),
    reason="Requires mvdirector with ANALYSIS_IGNORES_DIRECTOR_GUIDANCE",
)
def test_director_guidance_edits_do_not_invalidate_analysis(
    client: TestClient, analyze_calls: list[int]
) -> None:
    """A blank brief that is later filled in (auto-brief, interview answers) reuses analysis."""
    pid = _create_project(client, guidance="")
    _upload_song(client, pid)
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
    assert len(analyze_calls) == 1

    _set_text(client, pid, director_guidance="Neon rain, slow push-ins, a lone drummer")
    plan = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan.status_code == 200, plan.text
    assert len(analyze_calls) == 1, "visual direction must not trigger a re-analysis"


def test_exclusion_edits_do_not_invalidate_analysis(
    client: TestClient, analyze_calls: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        service.mvd_tuning, "ANALYSIS_IGNORES_DIRECTOR_GUIDANCE", True, raising=False
    )
    pid = _create_project(client)
    _upload_song(client, pid)
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
    plan = client.post(
        f"/api/projects/{pid}/plan", json={"force": True, "exclusions": ["logos", "text overlays"]}
    )
    assert plan.status_code == 200, plan.text
    assert len(analyze_calls) == 1


def test_music_style_edits_do_invalidate_analysis(
    client: TestClient, analyze_calls: list[int]
) -> None:
    pid = _create_project(client)
    _upload_song(client, pid)
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
    _set_text(client, pid, music_style="Fast rap, 140 BPM, double-time")
    plan = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan.status_code == 200, plan.text
    assert len(analyze_calls) == 2, "the musical style is read by analysis"


def test_older_engine_keeps_strict_style_hashing(
    client: TestClient, analyze_calls: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the engine capability flag, guidance edits still invalidate (old behavior)."""
    monkeypatch.setattr(
        service.mvd_tuning, "ANALYSIS_IGNORES_DIRECTOR_GUIDANCE", False, raising=False
    )
    pid = _create_project(client, guidance="")
    _upload_song(client, pid)
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 200
    _set_text(client, pid, director_guidance="Neon rain")
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert len(analyze_calls) == 2


def test_non_utf8_style_file_falls_back_to_raw_hash(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed non-UTF-8 bytes in style.md must not crash analysis fingerprinting."""
    monkeypatch.setattr(
        service.mvd_tuning, "ANALYSIS_IGNORES_DIRECTOR_GUIDANCE", True, raising=False
    )
    pid = _create_project(client)
    _upload_song(client, pid)
    project = service.open_project(pid)
    style_path = project.root / "inputs" / "style.md"
    style_path.write_bytes(b"\xff\xfe\x00invalid utf-8 style")
    fp1 = service._analysis_fingerprint(project)
    style_path.write_bytes(b"\xff\xfe\x00changed invalid utf-8 style")
    fp2 = service._analysis_fingerprint(project)
    assert isinstance(fp1, str) and len(fp1) == 64
    assert fp1 != fp2


def test_analyze_rejects_missing_and_invalid_project_ids(client: TestClient) -> None:
    assert client.post("/api/projects/nonexistent-project/analyze").status_code == 404
    assert client.post("/api/projects/..%2Fescape/analyze").status_code in (400, 404)
