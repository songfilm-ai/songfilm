# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Extension seams for hosting SongFilm in multi-tenant or enterprise deployments.

Open-source SongFilm runs single-user and local by default using SQLite, local project folders,
in-process locks, and daemon threads. A separate private/enterprise package can import
``songfilm_api`` without modifying MPL-2.0 source files by passing a custom
:class:`SongFilmExtensions` bundle to :func:`songfilm_api.main.create_app` (or
:func:`set_extensions`).
"""

from __future__ import annotations

import contextvars
import inspect
import itertools
import json
import logging
import math
import mimetypes
import os
import re
import shutil
import stat
import threading
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, BinaryIO, Literal, Protocol, runtime_checkable

import anyio
import mvdirector.config as _mvdirector_config
import yaml
from fastapi import HTTPException, Request, Response, status
from mvdirector.comfy.provider import ComfyEndpointProvider
from mvdirector.comfy.router import ProfileFilterHook
from mvdirector.config import CONFIG_FILENAME, ProjectConfig
from mvdirector.errors import ConfigError, MVDError, ProjectLocked
from mvdirector.llm import LLMClient
from mvdirector.models import Analysis, Manifest, validate_safe_id
from mvdirector.project import Project
from mvdirector.store import LocalStateStore
from PIL import Image
from starlette.types import Receive, Scope, Send

from songfilm_api import audio_polish
from songfilm_api.config import get_settings
from songfilm_api.db import get_db, init_db, row_to_project_meta
from songfilm_api.demo import DemoComfyProvider
from songfilm_api.schemas import ChatMessageOut, FinalRenderJob, SuggestedShotFix

ALLOWED_SERVE_PREFIXES: tuple[str, ...] = ("inputs/", "assets/", "output/")
_ENV_VAR_PLACEHOLDER_RE = re.compile(r"\$\{[^}]+\}")
logger = logging.getLogger(__name__)

try:
    from mvdirector.generation.cutout import BackgroundRemovalHook
except ImportError:  # pragma: no cover - compatibility with mvdirector without cutout module

    @runtime_checkable
    class BackgroundRemovalHook(Protocol):  # type: ignore[no-redef]
        """Model-agnostic hook isolating a foreground subject onto a neutral cutout."""

        def remove_background(
            self,
            image: Image.Image,
            *,
            background_rgb: tuple[int, int, int] = (235, 235, 235),
        ) -> Image.Image: ...


_mvd_safe_load_yaml: Callable[[str], Any] | None = getattr(
    _mvdirector_config, "safe_load_yaml", None
)
if _mvd_safe_load_yaml is not None:
    safe_load_yaml = _mvd_safe_load_yaml
else:  # pragma: no cover - compatibility with mvdirector 1.1.0
    try:
        from yaml._yaml import CParser as _CParser
        from yaml.composer import Composer as _Composer
        from yaml.constructor import SafeConstructor as _SafeConstructor
        from yaml.resolver import Resolver as _Resolver

        class _FastSafeLoader(_Composer, _CParser, _SafeConstructor, _Resolver):
            def __init__(self, stream: Any) -> None:
                _CParser.__init__(self, stream)
                _Composer.__init__(self)
                _SafeConstructor.__init__(self)
                _Resolver.__init__(self)

        def safe_load_yaml(text: str) -> Any:
            """Parse YAML using libyaml's C parser with SafeConstructor and depth safety."""
            loader = _FastSafeLoader(text)
            try:
                return loader.get_single_data()
            finally:
                loader.dispose()

    except ImportError:

        def safe_load_yaml(text: str) -> Any:
            """Parse YAML using PyYAML's SafeLoader."""
            return yaml.safe_load(text)


WorkloadKind = Literal["reference", "plates", "still", "video", "upscale"]
LLMPurpose = Literal["co_director", "style_refs"]
OperationKind = Literal[
    "prepare",
    "analyze",
    "brief",
    "plan",
    "reference",
    "plates",
    "stills",
    "videos",
    "assemble",
    "final_render",
    "autopilot",
    "assistant_chat",
]
PipelineStage = Literal[
    "prepare",
    "brief",
    "analyze",
    "plan",
    "tune",
    "reference",
    "plates",
    "props",
    "turnaround",
    "plate_edit",
    "draft_grid",
    "stills",
    "repair_still",
    "videos",
    "assemble",
    "upscale",
]

# Strictly allowlisted SQLite column names for update_project().
_PROJECT_FIELD_SPECS: Mapping[str, tuple[str, Literal["raw", "int", "json"]]] = MappingProxyType(
    {
        "title": ("title", "raw"),
        "mode": ("mode", "raw"),
        "music_style": ("music_style", "raw"),
        "director_guidance": ("director_guidance", "raw"),
        "exclusions": ("exclusions_json", "json"),
        "demo_mode": ("demo_mode", "int"),
        "stage": ("stage", "raw"),
        "prompts_approved": ("prompts_approved", "int"),
        "video_prompts_approved": ("video_prompts_approved", "int"),
        "still_approvals": ("still_approvals_json", "json"),
        "video_approvals": ("video_approvals_json", "json"),
        "last_events": ("last_events_json", "json"),
        "assembled_video_path": ("assembled_video_path", "raw"),
        "final_render": ("final_render_json", "json"),
        "autopilot": ("autopilot_json", "json"),
        "updated_at": ("updated_at", "raw"),
    }
)


