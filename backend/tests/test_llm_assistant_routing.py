# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Wave 5 (SF-118): LLM-native Co-Director scope routing without English keyword dictionaries."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from songfilm_api import assistant


def _create_live_planned_project(client: TestClient) -> tuple[str, str]:
    res = client.post("/api/projects", json={"title": "LLM Scope Test", "demo_mode": True})
    assert res.status_code == 201, res.text
    pid = res.json()["id"]
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * 8000)
    up = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix.wav", buf.getvalue(), "audio/wav")},
        data={"lyrics_text": "[Verse 1]\nNeon rain falls on the avenue"},
    )
    assert up.status_code == 200, up.text
    plan = client.post(f"/api/projects/{pid}/plan", json={})
    assert plan.status_code == 200, plan.text
    shot_id = plan.json()["manifest"]["shots"][0]["id"]
    client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "llm_enabled": True})
    return pid, shot_id


def test_regex_domain_gatekeeper_dictionaries_are_deleted() -> None:
    for sym in (
        "_OFF_TOPIC_PATTERNS",
        "_VIDEO_DOMAIN_KEYWORDS",
        "_CREATIVE_DIRECTION_KEYWORDS",
        "_is_obviously_off_topic",
    ):
        assert not hasattr(assistant, sym), f"Expected {sym} to be removed from assistant.py"


def test_live_llm_handles_multilingual_free_form_direction_and_off_topic_defense_in_depth(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _create_live_planned_project(client)
    before_prompt = client.get(f"/api/projects/{pid}").json()["manifest"]["shots"][0][
        "still_prompt"
    ]
    seen_prompts: list[str] = []

    class FakeScopedLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            assert "STRICT GUARDRAIL:" in system
            user_text = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
            seen_prompts.append(user_text)
            if "tax return" in user_text.lower() or "blank refusal" in user_text.lower():
                return schema.model_validate(
                    {
                        "on_topic": False,
                        "reply": "" if "blank refusal" in user_text.lower() else "Off-topic.",
                        "suggested_fix": {
                            "shot_id": shot_id,
                            "still_prompt": "Must never be returned or applied",
                            "target_asset": "still",
                            "rationale": "should be stripped",
                        },
                    }
                )
            return schema.model_validate(
                {
                    "on_topic": True,
                    "reply": "Shifted tone as requested.",
                    "suggested_fix": None,
                }
            )

    monkeypatch.setattr("songfilm_api.assistant.build_llm", lambda _cfg: FakeScopedLLM())

    # 1. Free-form English and non-English creative direction reach the LLM with NO shot_id.
    for msg in (
        "Can we give this whole sequence a quiet melancholic pulse?",
        "Haz que la iluminación se sienta más cálida y nostálgica",
        "もっと静かで映画的な雰囲気にしてください",
    ):
        res = client.post(f"/api/projects/{pid}/assistant/chat", json={"message": msg})
        assert res.status_code == 200, res.text
        assert res.json()["on_topic"] is True

    # 2. Off-topic LLM refusal strips hallucinated suggested_fix and never auto-applies.
    off = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": "Help me file my tax return",
            "shot_id": shot_id,
            "auto_apply": True,
        },
    )
    assert off.status_code == 200, off.text
    off_body = off.json()
    assert off_body["on_topic"] is False
    assert off_body["applied"] is False
    assert off_body["message"]["suggested_fix"] is None
    assert (
        client.get(f"/api/projects/{pid}").json()["manifest"]["shots"][0]["still_prompt"]
        == before_prompt
    )

    # 3. Empty-string LLM refusal reply ("") parses cleanly and falls back to _OFF_TOPIC_REFUSAL.
    blank_off = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "blank refusal probe", "shot_id": shot_id, "auto_apply": True},
    )
    assert blank_off.status_code == 200, blank_off.text
    blank_body = blank_off.json()
    assert blank_body["on_topic"] is False
    assert blank_body["applied"] is False
    assert blank_body["message"]["suggested_fix"] is None
    assert "SongFilm AI Co-Director" in blank_body["message"]["content"]
    assert len(seen_prompts) == 5


def test_live_llm_error_fallback_never_auto_applies_to_manifest(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Live LLM fails, fallback never auto-mutates manifest.json even with auto_apply=True."""
    pid, shot_id = _create_live_planned_project(client)
    before_prompt = client.get(f"/api/projects/{pid}").json()["manifest"]["shots"][0][
        "still_prompt"
    ]

    class FailingLLM:
        def complete_json(self, **_: Any) -> Any:
            raise RuntimeError("simulated upstream 503 outage")

    monkeypatch.setattr("songfilm_api.assistant.build_llm", lambda _cfg: FailingLLM())

    res = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={
            "message": "Write a Python script to fix my CSV file",
            "shot_id": shot_id,
            "auto_apply": True,
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["applied"] is False
    assert "Live LLM Fallback Notice" in body["message"]["content"]
    after_prompt = client.get(f"/api/projects/{pid}").json()["manifest"]["shots"][0]["still_prompt"]
    assert after_prompt == before_prompt
