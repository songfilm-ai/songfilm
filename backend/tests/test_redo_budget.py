# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for bounded interactive still redo budgets and repair-first Co-Director routing."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from songfilm_api import assistant, service
from songfilm_api.schemas import ApplySuggestedFixRequest


def _planned_opening_shot(client: TestClient) -> tuple[str, str]:
    created = client.post(
        "/api/projects",
        json={
            "title": "Bounded Redo Test",
            "music_style": "Indie acoustic pop, 108 BPM",
            "director_guidance": "Performer in a warmly lit rehearsal loft",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan_res.status_code == 200, plan_res.text
    first_shot_id = plan_res.json()["manifest"]["shots"][0]["id"]
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills_res = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"shot_ids": [first_shot_id], "skip_preflight": True},
    )
    assert stills_res.status_code == 200, stills_res.text
    return pid, first_shot_id


def test_interactive_still_redo_uses_bounded_attempt_budget(
    client: TestClient, monkeypatch: Any
) -> None:
    pid, shot_id = _planned_opening_shot(client)
    project = service.open_project(pid)
    before_attempts = len(project.load_manifest().shot(shot_id).still.attempts)
    expected_interactive = getattr(project.config.retry, "interactive_redo_attempts", 2)
    assert expected_interactive == 2

    observed_allowed: list[int] = []

    def _fake_generate(scoped: Any, kinds: Any, **kwargs: Any) -> None:
        manifest = scoped.load_manifest()
        observed_allowed.append(manifest.shot(shot_id).still.attempts_allowed)

    monkeypatch.setattr(service.mvd_api, "generate", _fake_generate)

    service.review_project_still(
        pid,
        shot_id,
        decision="reject",
        note="Restore the missing stage lapel pin cleanly.",
        prompt_override="Updated prompt with silver lapel pin on jacket.",
        regenerate_now=True,
        clear_director_note=True,
    )

    assert observed_allowed == [before_attempts + expected_interactive]


def test_apply_shot_fix_routes_repair_instruction_and_caps_full_redo(
    client: TestClient, monkeypatch: Any
) -> None:
    pid, shot_id = _planned_opening_shot(client)
    project = service.open_project(pid)
    before_attempts = len(project.load_manifest().shot(shot_id).still.attempts)

    repair_calls: list[dict[str, Any]] = []

    def _fake_repair(
        project_id: str,
        shot_id: str,
        *,
        instruction: str = "",
        prompt_override: str | None = None,
        **kwargs: Any,
    ) -> Any:
        repair_calls.append(
            {
                "project_id": project_id,
                "shot_id": shot_id,
                "instruction": instruction,
                "prompt_override": prompt_override,
            }
        )
        return service.build_project_detail(project_id)

    monkeypatch.setattr(service, "repair_project_still", _fake_repair)

    assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(
            shot_id=shot_id,
            target_asset="still",
            regenerate_now=True,
            still_prompt="Performer wearing silver lapel pin in sunlit studio loft.",
            repair_instruction="Restore the silver lapel pin on the jacket collar.",
            rationale="Localized wardrobe detail restoration.",
        ),
    )
    assert len(repair_calls) == 1
    assert repair_calls[0]["shot_id"] == shot_id
    assert "lapel pin" in repair_calls[0]["instruction"]

    # Without repair_instruction, full still redo stays capped at interactive_redo_attempts.
    observed_allowed: list[int] = []

    def _fake_generate(scoped: Any, kinds: Any, **kwargs: Any) -> None:
        observed_allowed.append(scoped.load_manifest().shot(shot_id).still.attempts_allowed)

    monkeypatch.setattr(service.mvd_api, "generate", _fake_generate)

    assistant.apply_shot_fix(
        pid,
        ApplySuggestedFixRequest(
            shot_id=shot_id,
            target_asset="still",
            regenerate_now=True,
            still_prompt="Wide framing of the performer on an open rooftop stage.",
            rationale="Full reframing needed.",
        ),
    )
    expected_interactive = getattr(project.config.retry, "interactive_redo_attempts", 2)
    assert observed_allowed == [before_attempts + expected_interactive]


def test_legacy_mvdirector_fallback_and_deferred_reject_budget(
    client: TestClient, monkeypatch: Any
) -> None:
    pid, shot_id = _planned_opening_shot(client)
    project = service.open_project(pid)
    before_attempts = len(project.load_manifest().shot(shot_id).still.attempts)
    orig_reject = service.mvd_api.reject
    observed_allowed: list[int] = []

    def _legacy_reject(
        project_dir: Any,
        sid: str,
        note: str,
        target: Any = service.AssetKind.VIDEO,
        *,
        remember: bool = False,
    ) -> None:
        orig_reject(project_dir, sid, note, target, remember=remember)

    def _fake_generate(scoped: Any, kinds: Any, **kwargs: Any) -> None:
        observed_allowed.append(scoped.load_manifest().shot(shot_id).still.attempts_allowed)

    monkeypatch.setattr(service.mvd_api, "reject", _legacy_reject)
    monkeypatch.setattr(service.mvd_api, "generate", _fake_generate)

    service.review_project_still(
        pid,
        shot_id,
        decision="reject",
        note="Fix wardrobe detail on legacy mvdirector",
        prompt_override="Updated prompt with corrected collar detail.",
        regenerate_now=True,
        clear_director_note=True,
    )
    expected_interactive = getattr(project.config.retry, "interactive_redo_attempts", 2)
    assert observed_allowed == [before_attempts + expected_interactive]

    # Deferred rejection (regenerate_now=False) preserves full autonomous batch budget.
    monkeypatch.setattr(service.mvd_api, "reject", orig_reject)
    before_deferred = len(project.load_manifest().shot(shot_id).still.attempts)
    service.review_project_still(
        pid,
        shot_id,
        decision="reject",
        note="Batch regenerate later",
        regenerate_now=False,
    )
    refreshed_shot = project.load_manifest().shot(shot_id)
    assert refreshed_shot.still.attempts_allowed == (
        before_deferred + project.config.attempt_budget(refreshed_shot.start)
    )


def test_co_director_domain_filter_is_genre_agnostic() -> None:
    # General genre/storyline/motif creative direction across diverse styles stays on-topic.
    for msg in (
        "Shift the visual genre toward 1970s documentary realism",
        "Keep a recurring ocean motif across the story arc",
        "Give the storyline a surreal animated look",
        "Tighten the framing during the chorus and warm the rim light",
    ):
        assert assistant._is_obviously_off_topic(msg) is False

    # Unrelated off-topic queries — including casual uses of "story" — are still filtered out.
    for msg in (
        "Give me a pasta recipe with garlic",
        "Write a Python quicksort algorithm",
        "Tell me a joke or a funny story",
        "What is the story behind Bitcoin stock price?",
    ):
        assert assistant._is_obviously_off_topic(msg) is True