@dataclass(frozen=True)
class RequestContext:
    """Tenant and actor identity bound to the current API request or background job."""

    tenant_id: str = "default"
    user_id: str | None = None
    roles: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        validate_safe_id(self.tenant_id, "tenant id")
        object.__setattr__(self, "roles", tuple(self.roles))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))


DEFAULT_REQUEST_CONTEXT = RequestContext()

_REQUEST_CONTEXT: contextvars.ContextVar[RequestContext] = contextvars.ContextVar(
    "songfilm_request_context",
    default=DEFAULT_REQUEST_CONTEXT,
)


def current_request_context() -> RequestContext:
    """Return the active :class:`RequestContext` (defaults to single-user local context)."""
    return _REQUEST_CONTEXT.get()


@contextmanager
def use_request_context(ctx: RequestContext) -> Iterator[RequestContext]:
    """Bind ``ctx`` for the duration of a block, restoring the prior context on exit."""
    token = _REQUEST_CONTEXT.set(ctx)
    try:
        yield ctx
    finally:
        _REQUEST_CONTEXT.reset(token)


@dataclass(frozen=True)
class OperationContext:
    """Structured descriptor passed to :class:`ExecutionHook.operation_scope`."""

    operation: OperationKind
    project_id: str
    ctx: RequestContext
    demo_mode: bool
    shot_ids: tuple[str, ...] | None = None
    draft: bool | None = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if self.shot_ids is not None:
            object.__setattr__(self, "shot_ids", tuple(self.shot_ids))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))


# --- Extension Protocols ------------------------------------------------------


@runtime_checkable
class AuthProvider(Protocol):
    """Authenticate an incoming HTTP request and resolve its tenant/actor context."""

    def authenticate(self, request: Request) -> RequestContext | Awaitable[RequestContext]: ...


@runtime_checkable
class MetadataStore(Protocol):
    """Persistence for SongFilm studio metadata and AI Co-Director chat history."""

    def init(self) -> None: ...

    def list_projects(self, ctx: RequestContext) -> list[dict[str, Any]]: ...

    def get_project(self, project_id: str, ctx: RequestContext) -> dict[str, Any] | None: ...

    def create_project(self, meta: dict[str, Any], ctx: RequestContext) -> dict[str, Any]: ...

    def update_project(
        self, project_id: str, fields: Mapping[str, Any], ctx: RequestContext
    ) -> dict[str, Any] | None: ...

    def save_final_render(
        self, project_id: str, job: dict[str, Any], updated_at: str, ctx: RequestContext
    ) -> None: ...

    def delete_project(self, project_id: str, ctx: RequestContext) -> bool: ...

    def list_chat_messages(self, project_id: str, ctx: RequestContext) -> list[ChatMessageOut]: ...

    def add_chat_message(
        self, project_id: str, msg: ChatMessageOut, ctx: RequestContext
    ) -> ChatMessageOut: ...

    def clear_chat_messages(self, project_id: str, ctx: RequestContext) -> None: ...


@runtime_checkable
class WorkspaceProvider(Protocol):
    """Provides local workspace paths, wired ``mvdirector.Project`` instances, and media serving."""

    def project_root(self, project_id: str, ctx: RequestContext) -> Path: ...

    def open_project(
        self, project_id: str, ctx: RequestContext, *, read_only: bool = False
    ) -> Project: ...

    def delete_workspace(self, project_id: str, ctx: RequestContext) -> None: ...

    def build_file_response(
        self, project_id: str, relative_path: str, ctx: RequestContext
    ) -> Response: ...


@runtime_checkable
class LockProvider(Protocol):
    """Per-project mutual exclusion for mutating studio operations."""

    def acquire(self, project_id: str, ctx: RequestContext) -> AbstractContextManager[None]: ...

    def release_project(self, project_id: str, ctx: RequestContext) -> None: ...


@runtime_checkable
class ComfyProviderResolver(Protocol):
    """Selects a ``ComfyEndpointProvider`` (worker pool / cloud backend) per workload."""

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
    ) -> ComfyEndpointProvider | None: ...


@runtime_checkable
class LLMProviderResolver(Protocol):
    """Optional factory for SongFilm's direct LLM calls (Co-Director and style refs)."""

    def resolve(
        self,
        project_id: str,
        project: Project,
        *,
        purpose: LLMPurpose,
        ctx: RequestContext,
    ) -> LLMClient | None: ...


@runtime_checkable
class ProjectScoper(Protocol):
    """Optionally wraps a ``Project`` with ephemeral runtime config for a billable operation.

    Useful for leasing on-demand LLM endpoints (e.g. cloud GPU vLLM) or injecting per-tenant
    provider overrides during ``brief``, ``plan``, ``stills``, ``videos``, ``final_render``,
    or ``assistant_chat`` without mutating persisted ``project.yaml``.
    """

    def scope(self, project: Project, op: OperationContext) -> AbstractContextManager[Project]: ...


