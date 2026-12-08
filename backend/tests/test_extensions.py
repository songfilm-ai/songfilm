# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SongFilm enterprise extension seams (auth, multi-tenancy, routing, hooks, app)."""

from __future__ import annotations

import copy
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any, TypeVar

import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient
from mvdirector.comfy.provider import ComfyEndpointProvider
from mvdirector.llm import ContentBlock, LLMClient
from mvdirector.project import Project
from pydantic import BaseModel

from songfilm_api import (
    DEFAULT_REQUEST_CONTEXT,
    LocalLockProvider,
    LocalWorkspaceProvider,
    OperationContext,
    RequestContext,
    Settings,
    SongFilmExtensions,
    SQLiteMetadataStore,
    ThreadJobRunner,
    WorkloadKind,
    current_request_context,
    set_extensions,
    set_settings,
)
from songfilm_api.demo import DemoComfyProvider
from songfilm_api.main import create_app
from songfilm_api.schemas import ChatMessageOut, FinalRenderJob


class _HeaderTenantAuth:
    """Async AuthProvider requiring an X-Tenant-Id header."""

    async def authenticate(self, request: Request) -> RequestContext:
        tenant = request.headers.get("X-Tenant-Id", "").strip()
        if not tenant:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing tenant credentials.",
            )
        user = request.headers.get("X-User-Id", "user_1").strip() or None
        try:
            return RequestContext(tenant_id=tenant, user_id=user, roles=("director",))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc


class _InMemoryTenantMetadataStore:
    """Tenant-isolated in-memory MetadataStore simulating a multi-tenant SQL/Postgres backend."""

    def __init__(self) -> None:
        self.initialized = False
        self._projects: dict[tuple[str, str], dict[str, Any]] = {}
        self._messages: dict[tuple[str, str], list[ChatMessageOut]] = {}

    def init(self) -> None:
        self.initialized = True

    def list_projects(self, ctx: RequestContext) -> list[dict[str, Any]]:
        rows = [
            copy.deepcopy(meta)
            for (tenant_id, _), meta in self._projects.items()
            if tenant_id == ctx.tenant_id
        ]
        rows.sort(key=lambda m: str(m["updated_at"]), reverse=True)
        return rows

    def get_project(self, project_id: str, ctx: RequestContext) -> dict[str, Any] | None:
        meta = self._projects.get((ctx.tenant_id, project_id))
        return copy.deepcopy(meta) if meta is not None else None

    def create_project(self, meta: dict[str, Any], ctx: RequestContext) -> dict[str, Any]:
        stored = copy.deepcopy(meta)
        stored.setdefault("final_render", None)
        self._projects[(ctx.tenant_id, str(meta["id"]))] = stored
        return copy.deepcopy(stored)

    def update_project(
        self, project_id: str, fields: Mapping[str, Any], ctx: RequestContext
    ) -> dict[str, Any] | None:
        key = (ctx.tenant_id, project_id)
        if key not in self._projects:
            return None
        self._projects[key].update(copy.deepcopy(dict(fields)))
        return copy.deepcopy(self._projects[key])

    def save_final_render(
        self, project_id: str, job: dict[str, Any], updated_at: str, ctx: RequestContext
    ) -> None:
        key = (ctx.tenant_id, project_id)
        if key in self._projects:
            self._projects[key]["final_render"] = copy.deepcopy(job)
            self._projects[key]["updated_at"] = updated_at

    def delete_project(self, project_id: str, ctx: RequestContext) -> bool:
        key = (ctx.tenant_id, project_id)
        self._messages.pop(key, None)
        return self._projects.pop(key, None) is not None

    def list_chat_messages(self, project_id: str, ctx: RequestContext) -> list[ChatMessageOut]:
        return list(self._messages.get((ctx.tenant_id, project_id), []))

    def add_chat_message(
        self, project_id: str, msg: ChatMessageOut, ctx: RequestContext
    ) -> ChatMessageOut:
        self._messages.setdefault((ctx.tenant_id, project_id), []).append(msg)
        return msg

    def clear_chat_messages(self, project_id: str, ctx: RequestContext) -> None:
        self._messages.pop((ctx.tenant_id, project_id), None)


