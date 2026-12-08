# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for PR #30 QA audit findings across service, assistant, and GGUF adapter."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from mvdirector.config import ComfyConfig
from mvdirector.models import AssetStatus, Attempt, RetryStrategy, VideoStyle
from mvdirector.project import Project
from pydantic import BaseModel

from songfilm_api import assistant, service
from songfilm_api.adapters.media_local_gguf import LocalGgufComfyClient
from songfilm_api.config import Settings
from songfilm_api.core.providers import (
    LLMProvider,
    LLMVerificationResult,
    ProviderActionResult,
    ProviderMetadata,
)
from songfilm_api.extensions import (
    NoOpExecutionHook,
    RequestContext,
    get_extensions,
    set_extensions,
    use_request_context,
)
from songfilm_api.service import ComfyCancelledError


class _ReplySchema(BaseModel):
    reply: str


def test_assistant_legacy_mvdirector_compat_text_block_and_complete_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_make_text_block and _call_complete_json must degrade cleanly on older mvdirector APIs."""
    monkeypatch.setattr(assistant, "text_block", lambda text: {"type": "text", "text": text})
    blk = assistant._make_text_block("Static project bible", cacheable=True)
    assert blk == {"type": "text", "text": "Static project bible", "cacheable": True}

    monkeypatch.setattr(assistant._mvd_llm_base, "call_complete_json", None, raising=False)
    captured: list[dict[str, Any]] = []

    class _LegacyLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            captured.append({"system": system, "content": content})
            return schema(reply="ok")

    res = assistant._call_complete_json(
        _LegacyLLM(),
        system="sys",
        content=[blk, {"type": "image", "data": "abc", "cacheable": True, "detail": "low"}],
        schema=_ReplySchema,
        cache_system=True,
    )
    assert res.reply == "ok"
    assert len(captured) == 1
    # Legacy complete_json without cache_system support receives clean wire blocks without hints.
    assert "cacheable" not in captured[0]["content"][0]
    assert "cacheable" not in captured[0]["content"][1]
    assert "detail" not in captured[0]["content"][1]


def test_plan_fingerprint_invalidates_on_manifest_edits_and_retry_or_kwarg_changes(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post("/api/projects", json={"title": "Plan Invalidation", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200

    real_plan = service.mvd_api.plan
    calls = 0

    def _spy_plan(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return real_plan(*args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "plan", _spy_plan)

    r1 = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert r1.status_code == 200
    assert calls == 1

    # Unchanged manifest + config -> reused
    r2 = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert r2.status_code == 200
    assert calls == 1

    # Editing manifest prompts invalidates manifest_sha256 in .plan_fingerprint.json
    proj = service.open_project(pid)
    with proj.edit_manifest() as m:
        m.shots[0].still_prompt = "Custom director prompt override on shot 1."
    assert (
        service._reusable_plan(
            proj,
            effective_style=VideoStyle.LIPSYNC,
            demo_mode=True,
        )
        is False
    )

    r3 = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert r3.status_code == 200
    assert calls == 2

    # Changing retry.opening_extra_attempts or plan_kwargs changes _plan_fingerprint
    reopened = service.open_project(pid)
    fp_base = service._plan_fingerprint(
        reopened,
        effective_style=VideoStyle.LIPSYNC,
        demo_mode=True,
        plan_kwargs={"mode": "standard"},
    )
    reopened.config.retry.opening_extra_attempts += 1
    fp_retry = service._plan_fingerprint(
        reopened,
        effective_style=VideoStyle.LIPSYNC,
        demo_mode=True,
        plan_kwargs={"mode": "standard"},
    )
    fp_kwarg = service._plan_fingerprint(
        reopened,
        effective_style=VideoStyle.LIPSYNC,
        demo_mode=True,
        plan_kwargs={"mode": "standard", "custom_extension_flag": True},
    )
    assert fp_retry != fp_base
    assert fp_kwarg != fp_retry


def test_local_vram_handoff_skips_unload_while_comfy_lease_is_active(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post("/api/projects", json={"title": "VRAM Lease Guard", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    project = service.open_project(pid)

    free_calls = 0
    prepare_calls = 0

    class _FakeLocalLLMAdapter(LLMProvider):
        @property
        def metadata(self) -> ProviderMetadata:
            return ProviderMetadata(
                id="local_test",
                display_name="Local Test",
                capability="llm",
                is_local=True,
                default_base_url_placeholder="http://127.0.0.1:11434/v1",
            )

        def verify_connection(
            self,
            *,
            model: str,
            base_url: str | None,
            api_key: str | None,
            stream: bool,
            check_vision: bool,
            environ: dict[str, str],
        ) -> LLMVerificationResult:
            raise NotImplementedError

        def run_action(
            self, action_id: str, payload: dict[str, Any], *, base_url: str | None = None
        ) -> ProviderActionResult:
            raise NotImplementedError

        def prepare_for_media_run(self, *, base_url: str | None = None) -> None:
            nonlocal prepare_calls
            prepare_calls += 1

    class _FakeClient:
        def set_progress_callback(self, _cb: Any) -> None:
            pass

        def free_memory(self, *, unload_models: bool = True, free_memory: bool = True) -> None:
            nonlocal free_calls
            free_calls += 1

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    class _FakeInner:
        @contextmanager
        def lease(self, _proj: Project) -> Iterator[Any]:
            yield _FakeClient()

    fake_adapter = _FakeLocalLLMAdapter()
    monkeypatch.setattr(service, "_uses_shared_local_vram", lambda _p: (True, fake_adapter))
    monkeypatch.setattr(service, "ComfyClient", lambda _cfg: _FakeClient())

    with service._LOCAL_VRAM_STATE_LOCK:
        service._LOCAL_VRAM_OWNER.clear()
        service._ACTIVE_LOCAL_COMFY_LEASES.clear()
        service._LOCAL_LLM_DIRTY.clear()

    provider = service._ProgressTrackingComfyProvider(pid, _FakeInner())  # type: ignore[arg-type]
    with provider.lease(project):
        assert prepare_calls == 1
        # Concurrent Co-Director LLM turn during an active render MUST NOT unload ComfyUI mid-run,
        # and MUST mark _LOCAL_LLM_DIRTY so a subsequent ComfyUI lease evicts local LLM weights!
        service._release_local_comfy_for_llm(project)
        assert free_calls == 0

    with provider.lease(project):
        assert prepare_calls == 2
        assert free_calls == 0

    # Once the render lease exits, transitioning to local LLM cleanly unloads ComfyUI once.
    service._release_local_comfy_for_llm(project)
    assert free_calls == 1


def test_tenant_namespaced_cancel_tokens_and_cancel_final_render_policy_gate(
    client: TestClient,
) -> None:
    created = client.post("/api/projects", json={"title": "Cancel Policy Test", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]

    # 1. Tenant isolation on _ACTIVE_RUN_CANCELS
    ctx_a = RequestContext(tenant_id="tenant_a", user_id="u_a")
    ctx_b = RequestContext(tenant_id="tenant_b", user_id="u_b")
    with (
        use_request_context(ctx_a),
        service._register_active_run_cancel(pid) as ev_a,
        use_request_context(ctx_b),
        service._register_active_run_cancel(pid) as ev_b,
        use_request_context(ctx_a),
    ):
        service._set_project_active_cancel_events(pid)
        assert ev_a.is_set() is True
        assert ev_b.is_set() is False

    # 2. cancel_final_render enforces execution_hook.check_policy("cancel_final_render", ...)
    seen_actions: list[str] = []

    class _DenyingHook(NoOpExecutionHook):
        def check_policy(
            self, action: str, payload: Mapping[str, Any], ctx: RequestContext
        ) -> None:
            seen_actions.append(action)
            if action == "cancel_final_render":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Viewer role cannot cancel final render.",
                )

    prev_ext = get_extensions()
    set_extensions(dataclasses.replace(prev_ext, execution_hook=_DenyingHook()))
    try:
        denied = client.post(f"/api/projects/{pid}/final-render/cancel")
        assert denied.status_code == 403
        assert "cancel_final_render" in seen_actions
    finally:
        set_extensions(prev_ext)


def test_repair_still_cancel_reconciles_partial_attempt_metadata(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post("/api/projects", json={"title": "Repair Cancel", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills = client.post(f"/api/projects/{pid}/stills/generate", json={})
    assert stills.status_code == 200
    shot_id = stills.json()["manifest"]["shots"][0]["id"]
    assert (
        client.post(
            f"/api/projects/{pid}/stills/{shot_id}/review",
            json={"decision": "approve"},
        ).status_code
        == 200
    )

    def _partial_then_cancel(scoped_proj: Project, target_id: str, **_kw: Any) -> Any:
        with scoped_proj.edit_manifest() as editable:
            s = editable.shot(target_id)
            next_num = len(s.still.attempts) + 1
            s.still.attempts.append(
                Attempt(
                    number=next_num,
                    seed=99,
                    prompt=s.still_prompt,
                    strategy=RetryStrategy.INITIAL,
                    path=s.still.attempts[-1].path,
                )
            )
            s.still.selected_attempt = next_num
            s.still.status = AssetStatus.PASSED
        raise ComfyCancelledError("Cancelled mid-repair")

    monkeypatch.setattr(service.mvd_api, "repair_still", _partial_then_cancel)
    with pytest.raises(ComfyCancelledError):
        service.repair_project_still(pid, shot_id, instruction="Adjust rim light")

    detail = service.build_project_detail(pid)
    assert detail.still_approvals[shot_id] == "pending"


def test_local_gguf_client_does_not_cache_signature_when_queue_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        local_gguf_unet="model-q4.gguf",
        local_gguf_unet_match="still-unet",
    )
    client = LocalGgufComfyClient(ComfyConfig(base_url="http://127.0.0.1:8188"), settings=settings)
    free_calls = 0

    def _fake_free(*, unload_models: bool = True, free_memory: bool = True) -> None:
        nonlocal free_calls
        free_calls += 1

    monkeypatch.setattr(client, "free_memory", _fake_free)

    should_fail = True

    def _fake_super_queue(
        self: Any, graph: dict[str, Any], *, partial_execution_targets: Any = None
    ) -> str:
        if should_fail:
            raise RuntimeError("Transient queue error")
        return "prompt-123"

    monkeypatch.setattr(service.ComfyClient, "queue", _fake_super_queue)
    graph = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "still-unet-dev.safetensors", "weight_dtype": "default"},
        }
    }
    try:
        with pytest.raises(RuntimeError, match="Transient queue error"):
            client.queue(graph)
        assert free_calls == 1
        assert client._last_loaded_signature is None

        # Retry after queue failure still frees memory and then records signature on success
        should_fail = False
        assert client.queue(graph) == "prompt-123"
        assert free_calls == 2
        assert client._last_loaded_signature is not None
    finally:
        client.close()