@runtime_checkable
class JobRunner(Protocol):
    """Dispatches asynchronous long-running studio jobs (e.g. offline final renders)."""

    def submit_final_render(
        self,
        project_id: str,
        job: FinalRenderJob,
        target: Callable[[], None],
        ctx: RequestContext,
    ) -> None: ...

    def cancel_final_render(
        self,
        project_id: str,
        ctx: RequestContext,
    ) -> bool: ...


@runtime_checkable
class EventPublisher(Protocol):
    """Publishes live ``RunEvent`` and project lifecycle updates (e.g. to Redis Pub/Sub / SSE)."""

    def publish_run_event(
        self, project_id: str, event: dict[str, Any], ctx: RequestContext
    ) -> None: ...

    def publish_project_event(
        self,
        project_id: str,
        event_type: str,
        payload: Mapping[str, Any],
        ctx: RequestContext,
    ) -> None: ...


@runtime_checkable
class ExecutionHook(Protocol):
    """Policy checks, quota/credit reservation scopes, and stage-transition notifications."""

    def check_policy(
        self, action: str, payload: Mapping[str, Any], ctx: RequestContext
    ) -> None: ...

    def operation_scope(self, op: OperationContext) -> AbstractContextManager[None]: ...

    def on_stage_transition(
        self, project_id: str, old_stage: str, new_stage: str, ctx: RequestContext
    ) -> None: ...


@runtime_checkable
class PipelineStageHook(Protocol):
    """Optional hook to augment ``mvdirector.api`` keyword arguments per pipeline stage.

    Called immediately before ``songfilm_api.service`` invokes an ``mvdirector.api`` stage
    function so downstream/enterprise wrappers can pass new or proprietary ``mvdirector``
    parameters directly without modifying open-source schemas or service functions.
    Return a mapping of extra or override keyword arguments (or ``None``).
    """

    def prepare_stage_kwargs(
        self,
        stage: PipelineStage,
        project: Project,
        op: OperationContext,
        kwargs: Mapping[str, Any],
    ) -> Mapping[str, Any] | None: ...


@runtime_checkable
class ProfileFilterResolver(Protocol):
    """Optional hook supplying an external ``mvdirector`` workflow profile filter per request.

    Downstream/enterprise hosts can use this hook to enforce commercial, territory, revenue,
    or cost-tier gating on workflow profiles without storing gating rules in open-source
    ``songfilm`` or ``mvdirector``.
    """

    def resolve(
        self,
        project_id: str,
        project: Project,
        ctx: RequestContext,
    ) -> ProfileFilterHook | None: ...


@runtime_checkable
class BackgroundRemovalResolver(Protocol):
    """Optional hook supplying a model-agnostic :class:`BackgroundRemovalHook` per request."""

    def resolve(
        self,
        project_id: str,
        project: Project,
        *,
        demo_mode: bool,
        ctx: RequestContext,
    ) -> BackgroundRemovalHook | None: ...


# --- Default Open-Source Implementations --------------------------------------


class AnonymousAuthProvider:
    """Single-user local default: every request runs in :data:`DEFAULT_REQUEST_CONTEXT`."""

    def authenticate(self, request: Request) -> RequestContext:
        del request
        return DEFAULT_REQUEST_CONTEXT