class _TenantWorkspaceProvider(LocalWorkspaceProvider):
    """Namespaces local workspaces by tenant_id and redirects media reads to signed CDN URLs."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = base_dir.resolve()
        self.signed_requests: list[tuple[str, str, str]] = []

    def project_root(self, project_id: str, ctx: RequestContext) -> Path:
        target = (self._base_dir / ctx.tenant_id / project_id).resolve()
        if not target.is_relative_to(self._base_dir):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid path.")
        return target

    def build_file_response(
        self, project_id: str, relative_path: str, ctx: RequestContext
    ) -> Response:
        self.signed_requests.append((ctx.tenant_id, project_id, relative_path))
        clean = relative_path.lstrip("/")
        return RedirectResponse(
            url=f"https://cdn.example.test/{ctx.tenant_id}/{project_id}/{clean}?sig=test",
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
        )


class _RecordingComfyResolver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, WorkloadKind, list[str] | None]] = []

    def resolve(
        self,
        project_id: str,
        project: Project,
        *,
        demo_mode: bool,
        workload: WorkloadKind,
        shot_ids: list[str] | None,
        ctx: RequestContext,
        shot_class: str | None = None,
    ) -> ComfyEndpointProvider | None:
        del project_id, project, shot_class
        self.calls.append((ctx.tenant_id, workload, list(shot_ids) if shot_ids else None))
        return DemoComfyProvider() if demo_mode else None


class _RecordingEventPublisher:
    def __init__(self, *, fail_on_publish: bool = False) -> None:
        self.run_events: list[tuple[str, str, dict[str, Any]]] = []
        self.project_events: list[tuple[str, str, str, dict[str, Any]]] = []
        self.fail_on_publish = fail_on_publish

    def publish_run_event(
        self, project_id: str, event: dict[str, Any], ctx: RequestContext
    ) -> None:
        if self.fail_on_publish:
            raise RuntimeError("Simulated Redis Pub/Sub outage")
        self.run_events.append((ctx.tenant_id, project_id, event))

    def publish_project_event(
        self,
        project_id: str,
        event_type: str,
        payload: Mapping[str, Any],
        ctx: RequestContext,
    ) -> None:
        if self.fail_on_publish:
            raise RuntimeError("Simulated Redis Pub/Sub outage")
        self.project_events.append((ctx.tenant_id, project_id, event_type, dict(payload)))


class _RecordingExecutionHook:
    def __init__(self, *, deny_mode_override: bool = False) -> None:
        self.deny_mode_override = deny_mode_override
        self.policies: list[tuple[str, str, dict[str, Any]]] = []
        self.operations: list[tuple[str, str, str, bool]] = []
        self.stage_transitions: list[tuple[str, str, str, str]] = []

    def check_policy(self, action: str, payload: Mapping[str, Any], ctx: RequestContext) -> None:
        self.policies.append((ctx.tenant_id, action, dict(payload)))
        if self.deny_mode_override and action == "update_mode":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Managed cloud workspaces do not allow custom engine URLs.",
            )

    @contextmanager
    def operation_scope(self, op: OperationContext) -> Iterator[None]:
        succeeded = False
        try:
            yield
            succeeded = True
        finally:
            self.operations.append((op.ctx.tenant_id, op.project_id, op.operation, succeeded))

    def on_stage_transition(
        self, project_id: str, old_stage: str, new_stage: str, ctx: RequestContext
    ) -> None:
        self.stage_transitions.append((ctx.tenant_id, project_id, old_stage, new_stage))


class _RecordingJobRunner:
    def __init__(self) -> None:
        self.submitted: list[tuple[str, str, str]] = []
        self.targets: list[tuple[RequestContext, Callable[[], None]]] = []
        self.cancelled: list[tuple[str, str]] = []

    def submit_final_render(
        self,
        project_id: str,
        job: FinalRenderJob,
        target: Callable[[], None],
        ctx: RequestContext,
    ) -> None:
        self.submitted.append((ctx.tenant_id, project_id, job.resolution))
        self.targets.append((ctx, target))

    def cancel_final_render(self, project_id: str, ctx: RequestContext) -> bool:
        self.cancelled.append((ctx.tenant_id, project_id))
        return True


_T = TypeVar("_T", bound=BaseModel)


class _FakeCoDirectorLLM:
    def complete_json(
        self,
        *,
        system: str,
        content: str | list[ContentBlock],
        schema: type[_T],
        **_kwargs: Any,
    ) -> _T:
        del system, content
        return schema.model_validate(
            {
                "on_topic": True,
                "reply": "Enterprise metered LLM response.",
                "suggested_fix": None,
            }
        )


class _RecordingLLMResolver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def resolve(
        self,
        project_id: str,
        project: Project,
        *,
        purpose: str,
        ctx: RequestContext,
    ) -> LLMClient | None:
        del project
        self.calls.append((ctx.tenant_id, project_id, purpose))
        return _FakeCoDirectorLLM()


@pytest.fixture(autouse=True)
def _reset_globals() -> Iterator[None]:
    yield
    set_extensions(None)
    set_settings(None)


def test_request_context_validates_tenant_id_and_freezes_metadata() -> None:
    ctx = RequestContext(tenant_id="acme_corp-1", user_id="u42", metadata={"plan": "pro"})
    assert ctx.tenant_id == "acme_corp-1"
    assert ctx.metadata["plan"] == "pro"
    with pytest.raises(TypeError):
        ctx.metadata["plan"] = "free"  # type: ignore[index]

    for bad_tenant in ("", "../escape", "a/b", "tenant with space", ".hidden"):
        with pytest.raises(ValueError):
            RequestContext(tenant_id=bad_tenant)


def test_sqlite_metadata_store_rejects_unknown_update_fields(tmp_path: Path) -> None:
    set_settings(Settings(data_dir=tmp_path / "data"))
    store = SQLiteMetadataStore()
    store.init()
    with pytest.raises(ValueError, match="Unsupported project metadata field"):
        store.update_project(
            "proj_1",
            {"title; DROP TABLE projects; --": "oops"},
            DEFAULT_REQUEST_CONTEXT,
        )


def test_multi_tenant_isolation_routing_hooks_and_signed_media(tmp_path: Path) -> None:
    metadata_store = _InMemoryTenantMetadataStore()
    workspace_provider = _TenantWorkspaceProvider(tmp_path / "workspaces")
    comfy_resolver = _RecordingComfyResolver()
    event_publisher = _RecordingEventPublisher()
    exec_hook = _RecordingExecutionHook(deny_mode_override=True)
    job_runner = _RecordingJobRunner()
    llm_resolver = _RecordingLLMResolver()

    extensions = SongFilmExtensions(
        auth_provider=_HeaderTenantAuth(),
        metadata_store=metadata_store,
        workspace_provider=workspace_provider,
        lock_provider=LocalLockProvider(),
        comfy_provider_resolver=comfy_resolver,
        llm_provider_resolver=llm_resolver,
        job_runner=job_runner,
        event_publisher=event_publisher,
        execution_hook=exec_hook,
    )

    app = create_app(
        settings=Settings(data_dir=tmp_path / "data"),
        extensions=extensions,
    )

    with TestClient(app) as tc:
        assert metadata_store.initialized is True

        # 1. Missing auth header -> 401
        assert tc.get("/api/projects").status_code == 401
        # Invalid tenant id (traversal attempt) -> 400
        assert tc.get("/api/projects", headers={"X-Tenant-Id": "../evil"}).status_code == 400

        hdr_a = {"X-Tenant-Id": "tenant_a", "X-User-Id": "alice"}
        hdr_b = {"X-Tenant-Id": "tenant_b", "X-User-Id": "bob"}

        # 2. Tenant A creates a project under its own workspace namespace
        res = tc.post("/api/projects", json={"title": "Tenant A Song"}, headers=hdr_a)
        assert res.status_code == 201
        pid = res.json()["id"]
        assert (tmp_path / "workspaces" / "tenant_a" / pid / "project.yaml").is_file()

        # Tenant B cannot see, access, stream files from, or chat on Tenant A's project
        assert tc.get("/api/projects", headers=hdr_b).json() == []
        assert tc.get(f"/api/projects/{pid}", headers=hdr_b).status_code == 404
        assert tc.get(f"/api/projects/{pid}/files/inputs/mix.wav", headers=hdr_b).status_code == 404
        assert tc.get(f"/api/projects/{pid}/assistant/messages", headers=hdr_b).status_code == 404

        # 3. Policy hook blocks custom engine/ComfyUI URL override in managed mode
        mode_res = tc.patch(
            f"/api/projects/{pid}/mode",
            json={"demo_mode": False, "comfy_url": "http://169.254.169.254"},
            headers=hdr_a,
        )
        assert mode_res.status_code == 403
        assert any(action == "update_mode" for _, action, _ in exec_hook.policies)

        # 4. Run pipeline stages for Tenant A and verify hooks, workload routing, and live events
        assert tc.post(f"/api/projects/{pid}/inputs/sample", headers=hdr_a).status_code == 200
        assert tc.post(f"/api/projects/{pid}/plan", headers=hdr_a).status_code == 200
        assert tc.post(f"/api/projects/{pid}/prompts/approve", headers=hdr_a).status_code == 200
        stills_res = tc.post(
            f"/api/projects/{pid}/stills/generate",
            json={"skip_preflight": True},
            headers=hdr_a,
        )
        assert stills_res.status_code == 200

        # Signed URL redirect via WorkspaceProvider.build_file_response
        file_res = tc.get(
            f"/api/projects/{pid}/files/inputs/mix.wav",
            headers=hdr_a,
            follow_redirects=False,
        )
        assert file_res.status_code == 307
        assert (
            file_res.headers["location"]
            == f"https://cdn.example.test/tenant_a/{pid}/inputs/mix.wav?sig=test"
        )

        # Forbidden paths and dotfiles are blocked BEFORE WorkspaceProvider.build_file_response runs
        before_signed = len(workspace_provider.signed_requests)
        assert tc.get(f"/api/projects/{pid}/files/project.yaml", headers=hdr_a).status_code == 403
        assert (
            tc.get(f"/api/projects/{pid}/files/inputs/.vocals_from_mix", headers=hdr_a).status_code
            == 403
        )
        assert len(workspace_provider.signed_requests) == before_signed

        # Approve stills -> video prompts -> generate videos -> approve -> assemble -> final render
        assert tc.post(f"/api/projects/{pid}/stills/approve-all", headers=hdr_a).status_code == 200
        assert (
            tc.post(f"/api/projects/{pid}/video-prompts/approve", headers=hdr_a).status_code == 200
        )
        assert (
            tc.post(
                f"/api/projects/{pid}/videos/generate", json={"draft": True}, headers=hdr_a
            ).status_code
            == 200
        )
        assert tc.post(f"/api/projects/{pid}/videos/approve-all", headers=hdr_a).status_code == 200
        assert (
            tc.post(
                f"/api/projects/{pid}/assemble",
                json={"force": False, "draft": True},
                headers=hdr_a,
            ).status_code
            == 200
        )

        # Final render dispatches through JobRunner instead of spawning an untracked thread
        render_res = tc.post(
            f"/api/projects/{pid}/final-render",
            json={"resolution": "720p"},
            headers=hdr_a,
        )
        assert render_res.status_code == 202
        assert job_runner.submitted == [("tenant_a", pid, "720p")]

        # Verify workload routing, operation scopes, stage transitions, and live events
        workloads = [w for tenant, w, _ in comfy_resolver.calls if tenant == "tenant_a"]
        assert "still" in workloads
        assert "video" in workloads

        ops = [op for tenant, _, op, ok in exec_hook.operations if tenant == "tenant_a" and ok]
        assert {"plan", "stills", "videos", "assemble"}.issubset(set(ops))

        transitions = [
            (old, new)
            for tenant, _, old, new in exec_hook.stage_transitions
            if tenant == "tenant_a"
        ]
        assert ("inputs", "prompts_review") in transitions
        assert ("prompts_review", "stills_review") in transitions
        assert ("stills_review", "video_prompts_review") in transitions
        assert ("video_prompts_review", "videos_review") in transitions
        assert ("videos_review", "assembled") in transitions

        assert any(t == "tenant_a" and p == pid for t, p, _ in event_publisher.run_events)
        assert any(
            et == "stage_changed" and payload["new_stage"] == "stills_review"
            for _, _, et, payload in event_publisher.project_events
        )

        # 5. Live Co-Director routes through LLMProviderResolver when configured
        exec_hook.deny_mode_override = False
        assert (
            tc.patch(
                f"/api/projects/{pid}/mode",
                json={"demo_mode": False, "llm_enabled": True},
                headers=hdr_a,
            ).status_code
            == 200
        )
        chat_res = tc.post(
            f"/api/projects/{pid}/assistant/chat",
            json={"message": "How is shot s001 looking?", "inspect_media": False},
            headers=hdr_a,
        )
        assert chat_res.status_code == 200
        assert chat_res.json()["message"]["content"] == "Enterprise metered LLM response."
        assert llm_resolver.calls == [("tenant_a", pid, "co_director")]
        assert any(op == "assistant_chat" and ok for _, _, op, ok in exec_hook.operations)


def test_failing_event_publisher_never_aborts_generation(tmp_path: Path) -> None:
    app = create_app(
        settings=Settings(data_dir=tmp_path / "data"),
        extensions=SongFilmExtensions(
            event_publisher=_RecordingEventPublisher(fail_on_publish=True),
        ),
    )
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Resilient Run"}).json()["id"]
        assert tc.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
        assert tc.post(f"/api/projects/{pid}/plan").status_code == 200
        assert tc.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
        res = tc.post(f"/api/projects/{pid}/stills/generate", json={"skip_preflight": True})
        assert res.status_code == 200
        assert res.json()["stage"] == "stills_review"


def test_create_app_extra_routers_lifespan_and_configure_app_not_shadowed_by_spa(
    tmp_path: Path,
) -> None:
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html><body>SPA</body></html>", encoding="utf-8")

    lifecycle: list[str] = []

    @asynccontextmanager
    async def _extra_lifespan(_app: FastAPI) -> AsyncIterator[None]:
        lifecycle.append("startup")
        yield
        lifecycle.append("shutdown")

    extra_router = APIRouter(prefix="/api/enterprise", tags=["enterprise"])

    @extra_router.get("/ping")
    def _ping() -> dict[str, str]:
        return {"ok": "enterprise"}

    configured_flag: list[bool] = []

    def _configure(app: FastAPI) -> None:
        configured_flag.append(True)

        @app.get("/api/enterprise/configured")
        def _configured() -> dict[str, bool]:
            return {"configured": True}

    app = create_app(
        settings=Settings(data_dir=tmp_path / "data", static_dir=static_dir),
        extra_routers=[extra_router],
        extra_lifespan=_extra_lifespan,
        configure_app=_configure,
        title="SongFilm Enterprise API",
    )
    assert app.title == "SongFilm Enterprise API"
    assert configured_flag == [True]

    with TestClient(app) as tc:
        assert lifecycle == ["startup"]
        assert tc.get("/api/enterprise/ping").json() == {"ok": "enterprise"}
        assert tc.get("/api/enterprise/configured").json() == {"configured": True}
        assert "SPA" in tc.get("/some/client/route").text
    assert lifecycle == ["startup", "shutdown"]


def test_thread_job_runner_propagates_request_context() -> None:
    runner = ThreadJobRunner()
    observed: list[str] = []
    done = threading.Event()
    ctx = RequestContext(tenant_id="tenant_bg", user_id="worker_user")
    dummy_job = FinalRenderJob(
        status="queued",
        resolution="720p",
        width=1280,
        height=720,
        mode="upscale",
        started_at="2026-11-22T00:00:00Z",
    )

    def _target() -> None:
        observed.append(current_request_context().tenant_id)
        done.set()

    runner.submit_final_render("proj_bg", dummy_job, _target, ctx)
    assert done.wait(timeout=5.0)
    assert observed == ["tenant_bg"]


def test_project_scoper_injects_ephemeral_llm_config(tmp_path: Path) -> None:
    observed_ops: list[tuple[str, str | None]] = []

    class _EphemeralLLMScoper:
        @contextmanager
        def scope(self, project: Project, op: OperationContext) -> Iterator[Project]:
            cfg = project.config.model_copy(deep=True)
            cfg.llm.base_url = "https://ephemeral-vllm.example.test/v1"
            scoped = Project(project.root, cfg, state=project.state, storage=project.storage)
            observed_ops.append((op.operation, scoped.config.llm.base_url))
            yield scoped

    app = create_app(
        settings=Settings(data_dir=tmp_path / "data"),
        extensions=SongFilmExtensions(project_scoper=_EphemeralLLMScoper()),
    )
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Scoped Run"}).json()["id"]
        assert tc.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
        assert tc.post(f"/api/projects/{pid}/plan").status_code == 200
        assert observed_ops == [("plan", "https://ephemeral-vllm.example.test/v1")]
        # Persisted project.yaml is untouched by ephemeral scoping
        detail = tc.get(f"/api/projects/{pid}").json()
        assert detail["llm_enabled"] is False


def test_list_projects_persists_mode_and_avoids_yaml_reparse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /api/projects reads persisted mode from metadata without parsing project.yaml."""
    from songfilm_api import service

    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        std_pid = tc.post("/api/projects", json={"title": "Standard Song"}).json()["id"]
        mix_pid = tc.post("/api/projects", json={"title": "Mix Set", "mode": "mix"}).json()["id"]
        switch_pid = tc.post("/api/projects", json={"title": "Switched"}).json()["id"]
        assert (
            tc.patch(
                f"/api/projects/{switch_pid}/mode",
                json={"demo_mode": True, "mode": "mix"},
            ).status_code
            == 200
        )

        # Neither safe_load_yaml nor _open_project_for_read should run during GET /api/projects.
        def _forbid(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("Unexpected YAML/project open during GET /api/projects")

        monkeypatch.setattr(service, "safe_load_yaml", _forbid)
        monkeypatch.setattr(service, "_open_project_for_read", _forbid)

        summaries = tc.get("/api/projects").json()
        by_id = {p["id"]: p for p in summaries}
        assert by_id[std_pid]["mode"] == "standard"
        assert by_id[mix_pid]["mode"] == "mix"
        assert by_id[switch_pid]["mode"] == "mix"


def test_list_projects_legacy_null_mode_caches_yaml_and_honors_manifest_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy SQLite rows (mode=NULL) parse project.yaml at most once per file version."""
    import json

    from songfilm_api import service
    from songfilm_api.db import get_db

    service._PROJECT_MODE_CACHE.clear()
    service._MANIFEST_SUMMARY_CACHE.clear()

    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        mix_pid = tc.post("/api/projects", json={"title": "Legacy Mix", "mode": "mix"}).json()["id"]
        fallback_pid = tc.post("/api/projects", json={"title": "Manifest Fallback"}).json()["id"]

        # Simulate pre-migration rows where the new mode column is NULL.
        with get_db() as conn:
            conn.execute("UPDATE projects SET mode = NULL")

        # For fallback_pid, remove mode from project.yaml and place mode=mix in manifest.json.
        fb_root = service._project_root(fallback_pid)
        (fb_root / "project.yaml").write_text("title: Manifest Fallback\n", encoding="utf-8")
        (fb_root / "manifest.json").write_text(
            json.dumps({"mode": "mix", "shots": [{"id": "s01"}], "chapters": [{"id": "ch01"}]}),
            encoding="utf-8",
        )

        yaml_calls = 0
        real_safe_load = service.safe_load_yaml

        def _counting_safe_load(text: str) -> Any:
            nonlocal yaml_calls
            yaml_calls += 1
            return real_safe_load(text)

        monkeypatch.setattr(service, "safe_load_yaml", _counting_safe_load)

        first = {p["id"]: p for p in tc.get("/api/projects").json()}
        assert first[mix_pid]["mode"] == "mix"
        assert first[fallback_pid]["mode"] == "mix"
        assert first[fallback_pid]["shot_count"] == 1
        assert first[fallback_pid]["chapter_count"] == 1
        assert yaml_calls == 2  # Exactly one parse per NULL-mode project on cold cache.

        # Repeated bursts hit the stat cache with zero additional YAML parses.
        for _ in range(5):
            again = {p["id"]: p for p in tc.get("/api/projects").json()}
            assert again[mix_pid]["mode"] == "mix"
            assert again[fallback_pid]["mode"] == "mix"
        assert yaml_calls == 2

        # Rewriting project.yaml invalidates the stat cache immediately.
        mix_cfg = service._project_root(mix_pid) / "project.yaml"
        mix_cfg.write_text("title: Legacy Mix\nmode: standard\n", encoding="utf-8")
        refreshed = {p["id"]: p for p in tc.get("/api/projects").json()}
        assert refreshed[mix_pid]["mode"] == "standard"
        assert yaml_calls == 3


def test_list_projects_legacy_metadata_store_without_mode_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """External MetadataStores without a 'mode' column remain compatible and use stat caching."""
    from songfilm_api import service

    class _NoModeTenantStore(_InMemoryTenantMetadataStore):
        _ALLOWED = {
            "title",
            "music_style",
            "director_guidance",
            "exclusions",
            "demo_mode",
            "stage",
            "prompts_approved",
            "video_prompts_approved",
            "still_approvals",
            "video_approvals",
            "last_events",
            "assembled_video_path",
            "final_render",
            "autopilot",
            "updated_at",
        }

        def create_project(self, meta: dict[str, Any], ctx: RequestContext) -> dict[str, Any]:
            filtered = {k: v for k, v in meta.items() if k in self._ALLOWED | {"id", "created_at"}}
            return super().create_project(filtered, ctx)

        def update_project(
            self, project_id: str, fields: Mapping[str, Any], ctx: RequestContext
        ) -> dict[str, Any] | None:
            for key in fields:
                if key not in self._ALLOWED:
                    raise ValueError(f"Unsupported project metadata field: {key!r}")
            return super().update_project(project_id, fields, ctx)

    service._PROJECT_MODE_CACHE.clear()
    app = create_app(
        settings=Settings(data_dir=tmp_path / "data"),
        extensions=SongFilmExtensions(metadata_store=_NoModeTenantStore()),
    )
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Legacy Postgres"}).json()["id"]
        assert (
            tc.patch(
                f"/api/projects/{pid}/mode",
                json={"demo_mode": True, "mode": "mix"},
            ).status_code
            == 200
        )

        yaml_calls = 0
        real_safe_load = service.safe_load_yaml

        def _counting_safe_load(text: str) -> Any:
            nonlocal yaml_calls
            yaml_calls += 1
            return real_safe_load(text)

        monkeypatch.setattr(service, "safe_load_yaml", _counting_safe_load)

        for _ in range(5):
            summaries = tc.get("/api/projects").json()
            assert summaries[0]["id"] == pid
            assert summaries[0]["mode"] == "mix"
        assert yaml_calls == 1


def test_stat_cache_rejects_symlinks_in_list_projects(tmp_path: Path) -> None:
    """_StatCache uses lstat so symlinked project.yaml/manifest.json cannot escape project root."""
    from songfilm_api import service
    from songfilm_api.db import get_db

    service._PROJECT_MODE_CACHE.clear()
    service._MANIFEST_SUMMARY_CACHE.clear()

    app = create_app(settings=Settings(data_dir=tmp_path / "data"))
    with TestClient(app) as tc:
        pid = tc.post("/api/projects", json={"title": "Symlink Guard"}).json()["id"]
        with get_db() as conn:
            conn.execute("UPDATE projects SET mode = NULL WHERE id = ?", (pid,))

        outside_yaml = tmp_path / "outside.yaml"
        outside_yaml.write_text("mode: mix\n", encoding="utf-8")
        outside_manifest = tmp_path / "outside.json"
        outside_manifest.write_text(
            '{"mode": "mix", "shots": [{"id": "s01"}], "chapters": [{"id": "ch01"}]}',
            encoding="utf-8",
        )

        root = service._project_root(pid)
        cfg_path = root / "project.yaml"
        cfg_path.unlink()
        cfg_path.symlink_to(outside_yaml)
        (root / "manifest.json").symlink_to(outside_manifest)

        summaries = {p["id"]: p for p in tc.get("/api/projects").json()}
        assert summaries[pid]["mode"] == "standard"
        assert summaries[pid]["shot_count"] == 0
        assert summaries[pid]["chapter_count"] == 0


def test_safe_load_yaml_blocks_unsafe_and_malformed_payloads() -> None:
    """safe_load_yaml rejects Python object tags, multi-doc streams, and deep nesting."""
    import yaml

    from songfilm_api.extensions import safe_load_yaml

    assert safe_load_yaml("") is None
    assert safe_load_yaml("mode: mix\n") == {"mode": "mix"}

    with pytest.raises(yaml.YAMLError):
        safe_load_yaml("!!python/object/apply:os.system ['echo pwned']")

    with pytest.raises(yaml.YAMLError):
        safe_load_yaml("a: 1\n---\nb: 2\n")

    with pytest.raises((RecursionError, yaml.YAMLError)):
        safe_load_yaml("[" * 5000 + "]" * 5000)


def test_apply_runtime_lipsync_backend_sets_syncnet_and_ltx_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_apply_runtime_lipsync_backend enables SyncNet compensation and LTX 46 ms VAE offset."""
    from mvdirector.config import ProjectConfig

    from songfilm_api import service

    monkeypatch.setattr(service, "syncnet_available", lambda: True)

    cfg = ProjectConfig()
    cfg.qc.lipsync_backend = "stable_syncnet"
    cfg.comfy.workflows["lipsync"] = "ltx_lipsync.bindings.json"
    cfg.video.audio_vae_offset_seconds = 0.0
    cfg.qc.video.lipsync_min_confidence = 0.0

    service._apply_runtime_lipsync_backend(cfg)
    assert cfg.video.sync_delay_compensation is True
    assert cfg.qc.video.lipsync_min_confidence == pytest.approx(0.2)
    # Must stay within VideoQCConfig's [0.0, 1.0] schema bound so lag compensation stays active.
    assert 0.0 < cfg.qc.video.lipsync_min_confidence <= 1.0
    assert cfg.video.audio_vae_offset_seconds == pytest.approx(0.046)

    # Custom non-zero offset and non-LTX workflow are preserved.
    custom_cfg = ProjectConfig()
    custom_cfg.qc.lipsync_backend = "mediapipe"
    custom_cfg.comfy.workflows["lipsync"] = "infinitetalk_lipsync.bindings.json"
    custom_cfg.video.audio_vae_offset_seconds = 0.0
    service._apply_runtime_lipsync_backend(custom_cfg)
    assert custom_cfg.video.audio_vae_offset_seconds == 0.0

    override_cfg = ProjectConfig()
    override_cfg.qc.lipsync_backend = "mediapipe"
    override_cfg.comfy.workflows["lipsync"] = "ltx_lipsync.bindings.json"
    override_cfg.video.audio_vae_offset_seconds = 0.025
    service._apply_runtime_lipsync_backend(override_cfg)
    assert override_cfg.video.audio_vae_offset_seconds == pytest.approx(0.025)


def test_brief_in_live_mode_does_not_leak_studio_secrets_or_runtime_overrides(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Brief config updates must persist outside scoped_project so secrets/overrides never leak."""
    import yaml

    from songfilm_api import service

    monkeypatch.setattr(service, "syncnet_available", lambda: True)
    resp = client.patch(
        "/api/settings",
        json={
            "comfy_url": "http://127.0.0.1:8188",
            "comfy_auth_type": "bearer",
            "comfy_token": "SECRET_STUDIO_BEARER_TOKEN",
            "comfy_org_api_key": "SECRET_COMFY_ORG_KEY",
        },
    )
    assert resp.status_code == 200, resp.text

    created = client.post("/api/projects", json={"title": "Brief Leak Check", "demo_mode": False})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    # Rule-based brief in Live mode with llm_enabled=False and unset inputs.lyrics.
    mode_resp = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False, "llm_enabled": False, "auto_optimize": False},
    )
    assert mode_resp.status_code == 200, mode_resp.text

    cfg_path = service._project_root(pid) / "project.yaml"
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["inputs"]["lyrics"] = None
    cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    brief_resp = client.post(f"/api/projects/{pid}/brief", json={"idea": "Midnight skyline run"})
    assert brief_resp.status_code == 200, brief_resp.text
    assert brief_resp.json()["inputs"]["has_lyrics"] is True

    yaml_after = cfg_path.read_text(encoding="utf-8")
    assert "SECRET_STUDIO_BEARER_TOKEN" not in yaml_after
    assert "SECRET_COMFY_ORG_KEY" not in yaml_after
    parsed_after = yaml.safe_load(yaml_after)
    assert parsed_after["video"]["sync_delay_compensation"] is False
    assert parsed_after["qc"]["video"]["lipsync_min_confidence"] == pytest.approx(0.0)


def test_pipeline_settings_and_mode_reject_mvdirector_schema_violations_without_bricking(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invalid mvdirector config values must return 400/422 and never corrupt project.yaml."""
    from songfilm_api import service

    monkeypatch.delenv("MVD_LLM_URL", raising=False)
    created = client.post("/api/projects", json={"title": "Schema Guard", "demo_mode": False})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    # Boundary values for lipsync_min_confidence.
    for bad_conf in (-0.1, 1.01, 1.5, True, False, "NaN", "Infinity"):
        r_bad = client.patch(
            f"/api/projects/{pid}/settings", json={"lipsync_min_confidence": bad_conf}
        )
        assert r_bad.status_code == 422, f"expected 422 for {bad_conf!r}, got {r_bad.status_code}"

    for ok_conf in (0.0, 0.2, 1.0):
        r_ok = client.patch(
            f"/api/projects/{pid}/settings", json={"lipsync_min_confidence": ok_conf}
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["pipeline_settings"]["lipsync_min_confidence"] == pytest.approx(ok_conf)

    # Cross-field MixConfig invariant: xfade_seconds must be < clip_seconds / 2.
    r_mix = client.patch(
        f"/api/projects/{pid}/settings",
        json={"mix_clip_seconds": 4.0, "mix_xfade_seconds": 2.5},
    )
    assert r_mix.status_code == 400, r_mix.text
    assert client.get(f"/api/projects/{pid}").status_code == 200

    # Unsupported color_grade for installed mvdirector must return 400 instead of bricking.
    proj = service.open_project(pid)
    supported_grades = service._supported_color_grades(proj.config)
    unsupported = [g for g in ("kodak_2383", "teal_amber") if g not in supported_grades]
    if unsupported:
        r_grade = client.patch(
            f"/api/projects/{pid}/settings", json={"color_grade": unsupported[0]}
        )
        assert r_grade.status_code == 400, r_grade.text
        assert client.get(f"/api/projects/{pid}").status_code == 200

    # openai_compatible without base_url must fail cleanly with 400 and keep project readable.
    r_llm = client.patch(
        f"/api/projects/{pid}/mode",
        json={
            "demo_mode": False,
            "llm_provider": "openai_compatible",
            "llm_model": "llama3",
            "llm_base_url": "",
            "auto_optimize": False,
        },
    )
    assert r_llm.status_code == 400, r_llm.text
    assert client.get(f"/api/projects/{pid}").status_code == 200