class SQLiteMetadataStore:
    """Default local SQLite metadata and chat store backed by :mod:`songfilm_api.db`."""

    def init(self) -> None:
        init_db()

    def list_projects(self, ctx: RequestContext) -> list[dict[str, Any]]:
        del ctx
        with get_db() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
        return [row_to_project_meta(row) for row in rows]

    def get_project(self, project_id: str, ctx: RequestContext) -> dict[str, Any] | None:
        del ctx
        with get_db() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return row_to_project_meta(row) if row is not None else None

    def create_project(self, meta: dict[str, Any], ctx: RequestContext) -> dict[str, Any]:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO projects (
                    id, title, mode, music_style, director_guidance, exclusions_json, demo_mode,
                    stage, prompts_approved, video_prompts_approved,
                    still_approvals_json, video_approvals_json, last_events_json,
                    assembled_video_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    meta["id"],
                    meta["title"],
                    meta.get("mode"),
                    meta.get("music_style", ""),
                    meta.get("director_guidance", ""),
                    json.dumps(meta.get("exclusions", [])),
                    int(bool(meta.get("demo_mode", True))),
                    meta.get("stage", "inputs"),
                    int(bool(meta.get("prompts_approved", False))),
                    int(bool(meta.get("video_prompts_approved", False))),
                    json.dumps(meta.get("still_approvals", {})),
                    json.dumps(meta.get("video_approvals", {})),
                    json.dumps(meta.get("last_events", [])),
                    meta.get("assembled_video_path"),
                    meta["created_at"],
                    meta["updated_at"],
                ),
            )
        created = self.get_project(str(meta["id"]), ctx)
        if created is None:
            raise RuntimeError(f"Inserted project '{meta['id']}' could not be read back.")
        return created

    def update_project(
        self, project_id: str, fields: Mapping[str, Any], ctx: RequestContext
    ) -> dict[str, Any] | None:
        if not fields:
            return self.get_project(project_id, ctx)
        assignments: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            spec = _PROJECT_FIELD_SPECS.get(key)
            if spec is None:
                raise ValueError(f"Unsupported project metadata field: {key!r}")
            column, kind = spec
            assignments.append(f"{column} = ?")
            if kind == "int":
                values.append(int(bool(value)))
            elif kind == "json":
                values.append(json.dumps(value) if value is not None else None)
            else:
                values.append(value)
        values.append(project_id)
        with get_db() as conn:
            conn.execute(
                f"UPDATE projects SET {', '.join(assignments)} WHERE id = ?",  # noqa: S608
                values,
            )
        return self.get_project(project_id, ctx)

    def save_final_render(
        self, project_id: str, job: dict[str, Any], updated_at: str, ctx: RequestContext
    ) -> None:
        del ctx
        with get_db() as conn:
            conn.execute(
                "UPDATE projects SET final_render_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(job), updated_at, project_id),
            )

    def delete_project(self, project_id: str, ctx: RequestContext) -> bool:
        del ctx
        with get_db() as conn:
            cursor = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        return cursor.rowcount > 0

    def list_chat_messages(self, project_id: str, ctx: RequestContext) -> list[ChatMessageOut]:
        del ctx
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT id, role, content, shot_id, suggested_fix_json, created_at
                  FROM chat_messages
                 WHERE project_id = ?
                 ORDER BY created_at ASC, rowid ASC
                """,
                (project_id,),
            ).fetchall()
        messages: list[ChatMessageOut] = []
        for row in rows:
            fix_raw = row["suggested_fix_json"]
            fix = SuggestedShotFix.model_validate_json(fix_raw) if fix_raw else None
            messages.append(
                ChatMessageOut(
                    id=str(row["id"]),
                    role=row["role"],
                    content=str(row["content"]),
                    shot_id=row["shot_id"],
                    suggested_fix=fix,
                    created_at=str(row["created_at"]),
                )
            )
        return messages

    def add_chat_message(
        self, project_id: str, msg: ChatMessageOut, ctx: RequestContext
    ) -> ChatMessageOut:
        del ctx
        fix_json = msg.suggested_fix.model_dump_json() if msg.suggested_fix is not None else None
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO chat_messages (
                    id, project_id, role, content, shot_id, suggested_fix_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg.id,
                    project_id,
                    msg.role,
                    msg.content,
                    msg.shot_id,
                    fix_json,
                    msg.created_at,
                ),
            )
        return msg

    def clear_chat_messages(self, project_id: str, ctx: RequestContext) -> None:
        del ctx
        with get_db() as conn:
            conn.execute("DELETE FROM chat_messages WHERE project_id = ?", (project_id,))


class _SafeLocalStateStore(LocalStateStore):
    """Local state store that refuses symlinked or directory ``manifest.json``/``analysis.json``."""

    @staticmethod
    def _is_unsafe(path: Path) -> bool:
        try:
            return path.is_symlink() or (path.exists() and not path.is_file())
        except OSError:
            return True

    def has_manifest(self) -> bool:
        if self._is_unsafe(self.manifest_path):
            return False
        return super().has_manifest()

    def load_manifest(self) -> Manifest:
        if self._is_unsafe(self.manifest_path):
            raise ConfigError(
                "Project manifest path must be a regular file inside the project workspace."
            )
        return super().load_manifest()

    def save_manifest(self, manifest: Manifest) -> None:
        if self._is_unsafe(self.manifest_path):
            raise ConfigError(
                "Project manifest path must be a regular file inside the project workspace."
            )
        super().save_manifest(manifest)

    def load_analysis(self) -> Analysis:
        if self._is_unsafe(self.analysis_path):
            raise ConfigError(
                "Project analysis path must be a regular file inside the project workspace."
            )
        return super().load_analysis()

    def save_analysis(self, analysis: Analysis) -> None:
        if self._is_unsafe(self.analysis_path):
            raise ConfigError(
                "Project analysis path must be a regular file inside the project workspace."
            )
        super().save_analysis(analysis)


def open_local_project(root: Path, *, read_only: bool = False) -> Project:
    """Open a local ``mvdirector.Project``, tolerating unset ``${ENV}`` vars when read-only."""
    safe_state = _SafeLocalStateStore(root)
    if not read_only:
        return Project.open(root, state=safe_state)
    try:
        return Project.open(root, state=safe_state)
    except MVDError as exc:
        cfg_path = root / CONFIG_FILENAME
        if not cfg_path.is_file():
            raise
        try:
            raw = safe_load_yaml(cfg_path.read_text(encoding="utf-8")) or {}
        except (OSError, UnicodeDecodeError, yaml.YAMLError, RecursionError):
            raise exc from None
        if not isinstance(raw, dict):
            raise
        comfy = raw.get("comfy")
        if isinstance(comfy, dict):
            headers = comfy.get("headers")
            if isinstance(headers, dict):
                comfy["headers"] = {
                    k: v
                    for k, v in headers.items()
                    if not (isinstance(v, str) and _ENV_VAR_PLACEHOLDER_RE.search(v))
                }
            base_url = comfy.get("base_url")
            if isinstance(base_url, str) and _ENV_VAR_PLACEHOLDER_RE.search(base_url):
                comfy["base_url"] = "http://127.0.0.1:8188"

        def _scrub_llm_section(section: Any) -> None:
            if not isinstance(section, dict):
                return
            section_url = section.get("base_url")
            if isinstance(section_url, str) and _ENV_VAR_PLACEHOLDER_RE.search(section_url):
                section["base_url"] = (
                    "http://127.0.0.1:1234/v1"
                    if section.get("provider") == "openai_compatible"
                    else None
                )

        _scrub_llm_section(raw.get("llm"))
        qc_raw = raw.get("qc")
        if isinstance(qc_raw, dict):
            _scrub_llm_section(qc_raw.get("llm"))
        planning_raw = raw.get("planning")
        if isinstance(planning_raw, dict):
            _scrub_llm_section(planning_raw.get("audio_llm"))
        try:
            validated = ProjectConfig.model_validate(raw)
        except Exception:
            raise exc from None
        return Project(root, validated, state=safe_state)


def validate_servable_relative_path(relative_path: str) -> str:
    """Ensure a client media path stays under ``inputs/``, ``assets/``, or ``output/``.

    Enforced centrally before delegating to :meth:`WorkspaceProvider.build_file_response` so
    custom object-storage / signed-URL providers can never be tricked into signing paths outside
    the allowed media prefixes or exposing hidden dotfiles.
    """
    if "\x00" in relative_path or "\\" in relative_path:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to this project file is not permitted.",
        )
    cleaned = relative_path.lstrip("/")
    raw_parts = [part for part in cleaned.split("/") if part]
    if not raw_parts or any(part.startswith(".") for part in raw_parts):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to this project file is not permitted.",
        )
    normalized = "/".join(raw_parts)
    if not any(
        normalized.startswith(prefix) and len(normalized) > len(prefix)
        for prefix in ALLOWED_SERVE_PREFIXES
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to this project file is not permitted.",
        )
    return normalized


def resolve_local_project_file(root: Path, project: Project, relative_path: str) -> Path:
    """Validate and resolve a safe readable file inside ``inputs/``, ``assets/``, or ``output/``."""
    safe_rel = validate_servable_relative_path(relative_path)
    resolved_root = root.resolve()
    # Walk every path segment without following symlinks so in-root directory symlinks
    # (e.g. inputs -> ., output -> .) or file symlinks cannot bypass ALLOWED_SERVE_PREFIXES.
    cur = resolved_root
    try:
        for part in PurePosixPath(safe_rel).parts:
            cur = cur / part
            if cur.is_symlink():
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access to this project file is not permitted.",
                )
        target = project.path(safe_rel).resolve()
    except HTTPException:
        raise
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File not found: {relative_path}",
        ) from exc
    allowed_roots = tuple(resolved_root / prefix.rstrip("/") for prefix in ALLOWED_SERVE_PREFIXES)
    if not any(target.is_relative_to(allowed) for allowed in allowed_roots):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to this project file is not permitted.",
        )
    # Block hidden dotfiles (internal markers or temp .conv_*/.copy_* files).
    rel_parts = target.relative_to(resolved_root).parts
    if any(part.startswith(".") for part in rel_parts):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to hidden project files is not permitted.",
        )
    try:
        is_file = target.is_file()
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File not found: {relative_path}",
        ) from exc
    if not is_file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File not found: {relative_path}",
        )
    return target


_FILE_CHUNK_SIZE = 64 * 1024
# Cap digit count to 20 (max uint64 is 20 digits) so huge numeric Range headers
# never trip Python's int_max_str_digits (4300) limit.
_RANGE_RE = re.compile(r"^bytes=(\d{0,20})-(\d{0,20})$")


class _OpenedFileResponse(Response):
    """Stream from an already-opened file object so concurrent unlinks cannot 500."""

    def __init__(
        self,
        file_obj: BinaryIO,
        file_size: int,
        *,
        media_type: str = "application/octet-stream",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._file: BinaryIO | None = file_obj
        self._file_size = file_size
        merged = {
            "Accept-Ranges": "bytes",
            "X-Content-Type-Options": "nosniff",
            **(dict(headers) if headers else {}),
        }
        super().__init__(content=b"", status_code=200, headers=merged, media_type=media_type)

    def _close(self) -> None:
        fh = self._file
        self._file = None
        if fh is not None:
            with suppress(OSError):
                fh.close()

    def __del__(self) -> None:
        self._close()

    @staticmethod
    def _parse_range(
        header: str, file_size: int
    ) -> tuple[int, int] | Literal["invalid", "unsatisfiable"]:
        match = _RANGE_RE.match(header.strip())
        if not match:
            return "invalid"
        start_s, end_s = match.groups()
        if not start_s and not end_s:
            return "invalid"
        if file_size <= 0:
            return "unsatisfiable"
        try:
            if start_s:
                start = int(start_s)
                end = int(end_s) if end_s else file_size - 1
                if start >= file_size or end < start:
                    return "unsatisfiable"
                return (start, min(end, file_size - 1))
            suffix = int(end_s)
        except ValueError:
            return "invalid"
        if suffix <= 0:
            return "unsatisfiable"
        return (max(0, file_size - suffix), file_size - 1)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        del receive
        fh = self._file
        try:
            if fh is None:
                raise RuntimeError("Response stream has already been closed.")
            method = str(scope.get("method", "GET")).upper()
            range_header: str | None = None
            for raw_k, raw_v in scope.get("headers", ()):
                if raw_k.lower() == b"range":
                    range_header = raw_v.decode("latin-1")
                    break

            status_code = 200
            start = 0
            end = self._file_size - 1
            extra_headers: list[tuple[bytes, bytes]] = []

            if range_header is not None:
                parsed = self._parse_range(range_header, self._file_size)
                if parsed == "unsatisfiable":
                    headers = [
                        (k, v) for k, v in self.raw_headers if k.lower() != b"content-length"
                    ] + [
                        (b"content-range", f"bytes */{self._file_size}".encode("latin-1")),
                        (b"content-length", b"0"),
                    ]
                    await send({"type": "http.response.start", "status": 416, "headers": headers})
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                    return
                if isinstance(parsed, tuple):
                    start, end = parsed
                    status_code = 206
                    extra_headers.append(
                        (
                            b"content-range",
                            f"bytes {start}-{end}/{self._file_size}".encode("latin-1"),
                        )
                    )

            remaining = max(0, end - start + 1) if self._file_size > 0 else 0
            headers = (
                [(k, v) for k, v in self.raw_headers if k.lower() != b"content-length"]
                + extra_headers
                + [(b"content-length", str(remaining).encode("latin-1"))]
            )
            await send({"type": "http.response.start", "status": status_code, "headers": headers})

            if method == "HEAD" or remaining == 0:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return

            if start > 0:
                await anyio.to_thread.run_sync(fh.seek, start)
            while remaining > 0:
                chunk = await anyio.to_thread.run_sync(fh.read, min(_FILE_CHUNK_SIZE, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                await send(
                    {
                        "type": "http.response.body",
                        "body": chunk,
                        "more_body": remaining > 0,
                    }
                )
            if remaining > 0:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            self._close()


def _open_local_file_response(
    path: Path,
    *,
    media_type: str = "application/octet-stream",
    headers: Mapping[str, str] | None = None,
    not_found_detail: str = "File not found.",
) -> Response:
    """Open ``path`` atomically without following symlinks and stream from its file descriptor."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=not_found_detail,
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=not_found_detail,
            )
        file_obj = os.fdopen(fd, "rb")
    except HTTPException:
        raise
    except OSError as exc:
        with suppress(OSError):
            os.close(fd)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=not_found_detail,
        ) from exc
    return _OpenedFileResponse(file_obj, st.st_size, media_type=media_type, headers=headers)


class LocalWorkspaceProvider:
    """Default local filesystem workspace under ``settings.projects_dir / <project_id>``."""

    def project_root(self, project_id: str, ctx: RequestContext) -> Path:
        del ctx
        try:
            safe_proj = validate_safe_id(project_id, "project id")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        base = get_settings().projects_dir.resolve()
        target = (base / safe_proj).resolve()
        if not target.is_relative_to(base):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid project path.",
            )
        return target

    def open_project(
        self, project_id: str, ctx: RequestContext, *, read_only: bool = False
    ) -> Project:
        root = self.project_root(project_id, ctx)
        return open_local_project(root, read_only=read_only)

    def delete_workspace(self, project_id: str, ctx: RequestContext) -> None:
        root = self.project_root(project_id, ctx)
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)

    def build_file_response(
        self, project_id: str, relative_path: str, ctx: RequestContext
    ) -> Response:
        root = self.project_root(project_id, ctx)
        project = self.open_project(project_id, ctx, read_only=True)
        if audio_polish.is_polish_original_rel_path(project, relative_path):
            backup = audio_polish.safe_original_backup_path(project)
            if backup is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="No original audio to compare: the mix is not polished.",
                )
            return _open_local_file_response(
                backup,
                media_type="audio/wav",
                headers={"Cache-Control": "no-cache"},
                not_found_detail="No original audio to compare: the mix is not polished.",
            )
        resolved = resolve_local_project_file(root, project, relative_path)
        guessed_type, _ = mimetypes.guess_type(str(resolved))
        return _open_local_file_response(
            resolved,
            media_type=guessed_type or "application/octet-stream",
            headers={"X-Content-Type-Options": "nosniff"},
            not_found_detail=f"File not found: {relative_path}",
        )


class LocalLockProvider:
    """In-process re-entrant per-(tenant, project) lock."""

    def __init__(self, *, wait_timeout_seconds: float = 10.0) -> None:
        if isinstance(wait_timeout_seconds, bool) or not math.isfinite(float(wait_timeout_seconds)):
            raise ValueError("wait_timeout_seconds must be a finite number.")
        self._locks: dict[tuple[str, str], threading.RLock] = {}
        self._guard = threading.Lock()
        self._wait_timeout_seconds = max(0.05, float(wait_timeout_seconds))

    def _get_lock(self, key: tuple[str, str]) -> threading.RLock:
        with self._guard:
            return self._locks.setdefault(key, threading.RLock())

    @contextmanager
    def acquire(self, project_id: str, ctx: RequestContext) -> Iterator[None]:
        lock = self._get_lock((ctx.tenant_id, project_id))
        if not lock.acquire(timeout=self._wait_timeout_seconds):
            raise ProjectLocked(
                "Another generation or render job is currently running on this project. "
                "Please wait for it to finish, or cancel it before performing this action."
            )
        try:
            yield
        finally:
            lock.release()

    def release_project(self, project_id: str, ctx: RequestContext) -> None:
        with self._guard:
            self._locks.pop((ctx.tenant_id, project_id), None)


class DefaultComfyProviderResolver:
    """Returns :class:`DemoComfyProvider` in Demo Mode, or ``None`` (project.yaml URL) in Live."""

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
        del project_id, project, workload, shot_ids, ctx, shot_class
        return DemoComfyProvider() if demo_mode else None


class ThreadJobRunner:
    """Runs offline final renders in a local daemon thread, propagating :class:`RequestContext`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel_events: dict[tuple[str, str], threading.Event] = {}
        self._active_workers: dict[tuple[str, str], threading.Thread] = {}

    def current_cancel_event(self, project_id: str, ctx: RequestContext) -> threading.Event | None:
        with self._lock:
            return self._cancel_events.get((ctx.tenant_id, project_id))

    def is_final_render_active(self, project_id: str, ctx: RequestContext) -> bool:
        key = (ctx.tenant_id, project_id)
        with self._lock:
            worker = self._active_workers.get(key)
            if worker is None:
                return False
            is_alive = getattr(worker, "is_alive", None)
            if callable(is_alive) and is_alive():
                return True
            self._active_workers.pop(key, None)
            return False

    def cancel_final_render(self, project_id: str, ctx: RequestContext) -> bool:
        with self._lock:
            ev = self._cancel_events.get((ctx.tenant_id, project_id))
            if ev is None:
                return False
            ev.set()
            return True

    def submit_final_render(
        self,
        project_id: str,
        job: FinalRenderJob,
        target: Callable[[], None],
        ctx: RequestContext,
    ) -> None:
        del job
        key = (ctx.tenant_id, project_id)
        cancel_event = threading.Event()
        copied_ctx = contextvars.copy_context()

        def _run() -> None:
            try:
                with use_request_context(ctx):
                    target()
            finally:
                with self._lock:
                    if self._cancel_events.get(key) is cancel_event:
                        self._cancel_events.pop(key, None)
                    if self._active_workers.get(key) is worker:
                        self._active_workers.pop(key, None)

        worker = threading.Thread(
            target=copied_ctx.run,
            args=(_run,),
            daemon=True,
            name=f"songfilm-final-render-{project_id}",
        )
        with self._lock:
            self._cancel_events[key] = cancel_event
            self._active_workers[key] = worker
        try:
            worker.start()
        except Exception:
            with self._lock:
                if self._cancel_events.get(key) is cancel_event:
                    self._cancel_events.pop(key, None)
                if self._active_workers.get(key) is worker:
                    self._active_workers.pop(key, None)
            raise


class NoOpEventPublisher:
    """Default no-op live event publisher."""

    def publish_run_event(
        self, project_id: str, event: dict[str, Any], ctx: RequestContext
    ) -> None:
        del project_id, event, ctx

    def publish_project_event(
        self,
        project_id: str,
        event_type: str,
        payload: Mapping[str, Any],
        ctx: RequestContext,
    ) -> None:
        del project_id, event_type, payload, ctx


class NoOpExecutionHook:
    """Default no-op policy, quota, and stage-transition hook."""

    def check_policy(self, action: str, payload: Mapping[str, Any], ctx: RequestContext) -> None:
        del action, payload, ctx

    def operation_scope(self, op: OperationContext) -> AbstractContextManager[None]:
        del op
        return nullcontext()

    def on_stage_transition(
        self, project_id: str, old_stage: str, new_stage: str, ctx: RequestContext
    ) -> None:
        del project_id, old_stage, new_stage, ctx


@dataclass
class SongFilmExtensions:
    """Pluggable service boundaries for wrapping SongFilm in a hosted or enterprise product."""

    auth_provider: AuthProvider = field(default_factory=AnonymousAuthProvider)
    metadata_store: MetadataStore = field(default_factory=SQLiteMetadataStore)
    workspace_provider: WorkspaceProvider = field(default_factory=LocalWorkspaceProvider)
    lock_provider: LockProvider = field(default_factory=LocalLockProvider)
    comfy_provider_resolver: ComfyProviderResolver = field(
        default_factory=DefaultComfyProviderResolver
    )
    llm_provider_resolver: LLMProviderResolver | None = None
    project_scoper: ProjectScoper | None = None
    job_runner: JobRunner = field(default_factory=ThreadJobRunner)
    event_publisher: EventPublisher = field(default_factory=NoOpEventPublisher)
    execution_hook: ExecutionHook = field(default_factory=NoOpExecutionHook)
    pipeline_stage_hook: PipelineStageHook | None = None
    # Called as ``factory(project_id)``, or ``factory(project_id, analysis=...)`` if accepted.
    prompt_overlay_hook_factory: Callable[..., Any] | None = None
    # Called as ``factory(project_id)`` for Studio ``update_prompts`` typed-axis diff telemetry;
    # pipeline stages (plan/stills/videos/repair_still) inject ``prompt_event_sink`` via
    # ``pipeline_stage_hook`` / ``resolve_stage_kwargs``.
    prompt_event_sink_factory: Callable[..., Any] | None = None
    profile_filter_resolver: ProfileFilterResolver | None = None
    background_removal_resolver: BackgroundRemovalResolver | None = None
    # Optional extra UI control bullet lines appended to the Co-Director's
    # ``REAL STUDIO CONTROLS`` prompt section by hosted/enterprise frontends that
    # expose controls beyond the open-source Studio UI.
    co_director_extra_controls: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        raw = self.co_director_extra_controls
        if raw is None or isinstance(raw, (bytes, bytearray, memoryview, Mapping)):
            self.co_director_extra_controls = ()
        elif isinstance(raw, str):
            self.co_director_extra_controls = (raw,)
        elif isinstance(raw, tuple):
            return
        elif isinstance(raw, Iterable):
            # Materialize one-shot iterators/generators with a hard cap so repeated
            # Co-Director turns never lose host controls and infinite iterables never hang.
            self.co_director_extra_controls = tuple(itertools.islice(raw, 128))
        else:
            self.co_director_extra_controls = ()


_PROTECTED_STAGE_KWARGS: frozenset[str] = frozenset({"project", "self", "cls"})


def resolve_stage_kwargs(
    stage: PipelineStage,
    project: Project,
    op: OperationContext,
    base_kwargs: Mapping[str, Any],
    *,
    target: Callable[..., Any] | None = None,
    positional_count: int = 1,
) -> dict[str, Any]:
    """Merge optional :class:`PipelineStageHook` kwargs onto ``base_kwargs`` safely.

    Positional bindings (the first ``positional_count`` parameters of ``target``, plus
    ``project``/``self``/``cls``) and private keys (starting with ``_``) are never overridden.
    When ``target`` is provided and does not accept ``**kwargs``, keys absent from its
    signature are skipped so hooks stay resilient across ``mvdirector`` versions.
    """
    merged = dict(base_kwargs)
    hook = get_extensions().pipeline_stage_hook
    if hook is None:
        return merged
    extra = hook.prepare_stage_kwargs(stage, project, op, MappingProxyType(dict(merged)))
    if not extra or not isinstance(extra, Mapping):
        return merged

    positional_bound: set[str] = set(_PROTECTED_STAGE_KWARGS)
    accepted_names: set[str] | None = None
    if target is not None:
        try:
            sig = inspect.signature(target)
        except (TypeError, ValueError):
            sig = None
        if sig is not None:
            params = list(sig.parameters.values())
            for param in params[: max(0, positional_count)]:
                if param.kind in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                ):
                    positional_bound.add(param.name)
            has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
            if not has_var_kw:
                accepted_names = {
                    param.name
                    for param in params
                    if param.kind
                    in (
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        inspect.Parameter.KEYWORD_ONLY,
                    )
                    and param.name not in positional_bound
                }

    for key, value in extra.items():
        if not isinstance(key, str) or not key.isidentifier() or key.startswith("_"):
            continue
        if key in positional_bound:
            continue
        if accepted_names is not None and key not in accepted_names:
            logger.debug(
                "Skipping unsupported stage kwarg %r for stage %r (not accepted by %r).",
                key,
                stage,
                getattr(target, "__name__", target),
            )
            continue
        merged[key] = value
    return merged


_extensions: SongFilmExtensions | None = None


def get_extensions() -> SongFilmExtensions:
    """Return the active :class:`SongFilmExtensions` bundle (lazily initialized with defaults)."""
    global _extensions
    if _extensions is None:
        _extensions = SongFilmExtensions()
    return _extensions


def set_extensions(extensions: SongFilmExtensions | None) -> None:
    """Replace or reset (``None``) the active :class:`SongFilmExtensions` bundle."""
    global _extensions
    _extensions = extensions
