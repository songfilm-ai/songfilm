# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Core studio orchestration service wrapping mvdirector.api."""

from __future__ import annotations

import contextvars
import functools
import hashlib
import importlib.util
import inspect
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import uuid
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext, suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib import metadata as importlib_metadata
from importlib import resources
from importlib import util as importlib_util
from pathlib import Path
from typing import Any, Generic, Literal, ParamSpec, TypeVar, cast, get_args

import httpx
import mvdirector.errors as _mvd_errors
import soundfile as sf
import yaml
from fastapi import HTTPException, Response, UploadFile, status
from mvdirector import api as mvd_api
from mvdirector import media as mvd_media
from mvdirector import mix_assemble
from mvdirector import report as mvd_report
from mvdirector import setup as mvd_setup
from mvdirector import tuning as mvd_tuning
from mvdirector.audio import analysis as mvd_audio_analysis
from mvdirector.audio import lyrics as mvd_audio_lyrics
from mvdirector.audio import prepare as mvd_prepare
from mvdirector.audio import stem_pack as mvd_stem_pack
from mvdirector.audio import stems as mvd_stems
from mvdirector.audio import tracklist as mvd_tracklist
from mvdirector.audio.tracklist import (
    SUPPORTED_TRACKLIST_SUFFIXES,
    format_youtube_chapters,
    load_tracklist,
)
from mvdirector.comfy.client import ComfyClient, ComfyProgress
from mvdirector.comfy.provider import (
    ComfyEndpointProvider,
    ProfileAwareComfyProvider,
    StaticComfyProvider,
)
from mvdirector.comfy.workflow import WorkflowBindings, WorkflowTemplate
from mvdirector.config import (
    CONFIG_FILENAME,
    DEFAULT_LLM_PROVIDER,
    ComfyConfig,
    ImageQCConfig,
    LLMConfig,
    MixConfig,
    ProjectConfig,
    VideoQCConfig,
    merged_project_environ,
)
from mvdirector.errors import ConfigError, DependencyMissing, MVDError
from mvdirector.generation import plates as mvd_plates
from mvdirector.generation import reference as mvd_reference
from mvdirector.generation.runner import RunBudget, RunEvent, load_templates
from mvdirector.llm import audio_block as mvd_audio_block
from mvdirector.llm import factory as mvd_llm_factory
from mvdirector.llm.http import redact_url
from mvdirector.models import (
    Analysis,
    AssetKind,
    AssetState,
    AssetStatus,
    Character,
    ContinuityMode,
    Framing,
    Manifest,
    ProjectMode,
    RetryStrategy,
    Review,
    ReviewDecision,
    SectionBeat,
    Shot,
    ShotType,
    SongInterpretation,
    VideoStyle,
    WorldFact,
    normalize_exclusions,
    update_shot_spec,
    validate_safe_id,
)
from mvdirector.planning import prompts as mvd_prompts
from mvdirector.planning.resolver import (
    effective_shot_motion_action,
    effective_shot_still_scene,
)
from mvdirector.project import Project
from mvdirector.qc import factory as qc_factory
from mvdirector.review.policy import is_ready as mvd_shot_is_ready
from mvdirector.review.policy import uses_stills_only
from mvdirector.store import LocalStateStore, atomic_write
from PIL import Image
from pydantic import ValidationError

from songfilm_api import audio_polish, band_photo, ffmpeg_check, shorts, studio_settings, style_refs
from songfilm_api import compat_legacy as _compat_legacy
from songfilm_api.audio_intel import AudioIntelResult, analyze_audio_with_llm
from songfilm_api.config import get_settings, redact_data_paths, validate_live_workflows
from songfilm_api.core.providers import (
    LLMProvider,
    ProviderMetadata,
    TranscriptionProvider,
)
from songfilm_api.core.registry import get_provider_registry
from songfilm_api.demo import (
    DEMO_WORKFLOWS_MAP,
    DemoStemSeparator,
    DemoTranscriber,
    _DemoComfyServer,
    enrich_demo_manifest,
    ensure_demo_workflows,
    synthesize_demo_inputs,
    synthesize_demo_mix_inputs,
)
from songfilm_api.extensions import (
    DEFAULT_REQUEST_CONTEXT,
    OperationContext,
    RequestContext,
    WorkloadKind,
    current_request_context,
    get_extensions,
    open_local_project,
    resolve_local_project_file,
    resolve_stage_kwargs,
    safe_load_yaml,
    use_request_context,
    validate_servable_relative_path,
)
from songfilm_api.schemas import (
    MAX_DIRECTOR_GUIDANCE_CHARS,
    MAX_ROSTER_MEMBERS,
    AssetCoverageLintOut,
    AsyncJobAcceptedOut,
    AsyncJobOperation,
    AudioListenMode,
    AudioPolishResultOut,
    AutoOptimizeRequest,
    AutoOptimizeResultOut,
    AutopilotCheckpoint,
    AutopilotJob,
    BandMemberCommit,
    BroadcastAudioReportOut,
    CalibrateQcOut,
    CharacterEntryUpdate,
    CleanupPlanOut,
    ComfyProbeOut,
    ComfyWiringIssueOut,
    ComfyWiringReportOut,
    ComposedShotPrompts,
    CoverageFindingOut,
    CropBoxSchema,
    DetectBandMembersResponse,
    DetectedBandMemberOut,
    EnvironmentReportOut,
    ExtraStatusOut,
    FinalRenderJob,
    FinalRenderResolution,
    GenerateDraftGridRequest,
    GenerateShortsRequest,
    InputsStatus,
    InterruptComfyResponse,
    LiveProgressOut,
    MixConfigUpdate,
    OllamaProbeOut,
    OptionalLlmConfig,
    PipelineSettings,
    PlannedShortOut,
    PlanPhase,
    PlanShortsRequest,
    PrepareResultOut,
    PreplanTurnaroundOut,
    ProjectDetail,
    ProjectProfilesOut,
    ProjectRoutingConfigOut,
    ProjectSummary,
    PromptClampOut,
    ProviderActionRequest,
    ProviderActionResponse,
    ProviderMetadataOut,
    PullOllamaModelRequest,
    PullOllamaModelResponse,
    QcReportOut,
    ResumeAutopilotRequest,
    SectionMarkerItem,
    ShortClipOut,
    ShortSegmentOut,
    ShortsPlanOut,
    ShortsProfileInfoOut,
    ShortsStateOut,
    StemPackItem,
    StudioSettingsOut,
    TestLlmRequest,
    TestLlmResponse,
    TuneAdjustmentOut,
    TuneResultOut,
    TurnaroundQCOut,
    UpdatePipelineSettingsRequest,
    UpdateProjectRoutingRequest,
    UpdatePromptsRequest,
    UpdateStudioSettingsRequest,
    VideoEngineMismatchOut,
    VisualBibleUpdate,
    WorkflowCapabilitiesOut,
    WorkflowProfileInfoOut,
    sanitize_single_line_text,
    validate_recolor_hex,
)

_fcntl: Any
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    _fcntl = None


class _FallbackComfyCancelledError(MVDError):
    pass


ComfyCancelledError: type[MVDError] = getattr(
    _mvd_errors, "ComfyCancelledError", _FallbackComfyCancelledError
)

FINAL_RENDER_DIMENSIONS: dict[FinalRenderResolution, tuple[int, int]] = {
    "720p": (1280, 720),
    "1080p": (1920, 1080),
}
logger = logging.getLogger(__name__)
_LOG_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]+")


def _sanitize_log_value(value: object) -> str:
    """Remove CR/LF and control characters from values written to logs."""
    cleaned = str(value).replace("\r", "").replace("\n", "")
    return _LOG_CONTROL_CHARS_RE.sub("", cleaned)


MAX_LYRICS_BYTES = 50 * 1024  # 50 KB
MAX_TRACKLIST_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_DRIVING_VIDEO_BYTES = 100 * 1024 * 1024  # 100 MiB
MIN_DRIVING_VIDEO_SECONDS = 0.2
MAX_DRIVING_VIDEO_SECONDS = 30.0
_DRIVING_VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".webm", ".mkv"})
_MAX_TURNAROUND_QC_BYTES = 256 * 1024  # 256 KiB
_MAX_TURNAROUND_QC_ISSUES = 20
_MAX_TURNAROUND_QC_ISSUE_CHARS = 300
DEFAULT_VOCALS_REL = "inputs/vocals.wav"
DEFAULT_LYRICS_REL = "inputs/lyrics.txt"
# SongFilm targets single-endpoint ComfyUI servers; parallel multi-pod concurrency is disabled.
ENFORCED_COMFY_MAX_CONCURRENCY = 1
# Shorter than mvdirector's default clip length so each Studio review iteration renders faster.
STUDIO_MAX_CLIP_SECONDS = 4.0
# Live mode polls ComfyUI at mvdirector's own default cadence; Demo mode never waits.
LIVE_POLL_INTERVAL_SECONDS: float = ComfyConfig.model_fields["poll_interval"].default

_DEMO_QC_ACTIVE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_DEMO_QC_ACTIVE", default=False
)
_QC_PATCH_LOCK = threading.Lock()
_QC_PATCH_INSTALLED = False


def _utc_now_ms() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


_P = ParamSpec("_P")
_R = TypeVar("_R")


def serialized(fn: Callable[_P, _R]) -> Callable[_P, _R]:
    """Serialize mutating operations on a single project (first arg: ``project_id``).

    Delegates mutual exclusion to ``get_extensions().lock_provider`` so local deployments use a
    re-entrant per-project lock and multi-worker deployments can plug in a distributed lease.
    Read-only requests are never locked.
    """

    @functools.wraps(fn)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        project_id = str(args[0] if args else kwargs["project_id"])
        ctx = current_request_context()
        with get_extensions().lock_provider.acquire(project_id, ctx):
            return fn(*args, **kwargs)

    return wrapper


_LIVE_PROGRESS_LOCK = threading.Lock()
_LIVE_PROGRESS: dict[str, dict[str, Any]] = {}
_LIVE_PROGRESS_STACKS: dict[str, list[dict[str, Any]]] = {}
_CURRENT_LIVE_PROGRESS_ENTRIES: contextvars.ContextVar[tuple[dict[str, Any], ...]] = (
    contextvars.ContextVar("_CURRENT_LIVE_PROGRESS_ENTRIES", default=())
)


def _current_live_progress_entry_for_project(project_id: str) -> dict[str, Any] | None:
    """Return the newest non-closed context-bound progress entry for ``project_id``."""
    for item in reversed(_CURRENT_LIVE_PROGRESS_ENTRIES.get()):
        if item.get("_project_id") == project_id and not item.get("_closed"):
            return item
    return None


# Striped per-project locks that serialize host ``on_live_progress`` delivery. Always taken
# BEFORE (never inside) ``_LIVE_PROGRESS_LOCK`` so a slow hook never blocks progress updates,
# while snapshots still reach the hook in order and none lands after the clearing ``None``.
_LIVE_PROGRESS_EMIT_LOCKS: tuple[threading.RLock, ...] = tuple(threading.RLock() for _ in range(64))


def _live_progress_emit_lock(project_id: str) -> threading.RLock:
    digest = hashlib.blake2b(project_id.encode("utf-8"), digest_size=2).digest()
    return _LIVE_PROGRESS_EMIT_LOCKS[int.from_bytes(digest, "big") % len(_LIVE_PROGRESS_EMIT_LOCKS)]


def _emit_current_live_progress(project_id: str, entry: dict[str, Any]) -> None:
    """Emit the latest state of ``entry`` if it is still the project's live progress entry.

    Re-snapshotting under the emit lock (instead of emitting a copy taken earlier) keeps
    concurrent emitters from publishing out-of-order snapshots, and the identity check drops
    emits racing with ``_track_live_progress`` teardown so a stale ``active`` snapshot can't
    overwrite the cleared remote entry.
    """
    with _live_progress_emit_lock(project_id):
        with _LIVE_PROGRESS_LOCK:
            if _LIVE_PROGRESS.get(project_id) is not entry:
                return
            snapshot = dict(entry)
        _emit_live_progress_hook(project_id, snapshot)


_ACTIVE_RUN_LOCK = threading.Lock()
_CURRENT_RUN_CANCEL: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "_CURRENT_RUN_CANCEL", default=None
)
_CURRENT_RUN_CANCEL_KEY: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "_CURRENT_RUN_CANCEL_KEY", default=None
)


@dataclass
class _ActiveRunHandle:
    cancel_events: dict[int, threading.Event] = field(default_factory=dict)
    clients: dict[int, Any] = field(default_factory=dict)
    client_refs: dict[int, int] = field(default_factory=dict)


_ACTIVE_RUN_CANCELS: dict[tuple[str, str], _ActiveRunHandle] = {}
_ACTIVE_CLIENT_CALLBACK_LOCK = threading.Lock()
_ACTIVE_CLIENT_CALLBACK_REFS: dict[int, int] = {}
_FINAL_RENDER_LOCK = threading.Lock()
_OSS_BACKGROUND_LOCK = threading.Lock()
_OSS_ACTIVE_BACKGROUND_JOBS: dict[str, str] = {}
_OSS_ACTIVE_BACKGROUND_OPS: dict[str, AsyncJobOperation] = {}
_STAGED_PORTRAITS_THREAD_LOCKS_GUARD = threading.Lock()
_STAGED_PORTRAITS_THREAD_LOCKS: OrderedDict[Path, threading.Lock] = OrderedDict()
_MAX_STAGED_PORTRAIT_LOCK_ENTRIES = 512


def _active_run_key(project_id: str, ctx: RequestContext | None = None) -> tuple[str, str]:
    resolved = ctx if ctx is not None else current_request_context()
    return (resolved.tenant_id, project_id)


@contextmanager
def _register_active_run_cancel(
    project_id: str,
    cancel_event: threading.Event | None = None,
) -> Iterator[threading.Event]:
    """Register a cooperative cancellation event for ``project_id`` while an active run executes."""
    run_key = _active_run_key(project_id)
    inherited = _CURRENT_RUN_CANCEL.get() if _CURRENT_RUN_CANCEL_KEY.get() == run_key else None
    ev = cancel_event if cancel_event is not None else (inherited or threading.Event())
    ev_key = id(ev)
    added = False
    with _ACTIVE_RUN_LOCK:
        handle = _ACTIVE_RUN_CANCELS.setdefault(run_key, _ActiveRunHandle())
        if ev_key not in handle.cancel_events:
            handle.cancel_events[ev_key] = ev
            added = True
    token = _CURRENT_RUN_CANCEL.set(ev)
    key_token = _CURRENT_RUN_CANCEL_KEY.set(run_key)
    try:
        yield ev
    finally:
        _CURRENT_RUN_CANCEL_KEY.reset(key_token)
        _CURRENT_RUN_CANCEL.reset(token)
        if added:
            with _ACTIVE_RUN_LOCK:
                existing = _ACTIVE_RUN_CANCELS.get(run_key)
                if existing is not None:
                    existing.cancel_events.pop(ev_key, None)
                    if not existing.cancel_events and not existing.clients:
                        _ACTIVE_RUN_CANCELS.pop(run_key, None)


_RENDER_CLAIMS_LOCK = threading.Lock()
# Shots reserved by in-flight lock-free renders, per (tenant, project). ``None`` reserves the
# whole project; an empty set reserves nothing but still marks the project as rendering.
_RENDER_CLAIMS: dict[tuple[str, str], dict[int, frozenset[str] | None]] = {}
_CURRENT_RENDER_CLAIM_KEYS: contextvars.ContextVar[frozenset[tuple[str, str]]] = (
    contextvars.ContextVar("_CURRENT_RENDER_CLAIM_KEYS", default=frozenset())
)
_RENDER_CONFLICT_DETAIL = (
    "Another generation or render job is already working on these shots. "
    "Please wait for it to finish, or cancel it first."
)


def _claims_overlap(a: frozenset[str] | None, b: frozenset[str] | None) -> bool:
    if (a is not None and not a) or (b is not None and not b):
        return False
    if a is None or b is None:
        return True
    return not a.isdisjoint(b)


def _raise_if_render_conflict(
    run_key: tuple[str, str],
    targets: frozenset[str] | None,
    *,
    any_claim: bool = False,
) -> None:
    """Raise 409 when ``targets`` overlap a claim held by another context (caller holds lock)."""
    if run_key in _CURRENT_RENDER_CLAIM_KEYS.get():
        return
    for held in _RENDER_CLAIMS.get(run_key, {}).values():
        if any_claim or _claims_overlap(held, targets):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=_RENDER_CONFLICT_DETAIL
            )


def _ensure_no_render_conflict(project_id: str, shot_ids: Sequence[str] | None) -> None:
    """Fail fast (before any manifest edit) when a render already owns these shots."""
    targets = None if shot_ids is None else frozenset(shot_ids)
    with _RENDER_CLAIMS_LOCK:
        _raise_if_render_conflict(_active_run_key(project_id), targets)


@contextmanager
def _claim_render_targets(
    project_id: str,
    shot_ids: Sequence[str] | None,
    *,
    exclusive: bool = False,
) -> Iterator[None]:
    """Reserve shots for a lock-free render so overlapping renders and deletes get a 409.

    Renders no longer hold the project lock across GPU work, so this registry is what keeps
    two renders from writing the same shot and keeps asset deletion away from files a render
    has produced but not yet recorded. ``shot_ids=None`` reserves the whole project and
    ``exclusive=True`` additionally refuses to start while any claim is held. Nested calls in
    the same context reuse the outer claim.
    """
    run_key = _active_run_key(project_id)
    held_keys = _CURRENT_RENDER_CLAIM_KEYS.get()
    if run_key in held_keys:
        yield
        return
    targets = None if shot_ids is None else frozenset(shot_ids)
    token = object()
    with _RENDER_CLAIMS_LOCK:
        _raise_if_render_conflict(run_key, targets, any_claim=exclusive)
        _RENDER_CLAIMS.setdefault(run_key, {})[id(token)] = targets
    ctx_token = _CURRENT_RENDER_CLAIM_KEYS.set(held_keys | {run_key})
    try:
        yield
    finally:
        _CURRENT_RENDER_CLAIM_KEYS.reset(ctx_token)
        with _RENDER_CLAIMS_LOCK:
            claims = _RENDER_CLAIMS.get(run_key)
            if claims is not None:
                claims.pop(id(token), None)
                if not claims:
                    _RENDER_CLAIMS.pop(run_key, None)


@contextmanager
def _track_leased_comfy_client(
    project_id: str,
    client: Any,
    *,
    ctx: RequestContext | None = None,
) -> Iterator[Any]:
    """Track an active leased ComfyUI client handle for ``project_id`` during its lease."""
    run_key = _active_run_key(project_id, ctx)
    client_key = id(client)
    with _ACTIVE_RUN_LOCK:
        handle = _ACTIVE_RUN_CANCELS.setdefault(run_key, _ActiveRunHandle())
        handle.clients[client_key] = client
        handle.client_refs[client_key] = handle.client_refs.get(client_key, 0) + 1
    try:
        yield client
    finally:
        with _ACTIVE_RUN_LOCK:
            existing = _ACTIVE_RUN_CANCELS.get(run_key)
            if existing is not None:
                rem_refs = existing.client_refs.get(client_key, 1) - 1
                if rem_refs <= 0:
                    existing.client_refs.pop(client_key, None)
                    existing.clients.pop(client_key, None)
                else:
                    existing.client_refs[client_key] = rem_refs
                if not existing.cancel_events and not existing.clients:
                    _ACTIVE_RUN_CANCELS.pop(run_key, None)


def _set_project_active_cancel_events(project_id: str) -> None:
    """Signal all active cooperative cancellation tokens registered for ``project_id``."""
    run_key = _active_run_key(project_id)
    with _ACTIVE_RUN_LOCK:
        handle = _ACTIVE_RUN_CANCELS.get(run_key)
        events = list(handle.cancel_events.values()) if handle is not None else []
    for ev in events:
        ev.set()


_REAL_MVD_SUPPORTS_LOCK_FREE: bool = (
    "hold_project_lock" in inspect.signature(mvd_api.generate).parameters
)


def _mvd_supports_lock_free(target: Callable[..., Any]) -> bool:
    """Return True only when ``target`` explicitly accepts ``hold_project_lock``."""
    try:
        sig = inspect.signature(target)
    except (TypeError, ValueError):
        return False
    if "hold_project_lock" in sig.parameters:
        return True
    if any(param.kind is inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()):
        return _REAL_MVD_SUPPORTS_LOCK_FREE
    return False


def _mvd_target_accepts(target: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(target)
    except (TypeError, ValueError):
        return False
    return any(
        param.kind is inspect.Parameter.VAR_KEYWORD or param.name == name
        for param in sig.parameters.values()
    )


def _mvd_run_guardrail_kwargs(
    target: Callable[..., Any],
    project: Project,
    *,
    cancel_event: threading.Event | None = None,
    lock_free: bool = False,
) -> dict[str, Any]:
    """Build supported ``cancel_event``, ``max_gpu_seconds``, and lock-free kwargs."""
    extra: dict[str, Any] = {}
    effective_cancel = cancel_event if cancel_event is not None else _CURRENT_RUN_CANCEL.get()
    if effective_cancel is not None and _mvd_target_accepts(target, "cancel_event"):
        extra["cancel_event"] = effective_cancel
    max_gpu = getattr(project.config.retry, "max_gpu_seconds_per_run", None)
    if (
        isinstance(max_gpu, (int, float))
        and not isinstance(max_gpu, bool)
        and math.isfinite(float(max_gpu))
        and float(max_gpu) > 0.0
        and _mvd_target_accepts(target, "max_gpu_seconds")
    ):
        extra["max_gpu_seconds"] = float(max_gpu)
    if lock_free and _mvd_supports_lock_free(target):
        extra["hold_project_lock"] = False
    return extra


def _format_progress_message(state: dict[str, Any]) -> str | None:
    comfy_state = state.get("comfy_state")
    step = state.get("step")
    total_steps = state.get("total_steps")
    pct = state.get("percent")
    node = state.get("node")
    queue_pos = state.get("queue_position")
    elapsed = float(state.get("elapsed_seconds") or 0.0)

    if comfy_state == "queued":
        if isinstance(queue_pos, int) and queue_pos > 0:
            return f"Queued #{queue_pos} in ComfyUI · {int(elapsed)}s"
        return f"Queued in ComfyUI · {int(elapsed)}s"
    if comfy_state == "downloading":
        return "Downloading generated output from ComfyUI..."
    if comfy_state == "done":
        return "Completed ComfyUI generation"
    if isinstance(step, int) and isinstance(total_steps, int) and total_steps > 0:
        pct_str = (
            f"{int(round(pct))}%"
            if (
                isinstance(pct, (int, float))
                and not isinstance(pct, bool)
                and math.isfinite(float(pct))
            )
            else ""
        )
        node_str = f" · Node {node}" if node else ""
        return f"Step {step}/{total_steps} ({pct_str}){node_str}"
    if comfy_state == "running":
        node_str = f" (Node {node})" if node else ""
        return f"Running on GPU{node_str} · {int(elapsed)}s"
    return state.get("label")


def _select_live_progress_entry_locked(
    project_id: str,
    shot_id: str | None,
    *,
    allow_top_fallback_when_owned: bool = False,
    require_run_events: bool = False,
    require_run_events_for_project_wide: bool = False,
) -> dict[str, Any] | None:
    """Resolve the active progress entry owning ``shot_id`` (caller holds ``_LIVE_PROGRESS_LOCK``).

    When multiple single-shot or disjoint-batch runs overlap in ``_LIVE_PROGRESS_STACKS``, route
    updates strictly to the stack entry whose ``_owner_shot_ids`` contains ``shot_id``, or to a
    project-wide (``_owner_shot_ids is None``) entry. ``require_run_events`` restricts all lookups
    to event-counted operations (used by ``RunEvent`` updates), while
    ``require_run_events_for_project_wide`` allows exact ``_owner_shot_ids`` matches on
    ComfyUI-counted shot operations (e.g. shot-scoped ``draft_grid``) without falling back into
    unrelated project-wide stages (``references``, ``plates``, ``props``).
    """
    filter_project_wide = require_run_events or require_run_events_for_project_wide
    stack = _LIVE_PROGRESS_STACKS.get(project_id)
    if stack:
        if isinstance(shot_id, str) and shot_id:
            for item in reversed(stack):
                if require_run_events and not item.get("_accepts_run_events", True):
                    continue
                owners = item.get("_owner_shot_ids")
                if isinstance(owners, frozenset) and shot_id in owners:
                    return item
        for item in reversed(stack):
            if filter_project_wide and not item.get("_accepts_run_events", True):
                continue
            if item.get("_owner_shot_ids") is None:
                return item
        if allow_top_fallback_when_owned:
            top = _LIVE_PROGRESS.get(project_id)
            if top is not None and (
                not filter_project_wide or top.get("_accepts_run_events", True)
            ):
                return top
        return None
    top = _LIVE_PROGRESS.get(project_id)
    if top is not None and filter_project_wide and not top.get("_accepts_run_events", True):
        return None
    return top


def _update_comfy_progress(
    project_id: str,
    progress: ComfyProgress,
    *,
    shot_id: str | None = None,
    target_entry: dict[str, Any] | None = None,
) -> None:
    emit_entry: dict[str, Any] | None = None
    now = time.monotonic()
    with _LIVE_PROGRESS_LOCK:
        stack = _LIVE_PROGRESS_STACKS.get(project_id)
        entry: dict[str, Any] | None
        if target_entry is not None:
            is_live = not target_entry.get("_closed") and (
                any(item is target_entry for item in stack)
                if stack
                else _LIVE_PROGRESS.get(project_id) is target_entry
            )
            if not is_live:
                return
            entry = target_entry
        elif stack:
            has_shot_id = isinstance(shot_id, str) and bool(shot_id)
            entry = _select_live_progress_entry_locked(
                project_id,
                shot_id,
                allow_top_fallback_when_owned=not has_shot_id,
                require_run_events_for_project_wide=has_shot_id,
            )
            if entry is None:
                return
        else:
            entry = _LIVE_PROGRESS.get(project_id)
            if entry is None:
                entry = {
                    "active": True,
                    "operation": "comfy",
                    "label": "Generating with ComfyUI",
                    "shot_id": shot_id,
                    "attempt": None,
                    "completed_items": 0,
                    "total_items": 1,
                    "started_at": now,
                }
                _LIVE_PROGRESS[project_id] = entry
        top_entry = _LIVE_PROGRESS.get(project_id)
        prev_state = entry.get("comfy_state")
        prev_done = int(entry.get("completed_items") or 0)
        # Batches without per-shot run events (reference sheets, set plates) advance one item
        # each time a ComfyUI job finishes; shot runs count via _update_live_progress_from_event.
        if (
            progress.state == "done"
            and entry.get("comfy_state") != "done"
            and not entry.get("job_counted")
        ):
            total = int(entry.get("total_items") or 0)
            done = prev_done + 1
            entry["completed_items"] = min(done, total) if total > 0 else done
        entry["comfy_state"] = progress.state
        if progress.step is not None:
            entry["step"] = progress.step
        if progress.total_steps is not None:
            entry["total_steps"] = progress.total_steps
        if (
            progress.percent is not None
            and isinstance(progress.percent, (int, float))
            and not isinstance(progress.percent, bool)
            and math.isfinite(float(progress.percent))
        ):
            entry["percent"] = float(progress.percent)
        elif progress.state == "queued":
            entry["percent"] = 0.0
        if progress.node is not None:
            entry["node"] = progress.node
        entry["queue_position"] = progress.queue_position
        if (
            progress.elapsed_seconds is not None
            and isinstance(progress.elapsed_seconds, (int, float))
            and not isinstance(progress.elapsed_seconds, bool)
            and math.isfinite(float(progress.elapsed_seconds))
        ):
            entry["elapsed_seconds"] = max(0.0, float(progress.elapsed_seconds))
        last_emit = float(entry.get("_last_hook_emit") or 0.0)
        state_changed = (
            entry.get("comfy_state") != prev_state
            or int(entry.get("completed_items") or 0) != prev_done
        )
        if state_changed or (now - last_emit) >= 2.0:
            entry["_last_hook_emit"] = now
            if entry is top_entry:
                emit_entry = entry
    if emit_entry is not None:
        _emit_current_live_progress(project_id, emit_entry)


def _update_live_progress_from_event(project_id: str, event: dict[str, Any]) -> None:
    emit_entry: dict[str, Any] | None = None
    with _LIVE_PROGRESS_LOCK:
        kind = str(event.get("kind") or "")
        shot_id = event.get("shot_id")
        clean_shot_id = shot_id if isinstance(shot_id, str) and shot_id else None
        if clean_shot_id is None and kind in (
            "warning",
            "qc_summary",
            "phase_started",
            "run_finished",
        ):
            return
        entry: dict[str, Any] | None = None
        ctx_entry = _current_live_progress_entry_for_project(project_id)
        if ctx_entry is not None and ctx_entry.get("_accepts_run_events", True):
            stack = _LIVE_PROGRESS_STACKS.get(project_id)
            ctx_live = (
                any(item is ctx_entry for item in stack)
                if stack
                else _LIVE_PROGRESS.get(project_id) is ctx_entry
            )
            if ctx_live:
                owners = ctx_entry.get("_owner_shot_ids")
                if owners is None or (
                    isinstance(owners, frozenset)
                    and clean_shot_id is not None
                    and clean_shot_id in owners
                ):
                    entry = ctx_entry
        if entry is None:
            entry = _select_live_progress_entry_locked(
                project_id, clean_shot_id, require_run_events=True
            )
        if entry is None:
            return
        top_entry = _LIVE_PROGRESS.get(project_id)
        # Once an operation emits run events, shot-based tracking owns completed_items so
        # ComfyUI job-done callbacks on QC retries never inflate or regress the counter.
        entry["job_counted"] = True
        shot_changed = clean_shot_id is not None and entry.get("shot_id") != clean_shot_id
        attempt = event.get("attempt")
        # Terminal events (``asset_passed`` / ``asset_exhausted``) report the take that was KEPT,
        # which can be an earlier attempt than the one that just ran. They must not look like a
        # new take starting, or a finished shot would drop back to 0% "running".
        attempt_changed = (
            kind not in _FINISHED_EVENT_KINDS
            and isinstance(attempt, int)
            and not isinstance(attempt, bool)
            and attempt > 0
            and entry.get("attempt") != attempt
        )
        if shot_changed:
            entry["shot_id"] = clean_shot_id
        if attempt_changed:
            entry["attempt"] = attempt
        if shot_changed or attempt_changed:
            entry["step"] = None
            entry["total_steps"] = None
            entry["percent"] = 0.0
            entry["node"] = None
            entry["queue_position"] = None
            if entry.get("comfy_state") == "done":
                entry["comfy_state"] = "running"
        if kind == "asset_restarted":
            entry["comfy_state"] = "restarting"
            entry["percent"] = 0.0
            entry["_last_hook_emit"] = time.monotonic()
            if entry is top_entry:
                emit_entry = entry
        else:
            if entry.get("comfy_state") == "restarting":
                entry["comfy_state"] = "running"
            # mvdirector's RunEvent kinds: a shot's asset is finished when it passes QC or runs out
            # of attempts (``asset_passed`` / ``asset_exhausted``). The short names are kept for
            # other runners. Each shot counts once, so a later retry can't double-count it.
            if kind in _FINISHED_EVENT_KINDS:
                finished: set[str] = entry.setdefault("finished_shots", set())
                key = clean_shot_id if clean_shot_id is not None else f"#{len(finished)}"
                if key not in finished:
                    finished.add(key)
                    total = int(entry.get("total_items") or 0)
                    done = len(finished)
                    entry["completed_items"] = min(done, total) if total > 0 else done
                    entry["percent"] = 0.0
            entry["_last_hook_emit"] = time.monotonic()
            if entry is top_entry:
                emit_entry = entry
    if emit_entry is not None:
        _emit_current_live_progress(project_id, emit_entry)


_FINISHED_EVENT_KINDS = frozenset(
    {"asset_passed", "asset_exhausted", "pass", "passed", "done", "cached", "exhausted"}
)
_EVENT_COUNTED_OPERATIONS = frozenset(
    {
        "stills",
        "videos",
        "review_still",
        "repair_still",
        "review_video",
        "batch_regenerate_stills",
        "batch_regenerate_videos",
    }
)


def _emit_live_progress_hook(project_id: str, entry: Mapping[str, Any] | None) -> None:
    """Publish live progress transitions to an optional host ``ExecutionHook.on_live_progress``."""
    hook_fn = getattr(get_extensions().execution_hook, "on_live_progress", None)
    if not callable(hook_fn):
        return
    if entry is None:
        with suppress(Exception):
            hook_fn(project_id, None)
        return
    started = float(entry.get("started_at") or time.monotonic())
    snapshot: dict[str, Any] = {
        "active": bool(entry.get("active", True)),
        "operation": entry.get("operation"),
        "label": entry.get("label"),
        "shot_id": entry.get("shot_id"),
        "attempt": entry.get("attempt"),
        "completed_items": int(entry.get("completed_items") or 0),
        "total_items": int(entry.get("total_items") or 1),
        "comfy_state": entry.get("comfy_state"),
        "step": entry.get("step"),
        "total_steps": entry.get("total_steps"),
        "percent": entry.get("percent"),
        "node": entry.get("node"),
        "queue_position": entry.get("queue_position"),
        "elapsed_seconds": round(max(0.0, time.monotonic() - started), 1),
        "started_epoch": time.time() - max(0.0, time.monotonic() - started),
    }
    with suppress(Exception):
        hook_fn(project_id, snapshot)


def _push_storage_files_best_effort(project: Project, rel_paths: Sequence[str]) -> None:
    """Persist intermediate workspace artifacts immediately so retries skip heavy audio work."""
    push_file = getattr(project.storage, "push_file", None)
    if not callable(push_file):
        return
    for rel in rel_paths:
        cleaned = (rel or "").strip()
        if not cleaned:
            continue
        with suppress(Exception):
            candidate = _resolve_project_file_no_symlink(project, cleaned)
            if candidate is not None and candidate.is_file():
                push_file(cleaned)


def _delete_storage_files_best_effort(project: Project, rel_paths: Sequence[str]) -> None:
    """Remove obsolete workspace markers from remote storage so subsequent pulls skip stale work."""
    delete_obj = getattr(project.storage, "delete_object", None)
    if not callable(delete_obj):
        return
    for rel in rel_paths:
        cleaned = (rel or "").strip()
        if not cleaned:
            continue
        with suppress(Exception):
            delete_obj(cleaned)


def _safe_unlink_file(path: Path) -> None:
    """Unlink ``path`` only if it is a regular non-symlink file, ignoring OSError."""
    with suppress(OSError):
        if path.is_file() and not path.is_symlink():
            path.unlink()


def _clear_vocals_from_mix_marker(project: Project) -> None:
    """Remove ``inputs/.vocals_from_mix`` locally and remotely so later pulls do not re-separate."""
    marker = _resolve_project_file_no_symlink(project, "inputs/.vocals_from_mix")
    if marker is not None:
        _safe_unlink_file(marker)
    _delete_storage_files_best_effort(project, ["inputs/.vocals_from_mix"])


def _raise_if_plan_paused(project_id: str) -> None:
    """Abort cooperative planning sub-steps promptly when Autopilot pause was requested."""
    with _AUTOPILOT_LOCK:
        ev = _AUTOPILOT_PAUSE_EVENTS.get(project_id)
    if ev is not None and ev.is_set():
        raise ComfyCancelledError("Planning paused by user.")


@contextmanager
def _track_live_progress(
    project_id: str,
    *,
    operation: str,
    label: str,
    total_items: int = 1,
    shot_id: str | None = None,
    shot_ids: Sequence[str] | None = None,
    comfy_state: str | None = "queued",
    count_comfy_jobs: bool | None = None,
) -> Iterator[None]:
    """Publish an operation's progress for ``GET /progress``.

    Pass ``comfy_state=None`` for work that doesn't run on ComfyUI (e.g. planning), so the
    status line shows ``label`` instead of "Queued in ComfyUI".
    """
    use_comfy_job_count = (
        count_comfy_jobs
        if count_comfy_jobs is not None
        else (operation not in _EVENT_COUNTED_OPERATIONS and comfy_state is not None)
    )
    cleaned_ids = (
        frozenset(s for s in shot_ids if isinstance(s, str) and s)
        if shot_ids is not None
        else frozenset()
    )
    owner_ids: frozenset[str] | None
    if cleaned_ids:
        owner_ids = cleaned_ids
    elif isinstance(shot_id, str) and shot_id:
        owner_ids = frozenset({shot_id})
    else:
        owner_ids = None
    accepts_run_events = (
        operation in _EVENT_COUNTED_OPERATIONS or operation == "final_render"
    ) and count_comfy_jobs is not True
    with _LIVE_PROGRESS_LOCK:
        entry = {
            "active": True,
            "operation": operation,
            "label": label,
            "shot_id": shot_id,
            "_project_id": project_id,
            "_owner_shot_ids": owner_ids,
            "_accepts_run_events": accepts_run_events,
            "_closed": False,
            "attempt": None,
            "completed_items": 0,
            "total_items": max(1, total_items),
            "comfy_state": comfy_state,
            "job_counted": not use_comfy_job_count,
            "step": None,
            "total_steps": None,
            "percent": 0.0,
            "node": None,
            "queue_position": None,
            "elapsed_seconds": 0.0,
            "started_at": time.monotonic(),
            "milestones": [],
        }
        _LIVE_PROGRESS_STACKS.setdefault(project_id, []).append(entry)
        _LIVE_PROGRESS[project_id] = entry
    _emit_current_live_progress(project_id, entry)
    _CURRENT_LIVE_PROGRESS_ENTRIES.set(
        (
            *(item for item in _CURRENT_LIVE_PROGRESS_ENTRIES.get() if not item.get("_closed")),
            entry,
        )
    )
    try:
        yield
    finally:
        _CURRENT_LIVE_PROGRESS_ENTRIES.set(
            tuple(
                item
                for item in _CURRENT_LIVE_PROGRESS_ENTRIES.get()
                if item is not entry and not item.get("_closed")
            )
        )
        with _live_progress_emit_lock(project_id):
            remaining_top: dict[str, Any] | None = None
            with _LIVE_PROGRESS_LOCK:
                entry["_closed"] = True
                stack = _LIVE_PROGRESS_STACKS.get(project_id)
                if stack is not None:
                    stack[:] = [item for item in stack if item is not entry]
                    if stack:
                        remaining_top = stack[-1]
                        _LIVE_PROGRESS[project_id] = remaining_top
                    else:
                        _LIVE_PROGRESS_STACKS.pop(project_id, None)
                        _LIVE_PROGRESS.pop(project_id, None)
                elif _LIVE_PROGRESS.get(project_id) is entry:
                    _LIVE_PROGRESS.pop(project_id, None)
            if remaining_top is not None:
                _emit_current_live_progress(project_id, remaining_top)
            else:
                _emit_live_progress_hook(project_id, None)


def _set_live_progress_stage(
    project_id: str,
    *,
    label: str,
    completed_items: int,
    percent: float | None = None,
) -> None:
    """Move a tracked multi-stage operation (see ``_track_live_progress``) to its next stage."""
    with _LIVE_PROGRESS_LOCK:
        entry = _LIVE_PROGRESS.get(project_id)
        if entry is None:
            return
        entry["label"] = label
        total = int(entry.get("total_items") or 1)
        entry["completed_items"] = max(0, min(completed_items, total))
        if percent is not None:
            entry["percent"] = percent
    _emit_current_live_progress(project_id, entry)


#: Stages reported while planning, in order (``completed_items`` = index of the current one).
PLAN_STAGE_COUNT = 3

_PLAN_MILESTONE_LABELS: dict[str, str] = {
    "stem_lyric_sync": "1. Vocal Separation & Lyric Sync",
    "audio_analysis": "2. Beat & Section Analysis",
    "treatment_cast": "3. Visual World & Cast Design",
    "shot_planning": "4. Directing Shots",
}
_LAST_PLAN_MILESTONES: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
_MAX_CACHED_PLAN_MILESTONE_PROJECTS = 256


def _reset_plan_milestones(project_id: str) -> None:
    with _LIVE_PROGRESS_LOCK:
        _LAST_PLAN_MILESTONES[project_id] = []
        _LAST_PLAN_MILESTONES.move_to_end(project_id)
        while len(_LAST_PLAN_MILESTONES) > _MAX_CACHED_PLAN_MILESTONE_PROJECTS:
            _LAST_PLAN_MILESTONES.popitem(last=False)
        entry = _LIVE_PROGRESS.get(project_id)
        if entry is not None:
            entry["milestones"] = []


def _emit_plan_milestone(
    project_id: str,
    key: str,
    payload: Mapping[str, Any],
    ctx: RequestContext,
    *,
    label: str | None = None,
    status_str: str = "completed",
    on_milestone: Callable[[str, dict[str, Any]], None] | None = None,
    emitted_keys: set[str] | None = None,
) -> None:
    payload_dict = dict(payload)
    event_record: dict[str, Any] = {
        "milestone": key,
        "label": label or _PLAN_MILESTONE_LABELS.get(key, key),
        "status": status_str,
        "timestamp": _utc_now_ms(),
        "payload": payload_dict,
    }
    with _LIVE_PROGRESS_LOCK:
        cached = list(_LAST_PLAN_MILESTONES.get(project_id) or [])
        replaced = False
        for idx, item in enumerate(cached):
            if item.get("milestone") == key:
                cached[idx] = event_record
                replaced = True
                break
        if not replaced:
            cached.append(event_record)
        _LAST_PLAN_MILESTONES[project_id] = cached
        _LAST_PLAN_MILESTONES.move_to_end(project_id)
        while len(_LAST_PLAN_MILESTONES) > _MAX_CACHED_PLAN_MILESTONE_PROJECTS:
            _LAST_PLAN_MILESTONES.popitem(last=False)

        entry = _LIVE_PROGRESS.get(project_id)
        if entry is not None:
            entry["milestones"] = [dict(item) for item in cached]

    if emitted_keys is not None:
        emitted_keys.add(key)

    _publish_project_event(project_id, "plan_milestone", event_record, ctx)

    hook = get_extensions().execution_hook
    hook_fn = getattr(hook, "on_plan_milestone", None)
    if callable(hook_fn):
        try:
            hook_fn(project_id, key, payload_dict, ctx)
        except Exception:  # noqa: BLE001 - milestone hooks must never abort planning
            logger.warning(
                "ExecutionHook.on_plan_milestone(%s) failed for project %s",
                _sanitize_log_value(key),
                _sanitize_log_value(project_id),
            )

    if on_milestone is not None:
        try:
            on_milestone(key, payload_dict)
        except Exception:  # noqa: BLE001 - caller callbacks must never abort planning
            logger.warning(
                "Plan milestone callback (%s) failed for project %s",
                _sanitize_log_value(key),
                _sanitize_log_value(project_id),
            )


def _enrich_cached_plan_milestone(
    project_id: str,
    key: str,
    extra_fields: Mapping[str, Any],
    *,
    overwrite: bool = False,
    ctx: RequestContext | None = None,
) -> None:
    """Backfill fields on an already-emitted milestone without re-emitting an SSE event."""
    if not extra_fields:
        return
    merged_payload: dict[str, Any] | None = None
    with _LIVE_PROGRESS_LOCK:
        cached = list(_LAST_PLAN_MILESTONES.get(project_id) or [])
        updated = False
        for idx, item in enumerate(cached):
            if item.get("milestone") != key:
                continue
            payload = dict(item.get("payload") or {})
            changes = (
                {
                    k: v
                    for k, v in extra_fields.items()
                    if k not in payload or payload[k] != v or type(payload[k]) is not type(v)
                }
                if overwrite
                else {k: v for k, v in extra_fields.items() if k not in payload}
            )
            if not changes:
                return
            payload.update(changes)
            merged_payload = dict(payload)
            cached[idx] = {**item, "payload": payload}
            updated = True
            break
        if not updated:
            return
        _LAST_PLAN_MILESTONES[project_id] = cached
        _LAST_PLAN_MILESTONES.move_to_end(project_id)
        entry = _LIVE_PROGRESS.get(project_id)
        if entry is not None:
            entry["milestones"] = [dict(item) for item in cached]

    if merged_payload is not None:
        hook = get_extensions().execution_hook
        hook_fn = getattr(hook, "on_plan_milestone", None)
        if callable(hook_fn):
            try:
                if "publish_sse" in inspect.signature(hook_fn).parameters:
                    hook_fn(project_id, key, merged_payload, ctx, publish_sse=False)
            except Exception:  # noqa: BLE001 - milestone hooks must never abort planning
                logger.warning(
                    "ExecutionHook.on_plan_milestone(%s) enrichment failed for project %s",
                    _sanitize_log_value(key),
                    _sanitize_log_value(project_id),
                )


_SAFE_WORKFLOW_FILENAME_RE = re.compile(r"^[A-Za-z0-9._\-]{1,120}\.(?:api|bindings)\.json$")


def _is_loopback_url(url: str | None) -> bool:
    if not url:
        return False
    try:
        host = (urllib.parse.urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _llm_metadata(provider_id: str | None) -> ProviderMetadata | None:
    if not provider_id:
        return None
    adapter = get_provider_registry().get("llm", provider_id)
    return adapter.metadata if adapter is not None else None


def _llm_secret_field(provider_id: str | None) -> tuple[str, str, tuple[str, ...]] | None:
    """Return ``(field_key, env_var, alt_env_vars)`` for an LLM provider's primary secret."""
    meta = _llm_metadata(provider_id)
    if meta is None:
        return None
    for f in meta.config_fields:
        if f.field_type == "secret" and f.env_var:
            return (f.key, f.env_var, f.alt_env_vars)
    return None


def _media_engine_adapter(stored: studio_settings.StudioSettings | None = None) -> Any:
    registry = get_provider_registry()
    if stored is not None and stored.media_engine_id:
        found = registry.get("media_engine", stored.media_engine_id)
        if found is not None:
            return found
    return registry.first("media_engine")


def _default_transcription_model() -> str:
    adapter = get_provider_registry().first("transcription")
    if isinstance(adapter, TranscriptionProvider):
        return adapter.default_model()
    return ""


def _workflow_docs(
    root: Path, config: ProjectConfig, role: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """``(bindings, graph)`` JSON for the project's workflow ``role``, or ``None`` if unknown.

    Only a wired-up workflow counts: placeholder bindings whose exported graph is missing (such as
    mvdirector's untouched starter examples) return ``None``. Paths are confined to the project
    folder and symlinks are never followed.
    """
    name = config.comfy.workflows.get(role)
    if not name or name.startswith("demo_"):
        return None
    try:
        root_resolved = root.resolve()
        wf_dir_raw = root / config.comfy.workflows_dir
        if wf_dir_raw.is_symlink():
            return None
        wf_dir = wf_dir_raw.resolve()
        if not wf_dir.is_relative_to(root_resolved):
            return None
        bindings_raw = wf_dir / name
        if bindings_raw.is_symlink():
            return None
        bindings_path = bindings_raw.resolve()
        if not bindings_path.is_relative_to(root_resolved) or not bindings_path.is_file():
            return None
        bindings_doc = json.loads(bindings_path.read_text(encoding="utf-8"))
        if not isinstance(bindings_doc, dict):
            return None
        graph_rel = bindings_doc.get("workflow")
        if not isinstance(graph_rel, str) or not graph_rel:
            return None
        graph_raw = bindings_path.parent / graph_rel
        if graph_raw.is_symlink():
            return None
        graph_path = graph_raw.resolve()
        if not graph_path.is_relative_to(root_resolved) or not graph_path.is_file():
            return None
        graph = json.loads(graph_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(graph, dict):
        return None
    return bindings_doc, graph


def _workflow_class_types(root: Path, config: ProjectConfig, role: str) -> set[str]:
    """ComfyUI node class types used by the project's workflow for ``role`` (empty if unknown)."""
    docs = _workflow_docs(root, config, role)
    if docs is None:
        return set()
    return {str(node.get("class_type", "")) for node in docs[1].values() if isinstance(node, dict)}


def _declared_profile_value(
    root: Path, config: ProjectConfig, role: str, section: str, key: str
) -> Any:
    """A value from the workflow bindings' ``profile.<section>.<key>``, or ``None``."""
    docs = _workflow_docs(root, config, role)
    if docs is None:
        return None
    profile = docs[0].get("profile")
    block = profile.get(section) if isinstance(profile, dict) else None
    value = block.get(key) if isinstance(block, dict) else None
    if isinstance(value, bool):
        return None
    return value


def _apply_workflow_size_grid(root: Path, config: ProjectConfig) -> None:
    """Snap generation sizes to the grid the project's video workflows declare.

    Reads ``profile.resolution.size_multiple`` from the ``i2v`` and ``lipsync`` bindings (falling
    back to legacy node-class inference per role when undeclared) and uses the largest. Only
    replaces mvdirector's default (``size_multiple: 1``), so a value someone chose is kept.
    """
    if config.video.size_multiple != 1:
        return
    multiples: list[int] = []
    for role in ("i2v", "lipsync"):
        declared = _declared_profile_value(root, config, role, "resolution", "size_multiple")
        if isinstance(declared, int) and not isinstance(declared, bool) and 1 < declared <= 256:
            multiples.append(declared)
            continue
        legacy = _compat_legacy.legacy_size_multiple(_workflow_class_types(root, config, role))
        if legacy is not None and 1 < legacy <= 256:
            multiples.append(legacy)
    if multiples:
        config.video.size_multiple = max(multiples)


_LIVE_WORKFLOWS_FILE = "live_workflows.json"
_MAX_LIVE_WORKFLOWS_FILE_BYTES = 64 * 1024


def live_workflows_map() -> dict[str, str]:
    """Live-mode ``comfy.workflows`` map: operator configuration first, then deprecated defaults.

    Order: ``SONGFILM_LIVE_WORKFLOWS``; ``<data_dir>/workflows/live_workflows.json`` (shipped next
    to the shared Studio workflows it names); the built-in fallback in ``compat_legacy``.
    """
    settings = get_settings()
    if settings.live_workflows is not None:
        return dict(settings.live_workflows)
    workflows_dir = settings.data_dir / "workflows"
    path = workflows_dir / _LIVE_WORKFLOWS_FILE
    try:
        if not workflows_dir.is_symlink() and path.is_file() and not path.is_symlink():
            resolved = path.resolve()
            if not resolved.is_relative_to(settings.data_dir.resolve()):
                raise ValueError("live_workflows.json resolves outside data_dir")
            if resolved.stat().st_size > _MAX_LIVE_WORKFLOWS_FILE_BYTES:
                raise ValueError("file is too large")
            return validate_live_workflows(
                json.loads(resolved.read_text(encoding="utf-8")), str(path)
            )
    except (OSError, ValueError) as exc:
        logger.error("Ignoring invalid %s: %s", path, exc)
    return _compat_legacy.legacy_live_workflows_map()


def _is_unmodified_mvdirector_template(path: Path) -> bool:
    """True when ``path`` is byte-identical to mvdirector's bundled starter workflow file.

    ``mvd_api.init_project`` copies placeholder ``*.bindings.json`` examples (node ids like
    6/7/3 that match no real export) into every new project. Those are safe to replace with
    the Studio's tuned copies; anything the user edited in the project is not.
    """
    try:
        bundled = resources.files("mvdirector") / "templates" / "workflows" / path.name
        if not bundled.is_file():
            return False
        return path.read_bytes() == bundled.read_bytes()
    except (OSError, ModuleNotFoundError, TypeError):
        return False


#: Local LLM servers handle at most this many shots per planning request reliably.
_LOCAL_LLM_SHOTS_PER_REQUEST = 8


def _apply_llm_batch_size(config: ProjectConfig) -> None:
    """Size planning LLM batches based on whether the active LLM adapter is local or hosted."""
    meta = _llm_metadata(config.llm.provider)
    is_local = meta.is_local if meta is not None else (config.llm.provider == DEFAULT_LLM_PROVIDER)
    if is_local:
        config.llm.shots_per_request = min(
            config.llm.shots_per_request, _LOCAL_LLM_SHOTS_PER_REQUEST
        )
    elif config.llm.shots_per_request == _LOCAL_LLM_SHOTS_PER_REQUEST:
        config.llm.shots_per_request = LLMConfig.model_fields["shots_per_request"].default


def _seed_studio_workflows(project_root: Path) -> None:
    """Copy shared Studio ComfyUI workflows (<data_dir>/workflows/*.json) into a project.

    A Studio file is copied when the project lacks it, or when the project only has
    mvdirector's untouched placeholder example of it. Files the user changed in the project
    are kept.
    """
    shared_dir = get_settings().data_dir / "workflows"
    if not shared_dir.is_dir() or shared_dir.is_symlink():
        return
    dst_dir = project_root / "workflows"
    if dst_dir.is_symlink() or (dst_dir.exists() and not dst_dir.is_dir()):
        raise ValueError(
            "Project workflows path must be a regular directory inside the project workspace."
        )
    eligible_sources = [
        src
        for src in sorted(shared_dir.iterdir())
        if not src.is_symlink()
        and src.is_file()
        and not src.name.startswith("demo_")
        and _SAFE_WORKFLOW_FILENAME_RE.match(src.name)
    ]
    # Validate every target workflow file before creating directories or writing anything.
    for src in eligible_sources:
        dst = dst_dir / src.name
        if dst.is_symlink() or (dst.exists() and not dst.is_file()):
            raise ValueError(
                f"Project workflow '{src.name}' must be a regular file inside the workspace."
            )
    dst_dir.mkdir(parents=True, exist_ok=True)
    for src in eligible_sources:
        dst = dst_dir / src.name
        if not dst.exists() or (
            _is_unmodified_mvdirector_template(dst) and dst.read_bytes() != src.read_bytes()
        ):
            _copy_file_atomic(src, dst)


_LOCAL_VRAM_HANDOFF_LOCK = threading.Lock()
_LOCAL_VRAM_STATE_LOCK = threading.Lock()
_LOCAL_VRAM_OWNER: dict[str, str] = {}
_ACTIVE_LOCAL_COMFY_LEASES: dict[str, int] = {}
_LOCAL_LLM_DIRTY: set[str] = set()


def _local_vram_key(base_url: str) -> str:
    return base_url.strip().rstrip("/").lower()


def _uses_shared_local_vram(project: Project) -> tuple[bool, LLMProvider | None]:
    llm_adapter = get_provider_registry().get("llm", project.config.llm.provider)
    shared = (
        project.config.llm.enabled
        and isinstance(llm_adapter, LLMProvider)
        and llm_adapter.metadata.is_local
        and _is_loopback_url(project.config.comfy.base_url)
        and _is_loopback_url(
            project.config.llm.base_url or llm_adapter.metadata.default_base_url_placeholder
        )
    )
    return shared, llm_adapter if isinstance(llm_adapter, LLMProvider) else None


def _release_local_comfy_for_llm(project: Project) -> None:
    """Lazily unload loopback ComfyUI weights only when transitioning back to a local LLM."""
    shared, _ = _uses_shared_local_vram(project)
    if not shared:
        return
    key = _local_vram_key(project.config.comfy.base_url)
    with _LOCAL_VRAM_HANDOFF_LOCK:
        with _LOCAL_VRAM_STATE_LOCK:
            if _ACTIVE_LOCAL_COMFY_LEASES.get(key, 0) > 0:
                _LOCAL_LLM_DIRTY.add(key)
                return
            _LOCAL_LLM_DIRTY.discard(key)
            if _LOCAL_VRAM_OWNER.get(key) != "comfy":
                _LOCAL_VRAM_OWNER[key] = "llm"
                return
        try:
            with ComfyClient(project.config.comfy) as client:
                client.free_memory(unload_models=True, free_memory=True)
        except Exception:  # noqa: BLE001 - best-effort VRAM handoff must not break LLM runs
            logger.debug("Best-effort ComfyUI VRAM release before local LLM failed", exc_info=True)
        else:
            with _LOCAL_VRAM_STATE_LOCK:
                _LOCAL_VRAM_OWNER[key] = "llm"


class _ProgressTrackingComfyProvider:
    """Wrap a ``ComfyEndpointProvider`` so every leased client reports live progress."""

    def __init__(
        self,
        project_id: str,
        inner: ComfyEndpointProvider,
        *,
        evict_on_exit: bool = False,
        ctx: RequestContext | None = None,
        shot_id: str | None = None,
        progress_entry: dict[str, Any] | None = None,
    ) -> None:
        self._project_id = project_id
        self._inner = inner
        self._evict_on_exit = evict_on_exit
        self._ctx = ctx
        self._shot_id = shot_id
        self._progress_entry = progress_entry

    @contextmanager
    def _lease_with_tracking(
        self,
        project: Project,
        lease_cm_fn: Callable[[], AbstractContextManager[ComfyClient]],
        *,
        shot_id: str | None = None,
    ) -> Iterator[ComfyClient]:
        local_llm, llm_adapter = _uses_shared_local_vram(project)
        vram_key = _local_vram_key(project.config.comfy.base_url)
        active_ctx = current_request_context()
        effective_ctx = (
            active_ctx if active_ctx != DEFAULT_REQUEST_CONTEXT or self._ctx is None else self._ctx
        )
        with _LOCAL_VRAM_STATE_LOCK:
            _ACTIVE_LOCAL_COMFY_LEASES[vram_key] = _ACTIVE_LOCAL_COMFY_LEASES.get(vram_key, 0) + 1
        try:
            if local_llm and llm_adapter is not None:
                with _LOCAL_VRAM_HANDOFF_LOCK:
                    with _LOCAL_VRAM_STATE_LOCK:
                        need_evict_llm = (_LOCAL_VRAM_OWNER.get(vram_key) != "comfy") or (
                            vram_key in _LOCAL_LLM_DIRTY
                        )
                    if need_evict_llm:
                        llm_adapter.prepare_for_media_run(base_url=project.config.llm.base_url)
                        with _LOCAL_VRAM_STATE_LOCK:
                            _LOCAL_LLM_DIRTY.discard(vram_key)
                            _LOCAL_VRAM_OWNER[vram_key] = "comfy"
            with lease_cm_fn() as client:
                set_cb = getattr(client, "set_progress_callback", None)
                client_key = id(client)
                cb_registered = False
                if callable(set_cb):
                    with _ACTIVE_CLIENT_CALLBACK_LOCK:
                        _ACTIVE_CLIENT_CALLBACK_REFS[client_key] = (
                            _ACTIVE_CLIENT_CALLBACK_REFS.get(client_key, 0) + 1
                        )
                        cb_registered = True
                    try:
                        effective_shot_id = (
                            shot_id if (isinstance(shot_id, str) and shot_id) else self._shot_id
                        )
                        set_cb(
                            lambda prog, _sid=effective_shot_id, _entry=self._progress_entry: (
                                _update_comfy_progress(
                                    self._project_id,
                                    prog,
                                    shot_id=_sid,
                                    target_entry=_entry,
                                )
                            )
                        )
                    except Exception:
                        with _ACTIVE_CLIENT_CALLBACK_LOCK:
                            rem_cb = _ACTIVE_CLIENT_CALLBACK_REFS.get(client_key, 1) - 1
                            if rem_cb <= 0:
                                _ACTIVE_CLIENT_CALLBACK_REFS.pop(client_key, None)
                            else:
                                _ACTIVE_CLIENT_CALLBACK_REFS[client_key] = rem_cb
                        raise
                with _track_leased_comfy_client(self._project_id, client, ctx=effective_ctx):
                    try:
                        yield client
                    finally:
                        if cb_registered and callable(set_cb):
                            clear_cb = False
                            with _ACTIVE_CLIENT_CALLBACK_LOCK:
                                rem_cb = _ACTIVE_CLIENT_CALLBACK_REFS.get(client_key, 1) - 1
                                if rem_cb <= 0:
                                    _ACTIVE_CLIENT_CALLBACK_REFS.pop(client_key, None)
                                    clear_cb = True
                                else:
                                    _ACTIVE_CLIENT_CALLBACK_REFS[client_key] = rem_cb
                            if clear_cb:
                                try:
                                    set_cb(None)
                                except Exception:  # noqa: BLE001 - best-effort callback cleanup
                                    logger.debug(
                                        "Failed clearing progress callback on Comfy client",
                                        exc_info=True,
                                    )
                        if local_llm and self._evict_on_exit:
                            free_fn = getattr(client, "free_memory", None)
                            with _LOCAL_VRAM_HANDOFF_LOCK:
                                should_evict = False
                                with _LOCAL_VRAM_STATE_LOCK:
                                    if _ACTIVE_LOCAL_COMFY_LEASES.get(vram_key, 0) <= 1:
                                        should_evict = True
                                if should_evict and callable(free_fn):
                                    try:
                                        free_fn(unload_models=True, free_memory=True)
                                    except Exception:  # noqa: BLE001 - best-effort VRAM release
                                        logger.debug(
                                            "ComfyUI VRAM eviction on lease exit failed",
                                            exc_info=True,
                                        )
                                    else:
                                        with _LOCAL_VRAM_STATE_LOCK:
                                            _LOCAL_VRAM_OWNER[vram_key] = "llm"
        finally:
            with _LOCAL_VRAM_STATE_LOCK:
                rem = _ACTIVE_LOCAL_COMFY_LEASES.get(vram_key, 1) - 1
                if rem <= 0:
                    _ACTIVE_LOCAL_COMFY_LEASES.pop(vram_key, None)
                else:
                    _ACTIVE_LOCAL_COMFY_LEASES[vram_key] = rem

    @contextmanager
    def lease(self, project: Project) -> Iterator[ComfyClient]:
        with self._lease_with_tracking(project, lambda: self._inner.lease(project)) as client:
            yield client


class _ProfileAwareProgressTrackingComfyProvider(_ProgressTrackingComfyProvider):
    """Profile-aware wrapper forwarding ``lease_for_profile`` with identical tracking."""

    @contextmanager
    def lease_for_profile(
        self,
        project: Project,
        *,
        profile_id: str,
        vram_class: str,
    ) -> Iterator[ComfyClient]:
        inner = cast(ProfileAwareComfyProvider, self._inner)
        with self._lease_with_tracking(
            project,
            lambda: inner.lease_for_profile(
                project,
                profile_id=profile_id,
                vram_class=vram_class,
            ),
        ) as client:
            yield client


class _ShotAwareProgressTrackingComfyProvider(_ProgressTrackingComfyProvider):
    """Shot-aware wrapper forwarding ``lease_for_shot`` without claiming ``lease_for_profile``."""

    @contextmanager
    def lease_for_shot(
        self,
        project: Project,
        *,
        shot_id: str,
        profile_id: str | None = None,
        vram_class: str = "",
        asset_kind: str = "",
    ) -> Iterator[ComfyClient]:
        lease_fn = cast(Any, self._inner).lease_for_shot
        lease_kwargs: dict[str, Any] = {
            "shot_id": shot_id,
            "profile_id": profile_id,
            "vram_class": vram_class,
        }
        try:
            lease_params = inspect.signature(lease_fn).parameters
            if "asset_kind" in lease_params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in lease_params.values()
            ):
                lease_kwargs["asset_kind"] = asset_kind
        except (TypeError, ValueError):
            pass
        with self._lease_with_tracking(
            project,
            lambda: lease_fn(project, **lease_kwargs),
            shot_id=shot_id,
        ) as client:
            yield client

    def shot_pool_limit(self, shot_id: str, asset_kind: str = "") -> tuple[str, int] | None:
        limit_fn = getattr(self._inner, "shot_pool_limit", None)
        if not callable(limit_fn):
            return None
        try:
            limit_params = inspect.signature(limit_fn).parameters
            if "asset_kind" in limit_params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in limit_params.values()
            ):
                return cast(tuple[str, int] | None, limit_fn(shot_id, asset_kind=asset_kind))
        except (TypeError, ValueError):
            pass
        return cast(tuple[str, int] | None, limit_fn(shot_id))


class _ShotAndProfileAwareProgressTrackingComfyProvider(
    _ShotAwareProgressTrackingComfyProvider,
    _ProfileAwareProgressTrackingComfyProvider,
):
    """Wrapper for providers implementing both ``lease_for_shot`` and ``lease_for_profile``."""


def _wrap_progress_comfy_provider(
    project_id: str,
    inner: ComfyEndpointProvider,
    *,
    evict_on_exit: bool = False,
    ctx: RequestContext | None = None,
    shot_id: str | None = None,
    progress_entry: dict[str, Any] | None = None,
) -> _ProgressTrackingComfyProvider:
    if progress_entry is None:
        progress_entry = _current_live_progress_entry_for_project(project_id)
    if isinstance(inner, _ProgressTrackingComfyProvider):
        if (
            inner._project_id == project_id
            and inner._evict_on_exit == evict_on_exit
            and inner._shot_id == shot_id
            and inner._progress_entry is progress_entry
            and (ctx is None or inner._ctx == ctx)
        ):
            return inner
        if ctx is None and inner._project_id == project_id:
            ctx = inner._ctx
        inner = inner._inner
    has_shot = callable(getattr(inner, "lease_for_shot", None))
    has_profile = callable(getattr(inner, "lease_for_profile", None))
    if has_shot and has_profile:
        return _ShotAndProfileAwareProgressTrackingComfyProvider(
            project_id,
            inner,
            evict_on_exit=evict_on_exit,
            ctx=ctx,
            shot_id=shot_id,
            progress_entry=progress_entry,
        )
    if has_shot:
        return _ShotAwareProgressTrackingComfyProvider(
            project_id,
            inner,
            evict_on_exit=evict_on_exit,
            ctx=ctx,
            shot_id=shot_id,
            progress_entry=progress_entry,
        )
    if has_profile:
        return _ProfileAwareProgressTrackingComfyProvider(
            project_id,
            inner,
            evict_on_exit=evict_on_exit,
            ctx=ctx,
            shot_id=shot_id,
            progress_entry=progress_entry,
        )
    return _ProgressTrackingComfyProvider(
        project_id,
        inner,
        evict_on_exit=evict_on_exit,
        ctx=ctx,
        shot_id=shot_id,
        progress_entry=progress_entry,
    )


def is_project_busy(project_id: str) -> bool:
    """Return True if a long-running tracked generation/render is active on ``project_id``."""
    with _LIVE_PROGRESS_LOCK:
        raw = _LIVE_PROGRESS.get(project_id)
        if raw and raw.get("active"):
            return True
    with _OSS_BACKGROUND_LOCK:
        return project_id in _OSS_ACTIVE_BACKGROUND_JOBS


def is_plan_active(project_id: str) -> bool:
    """Return True if planning is currently active for ``project_id``."""
    with _LIVE_PROGRESS_LOCK:
        raw = _LIVE_PROGRESS.get(project_id)
        if raw and raw.get("active"):
            return raw.get("operation") == "plan"
    with _OSS_BACKGROUND_LOCK:
        return (
            project_id in _OSS_ACTIVE_BACKGROUND_JOBS
            and _OSS_ACTIVE_BACKGROUND_OPS.get(project_id) == "plan"
        )


def _launch_oss_background_job(
    project_id: str,
    operation: AsyncJobOperation,
    fn: Callable[[], Any],
    ctx: RequestContext | None = None,
) -> AsyncJobAcceptedOut:
    """Launch an OSS async stage job in a daemon thread and return ``202 Accepted`` metadata."""
    active_ctx = ctx if ctx is not None else current_request_context()
    _require_safe_id(project_id, "project id")
    if is_project_busy(project_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another generation or render job is already active for this project.",
        )

    meta = get_project_row(project_id)
    existing_fr = meta.get("final_render")
    if isinstance(existing_fr, dict) and existing_fr.get("status") in ("queued", "running"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A final render is already in progress for this project.",
        )
    existing_ap = meta.get("autopilot")
    if (
        isinstance(existing_ap, dict) and existing_ap.get("status") in ("queued", "running")
    ) or _autopilot_worker_alive(project_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Autopilot is already active for this project.",
        )

    initial_detail = build_project_detail(project_id)
    initial_stage = initial_detail.stage
    job_id = uuid.uuid4().hex
    with _OSS_BACKGROUND_LOCK:
        if project_id in _OSS_ACTIVE_BACKGROUND_JOBS:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Another generation or render job is already active for this project.",
            )
        with _LIVE_PROGRESS_LOCK:
            raw_prog = _LIVE_PROGRESS.get(project_id)
            if raw_prog and raw_prog.get("active"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Another generation or render job is already active for this project.",
                )
        _OSS_ACTIVE_BACKGROUND_JOBS[project_id] = job_id
        _OSS_ACTIVE_BACKGROUND_OPS[project_id] = operation

    _publish_project_event(
        project_id,
        "job_updated",
        {
            "job_id": job_id,
            "operation": operation,
            "status": "queued",
            "error": None,
        },
        active_ctx,
    )

    copied_ctx = contextvars.copy_context()

    def _run_job() -> None:
        try:
            with use_request_context(active_ctx):
                _publish_project_event(
                    project_id,
                    "job_updated",
                    {
                        "job_id": job_id,
                        "operation": operation,
                        "status": "running",
                        "error": None,
                    },
                    active_ctx,
                )
                try:
                    result = fn()
                except Exception as exc:
                    logger.warning(
                        "OSS async job %s (%s) failed for project %s",
                        job_id,
                        operation,
                        _sanitize_log_value(project_id),
                        exc_info=True,
                    )
                    _publish_project_event(
                        project_id,
                        "job_updated",
                        {
                            "job_id": job_id,
                            "operation": operation,
                            "status": "failed",
                            "error": redact_data_paths(_format_job_exception(exc)),
                        },
                        active_ctx,
                    )
                    return

                new_stage = initial_stage
                assembled_video_path: str | None = None
                if isinstance(result, ProjectDetail):
                    new_stage = result.stage
                    assembled_video_path = result.assembled_video_path
                else:
                    with suppress(Exception):
                        latest_meta = get_project_row(project_id)
                        new_stage = latest_meta["stage"]
                        assembled_video_path = latest_meta.get("assembled_video_path")

                _publish_project_event(
                    project_id,
                    "job_updated",
                    {
                        "job_id": job_id,
                        "operation": operation,
                        "status": "completed",
                        "error": None,
                    },
                    active_ctx,
                )
                stage_payload: dict[str, Any] = {
                    "old_stage": initial_stage,
                    "new_stage": new_stage,
                    "operation": operation,
                    "job_id": job_id,
                }
                if assembled_video_path:
                    stage_payload["assembled_video_path"] = assembled_video_path
                _publish_project_event(project_id, "stage_changed", stage_payload, active_ctx)
        finally:
            with _OSS_BACKGROUND_LOCK:
                if _OSS_ACTIVE_BACKGROUND_JOBS.get(project_id) == job_id:
                    _OSS_ACTIVE_BACKGROUND_JOBS.pop(project_id, None)
                    _OSS_ACTIVE_BACKGROUND_OPS.pop(project_id, None)

    thread = threading.Thread(
        target=lambda: copied_ctx.run(_run_job),
        name=f"songfilm-{operation}-{project_id}",
        daemon=True,
    )
    try:
        thread.start()
    except Exception:
        with _OSS_BACKGROUND_LOCK:
            if _OSS_ACTIVE_BACKGROUND_JOBS.get(project_id) == job_id:
                _OSS_ACTIVE_BACKGROUND_JOBS.pop(project_id, None)
                _OSS_ACTIVE_BACKGROUND_OPS.pop(project_id, None)
        raise

    return AsyncJobAcceptedOut(
        job_id=job_id,
        operation=operation,
        status="queued",
        project=initial_detail,
    )


def get_project_progress(project_id: str) -> LiveProgressOut:
    """Return current live ComfyUI generation progress without blocking on project locks."""
    _ = get_project_row(project_id)
    with _LIVE_PROGRESS_LOCK:
        cached_milestones = [dict(m) for m in (_LAST_PLAN_MILESTONES.get(project_id) or ())]
        raw = _LIVE_PROGRESS.get(project_id)
        if not raw or not raw.get("active"):
            return LiveProgressOut(active=False, milestones=cached_milestones)
        state = dict(raw)

    started_at = float(state.get("started_at") or time.monotonic())
    raw_elapsed = state.get("elapsed_seconds")
    finite_elapsed = (
        float(raw_elapsed)
        if isinstance(raw_elapsed, (int, float))
        and not isinstance(raw_elapsed, bool)
        and math.isfinite(float(raw_elapsed))
        else 0.0
    )
    elapsed = max(finite_elapsed, max(0.0, time.monotonic() - started_at))
    state["elapsed_seconds"] = round(elapsed, 1)

    total_items = int(state.get("total_items") or 0)
    completed_items = int(state.get("completed_items") or 0)
    raw_pct = state.get("percent")
    job_pct = (
        float(raw_pct)
        if isinstance(raw_pct, (int, float))
        and not isinstance(raw_pct, bool)
        and math.isfinite(float(raw_pct))
        else None
    )
    overall_pct: float | None = None
    if total_items > 1:
        frac = (job_pct / 100.0) if job_pct is not None else 0.0
        overall_pct = round(min(99.0, ((completed_items + frac) / total_items) * 100.0), 1)
    elif job_pct is not None:
        overall_pct = round(job_pct, 1)

    return LiveProgressOut(
        active=True,
        operation=state.get("operation"),
        label=state.get("label"),
        shot_id=state.get("shot_id"),
        attempt=state.get("attempt"),
        completed_items=completed_items,
        total_items=total_items,
        comfy_state=state.get("comfy_state"),
        step=state.get("step"),
        total_steps=state.get("total_steps"),
        percent=round(float(job_pct), 1) if isinstance(job_pct, (int, float)) else None,
        overall_percent=overall_pct,
        node=state.get("node"),
        queue_position=state.get("queue_position"),
        elapsed_seconds=state["elapsed_seconds"],
        message=_format_progress_message(state),
        milestones=list(state.get("milestones") or cached_milestones),
    )


def _publish_run_event(project_id: str, event: dict[str, Any], ctx: RequestContext) -> None:
    _update_live_progress_from_event(project_id, event)
    try:
        get_extensions().event_publisher.publish_run_event(project_id, event, ctx)
    except Exception:
        logger.warning(
            "EventPublisher.publish_run_event failed for project %s",
            _sanitize_log_value(project_id),
        )
    if event.get("kind") == "shot_converted":
        _publish_project_event(
            project_id,
            "shot_converted",
            {
                "shot_id": event.get("shot_id"),
                "asset": event.get("asset"),
            },
            ctx,
        )


def _publish_project_event(
    project_id: str,
    event_type: str,
    payload: Mapping[str, Any],
    ctx: RequestContext,
) -> None:
    try:
        get_extensions().event_publisher.publish_project_event(project_id, event_type, payload, ctx)
    except Exception:
        logger.warning(
            "EventPublisher.publish_project_event(%s) failed for project %s",
            _sanitize_log_value(event_type),
            _sanitize_log_value(project_id),
        )


def _notify_stage_transition(
    project_id: str,
    old_stage: str,
    new_stage: str,
    ctx: RequestContext,
) -> None:
    if old_stage == new_stage:
        return
    try:
        get_extensions().execution_hook.on_stage_transition(project_id, old_stage, new_stage, ctx)
    except Exception:
        logger.warning(
            "ExecutionHook.on_stage_transition(%s -> %s) failed for project %s",
            _sanitize_log_value(old_stage),
            _sanitize_log_value(new_stage),
            _sanitize_log_value(project_id),
        )
    _publish_project_event(
        project_id,
        "stage_changed",
        {"old_stage": old_stage, "new_stage": new_stage},
        ctx,
    )


_BLOCKED_METADATA_HOSTS = frozenset(
    {
        "169.254.169.254",
        "100.100.100.200",
        "metadata.google.internal",
        "metadata",
        "instance-data",
        "0.0.0.0",
    }
)
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    check_ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ip_obj
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            check_ip = ip_obj.ipv4_mapped
        elif ip_obj.sixtofour is not None:
            check_ip = ip_obj.sixtofour
        elif ip_obj.teredo is not None:
            return _is_disallowed_ip(ip_obj.teredo[0]) or _is_disallowed_ip(ip_obj.teredo[1])
    if isinstance(check_ip, ipaddress.IPv4Address) and check_ip in _CGNAT_NET:
        return True
    return bool(
        check_ip.is_private
        or check_ip.is_loopback
        or check_ip.is_link_local
        or check_ip.is_multicast
        or check_ip.is_reserved
        or check_ip.is_unspecified
        or not check_ip.is_global
    )


def _validate_comfy_url(
    raw_url: str,
    *,
    extra_allowed_hosts: list[str] | None = None,
) -> str:
    cleaned = raw_url.strip()
    if "${" in cleaned or any(c.isspace() or ord(c) < 32 for c in cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "comfy_url must not contain whitespace, control characters, or "
                "environment variable placeholders."
            ),
        )
    try:
        parsed = urllib.parse.urlparse(cleaned)
        port = parsed.port  # Raises ValueError for non-numeric / out-of-range ports.
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="comfy_url is malformed (check the host and port).",
        ) from exc
    if port == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="comfy_url port must be between 1 and 65535.",
        )
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="comfy_url must be a valid http:// or https:// URL.",
        )
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="comfy_url must not contain embedded credentials.",
        )
    if parsed.query or parsed.fragment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="comfy_url must not contain query parameters or fragments.",
        )
    host = parsed.hostname.lower()
    if host in _BLOCKED_METADATA_HOSTS or studio_settings.is_metadata_host(host):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"comfy_url host '{host}' is not permitted.",
        )
    allowed_hosts = studio_settings.effective_allowed_comfy_hosts(extra_allowed_hosts)
    is_allowlisted = any(
        host == allowed or (allowed.startswith(".") and host.endswith(allowed))
        for allowed in allowed_hosts
    )
    if is_allowlisted:
        # Allowlisting permits private/loopback targets, never cloud metadata endpoints.
        if studio_settings.is_metadata_host(host, resolve=True):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"comfy_url host '{host}' resolves to a cloud metadata address.",
            )
        return cleaned

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"comfy_url IP '{host}' is private, loopback, or link-local and not in "
                    "SONGFILM_ALLOWED_COMFY_HOSTS."
                ),
            )
        return cleaned

    try:
        addr_infos = socket.getaddrinfo(
            host, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not resolve comfy_url host '{host}'.",
        ) from exc

    for info in addr_infos:
        sockaddr = info[4]
        resolved_str = str(sockaddr[0])
        try:
            resolved_ip = ipaddress.ip_address(resolved_str)
        except ValueError:
            continue
        if _is_disallowed_ip(resolved_ip):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"comfy_url host '{host}' resolves to non-public IP '{resolved_str}' "
                    "and is not in SONGFILM_ALLOWED_COMFY_HOSTS."
                ),
            )
    return cleaned


def _files_identical(path_a: Path, path_b: Path) -> bool:
    if not path_a.is_file() or not path_b.is_file():
        return False
    try:
        if path_a.stat().st_size != path_b.stat().st_size:
            return False
        return (
            hashlib.sha256(path_a.read_bytes()).digest()
            == hashlib.sha256(path_b.read_bytes()).digest()
        )
    except OSError:
        return False


def _require_safe_id(value: str, label: str = "id") -> str:
    try:
        return validate_safe_id(value, label)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


def _project_root(project_id: str) -> Path:
    return get_extensions().workspace_provider.project_root(project_id, current_request_context())


def open_project(project_id: str, *, read_only: bool = False) -> Project:
    """Open an ``mvdirector.Project`` through the active :class:`WorkspaceProvider`."""
    return get_extensions().workspace_provider.open_project(
        project_id,
        current_request_context(),
        read_only=read_only,
    )


def _vocals_rel(config: ProjectConfig) -> str:
    """Return the configured relative vocals path or the default when unset (instrumental)."""
    raw = config.inputs.vocals
    return raw if raw else DEFAULT_VOCALS_REL


def _lyrics_rel(config: ProjectConfig) -> str:
    """Return the configured relative lyrics path or the default when unset (instrumental)."""
    raw = config.inputs.lyrics
    return raw if raw else DEFAULT_LYRICS_REL


def _enforce_single_comfy_concurrency(config: ProjectConfig) -> None:
    """Force ``comfy.max_concurrency`` to 1 (single-endpoint ComfyUI only)."""
    config.comfy.max_concurrency = ENFORCED_COMFY_MAX_CONCURRENCY


# Circular vocal shifts (seconds) for SyncNet decoy scoring: each clears the 0.25 s lag window.
LIPSYNC_DECOY_SHIFTS: tuple[float, ...] = (0.6, 0.9, 1.2, 1.5)
# Accessed by name: mvdirector releases before decoy scoring do not have the field.
_DECOY_SHIFTS_FIELD = "lipsync_decoy_shifts"


def lipsync_decoys_supported() -> bool:
    """True when the installed mvdirector has ``qc.video.lipsync_decoy_shifts`` (decoy scoring)."""
    return _DECOY_SHIFTS_FIELD in VideoQCConfig.model_fields


def _apply_lipsync_gating(config: ProjectConfig) -> None:
    """Set how lip-sync QC gates a take for the project's backend.

    - MediaPipe: advisory, no decoys. Its mouth-vs-loudness score does not separate in-sync from
      out-of-sync singing (on 55 singing takes of one music video, each take's own vocal ranked at
      chance against the other shots' vocals), so blocking on it burned retries and turned good
      singing takes into silent fallbacks.
    - SyncNet with decoy scoring (mvdirector with ``lipsync_decoy_shifts``): advisory, with decoys
      on (only shifts longer than ``lipsync_max_lag_seconds``). A take is flagged for review
      unless its real vocal beats the same vocal shifted out of time. On that project the rule
      passed 75% of right vocals and 29% of wrong ones, against 76% of wrong ones at the plain
      0.40 threshold, but it is unproven enough that a flag costs a review, not a re-render. A
      non-empty ``lipsync_decoy_shifts`` already saved is kept.
    - SyncNet on an mvdirector without decoy scoring: blocks at ``lipsync_min``, as before.
    """
    video = config.qc.video
    syncnet = config.qc.lipsync_backend == "stable_syncnet"
    if not lipsync_decoys_supported():
        video.lipsync_blocking = syncnet
        return
    if syncnet:
        if not getattr(video, _DECOY_SHIFTS_FIELD):
            # mvdirector rejects a shift inside the lag window when it loads project.yaml, and
            # setattr skips that check, so a project with a raised lag keeps only the larger ones.
            setattr(
                video,
                _DECOY_SHIFTS_FIELD,
                [s for s in LIPSYNC_DECOY_SHIFTS if s > video.lipsync_max_lag_seconds],
            )
    else:
        setattr(video, _DECOY_SHIFTS_FIELD, [])
    video.lipsync_blocking = False


def syncnet_available() -> bool:
    """True when PyTorch is installed, so mvdirector's StableSyncNet scorer can load."""
    return importlib.util.find_spec("torch") is not None


def default_lipsync_backend() -> Literal["mediapipe", "stable_syncnet"]:
    """Lip-sync QC backend for new Live projects: SyncNet when PyTorch is installed.

    On the same 55 singing takes, SyncNet ranked each take's own vocal above other shots' vocals
    at a 0.82 mean rank percentile; MediaPipe's mouth-vs-loudness score ranked it at chance.
    """
    return "stable_syncnet" if syncnet_available() else "mediapipe"


def _apply_runtime_lipsync_backend(
    config: ProjectConfig, *, project_root: Path | None = None
) -> None:
    """Run a SyncNet project on MediaPipe when PyTorch is missing, instead of failing the run."""
    if config.qc.lipsync_backend == "stable_syncnet" and not syncnet_available():
        logger.warning(
            "qc.lipsync_backend is stable_syncnet but PyTorch is not installed; using MediaPipe "
            "lip-sync QC for this run. Install the backend with the 'syncnet' extra to use SyncNet."
        )
        config.qc.lipsync_backend = "mediapipe"
    _apply_lipsync_gating(config)

    # Auto-enable per-shot SyncNet lag compensation at assembly when StableSyncNet is active.
    # StableSyncNet confidence is best_sim - median_sim in [0.0, 1.0] (VideoQCConfig le=1.0).
    if config.qc.lipsync_backend == "stable_syncnet" and hasattr(
        config.video, "sync_delay_compensation"
    ):
        config.video.sync_delay_compensation = True
        if (
            hasattr(config.qc.video, "lipsync_min_confidence")
            and config.qc.video.lipsync_min_confidence == 0.0
        ):
            config.qc.video.lipsync_min_confidence = 0.2

    # Apply the lip-sync workflow's declared audio-VAE front-crop offset when the user has not
    # set a custom one.
    if (
        hasattr(config.video, "audio_vae_offset_seconds")
        and config.video.audio_vae_offset_seconds == 0.0
    ):
        offset = (
            _declared_profile_value(
                project_root, config, "lipsync", "temporal", "audio_vae_offset_seconds"
            )
            if project_root is not None
            else None
        )
        if not isinstance(offset, (int, float)):
            offset = _compat_legacy.legacy_audio_vae_offset(
                str(config.comfy.workflows.get("lipsync") or "")
            )
        if isinstance(offset, (int, float)) and -0.25 <= offset <= 0.25 and offset != 0.0:
            config.video.audio_vae_offset_seconds = float(offset)


def _effective_comfy_max_concurrency(project: Project) -> int:
    """Return ``ENFORCED_COMFY_MAX_CONCURRENCY`` in OSS, or the scoper's value when registered."""
    if get_extensions().project_scoper is None:
        return ENFORCED_COMFY_MAX_CONCURRENCY
    raw = project.config.comfy.max_concurrency
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < ENFORCED_COMFY_MAX_CONCURRENCY:
        return ENFORCED_COMFY_MAX_CONCURRENCY
    return raw


class _HeaderInjectingTransport(httpx.BaseTransport):
    """Wrap an httpx transport to attach Studio ComfyUI auth headers when missing."""

    def __init__(self, extra_headers: Mapping[str, str]) -> None:
        self._inner = httpx.HTTPTransport()
        self._extra_headers = dict(extra_headers)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        existing_lower = {k.lower() for k in request.headers}
        for key, value in self._extra_headers.items():
            if key.lower() not in existing_lower:
                request.headers[key] = value
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


def _official_llm_origin(provider: str) -> tuple[str, str, int] | None:
    meta = _llm_metadata(provider)
    return meta.official_origin if meta is not None else None


def _stored_llm_urls_for_provider(
    stored: studio_settings.StudioSettings,
    provider: str,
) -> tuple[str, ...]:
    """Return configured Studio ``*_base_url`` entries paired with ``provider``."""
    slots = (
        (stored.llm_provider, stored.llm_base_url),
        (stored.qc_llm_provider, stored.qc_llm_base_url),
        (stored.audio_llm_provider, stored.audio_llm_base_url),
    )
    return tuple(url for prov, url in slots if prov == provider and url and url.strip())


def _same_studio_comfy_origin(
    stored: studio_settings.StudioSettings,
    target_url: str | None,
    *,
    is_override: bool = False,
) -> bool:
    """True when ``target_url`` is allowed to receive stored Studio media credentials."""
    media_url = stored.active_media_base_url()
    if is_override:
        return studio_settings.same_url_origin(target_url, media_url)
    if not media_url:
        return _is_loopback_url(target_url)
    return studio_settings.same_url_origin(target_url, media_url)


def _studio_comfy_headers_for_url(
    stored: studio_settings.StudioSettings,
    target_url: str | None,
    *,
    is_override: bool = False,
) -> dict[str, str]:
    """Return stored Studio media auth headers only when ``target_url`` matches its origin."""
    if not _same_studio_comfy_origin(stored, target_url, is_override=is_override):
        return {}
    return studio_settings.build_media_headers(stored)


def _same_studio_llm_origin(
    stored: studio_settings.StudioSettings,
    base_url: str | None,
    *,
    provider: str = "",
    is_override: bool = False,
) -> bool:
    """True when ``base_url`` may receive stored Studio LLM credentials for ``provider``."""
    if not base_url or not base_url.strip():
        return True
    stored_urls = _stored_llm_urls_for_provider(stored, provider)
    official = _official_llm_origin(provider)
    if official is not None:
        if studio_settings.url_origin(base_url) == official:
            return True
        return any(
            studio_settings.same_url_origin(base_url, candidate) for candidate in stored_urls
        )
    if not stored_urls:
        return not is_override
    return any(studio_settings.same_url_origin(base_url, candidate) for candidate in stored_urls)


def _validate_project_llm_base_url(
    provider: str,
    raw_url: str,
    stored: studio_settings.StudioSettings,
) -> str:
    """Validate a project-level LLM ``base_url`` and prevent cloud API key exfiltration."""
    validated = studio_settings.validate_llm_base_url(raw_url)
    if _official_llm_origin(provider) is not None and not _same_studio_llm_origin(
        stored, validated, provider=provider, is_override=True
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Custom base_url for '{provider}' must match the official API endpoint or the "
                "URL configured in Studio Settings; use a custom endpoint adapter instead."
            ),
        )
    return validated


@contextmanager
def _apply_studio_runtime_credentials(project: Project, *, demo_mode: bool) -> Iterator[Project]:
    """Inject studio-wide ComfyUI auth/keys and LLM defaults in-memory for Live Mode runs."""
    orig_max_concurrency = project.config.comfy.max_concurrency
    orig_lipsync_blocking = project.config.qc.video.lipsync_blocking
    orig_lipsync_backend = project.config.qc.lipsync_backend
    orig_decoy_shifts = list(getattr(project.config.qc.video, _DECOY_SHIFTS_FIELD, []))
    has_sync_delay = hasattr(project.config.video, "sync_delay_compensation")
    orig_sync_delay = getattr(project.config.video, "sync_delay_compensation", False)
    has_min_conf = hasattr(project.config.qc.video, "lipsync_min_confidence")
    orig_min_conf = getattr(project.config.qc.video, "lipsync_min_confidence", 0.0)
    has_vae_offset = hasattr(project.config.video, "audio_vae_offset_seconds")
    orig_vae_offset = getattr(project.config.video, "audio_vae_offset_seconds", 0.0)
    _enforce_single_comfy_concurrency(project.config)
    if demo_mode:
        # Demo Mode must never invoke external LLMs (neither primary, split Vision QC, nor audio).
        orig_llm_enabled = project.config.llm.enabled
        orig_qc_llm = project.config.qc.llm
        orig_vision_enabled = project.config.qc.vision_enabled
        orig_audio_listen = project.config.planning.audio_listen
        orig_audio_llm = project.config.planning.audio_llm
        project.config.llm.enabled = False
        project.config.qc.llm = None
        project.config.qc.vision_enabled = False
        project.config.planning.audio_listen = "never"
        project.config.planning.audio_llm = None
        try:
            yield project
        finally:
            project.config.comfy.max_concurrency = orig_max_concurrency
            project.config.llm.enabled = orig_llm_enabled
            project.config.qc.llm = orig_qc_llm
            project.config.qc.vision_enabled = orig_vision_enabled
            project.config.planning.audio_listen = orig_audio_listen
            project.config.planning.audio_llm = orig_audio_llm
        return
    stored = studio_settings.load_studio_settings()
    orig_headers = dict(project.config.comfy.headers)
    orig_comfy_org = project.config.comfy.api_key_comfy_org
    orig_api_key_env = project.config.llm.api_key_env
    orig_llm_base_url = project.config.llm.base_url
    orig_qc_api_key_env = project.config.qc.llm.api_key_env if project.config.qc.llm else None
    orig_audio_api_key_env = (
        project.config.planning.audio_llm.api_key_env if project.config.planning.audio_llm else None
    )
    orig_whisper_model = project.config.prepare.whisper_model
    try:
        same_comfy_origin = _same_studio_comfy_origin(stored, project.config.comfy.base_url)
        studio_headers = _studio_comfy_headers_for_url(stored, project.config.comfy.base_url)
        for key, value in studio_headers.items():
            if not any(
                existing.lower() == key.lower() for existing in project.config.comfy.headers
            ):
                project.config.comfy.headers[key] = value
        cloud_api_key = stored.active_media_secret("cloud_api_key")
        if same_comfy_origin and not project.config.comfy.api_key_comfy_org and cloud_api_key:
            project.config.comfy.api_key_comfy_org = cloud_api_key
        for llm_cfg in (
            project.config.llm,
            project.config.qc.llm,
            project.config.planning.audio_llm,
        ):
            if llm_cfg is None or llm_cfg.api_key_env:
                continue
            meta = _llm_metadata(llm_cfg.provider)
            secret_info = _llm_secret_field(llm_cfg.provider)
            if (
                meta is not None
                and meta.requires_base_url
                and secret_info is not None
                and stored.get_secret(llm_cfg.provider, secret_info[0])
                and _same_studio_llm_origin(
                    stored, llm_cfg.base_url, provider=llm_cfg.provider, is_override=False
                )
            ):
                llm_cfg.api_key_env = secret_info[1]
        if (
            not project.config.llm.base_url
            and stored.llm_base_url
            and project.config.llm.provider == stored.llm_provider
        ):
            project.config.llm.base_url = stored.llm_base_url
        transcription_model = stored.active_transcription_model()
        if transcription_model:
            project.config.prepare.whisper_model = transcription_model
        # Projects created before MediaPipe went advisory still store lipsync_blocking: true, and
        # a SyncNet project opened on a host without PyTorch runs on MediaPipe instead of failing.
        _apply_runtime_lipsync_backend(project.config, project_root=project.root)
        yield project
    finally:
        project.config.comfy.max_concurrency = orig_max_concurrency
        project.config.qc.video.lipsync_blocking = orig_lipsync_blocking
        project.config.qc.lipsync_backend = orig_lipsync_backend
        if lipsync_decoys_supported():
            setattr(project.config.qc.video, _DECOY_SHIFTS_FIELD, orig_decoy_shifts)
        if has_sync_delay:
            project.config.video.sync_delay_compensation = orig_sync_delay
        if has_min_conf:
            project.config.qc.video.lipsync_min_confidence = orig_min_conf
        if has_vae_offset:
            project.config.video.audio_vae_offset_seconds = orig_vae_offset
        project.config.comfy.headers = orig_headers
        project.config.comfy.api_key_comfy_org = orig_comfy_org
        project.config.llm.api_key_env = orig_api_key_env
        project.config.llm.base_url = orig_llm_base_url
        project.config.prepare.whisper_model = orig_whisper_model
        if project.config.qc.llm is not None:
            project.config.qc.llm.api_key_env = orig_qc_api_key_env
        if project.config.planning.audio_llm is not None:
            project.config.planning.audio_llm.api_key_env = orig_audio_api_key_env


#: Spacing between re-rolled candidate seed ranges. mvdirector derives each candidate's seed as
#: ``config.seed`` + a per-character/state/scene offset (well under this) + the candidate index.
_CANDIDATE_REROLL_STRIDE = 10_000
_CANDIDATE_REROLL_SLOTS = 100_000
#: Upper bound on rerolled base seeds so ``seed + offset`` always stays < 2**31 (signed 32-bit).
_CANDIDATE_SEED_LIMIT = (2**31) - _CANDIDATE_REROLL_STRIDE


@contextmanager
def _fresh_candidate_seeds(project: Project) -> Iterator[None]:
    """Give one "generate candidates" request its own seed range; restore ``config.seed`` after.

    mvdirector seeds candidate batches deterministically from ``config.seed``. Without this,
    clicking generate again for the same character outfit, set, or turnaround re-sends identical
    ComfyUI jobs, ComfyUI answers from its cache, and the "new" candidates are byte-for-byte
    the previous ones (including the sheet the user just locked from them). Only the in-memory
    config changes; project.yaml keeps the user's seed.
    """
    original = project.config.seed
    offset = _CANDIDATE_REROLL_STRIDE * (1 + secrets.randbelow(_CANDIDATE_REROLL_SLOTS))
    project.config.seed = (original + offset) % _CANDIDATE_SEED_LIMIT
    try:
        yield
    finally:
        project.config.seed = original


@contextmanager
def scoped_project(project: Project, op: OperationContext) -> Iterator[Project]:
    """Enter ``execution_hook.operation_scope`` and optional ``project_scoper.scope``."""
    ext = get_extensions()
    with (
        ext.execution_hook.operation_scope(op),
        _apply_studio_runtime_credentials(project, demo_mode=op.demo_mode) as authed,
    ):
        if ext.project_scoper is not None:
            with ext.project_scoper.scope(authed, op) as scoped:
                yield scoped
        else:
            yield authed


def _write_project_config(
    root: Path,
    config: ProjectConfig,
    *,
    explicit_comfy_url: bool = False,
    explicit_llm_base_url: bool = False,
) -> None:
    cfg_path = root / CONFIG_FILENAME
    preserved_base_url: str | None = None
    preserved_headers: dict[str, str] = {}
    preserved_llm_base_url: str | None = None
    preserved_qc_llm_base_url: str | None = None
    preserved_audio_llm_base_url: str | None = None
    if cfg_path.is_file():
        try:
            existing_raw = safe_load_yaml(cfg_path.read_text(encoding="utf-8"))
            if isinstance(existing_raw, dict):
                raw_comfy = existing_raw.get("comfy")
                if isinstance(raw_comfy, dict):
                    raw_url = raw_comfy.get("base_url")
                    if not explicit_comfy_url and isinstance(raw_url, str) and "${" in raw_url:
                        preserved_base_url = raw_url
                    raw_headers = raw_comfy.get("headers")
                    if isinstance(raw_headers, dict):
                        for k, v in raw_headers.items():
                            if isinstance(k, str) and isinstance(v, str) and "${" in v:
                                preserved_headers[k] = v
                if not explicit_llm_base_url:
                    raw_llm = existing_raw.get("llm")
                    if isinstance(raw_llm, dict):
                        u = raw_llm.get("base_url")
                        if isinstance(u, str) and "${" in u:
                            preserved_llm_base_url = u
                    raw_qc = existing_raw.get("qc")
                    if isinstance(raw_qc, dict) and isinstance(raw_qc.get("llm"), dict):
                        u = raw_qc["llm"].get("base_url")
                        if isinstance(u, str) and "${" in u:
                            preserved_qc_llm_base_url = u
                    raw_planning = existing_raw.get("planning")
                    if isinstance(raw_planning, dict) and isinstance(
                        raw_planning.get("audio_llm"), dict
                    ):
                        u = raw_planning["audio_llm"].get("base_url")
                        if isinstance(u, str) and "${" in u:
                            preserved_audio_llm_base_url = u
        except (OSError, UnicodeDecodeError, yaml.YAMLError, RecursionError):
            preserved_base_url = None
            preserved_headers = {}

    _enforce_single_comfy_concurrency(config)
    dumped = config.model_dump(mode="json")
    try:
        ProjectConfig.model_validate(
            dumped,
            context={"environ": merged_project_environ(root)},
        )
    except ValidationError as exc:
        msg = "; ".join(err.get("msg", str(err)) for err in exc.errors())
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=redact_data_paths(f"Invalid project configuration: {msg}"),
        ) from exc
    if isinstance(dumped.get("comfy"), dict):
        if preserved_base_url is not None:
            dumped["comfy"]["base_url"] = preserved_base_url
        if preserved_headers:
            headers = dumped["comfy"].get("headers")
            if not isinstance(headers, dict):
                headers = {}
                dumped["comfy"]["headers"] = headers
            for k, v in preserved_headers.items():
                headers[k] = v
    if preserved_llm_base_url is not None and isinstance(dumped.get("llm"), dict):
        dumped["llm"]["base_url"] = preserved_llm_base_url
    if (
        preserved_qc_llm_base_url is not None
        and isinstance(dumped.get("qc"), dict)
        and isinstance(dumped["qc"].get("llm"), dict)
    ):
        dumped["qc"]["llm"]["base_url"] = preserved_qc_llm_base_url
    if (
        preserved_audio_llm_base_url is not None
        and isinstance(dumped.get("planning"), dict)
        and isinstance(dumped["planning"].get("audio_llm"), dict)
    ):
        dumped["planning"]["audio_llm"]["base_url"] = preserved_audio_llm_base_url
    text = yaml.safe_dump(dumped, sort_keys=False)
    atomic_write(cfg_path, text)


def _install_demo_qc_wrappers() -> None:
    """Install thread/context-isolated wrappers around qc_factory analyzers once."""
    global _QC_PATCH_INSTALLED
    if _QC_PATCH_INSTALLED:
        return
    with _QC_PATCH_LOCK:
        if _QC_PATCH_INSTALLED:
            return

        def _wrap(orig_cls: type[Any]) -> type[Any]:
            class _GuardedAnalyzer(orig_cls):  # type: ignore[valid-type,misc]
                def __new__(cls, *args: Any, **kwargs: Any) -> Any:
                    if _DEMO_QC_ACTIVE.get():
                        raise DependencyMissing("Skipped in Demo Mode (synthetic media)")
                    return super().__new__(cls)

            _GuardedAnalyzer.__name__ = orig_cls.__name__
            return _GuardedAnalyzer

        qc_factory.MediaPipeFaceAnalyzer = _wrap(qc_factory.MediaPipeFaceAnalyzer)  # type: ignore[misc,assignment]
        qc_factory.MediaPipeMouthTracker = _wrap(qc_factory.MediaPipeMouthTracker)  # type: ignore[misc,assignment]
        qc_factory.InsightFaceAnalyzer = _wrap(qc_factory.InsightFaceAnalyzer)  # type: ignore[misc,assignment]
        qc_factory.StableSyncNetScorer = _wrap(qc_factory.StableSyncNetScorer)  # type: ignore[misc,assignment]
        _QC_PATCH_INSTALLED = True


@contextmanager
def _demo_qc_context(demo_mode: bool) -> Iterator[None]:
    """In demo mode, skip face/mouth hardware analyzers using a thread-local ContextVar."""
    if not demo_mode:
        yield
        return
    _install_demo_qc_wrappers()
    token = _DEMO_QC_ACTIVE.set(True)
    try:
        yield
    finally:
        _DEMO_QC_ACTIVE.reset(token)


def _resolver_accepts_shot_class(resolve_fn: Callable[..., Any]) -> bool:
    """Return True when ``resolve_fn`` accepts a ``shot_class`` keyword argument."""
    try:
        params = inspect.signature(resolve_fn).parameters
    except (TypeError, ValueError):
        return False
    if "shot_class" in params:
        return params["shot_class"].kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _classify_video_shot_class(
    manifest: Manifest,
    *,
    shot_ids: Sequence[str] | None = None,
    draft: bool = False,
    canary: bool = False,
    opening_seconds: float | None = None,
) -> str | None:
    """Infer a coarse routing shot class for ``ComfyProviderResolver.resolve``."""
    if shot_ids:
        wanted = set(shot_ids)
        target_shots = [s for s in manifest.shots if s.id in wanted]
    else:
        target_shots = list(manifest.shots)
    if not target_shots:
        return "draft" if draft else None
    if any(bool(getattr(s, "driving_video", None)) for s in target_shots):
        return "driving_video"
    if canary:
        return "hero"
    if draft:
        return "draft"
    if all(s.type is ShotType.BROLL for s in target_shots):
        return "broll"
    if opening_seconds is not None and all(
        s.is_opening_at(opening_seconds) or getattr(s, "workflow_class", "") == "hero"
        for s in target_shots
    ):
        return "hero"
    if all(getattr(s, "workflow_class", "") == "hero" for s in target_shots):
        return "hero"
    return None


def _comfy_provider(
    project_id: str,
    project: Project,
    *,
    demo_mode: bool,
    workload: WorkloadKind,
    shot_ids: list[str] | None = None,
    shot_class: str | None = None,
) -> ComfyEndpointProvider:
    active_ctx = current_request_context()
    resolve_fn = get_extensions().comfy_provider_resolver.resolve
    resolve_kwargs: dict[str, Any] = {
        "demo_mode": demo_mode,
        "workload": workload,
        "shot_ids": shot_ids,
        "ctx": active_ctx,
    }
    if _resolver_accepts_shot_class(resolve_fn):
        resolve_kwargs["shot_class"] = shot_class
    resolved = resolve_fn(project_id, project, **resolve_kwargs)
    if resolved is None:
        media_adapter = _media_engine_adapter()
        resolve_provider_fn = getattr(media_adapter, "resolve_provider", None)
        if callable(resolve_provider_fn):
            resolved = resolve_provider_fn(demo_mode=demo_mode)
    return _wrap_progress_comfy_provider(
        project_id,
        resolved or StaticComfyProvider(),
        ctx=active_ctx,
        shot_id=(shot_ids[0] if shot_ids and len(shot_ids) == 1 else None),
    )


resolve_comfy_provider = _comfy_provider


def get_project_row(project_id: str) -> dict[str, Any]:
    safe_proj = _require_safe_id(project_id, "project id")
    row = get_extensions().metadata_store.get_project(safe_proj, current_request_context())
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project '{project_id}' not found.",
        )
    return row


def _save_project_meta(
    project_id: str,
    *,
    title: str | None = None,
    mode: ProjectMode | None = None,
    stage: str | None = None,
    music_style: str | None = None,
    director_guidance: str | None = None,
    exclusions: Sequence[str] | None = None,
    demo_mode: bool | None = None,
    prompts_approved: bool | None = None,
    video_prompts_approved: bool | None = None,
    still_approvals: dict[str, str] | None = None,
    video_approvals: dict[str, str] | None = None,
    last_events: list[dict[str, Any]] | None = None,
    assembled_video_path: str | None = None,
    clear_final_render: bool = False,
) -> dict[str, Any]:
    ctx = current_request_context()
    meta = get_project_row(project_id)
    old_stage = str(meta["stage"])
    now = _utc_now_ms()
    new_stage = stage if stage is not None else old_stage
    fields: dict[str, Any] = {
        "stage": new_stage,
        "music_style": music_style if music_style is not None else meta["music_style"],
        "director_guidance": (
            director_guidance if director_guidance is not None else meta["director_guidance"]
        ),
        "demo_mode": demo_mode if demo_mode is not None else meta["demo_mode"],
        "prompts_approved": (
            prompts_approved if prompts_approved is not None else meta["prompts_approved"]
        ),
        "video_prompts_approved": (
            video_prompts_approved
            if video_prompts_approved is not None
            else meta["video_prompts_approved"]
        ),
        "still_approvals": (
            still_approvals if still_approvals is not None else meta["still_approvals"]
        ),
        "video_approvals": (
            video_approvals if video_approvals is not None else meta["video_approvals"]
        ),
        "last_events": last_events if last_events is not None else meta["last_events"],
        "assembled_video_path": (
            assembled_video_path
            if assembled_video_path is not None
            else meta["assembled_video_path"]
        ),
        "updated_at": now,
    }
    if title is not None:
        fields["title"] = title
    if mode is not None and "mode" in meta:
        fields["mode"] = mode.value
    if exclusions is not None and "exclusions" in meta:
        fields["exclusions"] = normalize_exclusions(list(exclusions))
    if clear_final_render:
        fields["final_render"] = None
    updated = get_extensions().metadata_store.update_project(project_id, fields, ctx)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project '{project_id}' not found.",
        )
    if new_stage != old_stage:
        _notify_stage_transition(project_id, old_stage, new_stage, ctx)
    return updated


def _apply_mix_config_update(config: ProjectConfig, patch: MixConfigUpdate | None) -> bool:
    """Apply partial MixConfig updates and validate invariants (xfade_seconds < clip_seconds/2)."""
    if patch is None:
        return False
    raw = config.mix.model_dump(mode="json")
    patch_data = patch.model_dump(exclude_none=True)
    if not patch_data:
        return False
    hud_patch = patch_data.pop("hud", None)
    raw.update(patch_data)
    if isinstance(hud_patch, dict) and isinstance(raw.get("hud"), dict):
        raw["hud"].update(hud_patch)
    try:
        validated = MixConfig.model_validate(raw)
    except ValidationError as exc:
        msg = "; ".join(err.get("msg", str(err)) for err in exc.errors())
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg) from exc
    if validated == config.mix:
        return False
    config.mix = validated
    if config.mode is ProjectMode.MIX:
        config.video.max_clip_seconds = max(config.video.max_clip_seconds, config.mix.clip_seconds)
    return True


def create_project(
    title: str,
    music_style: str = "",
    director_guidance: str = "",
    exclusions: Sequence[str] = (),
    demo_mode: bool = True,
    mode: ProjectMode = ProjectMode.STANDARD,
    video_style: VideoStyle = VideoStyle.LIPSYNC,
) -> ProjectDetail:
    cleaned_title = title.strip()
    if not cleaned_title:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project title cannot be blank.",
        )
    try:
        from songfilm_api.schemas import _reject_title_control_chars

        _reject_title_control_chars(cleaned_title)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    cleaned_exclusions = normalize_exclusions(list(exclusions))
    ctx = current_request_context()
    ext = get_extensions()
    ext.execution_hook.check_policy(
        "create_project",
        {
            "title": cleaned_title,
            "demo_mode": demo_mode,
            "mode": mode.value,
            "video_style": video_style.value,
        },
        ctx,
    )
    project_id = f"proj_{uuid.uuid4().hex[:12]}"
    root = _project_root(project_id)
    root.parent.mkdir(parents=True, exist_ok=True)

    try:
        mvd_api.init_project(root, mode=mode)
        demo_workflows = ensure_demo_workflows(root)

        project = open_project(project_id)
        config = project.config
        config.title = cleaned_title
        config.mode = mode
        config.planning.video_style = video_style
        config.inputs.exclusions = cleaned_exclusions
        has_studio_comfy_url = False
        if mode is ProjectMode.MIX:
            # Leave inputs.tracklist unset until the user uploads/edits one or loads sample
            # mix inputs, so uploading standalone mix audio defaults to automatic segmentation.
            starter_tracklist = root / "inputs" / "tracklist.json"
            starter_tracklist.unlink(missing_ok=True)
            config.inputs.tracklist = None
            config.video.max_clip_seconds = max(STUDIO_MAX_CLIP_SECONDS, config.mix.clip_seconds)
        else:
            config.video.max_clip_seconds = STUDIO_MAX_CLIP_SECONDS
        # Clear the CLI starter lyrics placeholder (every mode) so untouched web projects never
        # leak scaffold instructions into audio analysis or LLM direction.
        starter_lyrics = root / "inputs" / "lyrics.txt"
        if (
            starter_lyrics.is_file()
            and not starter_lyrics.is_symlink()
            and _is_placeholder_lyrics(_read_optional_text(starter_lyrics) or "")
        ):
            starter_lyrics.write_text("", encoding="utf-8")
        if demo_mode:
            config.comfy.workflows = demo_workflows
            config.qc.on_missing_dependency = "skip"
            config.llm.enabled = False
            config.comfy.poll_interval = 0.0
        else:
            stored = studio_settings.load_studio_settings()
            _seed_studio_workflows(root)
            config.comfy.workflows = live_workflows_map()
            config.qc.face_backend = "mediapipe"
            config.qc.lipsync_backend = default_lipsync_backend()
            _apply_lipsync_gating(config)
            config.qc.on_missing_dependency = "fail"
            config.llm.enabled = True
            config.comfy.poll_interval = LIVE_POLL_INTERVAL_SECONDS
            media_base_url = stored.active_media_base_url()
            if media_base_url:
                config.comfy.base_url = _validate_comfy_url(media_base_url)
                has_studio_comfy_url = True
            if stored.llm_provider:
                config.llm.provider = stored.llm_provider  # type: ignore[assignment]
            if stored.llm_model:
                config.llm.model = stored.llm_model
            if stored.llm_base_url:
                config.llm.base_url = stored.llm_base_url
            config.llm.stream = bool(stored.llm_stream)
            _apply_studio_aux_llms(config, stored)
            # After the Studio provider is applied, so a hosted LLM isn't held to the local cap.
            _apply_llm_batch_size(config)
            _apply_workflow_size_grid(root, config)
        _write_project_config(root, config, explicit_comfy_url=has_studio_comfy_url)

        project.write_text(
            config.inputs.style,
            style_refs.compose_style_document(
                music_style, director_guidance, exclusions=cleaned_exclusions
            ),
        )
        project.storage.push()

        now = _utc_now_ms()
        ext.metadata_store.create_project(
            {
                "id": project_id,
                "title": cleaned_title,
                "mode": mode.value,
                "music_style": music_style.strip(),
                "director_guidance": director_guidance.strip(),
                "exclusions": cleaned_exclusions,
                "demo_mode": demo_mode,
                "stage": "inputs",
                "prompts_approved": False,
                "video_prompts_approved": False,
                "still_approvals": {},
                "video_approvals": {},
                "last_events": [],
                "assembled_video_path": None,
                "created_at": now,
                "updated_at": now,
            },
            ctx,
        )
    except Exception:
        ext.workspace_provider.delete_workspace(project_id, ctx)
        raise
    return build_project_detail(project_id)


_CacheT = TypeVar("_CacheT")
_VALID_PROJECT_MODES = frozenset((ProjectMode.STANDARD.value, ProjectMode.MIX.value))


class _StatCache(Generic[_CacheT]):
    """Bounded, thread-safe LRU cache keyed by regular file (path, ino, mtime_ns, size)."""

    def __init__(self, max_entries: int = 4096) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, int, int, int], _CacheT] = OrderedDict()

    def get_or_load(
        self, path: Path, loader: Callable[[Path], _CacheT], default: _CacheT
    ) -> _CacheT:
        try:
            st = path.lstat()
        except OSError:
            return default
        if not stat.S_ISREG(st.st_mode):
            return default
        key = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
                return self._entries[key]
        try:
            value = loader(path)
        except OSError:
            return default
        with self._lock:
            self._entries[key] = value
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return value

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_PROJECT_MODE_CACHE: _StatCache[ProjectMode | None] = _StatCache()
_MANIFEST_SUMMARY_CACHE: _StatCache[tuple[int, int, ProjectMode | None]] = _StatCache()


def _parse_project_mode_value(raw: Any) -> ProjectMode | None:
    if isinstance(raw, ProjectMode):
        return raw
    if isinstance(raw, str) and raw in _VALID_PROJECT_MODES:
        return ProjectMode(raw)
    return None


def _load_project_mode_from_yaml(cfg_path: Path) -> ProjectMode | None:
    try:
        raw_cfg = safe_load_yaml(cfg_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError, yaml.YAMLError, RecursionError):
        return None
    if isinstance(raw_cfg, dict):
        return _parse_project_mode_value(raw_cfg.get("mode"))
    return None


def _load_manifest_summary(manifest_path: Path) -> tuple[int, int, ProjectMode | None]:
    try:
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError):
        return (0, 0, None)
    if not isinstance(raw_manifest, dict):
        return (0, 0, None)
    shots = raw_manifest.get("shots")
    chapters = raw_manifest.get("chapters")
    shot_count = len(shots) if isinstance(shots, list) else 0
    chapter_count = len(chapters) if isinstance(chapters, list) else 0
    manifest_mode = _parse_project_mode_value(raw_manifest.get("mode"))
    return (shot_count, chapter_count, manifest_mode)


def list_projects() -> list[ProjectSummary]:
    ctx = current_request_context()
    metas = get_extensions().metadata_store.list_projects(ctx)
    summaries: list[ProjectSummary] = []
    for meta in metas:
        explicit_shot_count = meta.get("shot_count")
        shot_count = (
            explicit_shot_count
            if isinstance(explicit_shot_count, int)
            else len(meta["still_approvals"])
        )
        proj_mode = _parse_project_mode_value(meta.get("mode"))
        root = _project_root(meta["id"])
        if proj_mode is None:
            proj_mode = _PROJECT_MODE_CACHE.get_or_load(
                root / CONFIG_FILENAME, _load_project_mode_from_yaml, None
            )
        manifest_shots, chapter_count, manifest_mode = _MANIFEST_SUMMARY_CACHE.get_or_load(
            root / "manifest.json", _load_manifest_summary, (0, 0, None)
        )
        if shot_count == 0 and manifest_shots > 0:
            shot_count = manifest_shots
        if proj_mode is None:
            proj_mode = manifest_mode or ProjectMode.STANDARD
        final_render_raw = meta.get("final_render")
        final_render_status = (
            final_render_raw.get("status") if isinstance(final_render_raw, dict) else None
        )
        autopilot_raw = meta.get("autopilot")
        autopilot_status = autopilot_raw.get("status") if isinstance(autopilot_raw, dict) else None
        summaries.append(
            ProjectSummary(
                id=meta["id"],
                title=meta["title"],
                mode=proj_mode,
                music_style=meta["music_style"],
                director_guidance=meta["director_guidance"],
                demo_mode=meta["demo_mode"],
                stage=meta["stage"],
                prompts_approved=meta["prompts_approved"],
                video_prompts_approved=meta["video_prompts_approved"],
                shot_count=shot_count,
                chapter_count=chapter_count,
                final_render_status=final_render_status,
                autopilot_status=autopilot_status,
                created_at=meta["created_at"],
                updated_at=meta["updated_at"],
            )
        )
    return summaries


@serialized
def rename_project(project_id: str, title: str) -> ProjectDetail:
    cleaned_title = title.strip()
    if not cleaned_title:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project title cannot be blank.",
        )
    try:
        from songfilm_api.schemas import _reject_title_control_chars

        _reject_title_control_chars(cleaned_title)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    ctx = current_request_context()
    get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "rename_project",
        {"project_id": project_id, "title": cleaned_title},
        ctx,
    )
    project = open_project(project_id)
    project.config.title = cleaned_title
    _write_project_config(_project_root(project_id), project.config)
    project.storage.push()
    _save_project_meta(project_id, title=cleaned_title)
    return build_project_detail(project_id)


@serialized
def delete_project(project_id: str) -> None:
    ctx = current_request_context()
    ext = get_extensions()
    meta = get_project_row(project_id)
    existing = meta.get("final_render")
    if isinstance(existing, dict) and existing.get("status") in ("queued", "running"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Wait for the offline final render to finish before deleting this project.",
        )
    existing_ap = meta.get("autopilot")
    if isinstance(existing_ap, dict) and existing_ap.get("status") in ("queued", "running"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Pause Autopilot before deleting this project.",
        )
    if _autopilot_worker_alive(project_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Autopilot is still finishing its current step. Try again in a moment.",
        )
    ext.execution_hook.check_policy(
        "delete_project",
        {"project_id": project_id},
        ctx,
    )
    ext.metadata_store.delete_project(project_id, ctx)
    root_path: Path | None = None
    with suppress(Exception):
        root_path = ext.workspace_provider.project_root(project_id, ctx)
    ext.workspace_provider.delete_workspace(project_id, ctx)
    ext.lock_provider.release_project(project_id, ctx)
    if root_path is not None:
        lock_key = (root_path / "refs" / "staged_portraits.lock").resolve()
        with _STAGED_PORTRAITS_THREAD_LOCKS_GUARD:
            _STAGED_PORTRAITS_THREAD_LOCKS.pop(lock_key, None)
    with _AUTOPILOT_LOCK:
        _AUTOPILOT_PAUSE_EVENTS.pop(project_id, None)
    with _LIVE_PROGRESS_LOCK:
        popped_entry = _LIVE_PROGRESS.pop(project_id, None)
        if popped_entry is not None:
            popped_entry["_closed"] = True
        popped_stack = _LIVE_PROGRESS_STACKS.pop(project_id, None)
        if popped_stack:
            for item in popped_stack:
                item["_closed"] = True
        _LAST_PLAN_MILESTONES.pop(project_id, None)
    with _ACTIVE_RUN_LOCK:
        _ACTIVE_RUN_CANCELS.pop(_active_run_key(project_id, ctx), None)


_SAFE_BINDINGS_FILENAME_RE = re.compile(r"^[A-Za-z0-9._\-]{1,120}\.bindings\.json$")
_MAX_BINDINGS_BYTES = 256 * 1024
_R2V_REFERENCE_PARAMS = (
    "reference_image",
    "reference_face",
    "reference_profile",
    "reference_three_quarter",
    "reference_image_2",
    "set_image",
)


def _validate_workflow_bindings_filename(project: Project, filename: str, label: str) -> str:
    """Validate a project workflow bindings filename inside ``workflows_dir`` (no symlinks)."""
    cleaned = filename.strip()
    if (
        not _SAFE_BINDINGS_FILENAME_RE.match(cleaned)
        or ".." in cleaned
        or cleaned.startswith("demo_")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label} workflow bindings filename: {filename!r}.",
        )
    wf_dir = project.path(project.config.comfy.workflows_dir)
    if wf_dir.is_symlink() or not wf_dir.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project workflows directory is invalid or symlinked.",
        )
    target = wf_dir / cleaned
    if target.is_symlink() or not target.is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Workflow bindings file '{cleaned}' was not found in the project's "
                "workflows folder."
            ),
        )
    try:
        resolved_root = project.root.resolve()
        resolved_dir = wf_dir.resolve()
        resolved_target = target.resolve()
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not resolve workflow bindings file '{cleaned}': {exc}",
        ) from exc
    if not resolved_dir.is_relative_to(resolved_root) or not resolved_target.is_relative_to(
        resolved_dir
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Workflow bindings file '{cleaned}' escapes the workflows directory.",
        )
    return cleaned


def _has_distinct_ref_target(
    tpl: WorkflowTemplate | None,
    param: str,
    *,
    exclude_param: str | None = None,
) -> bool:
    """Return True if ``tpl`` binds ``param`` to a target distinct from ``exclude_param``."""
    if tpl is None or not tpl.accepts(param):
        return False
    targets = {(t.node, t.field) for t in tpl.bindings.inputs.get(param, ())}
    if not targets:
        return False
    if exclude_param is None:
        return True
    excluded = {(t.node, t.field) for t in tpl.bindings.inputs.get(exclude_param, ())}
    return bool(targets - excluded)


def _read_bindings_inputs(
    project: Project, rel_name: str
) -> dict[str, set[tuple[str, str]]] | None:
    """Safely inspect a workflow bindings file's ``inputs`` mapping without ``.api.json``."""
    cleaned = rel_name.strip()
    if not _SAFE_BINDINGS_FILENAME_RE.match(cleaned) or ".." in cleaned:
        return None
    wf_dir = project.path(project.config.comfy.workflows_dir)
    path = wf_dir / cleaned
    if path.is_symlink() or not path.is_file():
        return None
    try:
        if not path.resolve().is_relative_to(wf_dir.resolve()):
            return None
        if path.stat().st_size > _MAX_BINDINGS_BYTES:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("inputs"), dict):
        return None
    parsed: dict[str, set[tuple[str, str]]] = {}
    for key, entries in raw["inputs"].items():
        if not isinstance(key, str) or not isinstance(entries, list):
            continue
        targets: set[tuple[str, str]] = set()
        for item in entries:
            if isinstance(item, dict):
                node = item.get("node")
                field_name = item.get("field")
                if isinstance(node, str) and isinstance(field_name, str):
                    targets.add((node, field_name))
        if targets:
            parsed[key] = targets
    return parsed


def _bindings_support_r2v(inputs: dict[str, set[tuple[str, str]]] | None) -> bool:
    if not inputs:
        return False
    excluded = inputs.get("image", set())
    for param in _R2V_REFERENCE_PARAMS:
        targets = inputs.get(param)
        if targets and (targets - excluded):
            return True
    return False


def _inspect_workflow_capabilities(project: Project) -> WorkflowCapabilitiesOut:
    """Detect R2V video, latent-refine upscale, and available workflows for a project."""
    workflows_map = project.config.comfy.workflows
    wf_dir = project.path(project.config.comfy.workflows_dir)
    available: list[str] = []
    if wf_dir.is_dir() and not wf_dir.is_symlink():
        for entry in sorted(wf_dir.iterdir()):
            if (
                not entry.is_symlink()
                and entry.is_file()
                and not entry.name.startswith("demo_")
                and ".." not in entry.name
                and _SAFE_BINDINGS_FILENAME_RE.match(entry.name)
            ):
                available.append(entry.name)

    lipsync_inputs = (
        _read_bindings_inputs(project, workflows_map["lipsync"])
        if "lipsync" in workflows_map
        else None
    )
    i2v_inputs = (
        _read_bindings_inputs(project, workflows_map["i2v"]) if "i2v" in workflows_map else None
    )

    upscale_configured = "upscale" in workflows_map
    upscale_ready = False
    upscale_latent_refine = False
    if upscale_configured:
        upscale_inputs = _read_bindings_inputs(project, workflows_map["upscale"])
        if upscale_inputs:
            upscale_latent_refine = any(
                k in upscale_inputs for k in ("audio", "image", "negative_prompt")
            )
        with suppress(MVDError):
            loaded = load_templates(project, ["upscale"])
            upscale_tpl = loaded.get("upscale")
            if upscale_tpl is not None:
                upscale_ready = True
                upscale_latent_refine = (
                    upscale_tpl.accepts("audio")
                    or upscale_tpl.accepts("image")
                    or upscale_tpl.accepts("negative_prompt")
                )

    return WorkflowCapabilitiesOut(
        r2v_lipsync=_bindings_support_r2v(lipsync_inputs),
        r2v_i2v=_bindings_support_r2v(i2v_inputs),
        upscale_configured=upscale_configured,
        upscale_ready=upscale_ready,
        upscale_latent_refine=upscale_latent_refine,
        available_workflows=available,
    )


def _preview_is_param_free(
    tpl: WorkflowTemplate,
    used_params: set[str],
    used_targets: set[tuple[str, str]],
    param: str,
) -> bool:
    if param in used_params or not tpl.accepts(param):
        return False
    targets = {(t.node, t.field) for t in tpl.bindings.inputs.get(param, ())}
    return bool(targets) and targets.isdisjoint(used_targets)


def _is_shot_user_owned(shot: Shot) -> bool:
    return bool(shot.raw_override is not None and shot.raw_override.bypass_structured_render)


def _prune_retry_override(
    asset: Any,
    *,
    clear_framing: bool = False,
    clear_face_visibility: bool = False,
    clear_plate: bool = False,
    clear_unbind_props: bool = False,
    clear_camera_move: bool = False,
) -> bool:
    """Clear conflicting fields on ``asset.retry_override`` (dropping empty overrides to None)."""
    ov = getattr(asset, "retry_override", None)
    if ov is None:
        return False
    updates: dict[str, Any] = {}
    if clear_framing and ov.framing is not None:
        updates["framing"] = None
    if clear_face_visibility and ov.face_visibility is not None:
        updates["face_visibility"] = None
    if clear_plate and (ov.drop_plate or ov.plate_angle is not None):
        updates["drop_plate"] = False
        updates["plate_angle"] = None
    if clear_unbind_props and ov.unbind_props:
        updates["unbind_props"] = []
    if clear_camera_move and ov.camera_move is not None:
        updates["camera_move"] = None
    if not updates:
        return False
    next_ov = ov.model_copy(update=updates)
    asset.retry_override = None if next_ov.is_empty() else next_ov
    return True


def _apply_user_motion_edit(shot: Shot, cleaned_motion: str) -> None:
    """Apply an explicit user motion edit, updating ``driving_video_prompt`` on relit shots."""
    from mvdirector.models import sanitize_prompt_text

    shot.video.prompt_override = None
    shot.video.retry_override = None
    relight_edit = sanitize_prompt_text(cleaned_motion, max_chars=2000)
    if shot.driving_video and (shot.driving_video_prompt or "").strip() and relight_edit:
        # Relit driving-video shots render (and display) driving_video_prompt ahead of
        # spec.motion_action, so an edit written to the spec would never take effect.
        # A blank edit keeps the relight prompt: clearing it would let mvdirector's
        # load-time legacy backfill resurrect it from attempt params.
        shot.driving_video_prompt = relight_edit
    else:
        update_shot_spec(shot, motion_action=cleaned_motion)


def _has_preview_plate(
    project: Project,
    manifest: Manifest,
    shot: Shot,
    tpl: WorkflowTemplate | None,
    *,
    require_shows_singer: bool = False,
    exclude_param: str | None = None,
) -> bool:
    """Mirror ``ShotRunner._plate_for`` across single plates and multi-angle turnaround panels."""
    still_ov = None if _is_shot_user_owned(shot) else shot.still.retry_override
    if still_ov is not None and still_ov.drop_plate:
        return False
    if tpl is not None:
        if not _has_distinct_ref_target(tpl, "set_image", exclude_param=exclude_param):
            return False
    elif exclude_param is not None:
        return False
    if require_shows_singer and not shot.type.shows_singer:
        return False
    scene = manifest.visual_bible.find_set(shot.setting)
    if scene is None:
        return False
    angle_override = still_ov.plate_angle if still_ov is not None else None
    angle = angle_override or mvd_plates.select_plate_angle(shot, scene)
    candidates: list[str] = []
    if angle and angle in scene.panels:
        candidates.append(scene.panels[angle])
    if scene.plate:
        candidates.append(scene.plate)
    if "wide" in scene.panels:
        candidates.append(scene.panels["wide"])
    candidates.extend(scene.panels.values())
    return any(project.path(rel).is_file() for rel in dict.fromkeys(candidates))


def _autobind_characters_on_singer_type_toggle(
    manifest: Manifest,
    shot: Shot,
    *,
    still_text_override: str | None = None,
) -> bool:
    """Ensure a shot toggled to a singer-showing type never stays stuck with ``characters=[]``.

    When switching a mood/cutaway shot to ``lipsync`` or ``performance`` without an explicit cast
    list, preserve any valid legacy ``shot.character`` first, otherwise infer mentioned roster
    members from the shot's effective prompt text (NFC-normalized, ordered by first mention,
    longest display name first, proper-noun gated for single-word cased names) or fall back to
    ``manifest.primary_character_id()``. For ``lipsync`` shots, also populate ``shot.singers``
    when empty.
    """
    if not shot.type.shows_singer or not manifest.characters:
        return False

    from mvdirector.models import MAX_SIMULTANEOUS_MEMBERS
    from mvdirector.planning.resolver import (
        effective_shot_motion_action,
        effective_shot_still_scene,
    )

    changed = False
    if not shot.characters and shot.character:
        by_lower = {cid.casefold(): cid for cid in manifest.characters}
        resolved_legacy = (
            shot.character
            if shot.character in manifest.characters
            else by_lower.get(shot.character.strip().casefold())
        )
        if resolved_legacy:
            shot.characters = [resolved_legacy]
            shot.character = resolved_legacy
            changed = True

    if shot.characters:
        if shot.character not in shot.characters:
            shot.character = shot.characters[0]
            changed = True
    else:
        still_text = (
            still_text_override
            if still_text_override is not None
            else effective_shot_still_scene(shot)
        )
        motion_text = effective_shot_motion_action(shot)
        driving_text = (shot.driving_video_prompt or "") if shot.driving_video else ""
        parts = list(
            dict.fromkeys(
                p.strip() for p in (still_text, motion_text, driving_text) if p and p.strip()
            )
        )
        haystack = unicodedata.normalize("NFC", " ".join(parts))
        matched_by_cid: dict[str, int] = {}
        if haystack:
            raw_candidates: list[tuple[str, str]] = []
            seen_pair: set[tuple[str, str]] = set()
            for cid, char in manifest.characters.items():
                clean_name = unicodedata.normalize("NFC", (char.name or "").strip())
                if not clean_name:
                    continue
                name_variants = [clean_name]
                base_name = re.split(r"\s*[(\[,]", clean_name, maxsplit=1)[0].strip()
                if base_name and base_name != clean_name:
                    name_variants.append(base_name)
                for cand in name_variants:
                    if (
                        len(cand) >= 2
                        and not cand.isdigit()
                        and any(ch.isalpha() for ch in cand)
                        and (cid, cand) not in seen_pair
                    ):
                        seen_pair.add((cid, cand))
                        raw_candidates.append((cid, cand))
            named_candidates = sorted(raw_candidates, key=lambda pair: (-len(pair[1]), pair[0]))
            claimed_spans: list[tuple[int, int]] = []
            for cid, name in named_candidates:
                is_syllabic = any(mvd_audio_lyrics.is_syllabic_char(ch) for ch in name)
                is_cased = name.upper() != name.lower()
                if is_syllabic:
                    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
                else:
                    pattern = re.compile(
                        rf"(?<!\w){re.escape(name)}(?!\w)",
                        re.IGNORECASE if is_cased else 0,
                    )
                single_word_cased = is_cased and not any(ch.isspace() for ch in name)
                first_pos: int | None = None
                for m in pattern.finditer(haystack):
                    span = (m.start(), m.end())
                    # Do not split a combining-mark grapheme cluster on NFC-uncomposed scripts.
                    if (
                        span[1] < len(haystack)
                        and unicodedata.category(haystack[span[1]])[0] == "M"
                    ):
                        continue
                    if single_word_cased:
                        first_cased = next(
                            (ch for ch in m.group(0) if ch.upper() != ch.lower()),
                            "",
                        )
                        if not first_cased or not first_cased.isupper():
                            continue
                    if any(not (span[1] <= s or span[0] >= e) for s, e in claimed_spans):
                        continue
                    claimed_spans.append(span)
                    if first_pos is None:
                        first_pos = span[0]
                if first_pos is not None:
                    prev = matched_by_cid.get(cid)
                    if prev is None or first_pos < prev:
                        matched_by_cid[cid] = first_pos
        if matched_by_cid:
            matched = sorted((pos, cid) for cid, pos in matched_by_cid.items())
            inferred = [cid for _, cid in matched[:MAX_SIMULTANEOUS_MEMBERS]]
        else:
            primary_id = manifest.primary_character_id()
            inferred = [primary_id] if primary_id else []
        if inferred:
            shot.characters = inferred
            shot.character = inferred[0]
            changed = True

    if shot.type is ShotType.LIPSYNC and shot.characters and not shot.singers:
        shot.singers = list(shot.characters)
        changed = True
    return changed


def _normalize_lipsync_singability_on_toggle(
    shot: Shot,
    config: ProjectConfig,
    *,
    explicit_framing: bool = False,
    explicit_face_visibility: bool = False,
) -> bool:
    """Clear incompatible B-roll/non-frontal staging left behind when toggling to ``lipsync``."""
    if shot.type is not ShotType.LIPSYNC:
        return False
    from mvdirector.models import FaceVisibilityMode

    forbidden_vis = frozenset(
        {
            FaceVisibilityMode.NONE,
            FaceVisibilityMode.REAR,
            FaceVisibilityMode.SILHOUETTE,
            FaceVisibilityMode.OBSCURED,
            FaceVisibilityMode.HANDS_DETAIL,
        }
    )
    updates: dict[str, Any] = {}
    if (
        not explicit_face_visibility
        and shot.spec is not None
        and shot.spec.face_visibility in forbidden_vis
    ):
        updates["face_visibility"] = FaceVisibilityMode.FRONTAL
    lipsync_framings = tuple(config.qc.video.lipsync_framings or ())
    if not explicit_framing and lipsync_framings and shot.framing not in lipsync_framings:
        updates["framing"] = config.planning.lipsync_widest_framing
    if not updates:
        return False
    update_shot_spec(shot, **updates)
    return True


def _video_attempt_budget(config: ProjectConfig, start: float) -> int:
    """Return the video-specific attempt budget when supported by installed ``mvdirector``."""
    if _mvd_target_accepts(config.attempt_budget, "kind"):
        return int(cast(Any, config).attempt_budget(start, kind=AssetKind.VIDEO))
    return config.attempt_budget(start)


def _clear_asset_approval_metadata(state: AssetState) -> None:
    """Clear reviewer approval bindings on an AssetState across mvdirector versions."""
    clear_fn = getattr(state, "clear_approval", None)
    if callable(clear_fn):
        clear_fn()
        return
    state.accepted_by_reviewer = False
    if "reviewer_approved" in AssetState.model_fields:
        cast(Any, state).reviewer_approved = False
    if "reviewer_approved_attempt" in AssetState.model_fields:
        cast(Any, state).reviewer_approved_attempt = None
    if "reviewer_approved_shot_type" in AssetState.model_fields:
        cast(Any, state).reviewer_approved_shot_type = None
    if "suggested_rescue" in AssetState.model_fields:
        cast(Any, state).suggested_rescue = None


def _stamp_asset_approval_metadata(state: AssetState, shot_type: ShotType) -> bool:
    """Stamp reviewer approval + (attempt, shot_type) onto ``state``. Returns True if mutated."""
    changed = False
    if "reviewer_approved" in AssetState.model_fields and not getattr(
        state, "reviewer_approved", False
    ):
        cast(Any, state).reviewer_approved = True
        changed = True
    if (
        "reviewer_approved_attempt" in AssetState.model_fields
        and state.selected_attempt is not None
        and getattr(state, "reviewer_approved_attempt", None) != state.selected_attempt
    ):
        cast(Any, state).reviewer_approved_attempt = state.selected_attempt
        changed = True
    if (
        "reviewer_approved_shot_type" in AssetState.model_fields
        and getattr(state, "reviewer_approved_shot_type", None) != shot_type
    ):
        cast(Any, state).reviewer_approved_shot_type = shot_type
        changed = True
    if (
        "suggested_rescue" in AssetState.model_fields
        and getattr(state, "suggested_rescue", None) is not None
    ):
        cast(Any, state).suggested_rescue = None
        changed = True
    return changed


def _mark_assets_reviewer_approved(
    project: Project,
    shot_ids: Sequence[str],
    *,
    kind: AssetKind = AssetKind.STILL,
) -> None:
    """Persist reviewer approval + (attempt, shot_type) on selected assets without pushing media."""
    if not shot_ids or "reviewer_approved" not in AssetState.model_fields:
        return
    from mvdirector.project import compute_shot_field_diff

    target_set = set(shot_ids)
    manifest = project.load_manifest()
    patches: dict[str, dict[str, Any]] = {}
    for shot in manifest.shots:
        if shot.id not in target_set:
            continue
        state = shot.still if kind is AssetKind.STILL else shot.video
        if state.selected is None or state.selected_attempt is None:
            continue
        before_dump = shot.model_dump(mode="json")
        mutated = _stamp_asset_approval_metadata(state, shot.type)
        if kind is AssetKind.VIDEO and shot.review.decision is not ReviewDecision.APPROVED:
            shot.review = Review(
                required=False,
                reasons=list(shot.review.reasons),
                decision=ReviewDecision.APPROVED,
            )
            mutated = True
        if mutated:
            diff = compute_shot_field_diff(before_dump, shot.model_dump(mode="json"))
            if diff:
                patches[shot.id] = diff
    if patches:
        _apply_fast_shot_patch(project, patches)


def _mark_stills_reviewer_approved(project: Project, shot_ids: Sequence[str]) -> None:
    """Persist ``shot.still`` reviewer approval metadata on QC-passed stills approved in Studio."""
    _mark_assets_reviewer_approved(project, shot_ids, kind=AssetKind.STILL)


def _parse_utc_timestamp(value: Any) -> datetime | None:
    """Parse an ISO timestamp string or datetime into timezone-aware UTC, or None if invalid."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = f"{raw[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return None


def _is_reviewable_approved_asset(state: AssetState) -> bool:
    if state.selected_attempt is None or state.selected is None:
        return False
    if state.status is AssetStatus.PASSED:
        return True
    return state.status is AssetStatus.EXHAUSTED and bool(state.accepted_by_reviewer)


def _norm_bible_key(value: str) -> str:
    """Normalize VisualBible set/prop identifiers matching mvdirector.models.VisualBible."""
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _video_approval_timestamps_from_meta(meta: Mapping[str, Any]) -> Mapping[str, Any] | None:
    raw = meta.get("video_approval_timestamps")
    return raw if isinstance(raw, Mapping) else None


def _still_changed_during_video_run(
    shot: Shot,
    before_still_attempts: Mapping[str, int],
    before_shot_types: Mapping[str, ShotType],
) -> bool:
    """True when a video run regenerated a shot's still or converted its shot type."""
    return len(shot.still.attempts) > before_still_attempts.get(shot.id, 0) or (
        shot.type != before_shot_types.get(shot.id, shot.type)
    )


def backfill_manifest_approval_schema(
    project: Project,
    manifest: Manifest,
    still_approvals: Mapping[str, str],
    video_approvals: Mapping[str, str],
    *,
    video_approval_timestamps: Mapping[str, str | datetime] | None = None,
) -> tuple[bool, dict[str, str], dict[str, str]]:
    """Run the one-time idempotent filtered v0 -> v1 manifest approval backfill.

    Only stamps shots whose manifest state matches a valid approval, resetting suspect legacy
    approvals to ``"pending"`` so auto-converted cutaways or post-approval replacements are never
    cemented as creator-approved.

    Rules that reset an existing DB ``"approved"`` to ``"pending"``:
      (a) ``shot.fallback_from is not None`` (catches auto-converted cutaways & fallbacks);
      (b) ``selected_attempt is None`` or asset is neither PASSED nor reviewer-accepted EXHAUSTED;
      (c) stills only: ``shot.still_restarts > 0`` when not already ``is_reviewer_approved``
          (known conservative trade-off: may reset a legitimately re-approved legacy restart);
      (d) videos only: ``selected.created_at > video_approval_timestamps[shot.id]`` when a
          timestamp exists for that shot (missing timestamp strictly skips rule (d), never resets).
    """
    next_stills = dict(still_approvals)
    next_videos = dict(video_approvals)
    if "approval_schema_version" not in Manifest.model_fields:
        return False, next_stills, next_videos
    if int(getattr(manifest, "approval_schema_version", 0) or 0) >= 1:
        return False, next_stills, next_videos

    stills_only = uses_stills_only(manifest, project.config)

    def _apply_backfill_locked(live: Manifest) -> bool:
        if int(getattr(live, "approval_schema_version", 0) or 0) >= 1:
            return False
        for shot in live.shots:
            sid = shot.id
            if next_stills.get(sid) == "approved":
                still_ok = (
                    shot.fallback_from is None
                    and _is_reviewable_approved_asset(shot.still)
                    and not (
                        shot.still_restarts > 0
                        and not getattr(shot.still, "is_reviewer_approved", False)
                    )
                )
                if still_ok:
                    _stamp_asset_approval_metadata(shot.still, shot.type)
                else:
                    next_stills[sid] = "pending"
                    _clear_asset_approval_metadata(shot.still)
            if next_videos.get(sid) == "approved":
                if stills_only:
                    if next_stills.get(sid) != "approved":
                        next_videos[sid] = "pending"
                        _clear_asset_approval_metadata(shot.video)
                else:
                    video_ok = shot.fallback_from is None and _is_reviewable_approved_asset(
                        shot.video
                    )
                    if video_ok and video_approval_timestamps is not None:
                        raw_ts = video_approval_timestamps.get(sid)
                        approved_dt = _parse_utc_timestamp(raw_ts) if raw_ts is not None else None
                        selected_attempt = shot.video.selected
                        created_dt = (
                            _parse_utc_timestamp(getattr(selected_attempt, "created_at", None))
                            if selected_attempt is not None
                            else None
                        )
                        if (
                            approved_dt is not None
                            and created_dt is not None
                            and created_dt > approved_dt
                        ):
                            video_ok = False
                    if video_ok:
                        _stamp_asset_approval_metadata(shot.video, shot.type)
                    else:
                        next_videos[sid] = "pending"
                        _clear_asset_approval_metadata(shot.video)
        cast(Any, live).approval_schema_version = 1
        return True

    with project.acquire_run_lock(wait_seconds=10.0):
        live_manifest = project.load_manifest()
        did_backfill = _apply_backfill_locked(live_manifest)
        if did_backfill:
            from mvdirector.models import utc_now

            live_manifest.updated_at = utc_now()
            project.state.save_manifest(live_manifest)
    return did_backfill, next_stills, next_videos


def resolve_effective_approvals(
    manifest: Manifest,
    config: ProjectConfig,
    still_approvals: Mapping[str, str],
    video_approvals: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Compute read-time validated approvals against ``manifest`` without mutating storage.

    On ``approval_schema_version >= 1``, DB ``"approved"`` holds only while the manifest asset is
    ``is_reviewer_approved``, ``reviewer_approved_attempt == selected_attempt``, and type matches
    (``shows_singer`` parity for stills so ``LIPSYNC <-> PERFORMANCE`` preserves kept stills;
    exact ``shot.type`` match for videos so Take Picker acceptance suppresses redundant Final
    mismatch prompts). Even on unbackfilled v0 manifests, DB ``"approved"`` is never valid when
    ``selected_attempt is None``, ``selected is None``, or ``status is PENDING`` (except video in
    ``stills_only`` mode).
    """
    eff_stills = dict(still_approvals)
    eff_videos = dict(video_approvals)
    stills_only = uses_stills_only(manifest, config)
    schema_ver = int(getattr(manifest, "approval_schema_version", 0) or 0)
    has_binding_fields = "reviewer_approved_attempt" in AssetState.model_fields

    for shot in manifest.shots:
        sid = shot.id
        if eff_stills.get(sid) == "approved":
            st = shot.still
            if (
                st.selected_attempt is None
                or st.selected is None
                or st.status is AssetStatus.PENDING
            ):
                eff_stills[sid] = "pending"
            elif schema_ver >= 1 and has_binding_fields:
                approved_attempt = getattr(st, "reviewer_approved_attempt", None)
                approved_type = getattr(st, "reviewer_approved_shot_type", None)
                if not (
                    getattr(st, "is_reviewer_approved", False)
                    and approved_attempt == st.selected_attempt
                    and approved_type is not None
                    and shot.type.shows_singer == approved_type.shows_singer
                ):
                    eff_stills[sid] = "pending"

        if eff_videos.get(sid) == "approved":
            if stills_only:
                if eff_stills.get(sid) != "approved":
                    eff_videos[sid] = "pending"
            else:
                vid = shot.video
                if (
                    vid.selected_attempt is None
                    or vid.selected is None
                    or vid.status is AssetStatus.PENDING
                ):
                    eff_videos[sid] = "pending"
                elif schema_ver >= 1 and has_binding_fields:
                    approved_attempt = getattr(vid, "reviewer_approved_attempt", None)
                    approved_type = getattr(vid, "reviewer_approved_shot_type", None)
                    if not (
                        getattr(vid, "is_reviewer_approved", False)
                        and approved_attempt == vid.selected_attempt
                        and approved_type == shot.type
                    ):
                        eff_videos[sid] = "pending"
    return eff_stills, eff_videos


def _supersede_video_on_engine_switch(
    project: Project,
    shot: Shot,
    *,
    old_type: ShotType,
    new_type: ShotType,
) -> bool:
    """Supersede ``shot.video`` when crossing ``LIPSYNC <-> non-LIPSYNC`` so next batch renders."""
    if (old_type is ShotType.LIPSYNC) == (new_type is ShotType.LIPSYNC):
        return False
    if not (
        shot.video.attempts
        or shot.video.selected_attempt is not None
        or shot.video.status is not AssetStatus.PENDING
    ):
        return False
    reset_kwargs: dict[str, Any] = {}
    if _mvd_target_accepts(shot.video.reset, "supersede"):
        reset_kwargs["supersede"] = True
    if _mvd_target_accepts(shot.video.reset, "reviewer_reset"):
        reset_kwargs["reviewer_reset"] = True
    shot.video.reset(_video_attempt_budget(project.config, shot.start), **reset_kwargs)
    if shot.review.decision is ReviewDecision.APPROVED:
        shot.review = Review(required=shot.review.required, reasons=list(shot.review.reasons))
    return True


def _apply_explicit_shot_type_locks_and_supersede(
    project: Project,
    shot: Shot,
    *,
    old_type: ShotType,
    new_type: ShotType,
) -> None:
    """Lock ``shot.user_locked_type``, supersede mismatched video, and sync still approval."""
    if "user_locked_type" in Shot.model_fields:
        cast(Any, shot).user_locked_type = True
    _supersede_video_on_engine_switch(project, shot, old_type=old_type, new_type=new_type)
    if old_type.shows_singer != new_type.shows_singer:
        _clear_asset_approval_metadata(shot.still)


def _profile_is_lipsync_capable(profile: Any) -> bool:
    """Model-agnostic capability check aligned with ``ProfileRouter.is_audio_only_profile``."""
    caps = getattr(profile, "capabilities", None)
    if caps is None:
        meta = getattr(profile, "metadata", None)
        caps = getattr(meta, "capabilities", None)
    if caps is None:
        return False
    if getattr(caps, "modality", None) != "video":
        return False
    inputs = set(getattr(caps, "inputs", ()) or ())
    has_audio_input = bool({"audio_stem", "audio_video", "duet_audio_masks"} & inputs)
    if not has_audio_input:
        return False
    audio_source = getattr(caps, "audio_source", None)
    if audio_source == "mix":
        return False
    return bool(getattr(caps, "outputs_audio", False) or audio_source == "vocals")


def compute_video_engine_mismatches(
    project: Project,
    manifest: Manifest,
) -> dict[str, VideoEngineMismatchOut]:
    """Detect shots whose selected video clip was rendered under a mismatched lip-sync engine.

    Uses ``Attempt.rendered_shot_type`` first and falls back to generic profile capability
    inspection (``audio_stem`` + ``outputs_audio`` / ``audio_source == 'vocals'``) for legacy
    manifests without ``rendered_shot_type``.
    """
    if uses_stills_only(manifest, project.config):
        return {}
    mismatches: dict[str, VideoEngineMismatchOut] = {}
    profile_cache: dict[str, Any] = {}

    def _lookup_profile(profile_id: str | None) -> Any | None:
        if not profile_id:
            return None
        if profile_id in profile_cache:
            return profile_cache[profile_id]
        resolved: Any | None = None
        with suppress(MVDError, OSError, ValueError):
            from mvdirector.comfy.router import load_profile_registry

            reg = load_profile_registry(project, [profile_id])
            resolved = reg.get(profile_id)
        if resolved is None:
            with suppress(MVDError, OSError, ValueError):
                comfy = project.config.comfy
                wf_dir = Path(comfy.workflows_dir)
                entry = project.config.profiles.get(profile_id)
                rel_wf: str | None = None
                if entry is not None:
                    direct_path = project.path(wf_dir / entry.workflow)
                    if entry.workflow in comfy.workflows and not direct_path.is_file():
                        rel_wf = comfy.workflows[entry.workflow]
                    else:
                        rel_wf = entry.workflow
                elif profile_id in comfy.workflows:
                    rel_wf = comfy.workflows[profile_id]
                if rel_wf:
                    tpl = WorkflowTemplate.load(
                        profile_id,
                        project.path(wf_dir / rel_wf),
                        root=project.root,
                        environ=project.environ(),
                    )
                    resolved = tpl.effective_profile(profile_id=profile_id)
        profile_cache[profile_id] = resolved
        return resolved

    for shot in manifest.shots:
        sel = shot.video.selected
        if sel is None:
            continue
        rendered_type = getattr(sel, "rendered_shot_type", None)
        if rendered_type is not None:
            rendered_is_lipsync: bool | None = rendered_type is ShotType.LIPSYNC
        else:
            profile = _lookup_profile(getattr(sel, "profile_id", None))
            rendered_is_lipsync = (
                _profile_is_lipsync_capable(profile) if profile is not None else None
            )
        if rendered_is_lipsync is None:
            continue
        expected_is_lipsync = shot.type is ShotType.LIPSYNC
        if rendered_is_lipsync == expected_is_lipsync:
            continue
        approved_attempt = getattr(shot.video, "reviewer_approved_attempt", None)
        approved_type = getattr(shot.video, "reviewer_approved_shot_type", None)
        acknowledged = bool(
            getattr(shot.video, "is_reviewer_approved", False)
            and shot.video.selected_attempt is not None
            and approved_attempt == shot.video.selected_attempt
            and approved_type == shot.type
        )
        mismatches[shot.id] = VideoEngineMismatchOut(
            shot_id=shot.id,
            expected_type=shot.type,
            rendered_type=rendered_type,
            rendered_without_lipsync=(expected_is_lipsync and not rendered_is_lipsync),
            acknowledged=acknowledged,
        )
    return mismatches


def affected_shot_ids_for_set_or_prop(
    manifest: Manifest,
    *,
    changed_set_names: Sequence[str] = (),
    changed_prop_ids: Sequence[str] = (),
) -> set[str]:
    """Return shot ids referencing any of the changed set names or prop ids/names."""
    norm_sets = {k for name in changed_set_names if name and (k := _norm_bible_key(name))}
    norm_props = {k for prop in changed_prop_ids if prop and (k := _norm_bible_key(prop))}
    if not norm_sets and not norm_props:
        return set()
    affected: set[str] = set()
    for shot in manifest.shots:
        if norm_sets and _norm_bible_key(shot.setting or "") in norm_sets:
            affected.add(shot.id)
            continue
        if norm_props and any(_norm_bible_key(p or "") in norm_props for p in (shot.props or ())):
            affected.add(shot.id)
    return affected


def _resolve_character_mentions_for_shot(
    manifest: Manifest,
    shot: Shot,
    text: str,
    *,
    explicit_characters: Sequence[str] | None = None,
    video_style: VideoStyle | None = None,
    mode: ProjectMode | None = None,
    explicit_type: ShotType | None = None,
    append_only: bool = False,
    strip_only: bool = False,
) -> tuple[str, bool]:
    """Resolve ``@char_id`` / ``@Name`` tokens in a still rewrite and bind those cast members.

    Returns ``(cleaned_text, bindings_changed)``. Stripping raw ``@`` prefixes keeps prose natural
    while binding mentioned roster members onto ``shot.characters`` so the prompt compiler
    automatically injects their Visual Bible appearance, wardrobe, and exact cast count. If a
    performer is ``@``-tagged on a Mood (``broll``) shot, the shot is also switched according to
    ``video_style`` (``lipsync``/``performance`` on ``LIPSYNC``, ``performance`` on ``NARRATIVE``,
    never flipped on ``VISUAL``, ``ProjectMode.MIX``, or when ``explicit_type is ShotType.BROLL``).
    """
    if not text or "@" not in text:
        return text, False
    if mode is ProjectMode.MIX or video_style is VideoStyle.VISUAL:
        return text, False
    solo_name = (
        (manifest.character.name or "").strip()
        if not manifest.characters and manifest.character is not None
        else ""
    )
    if not manifest.characters and not solo_name:
        return text, False

    from mvdirector.models import MAX_SIMULTANEOUS_MEMBERS

    # Register canonical character IDs first so one member's display name can never shadow
    # another member's canonical cid, then register display names, and sort longest-first.
    candidates: list[tuple[str, str | None, str]] = []
    seen_keys: set[str] = set()
    if manifest.characters:
        for cid, char in manifest.characters.items():
            display = (char.name or cid).strip() or cid
            norm_cid = cid.strip()
            if norm_cid:
                key = norm_cid.casefold()
                if key not in seen_keys:
                    seen_keys.add(key)
                    candidates.append((norm_cid, cid, display))
        for cid, char in manifest.characters.items():
            display = (char.name or cid).strip() or cid
            norm_disp = display.strip()
            if norm_disp:
                key = norm_disp.casefold()
                if key not in seen_keys:
                    seen_keys.add(key)
                    candidates.append((norm_disp, cid, display))
    elif solo_name:
        candidates.append((solo_name, None, solo_name))
    if not candidates:
        return text, False
    candidates.sort(key=lambda item: len(item[0]), reverse=True)

    # Match @<token> using Unicode-aware word boundaries so accented/CJK prefixes never match
    # inside longer names (e.g. @Élo inside @Éloïse) and emails stay untouched.
    pattern = re.compile(
        r"(?<![\w._+-])@(" + "|".join(re.escape(tok) for tok, _, _ in candidates) + r")(?!\w)",
        re.IGNORECASE,
    )
    by_lower: dict[str, tuple[str | None, str]] = {
        tok.casefold(): (cid, display) for tok, cid, display in candidates
    }
    mentioned_ids: list[str] = []
    mention_first_pos: dict[str, int] = {}
    matched_any = False

    cleaned_parts: list[str] = []
    plain_scan_parts: list[str] = []
    out_offset = 0
    cursor = 0
    for m in pattern.finditer(text):
        matched_key = m.group(1).casefold()
        entry = by_lower.get(matched_key)
        if entry is None:
            continue
        matched_any = True
        matched_cid, display = entry
        gap = text[cursor : m.start()]
        cleaned_parts.append(gap)
        plain_scan_parts.append(gap)
        out_offset += len(gap)
        cleaned_parts.append(display)
        # Mask substituted @mention spans with spaces of equal length so plain-name preservation
        # never false-matches a shorter existing cast name inside a replaced multi-word @mention
        # (e.g. existing "Al" inside "@Big Al") while preserving exact character offsets.
        plain_scan_parts.append(" " * len(display))
        if matched_cid is not None and matched_cid not in mentioned_ids:
            mentioned_ids.append(matched_cid)
            mention_first_pos[matched_cid] = out_offset
        out_offset += len(display)
        cursor = m.end()
    if not matched_any:
        return text, False
    tail = text[cursor:]
    cleaned_parts.append(tail)
    plain_scan_parts.append(tail)
    cleaned = "".join(cleaned_parts)
    plain_scan_text = "".join(plain_scan_parts)

    if strip_only or explicit_type is ShotType.BROLL:
        return cleaned, False

    existing_cast = list(shot.characters) if shot.type.shows_singer else []
    if (
        not existing_cast
        and shot.character
        and shot.character in manifest.characters
        and shot.type.shows_singer
    ):
        existing_cast = [shot.character]

    changed = False
    if mentioned_ids:
        if append_only or explicit_characters is not None:
            merged = list(existing_cast)
            for cid in mentioned_ids:
                if cid not in merged and len(merged) < MAX_SIMULTANEOUS_MEMBERS:
                    merged.append(cid)
        else:
            # Preserve previously bound cast members who are still explicitly named outside
            # replaced @mention spans (mixed plain-name + @mention edits) while dropping
            # performers who were replaced out of the rewrite. Match against display name
            # (falling back to cid only when display name is blank) so short cids like "a"
            # never false-match common English words.
            preserved_positions: list[tuple[int, str]] = []
            for existing_cid in existing_cast:
                if existing_cid in mentioned_ids or existing_cid not in manifest.characters:
                    continue
                existing_char = manifest.characters[existing_cid]
                plain_tok = (existing_char.name or "").strip() or existing_cid
                if not plain_tok:
                    continue
                hit = re.search(
                    rf"(?<!\w){re.escape(plain_tok)}(?!\w)", plain_scan_text, re.IGNORECASE
                )
                if hit is not None:
                    preserved_positions.append((hit.start(), existing_cid))

            if preserved_positions:
                mention_positions = [
                    (mention_first_pos.get(cid, len(cleaned) + idx), cid)
                    for idx, cid in enumerate(mentioned_ids)
                ]
                combined = sorted(
                    [*preserved_positions, *mention_positions],
                    key=lambda item: item[0],
                )
                merged = [cid for _, cid in combined][:MAX_SIMULTANEOUS_MEMBERS]
            else:
                merged = mentioned_ids[:MAX_SIMULTANEOUS_MEMBERS]

        if merged != shot.characters:
            shot.characters = merged
            changed = True
        if merged and shot.character != merged[0]:
            shot.character = merged[0]
            changed = True
    if shot.type is ShotType.BROLL:
        if video_style is VideoStyle.NARRATIVE:
            shot.type = ShotType.PERFORMANCE
            shot.lock_mouth = bool((shot.lyrics or "").strip())
            shot.singers = []
        elif (shot.lyrics or "").strip():
            shot.type = ShotType.LIPSYNC
            shot.lock_mouth = False
        else:
            shot.type = ShotType.PERFORMANCE
            shot.lock_mouth = False
            shot.singers = []
        if shot.spec is not None and shot.spec.mouth_state is not None:
            shot.spec = shot.spec.model_copy(update={"mouth_state": None})
        changed = True
    if mentioned_ids:
        allowed = set(shot.characters)
        if shot.type is not ShotType.LIPSYNC:
            if shot.singers:
                shot.singers = []
                changed = True
        else:
            if shot.singers:
                filtered_singers = [cid for cid in shot.singers if cid in allowed]
                if filtered_singers != shot.singers:
                    shot.singers = filtered_singers
                    changed = True
            if shot.characters and not shot.singers:
                shot.singers = list(shot.characters)
                changed = True
        if shot.character_wardrobes:
            filtered_w = {cid: w for cid, w in shot.character_wardrobes.items() if cid in allowed}
            if filtered_w != shot.character_wardrobes:
                shot.character_wardrobes = filtered_w
                changed = True
    return cleaned, changed


def _order_preview_ref_pairs(
    tpl: WorkflowTemplate | None,
    pairs: Sequence[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Align preview ``(param, role)`` pairs with autogrow graph ``images.image*`` order."""
    if tpl is None or len(pairs) < 2:
        return list(pairs)
    order_fn = getattr(tpl, "order_reference_triples", None)
    if not callable(order_fn):
        return list(pairs)
    dummy = Path()
    ordered = order_fn([(param, role, dummy) for param, role in pairs])
    return [(param, role) for param, role, _ in ordered]


def _preview_bound_reference_pairs(
    project: Project,
    manifest: Manifest,
    shot: Shot,
    tpl: WorkflowTemplate | None,
    *,
    plate_attached: bool,
    exclude_param: str | None = None,
    overlay_hook: Any = None,
    require_primary_reference: bool = True,
    prop_slots_needed: int = 0,
) -> list[tuple[str, str]]:
    """Mirror ``ShotRunner._collect_reference_paths`` 4-tier allocation and order."""
    if tpl is None:
        return []
    from mvdirector.generation.runner import _WIDE_ACTION_POSE_RE, is_tight_object_insert
    from mvdirector.models import MAX_SIMULTANEOUS_MEMBERS
    from mvdirector.planning import prompts as mvd_prompts
    from mvdirector.planning.compiled import resolve_shot_staging
    from mvdirector.planning.resolver import effective_shot_still_scene

    bound_refs: list[tuple[str, str]] = []
    used_targets: set[tuple[str, str]] = set()

    def _can_bind(param: str, *, extra_used: set[tuple[str, str]] | None = None) -> bool:
        if not _has_distinct_ref_target(tpl, param, exclude_param=exclude_param):
            return False
        targets = tpl.bindings.inputs.get(param, ())
        blocked = used_targets | extra_used if extra_used else used_targets
        return bool(targets) and not any((t.node, t.field) in blocked for t in targets)

    def _append_ref(param: str, role: str) -> None:
        bound_refs.append((param, role))
        for target in tpl.bindings.inputs.get(param, ()):
            used_targets.add((target.node, target.field))

    staging = resolve_shot_staging(manifest, shot, overlay_hook=overlay_hook)
    raw_still = effective_shot_still_scene(shot).strip()
    is_tight_insert = is_tight_object_insert(
        manifest, shot, raw_still, staging=staging, overlay_hook=overlay_hook
    )

    effective_plate_attached = plate_attached
    if effective_plate_attached and is_tight_insert:
        scene = manifest.visual_bible.find_set(shot.setting)
        detail_rel = scene.panels.get("detail") if scene is not None else None
        has_detail_plate = bool(
            shot.plate_angle == "detail" and detail_rel and project.path(detail_rel).is_file()
        )
        if not has_detail_plate:
            effective_plate_attached = False

    def _append_set_plate() -> None:
        if effective_plate_attached and _can_bind("set_image"):
            _append_ref("set_image", "set_image")

    set_first = getattr(tpl.bindings, "slot_priority", "lead_first") == "set_first"
    if set_first:
        _append_set_plate()

    if shot.type.shows_singer:
        character = manifest.shot_character(shot)
        reference = character.reference_for(shot.wardrobe)
        front = reference.panel("front") if reference else None
        face_rel = reference.panel("face") if reference else None
        singer_text = raw_still
        is_rear_view = staging.is_rear
        is_profile_view = not is_rear_view and staging.is_profile
        is_hands_detail = shot.type is not ShotType.LIPSYNC and staging.is_hands_detail
        is_silhouette = staging.is_silhouette
        is_face_obscured = staging.is_face_obscured
        is_overhead_wide = staging.is_overhead_wide
        is_three_quarter = bool(
            not is_rear_view
            and not is_profile_view
            and not is_hands_detail
            and not is_silhouette
            and not is_tight_insert
            and staging.is_three_quarter
        )
        effective_wide = staging.framing is Framing.WIDE
        is_dynamic_action_wide = bool(
            effective_wide
            and not is_rear_view
            and not is_profile_view
            and not is_silhouette
            and not is_tight_insert
            and not is_overhead_wide
            and not is_face_obscured
            and _WIDE_ACTION_POSE_RE.search(singer_text)
        )
        avoid_frontal_face = (
            is_rear_view
            or is_profile_view
            or is_hands_detail
            or is_silhouette
            or is_tight_insert
            or is_face_obscured
            or is_overhead_wide
        )
        visible = manifest.visible_characters(shot)[:MAX_SIMULTANEOUS_MEMBERS]
        char_summary = " ".join(f"{c.name} {c.appearance}" for _, c, _ in visible)
        stylized_headroom_cu = (
            staging.framing is Framing.CLOSE_UP
            and mvd_prompts.has_stylized_proportions(manifest.visual_bible.style, char_summary)
            and mvd_prompts.requests_headroom(
                manifest.visual_bible.style,
                manifest.visual_bible.rules,
                singer_text,
            )
        )
        front_path: Path | None = None

        def _first_existing_panel(ref_set: Any, names: tuple[str, ...]) -> str | None:
            if ref_set is None:
                return None
            for panel_name in names:
                rel = ref_set.panel(panel_name)
                if rel is not None and project.path(rel).is_file():
                    return str(rel)
            return None

        # Tier 1: All visible character bodies (lead first, then secondaries 2..N).
        lead_used_face_as_primary = False
        lead_ref_idx: int | None = None
        skip_portrait_on_hands_detail = is_hands_detail and not require_primary_reference
        if not skip_portrait_on_hands_detail and _can_bind("reference_image") and front:
            use_face = (
                not avoid_frontal_face
                and not stylized_headroom_cu
                and not effective_wide
                and not is_three_quarter
                and len(visible) == 1
                and project.config.reference.closeup_face_panel
                and staging.framing is Framing.CLOSE_UP
                and not _can_bind("reference_face")
                and face_rel is not None
                and project.path(face_rel).is_file()
            )
            if is_rear_view:
                primary_panel = (
                    _first_existing_panel(reference, ("back", "profile", "side", "front")) or front
                )
            elif is_profile_view:
                primary_panel = (
                    _first_existing_panel(reference, ("profile", "side", "three_quarter", "front"))
                    or front
                )
            elif (
                (is_face_obscured or is_overhead_wide)
                and not is_tight_insert
                and not is_hands_detail
            ):
                primary_panel = (
                    _first_existing_panel(
                        reference, ("three_quarter", "profile", "side", "back", "front")
                    )
                    or front
                )
            elif use_face and face_rel is not None:
                primary_panel = face_rel
                lead_used_face_as_primary = True
            elif is_three_quarter or is_dynamic_action_wide:
                primary_panel = (
                    _first_existing_panel(reference, ("three_quarter", "front")) or front
                )
            else:
                primary_panel = front
            if project.path(primary_panel).is_file():
                front_path = project.path(primary_panel)
                lead_ref_idx = len(bound_refs)
                _append_ref("reference_image", "reference_image")

        secondary_bound: list[tuple[int, Any, Path | None]] = []
        if len(visible) > 1 and not skip_portrait_on_hands_detail:
            for idx, (_, sec_char, sec_state) in enumerate(visible[1:], start=2):
                param = f"reference_image_{idx}"
                sec_ref = sec_char.reference_for(sec_state)
                sec_path: Path | None = None
                if _can_bind(param):
                    if is_rear_view:
                        sec_panel = _first_existing_panel(
                            sec_ref, ("back", "profile", "side", "front")
                        )
                    elif is_profile_view:
                        sec_panel = _first_existing_panel(
                            sec_ref, ("profile", "side", "three_quarter", "front")
                        )
                    elif is_face_obscured or is_overhead_wide or is_dynamic_action_wide:
                        sec_panel = _first_existing_panel(
                            sec_ref, ("three_quarter", "profile", "side", "back", "front")
                        )
                    else:
                        sec_panel = sec_ref.panel("front") if sec_ref else None
                    if sec_panel:
                        candidate = project.path(sec_panel)
                        if candidate.is_file():
                            sec_path = candidate
                            _append_ref(param, param)
                secondary_bound.append((idx, sec_ref, sec_path))

        # Tier 2: Set plate (when not already bound under set_first).
        if not set_first:
            _append_set_plate()

        # Tier 3: Reserve targets for active shot props ahead of Tier 4 face panels.
        prop_reserved_targets: set[tuple[str, str]] = set()
        if prop_slots_needed > 0:
            reserved_count = 0
            for p_slot in _preview_prop_slots(tpl):
                if reserved_count >= prop_slots_needed:
                    break
                if _can_bind(p_slot, extra_used=prop_reserved_targets):
                    for target in tpl.bindings.inputs.get(p_slot, ()):
                        prop_reserved_targets.add((target.node, target.field))
                    reserved_count += 1

        # Tier 4: Character extra/face panels into remaining unused targets only.
        has_face_ref = lead_used_face_as_primary
        if reference is not None:
            if (
                is_silhouette
                or is_hands_detail
                or is_tight_insert
                or is_overhead_wide
                or is_face_obscured
                or (
                    effective_wide
                    and (effective_plate_attached or len(visible) > 1 or is_dynamic_action_wide)
                )
            ):
                extra_angles: tuple[str, ...] = ()
            elif len(visible) > 1:
                extra_angles = (
                    ("face",)
                    if (
                        not avoid_frontal_face
                        and not stylized_headroom_cu
                        and _has_distinct_ref_target(
                            tpl, "reference_image_2_face", exclude_param=exclude_param
                        )
                    )
                    else ()
                )
            elif avoid_frontal_face or effective_wide or stylized_headroom_cu:
                extra_angles = ("profile", "three_quarter")
            elif staging.framing is Framing.CLOSE_UP:
                extra_angles = ("three_quarter", "face")
            else:
                extra_angles = ("profile", "three_quarter", "face")
            for angle in extra_angles:
                param = f"reference_{angle}"
                panel_rel = reference.panel(angle)
                if panel_rel and _can_bind(param, extra_used=prop_reserved_targets):
                    panel_path = project.path(panel_rel)
                    same_as_primary = (
                        front_path is not None and panel_path.resolve() == front_path.resolve()
                    )
                    if panel_path.is_file() and not same_as_primary:
                        _append_ref(param, param)
                        if angle == "face":
                            has_face_ref = True

        if (
            len(visible) == 1
            and reference is not None
            and _can_bind("reference_image_2", extra_used=prop_reserved_targets)
            and not avoid_frontal_face
            and not stylized_headroom_cu
            and not effective_wide
        ):
            if lead_used_face_as_primary and front:
                wardrobe_path = project.path(front)
                same_as_primary = (
                    front_path is not None and wardrobe_path.resolve() == front_path.resolve()
                )
                if not same_as_primary and wardrobe_path.is_file():
                    if lead_ref_idx is not None:
                        p_param, _ = bound_refs[lead_ref_idx]
                        bound_refs[lead_ref_idx] = (p_param, "reference_face")
                    _append_ref("reference_image_2", "reference_image")
            elif not has_face_ref and face_rel:
                face_path = project.path(face_rel)
                same_as_front = (
                    front_path is not None and face_path.resolve() == front_path.resolve()
                )
                if not same_as_front and face_path.is_file():
                    _append_ref("reference_image_2", "reference_face")

        for idx, sec_ref, sec_path in secondary_bound:
            face_param = f"reference_image_{idx}_face"
            if (
                not avoid_frontal_face
                and not effective_wide
                and sec_ref is not None
                and _can_bind(face_param, extra_used=prop_reserved_targets)
            ):
                sec_face = sec_ref.panel("face")
                if sec_face:
                    sec_face_path = project.path(sec_face)
                    same_as_primary = (
                        sec_path is not None and sec_face_path.resolve() == sec_path.resolve()
                    )
                    if not same_as_primary and sec_face_path.is_file():
                        _append_ref(face_param, face_param)

        def _presentation_rank(item: tuple[str, str]) -> tuple[int, int, int]:
            p, _r = item
            if set_first and p == "set_image":
                return (0, 0, 0)
            if p == "reference_image":
                return (1, 0, 0)
            if p in ("reference_profile", "reference_three_quarter", "reference_face"):
                order = {"reference_profile": 1, "reference_three_quarter": 2, "reference_face": 3}
                return (1, 1, order[p])
            if len(visible) == 1 and p == "reference_image_2":
                return (1, 2, 0)
            if p == "set_image":
                return (2, 0, 0)
            if p.startswith("reference_image_"):
                tail = p.removeprefix("reference_image_")
                is_face = tail.endswith("_face")
                num_str = tail.removesuffix("_face") if is_face else tail
                slot_n = int(num_str) if num_str.isdigit() else 99
                return (3, slot_n, 1 if is_face else 0)
            return (4, 0, 0)

        bound_refs.sort(key=_presentation_rank)
    else:
        if not set_first:
            _append_set_plate()
    return _order_preview_ref_pairs(tpl, bound_refs)


def _preview_bound_references(
    project: Project,
    manifest: Manifest,
    shot: Shot,
    tpl: WorkflowTemplate | None,
    *,
    plate_attached: bool,
    exclude_param: str | None = None,
) -> list[str]:
    """Mirror ``ShotRunner._collect_reference_paths`` prompt roles for still and R2V previews."""
    return [
        role
        for _, role in _preview_bound_reference_pairs(
            project,
            manifest,
            shot,
            tpl,
            plate_attached=plate_attached,
            exclude_param=exclude_param,
        )
    ]


def _preview_bound_still_references(
    project: Project,
    manifest: Manifest,
    shot: Shot,
    still_tpl: WorkflowTemplate | None,
    *,
    plate_attached: bool,
) -> list[str]:
    """Mirror ``ShotRunner._still_reference_paths`` prompt roles for accurate prompt previews."""
    if not shot.type.shows_singer:
        return []
    return _preview_bound_references(
        project,
        manifest,
        shot,
        still_tpl,
        plate_attached=plate_attached,
    )


def _preview_sketch_binding_param(
    shot: Shot,
    tpl: WorkflowTemplate,
    existing_pairs: Sequence[tuple[str, str]],
) -> str | None:
    """Mirror ``ShotRunner._sketch_binding`` parameter selection without uploading."""
    used_params = {param for param, _ in existing_pairs}
    used_targets = {
        (t.node, t.field) for param in used_params for t in tpl.bindings.inputs.get(param, ())
    }
    if _preview_is_param_free(tpl, used_params, used_targets, "sketch_image"):
        return "sketch_image"
    if not shot.type.shows_singer and _preview_is_param_free(
        tpl, used_params, used_targets, "reference_image"
    ):
        return "reference_image"
    for idx in range(2, 11):
        slot = f"reference_image_{idx}"
        if _preview_is_param_free(tpl, used_params, used_targets, slot):
            return slot
    return None


def _preview_prop_slots(tpl: WorkflowTemplate | None) -> list[str]:
    if tpl is None:
        return []
    slots: list[tuple[int, str]] = []
    for name in tpl.bindings.inputs:
        if name == "prop_image":
            slots.append((1, name))
        elif name.startswith("prop_image_"):
            suffix = name[len("prop_image_") :]
            if suffix.isascii() and suffix.isdigit() and not suffix.startswith("0"):
                slot_num = int(suffix)
                if slot_num >= 2:
                    slots.append((slot_num, name))
    slots.sort(key=lambda item: item[0])
    return [name for _, name in slots]


def _preview_active_prop_items(
    project: Project,
    manifest: Manifest,
    shot: Shot,
    *,
    kind: AssetKind = AssetKind.STILL,
) -> list[Any]:
    from mvdirector.planning.resolver import effective_retry_override

    eff_ov = None if _is_shot_user_owned(shot) else effective_retry_override(shot, kind=kind)
    unbound_ids = {pid.lower() for pid in (eff_ov.unbind_props if eff_ov is not None else ())}
    return [
        p
        for p in manifest.visual_bible.resolve_props(shot.props)
        if p.id.lower() not in unbound_ids and p.plate and project.path(p.plate).is_file()
    ]


def _preview_bind_props(
    project: Project,
    manifest: Manifest,
    shot: Shot,
    tpl: WorkflowTemplate | None,
    existing_pairs: Sequence[tuple[str, str]],
    *,
    exclude_param: str | None = None,
    kind: AssetKind = AssetKind.STILL,
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    prop_items = _preview_active_prop_items(project, manifest, shot, kind=kind)
    if not prop_items or tpl is None:
        return [], {}
    prop_slots = _preview_prop_slots(tpl)
    if not prop_slots:
        return [], {}
    used_params = {param for param, _ in existing_pairs}
    if exclude_param:
        used_params.add(exclude_param)
    used_targets = {
        (t.node, t.field) for param in used_params for t in tpl.bindings.inputs.get(param, ())
    }
    bound_pairs: list[tuple[str, str]] = []
    bound_names: dict[str, str] = {}
    prop_iter = iter(prop_items)
    for slot in prop_slots:
        if not _preview_is_param_free(tpl, used_params, used_targets, slot):
            continue
        try:
            prop = next(prop_iter)
        except StopIteration:
            break
        used_params.add(slot)
        used_targets.update((t.node, t.field) for t in tpl.bindings.inputs.get(slot, ()))
        bound_pairs.append((slot, slot))
        bound_names[slot] = prop.name
    return bound_pairs, bound_names


def _build_preview_overlay_hook(
    factory: Callable[..., Any], project_id: str, project: Project
) -> Any:
    """Build the preview overlay hook with the same song analysis generation stages receive.

    Analysis-driven overlays (drop cues, vocal-window motion) would otherwise be missing from
    Studio previews while still being applied at generation time.
    """
    try:
        accepts_analysis = "analysis" in inspect.signature(factory).parameters
    except (TypeError, ValueError):
        accepts_analysis = False
    if not accepts_analysis:
        return factory(project_id)
    analysis: Analysis | None = None
    with suppress(MVDError, OSError, ValueError):
        analysis = _load_analysis_safe(project)
    return factory(project_id, analysis=analysis)


def _compose_prompts_for_manifest(
    project: Project,
    manifest: Manifest,
    *,
    project_id: str | None = None,
    overlay_hook: Any | None = None,
) -> dict[str, ComposedShotPrompts]:
    from mvdirector.planning.compiled import render_compiled_attempt
    from mvdirector.planning.resolver import ResolveContext, resolve_shot_intent

    composed: dict[str, ComposedShotPrompts] = {}
    notation = project.config.comfy.reference_notation
    pin_character_details = project.config.planning.pin_character_details
    active_hook = overlay_hook
    if active_hook is None and project_id:
        factory = get_extensions().prompt_overlay_hook_factory
        if factory is not None:
            active_hook = _build_preview_overlay_hook(factory, project_id, project)
    templates: dict[str, WorkflowTemplate] = {}
    for wf_name in ("still", "t2i", "lipsync", "i2v"):
        if wf_name in project.config.comfy.workflows:
            with suppress(MVDError):
                templates.update(load_templates(project, [wf_name]))

    for shot in manifest.shots:
        still_tpl = templates.get("still" if shot.type.shows_singer else "t2i")
        plate_attached = _has_preview_plate(
            project, manifest, shot, still_tpl, require_shows_singer=True
        )
        still_prop_count = len(
            _preview_active_prop_items(project, manifest, shot, kind=AssetKind.STILL)
        )
        still_pairs = (
            _preview_bound_reference_pairs(
                project,
                manifest,
                shot,
                still_tpl,
                plate_attached=plate_attached,
                overlay_hook=active_hook,
                prop_slots_needed=still_prop_count,
            )
            if shot.type.shows_singer
            else []
        )
        bound_still_props, bound_still_prop_names = _preview_bind_props(
            project, manifest, shot, still_tpl, still_pairs, kind=AssetKind.STILL
        )
        if bound_still_props:
            still_pairs = [*still_pairs, *bound_still_props]
        props_attached = bool(bound_still_props)
        sketch_on_disk = bool(shot.sketch_image and project.path(shot.sketch_image).is_file())
        if sketch_on_disk:
            if still_tpl is None:
                still_pairs = [*still_pairs, ("sketch_image", "sketch_image")]
            else:
                sketch_param = _preview_sketch_binding_param(shot, still_tpl, still_pairs)
                if sketch_param is not None:
                    still_pairs = [*still_pairs, (sketch_param, "sketch_image")]

        still_pairs = _order_preview_ref_pairs(still_tpl, still_pairs)
        bound_refs = [role for _, role in still_pairs]
        effective_plate_attached = (
            any(role == "set_image" for role in bound_refs)
            if still_tpl is not None and shot.type.shows_singer
            else plate_attached
        )
        effective_ref_attached = any(role.startswith("reference") for role in bound_refs)
        still_profile = still_tpl.bindings.profile if still_tpl is not None else None
        still_dialect = still_profile.prompt_dialect if still_profile is not None else None
        still_caps = still_profile.capabilities if still_profile is not None else None
        still_ctx = ResolveContext(
            dialect=still_dialect,
            capabilities=still_caps,
            plate_attached=effective_plate_attached,
            props_attached=props_attached,
            reference_attached=effective_ref_attached,
            pin_character_details=pin_character_details,
            extra_learned_rules=tuple(project.config.planning.learned_rules),
        )
        still_resolved = resolve_shot_intent(
            manifest,
            shot,
            kind=AssetKind.STILL,
            overlay_hook=active_hook,
            context=still_ctx,
        )
        lead_char = manifest.shot_character(shot) if shot.type.shows_singer else None
        fallback_wardrobe = bool(
            lead_char is not None
            and mvd_prompts.uses_fallback_wardrobe_sheet(lead_char, shot.wardrobe)
        )
        still_compiled = render_compiled_attempt(
            manifest,
            shot,
            still_resolved,
            kind=AssetKind.STILL,
            bound_ref_roles=bound_refs,
            bound_prop_ids=[p.id for p in still_resolved.props],
            bound_prop_names=bound_still_prop_names or None,
            dialect=still_dialect,
            capabilities=still_caps,
            reference_notation=notation,
            fallback_wardrobe=fallback_wardrobe,
            sketch_guidance=shot.sketch_guidance.strip() if sketch_on_disk else "",
            prompt_cue=project.config.comfy.still_prompt_cue,
        )
        still_text = still_compiled.generator_prompt

        video_tpl = templates.get("lipsync" if shot.type is ShotType.LIPSYNC else "i2v")
        has_audio_video = bool(
            video_tpl
            and (
                (shot.type is ShotType.LIPSYNC and video_tpl.accepts("audio_video"))
                or "audio_video" in video_tpl.bindings.required
            )
        )
        previz_attached = bool(
            shot.previz_video
            and video_tpl
            and video_tpl.accepts("previz_video")
            and project.path(shot.previz_video).is_file()
        )
        video_plate_attached = _has_preview_plate(
            project, manifest, shot, video_tpl, require_shows_singer=False, exclude_param="image"
        )
        video_prop_count = len(
            _preview_active_prop_items(project, manifest, shot, kind=AssetKind.VIDEO)
        )
        video_pairs = _preview_bound_reference_pairs(
            project,
            manifest,
            shot,
            video_tpl,
            plate_attached=video_plate_attached,
            exclude_param="image",
            overlay_hook=active_hook,
            require_primary_reference=False,
            prop_slots_needed=video_prop_count,
        )
        bound_video_props, bound_video_prop_names = _preview_bind_props(
            project,
            manifest,
            shot,
            video_tpl,
            video_pairs,
            exclude_param="image",
            kind=AssetKind.VIDEO,
        )
        if bound_video_props:
            video_pairs = [*video_pairs, *bound_video_props]
        if (
            shot.draft_grid_sheet
            and project.path(shot.draft_grid_sheet).is_file()
            and video_tpl is not None
        ):
            used_video_params = {param for param, _ in video_pairs} | {"image"}
            used_video_targets = {
                (t.node, t.field)
                for param in used_video_params
                for t in video_tpl.bindings.inputs.get(param, ())
            }
            if _preview_is_param_free(
                video_tpl, used_video_params, used_video_targets, "draft_grid_image"
            ):
                video_pairs = [*video_pairs, ("draft_grid_image", "draft_grid_image")]
            elif shot.allow_cuts:
                for idx in range(2, 11):
                    slot = f"reference_image_{idx}"
                    if _preview_is_param_free(
                        video_tpl, used_video_params, used_video_targets, slot
                    ):
                        video_pairs = [*video_pairs, (slot, "draft_grid_image")]
                        break
        video_pairs = _order_preview_ref_pairs(video_tpl, video_pairs)
        video_bound_refs = [role for _, role in video_pairs]
        if previz_attached and "previz_video" not in video_bound_refs:
            video_bound_refs.append("previz_video")
        if (
            shot.driving_video
            and video_tpl is not None
            and video_tpl.accepts("driving_video")
            and project.path(shot.driving_video).is_file()
            and "driving_video" not in video_bound_refs
        ):
            video_bound_refs.append("driving_video")
        video_profile = video_tpl.bindings.profile if video_tpl is not None else None
        video_dialect = video_profile.prompt_dialect if video_profile is not None else None
        video_caps = video_profile.capabilities if video_profile is not None else None
        video_ctx = ResolveContext(
            dialect=video_dialect,
            capabilities=video_caps,
            reference_attached=bool(video_bound_refs),
            pin_character_details=pin_character_details,
            extra_learned_rules=tuple(project.config.planning.learned_rules),
        )
        video_resolved = resolve_shot_intent(
            manifest,
            shot,
            kind=AssetKind.VIDEO,
            overlay_hook=active_hook,
            context=video_ctx,
        )
        video_compiled = render_compiled_attempt(
            manifest,
            shot,
            video_resolved,
            kind=AssetKind.VIDEO,
            bound_ref_roles=video_bound_refs,
            bound_prop_ids=[p.id for p in video_resolved.props],
            bound_prop_names=bound_video_prop_names or None,
            dialect=video_dialect,
            capabilities=video_caps,
            reference_notation=notation,
            video_config=project.config.video,
            has_audio_video=has_audio_video,
            prompt_cue=project.config.comfy.motion_prompt_cue,
        )
        motion_text = video_compiled.generator_prompt
        seen_clamps: set[tuple[str, str, str]] = set()
        clamp_outs: list[PromptClampOut] = []
        for clamp in (*still_resolved.clamps, *video_resolved.clamps):
            key = (clamp.axis, clamp.clamped_to, clamp.constraint)
            if key not in seen_clamps:
                seen_clamps.add(key)
                clamp_outs.append(
                    PromptClampOut(
                        axis=clamp.axis,
                        requested=clamp.requested,
                        clamped_to=clamp.clamped_to,
                        constraint=clamp.constraint,
                        reason=clamp.reason,
                    )
                )
        composed[shot.id] = ComposedShotPrompts(
            shot_id=shot.id,
            composed_still_prompt=still_text,
            composed_motion_prompt=motion_text,
            effective_still_scene=effective_shot_still_scene(shot),
            effective_motion_action=effective_shot_motion_action(shot),
            resolved_framing=still_compiled.framing.value,
            resolved_camera_move=video_compiled.camera_move.value,
            clamps=clamp_outs,
        )
    return composed


_VISION_SHORTHAND_TARGETS: dict[str, str] = {
    "vision_spec": "vision_spec_hard_min",
    "vision_artifacts": "vision_hard_min",
    "vision_character": "vision_character_hard_min",
}
_DEFAULT_IMAGE_QC = ImageQCConfig()
_DEFAULT_VIDEO_QC = VideoQCConfig()


def _serialize_optional_llm_config(cfg: LLMConfig | None) -> OptionalLlmConfig | None:
    if cfg is None or not cfg.enabled:
        return None
    return OptionalLlmConfig(
        provider=cfg.provider,
        model=cfg.model,
        base_url=cfg.base_url,
        stream=bool(cfg.stream),
    )


def _build_optional_llm_config(
    spec: OptionalLlmConfig | None,
    *,
    field_label: str,
    environ: Mapping[str, str] | None = None,
    allow_custom_provider_origin: bool = False,
) -> LLMConfig | None:
    """Validate and convert an API ``OptionalLlmConfig`` into an ``mvdirector.config.LLMConfig``."""
    if spec is None:
        return None
    provider = spec.provider
    meta = _llm_metadata(provider)
    model = studio_settings.validate_llm_model_name(spec.model or "", f"{field_label}.model")
    if not model and meta is not None and meta.is_local and meta.model_placeholder:
        model = meta.model_placeholder
    stored = studio_settings.load_studio_settings()
    if spec.base_url and spec.base_url.strip():
        base_url: str | None = (
            studio_settings.validate_llm_base_url(spec.base_url)
            if allow_custom_provider_origin
            else _validate_project_llm_base_url(provider, spec.base_url, stored)
        )
    else:
        base_url = None
    eff_env = studio_settings.build_llm_environ(stored) if environ is None else environ
    api_key_env: str | None = None
    secret_info = _llm_secret_field(provider)
    if (
        meta is not None
        and meta.requires_base_url
        and secret_info is not None
        and eff_env.get(secret_info[1])
        and _same_studio_llm_origin(
            stored,
            base_url,
            provider=provider,
            is_override=not allow_custom_provider_origin,
        )
    ):
        api_key_env = secret_info[1]
    supports_stream = meta.supports_streaming if meta is not None else False
    payload: dict[str, Any] = {
        "enabled": True,
        "provider": provider,
        "base_url": base_url,
        "api_key_env": api_key_env,
        "stream": bool(spec.stream) if supports_stream else False,
    }
    if model:
        payload["model"] = model
    try:
        return LLMConfig.model_validate(payload, context={"environ": eff_env})
    except (ValidationError, MVDError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_label}: {redact_data_paths(str(exc))}",
        ) from exc


def _llm_max_tokens_allows_none() -> bool:
    """True when installed mvdirector allows ``LLMConfig.max_tokens = None``."""
    field = LLMConfig.model_fields.get("max_tokens")
    if field is None:
        return False
    return field.default is None or type(None) in get_args(field.annotation)


def _clear_llm_max_tokens_if_supported(llm_cfg: LLMConfig) -> None:
    """Clear ``llm_cfg.max_tokens`` to ``None`` when installed mvdirector supports it."""
    if _llm_max_tokens_allows_none():
        cast(Any, llm_cfg).max_tokens = None


def _apply_studio_aux_llms(config: ProjectConfig, stored: studio_settings.StudioSettings) -> None:
    """Copy Studio-wide QC LLM, max_tokens, and audio-listening defaults into ``config``."""
    config.planning.audio_listen = stored.audio_listen
    if stored.llm_max_tokens is not None:
        config.llm.max_tokens = stored.llm_max_tokens
    elif config.llm.max_tokens == 8000:
        _clear_llm_max_tokens_if_supported(config.llm)
    eff_env = studio_settings.build_llm_environ(stored)
    if stored.qc_llm_provider:
        try:
            config.qc.llm = _build_optional_llm_config(
                OptionalLlmConfig(
                    provider=stored.qc_llm_provider,
                    model=stored.qc_llm_model,
                    base_url=stored.qc_llm_base_url,
                    stream=stored.qc_llm_stream,
                ),
                field_label="qc_llm",
                environ=eff_env,
            )
        except HTTPException as exc:
            logger.warning("Skipping invalid studio qc_llm default: %s", exc.detail)
    if stored.audio_llm_provider:
        try:
            config.planning.audio_llm = _build_optional_llm_config(
                OptionalLlmConfig(
                    provider=stored.audio_llm_provider,
                    model=stored.audio_llm_model,
                    base_url=stored.audio_llm_base_url,
                    stream=stored.audio_llm_stream,
                ),
                field_label="audio_llm",
                environ=eff_env,
            )
        except HTTPException as exc:
            logger.warning("Skipping invalid studio audio_llm default: %s", exc.detail)


def _apply_vision_threshold_shorthand(
    cfg: ProjectConfig, shorthand: str, value: float | None
) -> bool:
    """Update a Vision QC shorthand and propagate to both image and video hard minimums.

    Sending ``None`` when the shorthand is already ``None`` is a strict no-op so hand-tuned
    per-media ``qc.image.*`` / ``qc.video.*`` thresholds in ``project.yaml`` are preserved.
    """
    current = getattr(cfg.qc, shorthand)
    if value is None and current is None:
        return False
    target_attr = _VISION_SHORTHAND_TARGETS[shorthand]
    changed = False
    if current != value:
        setattr(cfg.qc, shorthand, value)
        changed = True
    img_target = getattr(_DEFAULT_IMAGE_QC, target_attr) if value is None else value
    vid_target = getattr(_DEFAULT_VIDEO_QC, target_attr) if value is None else value
    if getattr(cfg.qc.image, target_attr) != img_target:
        setattr(cfg.qc.image, target_attr, img_target)
        changed = True
    if getattr(cfg.qc.video, target_attr) != vid_target:
        setattr(cfg.qc.video, target_attr, vid_target)
        changed = True
    return changed


def _extract_pipeline_settings(config: ProjectConfig) -> PipelineSettings:
    """Build the API view of mvdirector 0.8+ pipeline knobs from ProjectConfig."""
    return PipelineSettings(
        vocals=config.planning.vocals,
        closeup_face_panel=config.reference.closeup_face_panel,
        reference_background=getattr(config.reference, "background", "white"),
        reference_layout=getattr(config.reference, "layout", "row"),
        llm_stream=config.llm.stream,
        llm_max_tokens=config.llm.max_tokens,
        phrase_dp_slicing=config.video.phrase_dp_slicing,
        prefer_vocal_onset=config.video.prefer_vocal_onset,
        min_clip_seconds=config.video.min_clip_seconds,
        broll_min_clip_seconds=config.video.broll_min_clip_seconds,
        audio_listen=config.planning.audio_listen,
        audio_llm=_serialize_optional_llm_config(config.planning.audio_llm),
        max_props=config.planning.max_props,
        opening_seconds=config.planning.opening_seconds,
        pin_character_details=config.planning.pin_character_details,
        audio_vae_offset_seconds=config.video.audio_vae_offset_seconds,
        audio_mirror_pad=config.video.audio_mirror_pad,
        sync_delay_compensation=config.video.sync_delay_compensation,
        lipsync_min_confidence=config.qc.video.lipsync_min_confidence,
        desync_face_fraction_min=config.qc.video.desync_face_fraction_min,
        transition=config.video.transition,
        transition_seconds=config.video.transition_seconds,
        color_grade=config.video.color_grade,
        film_grain=config.video.film_grain,
        step_down_fps=getattr(config.video, "step_down_fps", None),
        fps_rational=getattr(config.video, "fps_rational", None),
        paper_grain_strength=getattr(config.video, "paper_grain_strength", 0.0),
        letterbox_aspect=getattr(config.video, "letterbox_aspect", "none"),
        color_drift_correction=config.video.color_drift_correction,
        live_action_color_match=getattr(config.video, "live_action_color_match", True),
        strip_metadata=config.video.strip_metadata,
        encoder=config.video.encoder,
        assembly_workers=config.video.assembly_workers,
        assembly_intercut=config.video.assembly_intercut,
        assembly_intercut_min_intensity=config.video.assembly_intercut_min_intensity,
        assembly_intercut_anticipation_frames=config.video.assembly_intercut_anticipation_frames,
        qc_llm=_serialize_optional_llm_config(config.qc.llm),
        vision_identity=config.qc.vision_identity,
        vision_spec=config.qc.vision_spec,
        vision_artifacts=config.qc.vision_artifacts,
        vision_character=config.qc.vision_character,
        vision_blind_observer=config.qc.vision_blind_observer,
        opening_threshold_margin=config.qc.opening_threshold_margin,
        opening_extra_attempts=config.retry.opening_extra_attempts,
        keep_still_on_video_fail=config.retry.keep_still_on_video_fail,
        max_still_restarts=config.retry.max_still_restarts,
        max_gpu_seconds_per_run=getattr(config.retry, "max_gpu_seconds_per_run", None),
        in_place_repair=config.retry.in_place_repair,
        lipsync_fallback_mode=config.retry.lipsync_fallback_mode,
        smart_cutaway_rescue=config.retry.smart_cutaway_rescue,
        smart_cutaway_max_correlation=config.retry.smart_cutaway_max_correlation,
        keep_vision_passing_lipsync=getattr(config.retry, "keep_vision_passing_lipsync", None),
        cleanup_after_download=getattr(config.comfy, "cleanup_after_download", None),
        reference_notation=config.comfy.reference_notation,
        still_prompt_cue=getattr(config.comfy, "still_prompt_cue", None),
        motion_prompt_cue=getattr(config.comfy, "motion_prompt_cue", None),
        skip_lipsync_when_mouth_hidden=getattr(
            config.routing, "skip_lipsync_when_mouth_hidden", True
        ),
        enforce_approved_anchors=getattr(config.routing, "enforce_approved_anchors", False),
        lipsync_workflow=config.comfy.workflows.get("lipsync"),
        upscale_workflow=config.comfy.workflows.get("upscale"),
        hero_video_workflow=config.comfy.workflows.get("hero_video"),
        broll_video_workflow=config.comfy.workflows.get("broll_video"),
        plates_image_workflow=config.comfy.workflows.get("plates_image"),
        draft_video_workflow=config.comfy.workflows.get("draft_video"),
        skin_fix_workflow=config.comfy.workflows.get("skin_fix"),
        i2v_fps=config.video.i2v_fps,
        nag_enabled=config.comfy.nag_enabled,
        cache_enabled=config.comfy.cache_enabled,
        dedup_uploads=config.comfy.dedup_uploads,
        sort_batch_for_cache=config.comfy.sort_batch_for_cache,
        min_free_vram_gb=config.comfy.min_free_vram_gb,
        max_prompt_chars=config.comfy.max_prompt_chars,
        mix_visual_source=config.mix.visual_source,
        mix_clips_per_segment=config.mix.clips_per_segment,
        mix_clip_seconds=config.mix.clip_seconds,
        mix_xfade_seconds=config.mix.xfade_seconds,
        mix_loop_blend=config.mix.loop_blend,
        mix_beat_pulse=config.mix.beat_pulse,
        mix_hud_enabled=config.mix.hud.enabled,
        mix_hud_show_title=config.mix.hud.show_title,
        mix_hud_watermark=config.mix.hud.watermark,
        mix_hud_show_spectrum=config.mix.hud.show_spectrum,
        mix_hud_position=config.mix.hud.position,
    )


def _list_candidate_files(project: Project, folder: Path) -> list[str]:
    if not folder.is_dir():
        return []
    files = sorted(
        p
        for p in folder.iterdir()
        if p.is_file()
        and p.suffix.lower() in {".png", ".jpg", ".mp4"}
        and not p.name.endswith("_seed_input.png")
    )
    return [project.rel(p) for p in files]


def _derive_turnaround_qc_score(payload: dict[str, Any], passed: bool) -> float:
    """Resolve turnaround QC score in ``[0.0, 1.0]`` from top-level score, vision, or passed."""

    def _finite_float(value: Any) -> float | None:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return float(value)
        return None

    top_score = _finite_float(payload.get("score"))
    if top_score is not None:
        return max(0.0, min(1.0, top_score))

    vision = payload.get("vision")
    if isinstance(vision, dict):
        subscores = [
            val
            for key in ("spec_match", "artifact_free", "character_match")
            if (val := _finite_float(vision.get(key))) is not None
        ]
        if subscores:
            return max(0.0, min(1.0, round(sum(subscores) / len(subscores), 4)))

    return 1.0 if passed else 0.0


_REFERENCE_SHEET_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_REPLACEABLE_REFERENCE_ANGLES = frozenset({"front", "three_quarter", "profile", "face", "back"})


def _read_turnaround_qc_sidecar(project: Project, rel_asset_path: str) -> TurnaroundQCOut | None:
    """Safely read a ``<candidate>.qc.json`` sidecar inside ``assets/reference/``."""
    suffix = Path(rel_asset_path).suffix.lower()
    if suffix not in _DRIVING_VIDEO_SUFFIXES and suffix not in _REFERENCE_SHEET_IMAGE_SUFFIXES:
        return None
    ref_dir_raw = project.reference_dir
    if ref_dir_raw.is_symlink() or not ref_dir_raw.is_dir():
        return None
    try:
        resolved_root = project.root.resolve()
        resolved_ref_dir = ref_dir_raw.resolve()
        if not resolved_ref_dir.is_relative_to(resolved_root):
            return None
        asset_path = project.path(rel_asset_path)
        if asset_path.is_symlink():
            return None
        resolved_asset = asset_path.resolve()
        if not resolved_asset.is_relative_to(resolved_ref_dir):
            return None
    except (MVDError, OSError, ValueError):
        return None

    sidecar_candidates = (
        asset_path.with_name(f"{asset_path.name}.qc.json"),
        asset_path.with_suffix(".qc.json"),
    )
    for sidecar in sidecar_candidates:
        try:
            if sidecar.is_symlink() or not sidecar.is_file():
                continue
            resolved_sidecar = sidecar.resolve()
            if not resolved_sidecar.is_relative_to(resolved_ref_dir):
                continue
            if resolved_sidecar.stat().st_size > _MAX_TURNAROUND_QC_BYTES:
                continue
            payload = json.loads(resolved_sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        passed = payload.get("passed")
        if not isinstance(passed, bool):
            continue
        score = _derive_turnaround_qc_score(payload, passed)
        issues: list[str] = []
        raw_issues = payload.get("issues")
        if isinstance(raw_issues, list):
            for item in raw_issues:
                if not isinstance(item, str):
                    continue
                cleaned = sanitize_single_line_text(item, max_chars=_MAX_TURNAROUND_QC_ISSUE_CHARS)
                if cleaned:
                    issues.append(cleaned)
                    if len(issues) >= _MAX_TURNAROUND_QC_ISSUES:
                        break
        elif isinstance(payload.get("checks"), list):
            for check in payload["checks"]:
                if not isinstance(check, dict) or check.get("status") != "failed":
                    continue
                name = str(check.get("name") or "").strip()
                detail = str(check.get("detail") or "").strip()
                combined = f"{name}: {detail}" if (name and detail) else (name or detail)
                cleaned = sanitize_single_line_text(
                    combined, max_chars=_MAX_TURNAROUND_QC_ISSUE_CHARS
                )
                if cleaned:
                    issues.append(cleaned)
                    if len(issues) >= _MAX_TURNAROUND_QC_ISSUES:
                        break
        return TurnaroundQCOut(passed=passed, score=score, issues=issues)
    return None


def _collect_turnaround_qc(
    project: Project,
    reference_candidates: Sequence[str],
    manifest: Manifest | None,
) -> dict[str, TurnaroundQCOut]:
    """Collect turnaround video Vision QC sidecar results for candidates and locked references."""
    video_paths: list[str] = []
    seen: set[str] = set()

    def _add(rel_path: str | None) -> None:
        if not rel_path or rel_path in seen:
            return
        seen.add(rel_path)
        video_paths.append(rel_path)

    for cand in reference_candidates:
        _add(cand)
    if manifest is not None:
        chars: list[Character] = []
        if manifest.character is not None:
            chars.append(manifest.character)
        if manifest.characters:
            chars.extend(manifest.characters.values())
        for char in chars:
            for ref_set in char.references.values():
                _add(ref_set.video)
                _add(ref_set.sheet)

    results: dict[str, TurnaroundQCOut] = {}
    for rel_path in video_paths:
        qc = _read_turnaround_qc_sidecar(project, rel_path)
        if qc is not None:
            results[rel_path] = qc
    return results


def _collect_preplan_turnarounds(project: Project) -> dict[str, PreplanTurnaroundOut]:
    """Read pre-plan synthesized 4-panel turnarounds and their Vision QC verdicts."""
    resolved_root = project.root.resolve()
    ref_dir = project.reference_dir
    staged_root = _staged_portraits_dir(project)
    meta_path = _staged_portraits_meta_path(project)
    if ref_dir.is_symlink() or staged_root.is_symlink() or meta_path.is_symlink():
        return {}
    try:
        resolved_ref = ref_dir.resolve()
        if not resolved_ref.is_relative_to(resolved_root):
            return {}
        if not meta_path.resolve().is_relative_to(resolved_ref) or not meta_path.is_file():
            return {}
        if meta_path.stat().st_size > 1_048_576:
            return {}
        raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    raw_entries = (
        raw_meta.get("entries")
        if isinstance(raw_meta, dict) and isinstance(raw_meta.get("entries"), list)
        else (raw_meta if isinstance(raw_meta, list) else [])
    )
    entries = list(raw_entries or ())
    out: dict[str, PreplanTurnaroundOut] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        sheet_rel = entry.get("preplan_sheet")
        raw_panels = entry.get("preplan_panels")
        if not isinstance(sheet_rel, str) and not isinstance(raw_panels, dict):
            continue
        valid_sheet: str | None = None
        if isinstance(sheet_rel, str) and sheet_rel.strip():
            with suppress(MVDError, OSError):
                cand = project.path(sheet_rel)
                if (
                    not cand.is_symlink()
                    and cand.resolve().is_relative_to(resolved_ref)
                    and cand.is_file()
                ):
                    valid_sheet = sheet_rel
        valid_panels: dict[str, str] = {}
        if isinstance(raw_panels, dict):
            for ang, prel in raw_panels.items():
                if ang not in _REPLACEABLE_REFERENCE_ANGLES or not isinstance(prel, str):
                    continue
                with suppress(MVDError, OSError):
                    cand = project.path(prel)
                    if (
                        not cand.is_symlink()
                        and cand.resolve().is_relative_to(resolved_ref)
                        and cand.is_file()
                    ):
                        valid_panels[str(ang)] = prel
        if not valid_sheet and not valid_panels:
            continue
        char_id = entry.get("character") if isinstance(entry.get("character"), str) else None
        state_id = entry.get("state") if isinstance(entry.get("state"), str) else None
        key = f"{char_id or 'default'}:{state_id or 'base'}"
        qc = _read_turnaround_qc_sidecar(project, valid_sheet) if valid_sheet else None
        raw_staged_at = entry.get("staged_at")
        staged_at = (
            raw_staged_at
            if isinstance(raw_staged_at, int) and not isinstance(raw_staged_at, bool)
            else None
        )
        out[key] = PreplanTurnaroundOut(
            character=char_id,
            state=state_id,
            layout=str(entry.get("preplan_layout") or entry.get("layout") or "grid"),
            sheet=valid_sheet,
            panels=valid_panels,
            qc=qc,
            staged_at=staged_at,
        )
    return out


_STARTER_LYRICS_LINES = frozenset(
    {
        "Replace this file with your lyrics, one line per sung line",
        "Section tags in square brackets are kept as labels, not sung",
        "Paste the same lyrics you gave Suno",
    }
)


def _is_placeholder_lyrics(text: str) -> bool:
    """Return True if ``text`` is the unmodified mvdirector scaffold lyrics template.

    Lyrics that merely *contain* the template lines (e.g. real lyrics typed below it) are not a
    placeholder: treating them as one would hide them from the UI and let ``prepare`` overwrite
    them with a transcription.
    """
    if not text:
        return False
    is_starter_fn = getattr(mvd_tuning, "is_starter_input_text", None)
    if callable(is_starter_fn):
        return bool(is_starter_fn(text, "lyrics.txt"))
    # Fallback for mvdirector builds without the exact-match helper: every sung line must be a
    # template line (section tags and blank lines are ignored).
    sung = {
        line.strip()
        for line in text.lstrip("\ufeff").splitlines()
        if line.strip() and not (line.strip().startswith("[") and line.strip().endswith("]"))
    }
    return sung == _STARTER_LYRICS_LINES


def _open_project_for_read(root: Path) -> Project:
    """Open a project workspace for read-only inspection or settings updates."""
    return open_local_project(root, read_only=True)


def _read_optional_text(path: Path | None, *, encoding: str = "utf-8") -> str | None:
    if path is None:
        return None
    try:
        if not path.is_file():
            return None
        return path.read_text(encoding=encoding)
    except (OSError, UnicodeDecodeError):
        return None


def _safe_title(title: str) -> str:
    """Convert a project title into a collision-safe ASCII filename stem."""
    return "".join(c if c.isalnum() else "_" for c in title).strip("_") or "video"


def build_project_detail(project_id: str) -> ProjectDetail:
    try:
        return _build_project_detail_unlocked(project_id)
    except FileNotFoundError:
        # If a concurrent DELETE removed both the DB row and workspace, get_project_row raises 404.
        # If the DB row still exists, re-raise so a genuinely corrupt workspace is not masked.
        get_project_row(project_id)
        raise


def _build_project_detail_unlocked(project_id: str) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    inp = project.config.inputs

    inputs_dir = project.root / "inputs"
    mix_file = _resolve_project_file_no_symlink(project, inp.mix) if inp.mix else None
    vocals_file = _resolve_project_file_no_symlink(project, inp.vocals) if inp.vocals else None
    drums_rel = inp.drums if inp.drums else "inputs/drums.wav"
    drums_file = _resolve_project_file_no_symlink(project, drums_rel)
    lyrics_file = _resolve_project_file_no_symlink(project, inp.lyrics) if inp.lyrics else None
    style_file = _resolve_project_file_no_symlink(project, inp.style) if inp.style else None

    tracklist_file: Path | None = None
    tracklist_path_str: str | None = None
    if inp.tracklist:
        candidate_tl = _resolve_project_file_no_symlink(project, inp.tracklist)
        if candidate_tl is not None and candidate_tl.is_file():
            tracklist_file = candidate_tl
            with suppress(MVDError):
                tracklist_path_str = project.rel(candidate_tl)
    raw_tracklist = _read_optional_text(tracklist_file, encoding="utf-8-sig")
    has_tracklist = tracklist_file is not None
    tracklist_text = raw_tracklist or ""

    raw_lyrics = _read_optional_text(lyrics_file) or ""
    lyrics_text = "" if _is_placeholder_lyrics(raw_lyrics) else raw_lyrics
    style_text = _read_optional_text(style_file) or ""
    style_ref_paths = style_refs.list_style_references(project)
    style_ref_notes = (
        style_refs.synthesize_style_notes(
            project,
            demo_mode=meta["demo_mode"],
            music_style=meta["music_style"],
            director_guidance=meta["director_guidance"],
            use_llm=False,
            project_id=project_id,
        )
        if style_ref_paths
        else ""
    )

    stems_dir = (
        _resolve_project_dir_no_symlink(project, inp.stems_dir, disallow_paths=(inputs_dir,))
        if inp.stems_dir
        else None
    )
    discovered_stems = (
        mvd_stem_pack.discover_stems(stems_dir)
        if stems_dir is not None and stems_dir.is_dir()
        else []
    )
    stem_items = [
        StemPackItem(
            id=stem.id,
            name=stem.name,
            role=stem.role,
            path=project.rel(stem.path),
        )
        for stem in discovered_stems
        if not stem.path.is_symlink()
    ]

    if mix_file is not None:
        polish_state = audio_polish.read_polish_status(project)
    else:
        polish_state = {
            "polished": False,
            "preset": None,
            "original_lufs": None,
            "polished_lufs": None,
            "polished_at": None,
        }
    exclusions = normalize_exclusions(inp.exclusions)
    inputs_status = InputsStatus(
        has_mix=bool(mix_file is not None and mix_file.is_file()),
        mix_path=project.rel(mix_file) if (mix_file is not None and mix_file.is_file()) else None,
        has_vocals=bool(vocals_file is not None and vocals_file.is_file()),
        has_drums=bool(drums_file is not None and drums_file.is_file()),
        has_lyrics=bool(lyrics_text.strip()),
        has_style=bool(
            meta["music_style"].strip()
            or meta["director_guidance"].strip()
            or style_ref_paths
            or exclusions
        ),
        has_tracklist=has_tracklist,
        tracklist_path=tracklist_path_str or (inp.tracklist if has_tracklist else None),
        tracklist_text=tracklist_text,
        lyrics_text=lyrics_text,
        style_text=style_text,
        music_style=meta["music_style"],
        director_guidance=meta["director_guidance"],
        exclusions=exclusions,
        style_references=style_ref_paths,
        style_reference_descriptions=style_refs.load_style_reference_descriptions(project),
        style_reference_notes=style_ref_notes,
        max_style_ref_images=get_settings().max_style_ref_images,
        stems=stem_items,
        audio_polished=bool(polish_state["polished"]),
        audio_polish_preset=polish_state["preset"],
        audio_original_lufs=polish_state["original_lufs"],
        audio_polished_lufs=polish_state["polished_lufs"],
        audio_polished_at=polish_state["polished_at"],
    )

    analysis: Analysis | None = None
    try:
        analysis = _load_analysis_safe(project)
    except MVDError:
        analysis = None

    manifest: Manifest | None = None
    composed_prompts: dict[str, ComposedShotPrompts] = {}
    qc_markdown: str | None = None
    cached_segments_count = 0
    chapters_sidecar_path: str | None = None
    youtube_chapters_text: str | None = None
    youtube_chapters_warnings: list[str] = []

    if _has_safe_manifest(project):
        try:
            _, manifest = mvd_api.load_status(project)
            composed_prompts = _compose_prompts_for_manifest(
                project, manifest, project_id=project_id
            )
            qc_markdown = mvd_api.qc_report(project, markdown=True, by_profile=True)
            if manifest.mode is ProjectMode.MIX and manifest.chapters:
                assembled_rel = meta.get("assembled_video_path") or ""
                is_draft_cut = not assembled_rel or "_draft." in assembled_rel
                cached_segments_count = mix_assemble.cached_segment_count(
                    project, manifest, draft=is_draft_cut
                )
                yt_text, yt_warns = format_youtube_chapters(manifest.chapters, manifest.duration)
                youtube_chapters_text = yt_text
                youtube_chapters_warnings = yt_warns

                final_raw = meta.get("final_render")
                candidate_outputs: list[str] = []
                if isinstance(final_raw, dict) and isinstance(final_raw.get("output_path"), str):
                    candidate_outputs.append(final_raw["output_path"])
                if assembled_rel:
                    candidate_outputs.append(assembled_rel)
                for out_rel in candidate_outputs:
                    with suppress(MVDError):
                        sidecar = mix_assemble.chapters_sidecar_path(project.path(out_rel))
                        if sidecar.is_file():
                            chapters_sidecar_path = project.rel(sidecar)
                            break
        except MVDError:
            manifest = None

    if chapters_sidecar_path is None and meta["assembled_video_path"]:
        with suppress(MVDError):
            sidecar_candidate = project.path(meta["assembled_video_path"]).with_suffix(
                ".chapters.txt"
            )
            if sidecar_candidate.is_file():
                chapters_sidecar_path = project.rel(sidecar_candidate)
    effective_mode = project.config.mode
    reference_candidates = _list_candidate_files(project, project.reference_dir)
    preplan_turnarounds = _collect_preplan_turnarounds(project)
    turnaround_qc = _collect_turnaround_qc(project, reference_candidates, manifest)
    for preplan_item in preplan_turnarounds.values():
        if preplan_item.sheet and preplan_item.qc and preplan_item.sheet not in turnaround_qc:
            turnaround_qc[preplan_item.sheet] = preplan_item.qc

    section_marker_items = [
        SectionMarkerItem(label=m.label, start=m.start, end=m.end)
        for m in (getattr(project.config.music, "section_markers", None) or [])
    ]
    unmatched_section_markers = _unmatched_section_marker_labels(
        section_marker_items,
        analysis,
        lyrics_text,
    )

    eff_still_approvals = dict(meta["still_approvals"])
    eff_video_approvals = dict(meta["video_approvals"])
    video_engine_mismatches: dict[str, VideoEngineMismatchOut] = {}
    if manifest is not None:
        eff_still_approvals, eff_video_approvals = resolve_effective_approvals(
            manifest,
            project.config,
            eff_still_approvals,
            eff_video_approvals,
        )
        video_engine_mismatches = compute_video_engine_mismatches(project, manifest)

    return ProjectDetail(
        id=meta["id"],
        title=meta["title"],
        mode=effective_mode,
        auto_tune=project.config.auto_tune,
        music_style=meta["music_style"],
        director_guidance=meta["director_guidance"],
        exclusions=exclusions,
        demo_mode=meta["demo_mode"],
        stage=meta["stage"],
        prompts_approved=meta["prompts_approved"],
        video_prompts_approved=meta["video_prompts_approved"],
        still_approvals=eff_still_approvals,
        video_approvals=eff_video_approvals,
        last_events=meta["last_events"],
        assembled_video_path=meta["assembled_video_path"],
        final_render=(
            FinalRenderJob.model_validate(meta["final_render"])
            if meta.get("final_render")
            else None
        ),
        autopilot=(
            AutopilotJob.model_validate(meta["autopilot"]) if meta.get("autopilot") else None
        ),
        max_lipsync_share=project.config.planning.max_lipsync_share,
        max_broll_share=getattr(project.config.planning, "max_broll_share", None),
        video_style=project.config.planning.video_style,
        section_markers=section_marker_items,
        unmatched_section_markers=unmatched_section_markers,
        pipeline_settings=_extract_pipeline_settings(project.config),
        workflow_capabilities=_inspect_workflow_capabilities(project),
        comfy_url=project.config.comfy.base_url,
        llm_provider=project.config.llm.provider,
        llm_model=project.config.llm.model,
        llm_base_url=project.config.llm.base_url,
        llm_enabled=project.config.llm.enabled,
        llm_stream=project.config.llm.stream,
        llm_max_tokens=project.config.llm.max_tokens,
        lipsync_backend=project.config.qc.lipsync_backend,
        mix_config=project.config.mix,
        cached_segments_count=cached_segments_count,
        chapters_sidecar_path=chapters_sidecar_path,
        youtube_chapters_text=youtube_chapters_text,
        youtube_chapters_warnings=youtube_chapters_warnings,
        created_at=meta["created_at"],
        updated_at=meta["updated_at"],
        inputs=inputs_status,
        analysis=analysis,
        manifest=manifest,
        plan_id=_plan_id(project, manifest) if manifest is not None else None,
        still_chosen_at=_read_still_choices(project) if manifest is not None else {},
        video_engine_mismatches=video_engine_mismatches,
        composed_prompts=composed_prompts,
        reference_candidates=reference_candidates,
        turnaround_qc=turnaround_qc,
        preplan_turnarounds=preplan_turnarounds,
        plate_candidates=_list_candidate_files(project, project.plates_dir),
        prop_candidates=_list_candidate_files(project, project.props_dir),
        opening_shot_ids=(
            [
                s.id
                for s in manifest.shots
                if s.is_opening_at(project.config.planning.opening_seconds)
            ]
            if manifest is not None
            else []
        ),
        qc_report_markdown=qc_markdown,
    )


def _atomic_replace(tmp_path: Path, target_path: Path) -> None:
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp_path, target_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _copy_file_atomic(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst`` atomically, creating missing parent directories."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_copy = dst.parent / f".copy_{uuid.uuid4().hex[:8]}_{dst.name}"
    try:
        shutil.copyfile(src, tmp_copy)
        os.replace(tmp_copy, dst)
    finally:
        tmp_copy.unlink(missing_ok=True)


def _strip_audio_to_wav(
    source_path: Path,
    target_wav: Path,
    *,
    sample_rate: int | None = None,
    channels: int | None = None,
) -> None:
    """Decode ``source_path`` with FFmpeg and write a clean metadata-free PCM16 WAV atomically."""
    target_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = target_wav.with_name(f".conv_{uuid.uuid4().hex[:8]}.wav")
    cmd: list[str] = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-i",
        str(source_path),
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-fflags",
        "+bitexact",
        "-vn",  # Strip embedded cover art / video tracks from MP3/M4A containers.
    ]
    if channels is not None:
        cmd.extend(["-ac", str(channels)])
    if sample_rate is not None:
        cmd.extend(["-ar", str(sample_rate)])
    # Cap decoded PCM WAV output against compressed-silence bombs (e.g. tiny FLAC -> GB WAV).
    max_decoded_bytes = max(
        512 * 1024 * 1024,
        get_settings().max_mix_track_duration_sec * 44100 * 4 + 1024 * 1024,
    )
    cmd.extend(["-c:a", "pcm_s16le", "-fs", str(max_decoded_bytes + 65536), str(tmp_out)])
    try:
        subprocess.run(
            cmd,
            check=True,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if tmp_out.is_file() and tmp_out.stat().st_size > max_decoded_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Decoded audio exceeds maximum allowed duration/size limit.",
            )
        _atomic_replace(tmp_out, target_wav)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="FFmpeg is not installed on the server.",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Audio conversion timed out.",
        ) from exc
    except subprocess.CalledProcessError as exc:
        logging.getLogger(__name__).warning(
            "FFmpeg failed to decode uploaded audio (%s): %s",
            source_path.name,
            (exc.stderr or "").strip(),
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Could not decode uploaded audio file. "
                "Please upload a valid WAV, MP3, FLAC, or M4A track."
            ),
        ) from exc
    finally:
        tmp_out.unlink(missing_ok=True)


def _convert_audio_to_wav(source_path: Path, target_wav: Path, *, sample_rate: int = 44100) -> None:
    _strip_audio_to_wav(source_path, target_wav, sample_rate=sample_rate, channels=2)


def _stage_uploaded_audio(
    upload: UploadFile,
    *,
    role: str,
    inputs_dir: Path,
) -> Path:
    raw_name = (upload.filename or "").strip()
    if not raw_name or "\x00" in raw_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Select a valid audio file for {role}.",
        )
    ext = Path(raw_name.replace("\\", "/")).suffix.lower()
    if ext not in _SFX_AUDIO_SUFFIXES:
        allowed = ", ".join(sorted(_SFX_AUDIO_SUFFIXES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported {role} audio format '{ext or raw_name}'. Allowed: {allowed}.",
        )
    tmp_src = inputs_dir / f".upload_{role}_{uuid.uuid4().hex[:8]}{ext}"
    staged_wav = inputs_dir / f".staged_{role}_{uuid.uuid4().hex[:8]}.wav"
    try:
        _save_upload_stream(upload, tmp_src)
        if not tmp_src.is_file() or tmp_src.stat().st_size == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Uploaded {role} audio file is empty.",
            )
        _convert_audio_to_wav(tmp_src, staged_wav, sample_rate=44100)
        return staged_wav
    except Exception:
        staged_wav.unlink(missing_ok=True)
        raise
    finally:
        tmp_src.unlink(missing_ok=True)


def _save_upload_stream(
    upload: UploadFile,
    dest: Path,
    *,
    max_bytes: int | None = None,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    limit_bytes = max_bytes if max_bytes is not None else settings.max_upload_bytes
    limit_mb = max(1, math.ceil(limit_bytes / (1024 * 1024)))
    total = 0
    with dest.open("wb") as handle:
        while True:
            chunk = upload.file.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > limit_bytes:
                dest.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Uploaded file exceeds {limit_mb} MB limit.",
                )
            handle.write(chunk)


def _sync_style_document(
    project: Project,
    *,
    demo_mode: bool,
    music_style: str,
    director_guidance: str,
    exclusions: Sequence[str] | None = None,
    use_llm: bool = False,
    project_id: str | None = None,
) -> str:
    """Synthesize notes from style reference images (if any) and write inputs/style.md."""
    style_path = _require_safe_input_path(
        project,
        project.config.inputs.style,
        label="style",
        disallow_paths=(project.root / "inputs",),
    )
    style_ref_notes = style_refs.synthesize_style_notes(
        project,
        demo_mode=demo_mode,
        music_style=music_style,
        director_guidance=director_guidance,
        use_llm=use_llm,
        project_id=project_id,
    )
    effective_exclusions = (
        project.config.inputs.exclusions if exclusions is None else list(exclusions)
    )
    combined_style = style_refs.compose_style_document(
        music_style,
        director_guidance,
        style_ref_notes,
        exclusions=effective_exclusions,
    )
    atomic_write(style_path, combined_style)
    return style_ref_notes


def _parse_inferred_style(style_text: str) -> tuple[str, str]:
    """Extract (music_style, visual_direction) from mvdirector's `prepare` / `brief` style.md."""
    music_val = ""
    guidance_val = ""
    for block in re.split(r"\n\s*\n", style_text.strip()):
        line = block.strip()
        lower = line.lower()
        if lower.startswith("music style:"):
            music_val = line.split(":", 1)[1].strip()
        elif lower.startswith("visual direction:"):
            guidance_val = line.split(":", 1)[1].strip()
    if not music_val and not guidance_val:
        guidance_val = style_text.strip()
    return music_val, guidance_val


def _infer_tracklist_ext(
    text: str,
    explicit_format: str | None,
) -> str:
    if explicit_format in ("json", "yaml", "cue", "txt"):
        return f".{explicit_format}"
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        return ".json"
    if re.search(r"^\s*TRACK\s+\d+\s+AUDIO\b", stripped, re.IGNORECASE | re.MULTILINE):
        return ".cue"
    if re.search(
        r"^\s*(?:-\s+(?:start|time|timestamp|title|track|artist|bpm)\s*:|tracks\s*:|title\s*:)",
        stripped,
        re.IGNORECASE | re.MULTILINE,
    ):
        return ".yaml"
    return ".txt"


def _resolve_tracklist_target_ext(
    tracklist_file: UploadFile | None = None,
    tracklist_text: str | None = None,
    tracklist_format: str | None = None,
) -> str | None:
    """Return the validated target extension for a tracklist write, or None when clearing/no-op."""
    if tracklist_file is not None and (tracklist_file.filename or "").strip():
        ext = Path(tracklist_file.filename or "").suffix.lower()
        if ext not in SUPPORTED_TRACKLIST_SUFFIXES:
            supported = ", ".join(sorted(SUPPORTED_TRACKLIST_SUFFIXES))
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported tracklist format {ext!r}. Supported: {supported}.",
            )
        return ext
    if tracklist_text is not None and tracklist_text.strip():
        return _infer_tracklist_ext(tracklist_text, tracklist_format)
    return None


def _save_tracklist_input(
    project: Project,
    root: Path,
    *,
    tracklist_file: UploadFile | None = None,
    tracklist_text: str | None = None,
    tracklist_format: str | None = None,
) -> bool:
    """Validate and persist a tracklist upload or text edit, returning True if config changed."""
    inputs_dir = _require_safe_inputs_dir(project)

    raw_content: str | None = None
    target_ext = _resolve_tracklist_target_ext(tracklist_file, tracklist_text, tracklist_format)

    if tracklist_file is not None and (tracklist_file.filename or "").strip():
        raw_bytes = tracklist_file.file.read(MAX_TRACKLIST_BYTES + 1)
        if len(raw_bytes) > MAX_TRACKLIST_BYTES:
            limit_mb = max(1, MAX_TRACKLIST_BYTES // (1024 * 1024))
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Uploaded tracklist file exceeds {limit_mb} MB limit.",
            )
        raw_content = raw_bytes.decode("utf-8-sig", errors="replace")
        if not raw_content.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded tracklist file is empty.",
            )
    elif tracklist_text is not None:
        if len(tracklist_text.encode("utf-8")) > MAX_TRACKLIST_BYTES:
            limit_mb = max(1, MAX_TRACKLIST_BYTES // (1024 * 1024))
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Tracklist text exceeds {limit_mb} MB limit.",
            )
        if not tracklist_text.strip():
            for sfx in SUPPORTED_TRACKLIST_SUFFIXES:
                _safe_unlink_file(inputs_dir / f"tracklist{sfx}")
            if project.config.inputs.tracklist is not None:
                project.config.inputs.tracklist = None
                return True
            return False
        raw_content = tracklist_text
    else:
        return False

    assert raw_content is not None and target_ext is not None
    target_tl = _require_safe_input_path(
        project,
        f"inputs/tracklist{target_ext}",
        label="tracklist",
        disallow_paths=(inputs_dir,),
    )
    inputs_dir.mkdir(parents=True, exist_ok=True)
    tmp_tl = inputs_dir / f".tracklist_{uuid.uuid4().hex[:8]}{target_ext}"
    try:
        tmp_tl.write_text(raw_content.strip() + "\n", encoding="utf-8")
        load_tracklist(tmp_tl)
        _atomic_replace(tmp_tl, target_tl)
    except MVDError as exc:
        raw_msg = str(exc)
        for p_str in (str(tmp_tl.resolve()), str(tmp_tl)):
            raw_msg = raw_msg.replace(p_str, f"inputs/tracklist{target_ext}")
        detail = redact_data_paths(raw_msg)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from exc
    finally:
        tmp_tl.unlink(missing_ok=True)

    for sfx in SUPPORTED_TRACKLIST_SUFFIXES:
        if sfx != target_ext:
            _safe_unlink_file(inputs_dir / f"tracklist{sfx}")

    new_rel = f"inputs/tracklist{target_ext}"
    if project.config.inputs.tracklist != new_rel:
        project.config.inputs.tracklist = new_rel
        return True
    return False


def _sync_approvals_for_visual_source(project_id: str, project: Project) -> None:
    """Keep video_approvals and stage gates aligned when mix.visual_source changes."""
    if not _has_safe_manifest(project):
        return
    try:
        manifest = _load_manifest_safe(project)
    except MVDError:
        return
    if manifest is None or manifest.mode is not ProjectMode.MIX or not manifest.shots:
        return

    meta = get_project_row(project_id)
    still_approvals = dict(meta["still_approvals"])
    video_approvals = dict(meta["video_approvals"])
    video_prompts_approved: bool = meta["video_prompts_approved"]
    next_stage: str = meta["stage"]

    if uses_stills_only(manifest, project.config):
        ready_still_ids = [
            s.id
            for s in manifest.shots
            if still_approvals.get(s.id) == "approved" and s.still.selected is not None
        ]
        if ready_still_ids:
            mvd_api.approve(project, ready_still_ids)
            for sid in ready_still_ids:
                video_approvals[sid] = "approved"
        all_stills_ok = all(still_approvals.get(s.id) == "approved" for s in manifest.shots)
        if all_stills_ok:
            video_prompts_approved = True
            if next_stage in ("stills_review", "video_prompts_review"):
                next_stage = "videos_review"
    else:
        missing_video = False
        for s in manifest.shots:
            if s.video.selected is None or s.video.status not in (
                AssetStatus.PASSED,
                AssetStatus.EXHAUSTED,
            ):
                video_approvals[s.id] = "pending"
                missing_video = True
        if missing_video and next_stage in ("videos_review", "assembled"):
            all_stills_ok = all(still_approvals.get(s.id) == "approved" for s in manifest.shots)
            next_stage = "video_prompts_review" if all_stills_ok else "stills_review"
            if not any(s.video.attempts for s in manifest.shots):
                video_prompts_approved = False

    _save_project_meta(
        project_id,
        stage=next_stage,
        video_prompts_approved=video_prompts_approved,
        video_approvals=video_approvals,
    )


@serialized
def upload_project_inputs(
    project_id: str,
    *,
    mix_file: UploadFile | None = None,
    vocals_file: UploadFile | None = None,
    drums_file: UploadFile | None = None,
    lyrics_file: UploadFile | None = None,
    tracklist_file: UploadFile | None = None,
    lyrics_text: str | None = None,
    tracklist_text: str | None = None,
    tracklist_format: str | None = None,
    music_style: str | None = None,
    director_guidance: str | None = None,
    exclusions: Sequence[str] | None = None,
    style_reference_files: list[UploadFile] | None = None,
    mode: ProjectMode | None = None,
    auto_tune: bool | None = None,
    mix_config: MixConfigUpdate | None = None,
    video_style: VideoStyle | None = None,
    vocals_mode: Literal["auto", "solo", "multi"] | None = None,
    max_lipsync_share: float | None = None,
    update_max_lipsync_share: bool = False,
    max_broll_share: float | None = None,
    update_max_broll_share: bool = False,
) -> ProjectDetail:
    # Validate lyrics first so an oversized lyrics payload cannot leave audio half-applied.
    final_lyrics: str | None = lyrics_text
    if lyrics_file is not None and lyrics_file.filename:
        raw_bytes = lyrics_file.file.read(MAX_LYRICS_BYTES + 1)
        if len(raw_bytes) > MAX_LYRICS_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Uploaded lyrics file exceeds 50 KB limit.",
            )
        final_lyrics = raw_bytes.decode("utf-8", errors="replace")
    if final_lyrics is not None and len(final_lyrics.encode("utf-8")) > MAX_LYRICS_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Lyrics text exceeds 50 KB limit.",
        )
    if tracklist_text is not None and len(tracklist_text.encode("utf-8")) > MAX_TRACKLIST_BYTES:
        limit_mb = max(1, MAX_TRACKLIST_BYTES // (1024 * 1024))
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Tracklist text exceeds {limit_mb} MB limit.",
        )

    meta = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "project_inputs"},
        current_request_context(),
    )
    project = open_project(project_id)
    root = project.root
    inputs_dir = _require_safe_inputs_dir(project)
    disallow_dirs = (inputs_dir,)
    if final_lyrics is not None:
        _require_safe_lyrics_path(project, disallow_paths=disallow_dirs)
    mix_target = _require_safe_input_path(
        project, project.config.inputs.mix, label="mix", disallow_paths=disallow_dirs
    )
    vocals_rel = _vocals_rel(project.config)
    vocals_target = _require_safe_input_path(
        project, vocals_rel, label="vocals", disallow_paths=disallow_dirs
    )
    drums_target = _require_safe_input_path(
        project, "inputs/drums.wav", label="drums", disallow_paths=disallow_dirs
    )
    vocals_marker = _require_safe_input_path(
        project,
        "inputs/.vocals_from_mix",
        label="vocals marker",
        disallow_paths=disallow_dirs,
    )
    if (
        music_style is not None
        or director_guidance is not None
        or bool(style_reference_files)
        or exclusions is not None
    ):
        _require_safe_input_path(
            project, project.config.inputs.style, label="style", disallow_paths=disallow_dirs
        )
    if style_reference_files and any(
        f is not None and (f.filename or "").strip() for f in style_reference_files
    ):
        style_refs.require_safe_style_refs_paths(project)
    if meta["demo_mode"] and not project.config.inputs.word_timestamps:
        _require_safe_input_path(
            project,
            "inputs/word_timestamps.json",
            label="word timestamps",
            disallow_paths=disallow_dirs,
        )
    tracklist_target_ext = _resolve_tracklist_target_ext(
        tracklist_file, tracklist_text, tracklist_format
    )
    if tracklist_target_ext is not None:
        _require_safe_input_path(
            project,
            f"inputs/tracklist{tracklist_target_ext}",
            label="tracklist",
            disallow_paths=disallow_dirs,
        )
    inputs_dir.mkdir(parents=True, exist_ok=True)
    config_dirty = False

    if mode is not None and project.config.mode != mode:
        project.config.mode = mode
        if mode is ProjectMode.MIX:
            project.config.video.max_clip_seconds = max(
                project.config.video.max_clip_seconds, project.config.mix.clip_seconds
            )
        config_dirty = True

    if auto_tune is not None and project.config.auto_tune != auto_tune:
        project.config.auto_tune = auto_tune
        config_dirty = True

    if video_style is not None and project.config.planning.video_style != video_style:
        project.config.planning.video_style = video_style
        config_dirty = True

    if vocals_mode is not None and project.config.planning.vocals != vocals_mode:
        project.config.planning.vocals = vocals_mode
        config_dirty = True

    if (
        update_max_lipsync_share or max_lipsync_share is not None
    ) and project.config.planning.max_lipsync_share != max_lipsync_share:
        project.config.planning.max_lipsync_share = max_lipsync_share
        config_dirty = True

    if (
        (update_max_broll_share or max_broll_share is not None)
        and hasattr(project.config.planning, "max_broll_share")
        and project.config.planning.max_broll_share != max_broll_share
    ):
        project.config.planning.max_broll_share = max_broll_share
        config_dirty = True

    visual_source_before = project.config.mix.visual_source
    if _apply_mix_config_update(project.config, mix_config):
        config_dirty = True
    visual_source_changed = project.config.mix.visual_source != visual_source_before

    vocals_matched_old_mix = vocals_marker.is_file() or _files_identical(mix_target, vocals_target)
    mix_updated = False

    staged_mix: Path | None = None
    staged_vocals: Path | None = None
    staged_drums: Path | None = None
    try:
        if mix_file is not None and mix_file.filename:
            staged_mix = _stage_uploaded_audio(mix_file, role="mix", inputs_dir=inputs_dir)

        if vocals_file is not None and vocals_file.filename:
            staged_vocals = _stage_uploaded_audio(vocals_file, role="vocals", inputs_dir=inputs_dir)

        if drums_file is not None and drums_file.filename:
            staged_drums = _stage_uploaded_audio(drums_file, role="drums", inputs_dir=inputs_dir)

        style_refs_updated = False
        if style_reference_files:
            valid_ref_files = [
                f for f in style_reference_files if f is not None and (f.filename or "").strip()
            ]
            if valid_ref_files:
                settings = get_settings()
                style_refs.save_style_references(
                    project,
                    valid_ref_files,
                    max_images=settings.max_style_ref_images,
                    max_upload_bytes=settings.max_upload_bytes,
                )
                style_refs_updated = True

        if _save_tracklist_input(
            project,
            root,
            tracklist_file=tracklist_file,
            tracklist_text=tracklist_text,
            tracklist_format=tracklist_format,
        ):
            config_dirty = True

        if staged_mix is not None:
            _atomic_replace(staged_mix, mix_target)
            _safe_unlink_file(inputs_dir / ".mix_from_stems")
            audio_polish.clear_polish_backup(project)
            # Invalidate stale analysis artifacts so duration checks and planning read the new mix.
            _invalidate_analysis_artifacts(project)
            mix_updated = True
        if staged_vocals is not None:
            _atomic_replace(staged_vocals, vocals_target)
            _clear_vocals_from_mix_marker(project)
            _safe_unlink_file(inputs_dir / ".vocals_from_stems")
            if not (project.config.inputs.vocals or "").strip():
                project.config.inputs.vocals = vocals_rel
                config_dirty = True
        elif (
            project.config.mode is ProjectMode.STANDARD
            and project.config.planning.video_style is VideoStyle.LIPSYNC
            and mix_target.is_file()
            and (not vocals_target.is_file() or (mix_updated and vocals_matched_old_mix))
        ):
            # Fallback: copy mix to vocals when only a full track is uploaded in lip-sync mode
            if mix_target.resolve() != vocals_target.resolve():
                _copy_file_atomic(mix_target, vocals_target)
            atomic_write(vocals_marker, "1\n")
            if not (project.config.inputs.vocals or "").strip():
                project.config.inputs.vocals = vocals_rel
                config_dirty = True
        if staged_drums is not None:
            _atomic_replace(staged_drums, drums_target)
            _safe_unlink_file(inputs_dir / ".drums_from_stems")
            project.config.inputs.drums = "inputs/drums.wav"
            config_dirty = True
    finally:
        for staged in (staged_mix, staged_vocals, staged_drums):
            if staged is not None:
                staged.unlink(missing_ok=True)

    lyrics_changed = False
    if final_lyrics is not None:
        lyrics_rel, lyrics_file_path = _require_safe_lyrics_path(project)
        prev_lyrics = _read_optional_text(lyrics_file_path) or ""
        if final_lyrics.strip():
            new_lyrics_content = final_lyrics.strip() + "\n"
        else:
            # Keep empty/already-cleared lyrics idempotent ("" stays "" and "\n" stays "\n") so
            # unrelated PUT /inputs/text edits never rewrite the file, wipe word_timestamps, or
            # bust the analysis fingerprint cache.
            new_lyrics_content = prev_lyrics if not prev_lyrics.strip() else "\n"
        if new_lyrics_content != prev_lyrics:
            project.write_text(lyrics_rel, new_lyrics_content)
            lyrics_changed = True
            if not (project.config.inputs.lyrics or "").strip() and final_lyrics.strip():
                project.config.inputs.lyrics = lyrics_rel
                config_dirty = True
        _invalidate_analysis_if_lyrics_stale(project, final_lyrics)

    vocals_uploaded = bool(vocals_file is not None and vocals_file.filename)
    if meta["demo_mode"] and not project.config.inputs.word_timestamps:
        wt_path = inputs_dir / "word_timestamps.json"
        if not wt_path.is_file():
            atomic_write(wt_path, "[]\n")
        project.config.inputs.word_timestamps = "inputs/word_timestamps.json"
        config_dirty = True
    elif (mix_updated or vocals_uploaded or lyrics_changed) and _clear_stale_word_timestamps(
        project, demo_mode=meta["demo_mode"]
    ):
        config_dirty = True
    if mix_updated or vocals_uploaded:
        _clear_auto_transcribe_marker(project)

    exclusions_updated = False
    if exclusions is not None:
        cleaned_exclusions = normalize_exclusions(list(exclusions))
        if cleaned_exclusions != project.config.inputs.exclusions:
            project.config.inputs.exclusions = cleaned_exclusions
            config_dirty = True
        exclusions_updated = True

    if config_dirty:
        _write_project_config(root, project.config)

    new_style = music_style if music_style is not None else meta["music_style"]
    new_guidance = director_guidance if director_guidance is not None else meta["director_guidance"]
    if (
        music_style is not None
        or director_guidance is not None
        or style_refs_updated
        or exclusions_updated
    ):
        _sync_style_document(
            project,
            demo_mode=meta["demo_mode"],
            music_style=new_style,
            director_guidance=new_guidance,
            exclusions=project.config.inputs.exclusions,
            use_llm=False,
            project_id=project_id,
        )

    project.storage.push()
    _save_project_meta(
        project_id,
        mode=project.config.mode,
        music_style=new_style.strip(),
        director_guidance=new_guidance.strip(),
        exclusions=project.config.inputs.exclusions if exclusions_updated else None,
    )
    if visual_source_changed:
        _sync_approvals_for_visual_source(project_id, project)
    return build_project_detail(project_id)


@serialized
def import_local_mix_into_project(
    project_id: str,
    audio_path: Path,
    *,
    music_style: str | None = None,
    director_guidance: str | None = None,
    append_guidance: str | None = None,
    tracklist_entries: list[dict[str, Any]] | None = None,
) -> ProjectDetail:
    """Copy/convert an already-validated local mix audio file into a project's inputs/mix.wav."""
    meta = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "source": "import_local_mix"},
        current_request_context(),
    )
    project = open_project(project_id)
    root = project.root
    inputs_dir = _require_safe_inputs_dir(project)
    disallow_dirs = (inputs_dir,)
    vocals_marker = _require_safe_input_path(
        project, "inputs/.vocals_from_mix", label="vocals marker", disallow_paths=disallow_dirs
    )
    mix_target = _require_safe_input_path(
        project, project.config.inputs.mix, label="mix", disallow_paths=disallow_dirs
    )
    vocals_rel = _vocals_rel(project.config)
    vocals_target = _require_safe_input_path(
        project, vocals_rel, label="vocals", disallow_paths=disallow_dirs
    )
    if meta["demo_mode"] and not project.config.inputs.word_timestamps:
        _require_safe_input_path(
            project,
            "inputs/word_timestamps.json",
            label="word timestamps",
            disallow_paths=disallow_dirs,
        )
    if tracklist_entries:
        _require_safe_input_path(
            project, "inputs/tracklist.json", label="tracklist", disallow_paths=disallow_dirs
        )
    new_style = (music_style if music_style is not None else meta["music_style"]).strip()
    base_guidance = (
        director_guidance if director_guidance is not None else meta["director_guidance"]
    ).strip()
    if append_guidance and append_guidance.strip():
        extra = append_guidance.strip()
        new_guidance = f"{base_guidance}\n\n{extra}" if base_guidance else extra
    else:
        new_guidance = base_guidance
    if len(new_guidance) > MAX_DIRECTOR_GUIDANCE_CHARS:
        new_guidance = new_guidance[:MAX_DIRECTOR_GUIDANCE_CHARS]
    will_sync_style = new_style != meta["music_style"] or new_guidance != meta["director_guidance"]
    if will_sync_style:
        _require_safe_input_path(
            project, project.config.inputs.style, label="style", disallow_paths=disallow_dirs
        )
    inputs_dir.mkdir(parents=True, exist_ok=True)
    vocals_matched_old_mix = vocals_marker.is_file() or _files_identical(mix_target, vocals_target)

    _convert_audio_to_wav(audio_path, mix_target, sample_rate=44100)
    _safe_unlink_file(inputs_dir / ".mix_from_stems")
    audio_polish.clear_polish_backup(project)
    _invalidate_analysis_artifacts(project)

    config_dirty = False
    if (
        project.config.mode is ProjectMode.STANDARD
        and project.config.planning.video_style is VideoStyle.LIPSYNC
        and mix_target.is_file()
        and (not vocals_target.is_file() or vocals_matched_old_mix)
    ):
        if mix_target.resolve() != vocals_target.resolve():
            _copy_file_atomic(mix_target, vocals_target)
        atomic_write(vocals_marker, "1\n")
        if not (project.config.inputs.vocals or "").strip():
            project.config.inputs.vocals = vocals_rel
            config_dirty = True

    if meta["demo_mode"] and not project.config.inputs.word_timestamps:
        wt_path = inputs_dir / "word_timestamps.json"
        if not wt_path.is_file():
            atomic_write(wt_path, "[]\n")
        project.config.inputs.word_timestamps = "inputs/word_timestamps.json"
        config_dirty = True
    elif _clear_stale_word_timestamps(project, demo_mode=meta["demo_mode"]):
        config_dirty = True
    _clear_auto_transcribe_marker(project)

    if tracklist_entries:
        tl_path = inputs_dir / "tracklist.json"
        atomic_write(tl_path, json.dumps({"tracks": tracklist_entries}, indent=2) + "\n")
        project.config.inputs.tracklist = "inputs/tracklist.json"
        config_dirty = True

    if config_dirty:
        _write_project_config(root, project.config)

    if will_sync_style:
        _sync_style_document(
            project,
            demo_mode=meta["demo_mode"],
            music_style=new_style,
            director_guidance=new_guidance,
            use_llm=False,
        )

    project.storage.push()
    _save_project_meta(
        project_id,
        music_style=new_style,
        director_guidance=new_guidance,
    )
    return build_project_detail(project_id)


_STEM_UPLOAD_SUFFIXES = mvd_stem_pack.STEM_AUDIO_SUFFIXES | mvd_stem_pack.ARCHIVE_SUFFIXES


def _is_ignored_stem_upload(raw_filename: str) -> bool:
    cleaned = raw_filename.replace("\\", "/").strip()
    if not cleaned:
        return True
    if "\x00" in cleaned:
        return False
    return mvd_stem_pack._is_ignored_entry(cleaned)


def _extract_stem_folder_hint(raw_filenames: Sequence[str]) -> str:
    folders: set[str] = set()
    for raw in raw_filenames:
        parts = [p for p in raw.replace("\\", "/").strip().split("/") if p and p not in {".", ".."}]
        if len(parts) >= 2:
            folders.add(parts[0])
    return next(iter(folders)) if len(folders) == 1 else ""


_STEM_LEADING_INDEX_RE = re.compile(r"^\s*\d+[\s._-]+")
_STEM_MIX_ALIASES = frozenset({"mix", "master", "full mix", "full_mix", "song", "track"})
_STEM_GENERIC_OTHER_LABELS = frozenset(
    {"other", "misc", "miscellaneous", "extra", "extras", "unknown", "stem", "stems", "rest"}
)


def _norm_stem_title_words(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-z0-9]+", " ", folded.casefold()).strip()
    stripped = re.sub(r"\b(?:stems?|tracks?|pack|wav|mp3|flac|audio)\b", "", cleaned)
    return " ".join(stripped.split())


def _partition_master_mix_from_stems(
    sources: Sequence[Path],
    *,
    project_title: str = "",
    folder_name: str = "",
) -> tuple[Path | None, list[Path]]:
    """Separate a bundled master mix from loose stems, staying compatible with mvdirector 1.x."""
    mvd_fn = getattr(mvd_stem_pack, "partition_master_mix_from_stems", None)
    if callable(mvd_fn):
        return cast(
            tuple[Path | None, list[Path]],
            mvd_fn(sources, project_title=project_title, folder_name=folder_name),
        )
    audio_files = [p for p in sources if p.suffix.lower() in mvd_stem_pack.STEM_AUDIO_SUFFIXES]
    recognized = [p for p in audio_files if mvd_stem_pack.classify_stem_name(p.name) != "other"]
    if len(recognized) < 3:
        return None, list(sources)
    unrecognized = [p for p in audio_files if mvd_stem_pack.classify_stem_name(p.name) == "other"]
    explicit = [
        p
        for p in unrecognized
        if mvd_stem_pack.clean_stem_label(p.name).lower() in _STEM_MIX_ALIASES
    ]
    candidate: Path | None = None
    if len(explicit) == 1:
        candidate = explicit[0]
    elif len(unrecognized) == 1:
        cand = unrecognized[0]
        cand_label = mvd_stem_pack.clean_stem_label(cand.name).lower()
        if cand_label not in _STEM_GENERIC_OTHER_LABELS:
            cand_norm = _norm_stem_title_words(cand.stem)
            folder_norm = _norm_stem_title_words(folder_name) if folder_name else ""
            title_norm = _norm_stem_title_words(project_title) if project_title else ""
            matches_folder = bool(folder_norm) and cand_norm == folder_norm
            matches_title = bool(title_norm) and cand_norm == title_norm
            indexed_recognized = sum(1 for p in recognized if _STEM_LEADING_INDEX_RE.match(p.name))
            unindexed_cand = _STEM_LEADING_INDEX_RE.match(cand.name) is None
            if matches_folder or matches_title or (indexed_recognized >= 3 and unindexed_cand):
                candidate = cand
    if candidate is None:
        return None, list(sources)
    return candidate, [p for p in sources if p != candidate]


def _sanitize_stem_upload_name(raw_filename: str) -> str:
    cleaned = raw_filename.replace("\\", "/").strip()
    if "\x00" in cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename in stem upload.",
        )
    name = Path(cleaned).name.lstrip(".")
    suffix = Path(name).suffix.lower()
    if not name or suffix not in _STEM_UPLOAD_SUFFIXES:
        allowed = ", ".join(sorted(_STEM_UPLOAD_SUFFIXES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported stem file '{raw_filename}'. Allowed formats: {allowed}.",
        )
    if len(name.encode("utf-8")) > 180:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Stem filename is too long.",
        )
    return name


def _clear_stems_dir_files(stems_dir: Path, project_root: Path) -> None:
    if not stems_dir.is_dir() or stems_dir == project_root:
        return
    stems_root = stems_dir.resolve()
    for entry in list(stems_dir.iterdir()):
        if entry.is_symlink():
            continue
        try:
            entry.resolve().relative_to(stems_root)
        except ValueError:
            continue
        if entry.is_file():
            entry.unlink(missing_ok=True)


@serialized
def upload_stem_pack(
    project_id: str,
    files: list[UploadFile],
) -> ProjectDetail:
    """Ingest a Suno/DAW multi-stem .zip archive or loose stem audio files via mvdirector 0.7+."""
    valid_files = [
        f
        for f in files
        if f is not None
        and (f.filename or "").strip()
        and not _is_ignored_stem_upload(f.filename or "")
    ]
    if not valid_files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one .zip stem pack or audio stem file (.wav, .mp3, .flac).",
        )
    if len(valid_files) > mvd_stem_pack.MAX_STEM_FILES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Too many stem files uploaded (maximum {mvd_stem_pack.MAX_STEM_FILES}).",
        )

    meta = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "stem_pack", "file_count": len(valid_files)},
        current_request_context(),
    )
    project = open_project(project_id)
    root = project.root
    inp = project.config.inputs
    inputs_dir = _require_safe_inputs_dir(project)
    stems_dir_rel = inp.stems_dir or "inputs/stems"
    stems_dir = _require_safe_project_dir(
        project, stems_dir_rel, label="stems directory", disallow_paths=(inputs_dir,)
    )
    disallow_dirs = (inputs_dir, stems_dir)
    vocals_rel = _vocals_rel(project.config)
    vocals_target = _require_safe_input_path(
        project, vocals_rel, label="vocals", disallow_paths=disallow_dirs
    )
    drums_target = _require_safe_input_path(
        project, "inputs/drums.wav", label="drums", disallow_paths=disallow_dirs
    )
    mix_target = _require_safe_input_path(
        project, inp.mix, label="mix", disallow_paths=disallow_dirs
    )
    vocals_from_mix_marker = _require_safe_input_path(
        project, "inputs/.vocals_from_mix", label="vocals marker", disallow_paths=disallow_dirs
    )
    vocals_from_stems_marker = _require_safe_input_path(
        project,
        "inputs/.vocals_from_stems",
        label="vocals stem marker",
        disallow_paths=disallow_dirs,
    )
    drums_from_stems_marker = _require_safe_input_path(
        project,
        "inputs/.drums_from_stems",
        label="drums stem marker",
        disallow_paths=disallow_dirs,
    )
    mix_from_stems_marker = _require_safe_input_path(
        project,
        "inputs/.mix_from_stems",
        label="mix stem marker",
        disallow_paths=disallow_dirs,
    )

    inputs_dir.mkdir(parents=True, exist_ok=True)
    run_tag = uuid.uuid4().hex[:8]
    staging_dir = inputs_dir / f".stem_upload_{run_tag}"
    extract_dir = inputs_dir / f".stem_extract_{run_tag}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    extract_dir.mkdir(parents=True, exist_ok=True)

    staged_paths: list[Path] = []
    staged_bytes = 0
    try:
        for idx, upload in enumerate(valid_files):
            safe_name = _sanitize_stem_upload_name(upload.filename or "")
            dest = staging_dir / safe_name
            if dest.exists():
                sub = staging_dir / f"f{idx}"
                sub.mkdir(parents=True, exist_ok=True)
                dest = sub / safe_name
            _save_upload_stream(upload, dest)
            staged_bytes += dest.stat().st_size
            if staged_bytes > mvd_stem_pack.MAX_TOTAL_STEM_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail="Stem upload exceeds the total stem pack size limit.",
                )
            staged_paths.append(dest)

        folder_hint = _extract_stem_folder_hint([u.filename or "" for u in valid_files])
        master_mix_staged, stem_staged = _partition_master_mix_from_stems(
            staged_paths,
            project_title=project.config.title,
            folder_name=folder_hint,
        )

        # Extract into an isolated directory first so failed/corrupt uploads leave existing
        # stems and audio files untouched.
        ingested = (
            mvd_stem_pack.ingest_stem_sources(stem_staged, extract_dir, overwrite=True)
            if stem_staged
            else []
        )
        if not ingested:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No supported audio stems (.wav, .mp3, .flac) were found in the upload.",
            )

        # Sanitize every extracted stem through FFmpeg (-map_metadata -1) into clean PCM WAV
        # before routing/mixing or committing into inputs/stems/.
        for idx, stem in enumerate(mvd_stem_pack.discover_stems(extract_dir)):
            clean_stem_tmp = staging_dir / f".clean_stem_{idx}_{uuid.uuid4().hex[:8]}.wav"
            try:
                _strip_audio_to_wav(stem.path, clean_stem_tmp)
                if stem.path.suffix.lower() == ".wav":
                    _atomic_replace(clean_stem_tmp, stem.path)
                else:
                    wav_dest = stem.path.with_suffix(".wav")
                    if wav_dest.exists() and wav_dest != stem.path:
                        wav_dest = stem.path.with_name(f"{stem.path.stem}_{idx}.wav")
                    _atomic_replace(clean_stem_tmp, wav_dest)
                    stem.path.unlink(missing_ok=True)
            finally:
                clean_stem_tmp.unlink(missing_ok=True)

        new_stems = mvd_stem_pack.discover_stems(extract_dir)

        # Pre-mix routed stems inside staging_dir before committing anything to inputs/stems/.
        pack_vocals = mvd_stem_pack.select_vocal_stems(new_stems)
        vocals_replaceable = (
            not vocals_target.is_file()
            or vocals_from_mix_marker.is_file()
            or vocals_from_stems_marker.is_file()
        )
        prepared_vocals: Path | None = None
        if pack_vocals and vocals_replaceable:
            prepared_vocals = staging_dir / ".routed_vocals.wav"
            mvd_stem_pack.mix_stems_to_wav([s.path for s in pack_vocals], prepared_vocals)

        pack_drums = mvd_stem_pack.select_drum_stems(new_stems)
        drums_replaceable = not drums_target.is_file() or drums_from_stems_marker.is_file()
        prepared_drums: Path | None = None
        if pack_drums and drums_replaceable:
            prepared_drums = staging_dir / ".routed_drums.wav"
            mvd_stem_pack.mix_stems_to_wav([s.path for s in pack_drums], prepared_drums)

        prepared_mix: Path | None = None
        if not mix_target.is_file() or mix_from_stems_marker.is_file():
            if master_mix_staged is not None:
                prepared_mix = staging_dir / ".routed_mix.wav"
                _convert_audio_to_wav(master_mix_staged, prepared_mix, sample_rate=44100)
            else:
                mix_stems = mvd_stem_pack.select_mix_stems(new_stems)
                if mix_stems:
                    prepared_mix = staging_dir / ".routed_mix.wav"
                    mvd_stem_pack.mix_stems_to_wav([s.path for s in mix_stems], prepared_mix)

        # Validate target stem paths inside stems_dir before clearing existing stems.
        for stem in new_stems:
            dest_stem = stems_dir / stem.path.name
            if dest_stem.is_symlink() or (dest_stem.exists() and not dest_stem.is_file()):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid or symlinked stem target path.",
                )

        # Commit: replace stems_dir contents and swap routed audio atomically.
        stems_dir.mkdir(parents=True, exist_ok=True)
        _clear_stems_dir_files(stems_dir, project.root)
        for stem in new_stems:
            os.replace(stem.path, stems_dir / stem.path.name)

        config_changed = False
        if prepared_vocals is not None:
            _atomic_replace(prepared_vocals, vocals_target)
            _clear_vocals_from_mix_marker(project)
            atomic_write(vocals_from_stems_marker, "1\n")
            if not (inp.vocals or "").strip():
                project.config.inputs.vocals = vocals_rel
                config_changed = True
        elif not pack_vocals and vocals_from_stems_marker.is_file():
            _safe_unlink_file(vocals_target)
            _safe_unlink_file(vocals_from_stems_marker)

        if prepared_drums is not None:
            _atomic_replace(prepared_drums, drums_target)
            atomic_write(drums_from_stems_marker, "1\n")
            if inp.drums != "inputs/drums.wav":
                project.config.inputs.drums = "inputs/drums.wav"
                config_changed = True
        elif not pack_drums and drums_from_stems_marker.is_file():
            _safe_unlink_file(drums_target)
            _safe_unlink_file(drums_from_stems_marker)
            if inp.drums == "inputs/drums.wav":
                project.config.inputs.drums = None
                config_changed = True

        if prepared_mix is not None:
            _atomic_replace(prepared_mix, mix_target)
            atomic_write(mix_from_stems_marker, "1\n")
            audio_polish.clear_polish_backup(project)
            _invalidate_analysis_artifacts(project)

        if prepared_vocals is not None or prepared_mix is not None:
            if _clear_stale_word_timestamps(project, demo_mode=meta["demo_mode"]):
                config_changed = True
            _clear_auto_transcribe_marker(project)

        if config_changed:
            _write_project_config(root, project.config)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        shutil.rmtree(extract_dir, ignore_errors=True)

    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def clear_stem_pack(project_id: str) -> ProjectDetail:
    """Remove all extracted stems from inputs/stems/."""
    meta = get_project_row(project_id)
    project = open_project(project_id)
    root = project.root
    inputs_dir = _require_safe_inputs_dir(project)
    stems_dir_rel = project.config.inputs.stems_dir or "inputs/stems"
    stems_dir = _require_safe_project_dir(
        project, stems_dir_rel, label="stems directory", disallow_paths=(inputs_dir,)
    )
    _clear_stems_dir_files(stems_dir, project.root)
    # Remove only audio that was derived from the stem pack; explicit uploads stay.
    derived = {
        ".mix_from_stems": project.config.inputs.mix,
        ".vocals_from_stems": _vocals_rel(project.config),
        ".drums_from_stems": "inputs/drums.wav",
    }
    cleared_audio = False
    for marker_name, audio_rel in derived.items():
        marker = _resolve_project_file_no_symlink(project, f"inputs/{marker_name}")
        if marker is not None and marker.is_file():
            audio_path = _resolve_project_file_no_symlink(project, audio_rel)
            if audio_path is not None and audio_path not in (inputs_dir, stems_dir):
                _safe_unlink_file(audio_path)
            _safe_unlink_file(marker)
            if marker_name in (".mix_from_stems", ".vocals_from_stems"):
                cleared_audio = True
            if marker_name == ".mix_from_stems":
                audio_polish.clear_polish_backup(project)
                _invalidate_analysis_artifacts(project)
    config_dirty = False
    if cleared_audio:
        if _clear_stale_word_timestamps(project, demo_mode=meta["demo_mode"]):
            config_dirty = True
        _clear_auto_transcribe_marker(project)
    if project.config.inputs.drums:
        drums_path = _resolve_project_file_no_symlink(project, project.config.inputs.drums)
        if drums_path is None or not drums_path.is_file():
            project.config.inputs.drums = None
            config_dirty = True
    if config_dirty:
        _write_project_config(root, project.config)
    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def upload_style_references(
    project_id: str,
    files: list[UploadFile],
) -> ProjectDetail:
    meta = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "style_references", "file_count": len(files)},
        current_request_context(),
    )
    project = open_project(project_id)
    inputs_dir = _require_safe_inputs_dir(project)
    _require_safe_input_path(
        project, project.config.inputs.style, label="style", disallow_paths=(inputs_dir,)
    )
    style_refs.require_safe_style_refs_paths(project)
    settings = get_settings()
    style_refs.save_style_references(
        project,
        files,
        max_images=settings.max_style_ref_images,
        max_upload_bytes=settings.max_upload_bytes,
    )
    _sync_style_document(
        project,
        demo_mode=meta["demo_mode"],
        music_style=meta["music_style"],
        director_guidance=meta["director_guidance"],
        use_llm=False,
        project_id=project_id,
    )
    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def update_style_reference_description(
    project_id: str,
    filename: str,
    description: str,
) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id)
    inputs_dir = _require_safe_inputs_dir(project)
    _require_safe_input_path(
        project, project.config.inputs.style, label="style", disallow_paths=(inputs_dir,)
    )
    style_refs.require_safe_style_refs_paths(project)
    style_refs.update_style_reference_description(project, filename, description)
    _sync_style_document(
        project,
        demo_mode=meta["demo_mode"],
        music_style=meta["music_style"],
        director_guidance=meta["director_guidance"],
        use_llm=False,
        project_id=project_id,
    )
    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def delete_style_reference(
    project_id: str,
    filename: str,
) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id)
    inputs_dir = _require_safe_inputs_dir(project)
    _require_safe_input_path(
        project, project.config.inputs.style, label="style", disallow_paths=(inputs_dir,)
    )
    style_refs.require_safe_style_refs_paths(project)
    style_refs.delete_style_reference(project, filename)
    _sync_style_document(
        project,
        demo_mode=meta["demo_mode"],
        music_style=meta["music_style"],
        director_guidance=meta["director_guidance"],
        use_llm=False,
        project_id=project_id,
    )
    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def populate_demo_sample_inputs(project_id: str) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id)
    root = project.root
    inputs_dir = _require_safe_inputs_dir(project)
    disallow_dirs = (inputs_dir,)
    stems_dir = _require_safe_project_dir(
        project,
        project.config.inputs.stems_dir or "inputs/stems",
        label="stems directory",
        disallow_paths=disallow_dirs,
    )
    mix_rel = project.config.inputs.mix
    if mix_rel and mix_rel != "inputs/mix.wav":
        _require_safe_input_path(project, mix_rel, label="mix", disallow_paths=disallow_dirs)
    will_sync_style = bool(
        style_refs.list_style_references(project) or project.config.inputs.exclusions
    )
    style_rel = project.config.inputs.style

    if project.config.mode is ProjectMode.MIX:
        mix_targets = ["inputs/mix.wav", "inputs/tracklist.json", "inputs/style.md"]
        if style_rel != "inputs/style.md" and (will_sync_style or style_rel):
            mix_targets.append(style_rel)
        for rel in mix_targets:
            _require_safe_input_path(project, rel, label="input", disallow_paths=disallow_dirs)
        style_val = (
            meta["music_style"]
            or "Continuous progressive electronic & melodic house DJ mix, 120-126 BPM"
        )
        guidance_val = (
            meta["director_guidance"]
            or "Uninhabited architectural & atmospheric visual environments with high chapter "
            "contrast and hypnotic loop motion."
        )
        try:
            synthesize_demo_mix_inputs(root, meta["title"], style_val, guidance_val)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        for sfx in SUPPORTED_TRACKLIST_SUFFIXES:
            if sfx != ".json":
                _safe_unlink_file(root / "inputs" / f"tracklist{sfx}")
        project.config.inputs.tracklist = "inputs/tracklist.json"
        project.config.video.max_clip_seconds = max(
            project.config.video.max_clip_seconds, project.config.mix.clip_seconds
        )
    else:
        std_targets = [
            "inputs/mix.wav",
            "inputs/vocals.wav",
            "inputs/drums.wav",
            "inputs/word_timestamps.json",
            "inputs/lyrics.txt",
            "inputs/style.md",
        ]
        if style_rel != "inputs/style.md" and (will_sync_style or style_rel):
            std_targets.append(style_rel)
        for rel in std_targets:
            _require_safe_input_path(project, rel, label="input", disallow_paths=disallow_dirs)
        style_val = meta["music_style"] or "Cinematic synthwave, moody electronic pop, 120 BPM"
        guidance_val = (
            meta["director_guidance"]
            or "Anamorphic 35mm film look, rain-slicked cyberpunk rooftop and neon transit car, "
            "cyan and amber contrast, dramatic rim lighting."
        )
        try:
            synthesize_demo_inputs(root, meta["title"], style_val, guidance_val)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        _clear_vocals_from_mix_marker(project)
        project.config.inputs.drums = "inputs/drums.wav"
        project.config.inputs.word_timestamps = "inputs/word_timestamps.json"

    if style_refs.list_style_references(project) or project.config.inputs.exclusions:
        _sync_style_document(
            project,
            demo_mode=meta["demo_mode"],
            music_style=style_val,
            director_guidance=guidance_val,
            exclusions=project.config.inputs.exclusions,
            use_llm=False,
            project_id=project_id,
        )
    for marker_name in (
        ".vocals_from_mix",
        ".mix_from_stems",
        ".vocals_from_stems",
        ".drums_from_stems",
    ):
        _safe_unlink_file(inputs_dir / marker_name)
    audio_polish.clear_polish_backup(project)
    _invalidate_analysis_artifacts(project)
    _clear_stems_dir_files(stems_dir, project.root)
    if project.config.mode is ProjectMode.STANDARD:
        project.config.inputs.drums = "inputs/drums.wav"
        project.config.inputs.word_timestamps = "inputs/word_timestamps.json"
    _write_project_config(root, project.config)

    project.storage.push()
    _save_project_meta(
        project_id,
        music_style=style_val,
        director_guidance=guidance_val,
    )
    return build_project_detail(project_id)


@dataclass(frozen=True)
class _PrepareInputPreservation:
    effective_overwrite: bool
    preserve_style: bool
    preserve_lyrics: bool
    preserve_vocals: bool
    style_rel: str | None
    existing_style: str | None
    lyrics_rel: str
    existing_lyrics: str


class _PreservingStemSeparator:
    """Keep a user-uploaded vocal stem intact when ``prepare`` runs with ``overwrite=False``."""

    def __init__(
        self,
        inner: mvd_stems.StemSeparator | None,
        fallback_factory: Callable[[], mvd_stems.StemSeparator],
    ) -> None:
        self._inner = inner
        self._fallback_factory = fallback_factory

    def separate(
        self,
        mix_path: Path,
        vocals_out: Path,
        *,
        drums_out: Path | None = None,
    ) -> mvd_stems.StemResult:
        if drums_out is None:
            return mvd_stems.StemResult(vocals=vocals_out, drums=None)
        sep = self._inner or self._fallback_factory()
        fd, tmp_name = tempfile.mkstemp(prefix=".mvd_vox_", suffix=".wav", dir=vocals_out.parent)
        os.close(fd)
        tmp_vox = Path(tmp_name)
        try:
            res = sep.separate(mix_path, tmp_vox, drums_out=drums_out)
            return mvd_stems.StemResult(vocals=vocals_out, drums=res.drums)
        finally:
            with suppress(OSError):
                tmp_vox.unlink(missing_ok=True)


def _plan_prepare_input_preservation(
    scoped: Project,
    meta: Mapping[str, Any],
    *,
    overwrite: bool,
    force_overwrite_existing_inputs: bool = False,
) -> _PrepareInputPreservation:
    """Compute overwrite/restore flags so ``mvd prepare`` preserves user-authored style & lyrics."""
    style_rel = scoped.config.inputs.style or None
    style_path = _resolve_project_file_no_symlink(scoped, style_rel) if style_rel else None
    existing_style = _read_optional_text(style_path) if style_path else None
    lyrics_rel = _lyrics_rel(scoped.config)
    lyrics_path = _resolve_project_file_no_symlink(scoped, lyrics_rel)
    existing_lyrics = _read_optional_text(lyrics_path) or ""
    has_custom_style = bool(
        (meta.get("music_style") or "").strip()
        or (meta.get("director_guidance") or "").strip()
        or scoped.config.inputs.exclusions
    )
    needs_lyrics = not existing_lyrics.strip() or _is_placeholder_lyrics(existing_lyrics)
    mix_rel = scoped.config.inputs.mix or ""
    mix_path = _resolve_project_file_no_symlink(scoped, mix_rel) if mix_rel else None
    mix_missing = bool(mix_rel) and (mix_path is None or not mix_path.is_file())
    vocals_rel = scoped.config.inputs.vocals or ""
    vocals_path = _resolve_project_file_no_symlink(scoped, vocals_rel) if vocals_rel else None
    vocals_missing = bool(vocals_rel) and (vocals_path is None or not vocals_path.is_file())
    vocals_from_mix_path = _resolve_project_file_no_symlink(scoped, "inputs/.vocals_from_mix")
    vocals_from_mix = vocals_from_mix_path is not None and vocals_from_mix_path.is_file()

    preserve_style = not overwrite and has_custom_style and existing_style is not None
    preserve_lyrics = not overwrite and not needs_lyrics and bool(existing_lyrics.strip())
    preserve_vocals = (
        force_overwrite_existing_inputs
        and not overwrite
        and bool(vocals_rel)
        and not vocals_missing
        and not vocals_from_mix
    )
    effective_overwrite = overwrite or (
        existing_style is not None and (needs_lyrics or mix_missing or vocals_missing)
    )
    if force_overwrite_existing_inputs and (
        (style_path is not None and style_path.is_file())
        or (lyrics_path is not None and lyrics_path.is_file())
    ):
        effective_overwrite = True

    return _PrepareInputPreservation(
        effective_overwrite=effective_overwrite,
        preserve_style=preserve_style,
        preserve_lyrics=preserve_lyrics,
        preserve_vocals=preserve_vocals,
        style_rel=style_rel,
        existing_style=existing_style,
        lyrics_rel=lyrics_rel,
        existing_lyrics=existing_lyrics,
    )


def _restore_preserved_prepare_inputs(scoped: Project, plan: _PrepareInputPreservation) -> None:
    """Restore pre-existing custom ``lyrics.txt`` and ``style.md`` after ``mvd prepare``."""
    if (
        plan.preserve_lyrics
        and _resolve_project_file_no_symlink(scoped, plan.lyrics_rel) is not None
    ):
        restored_lyrics = scoped.write_text(plan.lyrics_rel, plan.existing_lyrics)
        lyrics_marker = restored_lyrics.parent / f".{restored_lyrics.name}.inferred.json"
        _safe_unlink_file(lyrics_marker)
    if (
        plan.preserve_style
        and plan.style_rel
        and plan.existing_style is not None
        and _resolve_project_file_no_symlink(scoped, plan.style_rel) is not None
    ):
        restored_style = scoped.write_text(plan.style_rel, plan.existing_style)
        inferred_marker = restored_style.parent / f".{restored_style.name}.inferred.json"
        _safe_unlink_file(inferred_marker)


@serialized
def prepare_project_audio(
    project_id: str,
    audio_file: UploadFile,
    *,
    overwrite: bool = False,
) -> ProjectDetail:
    """One-file audio ingestion wrapping ``mvdirector.api.prepare`` (with offline Demo Mode)."""
    ctx = current_request_context()
    meta = get_project_row(project_id)
    raw_name = audio_file.filename or "audio.wav"
    ext_suffix = Path(raw_name).suffix.lower()
    if ext_suffix not in _SFX_AUDIO_SUFFIXES:
        allowed = ", ".join(sorted(_SFX_AUDIO_SUFFIXES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported audio format '{ext_suffix or raw_name}'. Allowed: {allowed}.",
        )

    project = open_project(project_id)
    if project.config.mode is ProjectMode.MIX:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "`mvd prepare` (vocal stem separation & lyric transcription) is for standard "
                "song projects. Mix mode analyzes the full mix directly without vocal stems."
            ),
        )
    inputs_dir = _require_safe_inputs_dir(project)
    _require_safe_prepare_inputs(project, disallow_paths=(inputs_dir,))
    inputs_dir.mkdir(parents=True, exist_ok=True)
    tmp_audio = inputs_dir / f".prepare_{uuid.uuid4().hex[:8]}{ext_suffix}"
    clean_mix_tmp = inputs_dir / f".prepare_clean_{uuid.uuid4().hex[:8]}.wav"

    live_music_style: str | None = None
    live_guidance: str | None = None
    try:
        _save_upload_stream(audio_file, tmp_audio)
        if not tmp_audio.is_file() or tmp_audio.stat().st_size == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded audio file is empty.",
            )
        op = OperationContext(
            operation="prepare",
            project_id=project_id,
            ctx=ctx,
            demo_mode=meta["demo_mode"],
            metadata={"overwrite": overwrite},
        )
        demo_vocals_rel: str | None = None
        demo_lyrics_rel: str | None = None
        with scoped_project(project, op) as scoped:
            scoped_inputs_dir = _require_safe_inputs_dir(scoped)
            _require_safe_prepare_inputs(scoped, disallow_paths=(scoped_inputs_dir,))
            if meta["demo_mode"]:
                mix_dest = _require_safe_input_path(
                    scoped,
                    scoped.config.inputs.mix,
                    label="mix",
                    disallow_paths=(scoped_inputs_dir,),
                )
                vocals_rel = _vocals_rel(scoped.config)
                lyrics_rel, lyrics_path = _require_safe_lyrics_path(
                    scoped, disallow_paths=(scoped_inputs_dir,)
                )
                vocals_dest = _require_safe_input_path(
                    scoped, vocals_rel, label="vocals", disallow_paths=(scoped_inputs_dir,)
                )
                _convert_audio_to_wav(tmp_audio, mix_dest)
                if overwrite or not vocals_dest.is_file():
                    if mix_dest.resolve() != vocals_dest.resolve():
                        _copy_file_atomic(mix_dest, vocals_dest)
                    atomic_write(scoped_inputs_dir / ".vocals_from_mix", "1\n")
                if scoped.config.inputs.word_timestamps:
                    wt_path = _require_safe_input_path(
                        scoped,
                        scoped.config.inputs.word_timestamps,
                        label="word timestamps",
                        disallow_paths=(scoped_inputs_dir,),
                    )
                    atomic_write(wt_path, "[]\n")
                existing_lyrics = _read_optional_text(lyrics_path) or ""
                if (
                    overwrite
                    or not existing_lyrics.strip()
                    or _is_placeholder_lyrics(existing_lyrics)
                ):
                    scoped.write_text(
                        lyrics_rel,
                        "[Intro]\n[Verse 1]\nNeon reflections across the midnight rain\n"
                        "[Chorus]\nHolding the frequency until the morning light\n",
                    )
                if not (scoped.config.inputs.vocals or "").strip():
                    demo_vocals_rel = vocals_rel
                if not (scoped.config.inputs.lyrics or "").strip():
                    demo_lyrics_rel = lyrics_rel
            else:
                _convert_audio_to_wav(tmp_audio, clean_mix_tmp)
                prep_plan = _plan_prepare_input_preservation(scoped, meta, overwrite=overwrite)
                prep_kwargs = resolve_stage_kwargs(
                    "prepare",
                    scoped,
                    op,
                    {"overwrite": prep_plan.effective_overwrite},
                    target=mvd_api.prepare,
                    positional_count=2,
                )
                try:
                    _release_local_comfy_for_llm(scoped)
                    prep_res = mvd_api.prepare(scoped, clean_mix_tmp, **prep_kwargs)
                finally:
                    _restore_preserved_prepare_inputs(scoped, prep_plan)
                _clear_vocals_from_mix_marker(scoped)
                if not (
                    prep_plan.preserve_style
                    and prep_plan.style_rel
                    and prep_plan.existing_style is not None
                ):
                    raw_style = _read_optional_text(getattr(prep_res, "style_path", None)) or ""
                    inferred_music, inferred_guidance = _parse_inferred_style(raw_style)
                    if inferred_music:
                        live_music_style = inferred_music
                    if inferred_guidance:
                        live_guidance = inferred_guidance
            audio_polish.clear_polish_backup(scoped)
            _invalidate_analysis_artifacts(scoped)
        if demo_vocals_rel is not None or demo_lyrics_rel is not None:
            if demo_vocals_rel is not None:
                project.config.inputs.vocals = demo_vocals_rel
            if demo_lyrics_rel is not None:
                project.config.inputs.lyrics = demo_lyrics_rel
            _write_project_config(project.root, project.config)
        project.storage.push()
    finally:
        with suppress(OSError):
            tmp_audio.unlink()
        with suppress(OSError):
            clean_mix_tmp.unlink()

    _save_project_meta(
        project_id,
        music_style=live_music_style,
        director_guidance=live_guidance,
    )
    return build_project_detail(project_id)


@serialized
def upload_tracklist(
    project_id: str,
    tracklist_file: UploadFile,
) -> ProjectDetail:
    """Upload and validate a WeaveShift setlist or cue sheet, switching the project to Mix Mode."""
    _ = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "source": "upload_tracklist"},
        current_request_context(),
    )
    raw_name = tracklist_file.filename or "tracklist.json"
    ext_suffix = Path(raw_name).suffix.lower()
    if ext_suffix not in mvd_tracklist.SUPPORTED_TRACKLIST_SUFFIXES:
        allowed = ", ".join(sorted(mvd_tracklist.SUPPORTED_TRACKLIST_SUFFIXES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported tracklist format '{ext_suffix or raw_name}'. Allowed: {allowed}.",
        )

    project = open_project(project_id)
    inputs_dir = _require_safe_inputs_dir(project)
    target_path = _require_safe_input_path(
        project, f"inputs/tracklist{ext_suffix}", label="tracklist", disallow_paths=(inputs_dir,)
    )
    inputs_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = inputs_dir / f".tracklist_{uuid.uuid4().hex[:8]}{ext_suffix}"

    try:
        _save_upload_stream(tracklist_file, tmp_path, max_bytes=MAX_TRACKLIST_BYTES)
        # Validate parseability before replacing any existing tracklist.
        mvd_tracklist.load_tracklist(tmp_path)
        for existing in inputs_dir.glob("tracklist.*"):
            if existing != target_path:
                _safe_unlink_file(existing)
        _atomic_replace(tmp_path, target_path)
    except MVDError as exc:
        with suppress(OSError):
            tmp_path.unlink()
        clean_err = redact_data_paths(str(exc).replace(str(tmp_path), target_path.name))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid tracklist: {clean_err}",
        ) from exc
    except Exception:
        with suppress(OSError):
            tmp_path.unlink()
        raise

    cfg = project.config
    cfg.mode = ProjectMode.MIX
    cfg.inputs.tracklist = project.rel(target_path)
    cfg.video.max_clip_seconds = max(cfg.video.max_clip_seconds, cfg.mix.clip_seconds)
    _write_project_config(project.root, cfg)
    project.storage.push()
    _save_project_meta(project_id, mode=ProjectMode.MIX)
    return build_project_detail(project_id)


@serialized
def clear_tracklist(project_id: str) -> ProjectDetail:
    """Remove any uploaded tracklist file and clear ``inputs.tracklist``."""
    _ = get_project_row(project_id)
    project = open_project(project_id)
    inputs_dir = _require_safe_inputs_dir(project)
    if inputs_dir.is_dir():
        for existing in inputs_dir.glob("tracklist.*"):
            _safe_unlink_file(existing)
    cfg = project.config
    cfg.inputs.tracklist = None
    _write_project_config(project.root, cfg)
    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


def _measure_vocal_register_hint(vocals_path: Path | None) -> str | None:
    """Measure vocal register from an isolated vocal stem for audio-native LLM alignment."""
    if vocals_path is None or not vocals_path.is_file():
        return None
    estimate_fn = getattr(mvd_audio_analysis, "estimate_vocal_pitch_hz", None)
    describe_fn = getattr(mvd_audio_analysis, "describe_vocal_register", None)
    if not callable(estimate_fn) or not callable(describe_fn):
        return None
    try:
        audio, sr = sf.read(vocals_path, dtype="float32", always_2d=True)
        mono = audio.mean(axis=1)
        f0_hz = estimate_fn(mono, int(sr))
        if f0_hz is None:
            return None
        hint = describe_fn([], solo_f0_hz=f0_hz)
        return str(hint) if hint else None
    except Exception as exc:  # noqa: BLE001 - best-effort acoustic hint
        logger.debug("Skipping vocal register measurement for %s: %s", vocals_path.name, exc)
        return None


_STYLE_ONLY_AUDIO_MAX_SECONDS = 120.0


def _encode_style_only_audio_b64(audio_path: Path) -> str:
    """Encode a bounded audio excerpt as base64 MP3 for style-only LLM analysis."""
    block = mvd_audio_block(audio_path, max_seconds=_STYLE_ONLY_AUDIO_MAX_SECONDS)
    return str(block["source"]["data"])


@serialized
def prepare_project_from_audio(
    project_id: str,
    *,
    overwrite: bool = True,
    separate_drums: bool = False,
) -> PrepareResultOut:
    """Run mvdirector.api.prepare to separate stems, transcribe vocals, and infer lyrics/style."""
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.mode is ProjectMode.MIX:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "`mvd prepare` (vocal stem separation & lyric transcription) is for standard "
                "song projects. Mix mode analyzes the full mix directly without vocal stems."
            ),
        )

    inputs_dir = _require_safe_inputs_dir(project)
    _require_safe_prepare_inputs(project, disallow_paths=(inputs_dir,))
    if separate_drums and not project.config.inputs.drums:
        _require_safe_input_path(
            project, "inputs/drums.wav", label="drums", disallow_paths=(inputs_dir,)
        )
    if meta["demo_mode"] and not project.config.inputs.word_timestamps:
        _require_safe_input_path(
            project,
            "inputs/word_timestamps.json",
            label="word timestamps",
            disallow_paths=(inputs_dir,),
        )
    mix_path = _require_safe_input_path(
        project, project.config.inputs.mix, label="mix", disallow_paths=(inputs_dir,)
    )
    if not mix_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload a Full Audio Track (Mix) first before running Prepare.",
        )

    config_dirty = False
    if separate_drums and not project.config.inputs.drums:
        project.config.inputs.drums = "inputs/drums.wav"
        config_dirty = True
    if meta["demo_mode"] and not project.config.inputs.word_timestamps:
        project.config.inputs.word_timestamps = "inputs/word_timestamps.json"
        config_dirty = True
    if config_dirty:
        _write_project_config(project.root, project.config)
        project.storage.push()
        project = open_project(project_id)

    op = OperationContext(
        operation="prepare",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        metadata={"overwrite": overwrite, "separate_drums": separate_drums},
    )
    audio_intel: AudioIntelResult | None = None
    pending_lyrics_rel: str | None = None
    new_music_style: str = meta["music_style"]
    new_guidance: str = meta["director_guidance"]
    with scoped_project(project, op) as scoped:
        scoped_inputs_dir = _require_safe_inputs_dir(scoped)
        _require_safe_prepare_inputs(scoped, disallow_paths=(scoped_inputs_dir,))
        prep_plan = _plan_prepare_input_preservation(
            scoped,
            meta,
            overwrite=overwrite,
            force_overwrite_existing_inputs=True,
        )
        try:
            if meta["demo_mode"]:
                lyrics_hint, _ = mvd_tuning.read_optional_project_inputs(scoped)
                demo_prep_kwargs = resolve_stage_kwargs(
                    "prepare",
                    scoped,
                    op,
                    {
                        "overwrite": prep_plan.effective_overwrite,
                        "separator": DemoStemSeparator(),
                        "transcriber": DemoTranscriber(lyrics_hint=lyrics_hint),
                        "llm": None,
                    },
                    target=mvd_api.prepare,
                )
                if prep_plan.preserve_vocals:
                    demo_prep_kwargs["separator"] = _PreservingStemSeparator(
                        demo_prep_kwargs.get("separator"),
                        DemoStemSeparator,
                    )
                res = mvd_api.prepare(scoped, **demo_prep_kwargs)
            else:
                settings = get_settings()
                stored_studio = studio_settings.load_studio_settings()
                prep_cfg = scoped.config.model_copy(deep=True)
                prep_cfg.prepare.whisper_model = (
                    stored_studio.active_transcription_model()
                    or settings.whisper_model
                    or _default_transcription_model()
                )
                if settings.stem_model:
                    prep_cfg.prepare.stem_model = settings.stem_model
                prep_cfg.prepare.stem_device = cast(
                    Literal["auto", "cpu", "cuda", "mps"], settings.stem_device
                )
                prep_project = Project(
                    scoped.root, prep_cfg, state=scoped.state, storage=scoped.storage
                )
                live_prep_kwargs = resolve_stage_kwargs(
                    "prepare",
                    prep_project,
                    op,
                    {"overwrite": prep_plan.effective_overwrite},
                    target=mvd_api.prepare,
                )
                hook = get_extensions().execution_hook
                remote_separate = getattr(hook, "separate_stems", None)
                remote_transcribe = getattr(hook, "transcribe_audio", None)
                if "separator" not in live_prep_kwargs and callable(remote_separate):
                    _remote_sep_fn = remote_separate

                    class _HookedStemSeparator:
                        def separate(
                            self,
                            src_mix: Path,
                            vocals_out: Path,
                            *,
                            drums_out: Path | None = None,
                        ) -> mvd_stems.StemResult:
                            handled = False
                            try:
                                handled = bool(
                                    _remote_sep_fn(
                                        project_id=project_id,
                                        project=prep_project,
                                        mix_path=src_mix,
                                        vocals_out=vocals_out,
                                        drums_out=drums_out,
                                        model=prep_cfg.prepare.stem_model,
                                        device=prep_cfg.prepare.stem_device,
                                    )
                                )
                            except ComfyCancelledError:
                                raise  # user paused: never fall back to slow local CPU work
                            except Exception as exc:  # noqa: BLE001
                                logger.warning(
                                    "Remote stem separation hook failed for project %s (%s); "
                                    "falling back to local separator.",
                                    _sanitize_log_value(project_id),
                                    _sanitize_log_value(exc),
                                )
                            if handled and vocals_out.is_file():
                                return mvd_stems.StemResult(
                                    vocals=vocals_out,
                                    drums=drums_out
                                    if (drums_out and drums_out.is_file())
                                    else None,
                                )
                            fallback = mvd_stems.DemucsSeparator(
                                model=prep_cfg.prepare.stem_model,
                                device=prep_cfg.prepare.stem_device,
                            )
                            return fallback.separate(src_mix, vocals_out, drums_out=drums_out)

                    live_prep_kwargs["separator"] = _HookedStemSeparator()
                if "transcriber" not in live_prep_kwargs and callable(remote_transcribe):
                    _remote_tr_fn = remote_transcribe

                    class _HookedTranscriber:
                        def transcribe(self, src_audio: Path) -> mvd_audio_lyrics.Transcript:
                            try:
                                remote_res = _remote_tr_fn(
                                    project_id=project_id,
                                    project=prep_project,
                                    audio_path=src_audio,
                                    model_size=prep_cfg.prepare.whisper_model,
                                    language=prep_cfg.prepare.whisper_language,
                                    multilingual=prep_cfg.prepare.whisper_multilingual,
                                )
                                if remote_res is not None:
                                    return remote_res
                            except ComfyCancelledError:
                                raise  # user paused: never fall back to slow local CPU work
                            except Exception as exc:  # noqa: BLE001
                                logger.warning(
                                    "Remote transcription hook failed for project %s (%s); "
                                    "falling back to local transcriber.",
                                    _sanitize_log_value(project_id),
                                    _sanitize_log_value(exc),
                                )
                            fallback = mvd_audio_lyrics.WhisperTranscriber(
                                model_size=prep_cfg.prepare.whisper_model,
                                language=prep_cfg.prepare.whisper_language,
                                multilingual=prep_cfg.prepare.whisper_multilingual,
                                stall_timeout_seconds=prep_cfg.prepare.whisper_stall_timeout_seconds,
                            )
                            return fallback.transcribe(src_audio)

                    live_prep_kwargs["transcriber"] = _HookedTranscriber()
                if prep_plan.preserve_vocals:
                    live_prep_kwargs["separator"] = _PreservingStemSeparator(
                        live_prep_kwargs.get("separator"),
                        lambda: mvd_stems.DemucsSeparator(
                            model=prep_cfg.prepare.stem_model,
                            device=prep_cfg.prepare.stem_device,
                        ),
                    )
                _release_local_comfy_for_llm(prep_project)
                res = mvd_api.prepare(prep_project, **live_prep_kwargs)
                if prep_plan.preserve_lyrics and prep_plan.preserve_style:
                    audio_intel = None
                else:
                    whisper_lyrics = (
                        prep_plan.existing_lyrics
                        if prep_plan.preserve_lyrics
                        else (_read_optional_text(res.lyrics_path) or "")
                    )
                    vocals_rel = scoped.config.inputs.vocals or ""
                    vocals_path = (
                        _resolve_project_file_no_symlink(scoped, vocals_rel) if vocals_rel else None
                    )
                    vocal_register_hint = _measure_vocal_register_hint(vocals_path)
                    if prep_plan.preserve_lyrics:
                        audio_intel = analyze_audio_with_llm(
                            mix_path=mix_path,
                            vocals_path=None,
                            whisper_lyrics=whisper_lyrics,
                            tempo_bpm=res.tempo_bpm,
                            settings=settings,
                            vocal_register_hint=vocal_register_hint,
                            audio_encoder=_encode_style_only_audio_b64,
                        )
                    else:
                        audio_intel = analyze_audio_with_llm(
                            mix_path=mix_path,
                            vocals_path=vocals_path,
                            whisper_lyrics=whisper_lyrics,
                            tempo_bpm=res.tempo_bpm,
                            settings=settings,
                            vocal_register_hint=vocal_register_hint,
                        )
                    if (
                        audio_intel is not None
                        and audio_intel.lyrics
                        and not prep_plan.preserve_lyrics
                    ):
                        atomic_write(res.lyrics_path, audio_intel.lyrics.strip() + "\n")
        finally:
            _restore_preserved_prepare_inputs(scoped, prep_plan)
            if not prep_plan.preserve_lyrics:
                prep_lyrics_rel = _lyrics_rel(scoped.config)
                prep_lyrics_file = _resolve_project_file_no_symlink(scoped, prep_lyrics_rel)
                if prep_lyrics_file is not None:
                    _invalidate_analysis_if_lyrics_stale(
                        scoped,
                        _read_optional_text(prep_lyrics_file) or "",
                        skip_if_untouched_empty=True,
                    )

        _clear_vocals_from_mix_marker(scoped)
        if (
            prep_plan.preserve_style
            and prep_plan.style_rel
            and prep_plan.existing_style is not None
        ):
            new_music_style = meta["music_style"]
            new_guidance = meta["director_guidance"]
        else:
            raw_style = _read_optional_text(res.style_path) or ""
            inferred_music, inferred_guidance = _parse_inferred_style(raw_style)
            if audio_intel is not None:
                if audio_intel.music_style:
                    inferred_music = audio_intel.music_style
                if audio_intel.director_guidance:
                    inferred_guidance = audio_intel.director_guidance
            new_music_style = inferred_music or meta["music_style"]
            new_guidance = inferred_guidance or meta["director_guidance"]
            _sync_style_document(
                scoped,
                demo_mode=meta["demo_mode"],
                music_style=new_music_style,
                director_guidance=new_guidance,
                use_llm=False,
            )
        if (
            not (scoped.config.inputs.lyrics or "").strip()
            and getattr(res, "lyrics_path", None) is not None
            and res.lyrics_path.is_file()
        ):
            pending_lyrics_rel = scoped.rel(res.lyrics_path)
        scoped.storage.push()
    if pending_lyrics_rel is not None:
        project.config.inputs.lyrics = pending_lyrics_rel
        _write_project_config(project.root, project.config)
        project.storage.push()
    _save_project_meta(
        project_id,
        music_style=new_music_style,
        director_guidance=new_guidance,
    )
    return PrepareResultOut(
        tempo_bpm=res.tempo_bpm,
        duration=res.duration,
        vocal_windows=res.vocal_windows,
        transcribed_words=res.transcribed_words,
        inferred_with_llm=res.inferred_with_llm,
        project=build_project_detail(project_id),
    )


@serialized
def tune_project(
    project_id: str,
    *,
    apply: bool = False,
    force: bool = False,
) -> TuneResultOut:
    """Profile track characteristics and preview or apply tuning via mvdirector.api.tune."""
    meta = get_project_row(project_id)
    project = open_project(project_id)

    inputs_dir = _require_safe_inputs_dir(project)
    disallow_dirs = (inputs_dir,)
    _require_safe_input_path(
        project, project.config.inputs.style, label="style", disallow_paths=disallow_dirs
    )
    _require_safe_lyrics_path(project, disallow_paths=disallow_dirs)
    if _is_unsafe_local_state_file(project, "analysis.json"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project analysis path must be a regular file inside the project workspace.",
        )

    has_custom_style = bool(
        meta["music_style"].strip()
        or meta["director_guidance"].strip()
        or style_refs.list_style_references(project)
    )
    if has_custom_style:
        _sync_style_document(
            project,
            demo_mode=meta["demo_mode"],
            music_style=meta["music_style"],
            director_guidance=meta["director_guidance"],
            use_llm=False,
        )

    res = mvd_api.tune(project, apply=apply, force=force)
    if has_custom_style or res.applied_to_yaml:
        project.storage.push()
    if res.applied_to_yaml:
        _save_project_meta(project_id)
    return TuneResultOut(
        profile=res.profile,
        adjustments=[TuneAdjustmentOut(**asdict(a)) for a in res.adjustments],
        applied_to_yaml=res.applied_to_yaml,
        report=res.report,
        project=build_project_detail(project_id),
    )


def _compute_optimized_pipeline(
    project: Project,
    *,
    comfy_url: str | None,
    llm_enabled: bool,
    mode: ProjectMode,
    demo_mode: bool,
    respect_existing: bool,
    is_override: bool = False,
) -> tuple[mvd_setup.SetupOptions, mvd_setup.ComfyProbe | None]:
    """Compute recommended pipeline settings via ``mvdirector.setup.optimize_setup_options``."""
    stored = studio_settings.load_studio_settings()
    probe: mvd_setup.ComfyProbe | None = None
    effective_url = (comfy_url or "").strip() or project.config.comfy.base_url
    if not demo_mode and effective_url:
        try:
            validated_url = _validate_comfy_url(effective_url)
            comfy_headers = _studio_comfy_headers_for_url(
                stored, validated_url, is_override=is_override
            )
            probe = mvd_setup.probe_comfy(
                validated_url,
                headers=comfy_headers or None,
                timeout=3.0,
            )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - unreachable ComfyUI must not block auto-optimize
            logger.debug(
                "ComfyUI probe skipped during auto-optimize (%s): %s",
                redact_url(effective_url),
                exc,
            )
            probe = None

    existing_cfg = mvd_setup.read_project_yaml(project.root) if respect_existing else None
    optimized = mvd_setup.optimize_setup_options(
        mvd_setup.SetupOptions(
            mode=mode,
            comfy_url=effective_url or None,
            llm_enabled=llm_enabled,
        ),
        comfy_probe=probe,
        project_mode=mode,
        existing_config=existing_cfg,
    )
    return optimized, probe


@serialized
def auto_optimize_project(
    project_id: str,
    req: AutoOptimizeRequest,
) -> AutoOptimizeResultOut:
    """Compute (and optionally persist) recommended pipeline settings using live GPU VRAM."""
    meta = get_project_row(project_id)
    has_override_comfy = bool(req.comfy_url and req.comfy_url.strip())
    if req.apply or has_override_comfy:
        get_extensions().execution_hook.check_policy(
            "update_mode",
            {"project_id": project_id, "operation": "auto_optimize", "apply": req.apply},
            current_request_context(),
        )
    project = open_project(project_id, read_only=not req.apply)
    cfg = project.config
    demo_mode = bool(meta["demo_mode"])
    target_comfy_url = (
        req.comfy_url.strip() if has_override_comfy and req.comfy_url else cfg.comfy.base_url
    )
    target_llm_enabled = cfg.llm.enabled if req.llm_enabled is None else bool(req.llm_enabled)

    optimized, probe = _compute_optimized_pipeline(
        project,
        comfy_url=target_comfy_url,
        llm_enabled=target_llm_enabled,
        mode=cfg.mode,
        demo_mode=demo_mode,
        respect_existing=req.respect_existing,
        is_override=has_override_comfy,
    )

    cache_enabled = (
        optimized.comfy_cache_enabled
        if optimized.comfy_cache_enabled is not None
        else cfg.comfy.cache_enabled
    )
    dedup_uploads = (
        optimized.comfy_dedup_uploads
        if optimized.comfy_dedup_uploads is not None
        else cfg.comfy.dedup_uploads
    )
    sort_batch = (
        optimized.comfy_sort_batch_for_cache
        if optimized.comfy_sort_batch_for_cache is not None
        else cfg.comfy.sort_batch_for_cache
    )
    min_free_vram = (
        optimized.comfy_min_free_vram_gb
        if optimized.comfy_min_free_vram_gb is not None
        else (cfg.comfy.min_free_vram_gb if req.respect_existing else None)
    )
    vision_blind = (
        optimized.qc_vision_blind_observer
        if optimized.qc_vision_blind_observer is not None
        else cfg.qc.vision_blind_observer
    )
    in_place_repair = (
        optimized.retry_in_place_repair
        if optimized.retry_in_place_repair is not None
        else cfg.retry.in_place_repair
    )

    updated_project: ProjectDetail | None = None
    if req.apply:
        cfg.comfy.cache_enabled = cache_enabled
        cfg.comfy.dedup_uploads = dedup_uploads
        cfg.comfy.sort_batch_for_cache = sort_batch
        cfg.comfy.min_free_vram_gb = min_free_vram
        cfg.qc.vision_blind_observer = vision_blind
        cfg.retry.in_place_repair = in_place_repair
        _write_project_config(project.root, cfg)
        project.storage.push()
        _save_project_meta(project_id)
        updated_project = build_project_detail(project_id)

    return AutoOptimizeResultOut(
        cache_enabled=cache_enabled,
        dedup_uploads=dedup_uploads,
        sort_batch_for_cache=sort_batch,
        min_free_vram_gb=min_free_vram,
        vision_blind_observer=vision_blind,
        in_place_repair=in_place_repair,
        probed_vram_total_gb=probe.vram_total_gb if probe and probe.reachable else None,
        probed_vram_free_gb=probe.vram_free_gb if probe and probe.reachable else None,
        comfy_reachable=bool(probe and probe.reachable),
        applied=req.apply,
        project=updated_project,
    )


@serialized
def update_project_mode(
    project_id: str,
    *,
    demo_mode: bool,
    mode: ProjectMode | None = None,
    auto_tune: bool | None = None,
    comfy_url: str | None = None,
    llm_provider: str | None = None,
    llm_model: str | None = None,
    llm_base_url: str | None = None,
    llm_enabled: bool | None = None,
    llm_stream: bool | None = None,
    llm_max_tokens: int | None = None,
    update_llm_max_tokens: bool = False,
    auto_optimize: bool = True,
    lipsync_backend: str | None = None,
    mix_config: MixConfigUpdate | None = None,
) -> ProjectDetail:
    meta = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "update_mode",
        {
            "project_id": project_id,
            "demo_mode": demo_mode,
            "comfy_url": comfy_url,
            "llm_provider": llm_provider,
            "llm_model": llm_model,
            "llm_base_url": llm_base_url,
            "llm_enabled": llm_enabled,
        },
        current_request_context(),
    )
    project = open_project(project_id, read_only=True)
    root = project.root
    cfg = project.config
    stored = studio_settings.load_studio_settings()

    has_explicit_url = bool(comfy_url is not None and comfy_url.strip())
    if has_explicit_url and comfy_url is not None:
        cfg.comfy.base_url = _validate_comfy_url(comfy_url)
    elif not demo_mode and stored.active_media_base_url() and meta["demo_mode"]:
        cfg.comfy.base_url = _validate_comfy_url(stored.active_media_base_url() or "")
        has_explicit_url = True

    if mode is not None:
        cfg.mode = mode
        if mode is ProjectMode.MIX:
            cfg.video.max_clip_seconds = max(cfg.video.max_clip_seconds, cfg.mix.clip_seconds)
    if auto_tune is not None:
        cfg.auto_tune = auto_tune

    visual_source_before = cfg.mix.visual_source
    _apply_mix_config_update(cfg, mix_config)
    visual_source_changed = cfg.mix.visual_source != visual_source_before

    if lipsync_backend in ("mediapipe", "stable_syncnet"):
        cfg.qc.lipsync_backend = lipsync_backend  # type: ignore[assignment]

    if demo_mode:
        try:
            cfg.comfy.workflows = ensure_demo_workflows(root)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        cfg.llm.enabled = False
        cfg.comfy.poll_interval = 0.0
        cfg.qc.on_missing_dependency = "skip"
    else:
        try:
            _seed_studio_workflows(root)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        if cfg.comfy.workflows == DEMO_WORKFLOWS_MAP or any(
            v.startswith("demo_") for v in cfg.comfy.workflows.values()
        ):
            cfg.comfy.workflows = live_workflows_map()
        cfg.llm.enabled = True if llm_enabled is None else llm_enabled
        if cfg.comfy.poll_interval <= 0.0:
            cfg.comfy.poll_interval = LIVE_POLL_INTERVAL_SECONDS
        cfg.qc.face_backend = "mediapipe"
        if lipsync_backend is None and (
            meta["demo_mode"] or cfg.qc.lipsync_backend not in ("mediapipe", "stable_syncnet")
        ):
            # Demo projects never chose a lip-sync backend; Live projects keep the one they have.
            cfg.qc.lipsync_backend = default_lipsync_backend()
        _apply_lipsync_gating(cfg)
        cfg.qc.on_missing_dependency = "fail"
        if cfg.inputs.word_timestamps == "inputs/word_timestamps.json":
            wt_file = _resolve_project_file_no_symlink(project, "inputs/word_timestamps.json")
            wt_text = _read_optional_text(wt_file) if wt_file is not None else None
            if wt_text is None or wt_text.strip() == "[]":
                cfg.inputs.word_timestamps = None
        prev_llm_provider = cfg.llm.provider
        prev_llm_base_url = cfg.llm.base_url
        if llm_provider is not None:
            cfg.llm.provider = llm_provider  # type: ignore[assignment]
        elif meta["demo_mode"] and stored.llm_provider:
            cfg.llm.provider = stored.llm_provider  # type: ignore[assignment]
        if llm_model is not None:
            cleaned_model = studio_settings.validate_llm_model_name(llm_model, "llm_model")
            if cleaned_model:
                cfg.llm.model = cleaned_model
        elif meta["demo_mode"] and stored.llm_model:
            cfg.llm.model = stored.llm_model
        elif not cfg.llm.model.strip():
            active_meta = _llm_metadata(cfg.llm.provider)
            if active_meta is not None and active_meta.is_local and active_meta.model_placeholder:
                cfg.llm.model = active_meta.model_placeholder
        _apply_llm_batch_size(cfg)
        if llm_base_url is not None:
            cfg.llm.base_url = (
                _validate_project_llm_base_url(cfg.llm.provider, llm_base_url, stored)
                if llm_base_url.strip()
                else None
            )
        elif (
            meta["demo_mode"]
            and not cfg.llm.base_url
            and stored.llm_base_url
            and cfg.llm.provider == stored.llm_provider
        ):
            cfg.llm.base_url = stored.llm_base_url
        elif (
            cfg.llm.provider != prev_llm_provider
            and cfg.llm.base_url
            and not _same_studio_llm_origin(
                stored, cfg.llm.base_url, provider=cfg.llm.provider, is_override=True
            )
        ):
            cfg.llm.base_url = None
        curr_meta = _llm_metadata(cfg.llm.provider)
        if (cfg.llm.provider != prev_llm_provider or cfg.llm.base_url != prev_llm_base_url) and (
            curr_meta is None
            or not curr_meta.requires_base_url
            or not _same_studio_llm_origin(
                stored, cfg.llm.base_url, provider=cfg.llm.provider, is_override=True
            )
        ):
            cfg.llm.api_key_env = None
        if llm_stream is not None:
            cfg.llm.stream = bool(llm_stream)
        elif meta["demo_mode"]:
            cfg.llm.stream = bool(stored.llm_stream)
        if meta["demo_mode"]:
            _apply_studio_aux_llms(cfg, stored)
        if update_llm_max_tokens or llm_max_tokens is not None:
            if llm_max_tokens is not None:
                cfg.llm.max_tokens = llm_max_tokens
            else:
                _clear_llm_max_tokens_if_supported(cfg.llm)
        if auto_optimize:
            optimized, _ = _compute_optimized_pipeline(
                project,
                comfy_url=cfg.comfy.base_url,
                llm_enabled=cfg.llm.enabled,
                mode=cfg.mode,
                demo_mode=False,
                respect_existing=False,
                is_override=bool(comfy_url is not None and comfy_url.strip()),
            )
            if optimized.comfy_dedup_uploads is not None:
                cfg.comfy.dedup_uploads = optimized.comfy_dedup_uploads
            if optimized.comfy_cache_enabled is not None:
                cfg.comfy.cache_enabled = optimized.comfy_cache_enabled
            if optimized.comfy_sort_batch_for_cache is not None:
                cfg.comfy.sort_batch_for_cache = optimized.comfy_sort_batch_for_cache
            if optimized.comfy_min_free_vram_gb is not None:
                cfg.comfy.min_free_vram_gb = optimized.comfy_min_free_vram_gb
            if optimized.qc_vision_blind_observer is not None:
                cfg.qc.vision_blind_observer = optimized.qc_vision_blind_observer
            if optimized.retry_in_place_repair is not None:
                cfg.retry.in_place_repair = optimized.retry_in_place_repair

    # After workflows (including a newly chosen lip-sync workflow) are settled.
    _apply_workflow_size_grid(root, cfg)
    _write_project_config(
        root,
        cfg,
        explicit_comfy_url=has_explicit_url,
        explicit_llm_base_url=llm_base_url is not None,
    )
    project.storage.push()
    _save_project_meta(project_id, demo_mode=demo_mode, mode=cfg.mode)
    if visual_source_changed:
        _sync_approvals_for_visual_source(project_id, open_project(project_id))
    return build_project_detail(project_id)


_PIPELINE_SETTING_TARGETS: dict[str, tuple[str, str]] = {
    "vocals": ("planning", "vocals"),
    "closeup_face_panel": ("reference", "closeup_face_panel"),
    "reference_background": ("reference", "background"),
    "reference_layout": ("reference", "layout"),
    "llm_stream": ("llm", "stream"),
    "llm_max_tokens": ("llm", "max_tokens"),
    "phrase_dp_slicing": ("video", "phrase_dp_slicing"),
    "prefer_vocal_onset": ("video", "prefer_vocal_onset"),
    "broll_min_clip_seconds": ("video", "broll_min_clip_seconds"),
    "audio_listen": ("planning", "audio_listen"),
    "max_props": ("planning", "max_props"),
    "opening_seconds": ("planning", "opening_seconds"),
    "pin_character_details": ("planning", "pin_character_details"),
    "audio_vae_offset_seconds": ("video", "audio_vae_offset_seconds"),
    "audio_mirror_pad": ("video", "audio_mirror_pad"),
    "sync_delay_compensation": ("video", "sync_delay_compensation"),
    "lipsync_min_confidence": ("qc.video", "lipsync_min_confidence"),
    "desync_face_fraction_min": ("qc.video", "desync_face_fraction_min"),
    "transition": ("video", "transition"),
    "transition_seconds": ("video", "transition_seconds"),
    "color_grade": ("video", "color_grade"),
    "film_grain": ("video", "film_grain"),
    "step_down_fps": ("video", "step_down_fps"),
    "fps_rational": ("video", "fps_rational"),
    "paper_grain_strength": ("video", "paper_grain_strength"),
    "letterbox_aspect": ("video", "letterbox_aspect"),
    "color_drift_correction": ("video", "color_drift_correction"),
    "live_action_color_match": ("video", "live_action_color_match"),
    "strip_metadata": ("video", "strip_metadata"),
    "encoder": ("video", "encoder"),
    "assembly_workers": ("video", "assembly_workers"),
    "assembly_intercut": ("video", "assembly_intercut"),
    "assembly_intercut_min_intensity": ("video", "assembly_intercut_min_intensity"),
    "assembly_intercut_anticipation_frames": ("video", "assembly_intercut_anticipation_frames"),
    "vision_identity": ("qc", "vision_identity"),
    "vision_blind_observer": ("qc", "vision_blind_observer"),
    "opening_threshold_margin": ("qc", "opening_threshold_margin"),
    "opening_extra_attempts": ("retry", "opening_extra_attempts"),
    "keep_still_on_video_fail": ("retry", "keep_still_on_video_fail"),
    "max_still_restarts": ("retry", "max_still_restarts"),
    "max_gpu_seconds_per_run": ("retry", "max_gpu_seconds_per_run"),
    "in_place_repair": ("retry", "in_place_repair"),
    "lipsync_fallback_mode": ("retry", "lipsync_fallback_mode"),
    "smart_cutaway_rescue": ("retry", "smart_cutaway_rescue"),
    "smart_cutaway_max_correlation": ("retry", "smart_cutaway_max_correlation"),
    "keep_vision_passing_lipsync": ("retry", "keep_vision_passing_lipsync"),
    "cleanup_after_download": ("comfy", "cleanup_after_download"),
    "reference_notation": ("comfy", "reference_notation"),
    "still_prompt_cue": ("comfy", "still_prompt_cue"),
    "motion_prompt_cue": ("comfy", "motion_prompt_cue"),
    "skip_lipsync_when_mouth_hidden": ("routing", "skip_lipsync_when_mouth_hidden"),
    "enforce_approved_anchors": ("routing", "enforce_approved_anchors"),
    "i2v_fps": ("video", "i2v_fps"),
    "nag_enabled": ("comfy", "nag_enabled"),
    "cache_enabled": ("comfy", "cache_enabled"),
    "dedup_uploads": ("comfy", "dedup_uploads"),
    "sort_batch_for_cache": ("comfy", "sort_batch_for_cache"),
    "min_free_vram_gb": ("comfy", "min_free_vram_gb"),
    "max_prompt_chars": ("comfy", "max_prompt_chars"),
    "mix_visual_source": ("mix", "visual_source"),
    "mix_clips_per_segment": ("mix", "clips_per_segment"),
    "mix_clip_seconds": ("mix", "clip_seconds"),
    "mix_xfade_seconds": ("mix", "xfade_seconds"),
    "mix_loop_blend": ("mix", "loop_blend"),
    "mix_beat_pulse": ("mix", "beat_pulse"),
    "mix_hud_enabled": ("mix.hud", "enabled"),
    "mix_hud_show_title": ("mix.hud", "show_title"),
    "mix_hud_watermark": ("mix.hud", "watermark"),
    "mix_hud_show_spectrum": ("mix.hud", "show_spectrum"),
    "mix_hud_position": ("mix.hud", "position"),
}

_NULLABLE_PIPELINE_SETTINGS = frozenset(
    {
        "llm_max_tokens",
        "max_gpu_seconds_per_run",
        "min_free_vram_gb",
        "max_prompt_chars",
        "broll_min_clip_seconds",
        "i2v_fps",
        "vision_spec",
        "vision_artifacts",
        "vision_character",
        "qc_llm",
        "audio_llm",
        "step_down_fps",
        "fps_rational",
        "still_prompt_cue",
        "motion_prompt_cue",
    }
)


@serialized
def update_pipeline_settings(
    project_id: str,
    req: UpdatePipelineSettingsRequest,
) -> ProjectDetail:
    """Update mvdirector 0.8+ audio/sync, finishing, QC/retry, and ComfyUI settings."""
    meta = get_project_row(project_id)
    provided = req.model_fields_set
    if not provided:
        return build_project_detail(project_id)

    get_extensions().execution_hook.check_policy(
        "update_mode",
        {"project_id": project_id, "fields": sorted(provided)},
        current_request_context(),
    )
    project = open_project(project_id)
    cfg = project.config
    visual_source_before = cfg.mix.visual_source
    changed = False

    _WORKFLOW_BINDING_FIELDS = {
        "lipsync_workflow": "lipsync",
        "upscale_workflow": "upscale",
        "hero_video_workflow": "hero_video",
        "broll_video_workflow": "broll_video",
        "plates_image_workflow": "plates_image",
        "draft_video_workflow": "draft_video",
        "skin_fix_workflow": "skin_fix",
    }
    _OPTIONAL_WORKFLOW_KEYS = frozenset(
        {"upscale", "hero_video", "broll_video", "plates_image", "draft_video", "skin_fix"}
    )
    for field_name in provided:
        if field_name in _WORKFLOW_BINDING_FIELDS:
            wf_key = _WORKFLOW_BINDING_FIELDS[field_name]
            raw_wf = getattr(req, field_name)
            cleaned_wf = (raw_wf or "").strip() if isinstance(raw_wf, str) else ""
            if not cleaned_wf:
                if wf_key in _OPTIONAL_WORKFLOW_KEYS and wf_key in cfg.comfy.workflows:
                    del cfg.comfy.workflows[wf_key]
                    changed = True
                elif wf_key == "lipsync" and raw_wf is not None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            "lipsync_workflow cannot be empty; select a valid .bindings.json file."
                        ),
                    )
                continue
            if cfg.comfy.workflows.get(wf_key) == cleaned_wf:
                continue
            if meta["demo_mode"]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Switch to Live GPU mode before configuring custom ComfyUI workflows.",
                )
            validated_wf = _validate_workflow_bindings_filename(project, cleaned_wf, wf_key)
            cfg.comfy.workflows[wf_key] = validated_wf
            changed = True
            continue
        if field_name == "qc_llm":
            built_qc = _build_optional_llm_config(req.qc_llm, field_label="qc_llm")
            if cfg.qc.llm != built_qc:
                cfg.qc.llm = built_qc
                changed = True
            continue
        if field_name == "audio_llm":
            built_audio = _build_optional_llm_config(req.audio_llm, field_label="audio_llm")
            if cfg.planning.audio_llm != built_audio:
                cfg.planning.audio_llm = built_audio
                changed = True
            continue
        if field_name in _VISION_SHORTHAND_TARGETS:
            val = getattr(req, field_name)
            if _apply_vision_threshold_shorthand(cfg, field_name, val):
                changed = True
            continue
        section_path, attr = _PIPELINE_SETTING_TARGETS[field_name]
        val = getattr(req, field_name)
        if val is None and field_name not in _NULLABLE_PIPELINE_SETTINGS:
            continue
        if (
            field_name == "broll_min_clip_seconds"
            and val is not None
            and val > cfg.video.min_clip_seconds
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"broll_min_clip_seconds ({val}) must not exceed "
                    f"min_clip_seconds ({cfg.video.min_clip_seconds})."
                ),
            )
        if field_name == "llm_max_tokens" and val is None and not _llm_max_tokens_allows_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Clearing llm_max_tokens needs a newer mvdirector than the one installed.",
            )
        if field_name == "i2v_fps" and val is not None and val >= cfg.video.fps:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"i2v_fps ({val}) must be less than video fps ({cfg.video.fps}).",
            )
        if field_name == "fps_rational":
            try:
                from mvdirector.timebase import (
                    nominal_fps as _nominal_fps,
                )
                from mvdirector.timebase import (
                    parse_fps_rational as _parse_fps_rational,
                )
            except ImportError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="fps_rational needs a newer mvdirector than the one installed.",
                ) from exc

            try:
                parsed_rate = _parse_fps_rational(val)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(exc),
                ) from exc
            if parsed_rate is not None:
                expected_nominal = _nominal_fps(parsed_rate)
                if expected_nominal != cfg.video.fps:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"fps_rational ({val!r}, nominal {expected_nominal} fps) "
                            f"conflicts with project video fps ({cfg.video.fps})."
                        ),
                    )
                val = (
                    None
                    if parsed_rate.denominator == 1
                    else f"{parsed_rate.numerator}/{parsed_rate.denominator}"
                )
            else:
                val = None
        target_obj: Any = cfg
        for part in section_path.split("."):
            target_obj = getattr(target_obj, part)
        if attr not in type(target_obj).model_fields:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{field_name} needs a newer mvdirector than the one installed.",
            )
        if (
            field_name == "reference_layout"
            and isinstance(val, str)
            and val not in _supported_reference_layouts(cfg)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"reference_layout='{val}' needs a newer mvdirector than the one installed.",
            )
        if (
            field_name == "color_grade"
            and isinstance(val, str)
            and val not in _supported_color_grades(cfg)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"color_grade='{val}' needs a newer mvdirector than the one installed.",
            )
        if getattr(target_obj, attr) != val:
            setattr(target_obj, attr, val)
            changed = True

    if changed:
        if cfg.mode is ProjectMode.MIX:
            cfg.video.max_clip_seconds = max(cfg.video.max_clip_seconds, cfg.mix.clip_seconds)
        # A newly chosen lip-sync workflow may require a different latent size grid.
        _apply_workflow_size_grid(project.root, cfg)
        _write_project_config(
            project.root,
            cfg,
            explicit_llm_base_url=bool({"qc_llm", "audio_llm"} & provided),
        )
        project.storage.push()
        _save_project_meta(project_id)
        if cfg.mix.visual_source != visual_source_before:
            _sync_approvals_for_visual_source(project_id, project)
    return build_project_detail(project_id)


@serialized
def run_brief_draft(
    project_id: str,
    *,
    idea: str,
    vibe: str | None = None,
    duration: int | None = 30,
    exclusions: Sequence[str] | None = None,
) -> ProjectDetail:
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    inputs_dir = _require_safe_inputs_dir(project)
    _require_safe_lyrics_path(project, disallow_paths=(inputs_dir,))
    _require_safe_input_path(
        project, project.config.inputs.style, label="style", disallow_paths=(inputs_dir,)
    )
    if exclusions is not None:
        cleaned_exclusions = normalize_exclusions(list(exclusions))
        if cleaned_exclusions != project.config.inputs.exclusions:
            project.config.inputs.exclusions = cleaned_exclusions
            _write_project_config(project.root, project.config)

    op = OperationContext(
        operation="brief",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
    )
    pending_exclusions: list[str] | None = None
    pending_lyrics_rel: str | None = None
    new_music_style: str = meta["music_style"]
    new_guidance: str = meta["director_guidance"]
    final_exclusions: list[str] = list(project.config.inputs.exclusions)
    with scoped_project(project, op) as scoped:
        scoped_inputs_dir = _require_safe_inputs_dir(scoped)
        lyrics_rel, _ = _require_safe_lyrics_path(scoped, disallow_paths=(scoped_inputs_dir,))
        _require_safe_input_path(
            scoped, scoped.config.inputs.style, label="style", disallow_paths=(scoped_inputs_dir,)
        )
        if scoped.config.llm.enabled and not meta["demo_mode"]:
            _release_local_comfy_for_llm(scoped)
            brief_kwargs = resolve_stage_kwargs(
                "brief",
                scoped,
                op,
                {
                    "idea": idea,
                    "duration": duration,
                    "vibe": vibe,
                    "exclusions": scoped.config.inputs.exclusions or None,
                    "overwrite": True,
                },
                target=mvd_api.brief,
            )
            res = mvd_api.brief(scoped, **brief_kwargs)
            _invalidate_analysis_if_lyrics_stale(scoped, _read_optional_text(res.lyrics_path) or "")
            style_text = res.style_path.read_text(encoding="utf-8")
            _, parsed_guidance = _parse_inferred_style(style_text)
            parsed_exclusions = mvd_prompts.parse_exclusions_from_style(style_text)
            final_exclusions = list(scoped.config.inputs.exclusions)
            if parsed_exclusions:
                merged_exclusions = normalize_exclusions(
                    [*scoped.config.inputs.exclusions, *parsed_exclusions]
                )
                if merged_exclusions != scoped.config.inputs.exclusions:
                    final_exclusions = merged_exclusions
                    pending_exclusions = merged_exclusions
            new_music_style = res.suno_style or vibe or meta["music_style"]
            new_guidance = parsed_guidance or style_text
            if style_refs.list_style_references(scoped):
                _sync_style_document(
                    scoped,
                    demo_mode=False,
                    music_style=new_music_style,
                    director_guidance=new_guidance,
                    exclusions=final_exclusions,
                    use_llm=False,
                    project_id=project_id,
                )
            scoped.storage.push()
        else:
            # Rule-based brief draft when LLM is disabled / Demo mode
            vibe_text = (vibe or meta["music_style"] or "Cinematic electronic pop").strip()
            lyrics = (
                "[Intro]\n"
                "[Verse 1]\n"
                f"{idea.strip().capitalize()} underneath the skyline glow\n"
                "Every shadow moving to the undertow\n"
                "[Chorus]\n"
                "Turn the frequencies higher through the night\n"
                "Holding on until we break into the light\n"
                "[Outro]\n"
            )
            guidance = f"Visual Concept: {idea.strip()}. Aesthetic & Vibe: {vibe_text}."
            scoped.write_text(lyrics_rel, lyrics)
            _invalidate_analysis_if_lyrics_stale(scoped, lyrics)
            if not (scoped.config.inputs.lyrics or "").strip():
                pending_lyrics_rel = lyrics_rel
            _sync_style_document(
                scoped,
                demo_mode=meta["demo_mode"],
                music_style=vibe_text,
                director_guidance=guidance,
                exclusions=scoped.config.inputs.exclusions,
                use_llm=False,
                project_id=project_id,
            )
            scoped.storage.push()
            new_music_style = vibe_text
            new_guidance = guidance
            final_exclusions = list(scoped.config.inputs.exclusions)
    if pending_exclusions is not None or pending_lyrics_rel is not None:
        if pending_exclusions is not None:
            project.config.inputs.exclusions = pending_exclusions
        if pending_lyrics_rel is not None:
            project.config.inputs.lyrics = pending_lyrics_rel
        _write_project_config(project.root, project.config)
        project.storage.push()
    _save_project_meta(
        project_id,
        music_style=new_music_style,
        director_guidance=new_guidance,
        exclusions=final_exclusions,
    )
    return build_project_detail(project_id)


_ANALYSIS_FINGERPRINT_FILE = ".songfilm_analysis_fingerprint.json"

_PLAN_SHOT_ASSET_DIRS: tuple[str, ...] = (
    "assets/stills",
    "assets/videos",
    "assets/draft_grid",
    "assets/draft_grids",
    "assets/end_frames",
    "assets/masks",
    "assets/previz",
    "assets/sketches",
    "assets/cutaways",
    "assets/scout",
    "assets/repairs",
    "assets/segments",
    "assets/audio_slices",
    "assets/sfx",
    "assets/cache",
    "assets/qc",
    "output",
    "shorts",
)
_PLAN_SHOT_ASSET_FILES: tuple[str, ...] = (
    "assets/prompt_outcomes.jsonl",
    "shorts.json",
    ".songfilm_still_choices.json",
)
_PLAN_WORLD_ASSET_DIRS: tuple[str, ...] = (
    "assets/plates",
    "assets/props",
    "assets/references",
)
_STAGED_PORTRAITS_REL_DIR = "assets/reference/staged_portraits"
_STAGED_PORTRAITS_REL_PREFIX = f"{_STAGED_PORTRAITS_REL_DIR}/"
_PREPLAN_TURNAROUNDS_REL_DIR = "assets/reference/preplan"
_PREPLAN_TURNAROUNDS_REL_PREFIX = f"{_PREPLAN_TURNAROUNDS_REL_DIR}/"


def _resolve_contained_path_no_symlink(root_resolved: Path, raw_rel: str) -> Path | None:
    """Resolve ``raw_rel`` beneath ``root_resolved``, rejecting symlinks and path escapes."""
    if not raw_rel or raw_rel != raw_rel.strip():
        return None
    if "\x00" in raw_rel or raw_rel.startswith(("/", "~")):
        return None
    rel_path = Path(raw_rel)
    if rel_path.is_absolute() or not rel_path.parts or ".." in rel_path.parts:
        return None
    try:
        cur = root_resolved
        for part in rel_path.parts:
            cur = cur / part
            if cur.is_symlink():
                return None
        resolved = cur.resolve()
    except OSError:
        return None
    if resolved == root_resolved or not resolved.is_relative_to(root_resolved):
        return None
    return resolved


def wipe_local_stale_plan_assets(
    project_root: Path,
    *,
    phase: PlanPhase = "full",
    preserve_staged_portraits: bool = True,
) -> list[str]:
    """Delete local derived asset dirs/files invalidated by a fresh plan.

    For ``phase in ("full", "treatment")``, wipes cast/set/prop assets (preserving active
    ``assets/reference/staged_portraits`` when requested) as well as shot/render assets.
    For ``phase == "shots"``, preserves cast/set/prop assets and wipes only shot/render outputs.
    User inputs (``inputs/``), ``project.yaml``, ``analysis.json``, and project branding/cover
    art are never deleted.
    """
    try:
        if project_root.is_symlink() or not project_root.is_dir():
            return []
        root_resolved = project_root.resolve()
    except OSError:
        return []
    clear_world = phase in ("full", "treatment")
    dirs_to_wipe = list(_PLAN_SHOT_ASSET_DIRS)
    if clear_world:
        dirs_to_wipe.extend(_PLAN_WORLD_ASSET_DIRS)

    wiped: list[str] = []
    for rel_dir in dirs_to_wipe:
        target = _resolve_contained_path_no_symlink(root_resolved, rel_dir)
        if target is not None and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            if not target.exists():
                wiped.append(rel_dir)

    for rel_file in _PLAN_SHOT_ASSET_FILES:
        target = _resolve_contained_path_no_symlink(root_resolved, rel_file)
        if target is not None and target.is_file():
            with suppress(OSError):
                target.unlink(missing_ok=True)
            if not target.exists():
                wiped.append(rel_file)

    if clear_world:
        ref_dir = _resolve_contained_path_no_symlink(root_resolved, "assets/reference")
        if ref_dir is not None and ref_dir.is_dir():
            removed_any_ref = False
            try:
                children = list(ref_dir.iterdir())
            except OSError as exc:
                logger.warning(
                    "Could not iterate assets/reference during replan wipe for %s (%s)",
                    _sanitize_log_value(project_root.name),
                    _sanitize_log_value(exc),
                )
                children = []
            for child in children:
                if preserve_staged_portraits and child.name in ("staged_portraits", "preplan"):
                    continue
                if child.is_symlink():
                    continue
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                    if not child.exists():
                        removed_any_ref = True
                elif child.is_file():
                    with suppress(OSError):
                        child.unlink(missing_ok=True)
                    if not child.exists():
                        removed_any_ref = True
            if removed_any_ref:
                wiped.append("assets/reference")

    return wiped


def _is_remote_path_stale_for_plan(
    raw_rel: str,
    *,
    dir_prefixes: tuple[str, ...],
    exact_files: frozenset[str],
    clear_world: bool,
    preserve_staged_portraits: bool,
) -> bool:
    norm = str(raw_rel).replace("\\", "/").lstrip("/")
    if not norm:
        return False
    if norm in exact_files or norm.startswith(dir_prefixes):
        return True
    if clear_world and norm.startswith("assets/reference/"):
        return not (
            preserve_staged_portraits
            and (
                norm in (_STAGED_PORTRAITS_REL_DIR, _PREPLAN_TURNAROUNDS_REL_DIR)
                or norm.startswith((_STAGED_PORTRAITS_REL_PREFIX, _PREPLAN_TURNAROUNDS_REL_PREFIX))
            )
        )
    return False


def wipe_stale_plan_assets(
    project: Project,
    *,
    phase: PlanPhase = "full",
    preserve_staged_portraits: bool = True,
) -> list[str]:
    """Delete derived plan assets locally and in remote storage after a fresh plan succeeds."""
    clear_world = phase in ("full", "treatment")
    if clear_world and preserve_staged_portraits:
        with _staged_portraits_lock(project):
            wiped = wipe_local_stale_plan_assets(
                project.root, phase=phase, preserve_staged_portraits=True
            )
    else:
        wiped = wipe_local_stale_plan_assets(
            project.root, phase=phase, preserve_staged_portraits=preserve_staged_portraits
        )

    storage = getattr(project, "storage", None)
    if storage is None:
        return wiped

    delete_prefix = getattr(storage, "delete_prefix", None)
    list_relative_paths = getattr(storage, "list_relative_paths", None)
    delete_objects = getattr(storage, "delete_objects", None)
    delete_object = getattr(storage, "delete_object", None)

    remote_dirs = list(_PLAN_SHOT_ASSET_DIRS)
    if clear_world:
        remote_dirs.extend(_PLAN_WORLD_ASSET_DIRS)
    remote_dir_prefixes = tuple(f"{d}/" for d in remote_dirs)
    remote_file_set = frozenset(_PLAN_SHOT_ASSET_FILES)

    # Prefer a single remote listing + batched delete over 20+ sequential prefix calls.
    if callable(list_relative_paths) and (callable(delete_objects) or callable(delete_object)):
        try:
            all_remote = list_relative_paths("")
            stale_remote = [
                str(rel)
                for rel in all_remote
                if _is_remote_path_stale_for_plan(
                    str(rel),
                    dir_prefixes=remote_dir_prefixes,
                    exact_files=remote_file_set,
                    clear_world=clear_world,
                    preserve_staged_portraits=preserve_staged_portraits,
                )
            ]
            if stale_remote:
                _delete_remote_objects(project, stale_remote)
            return wiped
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Could not batch-delete remote stale plan assets for project %s (%s)",
                _sanitize_log_value(project.root.name),
                _sanitize_log_value(exc),
            )
            return wiped

    if callable(delete_prefix):
        for rel_dir in remote_dirs:
            try:
                delete_prefix(rel_dir)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Could not delete remote prefix %s for project %s (%s)",
                    rel_dir,
                    _sanitize_log_value(project.root.name),
                    _sanitize_log_value(exc),
                )

    _delete_remote_objects(project, list(_PLAN_SHOT_ASSET_FILES))

    if clear_world and callable(delete_prefix):
        if preserve_staged_portraits:
            logger.warning(
                "Skipping remote prefix wipe of assets/reference for project %s because "
                "storage backend lacks list_relative_paths for safe staged_portraits preservation.",
                _sanitize_log_value(project.root.name),
            )
        else:
            try:
                delete_prefix("assets/reference")
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Could not delete remote prefix assets/reference for project %s (%s)",
                    _sanitize_log_value(project.root.name),
                    _sanitize_log_value(exc),
                )

    return wiped


def _notify_plan_regenerated(
    project_id: str,
    project: Project,
    *,
    phase: PlanPhase,
    ctx: RequestContext,
) -> None:
    """Notify optional ``ExecutionHook.on_plan_regenerated`` after a fresh plan succeeds."""
    hook = get_extensions().execution_hook
    hook_fn = getattr(hook, "on_plan_regenerated", None)
    if not callable(hook_fn):
        return
    try:
        hook_fn(project_id, project, phase=phase, ctx=ctx)
    except Exception:  # noqa: BLE001 - lifecycle hook must never abort a saved plan
        logger.warning(
            "ExecutionHook.on_plan_regenerated failed for project %s",
            _sanitize_log_value(project_id),
            exc_info=True,
        )


def _delete_remote_objects(project: Project, rel_paths: list[str]) -> None:
    """Best-effort delete of project-relative paths from remote storage if supported."""
    storage = getattr(project, "storage", None)
    if storage is None or not rel_paths:
        return
    delete_objects = getattr(storage, "delete_objects", None)
    delete_object = getattr(storage, "delete_object", None)
    if callable(delete_objects):
        try:
            delete_objects(rel_paths)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Could not delete remote artifacts %s for project %s (%s)",
                rel_paths,
                _sanitize_log_value(project.root.name),
                _sanitize_log_value(exc),
            )
    elif callable(delete_object):
        for rel in rel_paths:
            try:
                delete_object(rel)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Could not delete remote artifact %s for project %s (%s)",
                    rel,
                    _sanitize_log_value(project.root.name),
                    _sanitize_log_value(exc),
                )


def _invalidate_analysis_artifacts(project: Project) -> None:
    """Remove cached analysis.json and fingerprint locally, from state, and from storage."""
    rel_paths = ["analysis.json", _ANALYSIS_FINGERPRINT_FILE]
    for rel in rel_paths:
        with suppress(OSError):
            (project.root / rel).unlink(missing_ok=True)

    _delete_remote_objects(project, rel_paths)

    state = getattr(project, "state", None)
    if state is None:
        return
    delete_analysis = getattr(state, "delete_analysis", None)
    if callable(delete_analysis):
        try:
            delete_analysis()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Could not clear stored analysis for project %s (%s)",
                _sanitize_log_value(project.root.name),
                _sanitize_log_value(exc),
            )
    elif not isinstance(state, LocalStateStore):
        save_analysis = getattr(state, "save_analysis", None)
        if callable(save_analysis):
            with suppress(AttributeError, TypeError, ValueError):
                save_analysis(None)


def _resolve_project_file_no_symlink(project: Project, raw_rel: str) -> Path | None:
    """Resolve ``raw_rel`` inside ``project.root`` rejecting symlinks, dirs, and special files."""
    if not raw_rel or raw_rel != raw_rel.strip():
        return None
    cleaned = raw_rel
    if "\x00" in cleaned or cleaned.startswith(("/", "~")):
        return None
    rel_path = Path(cleaned)
    if rel_path.is_absolute() or not rel_path.parts or ".." in rel_path.parts:
        return None
    try:
        cur = project.root
        parts = rel_path.parts
        for part in parts[:-1]:
            cur = cur / part
            if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
                return None
        leaf = cur / parts[-1]
        if leaf.is_symlink():
            return None
        path_fn = getattr(project, "path", None)
        if callable(path_fn):
            resolved = path_fn(cleaned)
        else:
            resolved = leaf.resolve()
            if not resolved.is_relative_to(project.root.resolve()):
                return None
        if resolved == project.root or resolved == project.root.resolve():
            return None
        if resolved.exists() and not resolved.is_file():
            return None
        return resolved
    except (MVDError, OSError):
        return None


def _require_safe_inputs_dir(project: Project) -> Path:
    """Validate ``project.root / 'inputs'`` is neither a symlink nor a non-directory file."""
    inputs_dir = project.root / "inputs"
    if inputs_dir.is_symlink() or (inputs_dir.exists() and not inputs_dir.is_dir()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or symlinked project inputs directory.",
        )
    return inputs_dir


def _require_safe_input_path(
    project: Project,
    raw_rel: str,
    *,
    label: str = "input",
    disallow_paths: Sequence[Path] = (),
) -> Path:
    """Resolve ``raw_rel`` inside ``project.root`` rejecting symlinks/dirs/special files."""
    resolved = _resolve_project_file_no_symlink(project, raw_rel)
    if resolved is None or any(resolved == bad for bad in disallow_paths):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid or symlinked {label} file path.",
        )
    return resolved


def _require_safe_lyrics_path(
    project: Project,
    *,
    disallow_paths: Sequence[Path] = (),
) -> tuple[str, Path]:
    """Resolve ``_lyrics_rel(project.config)`` rejecting symlinks/directories with HTTP 400."""
    lyrics_rel = _lyrics_rel(project.config)
    lyrics_path = _require_safe_input_path(
        project, lyrics_rel, label="lyrics", disallow_paths=disallow_paths
    )
    return lyrics_rel, lyrics_path


def _resolve_project_dir_no_symlink(
    project: Project,
    raw_rel: str,
    *,
    disallow_paths: Sequence[Path] = (),
) -> Path | None:
    """Resolve a project-relative directory rejecting symlinks, non-dirs, and escapes."""
    if not raw_rel or raw_rel != raw_rel.strip():
        return None
    if "\x00" in raw_rel or raw_rel.startswith(("/", "~")):
        return None
    rel_path = Path(raw_rel)
    if rel_path.is_absolute() or not rel_path.parts or ".." in rel_path.parts:
        return None
    try:
        cur = project.root
        for part in rel_path.parts:
            cur = cur / part
            if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
                return None
        resolved = project.path(raw_rel)
    except (MVDError, OSError):
        return None
    if (
        resolved == project.root
        or resolved == project.root.resolve()
        or any(resolved == bad for bad in disallow_paths)
    ):
        return None
    return resolved


def _require_safe_project_dir(
    project: Project,
    raw_rel: str,
    *,
    label: str = "directory",
    disallow_paths: Sequence[Path] = (),
) -> Path:
    """Resolve a project-relative directory rejecting symlinks/non-dirs with HTTP 400."""
    resolved = _resolve_project_dir_no_symlink(project, raw_rel, disallow_paths=disallow_paths)
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid or symlinked {label} path.",
        )
    return resolved


def _inferred_marker_rel(raw_rel: str) -> str:
    """Return project-relative path of the ``mvd prepare`` inferred sidecar for ``raw_rel``."""
    rel_path = Path(raw_rel)
    return (rel_path.parent / f".{rel_path.name}.inferred.json").as_posix()


def _require_safe_prepare_inputs(
    project: Project,
    *,
    disallow_paths: Sequence[Path] = (),
) -> None:
    """Validate all input files read or written by prepare flows before touching disk."""
    lyrics_rel, _ = _require_safe_lyrics_path(project, disallow_paths=disallow_paths)
    _require_safe_input_path(
        project,
        _inferred_marker_rel(lyrics_rel),
        label="inferred lyrics marker",
        disallow_paths=disallow_paths,
    )
    style_rel = project.config.inputs.style
    _require_safe_input_path(project, style_rel, label="style", disallow_paths=disallow_paths)
    _require_safe_input_path(
        project,
        _inferred_marker_rel(style_rel),
        label="inferred style marker",
        disallow_paths=disallow_paths,
    )
    _require_safe_input_path(
        project, project.config.inputs.mix, label="mix", disallow_paths=disallow_paths
    )
    _require_safe_input_path(
        project, _vocals_rel(project.config), label="vocals", disallow_paths=disallow_paths
    )
    _require_safe_input_path(
        project, "inputs/.vocals_from_mix", label="vocals marker", disallow_paths=disallow_paths
    )
    _require_safe_project_dir(
        project,
        project.config.inputs.stems_dir or "inputs/stems",
        label="stems directory",
        disallow_paths=disallow_paths,
    )
    if project.config.inputs.drums:
        _require_safe_input_path(
            project, project.config.inputs.drums, label="drums", disallow_paths=disallow_paths
        )
    if project.config.inputs.word_timestamps:
        _require_safe_input_path(
            project,
            project.config.inputs.word_timestamps,
            label="word timestamps",
            disallow_paths=disallow_paths,
        )


def _require_safe_analysis_inputs(
    project: Project,
    *,
    demo_mode: bool,
    effective_mode: ProjectMode | None = None,
) -> None:
    """Validate all inputs read or written by analyze/plan flows before touching disk or DB."""
    inputs_dir = _require_safe_inputs_dir(project)
    disallow_dirs = (inputs_dir,)
    mode = effective_mode or project.config.mode
    _require_safe_input_path(
        project, project.config.inputs.mix, label="mix", disallow_paths=disallow_dirs
    )
    _require_safe_input_path(
        project, project.config.inputs.style, label="style", disallow_paths=disallow_dirs
    )
    _require_safe_project_dir(
        project,
        project.config.inputs.stems_dir or "inputs/stems",
        label="stems directory",
        disallow_paths=disallow_dirs,
    )
    if mode is ProjectMode.MIX:
        if project.config.inputs.tracklist:
            _require_safe_input_path(
                project,
                project.config.inputs.tracklist,
                label="tracklist",
                disallow_paths=disallow_dirs,
            )
    else:
        _require_safe_lyrics_path(project, disallow_paths=disallow_dirs)
        if project.config.inputs.vocals:
            _require_safe_input_path(
                project,
                project.config.inputs.vocals,
                label="vocals",
                disallow_paths=disallow_dirs,
            )
        if project.config.inputs.drums:
            _require_safe_input_path(
                project,
                project.config.inputs.drums,
                label="drums",
                disallow_paths=disallow_dirs,
            )
        if project.config.inputs.word_timestamps:
            _require_safe_input_path(
                project,
                project.config.inputs.word_timestamps,
                label="word timestamps",
                disallow_paths=disallow_dirs,
            )
        if demo_mode:
            _require_safe_input_path(
                project,
                "inputs/word_timestamps.json",
                label="word timestamps",
                disallow_paths=disallow_dirs,
            )
    if _is_unsafe_local_state_file(project, "analysis.json"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project analysis path must be a regular file inside the project workspace.",
        )


def _lyric_line_signature(lines: Sequence[Any]) -> list[tuple[str | None, str]]:
    """Canonical ``(normalized_section, collapsed_text)`` signature for staleness checks."""
    sig: list[tuple[str | None, str]] = []
    for ln in lines:
        raw_sec = getattr(ln, "section", None)
        norm_sec = (
            " ".join(raw_sec.split()).casefold()
            if isinstance(raw_sec, str) and raw_sec.strip()
            else None
        )
        norm_text = " ".join(str(getattr(ln, "text", "") or "").split())
        sig.append((norm_sec, norm_text))
    return sig


def _is_unsafe_local_state_file(project: Project, filename: str) -> bool:
    """Return True when a local state file (analysis/manifest) is a symlink or non-regular file."""
    if not isinstance(project.state, LocalStateStore):
        return False
    target = project.root / filename
    try:
        return target.is_symlink() or (target.exists() and not target.is_file())
    except OSError:
        return True


def _has_safe_manifest(project: Project) -> bool:
    """True when ``manifest.json`` is present and not a local symlink or directory."""
    if _is_unsafe_local_state_file(project, "manifest.json"):
        return False
    return project.state.has_manifest()


def _load_manifest_safe(project: Project) -> Manifest | None:
    """Load ``manifest.json`` while refusing local symlinked or directory manifest paths."""
    if not _has_safe_manifest(project):
        return None
    return project.load_manifest()


def _load_analysis_safe(project: Project) -> Analysis | None:
    """Load ``analysis.json`` while refusing local symlinked ``analysis.json`` files."""
    if _is_unsafe_local_state_file(project, "analysis.json"):
        return None
    return project.load_analysis()


def _invalidate_analysis_if_lyrics_stale(
    project: Project,
    lyrics_text: str,
    *,
    existing_analysis: Any | None = None,
    skip_if_untouched_empty: bool = False,
) -> bool:
    """Invalidate cached ``analysis.json`` when ``lyrics_text`` diverges from analyzed lyric lines.

    Preserves cached analysis when both existing analysis and current lyrics have no sung lines
    (e.g., instrumental/visual/mix projects) or when the parsed line signature is unchanged.
    """
    analysis_obj = existing_analysis
    if analysis_obj is None:
        try:
            analysis_obj = _load_analysis_safe(project)
        except Exception:  # noqa: BLE001 - corrupt analysis handled on next analyze
            return False
    if analysis_obj is None:
        return False

    if skip_if_untouched_empty and lyrics_text == "":
        return False

    cleaned = "" if _is_placeholder_lyrics(lyrics_text) else lyrics_text
    existing_sig = _lyric_line_signature(getattr(analysis_obj, "lyric_lines", []) or [])
    if not cleaned.strip():
        current_sig: list[tuple[str | None, str]] | None = []
    else:
        parse_fn = getattr(mvd_audio_lyrics, "parse_lyrics", None)
        if not callable(parse_fn):
            return False
        try:
            parsed_lines = list(parse_fn(cleaned))
        except Exception as exc:  # noqa: BLE001 - fail closed on parser error
            logger.warning(
                "Could not parse lyrics while checking analysis staleness for project %s (%s)",
                _sanitize_log_value(project.root.name),
                _sanitize_log_value(exc),
            )
            current_sig = None
        else:
            current_sig = _lyric_line_signature(parsed_lines)

    if current_sig is None or current_sig != existing_sig:
        _invalidate_analysis_artifacts(project)
        return True
    return False


#: Text inputs are hashed by content (style.md is rewritten, unchanged, on every plan);
#: larger files (audio, stems) by size + mtime, which is cheap and changes on any re-upload.
_ANALYSIS_HASH_MAX_BYTES = 1_000_000
#: Shot-slicing, generation, and assembly toggles under ``video`` that mvdirector does not read
#: during ``analyze``. Keeping them out of the fingerprint prevents needless audio re-analysis.
_LEGACY_V154_PLANNING_ONLY_VIDEO_FIELDS = (
    "width",
    "height",
    "draft_width",
    "draft_height",
    "phrase_dp_slicing",
    "prefer_vocal_onset",
    "broll_min_clip_seconds",
    "i2v_fps",
    "transition",
    "transition_seconds",
    "color_grade",
    "film_grain",
    "step_down_fps",
    "fps_rational",
    "paper_grain_strength",
    "color_drift_correction",
    "live_action_color_match",
    "strip_metadata",
    "sync_delay_compensation",
    "encoder",
    "assembly_workers",
    "assembly_intercut",
    "assembly_intercut_min_intensity",
    "assembly_intercut_anticipation_frames",
)

_LEGACY_V155_PLANNING_ONLY_VIDEO_FIELDS = (
    *_LEGACY_V154_PLANNING_ONLY_VIDEO_FIELDS,
    "cut_mode",
    "transition_typing",
    "motion_include_lyrics",
    "lipsync_min_vocal_fraction",
    "auto_generate_end_frames",
    "max_clip_seconds",
)

_PLANNING_ONLY_VIDEO_FIELDS = (
    *_LEGACY_V155_PLANNING_ONLY_VIDEO_FIELDS,
    "multi_take_coverage",
    "multi_take_max_seconds",
    "multi_take_burst_threshold_seconds",
    "multi_take_solo_floor_seconds",
)

_ANALYSIS_FINGERPRINT_FORMAT = "full_sha256_v1"
_LARGE_FILE_SAMPLE_BYTES = 65_536


def _streaming_file_sha256(path: Path) -> str:
    """Compute full SHA-256 digest of ``path`` using constant streaming memory."""
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _sampled_file_fingerprint(path: Path, size: int) -> list[Any]:
    """Legacy v1.5.5 sampled ``[size, sha256_sample]`` fingerprint for transparent migration."""
    h = hashlib.sha256()
    h.update(f"{size}:".encode())
    with path.open("rb") as fh:
        h.update(fh.read(_LARGE_FILE_SAMPLE_BYTES))
        if size > _LARGE_FILE_SAMPLE_BYTES * 2:
            mid = max(0, (size // 2) - (_LARGE_FILE_SAMPLE_BYTES // 2))
            fh.seek(mid)
            h.update(fh.read(_LARGE_FILE_SAMPLE_BYTES))
        if size > _LARGE_FILE_SAMPLE_BYTES:
            fh.seek(max(0, size - _LARGE_FILE_SAMPLE_BYTES))
            h.update(fh.read(_LARGE_FILE_SAMPLE_BYTES))
    return [size, h.hexdigest()]


def _engine_ignores_director_guidance() -> bool:
    """True when the installed mvdirector reads only the musical part of ``style.md``.

    Older engines also read director guidance, so for them the whole file stays in the
    analysis fingerprint.
    """
    return bool(getattr(mvd_tuning, "ANALYSIS_IGNORES_DIRECTOR_GUIDANCE", False))


def _analysis_fingerprint(
    project: Project,
    *,
    include_style: bool = True,
    _mode: Literal["full", "legacy_v155", "legacy_v154"] = "full",
) -> str:
    """Hash everything ``mvdirector.api.analyze`` reads, so an unchanged re-plan can skip it.

    Covers every regular file under the inputs folder and each configured input path (skipping
    symlinks and anything outside ``project.root``), the config sections analysis uses (inputs,
    prepare, video minus planning-only slicing toggles, mix, mode, title, auto_tune,
    planning.video_style), and the mvdirector version. ``exclusions`` is popped from
    ``inputs_cfg`` only to avoid double-counting: ``_sync_style_document`` writes it into
    ``inputs/style.md``. With an engine that ignores director guidance, only the musical portion
    of ``style.md`` is hashed (exclusions and guidance are visual direction); with an older engine
    the whole file is hashed, so exclusion changes invalidate the cache via ``style.md``.
    LLM/ComfyUI settings and planning-only knobs do not affect analysis and are left out, so
    changing them re-plans without re-analyzing.
    """
    cfg = project.config
    inputs_cfg = cfg.inputs.model_dump(mode="json")
    inputs_cfg.pop("exclusions", None)  # hashed via inputs/style.md written by _sync_style_document
    if not include_style:
        inputs_cfg.pop("style", None)
    video_cfg = cfg.video.model_dump(mode="json")
    planning_only_fields = (
        _LEGACY_V154_PLANNING_ONLY_VIDEO_FIELDS
        if _mode == "legacy_v154"
        else (
            _LEGACY_V155_PLANNING_ONLY_VIDEO_FIELDS
            if _mode == "legacy_v155"
            else _PLANNING_ONLY_VIDEO_FIELDS
        )
    )
    for planning_only in planning_only_fields:
        video_cfg.pop(planning_only, None)
    payload: dict[str, Any] = {
        "mvdirector": _mvdirector_version(),
        "mode": cfg.mode.value,
        "title": cfg.title,
        "auto_tune": cfg.auto_tune,
        "video_style": cfg.planning.video_style.value,
        "inputs": inputs_cfg,
        "music": cfg.music.model_dump(mode="json"),
        "prepare": cfg.prepare.model_dump(mode="json"),
        "video": video_cfg,
        "mix": cfg.mix.model_dump(mode="json"),
    }
    resolved_root = project.root.resolve()
    paths: set[Path] = set()

    def _collect_if_contained(candidate: Path) -> None:
        if candidate.is_symlink():
            return
        try:
            resolved = candidate.resolve()
        except OSError:
            return
        if resolved.is_relative_to(resolved_root) and resolved.is_file():
            paths.add(resolved)

    inputs_dir = project.root / "inputs"
    if (
        not inputs_dir.is_symlink()
        and inputs_dir.is_dir()
        and inputs_dir.resolve().is_relative_to(resolved_root)
    ):
        for p in inputs_dir.rglob("*"):
            _collect_if_contained(p)
    for rel in (
        cfg.inputs.mix,
        cfg.inputs.vocals,
        cfg.inputs.drums,
        cfg.inputs.lyrics,
        cfg.inputs.style,
        cfg.inputs.word_timestamps,
        cfg.inputs.tracklist,
    ):
        if rel:
            resolved_input = _resolve_project_file_no_symlink(project, rel)
            if resolved_input is not None:
                _collect_if_contained(resolved_input)
    if cfg.inputs.stems_dir:
        stems = _resolve_project_dir_no_symlink(
            project, cfg.inputs.stems_dir, disallow_paths=(project.root / "inputs",)
        )
        if stems is not None and stems.is_dir():
            for p in stems.rglob("*"):
                _collect_if_contained(p)
    style_path: Path | None = None
    if cfg.inputs.style:
        resolved_style = _resolve_project_file_no_symlink(project, cfg.inputs.style)
        if resolved_style is not None:
            style_path = resolved_style.resolve()
    default_style_path = resolved_root / "inputs" / "style.md"
    files: dict[str, Any] = {}
    for path in sorted(paths):
        if path.is_symlink() or not path.is_relative_to(resolved_root):
            continue
        if not include_style and (
            (style_path is not None and path == style_path) or path == default_style_path
        ):
            continue
        try:
            st = path.stat()
            key = (
                str(path) if _mode == "legacy_v154" else path.relative_to(resolved_root).as_posix()
            )
            if (
                style_path is not None
                and path == style_path
                and _engine_ignores_director_guidance()
                and st.st_size <= _ANALYSIS_HASH_MAX_BYTES
            ):
                # Analysis reads only the musical portion of style.md (and whether it is still
                # exactly what `prepare` wrote). Director guidance, style-reference notes and
                # "Never show" exclusions are visual direction, so editing or auto-generating
                # them must not invalidate a cached analysis.
                raw = path.read_bytes()
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    files[key] = hashlib.sha256(raw).hexdigest()
                else:
                    files[key] = {
                        "musical": hashlib.sha256(
                            " ".join(mvd_tuning.musical_style_text(text).split()).encode("utf-8")
                        ).hexdigest(),
                        "prepare_written": mvd_audio_lyrics.input_inferred(path, text),
                    }
            elif _mode == "full":
                files[key] = _streaming_file_sha256(path)
            elif st.st_size <= _ANALYSIS_HASH_MAX_BYTES:
                files[key] = hashlib.sha256(path.read_bytes()).hexdigest()
            elif _mode == "legacy_v155":
                files[key] = _sampled_file_fingerprint(path, st.st_size)
            else:
                files[key] = [st.st_size, st.st_mtime_ns]
        except OSError:
            continue
    payload["files"] = files
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


@functools.cache
def _mvdirector_version() -> str:
    try:
        return importlib_metadata.version("mvdirector")
    except importlib_metadata.PackageNotFoundError:
        return "unknown"


def _reusable_analysis(project: Project, *, ignore_style: bool = False) -> bool:
    """True when ``analysis.json`` was produced from exactly the current inputs and settings.

    Transparently recognizes and migrates legacy pre-v1.5.5 and v1.5.5 markers onto
    ``full_sha256_v1`` so existing projects never pay a one-time re-analysis penalty.
    """
    marker = project.root / _ANALYSIS_FINGERPRINT_FILE
    if not marker.is_file() or marker.is_symlink():
        return False
    try:
        if _load_analysis_safe(project) is None:
            return False
        doc = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(doc, Mapping):
            return False
        stored = doc.get("fingerprint")
        if isinstance(stored, str) and stored == _analysis_fingerprint(project):
            return True
        stored_audio = doc.get("audio_fingerprint")
        if (
            ignore_style
            and isinstance(stored_audio, str)
            and stored_audio == _analysis_fingerprint(project, include_style=False)
        ):
            return True
        # Legacy fallback applies ONLY to markers written before full_sha256_v1.
        if doc.get("format") != _ANALYSIS_FINGERPRINT_FORMAT:
            for legacy_mode in ("legacy_v155", "legacy_v154"):
                if isinstance(stored, str) and stored == _analysis_fingerprint(
                    project, _mode=legacy_mode
                ):
                    _record_analysis_fingerprint(project)
                    return True
                if (
                    ignore_style
                    and isinstance(stored_audio, str)
                    and stored_audio
                    == _analysis_fingerprint(project, include_style=False, _mode=legacy_mode)
                ):
                    # Style changed while audio stayed identical: migrate only audio_fingerprint
                    # so a later style-sensitive check (ignore_style=False) does not falsely match.
                    _record_analysis_fingerprint(project, include_style=False)
                    return True
        return False
    except (MVDError, OSError, ValueError, AttributeError, RecursionError):
        # A corrupt marker (including pathologically nested JSON) means "re-analyze", never a crash.
        return False


def _record_analysis_fingerprint(project: Project, *, include_style: bool = True) -> None:
    try:
        atomic_write(
            project.root / _ANALYSIS_FINGERPRINT_FILE,
            json.dumps(
                {
                    "format": _ANALYSIS_FINGERPRINT_FORMAT,
                    "fingerprint": _analysis_fingerprint(project) if include_style else None,
                    "audio_fingerprint": _analysis_fingerprint(project, include_style=False),
                },
                indent=2,
            ),
        )
    except (MVDError, OSError, ValueError) as exc:
        logger.debug("Could not record analysis fingerprint: %s", exc)


_PLAN_FINGERPRINT_FILE = ".plan_fingerprint.json"


def _json_safe_fingerprint_value(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if hasattr(val, "value") and isinstance(val.value, (bool, int, float, str)):
        return val.value
    if isinstance(val, (list, tuple)):
        return [_json_safe_fingerprint_value(item) for item in val]
    if isinstance(val, Mapping):
        return {
            str(k): _json_safe_fingerprint_value(v)
            for k, v in sorted(val.items(), key=lambda kv: str(kv[0]))
            if not callable(v)
        }
    return repr(type(val).__qualname__)


def _manifest_sha256(project: Project) -> str | None:
    manifest_path = project.manifest_path
    if manifest_path.is_symlink() or not manifest_path.is_file():
        return None
    try:
        resolved = manifest_path.resolve()
        if not resolved.is_relative_to(project.root.resolve()):
            return None
        return hashlib.sha256(resolved.read_bytes()).hexdigest()
    except OSError:
        return None


def _plan_fingerprint(
    project: Project,
    *,
    effective_style: VideoStyle,
    demo_mode: bool,
    plan_kwargs: Mapping[str, Any] | None = None,
    style_ref_notes: str = "",
) -> str:
    """Hash everything ``mvdirector.api.plan`` consumes so unchanged plans can be reused."""
    cfg = project.config
    resolved_root = project.root.resolve()

    def _file_content_digest(rel: str | None) -> Any:
        if not rel:
            return None
        try:
            candidate = _resolve_project_file_no_symlink(project, rel)
            if candidate is None or not candidate.is_file():
                return None
            resolved = candidate.resolve()
            if not resolved.is_relative_to(resolved_root):
                return None
            st = resolved.stat()
            if st.st_size <= _ANALYSIS_HASH_MAX_BYTES:
                return hashlib.sha256(resolved.read_bytes()).hexdigest()
            return [st.st_size, st.st_mtime_ns]
        except (MVDError, OSError, ValueError):
            return None

    analysis_digest: Any = None
    analysis_path = project.analysis_path
    if not analysis_path.is_symlink() and analysis_path.is_file():
        try:
            resolved_analysis = analysis_path.resolve()
            if resolved_analysis.is_relative_to(resolved_root):
                st = resolved_analysis.stat()
                if st.st_size <= _ANALYSIS_HASH_MAX_BYTES:
                    analysis_digest = [
                        st.st_size,
                        st.st_mtime_ns,
                        hashlib.sha256(resolved_analysis.read_bytes()).hexdigest(),
                    ]
                else:
                    analysis_digest = [st.st_size, st.st_mtime_ns]
        except OSError:
            analysis_digest = None

    serialized_kwargs = (
        {
            str(k): _json_safe_fingerprint_value(v)
            for k, v in sorted(plan_kwargs.items(), key=lambda kv: str(kv[0]))
            if k not in ("overwrite", "observer") and not callable(v)
        }
        if plan_kwargs
        else {}
    )
    qc_llm_cfg = getattr(cfg.qc, "llm", None)
    payload: dict[str, Any] = {
        "mvdirector": _mvdirector_version(),
        "demo_mode": bool(demo_mode),
        "title": cfg.title,
        "seed": cfg.seed,
        "mode": cfg.mode.value,
        "video_style": effective_style.value,
        "exclusions": list(cfg.inputs.exclusions),
        "planning": cfg.planning.model_dump(mode="json"),
        "music": cfg.music.model_dump(mode="json"),
        "video": cfg.video.model_dump(mode="json"),
        "mix": cfg.mix.model_dump(mode="json"),
        "retry": {
            "max_attempts": cfg.retry.max_attempts,
            "opening_extra_attempts": cfg.retry.opening_extra_attempts,
        },
        "plugins": {
            "pacing": getattr(cfg.plugins, "pacing", None),
        },
        "llm": {
            "enabled": cfg.llm.enabled,
            "provider": cfg.llm.provider,
            "model": cfg.llm.model,
            "base_url": cfg.llm.base_url,
            "shots_per_request": getattr(cfg.llm, "shots_per_request", None),
        },
        "qc_llm": qc_llm_cfg.model_dump(mode="json") if qc_llm_cfg is not None else None,
        "plan_kwargs": serialized_kwargs,
        "style_ref_notes": style_ref_notes.strip(),
        "analysis": analysis_digest,
        "lyrics": _file_content_digest(cfg.inputs.lyrics),
        "style": _file_content_digest(cfg.inputs.style),
        "tracklist": _file_content_digest(cfg.inputs.tracklist),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _reusable_plan(
    project: Project,
    *,
    effective_style: VideoStyle,
    demo_mode: bool,
    plan_kwargs: Mapping[str, Any] | None = None,
    style_ref_notes: str = "",
) -> bool:
    """True when ``manifest.json`` was produced from the current planning inputs and config."""
    if not _has_safe_manifest(project):
        return False
    marker = project.root / _PLAN_FINGERPRINT_FILE
    if not marker.is_file() or marker.is_symlink():
        return False
    try:
        if _load_manifest_safe(project) is None:
            return False
        raw_marker = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(raw_marker, dict):
            return False
        stored = raw_marker.get("fingerprint")
        stored_manifest_sha = raw_marker.get("manifest_sha256")
        current_manifest_sha = _manifest_sha256(project)
        if (
            not isinstance(stored_manifest_sha, str)
            or current_manifest_sha is None
            or stored_manifest_sha != current_manifest_sha
        ):
            return False
        return isinstance(stored, str) and stored == _plan_fingerprint(
            project,
            effective_style=effective_style,
            demo_mode=demo_mode,
            plan_kwargs=plan_kwargs,
            style_ref_notes=style_ref_notes,
        )
    except (MVDError, OSError, ValueError, AttributeError):
        return False


def _record_plan_fingerprint(
    project: Project,
    *,
    effective_style: VideoStyle,
    demo_mode: bool,
    plan_kwargs: Mapping[str, Any] | None = None,
    style_ref_notes: str = "",
) -> None:
    try:
        atomic_write(
            project.root / _PLAN_FINGERPRINT_FILE,
            json.dumps(
                {
                    "fingerprint": _plan_fingerprint(
                        project,
                        effective_style=effective_style,
                        demo_mode=demo_mode,
                        plan_kwargs=plan_kwargs,
                        style_ref_notes=style_ref_notes,
                    ),
                    "manifest_sha256": _manifest_sha256(project),
                },
                indent=2,
            ),
        )
    except (MVDError, OSError, ValueError) as exc:
        logger.debug("Could not record plan fingerprint: %s", exc)


def _audio_analysis_milestone_payload(analysis: Analysis) -> dict[str, Any]:
    sections: list[dict[str, Any]] = []
    if analysis.chapters:
        for ch in analysis.chapters:
            sections.append(
                {
                    "label": ch.title,
                    "start": round(float(ch.start), 2),
                    "end": round(float(ch.end), 2),
                }
            )
    else:
        for line in analysis.lyric_lines:
            sec = (line.section or "").strip()
            if not sec:
                continue
            if sections and sections[-1]["label"] == sec:
                if line.end is not None:
                    sections[-1]["end"] = round(float(line.end), 2)
            else:
                entry: dict[str, Any] = {"label": sec}
                if line.start is not None:
                    entry["start"] = round(float(line.start), 2)
                if line.end is not None:
                    entry["end"] = round(float(line.end), 2)
                sections.append(entry)
    return {
        "tempo_bpm": round(float(analysis.tempo_bpm), 2),
        "duration": round(float(analysis.duration), 2),
        "sections": sections,
    }


def _stem_lyric_sync_milestone_payload(
    project: Project,
    analysis: Analysis | None,
    *,
    effective_style: VideoStyle | None = None,
) -> dict[str, Any]:
    mode = getattr(project.config, "mode", None)
    resolved_style = (
        effective_style
        if effective_style is not None
        else getattr(getattr(project.config, "planning", None), "video_style", None)
    )
    if mode is ProjectMode.MIX or resolved_style is VideoStyle.VISUAL:
        return {"has_vocals": False, "word_count": 0}

    inputs_cfg = getattr(project.config, "inputs", None)
    vocals_rel = (
        _vocals_rel(project.config)
        if inputs_cfg is not None and hasattr(inputs_cfg, "vocals")
        else "inputs/vocals.wav"
    )
    vocals_path = _resolve_project_file_no_symlink(project, vocals_rel)
    marker = _resolve_project_file_no_symlink(project, "inputs/.vocals_from_mix")
    has_isolated_vocals = (
        vocals_path is not None
        and vocals_path.is_file()
        and not (marker is not None and marker.is_file())
    )
    word_count = 0
    if analysis is not None:
        if analysis.cut_features is not None and analysis.cut_features.word_spans:
            word_count = len(analysis.cut_features.word_spans)
        elif analysis.lyric_lines:
            word_count = sum(
                len(line.text.split()) for line in analysis.lyric_lines if line.text.strip()
            )
    else:
        raw_wt_rel = getattr(inputs_cfg, "word_timestamps", None)
        wt_path = (
            _resolve_project_file_no_symlink(project, raw_wt_rel)
            if isinstance(raw_wt_rel, str) and raw_wt_rel.strip()
            else None
        )
        if wt_path is not None and wt_path.is_file():
            try:
                if wt_path.stat().st_size <= 2 * 1024 * 1024:
                    raw_wt = json.loads(wt_path.read_text(encoding="utf-8-sig"))
                    if isinstance(raw_wt, list):
                        word_count = sum(
                            1
                            for item in raw_wt
                            if isinstance(item, dict)
                            and isinstance(item.get("word"), str)
                            and bool(item["word"].strip())
                        )
            except (OSError, UnicodeDecodeError, ValueError, RecursionError):
                word_count = 0
        if word_count == 0:
            raw_lyr_rel = getattr(inputs_cfg, "lyrics", None)
            lyr_path = (
                _resolve_project_file_no_symlink(project, raw_lyr_rel)
                if isinstance(raw_lyr_rel, str) and raw_lyr_rel.strip()
                else None
            )
            if lyr_path is not None and lyr_path.is_file():
                try:
                    if lyr_path.stat().st_size <= 512 * 1024:
                        raw_lyrics = lyr_path.read_text(encoding="utf-8-sig")
                        if not _is_placeholder_lyrics(raw_lyrics):
                            parse_lyrics_fn = getattr(mvd_audio_lyrics, "parse_lyrics", None)
                            if callable(parse_lyrics_fn):
                                word_count = sum(
                                    len(line.text.split())
                                    for line in parse_lyrics_fn(raw_lyrics)
                                    if getattr(line, "text", "").strip()
                                )
                            else:
                                word_count = sum(
                                    len(re.sub(r"^(?:\s*\[[^\]]*\])+\s*", "", line).split())
                                    for line in raw_lyrics.splitlines()
                                    if line.strip()
                                )
                except (OSError, UnicodeDecodeError):
                    word_count = 0
    has_vocals = bool(
        has_isolated_vocals or word_count > 0 or (analysis is not None and analysis.vocal_windows)
    )
    return {
        "has_vocals": has_vocals,
        "word_count": word_count,
    }


def _clean_milestone_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    return [item.strip() for item in raw if isinstance(item, str) and item.strip()]


def _clean_milestone_text(raw: Any) -> str:
    return raw.strip() if isinstance(raw, str) else ""


def _serialize_interpretation_milestone(
    interp: SongInterpretation | None,
) -> dict[str, Any] | None:
    if interp is None:
        return None
    meaning = _clean_milestone_text(getattr(interp, "meaning", None))
    tone = _clean_milestone_text(getattr(interp, "tone", None))
    music_feel = _clean_milestone_text(getattr(interp, "music_feel", None))
    visual_motifs = _clean_milestone_str_list(getattr(interp, "visual_motifs", None))
    lyric_music_friction = _clean_milestone_text(getattr(interp, "lyric_music_friction", None))
    anchor_lines = _clean_milestone_str_list(getattr(interp, "anchor_lines", None))
    napkin_motif = _clean_milestone_text(getattr(interp, "napkin_motif", None))
    literal_traps = _clean_milestone_str_list(getattr(interp, "literal_traps", None))
    raw_beats = getattr(interp, "section_beats", None)
    beats_iter = raw_beats if isinstance(raw_beats, (list, tuple)) else ()
    section_beats = [
        {
            "section": _clean_milestone_text(getattr(beat, "section", None)),
            "emotion": _clean_milestone_text(getattr(beat, "emotion", None)),
            "story_function": _clean_milestone_text(getattr(beat, "story_function", None)),
            "visual_beat": _clean_milestone_text(getattr(beat, "visual_beat", None)),
            "camera_energy": _clean_milestone_text(getattr(beat, "camera_energy", None)),
        }
        for beat in beats_iter
        if _clean_milestone_text(getattr(beat, "section", None))
    ]
    if not (
        meaning
        or tone
        or music_feel
        or visual_motifs
        or lyric_music_friction
        or anchor_lines
        or napkin_motif
        or literal_traps
        or section_beats
    ):
        return None
    return {
        "meaning": meaning,
        "tone": tone,
        "music_feel": music_feel,
        "visual_motifs": visual_motifs,
        "lyric_music_friction": lyric_music_friction,
        "anchor_lines": anchor_lines,
        "napkin_motif": napkin_motif,
        "literal_traps": literal_traps,
        "section_beats": section_beats,
    }


def _treatment_cast_milestone_payload(manifest: Manifest) -> dict[str, Any]:
    bible = manifest.visual_bible
    if manifest.characters:
        characters = [
            {
                "id": cid,
                "name": char.name,
                "role": getattr(char, "role", None),
                "appearance": char.appearance,
                "wardrobe_ids": list(char.wardrobe_ids),
            }
            for cid, char in manifest.characters.items()
        ]
    elif (
        manifest.character.name.strip()
        or manifest.character.appearance.strip()
        or manifest.character.wardrobe
    ):
        solo = manifest.character
        solo_id = _slugify_character_id(solo.name, fallback="lead") if solo.name.strip() else "lead"
        characters = [
            {
                "id": solo_id,
                "name": solo.name,
                "role": getattr(solo, "role", None),
                "appearance": solo.appearance,
                "wardrobe_ids": list(solo.wardrobe_ids),
            }
        ]
    else:
        characters = []
    payload: dict[str, Any] = {
        "characters": characters,
        "settings": [{"name": s.name, "description": s.description} for s in bible.settings],
        "concept": bible.concept,
    }
    interp_payload = _serialize_interpretation_milestone(bible.interpretation)
    if interp_payload is not None:
        payload["interpretation"] = interp_payload
    return payload


def _shot_planning_milestone_payload(manifest: Manifest) -> dict[str, Any]:
    lipsync_shots = sum(1 for s in manifest.shots if s.type is ShotType.LIPSYNC)
    return {
        "total_shots": len(manifest.shots),
        "lipsync_shots": lipsync_shots,
        "broll_shots": len(manifest.shots) - lipsync_shots,
    }


def analyze_and_plan_prompts(
    project_id: str,
    *,
    force: bool = False,
    phase: PlanPhase = "full",
    max_lipsync_share: float | None = None,
    update_max_lipsync_share: bool = False,
    max_broll_share: float | None = None,
    update_max_broll_share: bool = False,
    mode: ProjectMode | None = None,
    apply_tuning: bool = False,
    auto_tune: bool | None = None,
    video_style: VideoStyle | None = None,
    vocals: Literal["auto", "solo", "multi"] | None = None,
    phrase_dp_slicing: bool | None = None,
    prefer_vocal_onset: bool | None = None,
    broll_min_clip_seconds: float | None = None,
    update_broll_min_clip_seconds: bool = False,
    audio_listen: AudioListenMode | None = None,
    director_guidance: str | None = None,
    exclusions: Sequence[str] | None = None,
    on_milestone: Callable[[str, dict[str, Any]], None] | None = None,
    auto_prepare_cast_after_plan: bool = False,
) -> ProjectDetail:
    """Run mvdirector.api.analyze and mvdirector.api.plan to generate prompts for user review."""
    ctx = current_request_context()
    with get_extensions().lock_provider.acquire(project_id, ctx):
        detail = _analyze_and_plan_prompts_locked(
            project_id,
            force=force,
            phase=phase,
            max_lipsync_share=max_lipsync_share,
            update_max_lipsync_share=update_max_lipsync_share,
            max_broll_share=max_broll_share,
            update_max_broll_share=update_max_broll_share,
            mode=mode,
            apply_tuning=apply_tuning,
            auto_tune=auto_tune,
            video_style=video_style,
            vocals=vocals,
            phrase_dp_slicing=phrase_dp_slicing,
            prefer_vocal_onset=prefer_vocal_onset,
            broll_min_clip_seconds=broll_min_clip_seconds,
            update_broll_min_clip_seconds=update_broll_min_clip_seconds,
            audio_listen=audio_listen,
            director_guidance=director_guidance,
            exclusions=exclusions,
            on_milestone=on_milestone,
        )
    if auto_prepare_cast_after_plan and phase != "treatment":
        with _OSS_BACKGROUND_LOCK:
            if (
                project_id in _OSS_ACTIVE_BACKGROUND_JOBS
                and _OSS_ACTIVE_BACKGROUND_OPS.get(project_id) == "plan"
            ):
                _OSS_ACTIVE_BACKGROUND_OPS[project_id] = "casting"
        try:
            detail = prepare_all_casting(project_id)
        except Exception as exc:  # noqa: BLE001 - auto-prepare is non-fatal after planning
            logger.warning(
                "Auto-prepare cast & sets after plan failed for project %s: %s",
                _sanitize_log_value(project_id),
                _sanitize_log_value(exc),
            )
    return detail


def _analyze_and_plan_prompts_locked(
    project_id: str,
    *,
    force: bool = False,
    phase: PlanPhase = "full",
    max_lipsync_share: float | None = None,
    update_max_lipsync_share: bool = False,
    max_broll_share: float | None = None,
    update_max_broll_share: bool = False,
    mode: ProjectMode | None = None,
    apply_tuning: bool = False,
    auto_tune: bool | None = None,
    video_style: VideoStyle | None = None,
    vocals: Literal["auto", "solo", "multi"] | None = None,
    phrase_dp_slicing: bool | None = None,
    prefer_vocal_onset: bool | None = None,
    broll_min_clip_seconds: float | None = None,
    update_broll_min_clip_seconds: bool = False,
    audio_listen: AudioListenMode | None = None,
    director_guidance: str | None = None,
    exclusions: Sequence[str] | None = None,
    on_milestone: Callable[[str, dict[str, Any]], None] | None = None,
) -> ProjectDetail:
    """Locked planning pass (releases lock before any optional cast/set GPU fan-out)."""
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    root = project.root

    effective_mode = mode if mode is not None else project.config.mode
    if effective_mode is ProjectMode.MIX and phase != "full":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Plan phase '{phase}' is only supported in standard mode, not mix mode.",
        )

    if phase == "shots" and not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft a story treatment first before directing shots.",
        )

    _require_safe_analysis_inputs(
        project,
        demo_mode=bool(meta["demo_mode"]),
        effective_mode=effective_mode,
    )
    if _is_unsafe_local_state_file(project, "manifest.json"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project manifest path must be a regular file inside the project workspace.",
        )
    backup_path = _require_safe_input_path(project, "manifest.backup.json", label="manifest backup")

    if _has_safe_manifest(project):
        try:
            existing = _load_manifest_safe(project)
        except MVDError:
            existing = None
        has_attempts = bool(
            existing and any(s.still.attempts or s.video.attempts for s in existing.shots)
        )
        has_approvals = bool(
            meta["prompts_approved"]
            or meta["video_prompts_approved"]
            or any(v == "approved" for v in meta["still_approvals"].values())
            or any(v == "approved" for v in meta["video_approvals"].values())
        )
        if (has_attempts or has_approvals) and not force:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Project already has generated assets or approved prompts. "
                    "Pass force=true to re-plan and overwrite."
                ),
            )
        if not project.manifest_path.is_symlink() and project.manifest_path.is_file():
            _copy_file_atomic(project.manifest_path, backup_path)

    config_changed = False
    mode_changed = False
    if mode is not None and project.config.mode != mode:
        project.config.mode = mode
        config_changed = True
        mode_changed = True
    if auto_tune is not None and project.config.auto_tune != auto_tune:
        project.config.auto_tune = auto_tune
        config_changed = True
    if video_style is not None and project.config.planning.video_style != video_style:
        project.config.planning.video_style = video_style
        config_changed = True
    if vocals is not None and project.config.planning.vocals != vocals:
        project.config.planning.vocals = vocals
        config_changed = True
    if update_max_lipsync_share and project.config.planning.max_lipsync_share != max_lipsync_share:
        project.config.planning.max_lipsync_share = max_lipsync_share
        config_changed = True
    if (
        update_max_broll_share
        and hasattr(project.config.planning, "max_broll_share")
        and project.config.planning.max_broll_share != max_broll_share
    ):
        project.config.planning.max_broll_share = max_broll_share
        config_changed = True

    if (
        phrase_dp_slicing is not None
        and project.config.video.phrase_dp_slicing != phrase_dp_slicing
    ):
        project.config.video.phrase_dp_slicing = phrase_dp_slicing
        config_changed = True

    if (
        prefer_vocal_onset is not None
        and project.config.video.prefer_vocal_onset != prefer_vocal_onset
    ):
        project.config.video.prefer_vocal_onset = prefer_vocal_onset
        config_changed = True
    if update_broll_min_clip_seconds:
        if (
            broll_min_clip_seconds is not None
            and broll_min_clip_seconds > project.config.video.min_clip_seconds
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"broll_min_clip_seconds ({broll_min_clip_seconds}) must not exceed "
                    f"min_clip_seconds ({project.config.video.min_clip_seconds})."
                ),
            )
        if project.config.video.broll_min_clip_seconds != broll_min_clip_seconds:
            project.config.video.broll_min_clip_seconds = broll_min_clip_seconds
            config_changed = True
    if audio_listen is not None and project.config.planning.audio_listen != audio_listen:
        project.config.planning.audio_listen = audio_listen
        config_changed = True
    if exclusions is not None:
        cleaned_exclusions = normalize_exclusions(list(exclusions))
        if cleaned_exclusions != project.config.inputs.exclusions:
            project.config.inputs.exclusions = cleaned_exclusions
            config_changed = True

    if _apply_mode_input_defaults(project, meta):
        config_changed = True

    if config_changed:
        _write_project_config(root, project.config)
        project.storage.push()
        project = open_project(project_id)
        if mode_changed and mode is not None:
            _save_project_meta(project_id, mode=mode)

    if director_guidance is not None:
        cleaned_guidance = director_guidance.strip()
        if cleaned_guidance != str(meta.get("director_guidance") or "").strip():
            _save_project_meta(project_id, director_guidance=cleaned_guidance)
            meta = get_project_row(project_id)

    effective_style = project.config.planning.video_style

    op = OperationContext(
        operation="plan",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        metadata={"video_style": effective_style.value, "phase": phase},
    )
    # Stages shown by GET /progress while the user waits (planning takes 1-2 min for a song).
    _reset_plan_milestones(project_id)
    with _track_live_progress(
        project_id,
        operation="plan",
        label=(
            "Reading your song & drafting a story treatment"
            if phase == "treatment"
            else (
                "Directing beat-locked shots from your story"
                if phase == "shots"
                else "Preparing your style notes"
            )
        ),
        total_items=PLAN_STAGE_COUNT,
        comfy_state=None,
    ):
        return _run_plan_stages(
            project_id,
            project,
            op,
            meta,
            apply_tuning=apply_tuning,
            effective_style=effective_style,
            force=force,
            phase=phase,
            on_milestone=on_milestone,
        )


def _ensure_isolated_vocals_for_lipsync(
    project: Project,
    *,
    demo_mode: bool,
    effective_style: VideoStyle,
    project_id: str,
) -> bool:
    """Separate lead vocals from ``inputs/mix.wav`` when ``vocals.wav`` is still a mix copy.

    Uploading a single mix file without a vocals stem writes ``.vocals_from_mix`` so planning
    and lip-sync can still proceed when Demucs is unavailable. In Live lip-sync mode, isolate
    vocals automatically with Demucs before analysis so vocal windows, Whisper alignment,
    audio-driven video conditioning and lip-sync QC receive true vocals instead of full-mix drums.
    """
    if (
        demo_mode
        or project.config.mode is ProjectMode.MIX
        or effective_style is not VideoStyle.LIPSYNC
    ):
        return False
    marker = _resolve_project_file_no_symlink(project, "inputs/.vocals_from_mix")
    if marker is None or not marker.is_file():
        return False
    mix_path = _resolve_project_file_no_symlink(project, project.config.inputs.mix)
    if mix_path is None or not mix_path.is_file():
        return False
    vocals_rel = _vocals_rel(project.config)
    vocals_target = _resolve_project_file_no_symlink(project, vocals_rel)
    if vocals_target is None:
        return False
    _set_live_progress_stage(
        project_id, label="Separating lead vocals from the mix", completed_items=0
    )
    handled_remotely = False
    remote_separate = getattr(get_extensions().execution_hook, "separate_stems", None)
    if callable(remote_separate):
        try:
            handled_remotely = bool(
                remote_separate(
                    project_id=project_id,
                    project=project,
                    mix_path=mix_path,
                    vocals_out=vocals_target,
                    drums_out=None,
                    model=project.config.prepare.stem_model,
                    device=project.config.prepare.stem_device,
                )
            )
        except ComfyCancelledError:
            raise  # user paused: never fall back to slow local CPU work
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Remote vocal separation hook failed for project %s (%s); "
                "falling back to local separation.",
                _sanitize_log_value(project_id),
                _sanitize_log_value(exc),
            )
            handled_remotely = False
    if not (handled_remotely and vocals_target.is_file()):
        if importlib_util.find_spec("demucs") is None:
            logger.warning(
                "Project %s is using an unseparated mix copy as vocals.wav (demucs not installed); "
                "lip-sync and vocal window detection may be degraded.",
                _sanitize_log_value(project_id),
            )
            return False
        try:
            separator = mvd_stems.DemucsSeparator(
                model=project.config.prepare.stem_model,
                device=project.config.prepare.stem_device,
            )
            separator.separate(mix_path, vocals_target)
        except (MVDError, OSError, RuntimeError) as exc:
            logger.warning(
                "Automatic Demucs vocal separation failed for project %s (%s); "
                "continuing with existing vocals.wav.",
                _sanitize_log_value(project_id),
                _sanitize_log_value(exc),
            )
            return False
    _clear_vocals_from_mix_marker(project)
    _push_storage_files_best_effort(project, [vocals_rel])
    logger.info(
        "Separated isolated vocals.wav (%s) for project %s",
        "remote" if handled_remotely else "local",
        _sanitize_log_value(project_id),
    )
    return True


_AUTO_TRANSCRIBE_MARKER = ".auto_transcribe_attempted.json"


def _clear_stale_word_timestamps(project: Project, *, demo_mode: bool) -> bool:
    """Reset or remove ``inputs.word_timestamps`` when source audio or lyrics change.

    Returns True when ``project.config.inputs.word_timestamps`` was modified and must be saved.
    """
    wt_rel = project.config.inputs.word_timestamps
    if not wt_rel:
        return False
    wt_path = _resolve_project_file_no_symlink(project, wt_rel)
    if wt_path is None or wt_path == project.root / "inputs":
        if demo_mode:
            return False
        project.config.inputs.word_timestamps = None
        return True
    if demo_mode:
        atomic_write(wt_path, "[]\n")
        return False
    _safe_unlink_file(wt_path)
    project.config.inputs.word_timestamps = None
    return True


def _clear_auto_transcribe_marker(project: Project) -> None:
    """Remove the auto-transcription attempt cache when source audio changes."""
    marker = _resolve_project_file_no_symlink(project, f"inputs/{_AUTO_TRANSCRIBE_MARKER}")
    if marker is not None:
        _safe_unlink_file(marker)


def _sha256_file_streaming(path: Path) -> str:
    """Compute a streaming SHA-256 hex digest without loading large audio files into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _ensure_transcribed_lyrics_for_vocal_track(
    project: Project,
    *,
    demo_mode: bool,
    effective_style: VideoStyle,
    project_id: str,
) -> bool:
    """Auto-transcribe missing lyrics locally before analysis/planning on live vocal tracks.

    Runs local ``faster-whisper`` transcription and text-only section structuring (strictly
    ``audio_path=None`` so raw audio never leaves the host), persisting ``inputs/lyrics.txt``,
    its inferred-tags marker, and ``inputs/word_timestamps.json`` so ``analyze`` aligns immediately
    without running transcription twice. Never overwrites user-supplied lyrics or style guidance.
    """
    if demo_mode or project.config.mode is ProjectMode.MIX or effective_style is VideoStyle.VISUAL:
        return False

    lyrics_rel = _lyrics_rel(project.config)
    lyrics_path = _resolve_project_file_no_symlink(project, lyrics_rel)
    if lyrics_path is None or lyrics_path == project.root / "inputs":
        return False
    wt_rel = project.config.inputs.word_timestamps or "inputs/word_timestamps.json"
    wt_path = _resolve_project_file_no_symlink(project, wt_rel)
    if wt_path is None or wt_path == project.root / "inputs":
        return False

    existing_lyrics = _read_optional_text(lyrics_path) or ""
    if existing_lyrics.strip() and not _is_placeholder_lyrics(existing_lyrics):
        return False

    vocals_path = _resolve_project_file_no_symlink(project, _vocals_rel(project.config))
    if vocals_path is not None and not vocals_path.is_file():
        vocals_path = None
    mix_path = (
        _resolve_project_file_no_symlink(project, project.config.inputs.mix)
        if project.config.inputs.mix
        else None
    )
    if mix_path is not None and not mix_path.is_file():
        mix_path = None
    audio_path = vocals_path or mix_path
    if audio_path is None:
        return False

    marker_path = _resolve_project_file_no_symlink(project, f"inputs/{_AUTO_TRANSCRIBE_MARKER}")
    audio_sha = _sha256_file_streaming(audio_path)
    if marker_path is not None and marker_path.is_file():
        with suppress(OSError, json.JSONDecodeError, TypeError):
            prev = json.loads(marker_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and prev.get("audio_sha256") == audio_sha:
                return False

    _set_live_progress_stage(
        project_id, label="Transcribing lyrics from the audio", completed_items=0
    )

    settings = get_settings()
    stored_studio = studio_settings.load_studio_settings()
    prep_cfg = project.config.model_copy(deep=True)
    prep_cfg.prepare.whisper_model = (
        stored_studio.active_transcription_model()
        or settings.whisper_model
        or _default_transcription_model()
    )
    style_path = (
        _resolve_project_file_no_symlink(project, project.config.inputs.style)
        if project.config.inputs.style
        else None
    )
    style_hint = _read_optional_text(style_path) or ""
    effective_prepare, _ = mvd_tuning.tune_prepare_config(
        prep_cfg,
        lyrics_text="",
        style_text=style_hint,
        title_hint=project.config.title,
    )
    transcript = None
    remote_transcribe = getattr(get_extensions().execution_hook, "transcribe_audio", None)
    if callable(remote_transcribe):
        try:
            transcript = remote_transcribe(
                project_id=project_id,
                project=project,
                audio_path=audio_path,
                model_size=effective_prepare.whisper_model,
                language=effective_prepare.whisper_language,
                multilingual=effective_prepare.whisper_multilingual,
            )
        except ComfyCancelledError:
            raise  # user paused: never fall back to slow local CPU work
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Remote lyric transcription hook failed for project %s (%s); "
                "falling back to local transcription.",
                _sanitize_log_value(project_id),
                _sanitize_log_value(exc),
            )
            transcript = None

    if transcript is None:
        if importlib_util.find_spec("faster_whisper") is None:
            logger.warning(
                "Project %s has no lyrics and faster-whisper is not installed; "
                "skipping automatic lyric transcription.",
                _sanitize_log_value(project_id),
            )
            return False
        transcriber = mvd_audio_lyrics.WhisperTranscriber(
            model_size=effective_prepare.whisper_model,
            language=effective_prepare.whisper_language,
            multilingual=effective_prepare.whisper_multilingual,
            stall_timeout_seconds=effective_prepare.whisper_stall_timeout_seconds,
        )
        try:
            transcript = transcriber.transcribe(audio_path)
        except (MVDError, OSError, RuntimeError) as exc:
            logger.warning(
                "Automatic lyric transcription failed for project %s (%s); "
                "continuing without transcribed lyrics.",
                _sanitize_log_value(project_id),
                _sanitize_log_value(exc),
            )
            return False

    if marker_path is not None:
        atomic_write(
            marker_path,
            json.dumps(
                {"audio_sha256": audio_sha, "transcribed_words": len(transcript.words)},
                indent=2,
            )
            + "\n",
        )

    if not transcript.words:
        logger.info(
            "Automatic transcription found no sung words for project %s; "
            "treating track as instrumental.",
            _sanitize_log_value(project_id),
        )
        return False

    # Build a lightweight summary and structure the text transcript into [Section] blocks.
    # Strictly pass audio_path=None so raw audio never leaves the host for third-party LLMs.
    used_llm = False
    formatted_lyrics = ""
    try:
        vocal_samples = mvd_audio_analysis.load_mono(audio_path)
        mix_samples = (
            vocal_samples
            if (mix_path is None or mix_path.resolve() == audio_path.resolve())
            else mvd_audio_analysis.load_mono(mix_path)
        )
        summary = mvd_prepare.summarize_audio(
            mix_samples,
            vocal_samples,
            project.config.video.beats_per_bar,
            project_root=project.root,
            words=transcript.words,
        )
        llm_client = None
        if project.config.llm.enabled:
            with suppress(MVDError, OSError, RuntimeError):
                llm_client = mvd_llm_factory.build_llm(
                    project.config.llm, environ=project.environ()
                )
        try:
            if llm_client is not None:
                try:
                    inferred, used_llm = mvd_prepare.infer_inputs_from_transcript(
                        transcript, summary, llm=llm_client, audio_path=None
                    )
                    formatted_lyrics = inferred.lyrics.strip()
                except (MVDError, OSError, RuntimeError) as exc:
                    logger.warning(
                        "LLM lyric sectioning failed for project %s (%s); "
                        "falling back to heuristic transcript formatting.",
                        _sanitize_log_value(project_id),
                        _sanitize_log_value(exc),
                    )
        finally:
            closer = getattr(llm_client, "close", None)
            if callable(closer):
                with suppress(Exception):
                    closer()
        if not formatted_lyrics or formatted_lyrics.casefold() == "[instrumental]":
            inferred_fallback, _ = mvd_prepare.infer_inputs_from_transcript(
                transcript, summary, llm=None, audio_path=None
            )
            formatted_lyrics = inferred_fallback.lyrics.strip()
    except (MVDError, OSError, RuntimeError) as exc:
        logger.warning(
            "Audio summary/formatting fallback triggered for project %s (%s).",
            _sanitize_log_value(project_id),
            _sanitize_log_value(exc),
        )
        formatted_lyrics = mvd_prepare.format_transcript_as_lyrics(transcript.segments).strip()

    if not formatted_lyrics or formatted_lyrics.casefold() == "[instrumental]":
        return False

    if (
        _resolve_project_file_no_symlink(project, lyrics_rel) is None
        or _resolve_project_file_no_symlink(project, wt_rel) is None
    ):
        return False
    lyrics_payload = formatted_lyrics + "\n"
    project.write_text(lyrics_rel, lyrics_payload)
    inferred_marker_rel = _inferred_marker_rel(lyrics_rel)
    wrote_inferred_marker = False
    if _resolve_project_file_no_symlink(project, inferred_marker_rel) is not None:
        project.write_text(
            inferred_marker_rel,
            mvd_prepare.inferred_lyrics_marker_text(
                lyrics_payload, source="llm" if used_llm else "heuristic"
            ),
        )
        wrote_inferred_marker = True

    wt_payload = (
        json.dumps([w.model_dump() for w in transcript.words], indent=2, ensure_ascii=False) + "\n"
    )
    project.write_text(wt_rel, wt_payload)

    config_dirty = False
    if not (project.config.inputs.lyrics or "").strip():
        project.config.inputs.lyrics = lyrics_rel
        config_dirty = True
    if project.config.inputs.word_timestamps != wt_rel:
        project.config.inputs.word_timestamps = wt_rel
        config_dirty = True
    if config_dirty:
        _write_project_config(project.root, project.config)

    pushed_files = [lyrics_rel]
    if wrote_inferred_marker:
        pushed_files.append(inferred_marker_rel)
    pushed_files.append(wt_rel)
    if marker_path is not None:
        pushed_files.append(f"inputs/{_AUTO_TRANSCRIBE_MARKER}")
    pushed_files.append(CONFIG_FILENAME)
    _push_storage_files_best_effort(project, pushed_files)
    _invalidate_analysis_if_lyrics_stale(project, lyrics_payload)

    logger.info(
        "Auto-transcribed %d word(s) into %s for project %s (sectioned via %s)",
        len(transcript.words),
        lyrics_rel,
        _sanitize_log_value(project_id),
        "llm" if used_llm else "heuristic",
    )
    return True


def _apply_mode_input_defaults(project: Project, meta: dict[str, Any]) -> bool:
    """Apply the MIX-mode and demo-mode input defaults that analysis reads.

    Shared by planning and analyze-only so both hash identical inputs and a later plan reuses an
    earlier analysis. Returns True when ``project.config`` changed and must be written back.
    """
    changed = False
    if project.config.mode is ProjectMode.MIX:
        if project.config.video.max_clip_seconds < project.config.mix.clip_seconds:
            project.config.video.max_clip_seconds = project.config.mix.clip_seconds
            changed = True
        if project.config.inputs.tracklist:
            tl_path = _resolve_project_file_no_symlink(project, project.config.inputs.tracklist)
            if tl_path is None or not tl_path.is_file():
                project.config.inputs.tracklist = None
                changed = True
    elif meta["demo_mode"]:
        inputs_dir = _require_safe_inputs_dir(project)
        wt_path = _require_safe_input_path(
            project,
            "inputs/word_timestamps.json",
            label="word timestamps",
            disallow_paths=(inputs_dir,),
        )
        if not wt_path.is_file():
            atomic_write(wt_path, "[]\n")
        if project.config.inputs.word_timestamps != "inputs/word_timestamps.json":
            project.config.inputs.word_timestamps = "inputs/word_timestamps.json"
            changed = True
    return changed


ANALYZE_STAGE_COUNT = 1


def analyze_audio_only(project_id: str) -> ProjectDetail:
    """Analyze the uploaded song without planning, so ``analysis.json`` exists before launch.

    Lets a client show tempo, sections and vocals (and keep the user busy with optional
    questions) while analysis runs. It performs the same style sync, vocal isolation and
    analysis as the first half of :func:`analyze_and_plan_prompts` and records the same
    fingerprint, so a later plan reuses this result when the audio, lyrics, style and title are
    unchanged. If any of them changed, the plan re-analyzes as it always did. Style reference
    images are not synthesized here (no LLM call); that stays part of planning.

    A project that already has a manifest is returned unchanged.
    """
    ctx = current_request_context()
    with get_extensions().lock_provider.acquire(project_id, ctx):
        meta = get_project_row(project_id)
        project = open_project(project_id)
        if _is_unsafe_local_state_file(project, "manifest.json"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Project manifest path must be a regular file inside the project workspace.",
            )
        if _has_safe_manifest(project):
            return build_project_detail(project_id)
        mix_path = _resolve_project_file_no_symlink(project, project.config.inputs.mix)
        if mix_path is None or not mix_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Upload a song before analyzing it.",
            )
        _require_safe_analysis_inputs(project, demo_mode=bool(meta["demo_mode"]))
        if _apply_mode_input_defaults(project, meta):
            _write_project_config(project.root, project.config)
            project.storage.push()
            project = open_project(project_id)
        effective_style = project.config.planning.video_style
        # Scoped as ``analyze`` (CPU-only audio work), distinct from ``prepare`` and ``plan``
        # so Activity feeds never display automatic upload analysis as a completed Prepare job.
        op = OperationContext(
            operation="analyze",
            project_id=project_id,
            ctx=ctx,
            demo_mode=meta["demo_mode"],
            metadata={"video_style": effective_style.value, "analysis_only": True},
        )
        with _track_live_progress(
            project_id,
            operation="analyze",
            label="Preparing your song",
            total_items=ANALYZE_STAGE_COUNT,
            comfy_state=None,
        ):
            with scoped_project(project, op) as scoped:
                _sync_style_document(
                    scoped,
                    demo_mode=meta["demo_mode"],
                    music_style=meta["music_style"],
                    director_guidance=meta["director_guidance"],
                    exclusions=scoped.config.inputs.exclusions,
                    use_llm=False,
                    project_id=project_id,
                )
                _ensure_isolated_vocals_for_lipsync(
                    scoped,
                    demo_mode=meta["demo_mode"],
                    effective_style=effective_style,
                    project_id=project_id,
                )
                _run_analysis_stage(project_id, scoped, op, meta, apply_tuning=False)
            _set_live_progress_stage(
                project_id, label="Song analysis ready", completed_items=ANALYZE_STAGE_COUNT
            )
    return build_project_detail(project_id)


def _run_analysis_stage(
    project_id: str,
    scoped: Project,
    op: OperationContext,
    meta: dict[str, Any],
    *,
    apply_tuning: bool,
    ignore_style_for_reuse: bool = False,
) -> Analysis | None:
    """Run (or reuse) ``mvdirector.api.analyze`` on an already-scoped project.

    Shared by the plan flow and the analyze-only flow so both reuse the same
    ``analysis.json`` + fingerprint. Reuses the cached analysis when no input or setting that
    analysis reads has changed since it was recorded.
    """
    # 1. Analyze audio track (& stems or mix chapters) via mvdirector.api.analyze.
    # Analysis (stem loading, beat tracking, Whisper lyric alignment) is the slowest part of
    # planning and depends only on the audio, lyrics and audio settings, so a re-plan that
    # changed none of them reuses analysis.json. An explicit tuning request always re-runs.
    analysis_obj: Analysis | None = None
    reusable = (
        _reusable_analysis(scoped, ignore_style=True)
        if ignore_style_for_reuse
        else _reusable_analysis(scoped)
    )
    if not apply_tuning and reusable:
        logger.info("Inputs unchanged since last analysis; reusing analysis.json")
        _set_live_progress_stage(
            project_id, label="Reusing your earlier audio analysis", completed_items=0
        )
        with suppress(MVDError):
            analysis_obj = _load_analysis_safe(scoped)
    else:
        _set_live_progress_stage(
            project_id,
            label="Analyzing the audio: beats, sections and lyric timing",
            completed_items=0,
        )
        analyze_kwargs = resolve_stage_kwargs(
            "analyze",
            scoped,
            op,
            {
                "apply_tuning": apply_tuning,
                "mode": scoped.config.mode,
            },
            target=mvd_api.analyze,
        )
        analyzed_project = scoped
        handled_remotely = False
        remote_analyze = (
            getattr(get_extensions().execution_hook, "analyze_audio", None)
            if not meta["demo_mode"]
            else None
        )
        if callable(remote_analyze):
            try:
                remote_result = remote_analyze(
                    project_id=project_id,
                    project=scoped,
                    apply_tuning=apply_tuning,
                    mode=scoped.config.mode,
                    analyze_kwargs=dict(analyze_kwargs),
                )
            except ComfyCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Remote audio analysis hook failed for project %s (%s); "
                    "falling back to local analysis.",
                    _sanitize_log_value(project_id),
                    _sanitize_log_value(exc),
                )
                remote_result = None
            if isinstance(remote_result, tuple) and len(remote_result) == 2:
                cand_proj, cand_analysis = remote_result
                if isinstance(cand_proj, Project) and isinstance(cand_analysis, Analysis):
                    analyzed_project, analysis_obj = cand_proj, cand_analysis
                    handled_remotely = True
            elif isinstance(remote_result, Analysis):
                analysis_obj = remote_result
                handled_remotely = True
                # The hook returned only the in-memory result: persist it so later stages,
                # the fingerprint and the storage push below see a real analysis.json.
                atomic_write(scoped.root / "analysis.json", analysis_obj.model_dump_json(indent=2))

        if not handled_remotely:
            remote_transcribe = (
                getattr(get_extensions().execution_hook, "transcribe_audio", None)
                if not meta["demo_mode"]
                else None
            )
            if (
                callable(remote_transcribe)
                and "transcriber" not in analyze_kwargs
                and "transcriber" in inspect.signature(mvd_api.analyze).parameters
            ):
                prep_cfg = scoped.config.prepare
                remote_transcribe_fn = remote_transcribe

                class _HookTranscriber:
                    def transcribe(self, audio_path: Path) -> Any:
                        try:
                            remote_tr = remote_transcribe_fn(
                                project_id=project_id,
                                project=scoped,
                                audio_path=audio_path,
                                model_size=prep_cfg.whisper_model,
                                language=prep_cfg.whisper_language,
                                multilingual=prep_cfg.whisper_multilingual,
                            )
                            if remote_tr is not None:
                                return remote_tr
                        except ComfyCancelledError:
                            raise
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "Remote transcription hook failed during analysis for project %s "
                                "(%s); falling back to local transcription.",
                                _sanitize_log_value(project_id),
                                _sanitize_log_value(exc),
                            )
                        fallback = mvd_audio_lyrics.WhisperTranscriber(
                            model_size=prep_cfg.whisper_model,
                            language=prep_cfg.whisper_language,
                            multilingual=prep_cfg.whisper_multilingual,
                            stall_timeout_seconds=prep_cfg.whisper_stall_timeout_seconds,
                        )
                        return fallback.transcribe(audio_path)

                analyze_kwargs = {**analyze_kwargs, "transcriber": _HookTranscriber()}
            analyzed_project, analysis_obj = mvd_api.analyze(scoped, **analyze_kwargs)

        _record_analysis_fingerprint(analyzed_project)
        files_to_push = [
            "analysis.json",
            "stem_autopsy_events.json",
            "blind_gut_profile.json",
            _ANALYSIS_FINGERPRINT_FILE,
        ]
        if (
            bool(analyze_kwargs.get("apply_tuning"))
            and not handled_remotely
            and analyzed_project is not scoped
        ):
            files_to_push.append(CONFIG_FILENAME)
        _push_storage_files_best_effort(analyzed_project, files_to_push)
        if analyzed_project is not scoped:
            # Re-sync tuned fields onto the active scoped project without dropping runtime
            # credentials, project_scoper overrides, or demo-mode suppression.
            scoped.config.planning = analyzed_project.config.planning
            scoped.config.music = analyzed_project.config.music
            scoped.config.video = analyzed_project.config.video
            scoped.config.mix = analyzed_project.config.mix
            if not meta["demo_mode"]:
                _apply_runtime_lipsync_backend(scoped.config, project_root=scoped.root)
            else:
                scoped.config.planning.audio_listen = "never"
                scoped.config.planning.audio_llm = None
    return analysis_obj


def _run_plan_stages(
    project_id: str,
    project: Project,
    op: OperationContext,
    meta: dict[str, Any],
    *,
    apply_tuning: bool,
    effective_style: VideoStyle,
    force: bool = False,
    phase: PlanPhase = "full",
    on_milestone: Callable[[str, dict[str, Any]], None] | None = None,
) -> ProjectDetail:
    """Analyze, plan, and build the response, reporting each stage to the live progress feed."""
    ctx = op.ctx
    emitted_milestones: set[str] = set()
    with scoped_project(project, op) as scoped:
        if scoped.config.llm.enabled and not meta["demo_mode"]:
            _release_local_comfy_for_llm(scoped)
        # 0. Synthesize style reference images (if any) and combine with optional text direction
        style_ref_notes = _sync_style_document(
            scoped,
            demo_mode=meta["demo_mode"],
            music_style=meta["music_style"],
            director_guidance=meta["director_guidance"],
            exclusions=scoped.config.inputs.exclusions,
            use_llm=True,
            project_id=project_id,
        )

        # 0b. If the user uploaded only a full mix (no vocals stem) for a live lip-sync project,
        # isolate vocals before analysis so vocal detection & lip-sync get clean vocals.
        _raise_if_plan_paused(project_id)
        _ensure_isolated_vocals_for_lipsync(
            scoped,
            demo_mode=meta["demo_mode"],
            effective_style=effective_style,
            project_id=project_id,
        )

        # 0c. If a live vocal project has no lyrics yet, transcribe locally and structure section
        # tags (text-only; raw audio never leaves the host) so planning uses the real lyrics.
        _raise_if_plan_paused(project_id)
        _ensure_transcribed_lyrics_for_vocal_track(
            scoped,
            demo_mode=meta["demo_mode"],
            effective_style=effective_style,
            project_id=project_id,
        )
        _emit_plan_milestone(
            project_id,
            "stem_lyric_sync",
            _stem_lyric_sync_milestone_payload(scoped, None, effective_style=effective_style),
            ctx,
            on_milestone=on_milestone,
            emitted_keys=emitted_milestones,
        )

        # 1. Analyze audio track (& stems or mix chapters) via mvdirector.api.analyze.
        # Phase 2 ("shots") follows Phase 1 ("treatment"), which already analyzed and tuned the
        # track; reuse the cached analysis when audio/lyrics/DSP inputs are unchanged (even if
        # zero-prompt direction or visual notes updated inputs/style.md between phases).
        _raise_if_plan_paused(project_id)
        reuse_shots_phase = phase == "shots" and _reusable_analysis(scoped, ignore_style=True)
        analysis_apply_tuning = apply_tuning and not reuse_shots_phase
        analysis_obj = _run_analysis_stage(
            project_id,
            scoped,
            op,
            meta,
            apply_tuning=analysis_apply_tuning,
            ignore_style_for_reuse=reuse_shots_phase,
        )

        if analysis_obj is not None:
            _enrich_cached_plan_milestone(
                project_id,
                "stem_lyric_sync",
                _stem_lyric_sync_milestone_payload(
                    scoped, analysis_obj, effective_style=effective_style
                ),
                overwrite=True,
                ctx=ctx,
            )
            _emit_plan_milestone(
                project_id,
                "audio_analysis",
                _audio_analysis_milestone_payload(analysis_obj),
                ctx,
                on_milestone=on_milestone,
                emitted_keys=emitted_milestones,
            )

        # 2. Build the visual bible & shot/chapter manifest via mvdirector.api.plan
        demo_mode_flag = bool(meta["demo_mode"])

        def _forward_mvd_milestone(milestone_key: str, milestone_payload: dict[str, Any]) -> None:
            if milestone_key == "treatment_cast":
                _set_live_progress_stage(
                    project_id,
                    label="Designing the visual world & cast",
                    completed_items=2,
                )
            elif milestone_key == "shot_planning":
                _set_live_progress_stage(
                    project_id,
                    label=f"Directed {milestone_payload.get('total_shots', 0)} shots",
                    completed_items=PLAN_STAGE_COUNT,
                )
            _emit_plan_milestone(
                project_id,
                milestone_key,
                milestone_payload,
                ctx,
                on_milestone=on_milestone,
                emitted_keys=emitted_milestones,
            )

        plan_base_kwargs: dict[str, Any] = {
            "overwrite": True,
            "mode": scoped.config.mode,
            "video_style": (
                effective_style if scoped.config.mode is ProjectMode.STANDARD else None
            ),
            "exclusions": scoped.config.inputs.exclusions or None,
        }
        try:
            plan_params = inspect.signature(mvd_api.plan).parameters
            supports_on_milestone = "on_milestone" in plan_params
            supports_phase = "phase" in plan_params
        except (TypeError, ValueError):
            supports_on_milestone = False
            supports_phase = False
        if supports_on_milestone:
            plan_base_kwargs["on_milestone"] = _forward_mvd_milestone
        if supports_phase and phase != "full":
            plan_base_kwargs["phase"] = phase

        plan_kwargs = resolve_stage_kwargs(
            "plan",
            scoped,
            op,
            plan_base_kwargs,
            target=mvd_api.plan,
        )
        did_replan = False
        if (
            phase == "full"
            and not force
            and not apply_tuning
            and _reusable_plan(
                scoped,
                effective_style=effective_style,
                demo_mode=demo_mode_flag,
                plan_kwargs=plan_kwargs,
                style_ref_notes=style_ref_notes,
            )
        ):
            logger.info("Planning inputs unchanged since last plan; reusing manifest.json")
            manifest = scoped.load_manifest()
            if apply_staged_portraits_to_manifest(project_id, scoped) > 0:
                manifest = scoped.load_manifest()
                scoped.storage.push()
            _emit_plan_milestone(
                project_id,
                "treatment_cast",
                _treatment_cast_milestone_payload(manifest),
                ctx,
                on_milestone=on_milestone,
                emitted_keys=emitted_milestones,
            )
            _emit_plan_milestone(
                project_id,
                "shot_planning",
                _shot_planning_milestone_payload(manifest),
                ctx,
                on_milestone=on_milestone,
                emitted_keys=emitted_milestones,
            )
            _set_live_progress_stage(
                project_id,
                label=f"Reusing existing shot plan ({len(manifest.shots)} shots)",
                completed_items=PLAN_STAGE_COUNT,
                percent=100.0,
            )
        else:
            if phase == "treatment":
                stage_label = (
                    "Drafting your story arc & visual world with the AI director"
                    if scoped.config.llm.enabled
                    else "Drafting your story arc & visual world"
                )
            elif phase == "shots":
                stage_label = (
                    "Directing beat-locked shots from your approved story"
                    if scoped.config.llm.enabled
                    else "Building shots from your approved story"
                )
            else:
                stage_label = (
                    "Writing the shot list with the AI director"
                    if scoped.config.llm.enabled
                    else "Writing the shot list"
                )
            _set_live_progress_stage(
                project_id,
                label=stage_label,
                completed_items=1,
            )
            had_prior_manifest = _has_safe_manifest(scoped)
            scoped, manifest = mvd_api.plan(scoped, **plan_kwargs)
            if "treatment_cast" not in emitted_milestones:
                _emit_plan_milestone(
                    project_id,
                    "treatment_cast",
                    _treatment_cast_milestone_payload(manifest),
                    ctx,
                    on_milestone=on_milestone,
                    emitted_keys=emitted_milestones,
                )
            else:
                interp_payload = _serialize_interpretation_milestone(
                    manifest.visual_bible.interpretation
                )
                if interp_payload is not None:
                    _enrich_cached_plan_milestone(
                        project_id,
                        "treatment_cast",
                        {"interpretation": interp_payload},
                        ctx=ctx,
                    )
            if phase != "treatment" and "shot_planning" not in emitted_milestones:
                _emit_plan_milestone(
                    project_id,
                    "shot_planning",
                    _shot_planning_milestone_payload(manifest),
                    ctx,
                    on_milestone=on_milestone,
                    emitted_keys=emitted_milestones,
                )
            _issue_plan_token(scoped)
            _clear_still_choices(scoped)
            if had_prior_manifest:
                did_replan = True
                wipe_stale_plan_assets(scoped, phase=phase, preserve_staged_portraits=True)

            # In Demo Mode (when LLM is disabled), enrich standard manifests with creative prompts
            if (
                meta["demo_mode"]
                and not scoped.config.llm.enabled
                and manifest.mode is ProjectMode.STANDARD
            ):
                effective_guidance = "\n".join(
                    part
                    for part in (meta["director_guidance"].strip(), style_ref_notes.strip())
                    if part
                )
                with scoped.edit_manifest() as editable:
                    enrich_demo_manifest(
                        editable,
                        meta["music_style"],
                        effective_guidance,
                        video_style=effective_style,
                        preserve_bible=(phase == "shots"),
                    )
                    manifest = editable

            if apply_staged_portraits_to_manifest(project_id, scoped) > 0:
                manifest = scoped.load_manifest()

            if phase != "treatment":
                _record_plan_fingerprint(
                    scoped,
                    effective_style=effective_style,
                    demo_mode=demo_mode_flag,
                    plan_kwargs=plan_kwargs,
                    style_ref_notes=style_ref_notes,
                )
            scoped.storage.push()
            if did_replan:
                _notify_plan_regenerated(project_id, scoped, phase=phase, ctx=ctx)

            _set_live_progress_stage(
                project_id,
                label=(
                    "Story treatment ready for your review"
                    if phase == "treatment"
                    else f"Composing prompts for {len(manifest.shots)} shots"
                ),
                completed_items=2,
            )
    still_approvals = {shot.id: "pending" for shot in manifest.shots}
    video_approvals = {shot.id: "pending" for shot in manifest.shots}
    _save_project_meta(
        project_id,
        mode=project.config.mode,
        stage="prompts_review",
        prompts_approved=False,
        video_prompts_approved=False,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
        exclusions=project.config.inputs.exclusions,
        assembled_video_path="",
        clear_final_render=did_replan,
    )
    return build_project_detail(project_id)


def validate_shot_type_for_style(
    shot_type: ShotType,
    video_style: VideoStyle,
    *,
    mode: ProjectMode | None = None,
) -> None:
    """Enforce mvdirector 0.7+ video_style and mode shot-type invariants."""
    if mode is ProjectMode.MIX and shot_type is not ShotType.BROLL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Visual Mix projects only allow 'broll' shots.",
        )
    if video_style is VideoStyle.VISUAL and shot_type is not ShotType.BROLL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Visual (characterless) video style only allows 'broll' shots.",
        )
    if video_style is VideoStyle.NARRATIVE and shot_type is ShotType.LIPSYNC:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Narrative video style does not allow 'lipsync' shots.",
        )


_PLAN_TOKEN_FILE = ".songfilm_plan_token"


def _issue_plan_token(project: Project) -> None:
    """Mark a fresh plan. ``manifest.created_at`` alone has 1-second resolution, and a cached
    re-plan can finish within a second, so each SongFilm plan also gets a random token."""
    try:
        atomic_write(project.root / _PLAN_TOKEN_FILE, uuid.uuid4().hex)
    except (MVDError, OSError) as exc:
        logger.debug("Could not record plan token: %s", exc)


def _plan_id(project: Project, manifest: Manifest) -> str:
    """Identity of the current plan: the manifest's creation time plus SongFilm's plan token.

    ``created_at`` also changes when a plan is made outside SongFilm (e.g. the ``mvd`` CLI),
    which leaves the token untouched; projects planned before tokens existed use ``-``.
    """
    token_file = project.root / _PLAN_TOKEN_FILE
    token = "-"
    if token_file.is_file() and not token_file.is_symlink():
        with suppress(OSError, UnicodeDecodeError):
            token = token_file.read_text(encoding="utf-8").strip() or "-"
    return f"{manifest.created_at}|{token}"


@serialized
def update_prompts(
    project_id: str,
    req: UpdatePromptsRequest,
) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before editing prompts or the Visual Bible.",
        )

    profile_overrides = [
        {
            "shot_id": item.id,
            **(
                {"image_profile_override": item.image_profile_override}
                if item.image_profile_override is not None
                else {}
            ),
            **(
                {"video_profile_override": item.video_profile_override}
                if item.video_profile_override is not None
                else {}
            ),
        }
        for item in req.shots
        if item.image_profile_override is not None or item.video_profile_override is not None
    ]
    if profile_overrides:
        get_extensions().execution_hook.check_policy(
            "update_shot_profiles",
            {"project_id": project_id, "profile_overrides": profile_overrides},
            current_request_context(),
        )

    bible_dirty = False
    assembly_dirty = False
    changed_set_names: set[str] = set()
    changed_prop_ids: set[str] = set()
    still_dirty_shots: set[str] = set()
    video_dirty_shots: set[str] = set()
    synced_exclusions: list[str] | None = None
    reset_affected_approvals = bool(
        req.reset_affected_approvals
        or (req.visual_bible is not None and req.visual_bible.reset_affected_approvals)
    )
    use_fast_shot_patch = (
        req.visual_bible is None
        and not req.chapters
        and req.base_plan_id is None
        and callable(getattr(getattr(project, "state", None), "patch_shots", None))
    )

    all_shot_ids: list[str] = []
    has_any_stills = False
    stills_only = False
    pending_user_edits: list[tuple[str, str, str, str, str]] = []

    def _apply_updates(manifest: Manifest) -> None:
        nonlocal bible_dirty, assembly_dirty, synced_exclusions
        nonlocal all_shot_ids, has_any_stills, stills_only
        # Checked under the manifest edit lock: a save queued behind a re-plan must not write
        # the pre-re-plan draft (bible, wardrobe, matching shot ids) over the fresh plan.
        if req.base_plan_id is not None and req.base_plan_id != _plan_id(project, manifest):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "This blueprint was re-planned after you started editing, so your edits "
                    "were not saved over the new plan. Reload the blueprint and reapply them."
                ),
            )
        removed_roster_ids: set[str] = set()
        if req.visual_bible is not None:
            vb = req.visual_bible
            old_exclusions = list(manifest.visual_bible.exclusions)
            old_rules = list(manifest.visual_bible.rules)
            old_negative = manifest.visual_bible.negative_prompt
            if vb.interpretation is not None:
                existing_interp = manifest.visual_bible.interpretation
                existing_beats: dict[str, list[SectionBeat]] = {}
                for eb in existing_interp.section_beats if existing_interp is not None else ():
                    existing_beats.setdefault(eb.section.casefold(), []).append(eb)
                next_beats: list[SectionBeat] = []
                for b in vb.interpretation.section_beats:
                    bucket = existing_beats.get(b.section.casefold())
                    prev_beat = bucket.pop(0) if bucket else None
                    if prev_beat is not None:
                        next_beats.append(
                            prev_beat.model_copy(
                                update={
                                    "section": b.section,
                                    "emotion": b.emotion,
                                    "visual_beat": b.visual_beat,
                                    "camera_energy": b.camera_energy,
                                }
                            )
                        )
                    else:
                        next_beats.append(
                            SectionBeat(
                                section=b.section,
                                emotion=b.emotion,
                                visual_beat=b.visual_beat,
                                camera_energy=b.camera_energy,
                            )
                        )
                if existing_interp is not None:
                    next_interp = existing_interp.model_copy(
                        update={
                            "meaning": vb.interpretation.meaning,
                            "tone": vb.interpretation.tone,
                            "music_feel": vb.interpretation.music_feel,
                            "visual_motifs": list(vb.interpretation.visual_motifs),
                            "section_beats": next_beats,
                        }
                    )
                else:
                    next_interp = SongInterpretation(
                        meaning=vb.interpretation.meaning,
                        tone=vb.interpretation.tone,
                        music_feel=vb.interpretation.music_feel,
                        visual_motifs=list(vb.interpretation.visual_motifs),
                        section_beats=next_beats,
                    )
                if next_interp != manifest.visual_bible.interpretation:
                    manifest.visual_bible.interpretation = next_interp
                    bible_dirty = True
            if vb.concept is not None and vb.concept != manifest.visual_bible.concept:
                manifest.visual_bible.concept = vb.concept
                bible_dirty = True
            if vb.style is not None and vb.style != manifest.visual_bible.style:
                manifest.visual_bible.style = vb.style
                bible_dirty = True
            if vb.palette is not None and vb.palette != manifest.visual_bible.palette:
                manifest.visual_bible.palette = vb.palette
                bible_dirty = True
            if vb.lighting is not None and vb.lighting != manifest.visual_bible.lighting:
                manifest.visual_bible.lighting = vb.lighting
                bible_dirty = True
            if (
                vb.negative_prompt is not None
                and vb.negative_prompt != manifest.visual_bible.negative_prompt
            ):
                manifest.visual_bible.negative_prompt = vb.negative_prompt
                bible_dirty = True
            if (
                vb.characters is not None
                and project.config.mode is not ProjectMode.MIX
                and project.config.planning.video_style is not VideoStyle.VISUAL
            ):
                roster_changed, removed_roster_ids = _apply_character_roster_update(
                    manifest, vb.characters
                )
                if roster_changed:
                    bible_dirty = True
            else:
                primary_char_changed = False
                if vb.character_name is not None and vb.character_name != manifest.character.name:
                    manifest.character.name = vb.character_name
                    primary_char_changed = True
                if (
                    vb.character_appearance is not None
                    and vb.character_appearance != manifest.character.appearance
                ):
                    manifest.character.appearance = vb.character_appearance
                    primary_char_changed = True
                if (
                    vb.character_invariants is not None
                    and vb.character_invariants != manifest.character.invariants
                ):
                    manifest.character.invariants = vb.character_invariants
                    primary_char_changed = True
                if vb.wardrobe is not None and vb.wardrobe != manifest.character.wardrobe:
                    manifest.character.wardrobe = vb.wardrobe
                    primary_char_changed = True
                if primary_char_changed:
                    bible_dirty = True
                    primary_id = manifest.primary_character_id()
                    if primary_id and primary_id in manifest.characters:
                        manifest.characters[primary_id] = manifest.character.model_copy(deep=True)

            def _validate_bible_asset_rel(
                rel: str | None,
                *,
                allowed_dir: Path,
                allowed_existing: set[str],
                field_label: str,
            ) -> str | None:
                if rel is None:
                    return None
                cleaned = rel.strip()
                if not cleaned:
                    return None
                if cleaned in allowed_existing:
                    return cleaned
                if "\x00" in cleaned or "\\" in cleaned or cleaned.startswith("/"):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid {field_label} path.",
                    )
                parts = [p for p in cleaned.split("/") if p]
                if not parts or any(p.startswith(".") or p in (".", "..") for p in parts):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid {field_label} path.",
                    )
                try:
                    candidate = project.path(cleaned)
                    resolved_dir = allowed_dir.resolve()
                    resolved_candidate = candidate.resolve()
                    if (
                        candidate.is_symlink()
                        or candidate.is_dir()
                        or resolved_candidate == resolved_dir
                        or not resolved_candidate.is_relative_to(resolved_dir)
                    ):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Invalid {field_label} path.",
                        )
                except HTTPException:
                    raise
                except (MVDError, OSError, ValueError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid {field_label} path.",
                    ) from exc
                return cleaned

            if vb.settings is not None:
                existing_set_paths: set[str] = set()
                for s in manifest.visual_bible.settings:
                    for val in (s.plate, s.sheet, *(s.panels or {}).values()):
                        if isinstance(val, str) and val.strip():
                            existing_set_paths.add(val.strip())
                sanitized_settings = []
                for s in vb.settings:
                    clean_plate = _validate_bible_asset_rel(
                        s.plate,
                        allowed_dir=project.plates_dir,
                        allowed_existing=existing_set_paths,
                        field_label="set plate",
                    )
                    clean_sheet = _validate_bible_asset_rel(
                        s.sheet,
                        allowed_dir=project.plates_dir,
                        allowed_existing=existing_set_paths,
                        field_label="set sheet",
                    )
                    clean_panels = {
                        k: v_clean
                        for k, v in (s.panels or {}).items()
                        if (
                            v_clean := _validate_bible_asset_rel(
                                v,
                                allowed_dir=project.plates_dir,
                                allowed_existing=existing_set_paths,
                                field_label="set panel",
                            )
                        )
                        is not None
                    }
                    sanitized_settings.append(
                        s.model_copy(
                            update={
                                "plate": clean_plate,
                                "sheet": clean_sheet,
                                "panels": clean_panels,
                            }
                        )
                    )
                if sanitized_settings != manifest.visual_bible.settings:
                    old_sets_by_key = {
                        _norm_bible_key(s.name): s for s in manifest.visual_bible.settings
                    }
                    new_sets_by_key = {_norm_bible_key(s.name): s for s in sanitized_settings}
                    for key in set(old_sets_by_key) | set(new_sets_by_key):
                        if old_sets_by_key.get(key) != new_sets_by_key.get(key):
                            changed_set_names.add(key)
                    manifest.visual_bible.settings = sanitized_settings
            if vb.props is not None:
                existing_prop_paths = {
                    p.plate.strip()
                    for p in manifest.visual_bible.props
                    if isinstance(p.plate, str) and p.plate.strip()
                }
                sanitized_props = [
                    p.model_copy(
                        update={
                            "plate": _validate_bible_asset_rel(
                                p.plate,
                                allowed_dir=project.props_dir,
                                allowed_existing=existing_prop_paths,
                                field_label="prop plate",
                            )
                        }
                    )
                    for p in vb.props
                ]
                if sanitized_props != manifest.visual_bible.props:
                    old_props_by_key = {
                        _norm_bible_key(p.id): p for p in manifest.visual_bible.props
                    }
                    new_props_by_key = {_norm_bible_key(p.id): p for p in sanitized_props}
                    for key in set(old_props_by_key) | set(new_props_by_key):
                        old_p = old_props_by_key.get(key)
                        new_p = new_props_by_key.get(key)
                        if old_p != new_p:
                            changed_prop_ids.add(key)
                            for candidate_p in (old_p, new_p):
                                if candidate_p is not None and candidate_p.name.strip():
                                    changed_prop_ids.add(_norm_bible_key(candidate_p.name))
                    manifest.visual_bible.props = sanitized_props
            if vb.world_facts is not None:
                converted_facts = [
                    WorldFact(
                        entity=f.entity,
                        attribute=f.attribute,
                        value=f.value,
                        start_shot=f.start_shot,
                        irreversible=f.irreversible,
                    )
                    for f in vb.world_facts
                ]
                if converted_facts != manifest.visual_bible.world_facts:
                    manifest.visual_bible.world_facts = converted_facts
                    bible_dirty = True
            if vb.rules is not None and vb.rules != manifest.visual_bible.rules:
                manifest.visual_bible.rules = vb.rules
                if (vb.model_fields_set - {"reset_affected_approvals"}) != {"rules"}:
                    bible_dirty = True
            if vb.exclusions is not None:
                new_exclusions = normalize_exclusions(vb.exclusions)
                new_cf = {item.casefold() for item in new_exclusions}
                removed = [item for item in old_exclusions if item.casefold() not in new_cf]
                if removed:
                    removed_rules_cf = {
                        mvd_prompts.exclusion_to_rule(item).casefold() for item in removed
                    }
                    manifest.visual_bible.rules = [
                        r
                        for r in manifest.visual_bible.rules
                        if r.strip().casefold() not in removed_rules_cf
                    ]
                    removed_cores_cf: set[str] = set()
                    for excl_item in removed:
                        core = mvd_prompts.exclusion_core(excl_item).strip()
                        if core:
                            removed_cores_cf.add(core.casefold())
                            for part in core.split(","):
                                sub = part.strip()
                                if sub:
                                    removed_cores_cf.add(sub.casefold())
                    kept_tokens = [
                        part.strip()
                        for part in manifest.visual_bible.negative_prompt.split(",")
                        if part.strip() and part.strip().casefold() not in removed_cores_cf
                    ]
                    manifest.visual_bible.negative_prompt = ", ".join(kept_tokens)
                manifest.visual_bible.exclusions = new_exclusions
                mvd_prompts.sync_bible_exclusions(manifest.visual_bible)
                if (
                    manifest.visual_bible.exclusions != old_exclusions
                    or manifest.visual_bible.rules != old_rules
                    or manifest.visual_bible.negative_prompt != old_negative
                ):
                    bible_dirty = True
                synced_exclusions = list(manifest.visual_bible.exclusions)

        shot_map: dict[str, Shot] = {s.id: s for s in manifest.shots}
        explicit_motion_shot_ids = {s.id for s in req.shots if s.motion_prompt is not None}

        for ch_item in req.chapters:
            try:
                chapter = manifest.chapter(ch_item.id)
            except KeyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Chapter '{ch_item.id}' not found in manifest.",
                ) from exc
            scene = manifest.visual_bible.find_set(chapter.id)

            if (
                ch_item.title is not None
                and ch_item.title.strip()
                and ch_item.title != chapter.title
            ):
                chapter.title = ch_item.title.strip()
                assembly_dirty = True
                if scene is not None:
                    scene.sections = [chapter.title]
                for sid in chapter.shot_ids:
                    if sid in shot_map:
                        shot_map[sid].section = chapter.title
            if ch_item.artist is not None:
                cleaned_artist = ch_item.artist.strip() or None
                if cleaned_artist != chapter.artist:
                    chapter.artist = cleaned_artist
                    assembly_dirty = True
            if ch_item.environment is not None and ch_item.environment != chapter.environment:
                chapter.environment = ch_item.environment
                if scene is not None:
                    scene.description = ch_item.environment
                for sid in chapter.shot_ids:
                    still_dirty_shots.add(sid)
                    video_dirty_shots.add(sid)
            if ch_item.palette is not None and ch_item.palette != chapter.palette:
                chapter.palette = ch_item.palette
                for sid in chapter.shot_ids:
                    still_dirty_shots.add(sid)
                    video_dirty_shots.add(sid)
            if ch_item.lighting is not None and ch_item.lighting != chapter.lighting:
                chapter.lighting = ch_item.lighting
                for sid in chapter.shot_ids:
                    still_dirty_shots.add(sid)
                    video_dirty_shots.add(sid)
            if ch_item.motion_style is not None and ch_item.motion_style != chapter.motion_style:
                old_motion = chapter.motion_style
                chapter.motion_style = ch_item.motion_style
                if scene is not None:
                    scene.movement = ch_item.motion_style
                for sid in chapter.shot_ids:
                    video_dirty_shots.add(sid)
                    if sid in shot_map and sid not in explicit_motion_shot_ids:
                        sh = shot_map[sid]
                        if not sh.motion_prompt or sh.motion_prompt == old_motion:
                            sh.video.prompt_override = None
                            sh.video.retry_override = None
                            update_shot_spec(sh, motion_action=ch_item.motion_style)

        for item in req.shots:
            if item.id not in shot_map:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Shot '{item.id}' not found in manifest.",
                )
            target = shot_map[item.id]
            before_axes = _snapshot_shot_typed_axes(target)
            from mvdirector.planning.resolver import (
                effective_retry_override,
                effective_shot_motion_action,
                effective_shot_still_scene,
            )

            eff_still_scene = effective_shot_still_scene(target)
            eff_motion_action = effective_shot_motion_action(target)
            eff_still_ov = effective_retry_override(target, kind=AssetKind.STILL)
            eff_framing = (
                eff_still_ov.framing
                if (eff_still_ov is not None and eff_still_ov.framing is not None)
                else (
                    target.spec.framing
                    if target.spec is not None and target.spec.framing is not None
                    else target.framing
                )
            )
            if item.type is not None:
                validate_shot_type_for_style(
                    item.type,
                    project.config.planning.video_style,
                    mode=project.config.mode,
                )
            toggled_to_singer = False
            if item.type is not None and item.type != target.type:
                old_type = target.type
                old_shows_singer = old_type.shows_singer
                target.type = item.type
                if item.type is ShotType.BROLL:
                    target.wardrobe = None
                    target.lock_mouth = False
                    target.singers = []
                    target.characters = []
                    target.character = None
                    target.character_wardrobes = {}
                elif item.type is ShotType.PERFORMANCE:
                    if item.lock_mouth is None:
                        target.lock_mouth = bool((target.lyrics or "").strip())
                    target.singers = []
                    toggled_to_singer = True
                elif item.type is ShotType.LIPSYNC:
                    if item.lock_mouth is None:
                        target.lock_mouth = False
                    toggled_to_singer = True
                if target.spec is not None and target.spec.mouth_state is not None:
                    target.spec = target.spec.model_copy(update={"mouth_state": None})
                _prune_retry_override(target.video, clear_camera_move=True)
                _apply_explicit_shot_type_locks_and_supersede(
                    project, target, old_type=old_type, new_type=item.type
                )
                video_dirty_shots.add(target.id)
                if old_shows_singer != item.type.shows_singer:
                    _prune_retry_override(
                        target.still, clear_framing=True, clear_face_visibility=True
                    )
                    still_dirty_shots.add(target.id)
            if item.framing is not None and (
                item.framing != target.framing or item.framing != eff_framing
            ):
                _prune_retry_override(target.still, clear_framing=True)
                update_shot_spec(target, framing=item.framing)
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if item.setting is not None and item.setting != target.setting:
                target.setting = item.setting
                _prune_retry_override(target.still, clear_plate=True)
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if (
                target.type is not ShotType.BROLL
                and item.wardrobe is not None
                and item.wardrobe != target.wardrobe
            ):
                target.wardrobe = item.wardrobe
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            chars_explicitly_changed = False
            if item.characters is not None and (
                target.type is not ShotType.BROLL or not item.characters
            ):
                next_chars = [cid for cid in item.characters if cid not in removed_roster_ids]
                if not next_chars and target.type.shows_singer and removed_roster_ids:
                    primary_id = manifest.primary_character_id()
                    if primary_id:
                        next_chars = [primary_id]
                if next_chars != target.characters:
                    chars_explicitly_changed = True
                    target.characters = next_chars
                    if target.characters and target.character not in target.characters:
                        target.character = target.characters[0]
                    elif not target.characters and target.character is not None:
                        target.character = None
                    allowed_chars = set(target.characters)
                    had_singers = bool(target.singers)
                    if target.singers:
                        target.singers = [cid for cid in target.singers if cid in allowed_chars]
                    if had_singers and not target.singers and target.character:
                        target.singers = [target.character]
                    elif (
                        target.type is ShotType.LIPSYNC and target.characters and not target.singers
                    ):
                        target.singers = list(target.characters)
                    if target.character_wardrobes:
                        target.character_wardrobes = {
                            cid: w
                            for cid, w in target.character_wardrobes.items()
                            if cid in allowed_chars
                        }
                    still_dirty_shots.add(target.id)
                    video_dirty_shots.add(target.id)
            if item.props is not None and item.props != target.props:
                target.props = list(item.props)
                _prune_retry_override(target.still, clear_unbind_props=True)
                _prune_retry_override(target.video, clear_unbind_props=True)
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            # The Prompts editor round-trips the *effective* scene/motion text (prompt_override or
            # the driving-video relight prompt when present), so echoing it back unchanged must
            # not count as an edit; comparing strictly against the effective value also lets a
            # user revert back to the original base prompt to clear an active override.
            if item.still_prompt is not None and item.still_prompt.strip() != eff_still_scene:
                target.still.prompt_override = None
                target.still.retry_override = None
                prev_type_for_mentions = target.type
                cleaned_still_text, _ = _resolve_character_mentions_for_shot(
                    manifest,
                    target,
                    item.still_prompt,
                    explicit_characters=item.characters if chars_explicitly_changed else None,
                    video_style=project.config.planning.video_style,
                    mode=project.config.mode,
                    explicit_type=item.type,
                )
                if target.type != prev_type_for_mentions:
                    _prune_retry_override(target.video, clear_camera_move=True)
                    _prune_retry_override(
                        target.still, clear_framing=True, clear_face_visibility=True
                    )
                    _supersede_video_on_engine_switch(
                        project, target, old_type=prev_type_for_mentions, new_type=target.type
                    )
                update_shot_spec(target, still_scene=cleaned_still_text)
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if item.motion_prompt is not None and item.motion_prompt.strip() != eff_motion_action:
                _apply_user_motion_edit(target, item.motion_prompt)
                video_dirty_shots.add(target.id)
            if item.camera_angle is not None and item.camera_angle != target.camera_angle:
                target.camera_angle = item.camera_angle
                from mvdirector.planning.resolver import parse_camera_angle_preset

                parsed_cam_ang = parse_camera_angle_preset(item.camera_angle)
                if parsed_cam_ang is not None:
                    update_shot_spec(target, camera_angle=parsed_cam_ang)
                still_dirty_shots.add(target.id)
            if item.spec is not None or item.camera_move is not None:
                from mvdirector.planning.resolver import (
                    parse_camera_angle_preset,
                    parse_camera_move,
                )

                spec_updates: dict[str, Any] = {}
                relit_motion_updated = False
                if item.camera_move is not None:
                    parsed_mv = parse_camera_move(item.camera_move)
                    if parsed_mv is not None:
                        spec_updates["camera_move"] = parsed_mv
                        _prune_retry_override(target.video, clear_camera_move=True)
                if item.spec is not None:
                    if item.spec.framing is not None:
                        spec_updates["framing"] = item.spec.framing
                        _prune_retry_override(target.still, clear_framing=True)
                    if item.spec.camera_angle is not None:
                        parsed_ang = parse_camera_angle_preset(item.spec.camera_angle)
                        if parsed_ang is not None:
                            spec_updates["camera_angle"] = parsed_ang
                        target.camera_angle = item.spec.camera_angle
                    if item.spec.camera_move is not None:
                        parsed_mv2 = parse_camera_move(item.spec.camera_move)
                        if parsed_mv2 is not None:
                            spec_updates["camera_move"] = parsed_mv2
                            _prune_retry_override(target.video, clear_camera_move=True)
                    if item.spec.face_visibility is not None:
                        spec_updates["face_visibility"] = item.spec.face_visibility
                        _prune_retry_override(target.still, clear_face_visibility=True)
                    if item.spec.mouth_state is not None:
                        spec_updates["mouth_state"] = item.spec.mouth_state
                    if item.spec.lighting_override is not None:
                        spec_updates["lighting_override"] = item.spec.lighting_override
                    if item.spec.identity_anchor_mode is not None:
                        spec_updates["identity_anchor_mode"] = item.spec.identity_anchor_mode
                    if item.spec.still_scene is not None:
                        prev_spec_type = target.type
                        cleaned_spec_scene, _ = _resolve_character_mentions_for_shot(
                            manifest,
                            target,
                            item.spec.still_scene,
                            explicit_characters=(
                                item.characters if chars_explicitly_changed else None
                            ),
                            video_style=project.config.planning.video_style,
                            mode=project.config.mode,
                            explicit_type=item.type,
                        )
                        if target.type != prev_spec_type:
                            _prune_retry_override(target.video, clear_camera_move=True)
                            _prune_retry_override(
                                target.still, clear_framing=True, clear_face_visibility=True
                            )
                            _supersede_video_on_engine_switch(
                                project, target, old_type=prev_spec_type, new_type=target.type
                            )
                        spec_updates["still_scene"] = cleaned_spec_scene
                        target.still.prompt_override = None
                        target.still.retry_override = None
                    if item.spec.motion_action is not None:
                        if target.driving_video and (target.driving_video_prompt or "").strip():
                            _apply_user_motion_edit(target, item.spec.motion_action)
                            relit_motion_updated = True
                        else:
                            spec_updates["motion_action"] = item.spec.motion_action
                            target.video.prompt_override = None
                            target.video.retry_override = None
                    if item.spec.diegetic_text is not None:
                        spec_updates["diegetic_text"] = item.spec.diegetic_text
                    if item.spec.atmosphere_cue is not None:
                        spec_updates["atmosphere_cue"] = item.spec.atmosphere_cue
                    if item.spec.negative_additions is not None:
                        spec_updates["negative_additions"] = list(item.spec.negative_additions)
                if spec_updates or relit_motion_updated:
                    if spec_updates:
                        update_shot_spec(target, **spec_updates)
                    if set(spec_updates) - {"motion_action", "camera_move"}:
                        still_dirty_shots.add(target.id)
                    video_dirty_shots.add(target.id)
            if toggled_to_singer and target.type.shows_singer:
                prev_cast = (list(target.characters), target.character)
                _autobind_characters_on_singer_type_toggle(manifest, target)
                explicit_fv = bool(item.spec is not None and item.spec.face_visibility is not None)
                singability_changed = _normalize_lipsync_singability_on_toggle(
                    target,
                    project.config,
                    explicit_framing=item.framing is not None,
                    explicit_face_visibility=explicit_fv,
                )
                if (list(target.characters), target.character) != prev_cast or singability_changed:
                    still_dirty_shots.add(target.id)
                    video_dirty_shots.add(target.id)
            if item.raw_override is not None:
                from mvdirector.models import RawPromptOverride

                if (
                    not item.raw_override.still
                    and not item.raw_override.motion
                    and not item.raw_override.bypass_structured_render
                ):
                    target.raw_override = None
                else:
                    target.raw_override = RawPromptOverride(
                        still=item.raw_override.still,
                        motion=item.raw_override.motion,
                        bypass_structured_render=item.raw_override.bypass_structured_render,
                    )
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if item.allow_cuts is not None and item.allow_cuts != target.allow_cuts:
                target.allow_cuts = item.allow_cuts
                video_dirty_shots.add(target.id)
            if item.continuity is not None and item.continuity != target.continuity:
                if (
                    item.continuity is not ContinuityMode.CUT
                    and manifest.shots
                    and target.id == manifest.shots[0].id
                ):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Shot '{target.id}' is the first shot and cannot use "
                            f"'{item.continuity.value}' continuity."
                        ),
                    )
                target.continuity = item.continuity
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            eff_plate_override = bool(
                eff_still_ov is not None
                and (eff_still_ov.drop_plate or eff_still_ov.plate_angle is not None)
            )
            if "plate_angle" in item.model_fields_set and (
                item.plate_angle != target.plate_angle or eff_plate_override
            ):
                target.plate_angle = item.plate_angle
                _prune_retry_override(target.still, clear_plate=True)
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if (
                "camera_path_zoom" in item.model_fields_set
                and item.camera_path_zoom != target.camera_path_zoom
            ):
                target.camera_path_zoom = item.camera_path_zoom
                video_dirty_shots.add(target.id)
            if item.sfx_gain_db is not None and item.sfx_gain_db != target.sfx_gain_db:
                target.sfx_gain_db = item.sfx_gain_db
                assembly_dirty = True
            if item.sfx_duck_db is not None and item.sfx_duck_db != target.sfx_duck_db:
                target.sfx_duck_db = item.sfx_duck_db
                assembly_dirty = True
            if item.lock_mouth is not None:
                if "lock_mouth" not in type(target).model_fields:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="lock_mouth needs a newer mvdirector than the one installed.",
                    )
                if item.lock_mouth != target.lock_mouth:
                    target.lock_mouth = item.lock_mouth
                    video_dirty_shots.add(target.id)
            if "image_role" in item.model_fields_set and item.image_role != target.image_role:
                target.image_role = item.image_role
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if "video_role" in item.model_fields_set and item.video_role != target.video_role:
                target.video_role = item.video_role
                video_dirty_shots.add(target.id)
            if "palette_mode" in item.model_fields_set and item.palette_mode != target.palette_mode:
                target.palette_mode = item.palette_mode
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if (
                item.anchor_asset_ids is not None
                and item.anchor_asset_ids != target.anchor_asset_ids
            ):
                target.anchor_asset_ids = list(item.anchor_asset_ids)
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if (
                item.requires_audio_input is not None
                and item.requires_audio_input != target.requires_audio_input
            ):
                target.requires_audio_input = item.requires_audio_input
                video_dirty_shots.add(target.id)
            if (
                item.requires_multi_image_ref is not None
                and item.requires_multi_image_ref != target.requires_multi_image_ref
            ):
                target.requires_multi_image_ref = item.requires_multi_image_ref
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if (
                item.requires_first_last_frame is not None
                and item.requires_first_last_frame != target.requires_first_last_frame
            ):
                target.requires_first_last_frame = item.requires_first_last_frame
                video_dirty_shots.add(target.id)
            if (
                item.requires_layout_sketch is not None
                and item.requires_layout_sketch != target.requires_layout_sketch
            ):
                target.requires_layout_sketch = item.requires_layout_sketch
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if (
                "image_profile_override" in item.model_fields_set
                and item.image_profile_override != target.image_profile_override
            ):
                target.image_profile_override = item.image_profile_override
                still_dirty_shots.add(target.id)
                video_dirty_shots.add(target.id)
            if (
                "video_profile_override" in item.model_fields_set
                and item.video_profile_override != target.video_profile_override
            ):
                target.video_profile_override = item.video_profile_override
                video_dirty_shots.add(target.id)
            if (
                "post_recolor_hex" in item.model_fields_set
                and item.post_recolor_hex != target.post_recolor_hex
            ):
                target.post_recolor_hex = item.post_recolor_hex
                assembly_dirty = True
            after_axes = _snapshot_shot_typed_axes(target)
            for axis, before_val in before_axes.items():
                after_val = after_axes[axis]
                if before_val != after_val:
                    pending_user_edits.append(
                        (target.id, target.type.value, axis, before_val, after_val)
                    )

        if (changed_set_names or changed_prop_ids) and reset_affected_approvals and not bible_dirty:
            affected_scoped = affected_shot_ids_for_set_or_prop(
                manifest,
                changed_set_names=sorted(changed_set_names),
                changed_prop_ids=sorted(changed_prop_ids),
            )
            still_dirty_shots.update(affected_scoped)
            video_dirty_shots.update(affected_scoped)

        if bible_dirty:
            for sh in manifest.shots:
                _clear_asset_approval_metadata(sh.still)
                _clear_asset_approval_metadata(sh.video)
        else:
            for sid in still_dirty_shots:
                if sid in shot_map:
                    _clear_asset_approval_metadata(shot_map[sid].still)
                    _clear_asset_approval_metadata(shot_map[sid].video)
            for sid in video_dirty_shots:
                if sid in shot_map:
                    _clear_asset_approval_metadata(shot_map[sid].video)

        all_shot_ids = [s.id for s in manifest.shots]
        has_any_stills = any(s.still.attempts for s in manifest.shots)
        stills_only = uses_stills_only(manifest, project.config)

    if use_fast_shot_patch:
        from mvdirector.project import compute_shot_field_diff

        manifest = project.load_manifest()
        requested_ids = {item.id for item in req.shots}
        before_dumps = {
            s.id: s.model_dump(mode="json") for s in manifest.shots if s.id in requested_ids
        }
        _apply_updates(manifest)
        patches: dict[str, dict[str, Any]] = {}
        for sid, before_dump in before_dumps.items():
            diff = compute_shot_field_diff(before_dump, manifest.shot(sid).model_dump(mode="json"))
            if diff:
                patches[sid] = diff
        if patches:
            _apply_fast_shot_patch(project, patches)
    else:
        with _edit_manifest_metadata(project) as manifest:
            _apply_updates(manifest)

    still_approvals = dict(meta["still_approvals"])
    video_approvals = dict(meta["video_approvals"])
    prompts_approved: bool = meta["prompts_approved"]
    video_prompts_approved: bool = meta["video_prompts_approved"]
    next_stage: str = meta["stage"]

    if bible_dirty:
        for sid in all_shot_ids:
            still_approvals[sid] = "pending"
            video_approvals[sid] = "pending"
        video_prompts_approved = False
        if not has_any_stills:
            prompts_approved = False
            next_stage = "prompts_review"
        elif next_stage in ("video_prompts_review", "videos_review", "assembled"):
            next_stage = "stills_review"
    else:
        for sid in still_dirty_shots:
            still_approvals[sid] = "pending"
            video_approvals[sid] = "pending"
        if still_dirty_shots:
            for sid in video_dirty_shots:
                video_approvals[sid] = "pending"
            video_prompts_approved = False
            if not has_any_stills:
                prompts_approved = False
                next_stage = "prompts_review"
            elif next_stage in ("video_prompts_review", "videos_review", "assembled"):
                next_stage = "stills_review"
        elif video_dirty_shots:
            if stills_only:
                if next_stage == "assembled":
                    next_stage = "videos_review"
            else:
                for sid in video_dirty_shots:
                    video_approvals[sid] = "pending"
                video_prompts_approved = False
                if next_stage in ("videos_review", "assembled"):
                    next_stage = "video_prompts_review"
        elif assembly_dirty and next_stage == "assembled":
            next_stage = "videos_review"

    if synced_exclusions is not None and synced_exclusions != normalize_exclusions(
        project.config.inputs.exclusions
    ):
        project.config.inputs.exclusions = synced_exclusions
        _write_project_config(project.root, project.config)
        _sync_style_document(
            project,
            demo_mode=meta["demo_mode"],
            music_style=meta["music_style"],
            director_guidance=meta["director_guidance"],
            exclusions=synced_exclusions,
            use_llm=False,
            project_id=project_id,
        )
        push_paths_fn = getattr(project.storage, "push_paths", None)
        if callable(push_paths_fn):
            if (
                push_paths_fn([CONFIG_FILENAME, Path(project.config.inputs.style).as_posix()])
                is False
            ):
                project.storage.push()
        else:
            project.storage.push()

    _save_project_meta(
        project_id,
        stage=next_stage,
        prompts_approved=prompts_approved,
        video_prompts_approved=video_prompts_approved,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
        exclusions=synced_exclusions,
    )
    if pending_user_edits:
        _emit_user_edit_prompt_events(project_id, pending_user_edits)
    return build_project_detail(project_id)


_USER_EDIT_AXIS_MODALITY: dict[str, Literal["still", "motion", "both"]] = {
    "framing": "still",
    "camera_angle": "still",
    "camera_move": "motion",
    "mouth_state": "motion",
    "face_visibility": "still",
    "lighting_override": "still",
    "identity_anchor_mode": "still",
    "raw_override_enabled": "both",
}


def _enum_str(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def _snapshot_shot_typed_axes(shot: Any) -> dict[str, str]:
    """Capture only bounded typed-axis enum values for diff telemetry (never prose)."""
    spec = getattr(shot, "spec", None)
    raw_override = getattr(shot, "raw_override", None)
    raw_enabled = bool(
        raw_override is not None
        and (
            bool((getattr(raw_override, "still", None) or "").strip())
            or bool((getattr(raw_override, "motion", None) or "").strip())
        )
    )
    framing = getattr(spec, "framing", None) if spec is not None else None
    if framing is None:
        framing = getattr(shot, "framing", None)
    camera_angle = getattr(spec, "camera_angle", None) if spec is not None else None
    return {
        "framing": _enum_str(framing),
        "camera_angle": _enum_str(camera_angle),
        "camera_move": _enum_str(getattr(spec, "camera_move", None) if spec is not None else None),
        "mouth_state": _enum_str(getattr(spec, "mouth_state", None) if spec is not None else None),
        "face_visibility": _enum_str(
            getattr(spec, "face_visibility", None) if spec is not None else None
        ),
        "lighting_override": _enum_str(
            getattr(spec, "lighting_override", None) if spec is not None else None
        ),
        "identity_anchor_mode": _enum_str(
            getattr(spec, "identity_anchor_mode", None) if spec is not None else None
        ),
        "raw_override_enabled": "true" if raw_enabled else "false",
    }


def _emit_prompt_events(project_id: str, specs: Sequence[Mapping[str, Any]]) -> None:
    """Emit fail-open prompt-quality telemetry through the host ``prompt_event_sink_factory``.

    Each spec holds ``PromptQualityEvent`` keyword arguments; identifier and value fields are
    coerced to bounded tokens so no prose can leak. Invalid specs are skipped and sink or
    factory failures never disrupt the calling workflow.
    """
    factory = get_extensions().prompt_event_sink_factory
    if factory is None or not specs:
        return
    try:
        from mvdirector.planning.telemetry import (
            PromptQualityEvent,
            emit_prompt_event,
            sanitize_enum_token,
        )

        sink = factory(project_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Prompt event sink unavailable (%s); skipping telemetry.", exc)
        return
    if sink is None:
        return
    token_fields = ("shot_type", "before_value", "after_value")
    for spec in specs:
        kwargs = dict(spec)
        kwargs["shot_id"] = sanitize_enum_token(kwargs.get("shot_id")) or "shot"
        for name in token_fields:
            if name in kwargs:
                kwargs[name] = sanitize_enum_token(kwargs[name])
        try:
            ev = PromptQualityEvent(**kwargs)
        except (TypeError, ValueError):
            continue
        emit_prompt_event(sink, ev)


def _emit_user_edit_prompt_events(
    project_id: str,
    edits: list[tuple[str, str, str, str, str]],
) -> None:
    """Emit typed-axis ``user_edit`` telemetry events after manifest persistence."""
    _emit_prompt_events(
        project_id,
        [
            {
                "stage": "user_edit",
                "modality": _USER_EDIT_AXIS_MODALITY.get(axis, "both"),
                "shot_id": shot_id,
                "shot_type": shot_type,
                "rule_or_check": f"user_edit:{axis}",
                "severity": "info",
                "action_taken": "user_overridden",
                "before_value": before_val,
                "after_value": after_val,
            }
            for shot_id, shot_type, axis, before_val, after_val in edits
        ],
    )


def _emit_shot_rejection_prompt_events(
    project_id: str,
    manifest: Manifest,
    *,
    target: Literal["still", "video"],
    reasons_by_shot: Mapping[str, str],
) -> None:
    """Emit ``shot_review`` telemetry for reviewer-selected allowlisted rejection reasons."""
    specs: list[dict[str, Any]] = []
    for shot_id, reason in reasons_by_shot.items():
        try:
            shot_type = manifest.shot(shot_id).type.value
        except KeyError:
            continue
        specs.append(
            {
                "stage": "shot_review",
                "modality": "still" if target == "still" else "motion",
                "shot_id": shot_id,
                "shot_type": shot_type,
                "rule_or_check": f"shot_rejected:{reason}",
                "severity": "warning",
                "action_taken": "rejected",
                "after_value": reason,
            }
        )
    _emit_prompt_events(project_id, specs)


def update_bible(project_id: str, req: VisualBibleUpdate) -> ProjectDetail:
    return update_prompts(
        project_id,
        UpdatePromptsRequest(
            visual_bible=req,
            reset_affected_approvals=req.reset_affected_approvals,
        ),
    )


@serialized
def approve_still_prompts(project_id: str) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Generate prompts first before approving them.",
        )
    if not project.load_manifest().shots:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Generate the shot list from your story treatment before approving prompts.",
        )
    next_stage = "stills_review" if meta["stage"] in ("inputs", "prompts_review") else meta["stage"]
    _save_project_meta(
        project_id,
        stage=next_stage,
        prompts_approved=True,
    )
    return build_project_detail(project_id)


def _build_reference_audit_judge(project: Project) -> Any | None:
    """Build a VisionJudge for reference-sheet QC when vision QC is enabled and configured."""
    if not project.config.qc.vision_enabled:
        return None
    llm_cfg = project.config.qc.llm or project.config.llm
    if not getattr(llm_cfg, "enabled", True):
        return None
    try:
        from mvdirector.qc.vision import VisionJudge

        client = mvd_llm_factory.build_llm(
            llm_cfg,
            environ=project.environ() if getattr(project, "_dotenv", None) else None,
        )
        if client is None:
            return None
        return VisionJudge(client)
    except (ConfigError, DependencyMissing, MVDError, OSError, ValueError) as exc:
        logger.debug("Skipping reference-sheet Vision QC (judge unavailable): %s", exc)
        return None


@contextmanager
def _close_reference_audit_judge(judge: Any | None) -> Iterator[Any | None]:
    try:
        yield judge
    finally:
        llm = getattr(judge, "_llm", None) if judge is not None else None
        closer = getattr(llm, "close", None)
        if callable(closer):
            with suppress(Exception):
                closer()


def _reference_verdict_score(verdict: Any) -> float:
    parts = [float(verdict.spec_match), float(verdict.artifact_free)]
    if verdict.character_match is not None:
        parts.append(float(verdict.character_match))
    return sum(parts) / len(parts)


def _require_contained_ref_dir(project: Project, *parts: str, create: bool = True) -> Path:
    """Resolve a directory under ``project.reference_dir``, rejecting symlinks before mkdir."""
    resolved_root = project.root.resolve()
    assets_dir = project.root / "assets"
    if assets_dir.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid character reference directory.",
        )
    ref_dir = project.reference_dir
    if ref_dir.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid character reference directory.",
        )
    if create:
        ref_dir.mkdir(parents=True, exist_ok=True)
    resolved_ref = ref_dir.resolve()
    if not resolved_ref.is_relative_to(resolved_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid character reference directory.",
        )
    cur = ref_dir
    for seg in parts:
        if not seg or seg in (".", "..") or "/" in seg or "\\" in seg or "\x00" in seg:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid reference path segment.",
            )
        cur = cur / seg
        if cur.is_symlink():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid character reference directory.",
            )
        if create:
            cur.mkdir(exist_ok=True)
        if not cur.resolve().is_relative_to(resolved_ref):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid character reference directory.",
            )
    return cur


def _push_storage_paths(project: Project, paths: Sequence[Path]) -> None:
    """Sync written reference files/sidecars to remote storage without full scans when possible."""
    existing = [p for p in paths if p is not None and p.is_file() and not p.is_symlink()]
    if not existing:
        return
    push_file = getattr(project.storage, "push_file", None)
    if callable(push_file):
        for p in existing:
            with suppress(MVDError, OSError):
                push_file(project.rel(p))
    else:
        project.storage.push()


def _write_reference_sheet_qc_sidecar(
    project: Project,
    image_path: Path,
    *,
    passed: bool,
    verdict: Any,
    attempts: int = 1,
) -> Path | None:
    """Persist ``<image_path>.qc.json`` inside ``assets/reference/`` for UI QC badges."""
    try:
        resolved_root = project.root.resolve()
        if project.reference_dir.is_symlink():
            return None
        resolved_ref = project.reference_dir.resolve()
        if not resolved_ref.is_relative_to(resolved_root):
            return None
        resolved_img = image_path.resolve()
        if image_path.is_symlink() or not resolved_img.is_relative_to(resolved_ref):
            return None
        sidecar = resolved_img.with_name(f"{resolved_img.name}.qc.json")
        if sidecar.is_symlink() or not sidecar.resolve().is_relative_to(resolved_ref):
            return None
        payload = {
            "passed": bool(passed),
            "score": round(_reference_verdict_score(verdict), 4),
            "spec_match": round(float(verdict.spec_match), 4),
            "artifact_free": round(float(verdict.artifact_free), 4),
            "character_match": (
                round(float(verdict.character_match), 4)
                if verdict.character_match is not None
                else None
            ),
            "issues": [str(item) for item in (verdict.issues or [])[:_MAX_TURNAROUND_QC_ISSUES]],
            "fix": str(verdict.fix or ""),
            "attempts": int(attempts),
        }
        atomic_write(sidecar, json.dumps(payload, indent=2))
        return sidecar
    except (MVDError, OSError, ValueError) as exc:
        logger.debug("Could not write reference-sheet QC sidecar for %s: %s", image_path, exc)
        return None


def _copy_reference_qc_sidecar(project: Project, src_image: Path, dst_image: Path) -> Path | None:
    """Mirror an audited candidate's ``.qc.json`` sidecar onto the locked reference sheet."""
    try:
        resolved_root = project.root.resolve()
        if project.reference_dir.is_symlink():
            return None
        resolved_ref = project.reference_dir.resolve()
        if not resolved_ref.is_relative_to(resolved_root):
            return None
        if src_image.is_symlink() or dst_image.is_symlink():
            return None
        src_resolved = src_image.resolve()
        dst_resolved = dst_image.resolve()
        if not src_resolved.is_relative_to(resolved_ref) or not dst_resolved.is_relative_to(
            resolved_ref
        ):
            return None
        src_sidecar = src_resolved.with_name(f"{src_resolved.name}.qc.json")
        dst_sidecar = dst_resolved.with_name(f"{dst_resolved.name}.qc.json")
        if dst_sidecar.is_symlink():
            return None
        if not src_sidecar.is_file() or src_sidecar.is_symlink():
            # Locking an unaudited candidate over a previously audited sheet must clear stale QC.
            if src_resolved != dst_resolved and dst_sidecar.is_file():
                dst_sidecar.unlink(missing_ok=True)
                delete_obj = getattr(project.storage, "delete_file", None) or getattr(
                    project.storage, "delete_object", None
                )
                if callable(delete_obj):
                    with suppress(Exception):
                        delete_obj(project.rel(dst_sidecar))
            return None
        if src_sidecar.resolve() != dst_sidecar.resolve():
            atomic_write(dst_sidecar, src_sidecar.read_text(encoding="utf-8"))
        return dst_sidecar
    except (MVDError, OSError):
        return None


def _audit_reference_candidates(
    project: Project,
    manifest: Manifest,
    candidates: Sequence[Path],
    *,
    character_id: str | None = None,
    state_id: str | None = None,
    layout: str | None = None,
    min_score: float = 0.70,
    judge: Any | None = None,
    attempts: int = 1,
    written_sidecars: list[Path] | None = None,
) -> tuple[Path | None, bool | None, Any | None]:
    """Run ``mvdirector.generation.reference.audit_reference_sheet`` on candidates and pick best."""
    if not candidates:
        return None, None, None
    if judge is None:
        return candidates[0], None, None
    eff_layout = layout or project.config.reference.layout
    scored: list[tuple[bool, float, Path, Any]] = []
    for cand in candidates:
        try:
            passed, verdict = mvd_reference.audit_reference_sheet(
                cand,
                manifest,
                judge=judge,
                character_id=character_id,
                state_id=state_id,
                layout=eff_layout,
                min_score=min_score,
            )
        except Exception as exc:  # noqa: BLE001 - never crash reference flow on transient VLM errors
            logger.warning("Reference-sheet Vision QC skipped for %s: %s", cand.name, exc)
            continue
        sidecar = _write_reference_sheet_qc_sidecar(
            project, cand, passed=passed, verdict=verdict, attempts=attempts
        )
        if sidecar is not None and written_sidecars is not None:
            written_sidecars.append(sidecar)
        scored.append((passed, _reference_verdict_score(verdict), cand, verdict))
    if not scored:
        return candidates[0], None, None
    scored.sort(key=lambda item: (1 if item[0] else 0, item[1]), reverse=True)
    best_passed, _, best_path, best_verdict = scored[0]
    return best_path, best_passed, best_verdict


def _audit_and_retry_reference_candidates(
    project: Project,
    manifest: Manifest,
    candidates: Sequence[Path],
    *,
    character_id: str | None = None,
    state_id: str | None = None,
    layout: str | None = None,
    judge: Any | None = None,
    cancel_event: threading.Event | None = None,
    retry_fn: Callable[[], Sequence[Path]] | None = None,
    written_sidecars: list[Path] | None = None,
) -> tuple[Path | None, bool | None, Any | None]:
    """Audit reference sheet candidates and retry once automatically on Vision QC drift.

    Snapshots Attempt 1's best candidate PNG + ``.qc.json`` sidecar before invoking
    ``retry_fn`` so an in-place overwrite of ``*_candidate_01.png`` by a worse or
    errored retry never destroys Attempt 1's winning take.
    """
    best, passed, best_verdict = _audit_reference_candidates(
        project,
        manifest,
        candidates,
        character_id=character_id,
        state_id=state_id,
        layout=layout,
        judge=judge,
        attempts=1,
        written_sidecars=written_sidecars,
    )
    if (
        judge is not None
        and passed is False
        and best is not None
        and retry_fn is not None
        and not (cancel_event is not None and cancel_event.is_set())
    ):
        backup_token = uuid.uuid4().hex[:8]
        backup_img: Path | None = None
        backup_qc: Path | None = None
        orig_qc = best.with_name(f"{best.name}.qc.json")
        try:
            if best.is_file() and not best.is_symlink():
                backup_img = best.with_name(f".tmp_retry_bak_{backup_token}_{best.name}")
                shutil.copyfile(best, backup_img)
            if orig_qc.is_file() and not orig_qc.is_symlink():
                backup_qc = orig_qc.with_name(f".tmp_retry_bak_{backup_token}_{orig_qc.name}")
                shutil.copyfile(orig_qc, backup_qc)

            with _fresh_candidate_seeds(project):
                retry_cands = retry_fn()
            if retry_cands:
                r_best, r_passed, r_verdict = _audit_reference_candidates(
                    project,
                    manifest,
                    retry_cands,
                    character_id=character_id,
                    state_id=state_id,
                    layout=layout,
                    judge=judge,
                    attempts=2,
                    written_sidecars=written_sidecars,
                )
                retry_is_better = r_best is not None and (
                    bool(r_passed)
                    or best_verdict is None
                    or (
                        r_verdict is not None
                        and _reference_verdict_score(r_verdict)
                        > _reference_verdict_score(best_verdict)
                    )
                )
                if retry_is_better:
                    return r_best, r_passed, r_verdict

            # Retry failed, returned nothing, or scored no better than Attempt 1: restore Attempt 1.
            if backup_img is not None and backup_img.is_file():
                _atomic_copy_file(backup_img, best)
            if backup_qc is not None and backup_qc.is_file():
                _atomic_copy_file(backup_qc, orig_qc)
                if written_sidecars is not None:
                    written_sidecars.append(orig_qc)
        finally:
            if backup_img is not None:
                backup_img.unlink(missing_ok=True)
            if backup_qc is not None:
                backup_qc.unlink(missing_ok=True)
    return best, passed, best_verdict


def _norm_staged_slot(character: str | None, state: str | None) -> tuple[str, str]:
    c = (character or "").strip()
    s = (state or "").strip()
    return ("default" if not c or c == "default" else c, "base" if not s or s == "base" else s)


def _upsert_staged_portrait_entry(
    project: Project,
    *,
    character: str | None,
    state: str | None,
    updater: Callable[[dict[str, Any] | None], dict[str, Any]],
) -> Path:
    """Insert or update one ``(character, state)`` record in ``staged_portraits.json``."""
    _require_contained_ref_dir(project, "staged_portraits", create=True)
    meta_path = _staged_portraits_meta_path(project)
    if meta_path.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid staged portraits metadata path.",
        )
    pull_file = getattr(project.storage, "pull_file", None)
    if callable(pull_file):
        with suppress(Exception):
            pull_file(project.rel(meta_path))

    entries: list[dict[str, Any]] = []
    if meta_path.is_file() and not meta_path.is_symlink():
        with suppress(OSError, ValueError, TypeError):
            if meta_path.stat().st_size <= 1_048_576:
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
                    entries = [item for item in raw["entries"] if isinstance(item, dict)]
                elif isinstance(raw, list):
                    entries = [item for item in raw if isinstance(item, dict)]
    target_slot = _norm_staged_slot(character, state)
    matched: dict[str, Any] | None = None
    kept: list[dict[str, Any]] = []
    for item in entries:
        item_char = item.get("character") if isinstance(item.get("character"), str) else None
        item_state = item.get("state") if isinstance(item.get("state"), str) else None
        if _norm_staged_slot(item_char, item_state) == target_slot:
            matched = item
        else:
            kept.append(item)
    kept.append(updater(matched))
    atomic_write(meta_path, json.dumps({"entries": kept}, indent=2))
    return meta_path


def _atomic_copy_file(src: Path, dst: Path) -> None:
    tmp = dst.with_name(f".tmp_{dst.stem}_{uuid.uuid4().hex[:8]}{dst.suffix}")
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_save_pil(pil: Image.Image, dst: Path) -> None:
    tmp = dst.with_name(f".tmp_{dst.stem}_{uuid.uuid4().hex[:8]}{dst.suffix}")
    try:
        pil.save(tmp, format="PNG")
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


@serialized
def generate_reference_sheets(
    project_id: str,
    *,
    state: str | None = None,
    character: str | None = None,
    count: int = 2,
) -> ProjectDetail:
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    if state is not None:
        _require_safe_id(state, "wardrobe state id")
    if character is not None:
        _require_safe_id(character, "character id")
    op = OperationContext(
        operation="reference",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        metadata={"state": state, "character": character, "count": count},
    )
    with (
        _track_live_progress(
            project_id,
            operation="references",
            label="Generating cast reference sheets",
            total_items=count,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
        _fresh_candidate_seeds(scoped),
    ):
        provider = _comfy_provider(
            project_id, scoped, demo_mode=meta["demo_mode"], workload="reference"
        )
        ref_kwargs = resolve_stage_kwargs(
            "reference",
            scoped,
            op,
            {
                "state": state,
                "character": character,
                "count": count,
                "comfy_provider": provider,
                **_mvd_run_guardrail_kwargs(
                    mvd_api.generate_reference_candidates,
                    scoped,
                    cancel_event=cancel_event,
                ),
            },
            target=mvd_api.generate_reference_candidates,
        )
        candidates = mvd_api.generate_reference_candidates(scoped, **ref_kwargs)
        if candidates and scoped.state.has_manifest():
            manifest = scoped.load_manifest()
            written_sidecars: list[Path] = []
            with _close_reference_audit_judge(_build_reference_audit_judge(scoped)) as judge:
                if judge is not None:
                    best_cand, _, _ = _audit_and_retry_reference_candidates(
                        scoped,
                        manifest,
                        candidates,
                        character_id=character,
                        state_id=state,
                        judge=judge,
                        cancel_event=cancel_event,
                        retry_fn=lambda: mvd_api.generate_reference_candidates(
                            scoped, **{**ref_kwargs, "count": 1}
                        ),
                        written_sidecars=written_sidecars,
                    )
                    sync_paths: list[Path] = list(written_sidecars)
                    if best_cand is not None:
                        sync_paths.append(best_cand)
                    _push_storage_paths(scoped, sync_paths)
    _save_project_meta(project_id)
    return build_project_detail(project_id)


_CANDIDATE_FILE_RE = re.compile(r"^(.+)_(?:candidate_\d+|sheet)\.[A-Za-z0-9]+$")


def _infer_reference_target(
    manifest: Manifest,
    image_path: str,
    state: str | None,
    character: str | None,
) -> tuple[str | None, str | None]:
    """Infer (character, state) from a reference candidate filename when omitted by the caller."""
    if character is not None and state is not None:
        return character, state
    match = _CANDIDATE_FILE_RE.match(Path(image_path).name)
    if not match:
        return character, state
    prefix = match.group(1)

    if manifest.characters:
        for cid, char in manifest.characters.items():
            w_ids = char.wardrobe_ids
            for st in [*w_ids, "base"]:
                if prefix == f"{cid}_{st}":
                    resolved_char = character or cid
                    resolved_state = state or (st if st in w_ids else None)
                    return resolved_char, resolved_state
        if len(manifest.characters) == 1:
            cid, char = next(iter(manifest.characters.items()))
            if prefix in char.wardrobe_ids:
                return character or cid, state or prefix
    elif prefix in manifest.character.wardrobe_ids:
        return character, state or prefix

    return character, state


@serialized
def lock_reference_sheet(
    project_id: str,
    *,
    image_path: str,
    state: str | None = None,
    character: str | None = None,
    single: bool = False,
) -> ProjectDetail:
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    if state is not None:
        _require_safe_id(state, "wardrobe state id")
    if character is not None:
        _require_safe_id(character, "character id")
    resolved_img = project.path(image_path).resolve()
    ref_root = project.reference_dir.resolve()
    if not resolved_img.is_relative_to(ref_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Reference image path must be inside the project references directory.",
        )
    if not resolved_img.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Reference candidate not found: {image_path}",
        )
    if project.state.has_manifest():
        try:
            manifest = project.load_manifest()
            character, state = _infer_reference_target(manifest, image_path, state, character)
        except MVDError:
            pass
    mvd_api.lock_reference(
        project,
        image=resolved_img,
        state=state,
        character=character,
        single=single,
    )
    if project.state.has_manifest():
        with suppress(MVDError):
            ref_manifest = project.load_manifest()
            _, char_obj, key, _ = mvd_reference.target_state(ref_manifest, state, character)
            locked_ref = char_obj.references.get(key)
            if locked_ref and locked_ref.sheet:
                copied_sidecar = _copy_reference_qc_sidecar(
                    project, resolved_img, project.path(locked_ref.sheet)
                )
                if copied_sidecar is not None:
                    _push_storage_paths(project, [copied_sidecar])
    _save_project_meta(project_id)
    return build_project_detail(project_id)


def _attach_auto_face_panel(
    project: Project,
    pil: Image.Image,
    *,
    state: str | None = None,
    character: str | None = None,
) -> bool:
    """Auto-crop and register a ``face`` panel on single-photo reference uploads.

    Populating ``ReferenceSet.panels["face"]`` lets solo shots on workflows exposing
    ``reference_image_2`` benefit from ``mvdirector``'s dual-panel face+body binding and
    ``reference.closeup_face_panel`` routing.
    """
    face_crop = band_photo.crop_primary_face_panel(pil)
    if face_crop is None:
        return False
    try:
        with project.edit_manifest() as manifest:
            char_id = character or manifest.primary_character_id()
            target_char = (
                manifest.characters.get(char_id)
                if char_id and manifest.characters
                else manifest.character
            )
            if target_char is None:
                return False
            key = target_char.reference_key(state)
            ref_set = target_char.references.get(key)
            if ref_set is None or not ref_set.sheet:
                return False
            sheet_stem = Path(ref_set.sheet).stem
            prefix = sheet_stem[:-6] if sheet_stem.endswith("_sheet") else sheet_stem
            if not re.match(r"^[A-Za-z0-9._-]{1,120}$", prefix) or ".." in prefix:
                return False
            panel_dir = project.path(Path("assets") / "reference" / prefix)
            panel_dir.mkdir(parents=True, exist_ok=True)
            face_path = panel_dir / f"{prefix}_face.png"
            tmp_face = panel_dir / f".tmp_{prefix}_face_{uuid.uuid4().hex[:8]}.png"
            try:
                face_crop.save(tmp_face, format="PNG")
                os.replace(tmp_face, face_path)
            finally:
                tmp_face.unlink(missing_ok=True)
            ref_set.panels["face"] = project.rel(face_path)
            if (char_id is None or char_id == manifest.primary_character_id()) and (
                manifest.character is not target_char
            ):
                manifest.character.references[key] = ref_set
        return True
    except Exception as exc:  # noqa: BLE001 - auto face crop is best-effort enhancement
        logger.debug("Skipping auto face-panel crop: %s", exc)
        return False
    finally:
        face_crop.close()


@serialized
def upload_reference_sheet(
    project_id: str,
    file: UploadFile,
    *,
    state: str | None = None,
    character: str | None = None,
    single: bool = True,
) -> ProjectDetail:
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before uploading a character reference photo.",
        )
    clean_state = state.strip() if state and state.strip() else None
    clean_character = character.strip() if character and character.strip() else None
    if clean_state is not None:
        _require_safe_id(clean_state, "wardrobe state id")
    if clean_character is not None:
        _require_safe_id(clean_character, "character id")

    pil = style_refs.read_and_validate_image(
        file,
        max_upload_bytes=get_settings().max_upload_bytes,
        label="Character reference photo",
    )
    project.reference_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = project.reference_dir / f".upload_{uuid.uuid4().hex[:8]}.png"
    try:
        pil.save(tmp_path, format="PNG")
        mvd_api.lock_reference(
            project,
            image=tmp_path,
            state=clean_state,
            character=clean_character,
            single=single,
        )
        if single:
            _attach_auto_face_panel(
                project,
                pil,
                state=clean_state,
                character=clean_character,
            )
    finally:
        pil.close()
        tmp_path.unlink(missing_ok=True)

    _save_project_meta(project_id)
    return build_project_detail(project_id)


def _has_treatment_cast_milestone(project_id: str) -> bool:
    with _LIVE_PROGRESS_LOCK:
        milestones = _LAST_PLAN_MILESTONES.get(project_id) or ()
        if any(m.get("milestone") == "treatment_cast" for m in milestones):
            return True
        entry = _LIVE_PROGRESS.get(project_id)
        if entry:
            entry_milestones = entry.get("milestones") or ()
            if any(m.get("milestone") == "treatment_cast" for m in entry_milestones):
                return True
    return False


@contextmanager
def _staged_portraits_lock(project: Project) -> Iterator[None]:
    """Acquire lightweight per-project staging lock without blocking on run locks."""
    resolved_root = project.root.resolve()
    refs_dir = project.root / "refs"
    if refs_dir.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid staged portraits lock directory.",
        )
    refs_dir.mkdir(parents=True, exist_ok=True)
    lock_raw = refs_dir / "staged_portraits.lock"
    if lock_raw.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid staged portraits lock path.",
        )
    lock_path = lock_raw.resolve()
    if not lock_path.is_relative_to(resolved_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Staged portraits lock path escapes project workspace.",
        )
    with _STAGED_PORTRAITS_THREAD_LOCKS_GUARD:
        thread_lock = _STAGED_PORTRAITS_THREAD_LOCKS.get(lock_path)
        if thread_lock is None:
            thread_lock = threading.Lock()
            _STAGED_PORTRAITS_THREAD_LOCKS[lock_path] = thread_lock
        _STAGED_PORTRAITS_THREAD_LOCKS.move_to_end(lock_path)
        while len(_STAGED_PORTRAITS_THREAD_LOCKS) > _MAX_STAGED_PORTRAIT_LOCK_ENTRIES:
            _STAGED_PORTRAITS_THREAD_LOCKS.popitem(last=False)
    with thread_lock:
        if _fcntl is None:
            yield
            return
        with open(lock_path, "a+", encoding="utf-8") as fh:
            _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX)
            try:
                yield
            finally:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)


def _staged_portraits_dir(project: Project) -> Path:
    return project.reference_dir / "staged_portraits"


def _staged_portraits_meta_path(project: Project) -> Path:
    return _staged_portraits_dir(project) / "staged_portraits.json"


def stage_early_character_portrait(
    project_id: str,
    files: UploadFile | Sequence[UploadFile],
    *,
    character: str | None = None,
    state: str | None = None,
    angles: Sequence[str] | None = None,
    single: bool = True,
    mode: Literal["direct", "generate"] = "direct",
    layout: Literal["row", "grid", "columns", "headless_3panel"] | None = None,
    include_back: bool = True,
    count: int = 1,
    lock: bool = True,
    is_multi: bool | None = None,
) -> ProjectDetail:
    """Stage early character portrait upload(s) without acquiring the project run lock."""
    ctx = current_request_context()
    _require_safe_id(project_id, "project id")
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )

    plan_active_at_entry = is_plan_active(project_id)
    if (
        not project.state.has_manifest()
        and not plan_active_at_entry
        and not _has_treatment_cast_milestone(project_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before uploading a character reference photo.",
        )

    clean_state = state.strip() if state and state.strip() else None
    clean_character = character.strip() if character and character.strip() else None
    if clean_state is not None:
        _require_safe_id(clean_state, "wardrobe state id")
    if clean_character is not None:
        _require_safe_id(clean_character, "character id")
    if layout is not None and layout not in _supported_reference_layouts(project.config):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"layout '{layout}' needs a newer mvdirector than the one installed.",
        )

    if isinstance(files, Sequence) and not isinstance(files, (str, bytes)):
        raw_files = [f for f in files if f is not None]
    else:
        raw_files = [files]

    resolved_is_multi = (
        is_multi
        if is_multi is not None
        else (not single or angles is not None or len(raw_files) > 1)
    )
    if resolved_is_multi:
        upload_list = [f for f in raw_files if (f.filename or "").strip()]
        if not upload_list:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Select at least 1 character reference photo.",
            )
        if len(upload_list) > mvd_reference.MAX_SEED_PHOTOS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"At most {mvd_reference.MAX_SEED_PHOTOS} character reference photos are "
                    f"supported, got {len(upload_list)}."
                ),
            )
        parsed_angles = _parse_seed_angles(angles, len(upload_list))
    else:
        if len(raw_files) != 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Select 1 character reference photo.",
            )
        upload_list = raw_files
        parsed_angles = _parse_seed_angles(angles, 1) if angles is not None else None

    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {
            "project_id": project_id,
            "kind": "reference_multi" if resolved_is_multi else "reference_single",
            "mode": mode,
            "count": len(upload_list),
            "staged": True,
        },
        ctx,
    )

    max_bytes = get_settings().max_upload_bytes
    validated_images: list[Image.Image] = []
    try:
        for idx, upload in enumerate(upload_list, start=1):
            label = (
                f"Character reference photo #{idx}"
                if resolved_is_multi
                else "Character reference photo"
            )
            validated_images.append(
                style_refs.read_and_validate_image(
                    upload,
                    max_upload_bytes=max_bytes,
                    label=label,
                )
            )

        with _staged_portraits_lock(project):
            staged_root = _staged_portraits_dir(project)
            meta_path = _staged_portraits_meta_path(project)
            resolved_root = project.root.resolve()
            if staged_root.is_symlink() or meta_path.is_symlink():
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Invalid staged portraits path.",
                )
            safe_char_dir = clean_character if clean_character is not None else "default"
            char_dir = staged_root / safe_char_dir
            char_dir.mkdir(parents=True, exist_ok=True)
            if char_dir.is_symlink() or not char_dir.resolve().is_relative_to(resolved_root):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Invalid staged character directory.",
                )

            pull_file = getattr(project.storage, "pull_file", None)
            if callable(pull_file):
                with suppress(Exception):
                    pull_file(project.rel(meta_path))

            existing_entries: list[dict[str, Any]] = []
            if meta_path.is_file() and not meta_path.is_symlink():
                with suppress(OSError, ValueError, TypeError):
                    raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if isinstance(raw_meta, dict) and isinstance(raw_meta.get("entries"), list):
                        existing_entries = [
                            item for item in raw_meta["entries"] if isinstance(item, dict)
                        ]
                    elif isinstance(raw_meta, list):
                        existing_entries = [item for item in raw_meta if isinstance(item, dict)]

            upload_token = uuid.uuid4().hex[:10]
            state_tag = clean_state or "base"
            saved_rels: list[str] = []
            for idx, pil in enumerate(validated_images, start=1):
                dest = char_dir / f"{state_tag}_{upload_token}_{idx:02d}.png"
                tmp_dest = char_dir / f".tmp_{state_tag}_{upload_token}_{idx:02d}.png"
                try:
                    pil.save(tmp_dest, format="PNG")
                    os.replace(tmp_dest, dest)
                finally:
                    tmp_dest.unlink(missing_ok=True)
                saved_rels.append(project.rel(dest))

            # Replace any prior staged entry for the same (character, state) slot.
            superseded_rels: list[str] = []
            kept_entries: list[dict[str, Any]] = []
            for entry in existing_entries:
                if entry.get("character") == clean_character and entry.get("state") == clean_state:
                    old_files = entry.get("files")
                    if isinstance(old_files, list):
                        superseded_rels.extend(str(f) for f in old_files if isinstance(f, str))
                else:
                    kept_entries.append(entry)

            kept_entries.append(
                {
                    "character": clean_character,
                    "state": clean_state,
                    "single": bool(single),
                    "is_multi": bool(resolved_is_multi),
                    "angles": parsed_angles,
                    "mode": mode,
                    "layout": layout,
                    "include_back": bool(include_back),
                    "count": int(count),
                    "lock": bool(lock),
                    "files": saved_rels,
                    "staged_at": _utc_now_ms(),
                }
            )
            atomic_write(meta_path, json.dumps({"entries": kept_entries}, indent=2))

            staged_root_resolved = staged_root.resolve()
            for old_rel in superseded_rels:
                with suppress(MVDError, OSError):
                    old_path = project.path(old_rel).resolve()
                    if (
                        old_path.is_relative_to(staged_root_resolved)
                        and old_path.is_file()
                        and not old_path.is_symlink()
                    ):
                        old_path.unlink(missing_ok=True)

            push_file = getattr(project.storage, "push_file", None)
            if callable(push_file):
                for rel in saved_rels:
                    push_file(rel)
                push_file(project.rel(meta_path))
    finally:
        for pil in validated_images:
            pil.close()

    # Close the tiny race where plan finished apply_staged_portraits_to_manifest while
    # this upload was being validated.
    if plan_active_at_entry and not is_plan_active(project_id) and project.state.has_manifest():
        with get_extensions().lock_provider.acquire(project_id, ctx):
            fresh_project = open_project(project_id)
            if apply_staged_portraits_to_manifest(project_id, fresh_project) > 0:
                fresh_project.storage.push()
                _save_project_meta(project_id)

    return build_project_detail(project_id)


def apply_staged_portraits_to_manifest(project_id: str, project: Project) -> int:
    """Lock staged character portraits onto ``project``'s manifest and clear staging."""
    if project.config.planning.video_style is VideoStyle.VISUAL:
        return 0
    if not project.state.has_manifest():
        return 0

    meta = get_project_row(project_id)
    applied = 0
    with _staged_portraits_lock(project):
        staged_root = _staged_portraits_dir(project)
        meta_path = _staged_portraits_meta_path(project)
        if staged_root.is_symlink() or meta_path.is_symlink():
            return 0

        pull_file = getattr(project.storage, "pull_file", None)
        if callable(pull_file):
            with suppress(Exception):
                pull_file(project.rel(meta_path))

        if not meta_path.is_file():
            return 0

        try:
            raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(
                "Ignoring unreadable staged_portraits.json for project %s: %s",
                _sanitize_log_value(project_id),
                _sanitize_log_value(exc),
            )
            shutil.rmtree(staged_root, ignore_errors=True)
            return 0

        if isinstance(raw_meta, dict) and isinstance(raw_meta.get("entries"), list):
            entries = [e for e in raw_meta["entries"] if isinstance(e, dict)]
        elif isinstance(raw_meta, list):
            entries = [e for e in raw_meta if isinstance(e, dict)]
        else:
            entries = []

        if entries:
            manifest = project.load_manifest()
            staged_root_resolved = staged_root.resolve()
            for entry in entries:
                raw_files = entry.get("files")
                preplan_sheet_rel = entry.get("preplan_sheet")
                preplan_panels_raw = entry.get("preplan_panels")
                has_preplan = isinstance(preplan_sheet_rel, str) or isinstance(
                    preplan_panels_raw, dict
                )
                has_files = isinstance(raw_files, list) and bool(raw_files)

                if has_files and not isinstance(preplan_sheet_rel, str):
                    # Entry has staged raw portrait(s) (possibly combined with preplan panel swaps);
                    # apply raw portraits first below, then overlay any preplan_panels afterwards.
                    pass
                elif has_preplan:
                    raw_char = entry.get("character")
                    raw_char_name = entry.get("character_name")
                    raw_state = entry.get("state")
                    clean_char = (
                        str(raw_char).strip()
                        if isinstance(raw_char, str) and raw_char.strip()
                        else None
                    )
                    clean_char_name = (
                        str(raw_char_name).strip()
                        if isinstance(raw_char_name, str) and raw_char_name.strip()
                        else None
                    )
                    clean_state = (
                        str(raw_state).strip()
                        if isinstance(raw_state, str) and raw_state.strip()
                        else None
                    )
                    try:
                        if clean_char is not None:
                            validate_safe_id(clean_char, "character id")
                        if clean_state is not None:
                            validate_safe_id(clean_state, "wardrobe state id")
                    except ValueError:
                        continue
                    if clean_char in (None, "default") or not manifest.characters:
                        preplan_target_char = None
                    else:
                        preplan_target_char = manifest.resolve_character_id(clean_char)
                        if preplan_target_char is None and clean_char_name:
                            preplan_target_char = manifest.resolve_character_id(clean_char_name)
                    if (
                        clean_char not in (None, "default")
                        and manifest.characters
                        and preplan_target_char is None
                    ):
                        continue
                    ref_root_resolved = project.reference_dir.resolve()
                    try:
                        resolved_char_obj = (
                            manifest.characters.get(preplan_target_char)
                            if preplan_target_char is not None and manifest.characters
                            else manifest.character
                        )
                        effective_state = (
                            None
                            if (
                                clean_state == "base"
                                and (
                                    resolved_char_obj is None
                                    or "base" not in resolved_char_obj.wardrobe_ids
                                )
                            )
                            else clean_state
                        )
                        char_id, char_obj, key, prefix = mvd_reference.target_state(
                            manifest, effective_state, preplan_target_char
                        )
                        panel_dir = _require_contained_ref_dir(project, prefix, create=True)
                        copied_panels: dict[str, str] = {}
                        if isinstance(preplan_panels_raw, dict):
                            for ang, prel in preplan_panels_raw.items():
                                if ang not in _REPLACEABLE_REFERENCE_ANGLES or not isinstance(
                                    prel, str
                                ):
                                    continue
                                src_p = project.path(prel)
                                if callable(pull_file) and not src_p.is_file():
                                    with suppress(Exception):
                                        pull_file(prel)
                                if (
                                    src_p.is_symlink()
                                    or not src_p.resolve().is_relative_to(ref_root_resolved)
                                    or not src_p.is_file()
                                ):
                                    continue
                                dst_p = panel_dir / f"{prefix}_{ang}.png"
                                _atomic_copy_file(src_p, dst_p)
                                copied_panels[str(ang)] = project.rel(dst_p)
                        sheet_dst_rel: str | None = None
                        if isinstance(preplan_sheet_rel, str) and preplan_sheet_rel.strip():
                            src_sheet = project.path(preplan_sheet_rel)
                            if callable(pull_file) and not src_sheet.is_file():
                                with suppress(Exception):
                                    pull_file(preplan_sheet_rel)
                            if (
                                not src_sheet.is_symlink()
                                and src_sheet.resolve().is_relative_to(ref_root_resolved)
                                and src_sheet.is_file()
                            ):
                                ref_base = _require_contained_ref_dir(project, create=True)
                                dst_sheet = ref_base / f"{prefix}_sheet.png"
                                _atomic_copy_file(src_sheet, dst_sheet)
                                _copy_reference_qc_sidecar(project, src_sheet, dst_sheet)
                                sheet_dst_rel = project.rel(dst_sheet)
                        if sheet_dst_rel or copied_panels:
                            fallback_sheet = (
                                sheet_dst_rel
                                or copied_panels.get("front")
                                or copied_panels.get("three_quarter")
                                or copied_panels.get("face")
                                or next(iter(copied_panels.values()), None)
                            )
                            with project.edit_manifest() as live_manifest:
                                _, live_char, live_key, _ = mvd_reference.target_state(
                                    live_manifest, effective_state, preplan_target_char
                                )
                                existing = live_char.references.get(live_key)
                                from mvdirector.models import ReferenceSet

                                ref_set = ReferenceSet(
                                    sheet=fallback_sheet,
                                    panels=copied_panels,
                                    video=existing.video if existing else None,
                                )
                                live_char.references[live_key] = ref_set
                                mvd_reference._mirror_primary_reference(
                                    live_manifest, char_id, live_char, live_key, ref_set
                                )
                            applied += 1
                    except (MVDError, OSError, ValueError, HTTPException) as exc:
                        logger.warning(
                            "Failed to apply preplan turnaround for project %s: %s",
                            _sanitize_log_value(project_id),
                            _sanitize_log_value(exc),
                        )
                    continue

                if not isinstance(raw_files, list) or not raw_files:
                    continue
                local_paths: list[Path] = []
                valid_paths = True
                for raw_rel in raw_files:
                    if not isinstance(raw_rel, str) or not raw_rel.strip():
                        valid_paths = False
                        break
                    try:
                        candidate = project.path(raw_rel)
                        if candidate.is_symlink():
                            valid_paths = False
                            break
                        resolved = candidate.resolve()
                    except MVDError:
                        valid_paths = False
                        break
                    if not resolved.is_relative_to(staged_root_resolved):
                        valid_paths = False
                        break
                    if callable(pull_file) and not resolved.is_file():
                        with suppress(Exception):
                            pull_file(raw_rel)
                    if not resolved.is_file():
                        valid_paths = False
                        break
                    local_paths.append(resolved)
                if not valid_paths or not local_paths:
                    continue

                raw_char = entry.get("character")
                raw_state = entry.get("state")
                clean_char = (
                    str(raw_char).strip()
                    if isinstance(raw_char, str) and raw_char.strip()
                    else None
                )
                clean_state = (
                    str(raw_state).strip()
                    if isinstance(raw_state, str) and raw_state.strip()
                    else None
                )
                try:
                    if clean_char is not None:
                        validate_safe_id(clean_char, "character id")
                    if clean_state is not None:
                        validate_safe_id(clean_state, "wardrobe state id")
                except ValueError as exc:
                    logger.warning(
                        "Skipping invalid staged portrait identifiers for project %s: %s",
                        _sanitize_log_value(project_id),
                        _sanitize_log_value(exc),
                    )
                    continue

                target_char: str | None
                if clean_char is None or clean_char == "default" or not manifest.characters:
                    target_char = None
                else:
                    resolved_char = manifest.resolve_character_id(clean_char)
                    if resolved_char is None:
                        logger.warning(
                            "Skipping staged portrait for unknown character '%s' in project %s",
                            _sanitize_log_value(clean_char),
                            _sanitize_log_value(project_id),
                        )
                        continue
                    target_char = resolved_char

                is_single = bool(entry.get("single", True))
                is_multi_entry = bool(entry.get("is_multi", not is_single or len(local_paths) > 1))
                entry_angles = entry.get("angles")
                parsed_angles = (
                    [str(a) for a in entry_angles] if isinstance(entry_angles, list) else None
                )
                entry_mode: Literal["direct", "generate"] = (
                    "generate" if entry.get("mode") == "generate" else "direct"
                )
                raw_layout = entry.get("layout")
                entry_layout: Literal["row", "grid", "columns", "headless_3panel"] | None = (
                    raw_layout
                    if raw_layout in ("row", "grid", "columns", "headless_3panel")
                    else None
                )
                entry_include_back = bool(entry.get("include_back", True))
                entry_count = int(entry.get("count", 1) or 1)
                entry_lock = bool(entry.get("lock", True))

                try:
                    if not is_multi_entry:
                        mvd_api.lock_reference(
                            project,
                            image=local_paths[0],
                            state=clean_state,
                            character=target_char,
                            single=is_single,
                        )
                        if is_single:
                            with Image.open(local_paths[0]) as opened_pil:
                                rgb_pil = opened_pil.convert("RGB")
                                try:
                                    _attach_auto_face_panel(
                                        project,
                                        rgb_pil,
                                        state=clean_state,
                                        character=target_char,
                                    )
                                finally:
                                    rgb_pil.close()
                    elif entry_mode == "generate":
                        provider = _comfy_provider(
                            project_id,
                            project,
                            demo_mode=bool(meta["demo_mode"]),
                            workload="reference",
                        )
                        with _demo_qc_context(bool(meta["demo_mode"])):
                            mvd_api.seed_reference_from_photos(
                                project,
                                local_paths,
                                angles=parsed_angles,
                                state=clean_state,
                                character=target_char,
                                mode="generate",
                                layout=entry_layout,
                                include_back=entry_include_back,
                                count=entry_count,
                                lock=entry_lock,
                                comfy_provider=provider,
                            )
                    else:
                        mvd_api.seed_reference_from_photos(
                            project,
                            local_paths,
                            angles=parsed_angles,
                            state=clean_state,
                            character=target_char,
                            mode="direct",
                            layout=entry_layout,
                            include_back=entry_include_back,
                            count=entry_count,
                            lock=entry_lock,
                        )
                    # Overlay any pre-plan panel replacements stored on the same staged entry.
                    if isinstance(preplan_panels_raw, dict) and preplan_panels_raw:
                        ref_root_resolved = project.reference_dir.resolve()
                        with project.edit_manifest() as live_manifest:
                            ov_char_id, ov_char, ov_key, ov_prefix = mvd_reference.target_state(
                                live_manifest, clean_state, target_char
                            )
                            ov_panel_dir = _require_contained_ref_dir(
                                project, ov_prefix, create=True
                            )
                            existing_ref = ov_char.references.get(ov_key)
                            merged_panels = (
                                dict(existing_ref.panels) if existing_ref is not None else {}
                            )
                            changed_any = False
                            for ang, prel in preplan_panels_raw.items():
                                if ang not in _REPLACEABLE_REFERENCE_ANGLES or not isinstance(
                                    prel, str
                                ):
                                    continue
                                src_p = project.path(prel)
                                if callable(pull_file) and not src_p.is_file():
                                    with suppress(Exception):
                                        pull_file(prel)
                                if (
                                    src_p.is_symlink()
                                    or not src_p.resolve().is_relative_to(ref_root_resolved)
                                    or not src_p.is_file()
                                ):
                                    continue
                                dst_p = ov_panel_dir / f"{ov_prefix}_{ang}.png"
                                _atomic_copy_file(src_p, dst_p)
                                merged_panels[str(ang)] = project.rel(dst_p)
                                changed_any = True
                            if changed_any:
                                from mvdirector.models import ReferenceSet

                                sheet_rel = (
                                    existing_ref.sheet
                                    if (existing_ref is not None and existing_ref.sheet)
                                    else merged_panels.get("front")
                                    or next(iter(merged_panels.values()), None)
                                )
                                ov_ref = ReferenceSet(
                                    sheet=sheet_rel,
                                    panels=merged_panels,
                                    video=existing_ref.video if existing_ref else None,
                                )
                                ov_char.references[ov_key] = ov_ref
                                mvd_reference._mirror_primary_reference(
                                    live_manifest, ov_char_id, ov_char, ov_key, ov_ref
                                )
                    applied += 1
                except (MVDError, OSError, ValueError, HTTPException) as exc:
                    logger.warning(
                        "Failed to apply staged portrait for project %s: %s",
                        _sanitize_log_value(project_id),
                        _sanitize_log_value(exc),
                    )

        shutil.rmtree(staged_root, ignore_errors=True)
        preplan_root = project.reference_dir / "preplan"
        if not preplan_root.is_symlink() and preplan_root.exists():
            shutil.rmtree(preplan_root, ignore_errors=True)
        delete_prefix = getattr(project.storage, "delete_prefix", None)
        if callable(delete_prefix):
            with suppress(Exception):
                delete_prefix(project.rel(staged_root))
            with suppress(Exception):
                delete_prefix(_PREPLAN_TURNAROUNDS_REL_DIR)

    return applied


def _parse_seed_angles(raw_angles: Sequence[str] | None, photo_count: int) -> list[str] | None:
    if raw_angles is None:
        return None
    collected: list[str] = []
    for raw in raw_angles:
        if "\x00" in raw:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Reference angles must not contain NUL bytes.",
            )
        stripped = raw.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid JSON array in angles form field.",
                ) from exc
            if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Angles JSON array must contain strings.",
                )
            for entry in parsed:
                if "\x00" in entry:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Reference angles must not contain NUL bytes.",
                    )
                collected.append(entry.strip())
        elif "," in raw:
            collected.extend(part.strip() for part in raw.split(","))
        else:
            collected.append(stripped)
    if not collected or all(item == "" for item in collected):
        return None
    if len(collected) > mvd_reference.MAX_SEED_PHOTOS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"At most {mvd_reference.MAX_SEED_PHOTOS} angles may be specified.",
        )
    if len(collected) != photo_count:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Expected {photo_count} angle(s) matching the uploaded photos, "
                f"got {len(collected)}."
            ),
        )
    if any(item == "" for item in collected):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Assign a valid angle to every photo or leave all angles unassigned.",
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for item in collected:
        try:
            norm = mvd_reference._normalize_seed_angle(item)
        except MVDError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        if norm in seen:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Duplicate seed photo angle: {norm!r}.",
            )
        seen.add(norm)
        normalized.append(norm)
    return normalized


def _supported_color_grades(cfg: ProjectConfig) -> frozenset[str]:
    """Return color grade presets accepted by the installed ``mvdirector``."""
    field = type(cfg.video).model_fields.get("color_grade")
    args = get_args(field.annotation) if field is not None else ()
    if args:
        return frozenset(str(a) for a in args)
    return frozenset({"none", "portra_dusk", "cinestill_night", "faded_pastel", "neutral_film"})


def _supported_reference_layouts(cfg: ProjectConfig) -> frozenset[str]:
    """Return reference sheet layouts accepted by the installed ``mvdirector``."""
    field = type(cfg.reference).model_fields.get("layout")
    args = get_args(field.annotation) if field is not None else ()
    if args:
        return frozenset(str(a) for a in args)
    aspect_map = getattr(mvd_reference, "_SHEET_LAYOUT_ASPECT", None)
    if isinstance(aspect_map, Mapping):
        return frozenset(str(k) for k in aspect_map)
    return frozenset({"row", "grid", "columns"})


@serialized
def upload_multi_reference_photos(
    project_id: str,
    files: Sequence[UploadFile],
    *,
    angles: Sequence[str] | None = None,
    state: str | None = None,
    character: str | None = None,
    mode: Literal["direct", "generate"] = "direct",
    layout: Literal["row", "grid", "columns", "headless_3panel"] | None = None,
    include_back: bool = True,
    count: int = 1,
    lock: bool = True,
) -> ProjectDetail:
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before uploading character reference photos.",
        )
    clean_state = state.strip() if state and state.strip() else None
    clean_character = character.strip() if character and character.strip() else None
    if clean_state is not None:
        _require_safe_id(clean_state, "wardrobe state id")
    if clean_character is not None:
        _require_safe_id(clean_character, "character id")
    if layout is not None and layout not in _supported_reference_layouts(project.config):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"layout '{layout}' needs a newer mvdirector than the one installed.",
        )

    valid_uploads = [f for f in files if f is not None and (f.filename or "").strip()]
    if not valid_uploads:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least 1 character reference photo.",
        )
    if len(valid_uploads) > mvd_reference.MAX_SEED_PHOTOS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"At most {mvd_reference.MAX_SEED_PHOTOS} character reference photos are "
                f"supported, got {len(valid_uploads)}."
            ),
        )
    parsed_angles = _parse_seed_angles(angles, len(valid_uploads))

    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {
            "project_id": project_id,
            "kind": "reference_multi",
            "mode": mode,
            "count": len(valid_uploads),
        },
        ctx,
    )

    max_bytes = get_settings().max_upload_bytes
    validated_images: list[Image.Image] = []
    project.reference_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = project.reference_dir / f".seed_upload_{uuid.uuid4().hex[:8]}"
    try:
        for idx, upload in enumerate(valid_uploads, start=1):
            validated_images.append(
                style_refs.read_and_validate_image(
                    upload,
                    max_upload_bytes=max_bytes,
                    label=f"Character reference photo #{idx}",
                )
            )
        staging_dir.mkdir(parents=True, exist_ok=True)
        staged_paths: list[Path] = []
        for idx, pil in enumerate(validated_images, start=1):
            staged_path = staging_dir / f"photo_{idx:02d}.png"
            pil.save(staged_path, format="PNG")
            staged_paths.append(staged_path)

        if mode == "direct":
            mvd_api.seed_reference_from_photos(
                project,
                staged_paths,
                angles=parsed_angles,
                state=clean_state,
                character=clean_character,
                mode="direct",
                layout=layout,
                include_back=include_back,
                count=count,
                lock=lock,
            )
            project.storage.push()
        else:
            op = OperationContext(
                operation="reference",
                project_id=project_id,
                ctx=ctx,
                demo_mode=meta["demo_mode"],
                metadata={
                    "state": clean_state,
                    "character": clean_character,
                    "count": count,
                    "seed_photos": len(staged_paths),
                    "include_back": include_back,
                },
            )
            with (
                _track_live_progress(
                    project_id,
                    operation="references",
                    label="Generating character turnaround sheet",
                    total_items=count,
                ),
                _register_active_run_cancel(project_id) as cancel_event,
                scoped_project(project, op) as scoped,
                _fresh_candidate_seeds(scoped),
            ):
                provider = _comfy_provider(
                    project_id,
                    scoped,
                    demo_mode=meta["demo_mode"],
                    workload="reference",
                )
                with (
                    _demo_qc_context(meta["demo_mode"]),
                    _close_reference_audit_judge(
                        _build_reference_audit_judge(scoped)
                    ) as audit_judge,
                ):
                    seed_res = mvd_api.seed_reference_from_photos(
                        scoped,
                        staged_paths,
                        angles=parsed_angles,
                        state=clean_state,
                        character=clean_character,
                        mode="generate",
                        layout=layout,
                        include_back=include_back,
                        count=count,
                        lock=(lock and audit_judge is None),
                        comfy_provider=provider,
                        **_mvd_run_guardrail_kwargs(
                            mvd_api.seed_reference_from_photos,
                            scoped,
                            cancel_event=cancel_event,
                        ),
                    )
                    if audit_judge is not None and seed_res.candidates:
                        manifest = scoped.load_manifest()
                        seed_layout = cast(
                            Literal["row", "grid", "columns", "headless_3panel"],
                            seed_res.layout,
                        )
                        written_sidecars: list[Path] = []
                        best_cand, _, _ = _audit_and_retry_reference_candidates(
                            scoped,
                            manifest,
                            seed_res.candidates,
                            character_id=clean_character,
                            state_id=clean_state,
                            layout=seed_layout,
                            judge=audit_judge,
                            cancel_event=cancel_event,
                            written_sidecars=written_sidecars,
                            retry_fn=lambda: (
                                mvd_api.seed_reference_from_photos(
                                    scoped,
                                    staged_paths,
                                    angles=parsed_angles,
                                    state=clean_state,
                                    character=clean_character,
                                    mode="generate",
                                    layout=seed_layout,
                                    include_back=include_back,
                                    count=1,
                                    lock=False,
                                    comfy_provider=provider,
                                    **_mvd_run_guardrail_kwargs(
                                        mvd_api.seed_reference_from_photos,
                                        scoped,
                                        cancel_event=cancel_event,
                                    ),
                                ).candidates
                            ),
                        )
                        if lock and best_cand is not None:
                            _lock_seeded_candidate_to_manifest(
                                scoped,
                                best_cand,
                                layout=seed_layout,
                                include_back=include_back,
                                state=clean_state,
                                character=clean_character,
                            )
                        else:
                            sync_paths = list(written_sidecars)
                            if best_cand is not None:
                                sync_paths.append(best_cand)
                            _push_storage_paths(scoped, sync_paths)
                    elif not lock:
                        scoped.storage.push()
    finally:
        for pil in validated_images:
            pil.close()
        shutil.rmtree(staging_dir, ignore_errors=True)

    _save_project_meta(project_id)
    return build_project_detail(project_id)


def _lock_seeded_candidate_to_manifest(
    project: Project,
    candidate_path: Path,
    *,
    layout: str,
    include_back: bool,
    state: str | None = None,
    character: str | None = None,
) -> Path:
    """Slice and lock a Vision-QC-selected turnaround candidate onto ``project``'s manifest."""
    from mvdirector.models import ReferenceSet

    chosen = mvd_reference.load_rgb_candidate(candidate_path, "Seeded reference")
    try:
        low, high = mvd_reference._ASPECT_RANGE[layout]
        ratio = chosen.width / chosen.height
        if not low <= ratio <= high:
            raise ConfigError(
                f"{candidate_path.name} is {chosen.width}x{chosen.height}, which does not match "
                f"'{layout}' layout aspect ratio ({low}..{high})."
            )
        with project.edit_manifest() as manifest:
            char_id, char_obj, key, prefix = mvd_reference.target_state(manifest, state, character)
            project.reference_dir.mkdir(parents=True, exist_ok=True)
            sheet_path = project.path(Path("assets") / "reference" / f"{prefix}_sheet.png")
            mvd_reference.atomic_save_png(chosen, sheet_path)
            _copy_reference_qc_sidecar(project, candidate_path, sheet_path)
            panel_names = (
                mvd_reference.SEED_GRID_PANEL_NAMES if (layout == "grid" and include_back) else None
            )
            panel_dir = project.path(Path("assets") / "reference" / prefix)
            panel_dir.mkdir(parents=True, exist_ok=True)
            panel_rel_map: dict[str, str] = {}
            for pname, crop in mvd_reference.split_sheet(
                chosen,
                layout,
                project.config.reference.panel_inset,
                panel_names=panel_names,
            ).items():
                dst = panel_dir / f"{prefix}_{pname}.png"
                mvd_reference.atomic_save_png(crop, dst)
                panel_rel_map[pname] = project.rel(dst)
            existing = char_obj.references.get(key)
            ref_set = ReferenceSet(
                sheet=project.rel(sheet_path),
                panels=panel_rel_map,
                video=existing.video if existing else None,
            )
            char_obj.references[key] = ref_set
            mvd_reference._mirror_primary_reference(manifest, char_id, char_obj, key, ref_set)
            return sheet_path
    finally:
        chosen.close()


@serialized
def synthesize_character_turnaround(
    project_id: str,
    files: Sequence[UploadFile],
    *,
    angles: Sequence[str] | None = None,
    character: str | None = None,
    character_name: str | None = None,
    appearance: str | None = None,
    wardrobe: str | None = None,
    state: str | None = None,
    layout: Literal["row", "grid", "columns", "headless_3panel"] | None = None,
    include_back: bool = False,
    count: int = 1,
    lock: bool = True,
) -> ProjectDetail:
    """Synthesize a Vision-QC-audited 4-angle turnaround sheet before OR after Stage 2 Plan."""
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    if project.state.has_manifest():
        return upload_multi_reference_photos(
            project_id,
            files,
            angles=angles,
            state=state,
            character=character,
            mode="generate",
            layout=layout or "grid",
            include_back=include_back,
            count=count,
            lock=lock,
        )

    clean_state = state.strip() if state and state.strip() else None
    clean_character = character.strip() if character and character.strip() else None
    if clean_state is not None:
        _require_safe_id(clean_state, "wardrobe state id")
    if clean_character is not None:
        _require_safe_id(clean_character, "character id")
    eff_layout: Literal["row", "grid", "columns", "headless_3panel"] = layout or "grid"
    if eff_layout not in _supported_reference_layouts(project.config):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"layout '{eff_layout}' needs a newer mvdirector than the one installed.",
        )
    valid_uploads = [f for f in files if f is not None and (f.filename or "").strip()]
    if not valid_uploads:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least 1 character reference photo.",
        )
    if len(valid_uploads) > mvd_reference.MAX_SEED_PHOTOS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"At most {mvd_reference.MAX_SEED_PHOTOS} character reference photos are "
                f"supported, got {len(valid_uploads)}."
            ),
        )
    parsed_angles = _parse_seed_angles(angles, len(valid_uploads))
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {
            "project_id": project_id,
            "kind": "reference_turnaround_preplan",
            "mode": "generate",
            "count": len(valid_uploads),
        },
        ctx,
    )

    from mvdirector.models import VisualBible, WardrobeState

    char_key = clean_character or "lead"
    display_name = sanitize_single_line_text(character_name or char_key, max_chars=120) or char_key
    clean_app = sanitize_single_line_text(appearance or "", max_chars=1000)
    clean_wardrobe = sanitize_single_line_text(wardrobe or "", max_chars=600)
    temp_char = Character(
        name=display_name,
        appearance=clean_app or f"{display_name}, matching the uploaded reference photo",
        wardrobe=(
            [
                WardrobeState(
                    id=clean_state or "base",
                    description=clean_wardrobe or "matching the uploaded reference photo",
                )
            ]
            if (clean_wardrobe or clean_state)
            else []
        ),
    )
    temp_manifest = Manifest(
        title=meta["title"] or project_id,
        duration=1.0,
        fps=int(project.config.video.fps),
        character=temp_char,
        characters={char_key: temp_char},
        visual_bible=VisualBible(style=meta.get("music_style") or "cinematic live action"),
    )

    max_bytes = get_settings().max_upload_bytes
    validated_images: list[Image.Image] = []
    ref_base = _require_contained_ref_dir(project, create=True)
    staging_dir = ref_base / f".preplan_seed_{uuid.uuid4().hex[:8]}"
    try:
        for idx, upload in enumerate(valid_uploads, start=1):
            validated_images.append(
                style_refs.read_and_validate_image(
                    upload,
                    max_upload_bytes=max_bytes,
                    label=f"Character reference photo #{idx}",
                )
            )
        staging_dir.mkdir(parents=True, exist_ok=True)
        staged_paths: list[Path] = []
        for idx, pil in enumerate(validated_images, start=1):
            p = staging_dir / f"photo_{idx:02d}.png"
            pil.save(p, format="PNG")
            staged_paths.append(p)

        op = OperationContext(
            operation="reference",
            project_id=project_id,
            ctx=ctx,
            demo_mode=meta["demo_mode"],
            metadata={
                "character": clean_character,
                "state": clean_state,
                "preplan": True,
                "count": count,
            },
        )
        with (
            _track_live_progress(
                project_id,
                operation="references",
                label="Synthesizing 4-angle character turnaround",
                total_items=count,
            ),
            _register_active_run_cancel(project_id) as cancel_event,
            scoped_project(project, op) as scoped,
            scoped.run_lock(),
            _fresh_candidate_seeds(scoped),
        ):
            templates = load_templates(scoped, ["still"])
            if not templates["still"].accepts("reference_image"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "The configured still workflow does not accept reference_image "
                        "conditioning for character turnaround synthesis."
                    ),
                )
            budget_fn = getattr(mvd_api, "_build_run_budget", None)
            run_budget = budget_fn(scoped) if callable(budget_fn) else None
            provider = _comfy_provider(
                project_id, scoped, demo_mode=meta["demo_mode"], workload="reference"
            )
            written_sidecars: list[Path] = []
            with (
                (provider or StaticComfyProvider()).lease(scoped) as client,
                _demo_qc_context(meta["demo_mode"]),
                _close_reference_audit_judge(_build_reference_audit_judge(scoped)) as audit_judge,
            ):
                seed_res = mvd_reference.seed_from_photos(
                    scoped,
                    temp_manifest,
                    staged_paths,
                    angles=parsed_angles,
                    state_id=clean_state,
                    character_id=char_key,
                    mode="generate",
                    layout=eff_layout,
                    include_back=include_back,
                    count=count,
                    lock=False,
                    comfy=client,
                    templates=templates,
                    cancel_event=cancel_event,
                    budget=run_budget,
                )
                if not seed_res.candidates:
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail="Character turnaround synthesis returned no candidates.",
                    )
                seed_layout = cast(
                    Literal["row", "grid", "columns", "headless_3panel"],
                    seed_res.layout,
                )
                best_cand, _, _ = _audit_and_retry_reference_candidates(
                    scoped,
                    temp_manifest,
                    seed_res.candidates,
                    character_id=char_key,
                    state_id=clean_state,
                    layout=seed_layout,
                    judge=audit_judge,
                    cancel_event=cancel_event,
                    written_sidecars=written_sidecars,
                    retry_fn=lambda: (
                        mvd_reference.seed_from_photos(
                            scoped,
                            temp_manifest,
                            staged_paths,
                            angles=parsed_angles,
                            state_id=clean_state,
                            character_id=char_key,
                            mode="generate",
                            layout=seed_layout,
                            include_back=include_back,
                            count=1,
                            lock=False,
                            comfy=client,
                            templates=templates,
                            cancel_event=cancel_event,
                            budget=run_budget,
                        ).candidates
                    ),
                )
                if best_cand is None:
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail="Character turnaround synthesis produced no usable candidate.",
                    )
                if lock:
                    chosen = mvd_reference.load_rgb_candidate(best_cand, "Seeded reference")
                    try:
                        low, high = mvd_reference._ASPECT_RANGE[seed_res.layout]
                        ratio = chosen.width / chosen.height
                        if not low <= ratio <= high:
                            raise ConfigError(
                                f"{best_cand.name} is {chosen.width}x{chosen.height}, which does "
                                f"not match '{seed_res.layout}' layout aspect ratio "
                                f"({low}..{high})."
                            )
                        safe_char_dir = (
                            "default" if clean_character in (None, "default") else clean_character
                        )
                        state_tag = clean_state or "base"
                        preplan_dir = _require_contained_ref_dir(
                            scoped, "preplan", safe_char_dir, create=True
                        )
                        sheet_dst = preplan_dir / f"{state_tag}_sheet.png"
                        mvd_reference.atomic_save_png(chosen, sheet_dst)
                        _copy_reference_qc_sidecar(scoped, best_cand, sheet_dst)
                        panel_names = (
                            mvd_reference.SEED_GRID_PANEL_NAMES
                            if (seed_res.layout == "grid" and include_back)
                            else None
                        )
                        panel_rels: dict[str, str] = {}
                        for pname, crop in mvd_reference.split_sheet(
                            chosen,
                            seed_res.layout,
                            scoped.config.reference.panel_inset,
                            panel_names=panel_names,
                        ).items():
                            p_dst = preplan_dir / f"{state_tag}_{pname}.png"
                            mvd_reference.atomic_save_png(crop, p_dst)
                            panel_rels[pname] = scoped.rel(p_dst)
                    finally:
                        chosen.close()

            if lock:
                with _staged_portraits_lock(scoped):
                    norm_char = None if clean_character in (None, "default") else clean_character
                    norm_state = None if clean_state in (None, "base") else clean_state
                    _upsert_staged_portrait_entry(
                        scoped,
                        character=norm_char,
                        state=norm_state,
                        updater=lambda _existing: {
                            "character": norm_char,
                            "character_name": display_name,
                            "state": norm_state,
                            "mode": "generate",
                            "preplan_layout": seed_res.layout,
                            "preplan_sheet": scoped.rel(sheet_dst),
                            "preplan_panels": panel_rels,
                            "staged_at": _utc_now_ms(),
                        },
                    )
                scoped.storage.push()
            else:
                sync_paths = list(seed_res.candidates) + list(written_sidecars)
                sync_paths.append(best_cand)
                _push_storage_paths(scoped, sync_paths)
    finally:
        for pil in validated_images:
            pil.close()
        shutil.rmtree(staging_dir, ignore_errors=True)

    _save_project_meta(project_id)
    return build_project_detail(project_id)


def _stage_preplan_panel_file(
    project: Project,
    pil: Image.Image,
    *,
    angle: str,
    character: str | None,
    state: str | None,
) -> tuple[Path, Path]:
    """Save one pre-plan angle panel safely under ``assets/reference/preplan/``."""
    norm_char = None if character in (None, "default") else character
    norm_state = None if state in (None, "base") else state
    safe_char_dir = norm_char or "default"
    state_tag = norm_state or "base"
    with _staged_portraits_lock(project):
        preplan_dir = _require_contained_ref_dir(project, "preplan", safe_char_dir, create=True)
        dst = preplan_dir / f"{state_tag}_{angle}.png"
        if dst.is_symlink():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid preplan turnaround file path.",
            )
        _atomic_save_pil(pil, dst)
        panel_rel = project.rel(dst)

        def _merge_panel(existing: dict[str, Any] | None) -> dict[str, Any]:
            if existing is not None:
                base = dict(existing)
                panels_map = dict(base.get("preplan_panels") or {})
                panels_map[angle] = panel_rel
                base["preplan_panels"] = panels_map
                if not base.get("preplan_sheet") and not base.get("files") and angle == "front":
                    base["preplan_sheet"] = panel_rel
                base["staged_at"] = _utc_now_ms()
                return base
            return {
                "character": norm_char,
                "state": norm_state,
                "mode": "direct",
                "preplan_layout": "grid",
                "preplan_sheet": panel_rel if angle == "front" else None,
                "preplan_panels": {angle: panel_rel},
                "staged_at": _utc_now_ms(),
            }

        meta_path = _upsert_staged_portrait_entry(
            project,
            character=norm_char,
            state=norm_state,
            updater=_merge_panel,
        )
        return dst, meta_path


def stage_early_reference_panel(
    project_id: str,
    file: UploadFile,
    *,
    angle: str,
    character: str | None = None,
    state: str | None = None,
) -> ProjectDetail:
    """Unlocked pre-plan panel replacement safe while Stage 2 Plan holds the project lock."""
    ctx = current_request_context()
    plan_active_at_entry = is_plan_active(project_id)
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    clean_angle = angle.strip().lower()
    if clean_angle not in _REPLACEABLE_REFERENCE_ANGLES:
        allowed = ", ".join(sorted(_REPLACEABLE_REFERENCE_ANGLES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported reference angle {angle!r}; expected one of: {allowed}.",
        )
    clean_state = state.strip() if state and state.strip() else None
    clean_character = character.strip() if character and character.strip() else None
    if clean_state is not None:
        _require_safe_id(clean_state, "wardrobe state id")
    if clean_character is not None:
        _require_safe_id(clean_character, "character id")

    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {
            "project_id": project_id,
            "kind": "reference_panel_replace",
            "angle": clean_angle,
        },
        ctx,
    )
    pil = style_refs.read_and_validate_image(
        file,
        max_upload_bytes=get_settings().max_upload_bytes,
        label=f"Character reference {clean_angle} photo",
    )
    try:
        dst, meta_path = _stage_preplan_panel_file(
            project,
            pil,
            angle=clean_angle,
            character=clean_character,
            state=clean_state,
        )
        _push_storage_paths(project, [dst, meta_path])
    finally:
        pil.close()

    if plan_active_at_entry and not is_plan_active(project_id) and project.state.has_manifest():
        with get_extensions().lock_provider.acquire(project_id, ctx):
            fresh_project = open_project(project_id)
            if apply_staged_portraits_to_manifest(project_id, fresh_project) > 0:
                fresh_project.storage.push()
                _save_project_meta(project_id)

    return build_project_detail(project_id)


@serialized
def replace_reference_panel(
    project_id: str,
    file: UploadFile,
    *,
    angle: str,
    character: str | None = None,
    state: str | None = None,
) -> ProjectDetail:
    """Replace one angle panel (front/three_quarter/profile/face/back) while preserving others."""
    ctx = current_request_context()
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    clean_angle = angle.strip().lower()
    if clean_angle not in _REPLACEABLE_REFERENCE_ANGLES:
        allowed = ", ".join(sorted(_REPLACEABLE_REFERENCE_ANGLES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported reference angle {angle!r}; expected one of: {allowed}.",
        )
    clean_state = state.strip() if state and state.strip() else None
    clean_character = character.strip() if character and character.strip() else None
    if clean_state is not None:
        _require_safe_id(clean_state, "wardrobe state id")
    if clean_character is not None:
        _require_safe_id(clean_character, "character id")

    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {
            "project_id": project_id,
            "kind": "reference_panel_replace",
            "angle": clean_angle,
        },
        ctx,
    )

    pil = style_refs.read_and_validate_image(
        file,
        max_upload_bytes=get_settings().max_upload_bytes,
        label=f"Character reference {clean_angle} photo",
    )
    try:
        if project.state.has_manifest():
            with project.edit_manifest() as manifest:
                char_id, target_char, key, prefix = mvd_reference.target_state(
                    manifest, clean_state, clean_character
                )
                panel_dir = _require_contained_ref_dir(project, prefix, create=True)
                dst = panel_dir / f"{prefix}_{clean_angle}.png"
                if dst.is_symlink():
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Invalid character reference panel file path.",
                    )
                _atomic_save_pil(pil, dst)
                from mvdirector.models import ReferenceSet

                existing = target_char.references.get(key)
                merged_panels = dict(existing.panels) if existing is not None else {}
                merged_panels[clean_angle] = project.rel(dst)
                sheet_rel = (
                    existing.sheet
                    if (existing is not None and existing.sheet)
                    else merged_panels.get("front") or project.rel(dst)
                )
                updated_ref = ReferenceSet(
                    sheet=sheet_rel,
                    panels=merged_panels,
                    video=existing.video if existing is not None else None,
                )
                target_char.references[key] = updated_ref
                mvd_reference._mirror_primary_reference(
                    manifest, char_id, target_char, key, updated_ref
                )
        else:
            dst, meta_path = _stage_preplan_panel_file(
                project,
                pil,
                angle=clean_angle,
                character=clean_character,
                state=clean_state,
            )
            _push_storage_paths(project, [dst, meta_path])
    finally:
        pil.close()

    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def detect_band_members(
    project_id: str,
    file: UploadFile,
) -> DetectBandMembersResponse:
    """Upload a band/group photo, detect faces, and propose per-member portrait crops."""
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before splitting a band photo.",
        )

    pil = style_refs.read_and_validate_image(
        file,
        max_upload_bytes=get_settings().max_upload_bytes,
        label="Band reference photo",
    )
    try:
        width, height = pil.size
        upload_id, saved_path = band_photo.save_group_upload(project, pil)
        project.storage.push()
        face_boxes, warning = band_photo.detect_faces_in_image(pil)
    finally:
        pil.close()

    expanded = band_photo.expand_face_boxes_to_portraits(face_boxes, width, height)
    manifest = project.load_manifest()
    existing_entries = list(manifest.characters.items())

    members_out: list[DetectedBandMemberOut] = []
    for idx, detected in enumerate(expanded):
        if idx < len(existing_entries):
            suggested_id, existing_char = existing_entries[idx]
            suggested_name = existing_char.name or suggested_id.replace("_", " ").title()
        elif idx == 0:
            suggested_id = "lead_singer"
            suggested_name = "Lead Singer"
        else:
            suggested_id = f"member_{idx + 1}"
            suggested_name = f"Band Member {idx + 1}"
        fx1, fy1, fx2, fy2 = detected.face_box
        cx1, cy1, cx2, cy2 = detected.crop_box
        members_out.append(
            DetectedBandMemberOut(
                index=detected.index,
                face_box=CropBoxSchema(x1=fx1, y1=fy1, x2=fx2, y2=fy2),
                crop_box=CropBoxSchema(x1=cx1, y1=cy1, x2=cx2, y2=cy2),
                suggested_id=suggested_id,
                suggested_name=suggested_name,
            )
        )

    return DetectBandMembersResponse(
        upload_id=upload_id,
        group_image_path=project.rel(saved_path),
        image_width=width,
        image_height=height,
        members=members_out,
        warning=warning,
    )


@serialized
def commit_band_members(
    project_id: str,
    *,
    upload_id: str,
    members: list[BandMemberCommit],
) -> ProjectDetail:
    """Crop each tagged band member from a previously uploaded group photo and lock references."""
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if project.config.planning.video_style is VideoStyle.VISUAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Character reference sheets are not used in visual (characterless) video style.",
        )
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before committing band members.",
        )

    seen_ids: set[str] = set()
    normalized: list[BandMemberCommit] = []
    for member in members:
        clean_id = member.id.strip().lower()
        _require_safe_id(clean_id, "character id")
        if clean_id in seen_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Duplicate member id '{clean_id}'. Each band member needs a unique id.",
            )
        seen_ids.add(clean_id)
        clean_name = member.name.strip()
        if not clean_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Member '{clean_id}' must have a non-empty role or name.",
            )
        normalized.append(member.model_copy(update={"id": clean_id, "name": clean_name}))

    # Place the primary member first so manifest.primary_character_id() resolves to them.
    primary_idx = next((i for i, m in enumerate(normalized) if m.is_primary), 0)
    ordered = [normalized[primary_idx], *(m for i, m in enumerate(normalized) if i != primary_idx)]

    group_path = band_photo.resolve_group_upload(project, upload_id)
    with Image.open(group_path) as opened:
        group_img = opened.convert("RGB")
    try:
        img_w, img_h = group_img.size
        validated_boxes = [
            band_photo.validate_crop_box(
                (m.crop_box.x1, m.crop_box.y1, m.crop_box.x2, m.crop_box.y2),
                img_w,
                img_h,
                member_id=m.id,
            )
            for m in ordered
        ]

        with project.edit_manifest() as manifest:
            legacy_primary = manifest.character if not manifest.characters else None
            updated_chars: dict[str, Character] = {}
            for idx, member in enumerate(ordered):
                existing = manifest.characters.get(member.id)
                if existing is not None:
                    char = existing.model_copy(
                        update={
                            "name": member.name,
                            "appearance": (
                                member.appearance.strip()
                                if member.appearance is not None and member.appearance.strip()
                                else existing.appearance
                            ),
                            "invariants": (
                                member.invariants.strip()
                                if member.invariants is not None
                                else existing.invariants
                            ),
                        }
                    )
                elif idx == 0 and legacy_primary is not None:
                    char = legacy_primary.model_copy(
                        update={
                            "name": member.name,
                            "appearance": (
                                member.appearance.strip()
                                if member.appearance is not None and member.appearance.strip()
                                else legacy_primary.appearance
                            ),
                            "invariants": (
                                member.invariants.strip()
                                if member.invariants is not None
                                else legacy_primary.invariants
                            ),
                        }
                    )
                else:
                    char = Character(
                        name=member.name,
                        appearance=(
                            member.appearance.strip()
                            if member.appearance is not None and member.appearance.strip()
                            else f"{member.name} from the uploaded band photo."
                        ),
                        invariants=(
                            member.invariants.strip() if member.invariants is not None else ""
                        ),
                    )
                updated_chars[member.id] = char
            for existing_id, existing_char in manifest.characters.items():
                if existing_id not in updated_chars:
                    updated_chars[existing_id] = existing_char
            manifest.characters = updated_chars
            next_primary_id = next(iter(updated_chars))
            if hasattr(manifest, "primary_character"):
                manifest.primary_character = next_primary_id
            manifest.character = updated_chars[next_primary_id]

        project.reference_dir.mkdir(parents=True, exist_ok=True)
        for member, box in zip(ordered, validated_boxes, strict=True):
            crop = group_img.crop(box)
            tmp_path = project.reference_dir / f".band_crop_{uuid.uuid4().hex[:8]}.png"
            try:
                crop.save(tmp_path, format="PNG")
                mvd_api.lock_reference(
                    project,
                    image=tmp_path,
                    character=member.id,
                    single=True,
                )
                _attach_auto_face_panel(project, crop, character=member.id)
            finally:
                crop.close()
                tmp_path.unlink(missing_ok=True)
        group_path.unlink(missing_ok=True)
        project.storage.push()
    finally:
        group_img.close()

    _save_project_meta(project_id)
    return build_project_detail(project_id)


def _slugify_character_id(label: str, fallback: str = "lead_singer") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_")
    if not slug:
        return fallback
    if not slug[0].isalnum():
        slug = f"m_{slug}"
    return slug[:48]


def _resolve_character_key(
    characters: dict[str, Character],
    requested_id: str,
) -> str | None:
    """Resolve a character key by exact match first, then case-insensitive match."""
    if requested_id in characters:
        return requested_id
    lowered = requested_id.lower()
    for cid in characters:
        if cid.lower() == lowered:
            return cid
    return None


def _prune_removed_characters_from_shots(
    manifest: Manifest,
    removed_ids: set[str],
    next_primary_id: str,
) -> set[str]:
    """Strip ``removed_ids`` from all shots and repair singer-shot primary bindings.

    Returns the set of shot IDs whose character bindings were modified.
    """
    modified_shots: set[str] = set()
    if not removed_ids:
        return modified_shots
    for shot in manifest.shots:
        orig_chars = list(shot.characters) if shot.characters else []
        orig_singers = list(shot.singers) if shot.singers else []
        orig_wardrobes = dict(shot.character_wardrobes) if shot.character_wardrobes else {}
        orig_char = shot.character

        if shot.characters:
            shot.characters = [cid for cid in shot.characters if cid not in removed_ids]
        had_singers = bool(shot.singers)
        if shot.singers:
            shot.singers = [cid for cid in shot.singers if cid not in removed_ids]
        if shot.character_wardrobes:
            shot.character_wardrobes = {
                cid: w for cid, w in shot.character_wardrobes.items() if cid not in removed_ids
            }

        if shot.type.shows_singer:
            if shot.character in removed_ids:
                shot.character = shot.characters[0] if shot.characters else next_primary_id
            if not shot.characters and shot.character:
                shot.characters = [shot.character]
            if had_singers and not shot.singers and shot.character:
                shot.singers = [shot.character]
        elif shot.character in removed_ids:
            shot.character = None

        if (
            (list(shot.characters) if shot.characters else []) != orig_chars
            or (list(shot.singers) if shot.singers else []) != orig_singers
            or (dict(shot.character_wardrobes) if shot.character_wardrobes else {})
            != orig_wardrobes
            or shot.character != orig_char
        ):
            modified_shots.add(shot.id)
    return modified_shots


def _apply_character_roster_update(
    manifest: Manifest,
    entries: list[CharacterEntryUpdate],
) -> tuple[bool, set[str]]:
    """Replace ``manifest.characters`` from validated entries while preserving locked refs.

    Orders the ``is_primary`` entry first so ``manifest.primary_character_id()`` resolves to it,
    syncs ``manifest.character``, and prunes removed character IDs from shot bindings.
    Returns ``(changed, removed_ids)``.
    """
    if not entries:
        return False, set()
    primary_idx = next((i for i, item in enumerate(entries) if item.is_primary), 0)
    ordered = [entries[primary_idx], *(item for i, item in enumerate(entries) if i != primary_idx)]
    legacy_primary = manifest.character if not manifest.characters else None
    legacy_id = (
        _slugify_character_id(legacy_primary.name, fallback="lead_singer")
        if legacy_primary is not None
        else None
    )
    legacy_matched_by_id = bool(
        legacy_id is not None and any(e.id.lower() == legacy_id.lower() for e in ordered)
    )

    updated_chars: dict[str, Character] = {}
    for idx, entry in enumerate(ordered):
        matched_key = _resolve_character_key(manifest.characters, entry.id)
        existing = manifest.characters.get(matched_key) if matched_key is not None else None
        target_key = matched_key if matched_key is not None else entry.id
        if (
            existing is None
            and legacy_primary is not None
            and (
                (legacy_id is not None and entry.id.lower() == legacy_id.lower())
                or (not legacy_matched_by_id and len(ordered) == 1 and idx == 0)
            )
        ):
            existing = legacy_primary
        if existing is not None:
            char = existing.model_copy(
                update={
                    "name": entry.name,
                    "appearance": entry.appearance,
                    "invariants": entry.invariants,
                    "wardrobe": (
                        list(entry.wardrobe) if entry.wardrobe is not None else existing.wardrobe
                    ),
                }
            )
        else:
            char = Character(
                name=entry.name,
                appearance=entry.appearance or f"{entry.name} band/cast member.",
                invariants=entry.invariants,
                wardrobe=list(entry.wardrobe) if entry.wardrobe is not None else [],
            )
        updated_chars[target_key] = char

    next_primary_id = next(iter(updated_chars))
    next_primary = updated_chars[next_primary_id]
    if legacy_primary is not None:
        # Materializing the legacy solo character into ``characters`` under its slug id is not
        # a creative change: compare content only, so an unedited save keeps approvals.
        changed = list(updated_chars.values()) != [legacy_primary]
    else:
        changed = (
            list(updated_chars.items()) != list(manifest.characters.items())
            or next_primary != manifest.character
        )
    removed_ids = set(manifest.characters) - set(updated_chars)
    manifest.characters = updated_chars
    if hasattr(manifest, "primary_character"):
        manifest.primary_character = next_primary_id
    manifest.character = next_primary

    if removed_ids:
        changed = True
        _prune_removed_characters_from_shots(manifest, removed_ids, next_primary_id)
    return changed, removed_ids


@serialized
def upsert_character(
    project_id: str,
    req: CharacterEntryUpdate,
) -> ProjectDetail:
    """Create or update a single band/cast member in ``manifest.characters``."""
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if (
        project.config.mode is ProjectMode.MIX
        or project.config.planning.video_style is VideoStyle.VISUAL
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cast/band members are not used in mix or visual (characterless) projects.",
        )
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before adding or editing band members.",
        )

    with project.edit_manifest() as manifest:
        chars: dict[str, Character] = dict(manifest.characters)
        if not chars and (
            manifest.character.name
            or manifest.character.appearance
            or manifest.character.references
        ):
            # Materialize the legacy solo character so adding a 2nd member preserves their refs.
            legacy_id = _slugify_character_id(manifest.character.name, fallback="lead_singer")
            chars[legacy_id] = manifest.character.model_copy(deep=True)

        matched_key = _resolve_character_key(chars, req.id)
        old_primary_id = next(iter(chars), None)
        previous_char = chars.get(matched_key) if matched_key is not None else None
        if matched_key is not None:
            existing = chars[matched_key]
            updated_char = existing.model_copy(
                update={
                    "name": req.name,
                    "appearance": req.appearance,
                    "invariants": req.invariants,
                    "wardrobe": (
                        list(req.wardrobe) if req.wardrobe is not None else list(existing.wardrobe)
                    ),
                }
            )
            target_key = matched_key
        else:
            if len(chars) >= MAX_ROSTER_MEMBERS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"At most {MAX_ROSTER_MEMBERS} band/cast members can be added "
                        "to a project roster."
                    ),
                )
            updated_char = Character(
                name=req.name,
                appearance=req.appearance or f"{req.name} band/cast member.",
                invariants=req.invariants,
                wardrobe=list(req.wardrobe) if req.wardrobe is not None else [],
            )
            target_key = req.id

        if req.is_primary or not chars:
            ordered_chars: dict[str, Character] = {target_key: updated_char}
            for cid, char in chars.items():
                if cid != target_key:
                    ordered_chars[cid] = char
            manifest.characters = ordered_chars
        else:
            chars[target_key] = updated_char
            manifest.characters = chars

        next_primary_id = next(iter(manifest.characters))
        if hasattr(manifest, "primary_character"):
            manifest.primary_character = next_primary_id
        manifest.character = manifest.characters[next_primary_id]

        # Approved stills/videos of shots rendering this member are stale once their look
        # changes, and shots implicitly bound to the primary change identity on a promotion.
        affected_shots: set[str] = set()
        if previous_char is not None and updated_char != previous_char:
            affected_shots |= _shots_rendering_character(
                manifest,
                target_key,
                include_implicit_primary=target_key in (old_primary_id, next_primary_id),
            )
        if old_primary_id is not None and next_primary_id != old_primary_id:
            affected_shots |= _shots_rendering_character(
                manifest, None, include_implicit_primary=True
            )
        has_any_stills = any(s.still.attempts for s in manifest.shots)

    project.storage.push()
    _invalidate_character_shot_approvals(
        project_id, get_project_row(project_id), affected_shots, has_any_stills=has_any_stills
    )
    return build_project_detail(project_id)


def _shots_rendering_character(
    manifest: Manifest,
    character_id: str | None,
    *,
    include_implicit_primary: bool,
) -> set[str]:
    """IDs of shots that render ``character_id`` (and/or the implicit primary performer)."""
    out: set[str] = set()
    for shot in manifest.shots:
        explicit = character_id is not None and (
            character_id in (shot.characters or [])
            or character_id in (shot.singers or [])
            or shot.character == character_id
        )
        implicit = (
            include_implicit_primary
            and shot.type.shows_singer
            and not shot.characters
            and shot.character is None
        )
        if explicit or implicit:
            out.add(shot.id)
    return out


def _invalidate_character_shot_approvals(
    project_id: str,
    meta: dict[str, Any],
    shot_ids: set[str],
    *,
    has_any_stills: bool,
) -> None:
    """Reset still/video approvals for ``shot_ids`` and rewind the stage like a bible edit."""
    if not shot_ids:
        _save_project_meta(project_id)
        return
    still_approvals = dict(meta["still_approvals"])
    video_approvals = dict(meta["video_approvals"])
    for sid in shot_ids:
        still_approvals[sid] = "pending"
        video_approvals[sid] = "pending"
    next_stage: str = meta["stage"]
    if not has_any_stills:
        next_stage = "prompts_review"
    elif next_stage in ("video_prompts_review", "videos_review", "assembled"):
        next_stage = "stills_review"
    _save_project_meta(
        project_id,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
        prompts_approved=meta["prompts_approved"] if has_any_stills else False,
        video_prompts_approved=False,
        stage=next_stage,
    )


@serialized
def delete_character(
    project_id: str,
    character_id: str,
) -> ProjectDetail:
    """Remove a band/cast member from ``manifest.characters`` and prune shot bindings."""
    meta = get_project_row(project_id)
    clean_id = character_id.strip()
    _require_safe_id(clean_id, "character id")
    project = open_project(project_id)
    if (
        project.config.mode is ProjectMode.MIX
        or project.config.planning.video_style is VideoStyle.VISUAL
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cast/band members are not used in mix or visual (characterless) projects.",
        )
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before editing band members.",
        )

    with project.edit_manifest() as manifest:
        matched_key = _resolve_character_key(manifest.characters, clean_id)
        if matched_key is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Character '{clean_id}' not found in this project.",
            )
        if len(manifest.characters) <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove the last performer from the project.",
            )
        remaining_chars = {
            cid: char for cid, char in manifest.characters.items() if cid != matched_key
        }
        removed_primary = matched_key == next(iter(manifest.characters))
        next_primary_id = next(iter(remaining_chars))
        manifest.characters = remaining_chars
        if hasattr(manifest, "primary_character"):
            manifest.primary_character = next_primary_id
        manifest.character = remaining_chars[next_primary_id]
        modified_shots = _prune_removed_characters_from_shots(
            manifest, {matched_key}, next_primary_id
        )
        if removed_primary:
            # Shots with no explicit cast render the primary, which is now someone else.
            modified_shots |= _shots_rendering_character(
                manifest, None, include_implicit_primary=True
            )
        has_any_stills = any(s.still.attempts for s in manifest.shots)

    project.storage.push()
    _invalidate_character_shot_approvals(
        project_id, meta, modified_shots, has_any_stills=has_any_stills
    )
    return build_project_detail(project_id)


def _supports_plate_style_ref(project: Project) -> bool:
    if "still" not in project.config.comfy.workflows:
        return False
    try:
        tpl = load_templates(project, ["still"]).get("still")
    except MVDError:
        return False
    return bool(tpl is not None and (tpl.accepts("reference_image") or tpl.accepts("set_image")))


@serialized
def generate_set_plates(
    project_id: str,
    *,
    set_name: str | None = None,
    count: int = 2,
    style_ref_path: str | None = None,
    use_style_ref: bool = True,
) -> ProjectDetail:
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    resolved_style_ref: Path | None = None
    if style_ref_path is not None and style_ref_path.strip():
        resolved_style_ref = style_refs.resolve_style_reference(project, style_ref_path)
    elif use_style_ref:
        uploaded_refs = style_refs.list_style_references(project)
        if uploaded_refs and _supports_plate_style_ref(project):
            resolved_style_ref = project.path(uploaded_refs[0])
    op = OperationContext(
        operation="plates",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        metadata={"set_name": set_name, "count": count},
    )
    with (
        _track_live_progress(
            project_id,
            operation="plates",
            label="Generating empty set plates",
            total_items=count,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
        _fresh_candidate_seeds(scoped),
    ):
        provider = _comfy_provider(
            project_id, scoped, demo_mode=meta["demo_mode"], workload="plates"
        )
        plates_kwargs = resolve_stage_kwargs(
            "plates",
            scoped,
            op,
            {
                "set_name": set_name,
                "style_ref": resolved_style_ref,
                "count": count,
                "comfy_provider": provider,
                **_mvd_run_guardrail_kwargs(
                    mvd_api.generate_plates,
                    scoped,
                    cancel_event=cancel_event,
                ),
            },
            target=mvd_api.generate_plates,
        )
        mvd_api.generate_plates(scoped, **plates_kwargs)
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def lock_set_plate(
    project_id: str,
    *,
    image_path: str,
    set_name: str,
) -> ProjectDetail:
    _ = get_project_row(project_id)
    project = open_project(project_id)
    resolved_img = project.path(image_path).resolve()
    plates_root = project.plates_dir.resolve()
    if not resolved_img.is_relative_to(plates_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Plate image path must be inside the project plates directory.",
        )
    if not resolved_img.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Plate candidate not found: {image_path}",
        )
    mvd_api.lock_plate(project, image=resolved_img, set_name=set_name)
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@dataclass(frozen=True)
class _CastingTask:
    kind: Literal["plate", "reference"]
    workload: WorkloadKind
    seed_offset: int
    set_name: str | None = None
    style_ref: Path | None = None
    has_parent_set: bool = False
    character_id: str | None = None
    state_id: str | None = None
    label: str = ""


def _workflow_bindings_exist_local(project: Project, name: str) -> bool:
    rel = project.config.comfy.workflows.get(name)
    if not rel:
        return False
    try:
        return project.path(Path(project.config.comfy.workflows_dir) / rel).is_file()
    except MVDError:
        return False


def _collect_missing_casting_tasks(
    project: Project,
    manifest: Manifest,
    *,
    include_plates: bool,
    include_characters: bool,
) -> list[_CastingTask]:
    tasks: list[_CastingTask] = []
    seed_idx = 0

    if include_plates and manifest.visual_bible.settings:
        existing_plate_stems = {
            Path(p).stem for p in _list_candidate_files(project, project.plates_dir)
        }
        uploaded_refs = style_refs.list_style_references(project)
        resolved_style_ref = (
            project.path(uploaded_refs[0])
            if uploaded_refs and _supports_plate_style_ref(project)
            else None
        )
        for scene in manifest.visual_bible.settings:
            if scene.plate or scene.sheet or scene.panels:
                continue
            slug = mvd_plates.plate_slug(scene.name)
            if any(stem.startswith(f"{slug}_candidate_") for stem in existing_plate_stems):
                continue
            has_valid_parent = False
            if scene.parent_set:
                parent = manifest.visual_bible.find_set(scene.parent_set)
                if parent is not None:
                    has_valid_parent = True
                    parent_ref = parent.plate or (
                        parent.panels.get("wide") if parent.panels else None
                    )
                    if not parent_ref and parent.panels:
                        parent_ref = next(iter(parent.panels.values()), None)
                    parent_exists = False
                    if parent_ref:
                        with suppress(MVDError, OSError, ValueError):
                            parent_exists = project.path(parent_ref).is_file()
                    if not parent_exists:
                        continue
            seed_idx += 1
            tasks.append(
                _CastingTask(
                    kind="plate",
                    workload="plates",
                    seed_offset=seed_idx * 1000,
                    set_name=scene.name,
                    style_ref=resolved_style_ref,
                    has_parent_set=has_valid_parent,
                    label=f"Set plate: {scene.name}",
                )
            )

    if (
        include_characters
        and project.config.planning.video_style is not VideoStyle.VISUAL
        and project.config.mode is not ProjectMode.MIX
    ):
        existing_ref_stems = {
            Path(p).stem for p in _list_candidate_files(project, project.reference_dir)
        }

        def _has_ref_candidates(prefix: str, key: str, is_solo: bool) -> bool:
            if any(stem.startswith(f"{prefix}_candidate_") for stem in existing_ref_stems):
                return True
            return bool(
                is_solo and any(stem.startswith(f"{key}_candidate_") for stem in existing_ref_stems)
            )

        entries: list[tuple[str | None, Character, bool]]
        if manifest.characters:
            entries = [
                (cid, char, len(manifest.characters) == 1)
                for cid, char in manifest.characters.items()
            ]
        else:
            entries = [(None, manifest.character, True)]

        for char_id, char, is_solo in entries:
            if not char.appearance.strip():
                continue
            base_key = char.reference_key(None)
            base_prefix = f"{char_id}_{base_key}" if char_id else base_key
            if char.default_reference is None:
                if _has_ref_candidates(base_prefix, base_key, is_solo):
                    continue
                if char.parent_character:
                    parent_char = manifest.characters.get(char.parent_character)
                    if (
                        parent_char is None
                        or parent_char.default_reference is None
                        or not parent_char.default_reference.sheet
                        or not project.path(parent_char.default_reference.sheet).is_file()
                    ):
                        continue
                seed_idx += 1
                tasks.append(
                    _CastingTask(
                        kind="reference",
                        workload="reference",
                        seed_offset=seed_idx * 1000,
                        character_id=char_id,
                        state_id=None,
                        label=f"Character sheet: {char.name or char_id or 'lead'}",
                    )
                )
            else:
                for w_state in char.wardrobe[1:]:
                    if w_state.id in char.references:
                        continue
                    w_prefix = f"{char_id}_{w_state.id}" if char_id else w_state.id
                    if _has_ref_candidates(w_prefix, w_state.id, is_solo):
                        continue
                    seed_idx += 1
                    tasks.append(
                        _CastingTask(
                            kind="reference",
                            workload="reference",
                            seed_offset=seed_idx * 1000,
                            character_id=char_id,
                            state_id=w_state.id,
                            label=(
                                f"Wardrobe sheet: {char.name or char_id or 'lead'} ({w_state.id})"
                            ),
                        )
                    )

    return tasks


def validate_prepare_all_casting(project_id: str) -> None:
    """Synchronously validate preconditions before launching an async casting job."""
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before preparing cast and set previews.",
        )


def prepare_all_casting(
    project_id: str,
    *,
    include_plates: bool = True,
    include_characters: bool = True,
    count: int = 2,
) -> ProjectDetail:
    """Prepare missing Set Plates and Character/Wardrobe 4-panel sheets concurrently.

    Uses a strict 3-step lock pattern (brief lock read -> unlocked concurrent GPU fan-out ->
    locked atomic merge) so neither ``lock_provider`` nor ``project.run_lock()`` is ever held
    across GPU calls.
    """
    if isinstance(count, bool) or count < 1 or count > 4:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Casting candidate count must be between 1 and 4, got {count!r}.",
        )
    ctx = current_request_context()
    ext = get_extensions()

    # Step 1: Brief locked read to inspect manifest & collect missing plates/characters.
    with ext.lock_provider.acquire(project_id, ctx):
        meta = get_project_row(project_id)
        project = open_project(project_id)
        if not project.state.has_manifest():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Plan the project before preparing cast and set previews.",
            )
        manifest = project.load_manifest()
        manifest_snapshot = manifest.model_copy(deep=True)
        tasks = _collect_missing_casting_tasks(
            project,
            manifest,
            include_plates=include_plates,
            include_characters=include_characters,
        )
        demo_mode = bool(meta["demo_mode"])

    if not tasks:
        _publish_project_event(
            project_id,
            "casting_updated",
            {
                "status": "completed",
                "completed": True,
                "generated_plates": [],
                "generated_references": [],
                "completed_items": 0,
                "total_items": 0,
            },
            ctx,
        )
        return build_project_detail(project_id)

    # Step 2: Unlocked concurrent GPU fan-out across missing Set Plates and Character Sheets.
    plate_task_count = sum(1 for t in tasks if t.kind == "plate")
    ref_task_count = sum(1 for t in tasks if t.kind == "reference")
    op = OperationContext(
        operation="reference" if ref_task_count > 0 else "plates",
        project_id=project_id,
        ctx=ctx,
        demo_mode=demo_mode,
        metadata={
            "prepare_all_casting": True,
            "plate_count": plate_task_count,
            "character_count": ref_task_count,
            "count": count,
        },
    )

    generated_plates: list[str] = []
    generated_references: list[str] = []
    completed_tasks = 0
    total_tasks = len(tasks)

    with (
        _track_live_progress(
            project_id,
            operation="casting",
            label="Preparing cast & set previews",
            total_items=total_tasks,
            count_comfy_jobs=False,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
        _fresh_candidate_seeds(scoped),
    ):
        max_gpu = getattr(scoped.config.retry, "max_gpu_seconds_per_run", None)
        max_wall = getattr(scoped.config.retry, "max_wall_seconds_per_run", None)
        budget = RunBudget(
            scoped.config.retry.max_generations_per_run,
            max_gpu_seconds=(
                float(max_gpu)
                if isinstance(max_gpu, (int, float))
                and not isinstance(max_gpu, bool)
                and math.isfinite(float(max_gpu))
                and float(max_gpu) > 0.0
                else None
            ),
            max_wall_seconds=(
                float(max_wall)
                if isinstance(max_wall, (int, float))
                and not isinstance(max_wall, bool)
                and math.isfinite(float(max_wall))
                and float(max_wall) > 0.0
                else None
            ),
        )
        max_workers = min(max(1, _effective_comfy_max_concurrency(scoped)), total_tasks)
        base_seed = int(scoped.config.seed)

        def _execute_task(task: _CastingTask) -> tuple[Literal["plate", "reference"], list[str]]:
            with use_request_context(ctx), _demo_qc_context(demo_mode):
                if cancel_event.is_set():
                    raise ComfyCancelledError("Cast and set preparation canceled.")
                task_cfg = scoped.config.model_copy(deep=True)
                task_cfg.seed = (base_seed + task.seed_offset) % _CANDIDATE_SEED_LIMIT
                task_cfg.comfy.max_concurrency = 1
                task_project = Project(
                    scoped.root,
                    task_cfg,
                    state=scoped.state,
                    storage=scoped.storage,
                )
                provider = _comfy_provider(
                    project_id,
                    task_project,
                    demo_mode=demo_mode,
                    workload=task.workload,
                )
                with provider.lease(task_project) as comfy:
                    if task.kind == "plate":
                        base_name = (
                            "plates_image"
                            if _workflow_bindings_exist_local(task_project, "plates_image")
                            else "t2i"
                        )
                        needs_still = (task.style_ref is not None) or task.has_parent_set
                        wf_names = [base_name, "still"] if needs_still else [base_name]
                        templates = load_templates(task_project, wf_names)
                        produced_map = mvd_plates.generate_candidates(
                            task_project,
                            manifest_snapshot,
                            comfy,
                            templates,
                            task.set_name,
                            count,
                            style_ref=task.style_ref,
                            cancel_event=cancel_event,
                            budget=budget,
                        )
                        rels = [
                            task_project.rel(p) for paths in produced_map.values() for p in paths
                        ]
                        return ("plate", rels)
                    needs_still = mvd_reference.uses_still_workflow(
                        manifest_snapshot, task.state_id, task.character_id
                    )
                    templates = load_templates(task_project, ["still"] if needs_still else ["t2i"])
                    produced_paths = mvd_reference.generate_candidates(
                        task_project,
                        manifest_snapshot,
                        comfy,
                        templates,
                        task.state_id,
                        count,
                        character_id=task.character_id,
                        cancel_event=cancel_event,
                        budget=budget,
                    )
                    rels = [task_project.rel(p) for p in produced_paths]
                    return ("reference", rels)

        with ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="songfilm-cast"
        ) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, _execute_task, task) for task in tasks
            ]
            first_error: BaseException | None = None
            for fut in as_completed(futures):
                try:
                    kind, rels = fut.result()
                except BaseException as exc:
                    if first_error is None:
                        first_error = exc
                    continue
                if kind == "plate":
                    generated_plates.extend(rels)
                else:
                    generated_references.extend(rels)
                completed_tasks += 1
                _set_live_progress_stage(
                    project_id,
                    label=f"Prepared {completed_tasks}/{total_tasks} cast & set previews",
                    completed_items=completed_tasks,
                    percent=round((completed_tasks / total_tasks) * 100.0, 1),
                )
            if first_error is not None:
                raise first_error

    # Step 3: Brief locked atomic merge & storage push.
    total_generated = len(generated_plates) + len(generated_references)
    with ext.lock_provider.acquire(project_id, ctx):
        fresh_project = open_project(project_id)
        if total_generated > 0:
            with fresh_project.edit_manifest() as latest_manifest:
                latest_manifest.total_generations += total_generated
        else:
            fresh_project.storage.push()
        _save_project_meta(project_id)

    _publish_project_event(
        project_id,
        "casting_updated",
        {
            "status": "completed",
            "completed": True,
            "generated_plates": sorted(generated_plates),
            "generated_references": sorted(generated_references),
            "completed_items": completed_tasks,
            "total_items": total_tasks,
        },
        ctx,
    )
    return build_project_detail(project_id)


@serialized
def generate_prop_sheets(
    project_id: str,
    *,
    prop: str | None = None,
    count: int = 2,
) -> ProjectDetail:
    clean_prop = _require_safe_id(prop.strip(), "prop id") if prop and prop.strip() else None
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before generating prop reference sheets.",
        )
    op = OperationContext(
        operation="plates",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        metadata={"prop": clean_prop, "count": count},
    )
    with (
        _track_live_progress(
            project_id,
            operation="props",
            label="Generating prop reference sheets",
            total_items=count,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
        _fresh_candidate_seeds(scoped),
    ):
        provider = _comfy_provider(
            project_id, scoped, demo_mode=meta["demo_mode"], workload="plates"
        )
        props_kwargs = resolve_stage_kwargs(
            "props",
            scoped,
            op,
            {
                "prop": clean_prop,
                "count": count,
                "comfy_provider": provider,
                **_mvd_run_guardrail_kwargs(
                    mvd_api.generate_props,
                    scoped,
                    cancel_event=cancel_event,
                ),
            },
            target=mvd_api.generate_props,
        )
        mvd_api.generate_props(scoped, **props_kwargs)
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def lock_prop_sheet(
    project_id: str,
    *,
    image_path: str,
    prop: str,
) -> ProjectDetail:
    clean_prop = _require_safe_id(prop.strip(), "prop id")
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before locking a prop sheet.",
        )
    resolved_img = project.path(image_path)
    parts = Path(image_path).parts
    if any(project.root.joinpath(*parts[: i + 1]).is_symlink() for i in range(len(parts))):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Prop image path must not be a symlink.",
        )
    props_root = project.props_dir.resolve()
    if not resolved_img.is_relative_to(props_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Prop image path must be inside the project props directory.",
        )
    if not resolved_img.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Prop candidate not found: {image_path}",
        )
    mvd_api.lock_prop(project, image=resolved_img, prop=clean_prop)
    _save_project_meta(project_id)
    return build_project_detail(project_id)


def lint_project_assets(
    project_id: str,
    *,
    min_shots: int = 3,
    min_sections: int = 2,
) -> AssetCoverageLintOut:
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    if not project.state.has_manifest():
        return AssetCoverageLintOut(findings=[])
    findings = mvd_api.lint_assets(project, min_shots=min_shots, min_sections=min_sections)
    return AssetCoverageLintOut(
        findings=[
            CoverageFindingOut(
                noun=f.noun,
                count=f.count,
                sections=list(f.sections),
                shot_ids=list(f.shot_ids),
                suggested_command=f.suggested_command,
                entity_kind=f.entity_kind,
                declared=f.declared,
                locked=f.locked,
            )
            for f in findings
        ]
    )


def _validate_set_name(set_name: str) -> str:
    if "\x00" in set_name or "/" in set_name or "\\" in set_name or ".." in set_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set name contains invalid path characters.",
        )
    if any(ord(c) < 32 for c in set_name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set name must not contain control characters.",
        )
    cleaned = set_name.strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set name cannot be blank.",
        )
    if len(cleaned) > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set name must be at most 200 characters.",
        )
    return cleaned


@serialized
def generate_set_plate_turnaround(
    project_id: str,
    set_name: str,
    *,
    count: int = 1,
    lock: bool = True,
    inset: float = 0.012,
) -> ProjectDetail:
    clean_set_name = _validate_set_name(set_name)
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before generating a set turnaround.",
        )
    manifest = project.load_manifest()
    scene = manifest.visual_bible.find_set(clean_set_name)
    if scene is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Set '{clean_set_name}' not found in visual bible.",
        )
    if not scene.plate or not project.path(scene.plate).is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Lock a primary set plate for '{scene.name}' before generating a "
                "4-angle turnaround."
            ),
        )

    op = OperationContext(
        operation="plates",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        metadata={"set_name": scene.name, "turnaround": True, "count": count, "lock": lock},
    )
    with (
        _track_live_progress(
            project_id,
            operation="plates",
            label=f"Generating 4-angle turnaround for {scene.name}",
            total_items=count,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
        _fresh_candidate_seeds(scoped),
    ):
        provider = _comfy_provider(
            project_id,
            scoped,
            demo_mode=meta["demo_mode"],
            workload="plates",
        )
        with _demo_qc_context(meta["demo_mode"]):
            turnaround_kwargs = resolve_stage_kwargs(
                "turnaround",
                scoped,
                op,
                {
                    "count": count,
                    "lock": lock,
                    "inset": inset,
                    "comfy_provider": provider,
                    **_mvd_run_guardrail_kwargs(
                        mvd_api.generate_plate_turnaround,
                        scoped,
                        cancel_event=cancel_event,
                    ),
                },
                target=mvd_api.generate_plate_turnaround,
                positional_count=2,
            )
            mvd_api.generate_plate_turnaround(scoped, scene.name, **turnaround_kwargs)
        scoped.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def edit_set_plate(
    project_id: str,
    set_name: str,
    instruction: str,
    *,
    angle: str | None = None,
    count: int = 1,
    lock: bool = True,
) -> ProjectDetail:
    """Edit a locked set plate (or turnaround angle panel) in place via image-edit."""
    clean_set_name = _validate_set_name(set_name)
    ctx = current_request_context()
    meta = get_project_row(project_id)
    clean_instruction = instruction.strip()
    if not clean_instruction:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Edit instruction is required.",
        )
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before editing a set plate.",
        )
    manifest = project.load_manifest()
    scene = manifest.visual_bible.find_set(clean_set_name)
    if scene is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Set '{clean_set_name}' not found in visual bible.",
        )
    if angle is not None:
        source_rel = scene.panels.get(angle)
        if not source_rel or not project.path(source_rel).is_file():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"No locked '{angle}' turnaround panel exists for set '{scene.name}'.",
            )
    elif not scene.plate or not project.path(scene.plate).is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Lock a primary set plate for '{scene.name}' before editing it in place.",
        )

    op = OperationContext(
        operation="plates",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        metadata={
            "set_name": scene.name,
            "in_place_edit": True,
            "angle": angle,
            "count": count,
            "lock": lock,
        },
    )
    with (
        _track_live_progress(
            project_id,
            operation="plates",
            label=f"Editing plate in place for {scene.name}",
            total_items=count,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
        _fresh_candidate_seeds(scoped),
    ):
        provider = _comfy_provider(
            project_id,
            scoped,
            demo_mode=meta["demo_mode"],
            workload="plates",
        )
        with _demo_qc_context(meta["demo_mode"]):
            edit_kwargs = resolve_stage_kwargs(
                "plate_edit",
                scoped,
                op,
                {
                    "angle": angle,
                    "count": count,
                    "lock": lock,
                    "comfy_provider": provider,
                    **_mvd_run_guardrail_kwargs(
                        mvd_api.edit_plate,
                        scoped,
                        cancel_event=cancel_event,
                    ),
                },
                target=mvd_api.edit_plate,
                positional_count=3,
            )
            mvd_api.edit_plate(scoped, scene.name, clean_instruction, **edit_kwargs)
        scoped.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


_MAX_AUTO_WARDROBE_SHEETS = 6


def _missing_secondary_wardrobe_states(
    manifest: Manifest,
    *,
    shot_ids: Sequence[str] | None = None,
) -> list[tuple[str | None, str]]:
    """Return declared non-base wardrobe states used in target singer shots lacking a sheet."""
    target_ids = set(shot_ids) if shot_ids else None
    seen: set[tuple[str | None, str]] = set()
    missing: list[tuple[str | None, str]] = []

    def _maybe_add(char_id: str | None, char: Any, state_id: str | None) -> None:
        if not state_id:
            return
        wardrobe_ids = getattr(char, "wardrobe_ids", ())
        if not wardrobe_ids or state_id == wardrobe_ids[0] or state_id not in wardrobe_ids:
            return
        if getattr(char, "default_reference", None) is None:
            return
        refs = getattr(char, "references", {}) or {}
        if state_id in refs:
            return
        key = (char_id, state_id)
        if key not in seen:
            seen.add(key)
            missing.append(key)

    for shot in manifest.shots:
        if target_ids is not None and shot.id not in target_ids:
            continue
        if not shot.type.shows_singer:
            continue
        if manifest.characters:
            for char_id, char, state_id in manifest.visible_characters(shot):
                _maybe_add(char_id, char, state_id)
        else:
            _maybe_add(None, manifest.character, shot.wardrobe)
    return missing


def _ensure_reference_if_needed(
    project: Project,
    provider: ComfyEndpointProvider | None,
    skip_preflight: bool,
    *,
    shot_ids: Sequence[str] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Auto-lock base and used secondary wardrobe sheets when ``skip_preflight`` is True."""
    if not skip_preflight:
        return
    manifest = project.load_manifest()
    if not any(s.type.shows_singer for s in manifest.shots):
        return
    templates = load_templates(project, ["still"])
    if not templates["still"].accepts("reference_image"):
        return
    ref_guardrails = _mvd_run_guardrail_kwargs(
        mvd_api.generate_reference_candidates,
        project,
        cancel_event=cancel_event,
    )
    with _close_reference_audit_judge(_build_reference_audit_judge(project)) as audit_judge:
        auto_count = 2 if audit_judge is not None else 1
        written_sidecars: list[Path] = []

        def _pick_and_lock(
            candidates: Sequence[Path],
            *,
            char_id: str | None = None,
            state_id: str | None = None,
        ) -> bool:
            if not candidates:
                return False
            chosen = candidates[0]
            if audit_judge is not None:
                best, _, _ = _audit_reference_candidates(
                    project,
                    manifest,
                    candidates,
                    character_id=char_id,
                    state_id=state_id,
                    judge=audit_judge,
                    attempts=1,
                    written_sidecars=written_sidecars,
                )
                if best is not None:
                    chosen = best
            lock_kw: dict[str, Any] = {}
            if char_id is not None:
                lock_kw["character"] = char_id
            if state_id is not None:
                lock_kw["state"] = state_id
            mvd_api.lock_reference(project, chosen, **lock_kw)
            with suppress(MVDError):
                ref_manifest = project.load_manifest()
                _, char_obj, key, _ = mvd_reference.target_state(ref_manifest, state_id, char_id)
                locked_ref = char_obj.references.get(key)
                if locked_ref and locked_ref.sheet:
                    copied_sc = _copy_reference_qc_sidecar(
                        project, chosen, project.path(locked_ref.sheet)
                    )
                    if copied_sc is not None:
                        written_sidecars.append(copied_sc)
            return True

        locked_any = False
        if manifest.characters:
            for char_id, char in manifest.characters.items():
                if char.default_reference is None:
                    candidates = mvd_api.generate_reference_candidates(
                        project,
                        character=char_id,
                        count=auto_count,
                        comfy_provider=provider,
                        **ref_guardrails,
                    )
                    if _pick_and_lock(candidates, char_id=char_id):
                        locked_any = True
        elif manifest.character.default_reference is None:
            candidates = mvd_api.generate_reference_candidates(
                project, count=auto_count, comfy_provider=provider, **ref_guardrails
            )
            if _pick_and_lock(candidates):
                locked_any = True

        if locked_any:
            manifest = project.load_manifest()

        # Auto-generate missing secondary wardrobe-state sheets used by singer shots so
        # multi-wardrobe scenes condition on the matching outfit instead of the base costume.
        for target_char_id, state_id in _missing_secondary_wardrobe_states(
            manifest, shot_ids=shot_ids
        )[:_MAX_AUTO_WARDROBE_SHEETS]:
            try:
                ref_kwargs: dict[str, Any] = {
                    "state": state_id,
                    "count": auto_count,
                    "comfy_provider": provider,
                    **ref_guardrails,
                }
                if target_char_id is not None:
                    ref_kwargs["character"] = target_char_id
                candidates = mvd_api.generate_reference_candidates(project, **ref_kwargs)
                _pick_and_lock(candidates, char_id=target_char_id, state_id=state_id)
            except ConfigError as exc:
                logger.warning(
                    "Skipping auto wardrobe sheet for character=%s state=%s: %s",
                    target_char_id or "primary",
                    state_id,
                    exc,
                )
        if written_sidecars:
            _push_storage_paths(project, written_sidecars)


def _require_known_shots(project: Project, shot_ids: list[str] | None) -> None:
    """404 for unknown shot ids instead of a silent no-op that still resets stage/approvals."""
    if not shot_ids:
        return
    known = {s.id for s in project.load_manifest().shots}
    unknown = sorted(set(shot_ids) - known)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shot(s) not found in manifest: {', '.join(unknown)}.",
        )


def _require_known_chapters(
    manifest: Manifest,
    chapters: list[str] | None,
) -> list[str] | None:
    """Validate chapter IDs against a mix-mode manifest."""
    if not chapters:
        return None
    for cid in chapters:
        _require_safe_id(cid, "chapter id")
    if manifest.mode is not ProjectMode.MIX:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chapter targeting is only supported on mix-mode projects.",
        )
    known = {ch.id for ch in manifest.chapters}
    unknown = sorted(set(chapters) - known)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chapter(s) not found in manifest: {', '.join(unknown)}.",
        )
    return chapters


def _preserve_stage_after_still_mutation(
    current_stage: str,
    current_video_prompts_approved: bool,
    manifest: Manifest | None,
) -> tuple[str, bool]:
    """Keep Stage 4 unlocked when clips already exist, stepping stale assembly back."""
    has_videos = bool(manifest is not None and any(bool(s.video.attempts) for s in manifest.shots))
    if current_stage == "assembled":
        return "videos_review", current_video_prompts_approved
    if current_stage == "videos_review":
        return "videos_review", current_video_prompts_approved
    if current_stage == "video_prompts_review" and has_videos:
        return "video_prompts_review", current_video_prompts_approved
    if (
        has_videos
        and current_video_prompts_approved
        and current_stage in ("stills_review", "prompts_review", "inputs")
    ):
        return "videos_review", True
    return "stills_review", False


def _unmatched_section_marker_labels(
    markers: Sequence[SectionMarkerItem],
    analysis: Analysis | None,
    lyrics_text: str,
) -> list[str]:
    """Return marker labels that do not match any lyric ``[Section]`` run."""
    if not markers:
        return []
    # Prefer current lyrics_text (which may have been edited without re-running analyze)
    # and fall back to analysis.lyric_lines only when lyrics_text is empty or unparseable.
    lines: list[Any] = []
    parsed_from_text = False
    if lyrics_text.strip():
        parse_fn = getattr(mvd_audio_lyrics, "parse_lyrics", None)
        if callable(parse_fn):
            with suppress(Exception):
                lines = list(parse_fn(lyrics_text))
                parsed_from_text = True
    if not parsed_from_text and analysis is not None and analysis.lyric_lines:
        lines = list(analysis.lyric_lines)
    report_fn = getattr(mvd_audio_lyrics, "apply_section_marker_overrides_with_report", None)
    if callable(report_fn):
        duration = (
            float(analysis.duration) if (analysis is not None and analysis.duration > 0) else 0.0
        )
        _, unmatched = report_fn(
            lines,
            [(m.label, m.start, m.end) for m in markers],
            duration,
        )
        return list(unmatched)
    return []


@serialized
def update_project_section_markers(
    project_id: str,
    section_markers: Sequence[SectionMarkerItem],
) -> ProjectDetail:
    """Persist user-supplied section start/end overrides and refresh analysis.json if present."""
    _ = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "section_markers"},
        current_request_context(),
    )
    project = open_project(project_id)
    from mvdirector import config as mvd_config

    marker_cls = getattr(mvd_config, "SectionMarkerOverride", None)
    if marker_cls is None or not hasattr(project.config.music, "section_markers"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Section marker overrides are not supported by the installed mvdirector version."
            ),
        )

    def _norm_marker_label(raw: str) -> str:
        return " ".join(raw.split()).casefold()

    prev_markers = list(getattr(project.config.music, "section_markers", []) or [])
    prev_counts = Counter(_norm_marker_label(m.label) for m in prev_markers)
    normalized_markers = [
        marker_cls(label=m.label, start=m.start, end=m.end) for m in section_markers
    ]
    new_counts = Counter(_norm_marker_label(m.label) for m in normalized_markers)
    removed_override = any(prev_counts[k] > new_counts[k] for k in prev_counts)

    if not normalized_markers and not prev_markers:
        # Clearing markers that were never set is a no-op: invalidating here would delete a
        # perfectly good analysis.json and force a full re-analysis on an idle save.
        return build_project_detail(project_id)

    project.config.music.section_markers = normalized_markers
    _write_project_config(project.root, project.config)

    if removed_override:
        # Removing (or emptying) an override must restore automatic timing, which only a fresh
        # analyze can recompute; the in-place re-timing below cannot undo earlier overrides.
        _invalidate_analysis_artifacts(project)
    else:
        # Immediately apply marker overrides to existing analysis if present so the user sees
        # updated timings right away before re-planning. If inputs/lyrics.txt has been edited
        # since analysis.json was generated (so section headers/line counts no longer match),
        # invalidate the stale analysis instead of leaving a split-brain preview.
        analysis_path = project.root / "analysis.json"
        invalidated_stale_analysis = False
        existing_analysis: Analysis | None = None
        try:
            existing_analysis = _load_analysis_safe(project)
        except MVDError:
            existing_analysis = None
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Could not load existing analysis for section marker overrides in project %s (%s)",
                _sanitize_log_value(project_id),
                _sanitize_log_value(exc),
            )
        if existing_analysis is not None:
            lyrics_rel = project.config.inputs.lyrics
            lyrics_file = (
                _resolve_project_file_no_symlink(project, lyrics_rel) if lyrics_rel else None
            )
            raw_lyrics = _read_optional_text(lyrics_file) or ""
            if _invalidate_analysis_if_lyrics_stale(
                project,
                raw_lyrics,
                existing_analysis=existing_analysis,
                skip_if_untouched_empty=True,
            ):
                invalidated_stale_analysis = True
                existing_analysis = None
        if existing_analysis is not None:
            try:
                report_fn = getattr(
                    mvd_audio_lyrics, "apply_section_marker_overrides_with_report", None
                )
                apply_fn = getattr(mvd_audio_lyrics, "apply_section_marker_overrides", None)
                updated_lines: Any = None
                if callable(report_fn) and existing_analysis.lyric_lines:
                    updated_lines, _ = report_fn(
                        existing_analysis.lyric_lines,
                        [(m.label, m.start, m.end) for m in normalized_markers],
                        existing_analysis.duration,
                    )
                elif callable(apply_fn) and existing_analysis.lyric_lines:
                    updated_lines = apply_fn(
                        existing_analysis.lyric_lines,
                        [(m.label, m.start, m.end) for m in normalized_markers],
                        existing_analysis.duration,
                    )
                if updated_lines is not None and updated_lines != existing_analysis.lyric_lines:
                    # Clear pre-edit alignment warnings that may no longer agree with
                    # manually overridden section timings until the next analyze run.
                    updated_analysis = existing_analysis.model_copy(
                        update={
                            "lyric_lines": updated_lines,
                            "alignment_warnings": [],
                        }
                    )
                    save_analysis = getattr(project.state, "save_analysis", None)
                    if callable(save_analysis):
                        save_analysis(updated_analysis)
                    if (
                        (
                            not callable(save_analysis)
                            or not isinstance(project.state, LocalStateStore)
                        )
                        and not analysis_path.is_symlink()
                        and not analysis_path.is_dir()
                    ):
                        atomic_write(analysis_path, updated_analysis.model_dump_json(indent=2))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Could not apply section marker overrides to existing analysis for project "
                    "%s (%s)",
                    _sanitize_log_value(project_id),
                    _sanitize_log_value(exc),
                )
        if not invalidated_stale_analysis:
            _safe_unlink_file(project.root / _ANALYSIS_FINGERPRINT_FILE)
            _delete_remote_objects(project, [_ANALYSIS_FINGERPRINT_FILE])
    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


def generate_project_stills(
    project_id: str,
    *,
    shot_ids: list[str] | None = None,
    chapter_id: str | None = None,
    chapters: list[str] | None = None,
    skip_preflight: bool = True,
    draft: bool = False,
    pending_only: bool = False,
) -> ProjectDetail:
    ctx = current_request_context()
    meta = get_project_row(project_id)
    if not meta["prompts_approved"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Approve the shot prompts before generating stills.",
        )
    if shot_ids:
        for sid in shot_ids:
            _require_safe_id(sid, "shot id")
    if chapter_id is not None:
        _require_safe_id(chapter_id, "chapter id")

    project = open_project(project_id)
    manifest = project.load_manifest()
    _require_known_shots(project, shot_ids)
    validated_chapters = _require_known_chapters(manifest, chapters)
    effective_shot_ids = list(shot_ids) if shot_ids is not None else None
    effective_chapters = validated_chapters or ([chapter_id] if chapter_id else None)
    if pending_only:
        if effective_shot_ids is not None:
            effective_shot_ids = [
                sid
                for sid in effective_shot_ids
                if manifest.shot(sid).still.status is AssetStatus.PENDING
            ]
        elif effective_chapters is not None:
            chapter_shot_ids = manifest.shots_for_chapters(effective_chapters)
            effective_shot_ids = [
                sid
                for sid in chapter_shot_ids
                if manifest.shot(sid).still.status is AssetStatus.PENDING
            ]
            effective_chapters = None
        else:
            effective_shot_ids = [
                s.id for s in manifest.shots if s.still.status is AssetStatus.PENDING
            ]
        if not effective_shot_ids:
            return build_project_detail(project_id)

    before_still_attempts = {s.id: len(s.still.attempts) for s in manifest.shots}
    events: list[dict[str, Any]] = []

    def _observer(ev: RunEvent) -> None:
        ev_dict = asdict(ev)
        events.append(ev_dict)
        _publish_run_event(project_id, ev_dict, ctx)

    op = OperationContext(
        operation="stills",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        shot_ids=tuple(effective_shot_ids) if effective_shot_ids else None,
        draft=draft,
    )
    claimed_still_ids = (
        effective_shot_ids
        if effective_shot_ids is not None
        else (manifest.shots_for_chapters(effective_chapters) if effective_chapters else None)
    )
    if effective_shot_ids:
        total_target_stills = len(effective_shot_ids)
    else:
        scoped_shots = (
            [manifest.shot(sid) for sid in claimed_still_ids]
            if claimed_still_ids is not None
            else manifest.shots
        )
        pending_stills_count = sum(1 for s in scoped_shots if s.still.status is AssetStatus.PENDING)
        total_target_stills = (
            pending_stills_count if pending_stills_count > 0 else len(scoped_shots)
        )
    with (
        _claim_render_targets(project_id, claimed_still_ids),
        _track_live_progress(
            project_id,
            operation="stills",
            label="Generating storyboard stills",
            total_items=total_target_stills,
            shot_id=(
                claimed_still_ids[0] if claimed_still_ids and len(claimed_still_ids) == 1 else None
            ),
            shot_ids=claimed_still_ids or None,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
    ):
        if scoped.config.mode is not ProjectMode.MIX:
            ref_provider = _comfy_provider(
                project_id, scoped, demo_mode=meta["demo_mode"], workload="reference"
            )
            _ensure_reference_if_needed(
                scoped,
                ref_provider,
                skip_preflight=skip_preflight,
                shot_ids=effective_shot_ids,
                cancel_event=cancel_event,
            )
        provider = _comfy_provider(
            project_id,
            scoped,
            demo_mode=meta["demo_mode"],
            workload="still",
            shot_ids=claimed_still_ids,
        )
        with _demo_qc_context(meta["demo_mode"]):
            stills_kwargs = resolve_stage_kwargs(
                "stills",
                scoped,
                op,
                {
                    "shots": effective_shot_ids,
                    "chapters": effective_chapters,
                    "skip_preflight": skip_preflight,
                    "draft": draft,
                    "observer": _observer,
                    "comfy_provider": provider,
                    "max_concurrency": _effective_comfy_max_concurrency(scoped),
                    **_mvd_run_guardrail_kwargs(
                        mvd_api.generate,
                        scoped,
                        cancel_event=cancel_event,
                        lock_free=True,
                    ),
                },
                target=mvd_api.generate,
                positional_count=2,
            )
            try:
                result = mvd_api.generate(scoped, [AssetKind.STILL], **stills_kwargs)
            except Exception:
                merged_ok = False
                with (
                    suppress(Exception),
                    get_extensions().lock_provider.acquire(project_id, ctx),
                ):
                    partial_manifest = scoped.load_manifest()
                    fresh_meta = get_project_row(project_id)
                    partial_still_approvals = dict(fresh_meta["still_approvals"])
                    partial_video_approvals = dict(fresh_meta["video_approvals"])
                    partial_still_updates: dict[str, str] = {}
                    partial_video_updates: dict[str, str] = {}
                    claimed_still_set = (
                        set(claimed_still_ids) if claimed_still_ids is not None else None
                    )
                    any_regenerated = False
                    for shot in partial_manifest.shots:
                        if claimed_still_set is not None and shot.id not in claimed_still_set:
                            continue
                        regenerated = len(shot.still.attempts) > before_still_attempts.get(
                            shot.id, 0
                        )
                        if regenerated:
                            any_regenerated = True
                        if regenerated or shot.id not in partial_still_approvals:
                            partial_still_approvals[shot.id] = "pending"
                            partial_video_approvals[shot.id] = "pending"
                            partial_still_updates[shot.id] = "pending"
                            partial_video_updates[shot.id] = "pending"
                    next_stage, next_vpa = (
                        _preserve_stage_after_still_mutation(
                            fresh_meta["stage"],
                            bool(fresh_meta["video_prompts_approved"]),
                            partial_manifest,
                        )
                        if any_regenerated
                        else (fresh_meta["stage"], bool(fresh_meta["video_prompts_approved"]))
                    )
                    _merge_project_approvals_or_save(
                        project_id,
                        stage=next_stage,
                        video_prompts_approved=next_vpa,
                        still_updates=partial_still_updates or None,
                        video_updates=partial_video_updates or None,
                        still_approvals_full=partial_still_approvals,
                        video_approvals_full=partial_video_approvals,
                        last_events=events[-100:],
                    )
                    merged_ok = True
                if merged_ok:
                    with suppress(Exception):
                        _push_cancelled_shot_storage(scoped, claimed_still_ids)
                raise

    with get_extensions().lock_provider.acquire(project_id, ctx):
        fresh_meta = get_project_row(project_id)
        still_approvals = dict(fresh_meta["still_approvals"])
        video_approvals = dict(fresh_meta["video_approvals"])
        still_updates: dict[str, str] = {}
        video_updates: dict[str, str] = {}
        claimed_still_set = set(claimed_still_ids) if claimed_still_ids is not None else None
        any_regenerated = False
        for shot in result.manifest.shots:
            if claimed_still_set is not None and shot.id not in claimed_still_set:
                continue
            regenerated = len(shot.still.attempts) > before_still_attempts.get(shot.id, 0)
            if regenerated:
                any_regenerated = True
            if regenerated or shot.id not in still_approvals:
                still_approvals[shot.id] = "pending"
                video_approvals[shot.id] = "pending"
                still_updates[shot.id] = "pending"
                video_updates[shot.id] = "pending"

        next_stage, next_vpa = (
            _preserve_stage_after_still_mutation(
                fresh_meta["stage"],
                bool(fresh_meta["video_prompts_approved"]),
                result.manifest,
            )
            if any_regenerated or fresh_meta["stage"] in ("inputs", "prompts_review")
            else (fresh_meta["stage"], bool(fresh_meta["video_prompts_approved"]))
        )
        _merge_project_approvals_or_save(
            project_id,
            stage=next_stage,
            video_prompts_approved=next_vpa,
            still_updates=still_updates or None,
            video_updates=video_updates or None,
            still_approvals_full=still_approvals,
            video_approvals_full=video_approvals,
            last_events=events[-100:],
        )
    return build_project_detail(project_id)


def _push_cancelled_shot_storage(scoped: Project, shot_ids: str | Sequence[str] | None) -> None:
    """Push only target shot(s)' recorded asset paths when targeted push is supported."""
    push_paths_fn = getattr(scoped.storage, "push_paths", None)
    if callable(push_paths_fn):
        if shot_ids is None:
            scoped.storage.push()
            return
        ids_list = [shot_ids] if isinstance(shot_ids, str) else list(shot_ids)
        if not ids_list:
            return
        try:
            manifest = scoped.load_manifest()
        except Exception:  # noqa: BLE001
            return
        rel_paths: list[str] = []
        seen: set[str] = set()
        for sid in ids_list:
            try:
                shot_obj = manifest.shot(sid)
            except KeyError:
                continue
            for asset in (shot_obj.still, shot_obj.video):
                for att in asset.attempts:
                    if att.path and att.path not in seen:
                        seen.add(att.path)
                        rel_paths.append(att.path)
                if asset.upscaled_path and asset.upscaled_path not in seen:
                    seen.add(asset.upscaled_path)
                    rel_paths.append(asset.upscaled_path)
        if rel_paths:
            pushed = push_paths_fn(rel_paths)
            if pushed is False:
                scoped.storage.push()
        return
    scoped.storage.push()


def _resolve_interactive_redo_attempts(project: Project, *, regenerate_now: bool) -> int | None:
    if not regenerate_now:
        return None
    raw_interactive = getattr(project.config.retry, "interactive_redo_attempts", 2)
    if isinstance(raw_interactive, int) and not isinstance(raw_interactive, bool):
        return max(1, int(raw_interactive))
    return 2


def _fast_reject_shot_in_manifest(
    project: Project,
    manifest: Manifest,
    shot_id: str,
    note: str,
    target: AssetKind,
    *,
    attempts: int | None,
) -> None:
    """Apply ``review_policy.reject`` and preserve human-review prompt-outcome telemetry."""
    from mvdirector.review import policy as review_policy

    record: Any = None
    append_fn: Any = None
    try:
        try:
            from mvdirector.planning.compiled import (
                append_prompt_outcome,
                build_human_review_outcome_record,
            )

            record = build_human_review_outcome_record(
                manifest.shot(shot_id), target, decision="rejected", note=note
            )
            append_fn = append_prompt_outcome
        except ImportError:
            pass
        review_policy.reject(
            manifest,
            shot_id,
            note,
            target,
            project.config,
            attempts=attempts,
        )
    except (KeyError, ValueError) as exc:
        raise MVDError(str(exc)) from exc
    if record is not None and callable(append_fn):
        append_fn(project.root, record)


@contextmanager
def _edit_manifest_metadata(
    project: Project, *, lock_wait_seconds: float = 10.0
) -> Iterator[Manifest]:
    """Edit and persist manifest JSON under ``run_lock`` without pushing media assets."""
    edit_meta_fn = getattr(project, "edit_manifest_metadata", None)
    if callable(edit_meta_fn):
        with edit_meta_fn(lock_wait_seconds=lock_wait_seconds) as manifest:
            yield manifest
        return
    acquire_lock_fn = getattr(project, "acquire_run_lock", None)
    load_fn = getattr(project, "load_manifest", None)
    save_state_fn = getattr(getattr(project, "state", None), "save_manifest", None)
    if callable(acquire_lock_fn) and callable(load_fn) and callable(save_state_fn):
        with acquire_lock_fn(wait_seconds=lock_wait_seconds):
            manifest = load_fn()
            yield manifest
            from mvdirector.models import utc_now

            manifest.updated_at = utc_now()
            save_state_fn(manifest)
        return
    with project.edit_manifest() as manifest:
        yield manifest


def _apply_fast_shot_patch(
    project: Project,
    shot_updates: Mapping[str, Mapping[str, Any]],
    *,
    added_escalated: Sequence[str] = (),
) -> None:
    """Persist shot-scoped updates via ``merge_shot_updates`` with graceful version fallback."""
    if not shot_updates and not added_escalated:
        return
    params = inspect.signature(project.merge_shot_updates).parameters
    supports_escalated = "add_escalated_types" in params
    supports_return_manifest = "return_manifest" in params
    if added_escalated and not supports_escalated:
        if shot_updates:
            kwargs: dict[str, Any] = {"push_assets": False}
            if supports_return_manifest:
                kwargs["return_manifest"] = False
            cast(Any, project.merge_shot_updates)(shot_updates, **kwargs)
        with project.acquire_run_lock(wait_seconds=10.0):
            editable = project.load_manifest()
            mutated = False
            for raw_stype in added_escalated:
                stype = ShotType(raw_stype)
                if stype not in editable.escalated_types:
                    editable.escalated_types.append(stype)
                    mutated = True
            if mutated:
                project.save_manifest(editable)
        return
    merge_kwargs: dict[str, Any] = {"push_assets": False}
    if supports_return_manifest:
        merge_kwargs["return_manifest"] = False
    if added_escalated:
        merge_kwargs["add_escalated_types"] = list(added_escalated)
    cast(Any, project.merge_shot_updates)(shot_updates, **merge_kwargs)


def review_project_still(
    project_id: str,
    shot_id: str,
    *,
    decision: str,
    note: str = "",
    prompt_override: str | None = None,
    regenerate_now: bool = True,
    clear_director_note: bool = False,
    rejection_reason: str | None = None,
) -> ProjectDetail:
    _require_safe_id(shot_id, "shot id")
    ctx = current_request_context()
    if decision != "approve" and regenerate_now:
        _ensure_no_render_conflict(project_id, [shot_id])
    with get_extensions().lock_provider.acquire(project_id, ctx):
        meta = get_project_row(project_id)
        project = open_project(project_id)
        manifest = project.load_manifest()
        try:
            shot = manifest.shot(shot_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shot '{shot_id}' not found.",
            ) from exc

        still_approvals = dict(meta["still_approvals"])
        video_approvals = dict(meta["video_approvals"])
        video_prompts_approved: bool = meta["video_prompts_approved"]
        events: list[dict[str, Any]] = list(meta["last_events"])
        stills_only = uses_stills_only(manifest, project.config)

        if decision == "approve":
            if shot.still.selected is None or shot.still.status not in (
                AssetStatus.PASSED,
                AssetStatus.EXHAUSTED,
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Shot '{shot_id}' does not have a passing or reviewable still to approve."
                    ),
                )
            did_backfill, still_approvals, video_approvals = backfill_manifest_approval_schema(
                project,
                manifest,
                still_approvals,
                video_approvals,
                video_approval_timestamps=_video_approval_timestamps_from_meta(meta),
            )
            if did_backfill:
                manifest = project.load_manifest()
                shot = manifest.shot(shot_id)
            if stills_only:
                mvd_api.approve(project, [shot_id])
                still_approvals[shot_id] = "approved"
                video_approvals[shot_id] = "approved"
            else:
                if shot.still.status is AssetStatus.EXHAUSTED:
                    mvd_api.approve(project, [shot_id], still=True)
                else:
                    _mark_stills_reviewer_approved(project, [shot_id])
                still_approvals[shot_id] = "approved"
            updated_manifest = project.load_manifest()
            stills_only = uses_stills_only(updated_manifest, project.config)
            eff_stills, _ = resolve_effective_approvals(
                updated_manifest, project.config, still_approvals, video_approvals
            )
            all_stills_approved = bool(updated_manifest.shots) and all(
                eff_stills.get(s.id) == "approved" for s in updated_manifest.shots
            )
            if stills_only and all_stills_approved:
                video_prompts_approved = True
            next_stage = (
                ("videos_review" if stills_only else "video_prompts_review")
                if all_stills_approved and meta["stage"] == "stills_review"
                else meta["stage"]
            )
            still_updates_map = dict(still_approvals) if did_backfill else {shot_id: "approved"}
            video_updates_map = (
                dict(video_approvals)
                if did_backfill
                else ({shot_id: "approved"} if stills_only else None)
            )
            _merge_project_approvals_or_save(
                project_id,
                stage=next_stage,
                video_prompts_approved=video_prompts_approved,
                still_updates=still_updates_map,
                video_updates=video_updates_map,
                still_approvals_full=still_approvals,
                video_approvals_full=video_approvals,
                last_events=events,
            )
            return build_project_detail(project_id)

        interactive_attempts = _resolve_interactive_redo_attempts(
            project, regenerate_now=regenerate_now
        )
        supports_attempts = "attempts" in inspect.signature(mvd_api.reject).parameters
        use_fast_patch = (
            callable(getattr(getattr(project, "state", None), "patch_shots", None))
            and mvd_api.reject is _ORIG_MVD_REJECT
        )
        if use_fast_patch:
            from mvdirector.project import compute_shot_field_diff

            before_dump = manifest.shot(shot_id).model_dump(mode="json")
            before_escalated = set(manifest.escalated_types)
            _fast_reject_shot_in_manifest(
                project,
                manifest,
                shot_id,
                note.strip() or "Regenerate still per reviewer request.",
                AssetKind.STILL,
                attempts=interactive_attempts,
            )
            added_escalated = [
                t.value for t in manifest.escalated_types if t not in before_escalated
            ]
            target_shot = manifest.shot(shot_id)
            target_shot.still.prompt_override = None
            target_shot.still.retry_override = None
            prev_review_type = target_shot.type
            has_prompt_override = bool(prompt_override is not None and prompt_override.strip())
            override_had_mentions = False
            if has_prompt_override and prompt_override is not None:
                raw_still_override = prompt_override.strip()
                cleaned_still_override, ov_changed = _resolve_character_mentions_for_shot(
                    manifest,
                    target_shot,
                    raw_still_override,
                    video_style=project.config.planning.video_style,
                    mode=project.config.mode,
                )
                override_had_mentions = ov_changed or (cleaned_still_override != raw_still_override)
                update_shot_spec(target_shot, still_scene=cleaned_still_override)
                if clear_director_note or not note.strip():
                    target_shot.still.director_note = None
            if note.strip() and "@" in note:
                cleaned_note, _ = _resolve_character_mentions_for_shot(
                    manifest,
                    target_shot,
                    note.strip(),
                    video_style=project.config.planning.video_style,
                    mode=project.config.mode,
                    append_only=True,
                    strip_only=override_had_mentions or clear_director_note,
                )
                if target_shot.still.director_note:
                    target_shot.still.director_note = cleaned_note
                target_shot.review.note = cleaned_note
            if target_shot.type != prev_review_type:
                _prune_retry_override(target_shot.video, clear_camera_move=True)
                _prune_retry_override(
                    target_shot.still, clear_framing=True, clear_face_visibility=True
                )
            diff = compute_shot_field_diff(before_dump, target_shot.model_dump(mode="json"))
            _apply_fast_shot_patch(
                project,
                {shot_id: diff} if diff else {},
                added_escalated=added_escalated,
            )
        else:
            reject_kwargs: dict[str, Any] = {"target": AssetKind.STILL}
            if supports_attempts and interactive_attempts is not None:
                reject_kwargs["attempts"] = interactive_attempts
            mvd_api.reject(
                project,
                shot_id,
                note.strip() or "Regenerate still per reviewer request.",
                **reject_kwargs,
            )
            with project.edit_manifest() as editable:
                target_shot = editable.shot(shot_id)
                if not supports_attempts and interactive_attempts is not None:
                    target_shot.still.attempts_allowed = (
                        len(target_shot.still.attempts) + interactive_attempts
                    )
                target_shot.still.prompt_override = None
                target_shot.still.retry_override = None
                prev_review_type = target_shot.type
                has_prompt_override = bool(prompt_override is not None and prompt_override.strip())
                override_had_mentions = False
                if has_prompt_override and prompt_override is not None:
                    raw_still_override = prompt_override.strip()
                    cleaned_still_override, ov_changed = _resolve_character_mentions_for_shot(
                        editable,
                        target_shot,
                        raw_still_override,
                        video_style=project.config.planning.video_style,
                        mode=project.config.mode,
                    )
                    override_had_mentions = ov_changed or (
                        cleaned_still_override != raw_still_override
                    )
                    update_shot_spec(target_shot, still_scene=cleaned_still_override)
                    if clear_director_note or not note.strip():
                        target_shot.still.director_note = None
                if note.strip() and "@" in note:
                    cleaned_note, _ = _resolve_character_mentions_for_shot(
                        editable,
                        target_shot,
                        note.strip(),
                        video_style=project.config.planning.video_style,
                        mode=project.config.mode,
                        append_only=True,
                        strip_only=override_had_mentions or clear_director_note,
                    )
                    if target_shot.still.director_note:
                        target_shot.still.director_note = cleaned_note
                    target_shot.review.note = cleaned_note
                if target_shot.type != prev_review_type:
                    _prune_retry_override(target_shot.video, clear_camera_move=True)
                    _prune_retry_override(
                        target_shot.still, clear_framing=True, clear_face_visibility=True
                    )
        still_approvals[shot_id] = "rejected"
        video_approvals[shot_id] = "pending"
        rejected_stage, video_prompts_approved = (
            _preserve_stage_after_still_mutation(
                meta["stage"],
                bool(meta["video_prompts_approved"]),
                manifest,
            )
            if meta["stage"] in ("video_prompts_review", "videos_review", "assembled")
            else (meta["stage"], False)
        )
        # Persist rejection metadata before regenerating so a GPU/ComfyUI failure cannot leave
        # SQLite showing stale "approved" flags while manifest.json is already PENDING.
        _merge_project_approvals_or_save(
            project_id,
            stage=rejected_stage,
            video_prompts_approved=video_prompts_approved,
            still_updates={shot_id: "rejected"},
            video_updates={shot_id: "pending"},
            still_approvals_full=still_approvals,
            video_approvals_full=video_approvals,
        )
        if rejection_reason:
            _emit_shot_rejection_prompt_events(
                project_id,
                manifest,
                target="still",
                reasons_by_shot={shot_id: rejection_reason},
            )
        if not regenerate_now:
            return build_project_detail(project_id)
        before_redo_attempts = len(project.load_manifest().shot(shot_id).still.attempts)

    new_events: list[dict[str, Any]] = []

    def _still_redo_observer(ev: RunEvent) -> None:
        ev_dict = asdict(ev)
        new_events.append(ev_dict)
        _publish_run_event(project_id, ev_dict, ctx)

    op = OperationContext(
        operation="stills",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        shot_ids=(shot_id,),
        metadata={"redo": True},
    )
    with (
        _claim_render_targets(project_id, [shot_id]),
        _track_live_progress(
            project_id,
            operation="review_still",
            label=f"Regenerating still {shot_id}",
            total_items=1,
            shot_id=shot_id,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
    ):
        try:
            ref_provider = _comfy_provider(
                project_id, scoped, demo_mode=meta["demo_mode"], workload="reference"
            )
            _ensure_reference_if_needed(
                scoped, ref_provider, skip_preflight=True, cancel_event=cancel_event
            )
            provider = _comfy_provider(
                project_id,
                scoped,
                demo_mode=meta["demo_mode"],
                workload="still",
                shot_ids=[shot_id],
            )
            with _demo_qc_context(meta["demo_mode"]):
                redo_still_kwargs = resolve_stage_kwargs(
                    "stills",
                    scoped,
                    op,
                    {
                        "shots": [shot_id],
                        "skip_preflight": True,
                        "observer": _still_redo_observer,
                        "comfy_provider": provider,
                        "max_concurrency": ENFORCED_COMFY_MAX_CONCURRENCY,
                        **_mvd_run_guardrail_kwargs(
                            mvd_api.generate,
                            scoped,
                            cancel_event=cancel_event,
                            lock_free=True,
                        ),
                    },
                    target=mvd_api.generate,
                    positional_count=2,
                )
                mvd_api.generate(scoped, [AssetKind.STILL], **redo_still_kwargs)
        except Exception:
            merged_ok = False
            with suppress(Exception), get_extensions().lock_provider.acquire(project_id, ctx):
                partial_manifest = scoped.load_manifest()
                partial_shot = partial_manifest.shot(shot_id)
                fresh_meta = get_project_row(project_id)
                cancel_still = dict(fresh_meta["still_approvals"])
                cancel_video = dict(fresh_meta["video_approvals"])
                cancel_still_upd: dict[str, str] = {}
                if len(partial_shot.still.attempts) > before_redo_attempts:
                    cancel_still[shot_id] = "pending"
                    cancel_still_upd[shot_id] = "pending"
                err_stage, err_vpa = (
                    _preserve_stage_after_still_mutation(
                        fresh_meta["stage"],
                        bool(fresh_meta["video_prompts_approved"]),
                        partial_manifest,
                    )
                    if fresh_meta["stage"] in ("video_prompts_review", "videos_review", "assembled")
                    else (fresh_meta["stage"], False)
                )
                _merge_project_approvals_or_save(
                    project_id,
                    stage=err_stage,
                    video_prompts_approved=err_vpa,
                    still_updates=cancel_still_upd or None,
                    video_updates=None,
                    still_approvals_full=cancel_still,
                    video_approvals_full=cancel_video,
                    last_events=new_events[-100:] if new_events else events,
                )
                merged_ok = True
            if merged_ok:
                with suppress(Exception):
                    _push_cancelled_shot_storage(scoped, shot_id)
            raise

    with get_extensions().lock_provider.acquire(project_id, ctx):
        fresh_meta = get_project_row(project_id)
        final_manifest = project.load_manifest()
        final_still = dict(fresh_meta["still_approvals"])
        final_video = dict(fresh_meta["video_approvals"])
        final_still[shot_id] = "pending"
        final_video[shot_id] = "pending"
        next_stage, next_vpa = (
            _preserve_stage_after_still_mutation(
                fresh_meta["stage"],
                bool(fresh_meta["video_prompts_approved"]),
                final_manifest,
            )
            if fresh_meta["stage"] in ("video_prompts_review", "videos_review", "assembled")
            else (fresh_meta["stage"], False)
        )
        _merge_project_approvals_or_save(
            project_id,
            stage=next_stage,
            video_prompts_approved=next_vpa,
            still_updates={shot_id: "pending"},
            video_updates={shot_id: "pending"},
            still_approvals_full=final_still,
            video_approvals_full=final_video,
            last_events=new_events[-100:],
        )
    return build_project_detail(project_id)


_STILL_CHOICES_FILE = ".songfilm_still_choices.json"


def _read_still_choices(project: Project) -> dict[str, str]:
    """Shot id -> when a reviewer picked its still by hand (see ``choose_project_take``)."""
    path = project.root / _STILL_CHOICES_FILE
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}


def _record_still_choice(project: Project, shot_id: str) -> None:
    choices = _read_still_choices(project)
    choices[shot_id] = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        atomic_write(project.root / _STILL_CHOICES_FILE, json.dumps(choices, indent=2))
    except (MVDError, OSError) as exc:
        logger.debug(
            "Could not record still choice for %s: %s",
            _sanitize_log_value(shot_id),
            _sanitize_log_value(exc),
        )


def _clear_still_choices(project: Project) -> None:
    """Remove persisted manual still choice timestamps locally and remotely on a fresh re-plan."""
    with suppress(OSError):
        (project.root / _STILL_CHOICES_FILE).unlink(missing_ok=True)
    _delete_remote_objects(project, [_STILL_CHOICES_FILE])


@serialized
def choose_project_take(project_id: str, shot_id: str, *, kind: str, attempt: int) -> ProjectDetail:
    """Use one of a shot's earlier takes, including one QC rejected, instead of the current one.

    Every take stays on disk with its QC report, so this costs no rendering. A take that failed
    QC is marked as accepted by the reviewer. Choosing a different still sends the shot's clip
    back to pending, since the clip is rendered from the still. The chosen take still needs the
    usual approval.
    """
    _require_safe_id(shot_id, "shot id")
    if kind not in ("still", "video"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="kind must be still or video."
        )
    with _claim_render_targets(project_id, [shot_id]):
        meta = get_project_row(project_id)
        project = open_project(project_id)
        still_approvals = dict(meta["still_approvals"])
        video_approvals = dict(meta["video_approvals"])
        still_updates: dict[str, str] = {}
        video_updates: dict[str, str] = {}
        changed = False

        def _apply_take_selection(manifest_obj: Manifest) -> None:
            nonlocal changed
            try:
                shot = manifest_obj.shot(shot_id)
            except KeyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail=f"Shot '{shot_id}' not found."
                ) from exc
            state = shot.still if kind == "still" else shot.video
            take = next((a for a in state.attempts if a.number == attempt), None)
            if take is None or not take.path:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Shot '{shot_id}' has no {kind} take #{attempt}.",
                )
            root = project.root.resolve()
            file = project.path(take.path).resolve()
            if not file.is_relative_to(root) or not file.is_file():
                raise HTTPException(
                    status_code=status.HTTP_410_GONE,
                    detail=f"Take #{attempt} of {shot_id} is no longer on disk.",
                )
            current = state.active_attempt()
            if (
                current is None
                or current.number != attempt
                or state.status is not AssetStatus.PASSED
            ):
                changed = True
                state.selected_attempt = attempt
                state.status = AssetStatus.PASSED
                _clear_asset_approval_metadata(state)
                state.accepted_by_reviewer = not (take.qc is not None and take.qc.passed)
                if hasattr(state, "reviewer_reset"):
                    state.reviewer_reset = False
                state.upscaled_path = None
                state.upscaled_from_attempt = None
                state.clear_pending_overrides()
                latest_num = max((a.number for a in state.attempts), default=attempt)
                if attempt != latest_num or take.strategy is RetryStrategy.INITIAL:
                    state.prompt_override = None
                    state.retry_override = None
                # A new pick needs approving again; keep why the shot was flagged for review.
                shot.review = Review(required=shot.review.required, reasons=shot.review.reasons)
                if kind == "still":
                    shot.still_restarts = 0
                    still_approvals[shot_id] = "pending"
                    still_updates[shot_id] = "pending"
                    if shot.video.attempts or shot.video.status is not AssetStatus.PENDING:
                        reset_kwargs: dict[str, Any] = {}
                        if _mvd_target_accepts(shot.video.reset, "supersede"):
                            reset_kwargs["supersede"] = True
                        if _mvd_target_accepts(shot.video.reset, "reviewer_reset"):
                            reset_kwargs["reviewer_reset"] = True
                        shot.video.reset(
                            _video_attempt_budget(project.config, shot.start), **reset_kwargs
                        )
                    video_approvals[shot_id] = "pending"
                    video_updates[shot_id] = "pending"
                else:
                    video_approvals[shot_id] = "pending"
                    video_updates[shot_id] = "pending"

        use_fast_patch = callable(getattr(getattr(project, "state", None), "patch_shots", None))
        if use_fast_patch:
            from mvdirector.project import compute_shot_field_diff

            manifest = project.load_manifest()
            try:
                before_dump = manifest.shot(shot_id).model_dump(mode="json")
            except KeyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail=f"Shot '{shot_id}' not found."
                ) from exc
            _apply_take_selection(manifest)
            if changed:
                diff = compute_shot_field_diff(
                    before_dump, manifest.shot(shot_id).model_dump(mode="json")
                )
                if diff:
                    _apply_fast_shot_patch(project, {shot_id: diff})
        else:
            with project.edit_manifest() as manifest:
                _apply_take_selection(manifest)
        if not changed:
            return build_project_detail(project_id)
        if kind == "still":
            _record_still_choice(project, shot_id)
            push_paths_fn = getattr(project.storage, "push_paths", None)
            if use_fast_patch and callable(push_paths_fn):
                if push_paths_fn([_STILL_CHOICES_FILE]) is False:
                    project.storage.push()
            elif use_fast_patch and callable(getattr(project.storage, "push_file", None)):
                _push_storage_files_best_effort(project, [_STILL_CHOICES_FILE])
            else:
                project.storage.push()
            if meta["stage"] in ("video_prompts_review", "videos_review", "assembled"):
                next_stage, video_prompts_approved = _preserve_stage_after_still_mutation(
                    meta["stage"],
                    bool(meta["video_prompts_approved"]),
                    manifest,
                )
            else:
                next_stage = meta["stage"]
                video_prompts_approved = False
        else:
            next_stage = "videos_review" if meta["stage"] == "assembled" else meta["stage"]
            video_prompts_approved = bool(meta["video_prompts_approved"])
        _merge_project_approvals_or_save(
            project_id,
            stage=next_stage,
            video_prompts_approved=video_prompts_approved,
            still_updates=still_updates or None,
            video_updates=video_updates or None,
            still_approvals_full=still_approvals,
            video_approvals_full=video_approvals,
        )
        return build_project_detail(project_id)


def _select_new_still_attempt_if_needed(
    project: Project,
    shot_id: str,
    before_max_attempt_num: int,
) -> bool:
    """Default to a newly generated still attempt without clobbering concurrent disjoint shots."""
    from mvdirector.project import compute_shot_field_diff

    editable = project.load_manifest()
    shot = editable.shot(shot_id)
    newest_new = next(
        (
            attempt
            for attempt in reversed(shot.still.attempts)
            if attempt.number > before_max_attempt_num and attempt.path
        ),
        None,
    )
    if newest_new is None:
        return False
    selected_num = shot.still.selected_attempt
    if selected_num is None or selected_num <= before_max_attempt_num:
        before_dump = shot.model_dump(mode="json")
        shot.still.selected_attempt = newest_new.number
        shot.still.accepted_by_reviewer = False
        if hasattr(shot.still, "reviewer_approved"):
            cast(Any, shot.still).reviewer_approved = False
        diff = compute_shot_field_diff(before_dump, shot.model_dump(mode="json"))
        if diff:
            _apply_fast_shot_patch(project, {shot_id: diff})
            if not callable(getattr(getattr(project, "state", None), "patch_shots", None)):
                project.storage.push()
            return True
    return False


def repair_project_still(
    project_id: str,
    shot_id: str,
    *,
    instruction: str = "",
    prompt_override: str | None = None,
    attempts: int | None = None,
    draft: bool = False,
    explicit_type: ShotType | None = None,
) -> ProjectDetail:
    _require_safe_id(shot_id, "shot id")
    _ensure_no_render_conflict(project_id, [shot_id])
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project and generate a still before repairing it.",
        )
    manifest = project.load_manifest()
    try:
        shot = manifest.shot(shot_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shot '{shot_id}' not found.",
        ) from exc

    before_attempts = len(shot.still.attempts)
    before_max_attempt_num = max((a.number for a in shot.still.attempts), default=0)
    if shot.still.active_attempt() is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Shot '{shot_id}' does not have a generated still to repair.",
        )

    events: list[dict[str, Any]] = []

    def _repair_observer(ev: RunEvent) -> None:
        ev_dict = asdict(ev)
        events.append(ev_dict)
        _publish_run_event(project_id, ev_dict, ctx)

    op = OperationContext(
        operation="stills",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        shot_ids=(shot_id,),
        draft=draft,
        metadata={"repair": True},
    )
    cleaned_instruction = instruction.strip()
    cleaned_override = (
        prompt_override.strip() if prompt_override is not None and prompt_override.strip() else None
    )
    with (
        _claim_render_targets(project_id, [shot_id]),
        _track_live_progress(
            project_id,
            operation="repair_still",
            label=f"Repairing still {shot_id}",
            total_items=1,
            shot_id=shot_id,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
    ):
        before_mention_dump: dict[str, Any] | None = None
        mention_patched = False
        has_mention_candidate = (
            bool(manifest.characters)
            or (manifest.character is not None and bool((manifest.character.name or "").strip()))
        ) and (
            ("@" in cleaned_instruction)
            or (cleaned_override is not None and "@" in cleaned_override)
        )
        if has_mention_candidate:
            latest_manifest = scoped.load_manifest()
            target_for_mentions = latest_manifest.shot(shot_id)
            before_mention_dump = target_for_mentions.model_dump(mode="json")
            before_type_for_mentions = target_for_mentions.type
            before_chars = (
                set(target_for_mentions.characters)
                if before_type_for_mentions.shows_singer
                else set()
            )
            bindings_changed = False
            override_had_mentions = False
            if cleaned_override is not None and "@" in cleaned_override:
                before_ov_text = cleaned_override
                cleaned_override, ov_changed = _resolve_character_mentions_for_shot(
                    latest_manifest,
                    target_for_mentions,
                    cleaned_override,
                    video_style=scoped.config.planning.video_style,
                    mode=scoped.config.mode,
                    explicit_type=explicit_type,
                )
                override_had_mentions = ov_changed or (cleaned_override != before_ov_text)
                bindings_changed = bindings_changed or ov_changed
            if "@" in cleaned_instruction:
                # Inpaint instructions refine an existing still, so append newly tagged
                # performers rather than dropping existing cast on the shot. When
                # prompt_override already replaced cast via @mentions, only strip @ from
                # instruction so phrasing like "Replace @Devon with @Nadia" cannot re-add Devon.
                cleaned_instruction, inst_changed = _resolve_character_mentions_for_shot(
                    latest_manifest,
                    target_for_mentions,
                    cleaned_instruction,
                    video_style=scoped.config.planning.video_style,
                    mode=scoped.config.mode,
                    explicit_type=explicit_type,
                    append_only=True,
                    strip_only=override_had_mentions,
                )
                bindings_changed = bindings_changed or inst_changed
                from mvdirector.review.policy import MAX_REVIEW_NOTE_CHARS

                if len(cleaned_instruction) > MAX_REVIEW_NOTE_CHARS:
                    cleaned_instruction = cleaned_instruction[:MAX_REVIEW_NOTE_CHARS].rstrip(
                        " ,;:-"
                    )
            if target_for_mentions.type != before_type_for_mentions:
                _prune_retry_override(target_for_mentions.video, clear_camera_move=True)
                bindings_changed = True
            newly_added = [cid for cid in target_for_mentions.characters if cid not in before_chars]
            solo_promoted = (
                not latest_manifest.characters
                and latest_manifest.character is not None
                and before_type_for_mentions is ShotType.BROLL
                and target_for_mentions.type.shows_singer
            )
            if (newly_added and latest_manifest.characters) or solo_promoted:
                from mvdirector.planning.renderer import _condense_appearance_anchor
                from mvdirector.review.policy import MAX_REVIEW_NOTE_CHARS

                trait_parts: list[str] = []
                detail_targets: list[tuple[str, Any, str | None]] = []
                if newly_added and latest_manifest.characters:
                    for cid in newly_added:
                        char_obj = latest_manifest.characters.get(cid)
                        if char_obj is not None:
                            cname = (char_obj.name or cid).strip() or cid
                            w_id = (
                                target_for_mentions.character_wardrobes.get(cid)
                                or target_for_mentions.wardrobe
                            )
                            detail_targets.append((cname, char_obj, w_id))
                elif solo_promoted and latest_manifest.character is not None:
                    cname = (latest_manifest.character.name or "").strip() or "performer"
                    detail_targets.append(
                        (cname, latest_manifest.character, target_for_mentions.wardrobe)
                    )
                for cname, char_obj, w_id in detail_targets:
                    app_text = (
                        _condense_appearance_anchor(char_obj.appearance, max_words=12)
                        if char_obj.appearance
                        else ""
                    )
                    w_desc = ""
                    if char_obj.wardrobe:
                        matched_w = next(
                            (
                                w.description
                                for w in char_obj.wardrobe
                                if w.id == w_id and w.description
                            ),
                            None,
                        )
                        raw_w = matched_w or (char_obj.wardrobe[0].description or "")
                        w_desc = _condense_appearance_anchor(raw_w, max_words=10) if raw_w else ""
                    bits = [b for b in (app_text, f"wearing {w_desc}" if w_desc else "") if b]
                    if bits:
                        trait_parts.append(f"{cname}: {', '.join(bits)}")
                if trait_parts:
                    suffix_prefix = " (Character details: "
                    suffix_close = ")"
                    avail = (
                        MAX_REVIEW_NOTE_CHARS
                        - len(cleaned_instruction)
                        - len(suffix_prefix)
                        - len(suffix_close)
                    )
                    if avail > 0:
                        joined_traits = "; ".join(trait_parts)
                        if len(joined_traits) > avail:
                            joined_traits = joined_traits[:avail].rstrip(" ,;:-")
                        if joined_traits:
                            cleaned_instruction = (
                                f"{cleaned_instruction}{suffix_prefix}{joined_traits}{suffix_close}"
                            )
            if bindings_changed:
                from mvdirector.project import compute_shot_field_diff

                mention_diff = compute_shot_field_diff(
                    before_mention_dump, target_for_mentions.model_dump(mode="json")
                )
                if mention_diff:
                    _apply_fast_shot_patch(scoped, {shot_id: mention_diff})
                    mention_patched = True
        try:
            provider = _comfy_provider(
                project_id,
                scoped,
                demo_mode=meta["demo_mode"],
                workload="still",
                shot_ids=[shot_id],
            )
            with _demo_qc_context(meta["demo_mode"]):
                repair_kwargs = resolve_stage_kwargs(
                    "repair_still",
                    scoped,
                    op,
                    {
                        "instruction": cleaned_instruction,
                        "prompt_override": cleaned_override,
                        "attempts": attempts,
                        "draft": draft,
                        "observer": _repair_observer,
                        "comfy_provider": provider,
                        "max_concurrency": ENFORCED_COMFY_MAX_CONCURRENCY,
                        **_mvd_run_guardrail_kwargs(
                            mvd_api.repair_still,
                            scoped,
                            cancel_event=cancel_event,
                            lock_free=True,
                        ),
                    },
                    target=mvd_api.repair_still,
                    positional_count=2,
                )
                result = mvd_api.repair_still(scoped, shot_id, **repair_kwargs)
        except Exception:
            merged_ok = False
            with (
                suppress(Exception),
                get_extensions().lock_provider.acquire(project_id, ctx),
            ):
                partial_manifest = scoped.load_manifest()
                partial_shot = partial_manifest.shot(shot_id)
                partial_repaired = len(partial_shot.still.attempts) > before_attempts
                if partial_repaired:
                    _select_new_still_attempt_if_needed(scoped, shot_id, before_max_attempt_num)
                elif mention_patched and before_mention_dump is not None:
                    from mvdirector.project import compute_shot_field_diff

                    revert_diff = compute_shot_field_diff(
                        partial_shot.model_dump(mode="json"), before_mention_dump
                    )
                    if revert_diff:
                        _apply_fast_shot_patch(scoped, {shot_id: revert_diff})
                fresh_meta = get_project_row(project_id)
                cancel_still_approvals = dict(fresh_meta["still_approvals"])
                cancel_video_approvals = dict(fresh_meta["video_approvals"])
                cancel_video_prompts_approved: bool = fresh_meta["video_prompts_approved"]
                cancel_stage: str = fresh_meta["stage"]
                if partial_repaired:
                    cancel_still_approvals[shot_id] = "pending"
                    cancel_video_approvals[shot_id] = "pending"
                    if cancel_stage in ("video_prompts_review", "videos_review", "assembled"):
                        cancel_stage, cancel_video_prompts_approved = (
                            _preserve_stage_after_still_mutation(
                                cancel_stage,
                                cancel_video_prompts_approved,
                                partial_manifest,
                            )
                        )
                    else:
                        cancel_video_prompts_approved = False
                _merge_project_approvals_or_save(
                    project_id,
                    stage=cancel_stage,
                    video_prompts_approved=cancel_video_prompts_approved,
                    still_updates={shot_id: "pending"} if partial_repaired else None,
                    video_updates={shot_id: "pending"} if partial_repaired else None,
                    still_approvals_full=cancel_still_approvals,
                    video_approvals_full=cancel_video_approvals,
                    last_events=events[-100:] if events else fresh_meta["last_events"],
                )
                merged_ok = True
            if merged_ok:
                with suppress(Exception):
                    _push_cancelled_shot_storage(scoped, shot_id)
            raise

    repaired_shot = result.manifest.shot(shot_id)
    repaired = len(repaired_shot.still.attempts) > before_attempts
    with get_extensions().lock_provider.acquire(project_id, ctx):
        if repaired:
            _select_new_still_attempt_if_needed(
                open_project(project_id), shot_id, before_max_attempt_num
            )
        elif mention_patched and before_mention_dump is not None:
            from mvdirector.project import compute_shot_field_diff

            revert_proj = open_project(project_id)
            cur_shot = revert_proj.load_manifest().shot(shot_id)
            revert_diff = compute_shot_field_diff(
                cur_shot.model_dump(mode="json"), before_mention_dump
            )
            if revert_diff:
                _apply_fast_shot_patch(revert_proj, {shot_id: revert_diff})
                with suppress(Exception):
                    revert_proj.storage.push()
        fresh_meta = get_project_row(project_id)
        still_approvals = dict(fresh_meta["still_approvals"])
        video_approvals = dict(fresh_meta["video_approvals"])
        video_prompts_approved: bool = fresh_meta["video_prompts_approved"]
        next_stage: str = fresh_meta["stage"]
        if repaired:
            still_approvals[shot_id] = "pending"
            video_approvals[shot_id] = "pending"
            if next_stage in ("video_prompts_review", "videos_review", "assembled"):
                next_stage, video_prompts_approved = _preserve_stage_after_still_mutation(
                    next_stage,
                    video_prompts_approved,
                    result.manifest,
                )
            else:
                video_prompts_approved = False

        _merge_project_approvals_or_save(
            project_id,
            stage=next_stage,
            video_prompts_approved=video_prompts_approved,
            still_updates={shot_id: "pending"} if repaired else None,
            video_updates={shot_id: "pending"} if repaired else None,
            still_approvals_full=still_approvals,
            video_approvals_full=video_approvals,
            last_events=events[-100:] if events else fresh_meta["last_events"],
        )
    if not repaired and result.budget_message:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=redact_data_paths(result.budget_message),
        )
    return build_project_detail(project_id)


@serialized
def generate_project_draft_grid(
    project_id: str,
    req: GenerateDraftGridRequest,
) -> ProjectDetail:
    ctx = current_request_context()
    meta = get_project_row(project_id)
    if req.apply_to_shots and req.mode != "sheet" and not meta["prompts_approved"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Approve the shot prompts before generating draft grid shots.",
        )
    if req.shots:
        for sid in req.shots:
            _require_safe_id(sid, "shot id")

    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before generating a storyboard contact sheet.",
        )
    manifest = project.load_manifest()
    _require_known_shots(project, req.shots)
    before_still_attempts = {s.id: len(s.still.attempts) for s in manifest.shots}
    before_video_attempts = {s.id: len(s.video.attempts) for s in manifest.shots}

    op_kind: Literal["stills", "videos"] = "stills" if req.mode in ("sheet", "stills") else "videos"
    workload: WorkloadKind = "still" if req.mode in ("sheet", "stills") else "video"
    op = OperationContext(
        operation=op_kind,
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        shot_ids=tuple(req.shots) if req.shots else None,
        draft=req.draft,
        metadata={
            "draft_grid": True,
            "mode": req.mode,
            "layout": req.layout,
            "section": req.section,
        },
    )
    total_items = len(req.shots) if req.shots else max(1, len(manifest.shots))
    with (
        _track_live_progress(
            project_id,
            operation=op_kind,
            label="Generating storyboard contact sheet",
            total_items=total_items,
            shot_id=req.shots[0] if req.shots and len(req.shots) == 1 else None,
            shot_ids=req.shots or None,
            count_comfy_jobs=True,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
    ):
        provider = _comfy_provider(
            project_id,
            scoped,
            demo_mode=meta["demo_mode"],
            workload=workload,
            shot_ids=req.shots,
            shot_class="draft" if req.draft else None,
        )
        with _demo_qc_context(meta["demo_mode"]):
            grid_kwargs = resolve_stage_kwargs(
                "draft_grid",
                scoped,
                op,
                {
                    "section": req.section,
                    "shots": req.shots,
                    "layout": req.layout,
                    "mode": req.mode,
                    "draft": req.draft,
                    "overwrite": req.overwrite,
                    "apply_to_shots": req.apply_to_shots,
                    "run_qc": req.run_qc,
                    "comfy_provider": provider,
                    **_mvd_run_guardrail_kwargs(
                        mvd_api.generate_draft_grid,
                        scoped,
                        cancel_event=cancel_event,
                    ),
                },
                target=mvd_api.generate_draft_grid,
            )
            try:
                mvd_api.generate_draft_grid(scoped, **grid_kwargs)
            except Exception:
                with suppress(Exception):
                    scoped.storage.push()
                with suppress(Exception):
                    partial_manifest = scoped.load_manifest()
                    cancel_still_approvals = dict(meta["still_approvals"])
                    cancel_video_approvals = dict(meta["video_approvals"])
                    cancel_video_prompts_approved: bool = meta["video_prompts_approved"]
                    cancel_stage: str = meta["stage"]
                    if req.apply_to_shots and req.mode != "sheet":
                        partial_stills_added = False
                        partial_videos_added = False
                        for s in partial_manifest.shots:
                            if len(s.still.attempts) > before_still_attempts.get(s.id, 0):
                                cancel_still_approvals[s.id] = "pending"
                                cancel_video_approvals[s.id] = "pending"
                                partial_stills_added = True
                            if len(s.video.attempts) > before_video_attempts.get(s.id, 0):
                                cancel_video_approvals[s.id] = "pending"
                                partial_videos_added = True
                        if partial_stills_added:
                            cancel_stage, cancel_video_prompts_approved = (
                                _preserve_stage_after_still_mutation(
                                    cancel_stage,
                                    cancel_video_prompts_approved,
                                    partial_manifest,
                                )
                            )
                        elif partial_videos_added:
                            cancel_stage = "videos_review"
                    _save_project_meta(
                        project_id,
                        stage=cancel_stage,
                        video_prompts_approved=cancel_video_prompts_approved,
                        still_approvals=cancel_still_approvals,
                        video_approvals=cancel_video_approvals,
                    )
                raise
        scoped.storage.push()

    updated_manifest = project.load_manifest()
    still_approvals = dict(meta["still_approvals"])
    video_approvals = dict(meta["video_approvals"])
    video_prompts_approved: bool = meta["video_prompts_approved"]
    next_stage: str = meta["stage"]

    if req.apply_to_shots and req.mode != "sheet":
        any_stills_added = False
        any_videos_added = False
        for shot in updated_manifest.shots:
            if len(shot.still.attempts) > before_still_attempts.get(shot.id, 0):
                still_approvals[shot.id] = "pending"
                video_approvals[shot.id] = "pending"
                any_stills_added = True
            if len(shot.video.attempts) > before_video_attempts.get(shot.id, 0):
                video_approvals[shot.id] = "pending"
                any_videos_added = True
        if any_stills_added:
            next_stage, video_prompts_approved = _preserve_stage_after_still_mutation(
                next_stage,
                video_prompts_approved,
                updated_manifest,
            )
        elif any_videos_added:
            next_stage = "videos_review"

    _save_project_meta(
        project_id,
        stage=next_stage,
        video_prompts_approved=video_prompts_approved,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
    )
    return build_project_detail(project_id)


@serialized
def approve_all_stills(
    project_id: str,
    *,
    chapters: list[str] | None = None,
) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id)
    manifest = project.load_manifest()
    validated_chapters = _require_known_chapters(manifest, chapters)

    if validated_chapters:
        target_id_set = set(manifest.shots_for_chapters(validated_chapters))
        target_shots = [s for s in manifest.shots if s.id in target_id_set]
    else:
        target_shots = list(manifest.shots)
        target_id_set = {s.id for s in target_shots}

    if not any(s.still.attempts for s in target_shots):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Generate stills first before approving them.",
        )

    still_approvals = dict(meta["still_approvals"])
    video_approvals = dict(meta["video_approvals"])
    did_backfill, still_approvals, video_approvals = backfill_manifest_approval_schema(
        project,
        manifest,
        still_approvals,
        video_approvals,
        video_approval_timestamps=_video_approval_timestamps_from_meta(meta),
    )
    if did_backfill:
        manifest = project.load_manifest()
        target_shots = [s for s in manifest.shots if s.id in target_id_set]
    stills_only = uses_stills_only(manifest, project.config)

    exhausted_ids = [
        s.id
        for s in target_shots
        if s.still.status is AssetStatus.EXHAUSTED and s.still.selected is not None
    ]
    if exhausted_ids:
        mvd_api.approve(project, exhausted_ids, still=True)

    manifest = project.load_manifest()
    approved_ids: list[str] = []
    for shot in manifest.shots:
        if (
            shot.id in target_id_set
            and shot.still.status is AssetStatus.PASSED
            and shot.still.selected is not None
        ):
            still_approvals[shot.id] = "approved"
            approved_ids.append(shot.id)
            if stills_only:
                video_approvals[shot.id] = "approved"

    if stills_only and approved_ids:
        mvd_api.approve(project, approved_ids)
    elif approved_ids:
        _mark_stills_reviewer_approved(project, approved_ids)

    updated_manifest = project.load_manifest()
    eff_stills, _ = resolve_effective_approvals(
        updated_manifest, project.config, still_approvals, video_approvals
    )
    all_approved = bool(updated_manifest.shots) and all(
        eff_stills.get(s.id) == "approved" for s in updated_manifest.shots
    )
    video_prompts_approved = (
        True if (stills_only and all_approved) else bool(meta["video_prompts_approved"])
    )
    current_stage = str(meta["stage"])
    if all_approved:
        next_stage = (
            ("videos_review" if stills_only else "video_prompts_review")
            if current_stage in ("inputs", "prompts_review", "stills_review")
            else current_stage
        )
    else:
        next_stage = (
            "stills_review"
            if current_stage in ("inputs", "prompts_review", "stills_review")
            else current_stage
        )
    _save_project_meta(
        project_id,
        stage=next_stage,
        video_prompts_approved=video_prompts_approved,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
    )
    return build_project_detail(project_id)


@serialized
def approve_video_prompts(project_id: str) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id)
    manifest = project.load_manifest()
    eff_stills, _ = resolve_effective_approvals(
        manifest, project.config, meta["still_approvals"], meta["video_approvals"]
    )

    if not all(eff_stills.get(s.id) == "approved" for s in manifest.shots):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="All shot stills must be reviewed and approved before approving video prompts.",
        )
    _save_project_meta(
        project_id,
        stage="videos_review",
        video_prompts_approved=True,
    )
    return build_project_detail(project_id)


def _select_canary_video_shot(
    manifest: Manifest,
    *,
    still_approvals: Mapping[str, str],
    chapter_filter: Sequence[str] | None = None,
) -> Shot | None:
    """Pick 1 representative hero shot for a canary video test."""
    allowed_chapters = set(chapter_filter) if chapter_filter else None
    candidates = [
        shot
        for shot in manifest.shots
        if allowed_chapters is None or shot.chapter_id in allowed_chapters
    ]
    if not candidates:
        return None

    def _has_approved_still(shot: Shot) -> bool:
        return still_approvals.get(shot.id) == "approved" and (
            shot.still.status in (AssetStatus.PASSED, AssetStatus.EXHAUSTED)
            or shot.still.selected is not None
        )

    def _is_renderable(shot: Shot) -> bool:
        return (
            _has_approved_still(shot)
            or shot.still.status is AssetStatus.PASSED
            or shot.still.accepted_by_reviewer
        )

    def _pick_preferring_pending(pool: list[Shot]) -> Shot | None:
        if not pool:
            return None
        pending = [s for s in pool if s.video.status is AssetStatus.PENDING]
        return pending[0] if pending else pool[0]

    hero_lipsync = [
        s
        for s in candidates
        if s.type is ShotType.LIPSYNC
        and s.framing in (Framing.CLOSE_UP, Framing.MEDIUM_CLOSE)
        and _has_approved_still(s)
    ]
    picked = _pick_preferring_pending(hero_lipsync)
    if picked is not None:
        return picked

    any_lipsync = [s for s in candidates if s.type is ShotType.LIPSYNC and _has_approved_still(s)]
    picked = _pick_preferring_pending(any_lipsync)
    if picked is not None:
        return picked

    renderable = [s for s in candidates if _is_renderable(s)]
    return _pick_preferring_pending(renderable)


def generate_project_videos(
    project_id: str,
    *,
    shot_ids: list[str] | None = None,
    chapter_id: str | None = None,
    chapters: list[str] | None = None,
    draft: bool = True,
    canary: bool = False,
    auto_draft_assemble: bool = True,
    pending_only: bool = False,
) -> ProjectDetail:
    ctx = current_request_context()
    meta = get_project_row(project_id)
    if not meta["video_prompts_approved"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Review and approve the video prompts before generating video clips.",
        )
    if shot_ids:
        for sid in shot_ids:
            _require_safe_id(sid, "shot id")
    if chapter_id is not None:
        _require_safe_id(chapter_id, "chapter id")

    project = open_project(project_id)
    manifest = project.load_manifest()
    _require_known_shots(project, shot_ids)
    validated_chapters = _require_known_chapters(manifest, chapters)
    chapter_scope = validated_chapters or ([chapter_id] if chapter_id else None)

    effective_shot_ids = list(shot_ids) if shot_ids else None
    if pending_only and not canary:
        if effective_shot_ids is not None:
            effective_shot_ids = [
                sid
                for sid in effective_shot_ids
                if manifest.shot(sid).video.status is AssetStatus.PENDING
            ]
        elif chapter_scope is not None:
            chapter_shot_ids = manifest.shots_for_chapters(chapter_scope)
            effective_shot_ids = [
                sid
                for sid in chapter_shot_ids
                if manifest.shot(sid).video.status is AssetStatus.PENDING
            ]
            chapter_scope = None
        else:
            effective_shot_ids = [
                s.id for s in manifest.shots if s.video.status is AssetStatus.PENDING
            ]
        if not effective_shot_ids:
            draft_detail = (
                maybe_auto_assemble_draft(project_id, triggered_by_batch=True)
                if auto_draft_assemble
                else None
            )
            return draft_detail if draft_detail is not None else build_project_detail(project_id)

    if canary and not effective_shot_ids:
        canary_shot = _select_canary_video_shot(
            manifest,
            still_approvals=meta["still_approvals"],
            chapter_filter=chapter_scope,
        )
        if canary_shot is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No renderable shot is available for a canary video test.",
            )
        effective_shot_ids = [canary_shot.id]

    before_still_attempts = {s.id: len(s.still.attempts) for s in manifest.shots}
    before_shot_types = {s.id: s.type for s in manifest.shots}
    before_video_attempts = {s.id: len(s.video.attempts) for s in manifest.shots}
    events: list[dict[str, Any]] = []

    def _observer(ev: RunEvent) -> None:
        ev_dict = asdict(ev)
        events.append(ev_dict)
        _publish_run_event(project_id, ev_dict, ctx)

    op = OperationContext(
        operation="videos",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        shot_ids=tuple(effective_shot_ids) if effective_shot_ids else None,
        draft=draft,
        metadata={"canary": True} if canary else {},
    )
    total_target_videos = (
        len(effective_shot_ids) if effective_shot_ids else len(before_video_attempts)
    )
    progress_label = ("Generating canary video clip" if canary else "Generating video clips") + (
        " (Fast Draft)" if draft else ""
    )
    claimed_video_ids = (
        effective_shot_ids
        if effective_shot_ids is not None
        else (manifest.shots_for_chapters(chapter_scope) if chapter_scope else None)
    )
    with (
        _claim_render_targets(project_id, claimed_video_ids),
        _track_live_progress(
            project_id,
            operation="videos",
            label=progress_label,
            total_items=total_target_videos,
            shot_id=(
                claimed_video_ids[0] if claimed_video_ids and len(claimed_video_ids) == 1 else None
            ),
            shot_ids=claimed_video_ids or None,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
    ):
        shot_class = _classify_video_shot_class(
            manifest,
            shot_ids=effective_shot_ids,
            draft=draft,
            canary=canary,
            opening_seconds=scoped.config.planning.opening_seconds,
        )
        provider = _comfy_provider(
            project_id,
            scoped,
            demo_mode=meta["demo_mode"],
            workload="video",
            shot_ids=claimed_video_ids,
            shot_class=shot_class,
        )
        with _demo_qc_context(meta["demo_mode"]):
            videos_kwargs = resolve_stage_kwargs(
                "videos",
                scoped,
                op,
                {
                    "shots": effective_shot_ids,
                    "chapters": None if (canary and effective_shot_ids) else chapter_scope,
                    "draft": draft,
                    "observer": _observer,
                    "comfy_provider": provider,
                    "max_concurrency": _effective_comfy_max_concurrency(scoped),
                    **_mvd_run_guardrail_kwargs(
                        mvd_api.generate,
                        scoped,
                        cancel_event=cancel_event,
                        lock_free=True,
                    ),
                },
                target=mvd_api.generate,
                positional_count=2,
            )
            try:
                result = mvd_api.generate(scoped, [AssetKind.VIDEO], **videos_kwargs)
            except ComfyCancelledError:
                with get_extensions().lock_provider.acquire(project_id, ctx):
                    partial_manifest = project.load_manifest()
                    fresh_meta = get_project_row(project_id)
                    partial_still_approvals = dict(fresh_meta["still_approvals"])
                    partial_still_updates: dict[str, str] = {}
                    partial_video_approvals = dict(fresh_meta["video_approvals"])
                    partial_video_updates: dict[str, str] = {}
                    claimed_video_set = (
                        set(claimed_video_ids) if claimed_video_ids is not None else None
                    )
                    for shot in partial_manifest.shots:
                        if claimed_video_set is not None and shot.id not in claimed_video_set:
                            continue
                        still_changed_in_run = _still_changed_during_video_run(
                            shot, before_still_attempts, before_shot_types
                        )
                        if still_changed_in_run:
                            partial_still_approvals[shot.id] = "pending"
                            partial_still_updates[shot.id] = "pending"
                        regenerated = len(shot.video.attempts) > before_video_attempts.get(
                            shot.id, 0
                        )
                        if (
                            regenerated
                            or still_changed_in_run
                            or shot.id not in partial_video_approvals
                        ):
                            partial_video_approvals[shot.id] = "pending"
                            partial_video_updates[shot.id] = "pending"
                    _merge_project_approvals_or_save(
                        project_id,
                        stage="videos_review",
                        still_updates=partial_still_updates or None,
                        video_updates=partial_video_updates or None,
                        still_approvals_full=partial_still_approvals,
                        video_approvals_full=partial_video_approvals,
                        last_events=events[-100:],
                    )
                raise

    with get_extensions().lock_provider.acquire(project_id, ctx):
        fresh_meta = get_project_row(project_id)
        still_approvals = dict(fresh_meta["still_approvals"])
        still_updates: dict[str, str] = {}
        video_approvals = dict(fresh_meta["video_approvals"])
        video_updates: dict[str, str] = {}
        claimed_video_set = set(claimed_video_ids) if claimed_video_ids is not None else None
        for shot in result.manifest.shots:
            if claimed_video_set is not None and shot.id not in claimed_video_set:
                continue
            still_changed_in_run = _still_changed_during_video_run(
                shot, before_still_attempts, before_shot_types
            )
            if still_changed_in_run:
                still_approvals[shot.id] = "pending"
                still_updates[shot.id] = "pending"
            regenerated = len(shot.video.attempts) > before_video_attempts.get(shot.id, 0)
            if regenerated or still_changed_in_run or shot.id not in video_approvals:
                video_approvals[shot.id] = "pending"
                video_updates[shot.id] = "pending"

        _merge_project_approvals_or_save(
            project_id,
            stage="videos_review",
            still_updates=still_updates or None,
            video_updates=video_updates or None,
            still_approvals_full=still_approvals,
            video_approvals_full=video_approvals,
            last_events=events[-100:],
        )
    draft_detail = (
        maybe_auto_assemble_draft(project_id, triggered_by_batch=True)
        if auto_draft_assemble
        else None
    )
    return draft_detail if draft_detail is not None else build_project_detail(project_id)


def review_project_video(
    project_id: str,
    shot_id: str,
    *,
    decision: str,
    note: str = "",
    prompt_override: str | None = None,
    regenerate_now: bool = True,
    clear_director_note: bool = False,
    draft: bool = True,
    rejection_reason: str | None = None,
) -> ProjectDetail:
    _require_safe_id(shot_id, "shot id")
    ctx = current_request_context()
    if decision != "approve" and regenerate_now:
        _ensure_no_render_conflict(project_id, [shot_id])
    with get_extensions().lock_provider.acquire(project_id, ctx):
        meta = get_project_row(project_id)
        project = open_project(project_id)
        manifest = project.load_manifest()
        try:
            shot = manifest.shot(shot_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shot '{shot_id}' not found.",
            ) from exc

        video_approvals = dict(meta["video_approvals"])
        events: list[dict[str, Any]] = list(meta["last_events"])

        if decision == "approve":
            if shot.video.selected is None or shot.video.status not in (
                AssetStatus.PASSED,
                AssetStatus.EXHAUSTED,
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Shot '{shot_id}' has no passing or reviewable video clip to approve.",
                )
            still_approvals = dict(meta["still_approvals"])
            did_backfill, still_approvals, video_approvals = backfill_manifest_approval_schema(
                project,
                manifest,
                still_approvals,
                video_approvals,
                video_approval_timestamps=_video_approval_timestamps_from_meta(meta),
            )
            if did_backfill:
                manifest = project.load_manifest()
                shot = manifest.shot(shot_id)
            if shot.video.status is AssetStatus.EXHAUSTED:
                mvd_api.approve(project, [shot_id])
            else:
                _mark_assets_reviewer_approved(project, [shot_id], kind=AssetKind.VIDEO)
            video_approvals[shot_id] = "approved"
            _merge_project_approvals_or_save(
                project_id,
                stage=meta["stage"],
                still_updates=dict(still_approvals) if did_backfill else None,
                video_updates=dict(video_approvals) if did_backfill else {shot_id: "approved"},
                still_approvals_full=still_approvals if did_backfill else None,
                video_approvals_full=video_approvals,
                last_events=events,
            )
            return build_project_detail(project_id)

        interactive_attempts = _resolve_interactive_redo_attempts(
            project, regenerate_now=regenerate_now
        )
        supports_attempts = "attempts" in inspect.signature(mvd_api.reject).parameters
        use_fast_patch = (
            callable(getattr(getattr(project, "state", None), "patch_shots", None))
            and mvd_api.reject is _ORIG_MVD_REJECT
        )
        if use_fast_patch:
            from mvdirector.project import compute_shot_field_diff

            before_dump = manifest.shot(shot_id).model_dump(mode="json")
            before_escalated = set(manifest.escalated_types)
            _fast_reject_shot_in_manifest(
                project,
                manifest,
                shot_id,
                note.strip() or "Regenerate video clip per reviewer request.",
                AssetKind.VIDEO,
                attempts=interactive_attempts,
            )
            added_escalated = [
                t.value for t in manifest.escalated_types if t not in before_escalated
            ]
            target_shot = manifest.shot(shot_id)
            target_shot.video.prompt_override = None
            target_shot.video.retry_override = None
            if prompt_override is not None and prompt_override.strip():
                cleaned_motion_override = prompt_override.strip()
                _apply_user_motion_edit(target_shot, cleaned_motion_override)
                if clear_director_note or not note.strip():
                    target_shot.video.director_note = None
            diff = compute_shot_field_diff(before_dump, target_shot.model_dump(mode="json"))
            _apply_fast_shot_patch(
                project,
                {shot_id: diff} if diff else {},
                added_escalated=added_escalated,
            )
        else:
            reject_kwargs: dict[str, Any] = {"target": AssetKind.VIDEO}
            if supports_attempts and interactive_attempts is not None:
                reject_kwargs["attempts"] = interactive_attempts
            mvd_api.reject(
                project,
                shot_id,
                note.strip() or "Regenerate video clip per reviewer request.",
                **reject_kwargs,
            )
            with project.edit_manifest() as editable:
                target_shot = editable.shot(shot_id)
                if not supports_attempts and interactive_attempts is not None:
                    target_shot.video.attempts_allowed = (
                        len(target_shot.video.attempts) + interactive_attempts
                    )
                target_shot.video.prompt_override = None
                target_shot.video.retry_override = None
                if prompt_override is not None and prompt_override.strip():
                    _apply_user_motion_edit(target_shot, prompt_override.strip())
                    if clear_director_note or not note.strip():
                        target_shot.video.director_note = None
        video_approvals[shot_id] = "rejected"
        still_reset = not project.config.retry.keep_still_on_video_fail
        still_approvals = dict(meta["still_approvals"])
        video_prompts_approved = bool(meta["video_prompts_approved"])
        if still_reset:
            still_approvals[shot_id] = "pending"
            video_prompts_approved = False
        rejected_stage = (
            "stills_review"
            if still_reset and not regenerate_now
            else ("videos_review" if meta["stage"] == "assembled" else meta["stage"])
        )
        # Persist rejection state before regenerating so a generation failure cannot leave SQLite
        # out of sync with the rejected manifest on disk.
        _merge_project_approvals_or_save(
            project_id,
            stage=rejected_stage,
            video_prompts_approved=video_prompts_approved,
            still_updates={shot_id: "pending"} if still_reset else None,
            video_updates={shot_id: "rejected"},
            still_approvals_full=still_approvals,
            video_approvals_full=video_approvals,
        )
        if rejection_reason:
            _emit_shot_rejection_prompt_events(
                project_id,
                manifest,
                target="video",
                reasons_by_shot={shot_id: rejection_reason},
            )
        if not regenerate_now:
            return build_project_detail(project_id)
        pre_redo_shot = project.load_manifest().shot(shot_id)
        before_redo_still_attempts = {shot_id: len(pre_redo_shot.still.attempts)}
        before_redo_shot_types = {shot_id: pre_redo_shot.type}
        before_redo_video_attempts = len(pre_redo_shot.video.attempts)

    new_events: list[dict[str, Any]] = []

    def _video_redo_observer(ev: RunEvent) -> None:
        ev_dict = asdict(ev)
        new_events.append(ev_dict)
        _publish_run_event(project_id, ev_dict, ctx)

    op = OperationContext(
        operation="videos",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        shot_ids=(shot_id,),
        draft=draft,
        metadata={"redo": True},
    )
    with (
        _claim_render_targets(project_id, [shot_id]),
        _track_live_progress(
            project_id,
            operation="review_video",
            label=f"Regenerating video clip {shot_id}",
            total_items=1,
            shot_id=shot_id,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
    ):
        try:
            if still_reset:
                ref_provider = _comfy_provider(
                    project_id, scoped, demo_mode=meta["demo_mode"], workload="reference"
                )
                _ensure_reference_if_needed(
                    scoped, ref_provider, skip_preflight=True, cancel_event=cancel_event
                )
            provider = _comfy_provider(
                project_id,
                scoped,
                demo_mode=meta["demo_mode"],
                workload="video",
                shot_ids=[shot_id],
                shot_class=_classify_video_shot_class(
                    manifest,
                    shot_ids=[shot_id],
                    draft=draft,
                    opening_seconds=scoped.config.planning.opening_seconds,
                ),
            )
            regen_assets = [AssetKind.STILL, AssetKind.VIDEO] if still_reset else [AssetKind.VIDEO]
            with _demo_qc_context(meta["demo_mode"]):
                redo_video_kwargs = resolve_stage_kwargs(
                    "videos",
                    scoped,
                    op,
                    {
                        "shots": [shot_id],
                        "draft": draft,
                        "observer": _video_redo_observer,
                        "comfy_provider": provider,
                        "max_concurrency": ENFORCED_COMFY_MAX_CONCURRENCY,
                        **_mvd_run_guardrail_kwargs(
                            mvd_api.generate,
                            scoped,
                            cancel_event=cancel_event,
                            lock_free=True,
                        ),
                    },
                    target=mvd_api.generate,
                    positional_count=2,
                )
                mvd_api.generate(scoped, regen_assets, **redo_video_kwargs)
        except ComfyCancelledError:
            with get_extensions().lock_provider.acquire(project_id, ctx):
                partial_shot = scoped.load_manifest().shot(shot_id)
                fresh_meta = get_project_row(project_id)
                cancel_still = dict(fresh_meta["still_approvals"])
                cancel_video = dict(fresh_meta["video_approvals"])
                cancel_still_upd: dict[str, str] = {}
                cancel_video_upd: dict[str, str] = {}
                if _still_changed_during_video_run(
                    partial_shot, before_redo_still_attempts, before_redo_shot_types
                ):
                    cancel_still[shot_id] = "pending"
                    cancel_still_upd[shot_id] = "pending"
                if len(partial_shot.video.attempts) > before_redo_video_attempts:
                    cancel_video[shot_id] = "pending"
                    cancel_video_upd[shot_id] = "pending"
                cancel_stage = (
                    "stills_review"
                    if still_reset and partial_shot.still.status is not AssetStatus.PASSED
                    else (
                        "videos_review"
                        if fresh_meta["stage"] == "assembled"
                        else fresh_meta["stage"]
                    )
                )
                _merge_project_approvals_or_save(
                    project_id,
                    stage=cancel_stage,
                    video_prompts_approved=video_prompts_approved,
                    still_updates=cancel_still_upd or None,
                    video_updates=cancel_video_upd or None,
                    still_approvals_full=cancel_still,
                    video_approvals_full=cancel_video,
                    last_events=new_events[-100:] if new_events else events,
                )
            _push_cancelled_shot_storage(scoped, shot_id)
            raise

    with get_extensions().lock_provider.acquire(project_id, ctx):
        post_redo_shot = project.load_manifest().shot(shot_id)
        still_changed_in_redo = still_reset or _still_changed_during_video_run(
            post_redo_shot, before_redo_still_attempts, before_redo_shot_types
        )
        fresh_meta = get_project_row(project_id)
        final_video = dict(fresh_meta["video_approvals"])
        final_video[shot_id] = "pending"
        final_still = (
            {**fresh_meta["still_approvals"], shot_id: "pending"} if still_changed_in_redo else None
        )
        next_stage = "videos_review" if fresh_meta["stage"] == "assembled" else fresh_meta["stage"]
        _merge_project_approvals_or_save(
            project_id,
            stage=next_stage,
            video_prompts_approved=False if still_changed_in_redo else None,
            still_updates={shot_id: "pending"} if still_changed_in_redo else None,
            video_updates={shot_id: "pending"},
            still_approvals_full=final_still,
            video_approvals_full=final_video,
            last_events=new_events[-100:],
        )
    return build_project_detail(project_id)


_MAX_BATCH_REGEN_SHOTS = 200
_MAX_BATCH_NOTE_CHARS = 2000
_MAX_BATCH_PROMPT_OVERRIDE_CHARS = 4000


def _normalize_batch_shot_text_map(
    raw_map: Mapping[str, str] | None,
    *,
    label: str,
    max_chars: int = _MAX_BATCH_NOTE_CHARS,
) -> dict[str, str]:
    if raw_map is None:
        return {}
    if len(raw_map) > _MAX_BATCH_REGEN_SHOTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"At most {_MAX_BATCH_REGEN_SHOTS} {label} entries are allowed.",
        )
    cleaned: dict[str, str] = {}
    for raw_sid, raw_text in raw_map.items():
        if not isinstance(raw_sid, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_sid):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{label} shot keys must not contain control characters.",
            )
        sid = raw_sid.strip()
        _require_safe_id(sid, "shot id")
        if not isinstance(raw_text, str):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{label} for shot '{sid}' must be a string.",
            )
        if "\x00" in raw_text:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{label} must not contain NUL bytes.",
            )
        if len(raw_text) > max_chars:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{label} for shot '{sid}' must be at most {max_chars} characters.",
            )
        cleaned[sid] = raw_text.strip()
    return cleaned


def _moderate_batch_fix_text_if_available(
    project_id: str,
    *,
    target: Literal["still", "video"],
    notes_by_shot: Mapping[str, str],
    prompt_overrides_by_shot: Mapping[str, str],
    ctx: RequestContext,
) -> None:
    fields: dict[str, str] = {}
    for sid, note in notes_by_shot.items():
        if note:
            fields[f"note:{sid}"] = note
    for sid, prompt in prompt_overrides_by_shot.items():
        if prompt:
            fields[f"prompt_override:{sid}"] = prompt
    if not fields:
        return
    try:
        from songfilm_enterprise.content_safety import moderate_text_fields
    except ImportError:
        return
    allow_verified = False
    try:
        from songfilm_enterprise.likeness import get_project_compliance_flags

        allow_verified = bool(
            get_project_compliance_flags(project_id).get("verified_artist_clearance", False)
        )
    except ImportError:
        pass
    moderate_text_fields(
        fields,
        stage="still_review" if target == "still" else "video_review",
        project_id=project_id,
        actor_id=str(ctx.user_id or ctx.tenant_id),
        allow_verified_artist=allow_verified,
    )


def validate_batch_regenerate_inputs(
    project_id: str,
    *,
    target: Literal["still", "video"],
    shot_ids: Sequence[str],
    notes_by_shot: Mapping[str, str] | None = None,
    prompt_overrides_by_shot: Mapping[str, str] | None = None,
) -> tuple[list[str], dict[str, str], dict[str, str], dict[str, Any], Project, Manifest]:
    """Validate and moderate batch regeneration inputs before mutating manifest or metadata."""
    if not shot_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one shot id is required.",
        )
    if len(shot_ids) > _MAX_BATCH_REGEN_SHOTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"At most {_MAX_BATCH_REGEN_SHOTS} shots can be regenerated in one batch.",
        )
    deduped_ids: list[str] = []
    seen: set[str] = set()
    for raw_sid in shot_ids:
        sid = raw_sid.strip()
        _require_safe_id(sid, "shot id")
        if sid not in seen:
            seen.add(sid)
            deduped_ids.append(sid)

    cleaned_notes = _normalize_batch_shot_text_map(
        notes_by_shot, label="Review note", max_chars=_MAX_BATCH_NOTE_CHARS
    )
    cleaned_overrides = _normalize_batch_shot_text_map(
        prompt_overrides_by_shot,
        label="Prompt override",
        max_chars=_MAX_BATCH_PROMPT_OVERRIDE_CHARS,
    )

    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    manifest = project.load_manifest()
    for sid in (*deduped_ids, *cleaned_notes.keys(), *cleaned_overrides.keys()):
        try:
            manifest.shot(sid)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shot '{sid}' not found.",
            ) from exc
    for sid in (*cleaned_notes.keys(), *cleaned_overrides.keys()):
        if sid not in seen:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Shot '{sid}' must be included in shot_ids.",
            )

    get_extensions().execution_hook.check_policy(
        "batch_regenerate_shots",
        {
            "project_id": project_id,
            "target": target,
            "shot_ids": deduped_ids,
            "notes_by_shot": {k: v for k, v in cleaned_notes.items() if v},
            "prompt_overrides_by_shot": {k: v for k, v in cleaned_overrides.items() if v},
        },
        ctx,
    )
    _moderate_batch_fix_text_if_available(
        project_id,
        target=target,
        notes_by_shot=cleaned_notes,
        prompt_overrides_by_shot=cleaned_overrides,
        ctx=ctx,
    )
    return deduped_ids, cleaned_notes, cleaned_overrides, meta, project, manifest


def _merge_project_approvals_or_save(
    project_id: str,
    *,
    stage: str | None = None,
    prompts_approved: bool | None = None,
    video_prompts_approved: bool | None = None,
    still_updates: Mapping[str, str] | None = None,
    video_updates: Mapping[str, str] | None = None,
    still_approvals_full: Mapping[str, str] | None = None,
    video_approvals_full: Mapping[str, str] | None = None,
    last_events: list[dict[str, Any]] | None = None,
) -> None:
    """Use atomic JSONB key merges when supported by the host store; fall back to full update."""
    store = get_extensions().metadata_store
    merge_fn = getattr(store, "merge_project_approvals", None)
    if callable(merge_fn):
        extra: dict[str, Any] = {}
        if stage is not None:
            extra["stage"] = stage
        if prompts_approved is not None:
            extra["prompts_approved"] = prompts_approved
        if video_prompts_approved is not None:
            extra["video_prompts_approved"] = video_prompts_approved
        if last_events is not None:
            extra["last_events"] = last_events
        merge_fn(
            project_id,
            still_updates=dict(still_updates) if still_updates else None,
            video_updates=dict(video_updates) if video_updates else None,
            extra_fields=extra or None,
            ctx=current_request_context(),
        )
        return
    kwargs: dict[str, Any] = {}
    if stage is not None:
        kwargs["stage"] = stage
    if prompts_approved is not None:
        kwargs["prompts_approved"] = prompts_approved
    if video_prompts_approved is not None:
        kwargs["video_prompts_approved"] = video_prompts_approved
    if still_approvals_full is not None:
        kwargs["still_approvals"] = dict(still_approvals_full)
    if video_approvals_full is not None:
        kwargs["video_approvals"] = dict(video_approvals_full)
    if last_events is not None:
        kwargs["last_events"] = last_events
    if kwargs:
        _save_project_meta(project_id, **kwargs)


_ORIG_MVD_REJECT = mvd_api.reject


def regenerate_project_shots_batch(
    project_id: str,
    *,
    target: Literal["still", "video"],
    shot_ids: Sequence[str],
    draft: bool = True,
    notes_by_shot: Mapping[str, str] | None = None,
    prompt_overrides_by_shot: Mapping[str, str] | None = None,
    auto_draft_assemble: bool = True,
    rejection_reasons_by_shot: Mapping[str, str] | None = None,
) -> ProjectDetail:
    """Regenerate multiple stills or video clips concurrently in a single parallel GPU batch."""
    ctx = current_request_context()
    with get_extensions().lock_provider.acquire(project_id, ctx):
        deduped_ids, cleaned_notes, cleaned_overrides, meta, project, manifest = (
            validate_batch_regenerate_inputs(
                project_id,
                target=target,
                shot_ids=shot_ids,
                notes_by_shot=notes_by_shot,
                prompt_overrides_by_shot=prompt_overrides_by_shot,
            )
        )
        _ensure_no_render_conflict(project_id, deduped_ids)
        batch_reasons = {
            sid: reason
            for sid, reason in (rejection_reasons_by_shot or {}).items()
            if sid in deduped_ids
        }

        still_approvals = dict(meta["still_approvals"])
        video_approvals = dict(meta["video_approvals"])
        still_approval_updates: dict[str, str] = {}
        video_approval_updates: dict[str, str] = {}
        video_prompts_approved = bool(meta["video_prompts_approved"])
        use_fast_patch = (
            callable(getattr(getattr(project, "state", None), "patch_shots", None))
            and mvd_api.reject is _ORIG_MVD_REJECT
        )

        if target == "still":
            interactive_attempts = _resolve_interactive_redo_attempts(project, regenerate_now=True)
            assert interactive_attempts is not None
            supports_attempts = "attempts" in inspect.signature(mvd_api.reject).parameters
            before_still_attempts = {
                sid: len(manifest.shot(sid).still.attempts) for sid in deduped_ids
            }
            if use_fast_patch:
                from mvdirector.project import compute_shot_field_diff

                before_dumps = {
                    sid: manifest.shot(sid).model_dump(mode="json") for sid in deduped_ids
                }
                before_escalated = set(manifest.escalated_types)
                for sid in deduped_ids:
                    note_text = cleaned_notes.get(sid, "")
                    override_text = cleaned_overrides.get(sid, "")
                    target_shot = manifest.shot(sid)
                    newly_rej = False
                    if target_shot.still.status is not AssetStatus.PENDING:
                        _fast_reject_shot_in_manifest(
                            project,
                            manifest,
                            sid,
                            note_text or "Regenerate still per batch reviewer request.",
                            AssetKind.STILL,
                            attempts=interactive_attempts,
                        )
                        newly_rej = True
                    if newly_rej:
                        target_shot.still.prompt_override = None
                        target_shot.still.retry_override = None
                    prev_batch_type = target_shot.type
                    override_had_mentions = False
                    if override_text:
                        target_shot.still.prompt_override = None
                        target_shot.still.retry_override = None
                        cleaned_batch_override, ov_changed = _resolve_character_mentions_for_shot(
                            manifest,
                            target_shot,
                            override_text,
                            video_style=project.config.planning.video_style,
                            mode=project.config.mode,
                        )
                        override_had_mentions = ov_changed or (
                            cleaned_batch_override != override_text
                        )
                        update_shot_spec(target_shot, still_scene=cleaned_batch_override)
                        if newly_rej and not note_text:
                            target_shot.still.director_note = None
                    if note_text:
                        cleaned_batch_note = note_text
                        if "@" in note_text:
                            cleaned_batch_note, _ = _resolve_character_mentions_for_shot(
                                manifest,
                                target_shot,
                                note_text,
                                video_style=project.config.planning.video_style,
                                mode=project.config.mode,
                                append_only=True,
                                strip_only=override_had_mentions,
                            )
                        if not newly_rej:
                            target_shot.still.prompt_override = None
                            target_shot.still.retry_override = None
                            target_shot.still.director_note = cleaned_batch_note
                            target_shot.review.note = cleaned_batch_note
                        elif cleaned_batch_note != note_text:
                            target_shot.still.director_note = cleaned_batch_note
                            target_shot.review.note = cleaned_batch_note
                    if target_shot.type != prev_batch_type:
                        _prune_retry_override(target_shot.video, clear_camera_move=True)
                        _prune_retry_override(
                            target_shot.still, clear_framing=True, clear_face_visibility=True
                        )
                    still_approvals[sid] = "rejected"
                    video_approvals[sid] = "pending"
                    still_approval_updates[sid] = "rejected"
                    video_approval_updates[sid] = "pending"
                added_escalated = [
                    t.value for t in manifest.escalated_types if t not in before_escalated
                ]
                patch_updates = {
                    sid: diff
                    for sid in deduped_ids
                    if (
                        diff := compute_shot_field_diff(
                            before_dumps[sid], manifest.shot(sid).model_dump(mode="json")
                        )
                    )
                }
                _apply_fast_shot_patch(
                    project,
                    patch_updates,
                    added_escalated=added_escalated,
                )
            else:
                newly_rejected: list[str] = []
                shots_to_edit: list[str] = []
                for sid in deduped_ids:
                    note_text = cleaned_notes.get(sid, "")
                    override_text = cleaned_overrides.get(sid, "")
                    if manifest.shot(sid).still.status is not AssetStatus.PENDING:
                        reject_kwargs: dict[str, Any] = {"target": AssetKind.STILL}
                        if supports_attempts:
                            reject_kwargs["attempts"] = interactive_attempts
                        mvd_api.reject(
                            project,
                            sid,
                            note_text or "Regenerate still per batch reviewer request.",
                            **reject_kwargs,
                        )
                        newly_rejected.append(sid)
                        shots_to_edit.append(sid)
                    elif note_text or override_text:
                        shots_to_edit.append(sid)
                    still_approvals[sid] = "rejected"
                    video_approvals[sid] = "pending"
                    still_approval_updates[sid] = "rejected"
                    video_approval_updates[sid] = "pending"
                if shots_to_edit:
                    newly_rejected_set = set(newly_rejected)
                    with project.edit_manifest() as editable:
                        for sid in shots_to_edit:
                            target_shot = editable.shot(sid)
                            note_text = cleaned_notes.get(sid, "")
                            override_text = cleaned_overrides.get(sid, "")
                            if sid in newly_rejected_set:
                                if not supports_attempts:
                                    target_shot.still.attempts_allowed = (
                                        len(target_shot.still.attempts) + interactive_attempts
                                    )
                                target_shot.still.prompt_override = None
                                target_shot.still.retry_override = None
                            prev_batch_type = target_shot.type
                            override_had_mentions = False
                            if override_text:
                                target_shot.still.prompt_override = None
                                target_shot.still.retry_override = None
                                cleaned_batch_override, ov_changed = (
                                    _resolve_character_mentions_for_shot(
                                        editable,
                                        target_shot,
                                        override_text,
                                        video_style=project.config.planning.video_style,
                                        mode=project.config.mode,
                                    )
                                )
                                override_had_mentions = ov_changed or (
                                    cleaned_batch_override != override_text
                                )
                                update_shot_spec(target_shot, still_scene=cleaned_batch_override)
                                if sid in newly_rejected_set and not note_text:
                                    target_shot.still.director_note = None
                            if note_text:
                                cleaned_batch_note = note_text
                                if "@" in note_text:
                                    cleaned_batch_note, _ = _resolve_character_mentions_for_shot(
                                        editable,
                                        target_shot,
                                        note_text,
                                        video_style=project.config.planning.video_style,
                                        mode=project.config.mode,
                                        append_only=True,
                                        strip_only=override_had_mentions,
                                    )
                                if sid not in newly_rejected_set:
                                    target_shot.still.prompt_override = None
                                    target_shot.still.retry_override = None
                                    target_shot.still.director_note = cleaned_batch_note
                                    target_shot.review.note = cleaned_batch_note
                                elif cleaned_batch_note != note_text:
                                    target_shot.still.director_note = cleaned_batch_note
                                    target_shot.review.note = cleaned_batch_note
                            if target_shot.type != prev_batch_type:
                                _prune_retry_override(target_shot.video, clear_camera_move=True)
                                _prune_retry_override(
                                    target_shot.still,
                                    clear_framing=True,
                                    clear_face_visibility=True,
                                )
            rejected_stage, video_prompts_approved = (
                _preserve_stage_after_still_mutation(
                    meta["stage"],
                    bool(meta["video_prompts_approved"]),
                    manifest,
                )
                if meta["stage"] in ("video_prompts_review", "videos_review", "assembled")
                else (meta["stage"], False)
            )
            _merge_project_approvals_or_save(
                project_id,
                stage=rejected_stage,
                video_prompts_approved=video_prompts_approved,
                still_updates=still_approval_updates,
                video_updates=video_approval_updates,
                still_approvals_full=still_approvals,
                video_approvals_full=video_approvals,
            )
            _emit_shot_rejection_prompt_events(
                project_id, manifest, target="still", reasons_by_shot=batch_reasons
            )
        else:
            still_reset = not project.config.retry.keep_still_on_video_fail
            interactive_attempts = _resolve_interactive_redo_attempts(project, regenerate_now=True)
            assert interactive_attempts is not None
            supports_attempts = "attempts" in inspect.signature(mvd_api.reject).parameters
            before_batch_still_attempts = {
                sid: len(manifest.shot(sid).still.attempts) for sid in deduped_ids
            }
            before_batch_shot_types = {sid: manifest.shot(sid).type for sid in deduped_ids}
            before_video_attempts = {
                sid: len(manifest.shot(sid).video.attempts) for sid in deduped_ids
            }
            any_still_pending = False
            if use_fast_patch:
                from mvdirector.project import compute_shot_field_diff

                before_dumps = {
                    sid: manifest.shot(sid).model_dump(mode="json") for sid in deduped_ids
                }
                before_escalated = set(manifest.escalated_types)
                for sid in deduped_ids:
                    shot_obj = manifest.shot(sid)
                    note_text = cleaned_notes.get(sid, "")
                    override_text = cleaned_overrides.get(sid, "")
                    newly_rej = False
                    if shot_obj.video.status is not AssetStatus.PENDING:
                        _fast_reject_shot_in_manifest(
                            project,
                            manifest,
                            sid,
                            note_text or "Regenerate video clip per batch reviewer request.",
                            AssetKind.VIDEO,
                            attempts=interactive_attempts,
                        )
                        newly_rej = True
                        if still_reset:
                            still_approvals[sid] = "pending"
                            still_approval_updates[sid] = "pending"
                            video_prompts_approved = False
                            any_still_pending = True
                    elif shot_obj.still.status is AssetStatus.PENDING:
                        any_still_pending = True
                    if newly_rej:
                        shot_obj.video.prompt_override = None
                        shot_obj.video.retry_override = None
                    if override_text:
                        _apply_user_motion_edit(shot_obj, override_text)
                        if newly_rej and not note_text:
                            shot_obj.video.director_note = None
                    if note_text and not newly_rej:
                        shot_obj.video.prompt_override = None
                        shot_obj.video.retry_override = None
                        shot_obj.video.director_note = note_text
                        shot_obj.review.note = note_text
                    video_approvals[sid] = "rejected"
                    video_approval_updates[sid] = "rejected"
                added_escalated = [
                    t.value for t in manifest.escalated_types if t not in before_escalated
                ]
                patch_updates = {
                    sid: diff
                    for sid in deduped_ids
                    if (
                        diff := compute_shot_field_diff(
                            before_dumps[sid], manifest.shot(sid).model_dump(mode="json")
                        )
                    )
                }
                _apply_fast_shot_patch(
                    project,
                    patch_updates,
                    added_escalated=added_escalated,
                )
            else:
                newly_rejected_video: list[str] = []
                video_shots_to_edit: list[str] = []
                for sid in deduped_ids:
                    shot_obj = manifest.shot(sid)
                    note_text = cleaned_notes.get(sid, "")
                    override_text = cleaned_overrides.get(sid, "")
                    if shot_obj.video.status is not AssetStatus.PENDING:
                        reject_kwargs = {"target": AssetKind.VIDEO}
                        if supports_attempts:
                            reject_kwargs["attempts"] = interactive_attempts
                        mvd_api.reject(
                            project,
                            sid,
                            note_text or "Regenerate video clip per batch reviewer request.",
                            **reject_kwargs,
                        )
                        newly_rejected_video.append(sid)
                        video_shots_to_edit.append(sid)
                        if still_reset:
                            still_approvals[sid] = "pending"
                            still_approval_updates[sid] = "pending"
                            video_prompts_approved = False
                            any_still_pending = True
                    else:
                        if shot_obj.still.status is AssetStatus.PENDING:
                            any_still_pending = True
                        if note_text or override_text:
                            video_shots_to_edit.append(sid)
                    video_approvals[sid] = "rejected"
                    video_approval_updates[sid] = "rejected"
                if video_shots_to_edit:
                    newly_rejected_video_set = set(newly_rejected_video)
                    with project.edit_manifest() as editable:
                        for sid in video_shots_to_edit:
                            target_shot = editable.shot(sid)
                            note_text = cleaned_notes.get(sid, "")
                            override_text = cleaned_overrides.get(sid, "")
                            if sid in newly_rejected_video_set:
                                if not supports_attempts:
                                    target_shot.video.attempts_allowed = (
                                        len(target_shot.video.attempts) + interactive_attempts
                                    )
                                target_shot.video.prompt_override = None
                                target_shot.video.retry_override = None
                            if override_text:
                                _apply_user_motion_edit(target_shot, override_text)
                                if sid in newly_rejected_video_set and not note_text:
                                    target_shot.video.director_note = None
                            if note_text and sid not in newly_rejected_video_set:
                                target_shot.video.prompt_override = None
                                target_shot.video.retry_override = None
                                target_shot.video.director_note = note_text
                                target_shot.review.note = note_text
            rejected_stage = "videos_review" if meta["stage"] == "assembled" else meta["stage"]
            _merge_project_approvals_or_save(
                project_id,
                stage=rejected_stage,
                video_prompts_approved=video_prompts_approved,
                still_updates=still_approval_updates or None,
                video_updates=video_approval_updates,
                still_approvals_full=still_approvals,
                video_approvals_full=video_approvals,
            )
            _emit_shot_rejection_prompt_events(
                project_id, manifest, target="video", reasons_by_shot=batch_reasons
            )

    if target == "still":
        new_events: list[dict[str, Any]] = []

        def _still_batch_observer(ev: RunEvent) -> None:
            ev_dict = asdict(ev)
            new_events.append(ev_dict)
            _publish_run_event(project_id, ev_dict, ctx)

        op = OperationContext(
            operation="stills",
            project_id=project_id,
            ctx=ctx,
            demo_mode=meta["demo_mode"],
            shot_ids=tuple(deduped_ids),
            metadata={"redo": True, "batch": True},
        )
        with (
            _claim_render_targets(project_id, deduped_ids),
            _track_live_progress(
                project_id,
                operation="batch_regenerate_stills",
                label=f"Regenerating {len(deduped_ids)} still(s)",
                total_items=len(deduped_ids),
                shot_id=deduped_ids[0] if len(deduped_ids) == 1 else None,
                shot_ids=deduped_ids,
            ),
            _register_active_run_cancel(project_id) as cancel_event,
            scoped_project(project, op) as scoped,
        ):
            ref_provider = _comfy_provider(
                project_id, scoped, demo_mode=meta["demo_mode"], workload="reference"
            )
            _ensure_reference_if_needed(
                scoped, ref_provider, skip_preflight=True, cancel_event=cancel_event
            )
            provider = _comfy_provider(
                project_id,
                scoped,
                demo_mode=meta["demo_mode"],
                workload="still",
                shot_ids=deduped_ids,
            )
            with _demo_qc_context(meta["demo_mode"]):
                redo_still_kwargs = resolve_stage_kwargs(
                    "stills",
                    scoped,
                    op,
                    {
                        "shots": deduped_ids,
                        "skip_preflight": True,
                        "observer": _still_batch_observer,
                        "comfy_provider": provider,
                        "max_concurrency": ENFORCED_COMFY_MAX_CONCURRENCY,
                        **_mvd_run_guardrail_kwargs(
                            mvd_api.generate,
                            scoped,
                            cancel_event=cancel_event,
                            lock_free=True,
                        ),
                    },
                    target=mvd_api.generate,
                    positional_count=2,
                )
                try:
                    mvd_api.generate(scoped, [AssetKind.STILL], **redo_still_kwargs)
                except Exception:
                    merged_ok = False
                    with (
                        suppress(Exception),
                        get_extensions().lock_provider.acquire(project_id, ctx),
                    ):
                        partial_manifest = scoped.load_manifest()
                        fresh_meta = get_project_row(project_id)
                        merged_still_approvals = dict(fresh_meta["still_approvals"])
                        merged_video_approvals = dict(fresh_meta["video_approvals"])
                        cancel_still_upd: dict[str, str] = {}
                        cancel_video_upd: dict[str, str] = {}
                        for sid in deduped_ids:
                            if sid in video_approvals:
                                merged_video_approvals[sid] = video_approvals[sid]
                                cancel_video_upd[sid] = video_approvals[sid]
                            if (
                                len(partial_manifest.shot(sid).still.attempts)
                                > before_still_attempts[sid]
                            ):
                                merged_still_approvals[sid] = "pending"
                                cancel_still_upd[sid] = "pending"
                        err_stage, err_vpa = (
                            _preserve_stage_after_still_mutation(
                                fresh_meta["stage"],
                                bool(fresh_meta["video_prompts_approved"]),
                                partial_manifest,
                            )
                            if fresh_meta["stage"]
                            in ("video_prompts_review", "videos_review", "assembled")
                            else (fresh_meta["stage"], False)
                        )
                        _merge_project_approvals_or_save(
                            project_id,
                            stage=err_stage,
                            video_prompts_approved=err_vpa,
                            still_updates=cancel_still_upd or None,
                            video_updates=cancel_video_upd or None,
                            still_approvals_full=merged_still_approvals,
                            video_approvals_full=merged_video_approvals,
                            last_events=new_events[-100:],
                        )
                        merged_ok = True
                    if merged_ok:
                        with suppress(Exception):
                            _push_cancelled_shot_storage(scoped, deduped_ids)
                    raise
        with get_extensions().lock_provider.acquire(project_id, ctx):
            fresh_meta = get_project_row(project_id)
            final_manifest = project.load_manifest()
            merged_still_approvals = dict(fresh_meta["still_approvals"])
            merged_video_approvals = dict(fresh_meta["video_approvals"])
            done_still_upd: dict[str, str] = {}
            done_video_upd: dict[str, str] = {}
            for sid in deduped_ids:
                merged_still_approvals[sid] = "pending"
                done_still_upd[sid] = "pending"
                if sid in video_approvals:
                    merged_video_approvals[sid] = video_approvals[sid]
                    done_video_upd[sid] = video_approvals[sid]
            fin_stage, fin_vpa = (
                _preserve_stage_after_still_mutation(
                    fresh_meta["stage"],
                    bool(fresh_meta["video_prompts_approved"]),
                    final_manifest,
                )
                if fresh_meta["stage"] in ("video_prompts_review", "videos_review", "assembled")
                else (fresh_meta["stage"], False)
            )
            _merge_project_approvals_or_save(
                project_id,
                stage=fin_stage,
                video_prompts_approved=fin_vpa,
                still_updates=done_still_upd,
                video_updates=done_video_upd or None,
                still_approvals_full=merged_still_approvals,
                video_approvals_full=merged_video_approvals,
                last_events=new_events[-100:],
            )
        return build_project_detail(project_id)

    video_events: list[dict[str, Any]] = []

    def _video_batch_observer(ev: RunEvent) -> None:
        ev_dict = asdict(ev)
        video_events.append(ev_dict)
        _publish_run_event(project_id, ev_dict, ctx)

    op = OperationContext(
        operation="videos",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        shot_ids=tuple(deduped_ids),
        draft=draft,
        metadata={"redo": True, "batch": True},
    )
    with (
        _claim_render_targets(project_id, deduped_ids),
        _track_live_progress(
            project_id,
            operation="batch_regenerate_videos",
            label=f"Regenerating {len(deduped_ids)} video clip(s)",
            total_items=len(deduped_ids),
            shot_id=deduped_ids[0] if len(deduped_ids) == 1 else None,
            shot_ids=deduped_ids,
        ),
        _register_active_run_cancel(project_id) as cancel_event,
        scoped_project(project, op) as scoped,
    ):
        if any_still_pending:
            ref_provider = _comfy_provider(
                project_id, scoped, demo_mode=meta["demo_mode"], workload="reference"
            )
            _ensure_reference_if_needed(
                scoped, ref_provider, skip_preflight=True, cancel_event=cancel_event
            )
        provider = _comfy_provider(
            project_id,
            scoped,
            demo_mode=meta["demo_mode"],
            workload="video",
            shot_ids=deduped_ids,
            shot_class=_classify_video_shot_class(
                manifest,
                shot_ids=deduped_ids,
                draft=draft,
                opening_seconds=scoped.config.planning.opening_seconds,
            ),
        )
        regen_assets = (
            [AssetKind.STILL, AssetKind.VIDEO] if any_still_pending else [AssetKind.VIDEO]
        )
        with _demo_qc_context(meta["demo_mode"]):
            redo_video_kwargs = resolve_stage_kwargs(
                "videos",
                scoped,
                op,
                {
                    "shots": deduped_ids,
                    "draft": draft,
                    "observer": _video_batch_observer,
                    "comfy_provider": provider,
                    "max_concurrency": ENFORCED_COMFY_MAX_CONCURRENCY,
                    **_mvd_run_guardrail_kwargs(
                        mvd_api.generate,
                        scoped,
                        cancel_event=cancel_event,
                        lock_free=True,
                    ),
                },
                target=mvd_api.generate,
                positional_count=2,
            )
            try:
                mvd_api.generate(scoped, regen_assets, **redo_video_kwargs)
            except ComfyCancelledError:
                with get_extensions().lock_provider.acquire(project_id, ctx):
                    partial_manifest = project.load_manifest()
                    fresh_meta = get_project_row(project_id)
                    merged_still_approvals = dict(fresh_meta["still_approvals"])
                    merged_video_approvals = dict(fresh_meta["video_approvals"])
                    cancel_v_still_upd: dict[str, str] = {}
                    cancel_v_video_upd: dict[str, str] = {}
                    for sid in deduped_ids:
                        p_shot = partial_manifest.shot(sid)
                        if sid in still_approval_updates:
                            merged_still_approvals[sid] = still_approval_updates[sid]
                            cancel_v_still_upd[sid] = still_approval_updates[sid]
                        elif _still_changed_during_video_run(
                            p_shot, before_batch_still_attempts, before_batch_shot_types
                        ):
                            merged_still_approvals[sid] = "pending"
                            cancel_v_still_upd[sid] = "pending"
                        if len(p_shot.video.attempts) > before_video_attempts[sid]:
                            merged_video_approvals[sid] = "pending"
                            cancel_v_video_upd[sid] = "pending"
                    _merge_project_approvals_or_save(
                        project_id,
                        stage=rejected_stage,
                        video_prompts_approved=video_prompts_approved,
                        still_updates=cancel_v_still_upd or None,
                        video_updates=cancel_v_video_upd or None,
                        still_approvals_full=merged_still_approvals,
                        video_approvals_full=merged_video_approvals,
                        last_events=video_events[-100:],
                    )
                raise
    with get_extensions().lock_provider.acquire(project_id, ctx):
        done_manifest = project.load_manifest()
        fresh_meta = get_project_row(project_id)
        merged_still_approvals = dict(fresh_meta["still_approvals"])
        merged_video_approvals = dict(fresh_meta["video_approvals"])
        done_v_still_upd: dict[str, str] = {}
        done_v_video_upd: dict[str, str] = {}
        for sid in deduped_ids:
            if sid in still_approval_updates:
                merged_still_approvals[sid] = still_approval_updates[sid]
                done_v_still_upd[sid] = still_approval_updates[sid]
            elif _still_changed_during_video_run(
                done_manifest.shot(sid), before_batch_still_attempts, before_batch_shot_types
            ):
                merged_still_approvals[sid] = "pending"
                done_v_still_upd[sid] = "pending"
            merged_video_approvals[sid] = "pending"
            done_v_video_upd[sid] = "pending"
        _merge_project_approvals_or_save(
            project_id,
            stage=rejected_stage,
            video_prompts_approved=video_prompts_approved,
            still_updates=done_v_still_upd or None,
            video_updates=done_v_video_upd,
            still_approvals_full=merged_still_approvals,
            video_approvals_full=merged_video_approvals,
            last_events=video_events[-100:],
        )
    draft_detail = (
        maybe_auto_assemble_draft(project_id, triggered_by_batch=True)
        if auto_draft_assemble
        else None
    )
    return draft_detail if draft_detail is not None else build_project_detail(project_id)


@serialized
def approve_all_videos(
    project_id: str,
    *,
    chapters: list[str] | None = None,
) -> ProjectDetail:
    meta = get_project_row(project_id)
    project = open_project(project_id)
    manifest = project.load_manifest()
    validated_chapters = _require_known_chapters(manifest, chapters)

    if validated_chapters:
        target_id_set = set(manifest.shots_for_chapters(validated_chapters))
        target_shots = [s for s in manifest.shots if s.id in target_id_set]
    else:
        target_shots = list(manifest.shots)

    stills_only = uses_stills_only(manifest, project.config)
    if stills_only:
        ready_ids = [s.id for s in target_shots if s.still.selected is not None]
    else:
        ready_ids = [s.id for s in target_shots if s.video.selected is not None]
    if not ready_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Generate video clips first before approving them.",
        )

    video_approvals = dict(meta["video_approvals"])
    still_approvals = dict(meta["still_approvals"])
    did_backfill, still_approvals, video_approvals = backfill_manifest_approval_schema(
        project,
        manifest,
        still_approvals,
        video_approvals,
        video_approval_timestamps=_video_approval_timestamps_from_meta(meta),
    )
    if did_backfill:
        manifest = project.load_manifest()
        if validated_chapters:
            target_id_set = set(manifest.shots_for_chapters(validated_chapters))
            target_shots = [s for s in manifest.shots if s.id in target_id_set]
        else:
            target_shots = list(manifest.shots)
        if stills_only:
            ready_ids = [s.id for s in target_shots if s.still.selected is not None]
        else:
            ready_ids = [s.id for s in target_shots if s.video.selected is not None]
    if stills_only:
        mvd_api.approve(project, ready_ids)
    else:
        exhausted_video_ids = [
            s.id
            for s in target_shots
            if s.video.selected is not None and s.video.status is AssetStatus.EXHAUSTED
        ]
        passed_video_ids = [
            s.id
            for s in target_shots
            if s.video.selected is not None and s.video.status is not AssetStatus.EXHAUSTED
        ]
        if exhausted_video_ids:
            mvd_api.approve(project, exhausted_video_ids)
        if passed_video_ids:
            _mark_assets_reviewer_approved(project, passed_video_ids, kind=AssetKind.VIDEO)

    for sid in ready_ids:
        video_approvals[sid] = "approved"
        if stills_only:
            still_approvals[sid] = "approved"

    _save_project_meta(
        project_id,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
    )
    return build_project_detail(project_id)


def _save_final_render_job(project_id: str, job: FinalRenderJob) -> None:
    ctx = current_request_context()
    now = _utc_now_ms()
    job_dict = job.model_dump(mode="json")
    get_extensions().metadata_store.save_final_render(project_id, job_dict, now, ctx)
    _publish_project_event(project_id, "final_render_updated", job_dict, ctx)


def _ensure_videos_ready_for_upscale(manifest: Manifest) -> None:
    """Fail fast when mvdirector's upscale pass would silently skip shots.

    SongFilm's own approval flags can say "approved" while mvdirector still has the shot's
    video ``pending`` (for example after an interrupted full-resolution regeneration). The
    upscale pass skips such shots without an error and the final assembly then fails.
    """
    not_ready = [s.id for s in manifest.shots if not mvd_shot_is_ready(s)]
    if not_ready:
        shown = ", ".join(not_ready[:12]) + (" ..." if len(not_ready) > 12 else "")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"{len(not_ready)} shot(s) are not ready to upscale: their video is still "
                f"pending or has no selected take ({shown}). Finish or regenerate those "
                "shots first."
            ),
        )


def _ensure_all_videos_approved(
    project: Project,
    manifest: Manifest,
    meta: dict[str, Any],
    action_label: str,
    *,
    allow_cancelled_regen_pending: bool = False,
) -> None:
    stills_only = uses_stills_only(manifest, project.config)
    seeded_stills = dict(meta["still_approvals"])
    seeded_videos = dict(meta["video_approvals"])
    for s in manifest.shots:
        if s.review.decision is ReviewDecision.APPROVED:
            if stills_only and s.id not in seeded_stills:
                seeded_stills[s.id] = "approved"
            elif not stills_only and s.id not in seeded_videos:
                seeded_videos[s.id] = "approved"
    eff_stills, eff_videos = resolve_effective_approvals(
        manifest, project.config, seeded_stills, seeded_videos
    )
    if allow_cancelled_regen_pending and not stills_only:
        schema_ver = int(getattr(manifest, "approval_schema_version", 0) or 0)
        has_binding = "reviewer_approved_attempt" in AssetState.model_fields
        for s in manifest.shots:
            vid = s.video
            if (
                eff_videos.get(s.id) != "approved"
                and seeded_videos.get(s.id) == "approved"
                and vid.status is AssetStatus.PENDING
                and vid.selected_attempt is not None
                and vid.selected is not None
                and (
                    schema_ver < 1
                    or not has_binding
                    or (
                        getattr(vid, "is_reviewer_approved", False)
                        and getattr(vid, "reviewer_approved_attempt", None) == vid.selected_attempt
                        and getattr(vid, "reviewer_approved_shot_type", None) == s.type
                    )
                )
            ):
                eff_videos[s.id] = "approved"
    approval_map = eff_stills if stills_only else eff_videos
    asset_label = "hero stills" if stills_only else "video clips"
    unapproved = [s.id for s in manifest.shots if approval_map.get(s.id) != "approved"]
    if unapproved:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Approve all {asset_label} before {action_label} "
                f"(remaining: {', '.join(unapproved)})."
            ),
        )
    if stills_only:
        to_approve = [
            s.id
            for s in manifest.shots
            if s.still.selected is not None and s.review.decision is not ReviewDecision.APPROVED
        ]
    else:
        to_approve = [
            s.id
            for s in manifest.shots
            if s.video.selected is not None and s.review.decision is not ReviewDecision.APPROVED
        ]
    if to_approve:
        mvd_api.approve(project, to_approve)


def _run_assemble_with_remote_hook(
    project_id: str,
    project: Project,
    assemble_kwargs: Mapping[str, Any],
    *,
    demo_mode: bool,
) -> Path:
    """Invoke optional remote assembly hook, falling back cleanly to local ``mvd_api.assemble``."""
    remote_assemble = (
        getattr(get_extensions().execution_hook, "assemble_video", None) if not demo_mode else None
    )
    if callable(remote_assemble):
        try:
            remote_out = remote_assemble(
                project_id=project_id,
                project=project,
                assemble_kwargs=dict(assemble_kwargs),
            )
        except ComfyCancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Remote assembly hook failed for project %s (%s); falling back to local assembly.",
                _sanitize_log_value(project_id),
                _sanitize_log_value(exc),
            )
            remote_out = None
        if isinstance(remote_out, (Path, str)):
            cand = Path(remote_out)
            root_resolved = project.root.resolve()
            if (
                not cand.is_symlink()
                and cand.is_file()
                and cand.resolve().is_relative_to(root_resolved)
            ):
                return cand
    return mvd_api.assemble(project, **assemble_kwargs)


def assemble_project_video(
    project_id: str,
    *,
    force: bool = False,
    draft: bool = True,
    chapters: list[str] | None = None,
    rebuild_cache: bool = False,
) -> ProjectDetail:
    ctx = current_request_context()
    with get_extensions().lock_provider.acquire(project_id, ctx):
        meta = get_project_row(project_id)
        project = open_project(project_id)
        manifest = project.load_manifest()
        validated_chapters = _require_known_chapters(manifest, chapters)
        if rebuild_cache and manifest.mode is not ProjectMode.MIX:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Rebuild cache is only supported on mix-mode projects.",
            )
        if not force:
            _ensure_all_videos_approved(project, manifest, meta, "final assembly")

    op = OperationContext(
        operation="assemble",
        project_id=project_id,
        ctx=ctx,
        demo_mode=meta["demo_mode"],
        draft=draft,
        metadata={"force": force},
    )
    with (
        _claim_render_targets(project_id, []),
        scoped_project(project, op) as scoped,
    ):
        assemble_kwargs = resolve_stage_kwargs(
            "assemble",
            scoped,
            op,
            {
                "force": force,
                "draft": draft,
                "chapters": validated_chapters,
                "rebuild_cache": rebuild_cache,
            },
            target=mvd_api.assemble,
        )
        output_path = _run_assemble_with_remote_hook(
            project_id, scoped, assemble_kwargs, demo_mode=bool(meta["demo_mode"])
        )
    rel_output = project.rel(output_path)

    with get_extensions().lock_provider.acquire(project_id, ctx):
        fresh_meta = get_project_row(project_id)
        _save_project_meta(
            project_id,
            stage="assembled" if not force else fresh_meta["stage"],
            assembled_video_path=rel_output,
        )
    return build_project_detail(project_id)


def maybe_auto_assemble_draft(
    project_id: str,
    *,
    triggered_by_batch: bool = True,
) -> ProjectDetail | None:
    """Assemble a working draft cut when all shots have a selected video take or stills-only.

    Preserves editable ``video_approvals`` (never freezes approvals) and swallows assembly errors
    so a completed video generation batch is never marked failed by draft post-assembly.
    """
    ctx = current_request_context()
    meta = get_project_row(project_id)
    if _parse_project_mode_value(meta.get("mode")) is ProjectMode.MIX:
        return None
    existing_fr = meta.get("final_render")
    if isinstance(existing_fr, dict) and existing_fr.get("status") in ("queued", "running"):
        return None
    is_fr_active = getattr(get_extensions().job_runner, "is_final_render_active", None)
    if callable(is_fr_active) and is_fr_active(project_id, ctx):
        return None
    with _LIVE_PROGRESS_LOCK:
        active_prog = _LIVE_PROGRESS.get(project_id)
        if (
            active_prog
            and active_prog.get("active")
            and active_prog.get("operation") in ("assemble", "final_render")
        ):
            return None

    project = open_project(project_id, read_only=True)
    if project.config.mode == ProjectMode.MIX:
        return None
    if not project.state.has_manifest():
        return None
    manifest = project.load_manifest()
    if manifest.mode == ProjectMode.MIX:
        return None
    if not manifest.shots:
        return None
    stills_only = uses_stills_only(manifest, project.config)
    all_videos_ready = all(s.video.selected is not None for s in manifest.shots)
    if not (all_videos_ready or stills_only):
        return None

    try:
        detail = assemble_project_video(project_id, force=True, draft=True)
    except Exception:
        logger.warning(
            "Auto-draft assembly failed for project %s; keeping generated takes.",
            _sanitize_log_value(project_id),
            exc_info=True,
        )
        return None

    _publish_project_event(
        project_id,
        "stage_changed",
        {
            "old_stage": detail.stage,
            "new_stage": detail.stage,
            "assembled_video_path": detail.assembled_video_path,
            "working_draft": True,
            "triggered_by_batch": triggered_by_batch,
        },
        ctx,
    )
    return detail


def _upscale_resume_supported() -> bool:
    """True when the installed mvdirector fingerprints its upscales (``AssetState.upscaled_key``).

    Only then can a re-run tell which clips are still valid and skip them; an older mvdirector
    skips by take number alone, which would keep a stale result after a size or workflow change.
    """
    return "upscaled_key" in AssetState.model_fields


def _upscale_overwrite(job: FinalRenderJob) -> bool:
    """Upscale every clip again only when asked, or when mvdirector cannot tell what is valid."""
    return job.force_upscale or not _upscale_resume_supported()


def _upscale_concurrency_kwargs(project: Project) -> dict[str, Any]:
    """``max_concurrency`` for ``mvd_api.upscale``, once the installed mvdirector supports it.

    The open-source build stays at 1 (``ENFORCED_COMFY_MAX_CONCURRENCY``); a registered project
    scoper (hosted) may raise it, and each extra worker then leases its own endpoint.
    """
    if "max_concurrency" not in inspect.signature(mvd_api.upscale).parameters:
        return {}
    return {"max_concurrency": _effective_comfy_max_concurrency(project)}


#: shot id -> (status, upscaled_path, upscaled_from_attempt, attempts_allowed) of its video.
_VideoSnapshot = dict[str, tuple[AssetStatus, str | None, int | None, int]]


def _restore_unfinished_video_state(project: Project, snapshot: _VideoSnapshot) -> None:
    """Undo a full-resolution regeneration's reset for shots the stopped run never finished."""
    with project.edit_manifest() as editable:
        for shot in editable.shots:
            saved = snapshot.get(shot.id)
            if saved is None or shot.video.status is not AssetStatus.PENDING:
                continue
            (
                shot.video.status,
                shot.video.upscaled_path,
                shot.video.upscaled_from_attempt,
                shot.video.attempts_allowed,
            ) = saved


def _format_job_exception(exc: Exception) -> str:
    sanitize_job_error: Callable[[Exception], Any] | None = None
    with suppress(ImportError):
        from songfilm_enterprise.support_errors import sanitize_job_error as _sanitize_job_error

        sanitize_job_error = _sanitize_job_error
    if sanitize_job_error is not None:
        try:
            sanitized = sanitize_job_error(exc)
        except Exception:
            logger.warning("sanitize_job_error failed; falling back to default error formatting")
            sanitized = None
        if isinstance(sanitized, str) and sanitized.strip():
            return sanitized.strip()
    if isinstance(exc, HTTPException):
        if isinstance(exc.detail, dict):
            msg = exc.detail.get("message")
            if isinstance(msg, str) and msg.strip():
                return msg.strip()
            return json.dumps(exc.detail, default=str)
        return str(exc.detail)
    return str(exc) or type(exc).__name__


def _final_render_matches_run(
    project_id: str,
    expected_run_id: str | None,
) -> tuple[bool, bool]:
    """Return ``(owns_stored_job, is_cancelled)`` for the current stored ``final_render`` row."""
    try:
        meta = get_project_row(project_id)
    except HTTPException:
        return False, False
    existing = meta.get("final_render")
    if not isinstance(existing, dict):
        return False, False
    if expected_run_id is not None and existing.get("run_id") != expected_run_id:
        return False, False
    return True, existing.get("status") == "cancelled"


def _run_final_render_job(project_id: str, job: FinalRenderJob) -> None:
    ctx = current_request_context()
    job_runner = get_extensions().job_runner
    get_cancel_fn = getattr(job_runner, "current_cancel_event", None)
    runner_cancel = get_cancel_fn(project_id, ctx) if callable(get_cancel_fn) else None
    cancel_event = (
        runner_cancel if isinstance(runner_cancel, threading.Event) else threading.Event()
    )
    run_id = job.run_id
    video_snapshot: _VideoSnapshot | None = None
    cancel_stack = ExitStack()
    cancel_stack.enter_context(_register_active_run_cancel(project_id, cancel_event))
    try:
        with _FINAL_RENDER_LOCK:
            try:
                meta = get_project_row(project_id)
            except HTTPException:
                return
            owns_job, is_cancelled = _final_render_matches_run(project_id, run_id)
            if not owns_job or is_cancelled or job.status == "cancelled" or cancel_event.is_set():
                return
            job.status = "running"
            _save_final_render_job(project_id, job)

        op = OperationContext(
            operation="final_render",
            project_id=project_id,
            ctx=ctx,
            demo_mode=meta["demo_mode"],
            draft=False,
            metadata={"resolution": job.resolution, "mode": job.mode},
        )
        project = open_project(project_id)
        with (
            _track_live_progress(
                project_id,
                operation="final_render",
                label=f"Rendering final {job.resolution} master",
                total_items=max(1, job.total_shots),
            ),
            scoped_project(project, op) as scoped,
        ):
            if cancel_event.is_set():
                raise ComfyCancelledError("Final render cancelled.")
            manifest = scoped.load_manifest()
            _ensure_all_videos_approved(scoped, manifest, meta, "offline final render")

            safe_title = _safe_title(manifest.title)
            output_target = scoped.output_dir / f"{safe_title}_{job.resolution}.mp4"
            stills_only = uses_stills_only(manifest, scoped.config)

            if stills_only:
                if cancel_event.is_set():
                    raise ComfyCancelledError("Final render cancelled.")
                assemble_kwargs = resolve_stage_kwargs(
                    "assemble",
                    scoped,
                    op,
                    {
                        "output": output_target,
                        "force": False,
                        "draft": False,
                        "width": job.width,
                        "height": job.height,
                        "rebuild_cache": True,
                    },
                    target=mvd_api.assemble,
                )
                assembled = _run_assemble_with_remote_hook(
                    project_id, scoped, assemble_kwargs, demo_mode=bool(meta["demo_mode"])
                )
            elif job.mode == "upscale":
                provider = _comfy_provider(
                    project_id,
                    scoped,
                    demo_mode=meta["demo_mode"],
                    workload="upscale",
                )
                _ensure_videos_ready_for_upscale(scoped.load_manifest())
                job_lock = threading.Lock()

                def _on_upscale_done(shot_id: str, completed: int, total: int) -> None:
                    with job_lock:
                        if cancel_event.is_set() or job.status == "cancelled":
                            return
                        job.current_shot_id = shot_id
                        job.completed_shots = max(job.completed_shots, completed)
                        job.total_shots = total
                        with _FINAL_RENDER_LOCK:
                            owns_job, is_cancelled = _final_render_matches_run(project_id, run_id)
                            if owns_job and not is_cancelled:
                                _save_final_render_job(project_id, job)

                if cancel_event.is_set():
                    raise ComfyCancelledError("Final render cancelled.")
                with _demo_qc_context(meta["demo_mode"]):
                    upscale_kwargs = resolve_stage_kwargs(
                        "upscale",
                        scoped,
                        op,
                        {
                            "overwrite": _upscale_overwrite(job),
                            "width": job.width,
                            "height": job.height,
                            "on_shot_done": _on_upscale_done,
                            "comfy_provider": provider,
                            **_upscale_concurrency_kwargs(scoped),
                            **_mvd_run_guardrail_kwargs(
                                mvd_api.upscale,
                                scoped,
                                cancel_event=cancel_event,
                                lock_free=True,
                            ),
                        },
                        target=mvd_api.upscale,
                    )
                    mvd_api.upscale(scoped, **upscale_kwargs)
                if cancel_event.is_set():
                    raise ComfyCancelledError("Final render cancelled.")
                assemble_kwargs = resolve_stage_kwargs(
                    "assemble",
                    scoped,
                    op,
                    {
                        "output": output_target,
                        "force": False,
                        "draft": False,
                        "width": job.width,
                        "height": job.height,
                    },
                    target=mvd_api.assemble,
                )
                assembled = _run_assemble_with_remote_hook(
                    project_id, scoped, assemble_kwargs, demo_mode=bool(meta["demo_mode"])
                )
            else:
                final_shot_class = _classify_video_shot_class(
                    manifest,
                    draft=False,
                    opening_seconds=scoped.config.planning.opening_seconds,
                )
                provider = _comfy_provider(
                    project_id,
                    scoped,
                    demo_mode=meta["demo_mode"],
                    workload="video",
                    shot_class=final_shot_class,
                )
                target_config = scoped.config.model_copy(deep=True)
                target_config.video.width = job.width
                target_config.video.height = job.height
                fullres_project = Project(
                    scoped.root, target_config, state=scoped.state, storage=scoped.storage
                )
                video_snapshot = {}
                with fullres_project.edit_manifest() as editable:
                    for shot in editable.shots:
                        video_snapshot[shot.id] = (
                            shot.video.status,
                            shot.video.upscaled_path,
                            shot.video.upscaled_from_attempt,
                            shot.video.attempts_allowed,
                        )
                        shot.video.status = AssetStatus.PENDING
                        shot.video.upscaled_path = None
                        shot.video.upscaled_from_attempt = None
                        shot.video.attempts_allowed = len(
                            shot.video.attempts
                        ) + _video_attempt_budget(target_config, shot.start)

                finished_shots: set[str] = set()
                job_lock = threading.Lock()

                def _on_generate_event(event: RunEvent) -> None:
                    _publish_run_event(project_id, asdict(event), ctx)
                    if event.asset != AssetKind.VIDEO.value or not event.shot_id:
                        return
                    with job_lock:
                        if cancel_event.is_set() or job.status == "cancelled":
                            return
                        if event.kind == "attempt_started":
                            job.current_shot_id = event.shot_id
                            with _FINAL_RENDER_LOCK:
                                owns_job, is_cancelled = _final_render_matches_run(
                                    project_id, run_id
                                )
                                if owns_job and not is_cancelled:
                                    _save_final_render_job(project_id, job)
                        elif event.kind == "asset_passed":
                            finished_shots.add(event.shot_id)
                            job.completed_shots = len(finished_shots)
                            with _FINAL_RENDER_LOCK:
                                owns_job, is_cancelled = _final_render_matches_run(
                                    project_id, run_id
                                )
                                if owns_job and not is_cancelled:
                                    _save_final_render_job(project_id, job)

                if cancel_event.is_set():
                    raise ComfyCancelledError("Final render cancelled.")
                with _demo_qc_context(meta["demo_mode"]):
                    fullres_video_kwargs = resolve_stage_kwargs(
                        "videos",
                        fullres_project,
                        op,
                        {
                            "draft": False,
                            "observer": _on_generate_event,
                            "comfy_provider": provider,
                            "max_concurrency": _effective_comfy_max_concurrency(fullres_project),
                            **_mvd_run_guardrail_kwargs(
                                mvd_api.generate,
                                fullres_project,
                                cancel_event=cancel_event,
                                lock_free=True,
                            ),
                        },
                        target=mvd_api.generate,
                        positional_count=2,
                    )
                    result = mvd_api.generate(
                        fullres_project,
                        [AssetKind.VIDEO],
                        **fullres_video_kwargs,
                    )

                if cancel_event.is_set():
                    raise ComfyCancelledError("Final render cancelled.")
                ready_ids = [s.id for s in result.manifest.shots if s.video.selected is not None]
                if ready_ids:
                    mvd_api.approve(fullres_project, ready_ids)

                if cancel_event.is_set():
                    raise ComfyCancelledError("Final render cancelled.")
                fullres_assemble_kwargs = resolve_stage_kwargs(
                    "assemble",
                    fullres_project,
                    op,
                    {
                        "output": output_target,
                        "force": False,
                        "draft": False,
                        "width": job.width,
                        "height": job.height,
                    },
                    target=mvd_api.assemble,
                )
                assembled = _run_assemble_with_remote_hook(
                    project_id,
                    fullres_project,
                    fullres_assemble_kwargs,
                    demo_mode=bool(meta["demo_mode"]),
                )

        with _FINAL_RENDER_LOCK:
            owns_job, is_cancelled = _final_render_matches_run(project_id, run_id)
            if not owns_job:
                return
            if cancel_event.is_set() or is_cancelled:
                if video_snapshot:
                    with suppress(Exception):
                        _restore_unfinished_video_state(open_project(project_id), video_snapshot)
                if not is_cancelled:
                    job.status = "cancelled"
                    job.current_shot_id = None
                    job.error = None
                    job.finished_at = _utc_now_ms()
                    _save_final_render_job(project_id, job)
                return
            job.status = "completed"
            job.completed_shots = job.total_shots
            job.current_shot_id = None
            job.output_path = project.rel(assembled)
            job.finished_at = _utc_now_ms()
            _save_final_render_job(project_id, job)
    except ComfyCancelledError:
        logger.info(
            "Offline final render cancelled for project %s",
            _sanitize_log_value(project_id),
        )
        with _FINAL_RENDER_LOCK:
            owns_job, is_cancelled = _final_render_matches_run(project_id, run_id)
            if not owns_job:
                return
            if video_snapshot:
                with suppress(Exception):
                    _restore_unfinished_video_state(open_project(project_id), video_snapshot)
            if not is_cancelled:
                job.status = "cancelled"
                job.current_shot_id = None
                job.error = None
                job.finished_at = _utc_now_ms()
                with suppress(Exception):
                    _save_final_render_job(project_id, job)
    except Exception as exc:
        with _FINAL_RENDER_LOCK:
            owns_job, is_cancelled = _final_render_matches_run(project_id, run_id)
            if not owns_job:
                return
            if cancel_event.is_set() or is_cancelled:
                logger.info(
                    "Offline final render stopped after cancellation for project %s",
                    _sanitize_log_value(project_id),
                )
                if video_snapshot:
                    with suppress(Exception):
                        _restore_unfinished_video_state(open_project(project_id), video_snapshot)
                if not is_cancelled:
                    job.status = "cancelled"
                    job.current_shot_id = None
                    job.error = None
                    job.finished_at = _utc_now_ms()
                    with suppress(Exception):
                        _save_final_render_job(project_id, job)
                return
            logger.exception(
                "Offline final render failed for project %s",
                _sanitize_log_value(project_id),
            )
            if video_snapshot:
                with suppress(Exception):
                    _restore_unfinished_video_state(open_project(project_id), video_snapshot)
            job.status = "failed"
            job.current_shot_id = None
            job.error = redact_data_paths(_format_job_exception(exc))
            job.finished_at = _utc_now_ms()
            with suppress(Exception):
                _save_final_render_job(project_id, job)
    finally:
        cancel_stack.close()


def _check_final_render_conflicts(
    project_id: str,
    meta: Mapping[str, Any],
    ext: Any,
    ctx: RequestContext,
) -> None:
    existing = meta.get("final_render")
    if isinstance(existing, dict) and existing.get("status") in ("queued", "running"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A final render is already in progress for this project.",
        )
    is_active_fn = getattr(ext.job_runner, "is_final_render_active", None)
    if callable(is_active_fn) and is_active_fn(project_id, ctx):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The previous final render is still finishing cancellation cleanup. "
                "Try again in a moment."
            ),
        )
    existing_ap = meta.get("autopilot")
    if isinstance(existing_ap, dict) and existing_ap.get("status") in ("queued", "running"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot start a final render while Autopilot is running on this project.",
        )
    if _autopilot_worker_alive(project_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Autopilot is still finishing its current step. Try again in a moment.",
        )
    if is_project_busy(project_id):
        with _LIVE_PROGRESS_LOCK:
            live_entry = _LIVE_PROGRESS.get(project_id)
            live_op = (
                live_entry.get("operation") if live_entry and live_entry.get("active") else None
            )
        with _OSS_BACKGROUND_LOCK:
            has_oss_job = project_id in _OSS_ACTIVE_BACKGROUND_JOBS
        cancelled_final_render_unwinding = (
            isinstance(existing, dict)
            and existing.get("status") == "cancelled"
            and live_op == "final_render"
            and not has_oss_job
        )
        if not cancelled_final_render_unwinding:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Another generation or render job is already active for this project.",
            )


def start_final_render(
    project_id: str,
    *,
    resolution: FinalRenderResolution = "720p",
    force_upscale: bool = False,
) -> ProjectDetail:
    ctx = current_request_context()
    ext = get_extensions()
    _check_final_render_conflicts(project_id, get_project_row(project_id), ext, ctx)
    with ext.lock_provider.acquire(project_id, ctx):
        meta = get_project_row(project_id)
        _check_final_render_conflicts(project_id, meta, ext, ctx)
        is_active_fn = getattr(ext.job_runner, "is_final_render_active", None)

    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan and approve all video clips before starting the offline final render.",
        )
    manifest = project.load_manifest()
    width, height = FINAL_RENDER_DIMENSIONS[resolution]
    workflow_caps = _inspect_workflow_capabilities(project)
    mode: Any = "upscale" if workflow_caps.upscale_ready else "regenerate"
    if (
        mode == "upscale"
        and not uses_stills_only(manifest, project.config)
        and any(
            s.video.status is AssetStatus.PENDING
            and meta["video_approvals"].get(s.id) == "approved"
            for s in manifest.shots
        )
    ):
        _ensure_videos_ready_for_upscale(manifest)
    prev_fr = meta.get("final_render")
    allow_cancelled_regen_pending = bool(
        mode == "regenerate"
        and isinstance(prev_fr, Mapping)
        and prev_fr.get("mode") == "regenerate"
        and prev_fr.get("status") == "cancelled"
    )
    _ensure_all_videos_approved(
        project,
        manifest,
        meta,
        "offline final render",
        allow_cancelled_regen_pending=allow_cancelled_regen_pending,
    )
    if mode == "upscale" and not uses_stills_only(manifest, project.config):
        # Re-read: the approval step above may have updated review decisions on disk.
        _ensure_videos_ready_for_upscale(project.load_manifest())
    ext.execution_hook.check_policy(
        "start_final_render",
        {
            "project_id": project_id,
            "resolution": resolution,
            "mode": mode,
            "total_shots": len(manifest.shots),
        },
        ctx,
    )
    job = FinalRenderJob(
        run_id=uuid.uuid4().hex,
        status="queued",
        resolution=resolution,
        width=width,
        height=height,
        mode=mode,
        force_upscale=force_upscale,
        completed_shots=0,
        total_shots=len(manifest.shots),
        started_at=_utc_now_ms(),
    )
    with _FINAL_RENDER_LOCK:
        latest_meta = get_project_row(project_id)
        latest_fr = latest_meta.get("final_render")
        if isinstance(latest_fr, dict) and latest_fr.get("status") in ("queued", "running"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A final render is already in progress for this project.",
            )
        if callable(is_active_fn) and is_active_fn(project_id, ctx):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The previous final render is still finishing cancellation cleanup. "
                    "Try again in a moment."
                ),
            )
        _save_final_render_job(project_id, job)
    try:
        ext.job_runner.submit_final_render(
            project_id,
            job,
            lambda: _run_final_render_job(project_id, job),
            ctx,
        )
    except Exception as exc:
        with _FINAL_RENDER_LOCK:
            owns_job, is_cancelled = _final_render_matches_run(project_id, job.run_id)
            if owns_job and not is_cancelled:
                job.status = "failed"
                job.error = redact_data_paths(_format_job_exception(exc))
                job.finished_at = _utc_now_ms()
                with suppress(Exception):
                    _save_final_render_job(project_id, job)
        raise
    return build_project_detail(project_id)


def cancel_final_render(project_id: str) -> ProjectDetail:
    """Cooperatively cancel an active or queued offline final render job."""
    ctx = current_request_context()
    _ = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "cancel_final_render",
        {"project_id": project_id},
        ctx,
    )
    was_active = False
    demo_mode = True
    with _FINAL_RENDER_LOCK:
        meta = get_project_row(project_id)
        demo_mode = bool(meta["demo_mode"])
        existing = meta.get("final_render")
        was_active = isinstance(existing, dict) and existing.get("status") in (
            "queued",
            "running",
        )
        if was_active:
            job = FinalRenderJob.model_validate(existing)
            job.status = "cancelled"
            job.current_shot_id = None
            job.error = None
            job.finished_at = _utc_now_ms()
            _save_final_render_job(project_id, job)
    if was_active:
        _set_project_active_cancel_events(project_id)
        cancel_fn = getattr(get_extensions().job_runner, "cancel_final_render", None)
        if callable(cancel_fn):
            try:
                cancel_fn(project_id, ctx)
            except Exception as exc:  # noqa: BLE001 - best-effort runner cancel
                logger.debug("JobRunner.cancel_final_render failed: %s", exc)
        if not demo_mode:
            try:
                interrupt_project_comfy(project_id)
            except Exception as exc:  # noqa: BLE001 - best-effort interrupt must not block cancel
                logger.debug(
                    "Best-effort ComfyUI interrupt during final render cancel failed: %s",
                    exc,
                )
    return build_project_detail(project_id)


# --- 1-Click Autopilot Orchestrator ------------------------------------------

_AUTOPILOT_LOCK = threading.Lock()
_AUTOPILOT_PAUSE_EVENTS: dict[str, threading.Event] = {}
# Live worker thread per project. A paused run keeps executing its current step (a stills or
# video batch can take minutes in Live Mode) before it notices the pause, so "paused" in the
# metadata store does not mean the worker has exited.
_AUTOPILOT_THREADS: dict[str, threading.Thread] = {}


def _autopilot_worker_alive(project_id: str) -> bool:
    with _AUTOPILOT_LOCK:
        thread = _AUTOPILOT_THREADS.get(project_id)
        return thread is not None and thread.is_alive()


def is_autopilot_active(project_id: str) -> bool:
    """Return True when Autopilot is actively queued/running or its worker thread is alive.

    ``paused_at_checkpoint`` (and ``paused``/``completed``/``failed``) are non-blocking so users
    can lock cast/sets, fix failed stills, or adjust prompts at checkpoints.
    """
    meta = get_project_row(project_id)
    existing_ap = meta.get("autopilot")
    if isinstance(existing_ap, dict) and existing_ap.get("status") in ("queued", "running"):
        return True
    return _autopilot_worker_alive(project_id)


def _normalize_checkpoints(
    checkpoints: Sequence[AutopilotCheckpoint] | None,
) -> list[AutopilotCheckpoint]:
    if not checkpoints:
        return []
    deduped: list[AutopilotCheckpoint] = []
    for cp in checkpoints:
        if cp not in deduped:
            deduped.append(cp)
    return deduped


def _normalize_section_label(raw: str | None) -> str:
    if not raw:
        return ""
    return unicodedata.normalize("NFKC", raw).strip().casefold()


def _base_section_label(raw: str | None) -> str:
    norm = _normalize_section_label(raw)
    if "[" in norm:
        norm = norm.split("[", 1)[0].strip()
    return norm


def _resolve_hero_section_targets(
    project: Project,
    manifest: Manifest,
    requested_section: str | None,
) -> tuple[str | None, list[str] | None, list[str] | None]:
    """Resolve the hero section name, shot IDs, and (for mix mode) chapter IDs."""
    if not manifest.shots:
        return (requested_section, None, None)

    if manifest.mode is ProjectMode.MIX and manifest.chapters:
        wanted_norm = _normalize_section_label(requested_section)
        chosen_ch = None
        if wanted_norm:
            for ch in manifest.chapters:
                if (
                    _normalize_section_label(ch.id) == wanted_norm
                    or _normalize_section_label(ch.title) == wanted_norm
                ):
                    chosen_ch = ch
                    break
        if chosen_ch is None:
            chosen_ch = manifest.chapters[0]
        return (
            chosen_ch.title or chosen_ch.id,
            manifest.shots_for_chapters([chosen_ch.id]),
            [chosen_ch.id],
        )

    ordered_sections: list[str] = []
    seen_sections: set[str] = set()
    for shot in manifest.shots:
        sec = (shot.section or "").strip()
        if not sec:
            continue
        norm = _normalize_section_label(sec)
        if norm not in seen_sections:
            seen_sections.add(norm)
            ordered_sections.append(sec)

    chosen_section: str | None = None
    wanted_norm = _normalize_section_label(requested_section)
    wanted_base = _base_section_label(requested_section)
    if wanted_norm and ordered_sections:
        for sec in ordered_sections:
            if _normalize_section_label(sec) == wanted_norm:
                chosen_section = sec
                break
        if chosen_section is None and wanted_base:
            for sec in ordered_sections:
                if _base_section_label(sec) == wanted_base:
                    chosen_section = sec
                    break

    if chosen_section is None and ordered_sections:
        hook_tokens = ("chorus", "hook", "drop")
        hook_candidates = [
            sec
            for sec in ordered_sections
            if any(tok in _normalize_section_label(sec) for tok in hook_tokens)
        ]
        if hook_candidates:
            for sec in hook_candidates:
                sec_norm = _normalize_section_label(sec)
                if any(
                    _normalize_section_label(s.section) == sec_norm and s.type is ShotType.LIPSYNC
                    for s in manifest.shots
                ):
                    chosen_section = sec
                    break
            if chosen_section is None:
                chosen_section = hook_candidates[0]
        else:
            # Prefer a section with lipsync/vocal activity if present, else first section.
            for sec in ordered_sections:
                sec_norm = _normalize_section_label(sec)
                if any(
                    _normalize_section_label(s.section) == sec_norm and s.type is ShotType.LIPSYNC
                    for s in manifest.shots
                ):
                    chosen_section = sec
                    break
            if chosen_section is None:
                chosen_section = ordered_sections[0]

    if chosen_section is not None:
        chosen_norm = _normalize_section_label(chosen_section)
        chosen_base = _base_section_label(chosen_section)
        shot_ids = [
            s.id for s in manifest.shots if _normalize_section_label(s.section) == chosen_norm
        ]
        if not shot_ids and chosen_base:
            shot_ids = [
                s.id for s in manifest.shots if _base_section_label(s.section) == chosen_base
            ]
        if shot_ids:
            return (chosen_section, shot_ids, None)

    # Fallback when shots lack section tags: pick a small representative opening slice.
    fallback_shots = manifest.shots[: min(4, len(manifest.shots))]
    return (requested_section or "Opening", [s.id for s in fallback_shots], None)


def _still_passed_qc(shot: Shot, still_approvals: Mapping[str, str]) -> bool:
    if still_approvals.get(shot.id) == "rejected":
        return False
    if still_approvals.get(shot.id) == "approved":
        return shot.still.selected is not None
    if shot.still.accepted_by_reviewer and shot.still.selected is not None:
        return True
    if shot.still.status is not AssetStatus.PASSED or shot.still.selected is None:
        return False
    qc = shot.still.selected.qc
    return qc is None or bool(qc.passed)


def _compute_stills_qc_stats(
    manifest: Manifest,
    still_approvals: Mapping[str, str],
) -> tuple[float, list[str]]:
    total = len(manifest.shots)
    if total == 0:
        return (1.0, [])
    failed_ids = [s.id for s in manifest.shots if not _still_passed_qc(s, still_approvals)]
    passed_count = total - len(failed_ids)
    return (round(passed_count / total, 4), failed_ids)


def _get_pause_event(project_id: str, *, reset: bool = False) -> threading.Event:
    with _AUTOPILOT_LOCK:
        ev = _AUTOPILOT_PAUSE_EVENTS.get(project_id)
        if ev is None or reset:
            ev = threading.Event()
            _AUTOPILOT_PAUSE_EVENTS[project_id] = ev
        return ev


def _save_autopilot_job(project_id: str, job: AutopilotJob) -> None:
    ctx = current_request_context()
    now = _utc_now_ms()
    job_dict = job.model_dump(mode="json")
    get_extensions().metadata_store.update_project(
        project_id, {"autopilot": job_dict, "updated_at": now}, ctx
    )
    _publish_project_event(project_id, "autopilot_updated", job_dict, ctx)


def _run_checkpoint_autopilot_job(
    project_id: str,
    job: AutopilotJob,
    *,
    video_style: VideoStyle | None = None,
    mode: ProjectMode | None = None,
    pause_event: threading.Event,
    autopilot_cancel_event: threading.Event,
    save_fn: Callable[[], None],
    check_paused_fn: Callable[[], bool],
    skip_casting_prepare: bool = False,
    skip_stills_qc_pause: bool = False,
) -> None:
    ctx = current_request_context()
    initial_stage = str(get_project_row(project_id)["stage"])

    def _pause_at_checkpoint(
        checkpoint: AutopilotCheckpoint,
        *,
        step_name: str,
        stage_name: str,
        output_path: str | None = None,
    ) -> None:
        with _AUTOPILOT_LOCK:
            if pause_event.is_set():
                autopilot_cancel_event.set()
                job.status = "paused"
                job.current_shot_id = None
                job.error = None
                job.finished_at = _utc_now_ms()
                _save_autopilot_job(project_id, job)
                return
            job.status = "paused_at_checkpoint"
            job.active_checkpoint = checkpoint
            job.current_step = step_name
            job.current_shot_id = None
            if output_path is not None:
                job.output_path = output_path
            job.finished_at = _utc_now_ms()
            _save_autopilot_job(project_id, job)
        stage_payload: dict[str, Any] = {
            "old_stage": initial_stage,
            "new_stage": stage_name,
            "checkpoint": checkpoint,
        }
        if output_path is not None:
            stage_payload["assembled_video_path"] = output_path
        _publish_project_event(project_id, "stage_changed", stage_payload, ctx)

    # --- Wave 1: Story Treatment / Plan & Prepare Cast/Sets ---
    if check_paused_fn():
        return

    project = open_project(project_id, read_only=True)
    effective_mode = mode if mode is not None else project.config.mode
    has_existing_manifest = project.state.has_manifest()
    existing_manifest = project.load_manifest() if has_existing_manifest else None
    style_or_mode_changed = (
        video_style is not None and project.config.planning.video_style != video_style
    ) or (mode is not None and project.config.mode != mode)
    needs_full_or_treatment = not has_existing_manifest or style_or_mode_changed
    has_treatment_without_shots = (
        existing_manifest is not None
        and not style_or_mode_changed
        and effective_mode is not ProjectMode.MIX
        and len(existing_manifest.shots) == 0
    )
    will_pause_at_treatment = (
        "treatment" in job.checkpoints
        and effective_mode is not ProjectMode.MIX
        and (needs_full_or_treatment or has_treatment_without_shots)
    )

    job.status = "running"
    job.active_checkpoint = None
    job.step_index = 1
    job.current_step = "treatment" if will_pause_at_treatment else "plan"
    save_fn()

    if check_paused_fn():
        return

    if will_pause_at_treatment:
        if needs_full_or_treatment:
            detail = analyze_and_plan_prompts(
                project_id,
                force=True,
                phase="treatment",
                mode=mode,
                video_style=video_style,
            )
        else:
            detail = build_project_detail(project_id)
        if check_paused_fn():
            return
        _pause_at_checkpoint("treatment", step_name="treatment", stage_name=detail.stage)
        return

    if has_treatment_without_shots:
        detail = analyze_and_plan_prompts(
            project_id,
            force=True,
            phase="shots",
            mode=mode,
            video_style=video_style,
        )
    elif needs_full_or_treatment:
        detail = analyze_and_plan_prompts(
            project_id,
            force=True,
            mode=mode,
            video_style=video_style,
        )
    else:
        detail = build_project_detail(project_id)

    if detail.manifest:
        job.total_shots = len(detail.manifest.shots)

    if check_paused_fn():
        return

    if (
        not skip_casting_prepare
        and detail.manifest is not None
        and detail.mode is not ProjectMode.MIX
    ):
        fresh_project = open_project(project_id, read_only=True)
        missing_casting = _collect_missing_casting_tasks(
            fresh_project,
            detail.manifest,
            include_plates=True,
            include_characters=True,
        )
        if missing_casting:
            job.step_index = 2
            job.current_step = "casting"
            save_fn()
            detail = prepare_all_casting(project_id)

    if check_paused_fn():
        return

    if "casting" in job.checkpoints:
        _pause_at_checkpoint("casting", step_name="casting", stage_name=detail.stage)
        return

    # --- Wave 2: Optional Hero Section Proof ---
    if "hero_section" in job.checkpoints:
        job.step_index = 2
        job.current_step = "hero_section"
        save_fn()

        if not detail.prompts_approved:
            detail = approve_still_prompts(project_id)

        if check_paused_fn():
            return

        project = open_project(project_id, read_only=True)
        manifest = project.load_manifest()
        resolved_section, hero_shot_ids, hero_chapters = _resolve_hero_section_targets(
            project, manifest, job.hero_section_name
        )
        job.hero_section_name = resolved_section
        save_fn()

        if hero_shot_ids:
            pending_hero_stills = [
                sid
                for sid in hero_shot_ids
                if manifest.shot(sid).still.status is AssetStatus.PENDING
            ]
            if pending_hero_stills:
                stills_chapters = (
                    hero_chapters
                    if (hero_chapters and len(pending_hero_stills) == len(hero_shot_ids))
                    else None
                )
                detail = generate_project_stills(
                    project_id,
                    shot_ids=pending_hero_stills,
                    chapters=stills_chapters,
                    skip_preflight=True,
                    draft=job.draft,
                )

        if check_paused_fn():
            return

        meta = get_project_row(project_id)
        project = open_project(project_id, read_only=False)
        manifest = project.load_manifest()
        hero_set = set(hero_shot_ids or [])
        still_approvals = dict(meta["still_approvals"])
        video_approvals = dict(meta["video_approvals"])
        hero_shots = [s for s in manifest.shots if s.id in hero_set]
        hero_failed_ids = [s.id for s in hero_shots if not _still_passed_qc(s, still_approvals)]
        hero_failed_set = set(hero_failed_ids)
        hero_qc_pass_rate = (
            round((len(hero_shots) - len(hero_failed_ids)) / len(hero_shots), 4)
            if hero_shots
            else 1.0
        )
        job.qc_pass_rate = hero_qc_pass_rate
        job.stills_qc_pass_rate = hero_qc_pass_rate
        job.failed_shot_ids = hero_failed_ids
        save_fn()

        stills_only = uses_stills_only(manifest, project.config)
        hero_approved_ids: list[str] = []
        for shot in hero_shots:
            if shot.id not in hero_failed_set and shot.still.selected is not None:
                still_approvals[shot.id] = "approved"
                hero_approved_ids.append(shot.id)
                if stills_only:
                    video_approvals[shot.id] = "approved"

        if stills_only:
            if hero_approved_ids:
                mvd_api.approve(project, hero_approved_ids)
            _save_project_meta(
                project_id,
                stage="videos_review",
                still_approvals=still_approvals,
                video_approvals=video_approvals,
                video_prompts_approved=True,
            )
        else:
            _save_project_meta(
                project_id,
                stage="videos_review",
                still_approvals=still_approvals,
                video_prompts_approved=True,
            )
            pending_hero_videos = [
                sid
                for sid in (hero_shot_ids or [])
                if sid not in hero_failed_set
                and manifest.shot(sid).still.selected is not None
                and manifest.shot(sid).video.status is AssetStatus.PENDING
            ]
            if pending_hero_videos:
                video_kwargs: dict[str, Any] = {
                    "shot_ids": pending_hero_videos,
                    "draft": job.draft,
                }
                if hero_chapters and len(pending_hero_videos) == len(hero_shot_ids or []):
                    video_kwargs["chapters"] = hero_chapters
                if _mvd_target_accepts(generate_project_videos, "auto_draft_assemble"):
                    video_kwargs["auto_draft_assemble"] = False
                detail = generate_project_videos(project_id, **video_kwargs)

        if check_paused_fn():
            return

        project_after_hero = open_project(project_id, read_only=True)
        manifest_after_hero = project_after_hero.load_manifest()
        has_hero_media = bool(hero_approved_ids and stills_only) or any(
            manifest_after_hero.shot(sid).video.selected is not None
            for sid in (hero_shot_ids or [])
        )
        if has_hero_media:
            detail = assemble_project_video(
                project_id,
                force=True,
                draft=True,
                chapters=hero_chapters,
            )
        else:
            detail = build_project_detail(project_id)
        if detail.manifest:
            job.total_shots = len(detail.manifest.shots)
            job.completed_shots = sum(
                1 for s in detail.manifest.shots if s.video.selected is not None
            )
        _pause_at_checkpoint(
            "hero_section",
            step_name="hero_section",
            stage_name=detail.stage,
            output_path=detail.assembled_video_path,
        )
        return

    # --- Wave 3: Remaining Stills, QC Gate, Draft Clips & Screening Room ---
    if not detail.prompts_approved:
        detail = approve_still_prompts(project_id)

    if check_paused_fn():
        return

    job.step_index = 3
    job.current_step = "stills"
    save_fn()

    project = open_project(project_id, read_only=True)
    manifest = project.load_manifest()
    pending_still_ids = [s.id for s in manifest.shots if s.still.status is AssetStatus.PENDING]
    if pending_still_ids:
        still_kwargs: dict[str, Any] = {
            "skip_preflight": True,
            "draft": job.draft,
        }
        if _mvd_target_accepts(generate_project_stills, "pending_only"):
            still_kwargs["pending_only"] = True
        else:
            still_kwargs["shot_ids"] = pending_still_ids
        detail = generate_project_stills(project_id, **still_kwargs)

    if check_paused_fn():
        return

    meta = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    manifest = project.load_manifest()
    stills_qc_pass_rate, failed_shot_ids = _compute_stills_qc_stats(
        manifest, meta["still_approvals"]
    )
    job.total_shots = len(manifest.shots)
    job.completed_shots = len(manifest.shots) - len(failed_shot_ids)
    job.qc_pass_rate = stills_qc_pass_rate
    job.stills_qc_pass_rate = stills_qc_pass_rate
    job.failed_shot_ids = failed_shot_ids
    save_fn()

    if not skip_stills_qc_pause and (
        "stills" in job.checkpoints or stills_qc_pass_rate < job.auto_continue_if_qc_pass_rate_gte
    ):
        _pause_at_checkpoint("stills", step_name="stills", stage_name=detail.stage)
        return

    # Auto-approve stills when QC gate passes (or after user resumed from "stills" checkpoint).
    if any(s.still.attempts for s in manifest.shots):
        detail = approve_all_stills(project_id)

    if check_paused_fn():
        return

    project = open_project(project_id, read_only=True)
    manifest = project.load_manifest()
    stills_only = uses_stills_only(manifest, project.config)
    if not stills_only:
        job.step_index = 4
        job.current_step = "videos"
        save_fn()
        if not detail.video_prompts_approved:
            try:
                detail = approve_video_prompts(project_id)
            except HTTPException:
                _save_project_meta(
                    project_id,
                    stage="videos_review",
                    video_prompts_approved=True,
                )
        pending_video_ids = [s.id for s in manifest.shots if s.video.status is AssetStatus.PENDING]
        if pending_video_ids:
            video_kwargs = {"draft": job.draft}
            if _mvd_target_accepts(generate_project_videos, "pending_only"):
                video_kwargs["pending_only"] = True
            else:
                video_kwargs["shot_ids"] = pending_video_ids
            if _mvd_target_accepts(generate_project_videos, "auto_draft_assemble"):
                video_kwargs["auto_draft_assemble"] = False
            detail = generate_project_videos(project_id, **video_kwargs)
            if detail.manifest:
                job.completed_shots = sum(
                    1 for s in detail.manifest.shots if s.video.selected is not None
                )
                save_fn()

    if check_paused_fn():
        return

    # Auto-CPU Draft Assembly preserving editable video_approvals (Working Draft Cut).
    job.step_index = 5
    job.current_step = "assemble"
    save_fn()
    detail = assemble_project_video(project_id, force=True, draft=True)
    prev_stage = detail.stage
    if detail.assembled_video_path and detail.stage != "assembled":
        _save_project_meta(project_id, stage="assembled")
        detail = build_project_detail(project_id)

    if check_paused_fn():
        return

    with _AUTOPILOT_LOCK:
        if pause_event.is_set():
            job.status = "paused"
            job.current_shot_id = None
            job.error = None
            job.finished_at = _utc_now_ms()
            _save_autopilot_job(project_id, job)
            return
        job.step_index = job.total_steps
        job.current_step = "completed"
        job.status = "completed"
        job.active_checkpoint = "screening_room"
        job.completed_shots = job.total_shots
        job.current_shot_id = None
        job.output_path = detail.assembled_video_path
        job.finished_at = _utc_now_ms()
        _save_autopilot_job(project_id, job)

    _publish_project_event(
        project_id,
        "stage_changed",
        {
            "old_stage": prev_stage,
            "new_stage": detail.stage,
            "assembled_video_path": detail.assembled_video_path,
            "checkpoint": "screening_room",
            "working_draft": True,
        },
        ctx,
    )


def _run_autopilot_job(
    project_id: str,
    job: AutopilotJob,
    *,
    video_style: VideoStyle | None = None,
    mode: ProjectMode | None = None,
    pause_event: threading.Event,
    skip_casting_prepare: bool = False,
    skip_stills_qc_pause: bool = False,
) -> None:
    autopilot_cancel_event = threading.Event()

    def _save() -> None:
        # pause_autopilot() already recorded "paused"; progress saves from the step that is
        # still finishing must not flip the stored status back to "running".
        with _AUTOPILOT_LOCK:
            if job.status == "running" and pause_event.is_set():
                return
            _save_autopilot_job(project_id, job)

    def _check_paused() -> bool:
        with _AUTOPILOT_LOCK:
            if not pause_event.is_set():
                return False
            autopilot_cancel_event.set()
            job.status = "paused"
            job.current_shot_id = None
            job.error = None
            job.finished_at = _utc_now_ms()
            _save_autopilot_job(project_id, job)
            return True

    try:
        with _register_active_run_cancel(project_id, autopilot_cancel_event):
            if job.checkpoints:
                _run_checkpoint_autopilot_job(
                    project_id,
                    job,
                    video_style=video_style,
                    mode=mode,
                    pause_event=pause_event,
                    autopilot_cancel_event=autopilot_cancel_event,
                    save_fn=_save,
                    check_paused_fn=_check_paused,
                    skip_casting_prepare=skip_casting_prepare,
                    skip_stills_qc_pause=skip_stills_qc_pause,
                )
                return

            job.status = "running"
            job.step_index = 1
            job.current_step = "plan"
            _save()

            if _check_paused():
                return

            project = open_project(project_id, read_only=True)
            needs_plan = (
                not project.state.has_manifest()
                or (video_style is not None and project.config.planning.video_style != video_style)
                or (mode is not None and project.config.mode != mode)
            )
            if needs_plan:
                detail = analyze_and_plan_prompts(
                    project_id,
                    force=True,
                    mode=mode,
                    video_style=video_style,
                )
            else:
                detail = build_project_detail(project_id)

            if detail.manifest:
                job.total_shots = len(detail.manifest.shots)

            if _check_paused():
                return

            job.step_index = 2
            job.current_step = "approve_prompts"
            _save()
            if not detail.prompts_approved:
                detail = approve_still_prompts(project_id)

            if _check_paused():
                return

            job.step_index = 3
            job.current_step = "stills"
            _save()
            detail = generate_project_stills(project_id, skip_preflight=True, draft=job.draft)
            if detail.manifest:
                job.total_shots = len(detail.manifest.shots)
                job.completed_shots = sum(
                    1 for s in detail.manifest.shots if s.still.selected is not None
                )
                _save()

            if _check_paused():
                return

            detail = approve_all_stills(project_id)

            if _check_paused():
                return

            stills_only_mix = (
                detail.mode is ProjectMode.MIX
                and detail.pipeline_settings.mix_visual_source == "stills"
            )
            if not stills_only_mix:
                job.step_index = 4
                job.current_step = "videos"
                _save()
                if not detail.video_prompts_approved:
                    approve_video_prompts(project_id)
                detail = generate_project_videos(project_id, draft=job.draft)
                if detail.manifest:
                    job.completed_shots = sum(
                        1 for s in detail.manifest.shots if s.video.selected is not None
                    )
                    _save()

                if _check_paused():
                    return

                detail = approve_all_videos(project_id)

            if _check_paused():
                return

            job.step_index = 5
            job.current_step = "assemble"
            _save()
            detail = assemble_project_video(project_id, force=True, draft=job.draft)
            if detail.assembled_video_path and detail.stage != "assembled":
                _save_project_meta(project_id, stage="assembled")

            if _check_paused():
                return

            with _AUTOPILOT_LOCK:
                if pause_event.is_set():
                    job.status = "paused"
                    job.current_shot_id = None
                    job.error = None
                    job.finished_at = _utc_now_ms()
                    _save_autopilot_job(project_id, job)
                    return
                job.step_index = job.total_steps
                job.current_step = "completed"
                job.status = "completed"
                job.completed_shots = job.total_shots
                job.current_shot_id = None
                job.output_path = detail.assembled_video_path
                job.finished_at = _utc_now_ms()
                _save_autopilot_job(project_id, job)
    except ComfyCancelledError as exc:
        if _check_paused():
            return
        logger.info(
            "Autopilot run cancelled for project %s",
            _sanitize_log_value(project_id),
        )
        with _AUTOPILOT_LOCK:
            if pause_event.is_set():
                job.status = "paused"
                job.current_shot_id = None
                job.error = None
                job.finished_at = _utc_now_ms()
                with suppress(Exception):
                    _save_autopilot_job(project_id, job)
                return
            job.status = "failed"
            job.current_shot_id = None
            job.error = redact_data_paths(_format_job_exception(exc))
            job.finished_at = _utc_now_ms()
            with suppress(Exception):
                _save_autopilot_job(project_id, job)
    except Exception as exc:
        if _check_paused():
            return
        logger.exception(
            "Autopilot run failed for project %s",
            _sanitize_log_value(project_id),
        )
        with _AUTOPILOT_LOCK:
            if pause_event.is_set():
                job.status = "paused"
                job.current_shot_id = None
                job.error = None
                job.finished_at = _utc_now_ms()
                with suppress(Exception):
                    _save_autopilot_job(project_id, job)
                return
            job.status = "failed"
            job.current_shot_id = None
            job.error = redact_data_paths(_format_job_exception(exc))
            job.finished_at = _utc_now_ms()
            with suppress(Exception):
                _save_autopilot_job(project_id, job)
    finally:
        with _AUTOPILOT_LOCK:
            if _AUTOPILOT_PAUSE_EVENTS.get(project_id) is pause_event:
                _AUTOPILOT_PAUSE_EVENTS.pop(project_id, None)


def _launch_autopilot_thread(
    project_id: str,
    job: AutopilotJob,
    *,
    video_style: VideoStyle | None = None,
    mode: ProjectMode | None = None,
    pause_event: threading.Event,
    skip_casting_prepare: bool = False,
    skip_stills_qc_pause: bool = False,
) -> None:
    _save_autopilot_job(project_id, job)
    copied_ctx = contextvars.copy_context()

    def _worker() -> None:
        try:
            copied_ctx.run(
                _run_autopilot_job,
                project_id,
                job,
                video_style=video_style,
                mode=mode,
                pause_event=pause_event,
                skip_casting_prepare=skip_casting_prepare,
                skip_stills_qc_pause=skip_stills_qc_pause,
            )
        finally:
            with _AUTOPILOT_LOCK:
                if _AUTOPILOT_THREADS.get(project_id) is threading.current_thread():
                    _AUTOPILOT_THREADS.pop(project_id, None)

    thread = threading.Thread(target=_worker, name=f"songfilm-autopilot-{project_id}", daemon=True)
    with _AUTOPILOT_LOCK:
        _AUTOPILOT_THREADS[project_id] = thread
    try:
        thread.start()
    except Exception as exc:
        with _AUTOPILOT_LOCK:
            if _AUTOPILOT_THREADS.get(project_id) is thread:
                _AUTOPILOT_THREADS.pop(project_id, None)
            if _AUTOPILOT_PAUSE_EVENTS.get(project_id) is pause_event:
                _AUTOPILOT_PAUSE_EVENTS.pop(project_id, None)
        job.status = "failed"
        job.error = redact_data_paths(_format_job_exception(exc))
        job.finished_at = _utc_now_ms()
        with suppress(Exception):
            _save_autopilot_job(project_id, job)
        raise


def _check_autopilot_start_conflicts(
    project_id: str,
    meta: Mapping[str, Any],
    *,
    resume: bool = False,
) -> None:
    if resume:
        if _autopilot_worker_alive(project_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The paused Autopilot run is still finishing its current step. "
                    "Try again in a moment."
                ),
            )
        existing_fr = meta.get("final_render")
        if isinstance(existing_fr, dict) and existing_fr.get("status") in ("queued", "running"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot resume Autopilot while an offline final render is in progress.",
            )
        existing_ap = meta.get("autopilot")
        if isinstance(existing_ap, dict) and existing_ap.get("status") in ("queued", "running"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Autopilot is already running for this project.",
            )
    else:
        existing_ap = meta.get("autopilot")
        if isinstance(existing_ap, dict) and existing_ap.get("status") in ("queued", "running"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Autopilot is already running for this project.",
            )
        if _autopilot_worker_alive(project_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The paused Autopilot run is still finishing its current step. "
                    "Try again in a moment."
                ),
            )
        existing_fr = meta.get("final_render")
        if isinstance(existing_fr, dict) and existing_fr.get("status") in ("queued", "running"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot start Autopilot while an offline final render is in progress.",
            )
    if is_project_busy(project_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another generation or render job is already active for this project.",
        )


def start_autopilot(
    project_id: str,
    *,
    draft: bool = True,
    video_style: VideoStyle | None = None,
    mode: ProjectMode | None = None,
    checkpoints: Sequence[AutopilotCheckpoint] | None = None,
    hero_section_name: str | None = None,
    auto_continue_if_qc_pass_rate_gte: float = 0.85,
) -> ProjectDetail:
    """Start a background Autopilot run (legacy 1-click when ``checkpoints`` is empty)."""
    ctx = current_request_context()
    _check_autopilot_start_conflicts(project_id, get_project_row(project_id), resume=False)
    with get_extensions().lock_provider.acquire(project_id, ctx):
        meta = get_project_row(project_id)
        _check_autopilot_start_conflicts(project_id, meta, resume=False)
        existing_ap = meta.get("autopilot")

        project = open_project(project_id, read_only=True)
        ap_mix = _resolve_project_file_no_symlink(project, project.config.inputs.mix)
        if ap_mix is None or not ap_mix.is_file():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Upload or prepare an audio track before starting Autopilot.",
            )

        get_extensions().execution_hook.check_policy(
            "start_autopilot",
            {
                "project_id": project_id,
                "draft": draft,
                "video_style": video_style.value if video_style else None,
                "mode": mode.value if mode else project.config.mode.value,
            },
            ctx,
        )

        normalized_checkpoints = _normalize_checkpoints(checkpoints)
        already_at_checkpoint = (
            isinstance(existing_ap, dict) and existing_ap.get("status") == "paused_at_checkpoint"
        )
        prev_checkpoint = (
            existing_ap.get("active_checkpoint") if isinstance(existing_ap, dict) else None
        )
        skip_casting_prepare = bool(
            already_at_checkpoint
            and prev_checkpoint != "treatment"
            and "casting" not in normalized_checkpoints
        )
        if _is_unsafe_local_state_file(project, "manifest.json"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Project manifest path must be a regular file inside the project workspace.",
            )
        pause_event = _get_pause_event(project_id, reset=True)
        existing_manifest = _load_manifest_safe(project)
        total_shots = len(existing_manifest.shots) if existing_manifest is not None else 0
        job = AutopilotJob(
            status="queued",
            draft=draft,
            current_step="queued",
            step_index=0,
            total_steps=6,
            completed_shots=0,
            total_shots=total_shots,
            started_at=_utc_now_ms(),
            checkpoints=normalized_checkpoints,
            active_checkpoint=None,
            hero_section_name=hero_section_name,
            auto_continue_if_qc_pass_rate_gte=auto_continue_if_qc_pass_rate_gte,
        )
        _launch_autopilot_thread(
            project_id,
            job,
            video_style=video_style,
            mode=mode,
            pause_event=pause_event,
            skip_casting_prepare=skip_casting_prepare,
        )
        return build_project_detail(project_id)


def resume_project_autopilot(
    project_id: str,
    req: ResumeAutopilotRequest | None = None,
) -> ProjectDetail:
    """Resume a paused or checkpoint-paused Autopilot run from its next wave."""
    ctx = current_request_context()
    _check_autopilot_start_conflicts(project_id, get_project_row(project_id), resume=True)
    with get_extensions().lock_provider.acquire(project_id, ctx):
        meta = get_project_row(project_id)
        _check_autopilot_start_conflicts(project_id, meta, resume=True)
        existing_ap = meta.get("autopilot")
        if not isinstance(existing_ap, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No Autopilot job exists to resume for this project.",
            )
        prev_job = AutopilotJob.model_validate(existing_ap)
        if prev_job.status in ("queued", "running"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Autopilot is already running for this project.",
            )
        if prev_job.status not in ("paused_at_checkpoint", "paused"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Autopilot job in status '{prev_job.status}' cannot be resumed.",
            )

        project = open_project(project_id, read_only=True)
        draft = req.draft if (req is not None and req.draft is not None) else prev_job.draft
        hero_section_name = (
            req.hero_section_name
            if (req is not None and req.hero_section_name is not None)
            else prev_job.hero_section_name
        )
        threshold = (
            req.auto_continue_if_qc_pass_rate_gte
            if (req is not None and req.auto_continue_if_qc_pass_rate_gte is not None)
            else prev_job.auto_continue_if_qc_pass_rate_gte
        )

        get_extensions().execution_hook.check_policy(
            "start_autopilot",
            {
                "project_id": project_id,
                "draft": draft,
                "video_style": project.config.planning.video_style.value,
                "mode": project.config.mode.value,
                "resume": True,
            },
            ctx,
        )

        completed_checkpoints: set[AutopilotCheckpoint] = set()
        if prev_job.status == "paused_at_checkpoint":
            if prev_job.active_checkpoint == "treatment":
                completed_checkpoints = {"treatment"}
            elif prev_job.active_checkpoint == "casting":
                completed_checkpoints = {"treatment", "casting"}
            elif prev_job.active_checkpoint == "hero_section":
                completed_checkpoints = {"treatment", "casting", "hero_section"}
            elif prev_job.active_checkpoint == "stills":
                completed_checkpoints = {"treatment", "casting", "hero_section", "stills"}

        requested_checkpoints = (
            _normalize_checkpoints(req.checkpoints)
            if (req is not None and req.checkpoints is not None)
            else list(prev_job.checkpoints)
        )
        remaining_checkpoints: list[AutopilotCheckpoint] = [
            cp for cp in requested_checkpoints if cp not in completed_checkpoints
        ]
        was_checkpoint_mode = (
            prev_job.status == "paused_at_checkpoint"
            or bool(prev_job.checkpoints)
            or bool(req is not None and req.checkpoints)
        )
        if was_checkpoint_mode and not remaining_checkpoints:
            remaining_checkpoints = ["screening_room"]

        if _is_unsafe_local_state_file(project, "manifest.json"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Project manifest path must be a regular file inside the project workspace.",
            )
        pause_event = _get_pause_event(project_id, reset=True)
        resumed_manifest = _load_manifest_safe(project)
        total_shots = (
            len(resumed_manifest.shots) if resumed_manifest is not None else prev_job.total_shots
        )
        job = AutopilotJob(
            status="queued",
            draft=draft,
            current_step="queued",
            step_index=prev_job.step_index,
            total_steps=prev_job.total_steps,
            completed_shots=prev_job.completed_shots,
            total_shots=total_shots,
            started_at=prev_job.started_at,
            checkpoints=remaining_checkpoints,
            active_checkpoint=None,
            hero_section_name=hero_section_name,
            auto_continue_if_qc_pass_rate_gte=threshold,
            qc_pass_rate=prev_job.qc_pass_rate,
            stills_qc_pass_rate=prev_job.stills_qc_pass_rate,
            failed_shot_ids=list(prev_job.failed_shot_ids),
        )
        _launch_autopilot_thread(
            project_id,
            job,
            pause_event=pause_event,
            skip_casting_prepare=(
                prev_job.status == "paused_at_checkpoint"
                and prev_job.active_checkpoint != "treatment"
            ),
            skip_stills_qc_pause=(
                prev_job.status == "paused_at_checkpoint" and prev_job.active_checkpoint == "stills"
            ),
        )
        return build_project_detail(project_id)


def interrupt_project_comfy(project_id: str) -> InterruptComfyResponse:
    """Signal active cooperative cancellation and interrupt active ComfyUI prompts."""
    meta = get_project_row(project_id)
    run_key = _active_run_key(project_id)
    with _ACTIVE_RUN_LOCK:
        handle = _ACTIVE_RUN_CANCELS.get(run_key)
        cancel_events = list(handle.cancel_events.values()) if handle is not None else []
        active_clients = list(handle.clients.values()) if handle is not None else []
    for ev in cancel_events:
        ev.set()

    if meta["demo_mode"]:
        return InterruptComfyResponse(
            interrupted=False,
            demo_mode=True,
            detail="Demo mode does not run a live ComfyUI GPU job.",
        )

    if active_clients:
        for client in active_clients:
            active_ids_fn = getattr(client, "active_prompt_ids", None)
            cancel_prompt_fn = getattr(client, "cancel_prompt", None)
            try:
                prompt_ids = list(active_ids_fn()) if callable(active_ids_fn) else []
            except Exception as exc:  # noqa: BLE001 - best-effort prompt listing
                logger.debug("active_prompt_ids failed on leased client: %s", exc)
                prompt_ids = []
            if prompt_ids and callable(cancel_prompt_fn):
                for pid in prompt_ids:
                    try:
                        cancel_prompt_fn(pid)
                    except Exception as exc:  # noqa: BLE001 - best-effort prompt cancel
                        logger.debug("cancel_prompt(%r) failed on leased client: %s", pid, exc)
            else:
                interrupt_fn = getattr(client, "interrupt", None)
                if callable(interrupt_fn):
                    try:
                        interrupt_fn()
                    except Exception as exc:  # noqa: BLE001 - best-effort interrupt
                        logger.debug("interrupt() failed on leased client: %s", exc)
        return InterruptComfyResponse(
            interrupted=True,
            demo_mode=False,
            detail="Interrupt signal sent to ComfyUI.",
        )

    project = open_project(project_id, read_only=True)
    _validate_comfy_url(project.config.comfy.base_url)
    stored = studio_settings.load_studio_settings()
    studio_headers = _studio_comfy_headers_for_url(stored, project.config.comfy.base_url)
    merged_headers = dict(project.config.comfy.headers)
    for key, value in studio_headers.items():
        if not any(existing.lower() == key.lower() for existing in merged_headers):
            merged_headers[key] = value
    comfy_cfg = project.config.comfy.model_copy(update={"headers": merged_headers})
    with ComfyClient(comfy_cfg) as client:
        client.interrupt()
    return InterruptComfyResponse(
        interrupted=True,
        demo_mode=False,
        detail="Interrupt signal sent to ComfyUI.",
    )


def pause_autopilot(project_id: str) -> ProjectDetail:
    """Cooperatively pause an active Autopilot run so the user can take control."""
    should_interrupt = False
    should_cancel = False
    with _AUTOPILOT_LOCK:
        meta = get_project_row(project_id)
        pause_event = _AUTOPILOT_PAUSE_EVENTS.get(project_id)
        if pause_event is not None:
            pause_event.set()
            should_cancel = True
        existing_ap = meta.get("autopilot")
        was_active = isinstance(existing_ap, dict) and existing_ap.get("status") in (
            "queued",
            "running",
        )
        if was_active:
            job = AutopilotJob.model_validate(existing_ap)
            job.status = "paused"
            job.current_shot_id = None
            job.finished_at = _utc_now_ms()
            _save_autopilot_job(project_id, job)
            should_cancel = True
            should_interrupt = not meta["demo_mode"]
    if should_cancel:
        _set_project_active_cancel_events(project_id)
    if should_interrupt:
        try:
            interrupt_project_comfy(project_id)
        except Exception as exc:  # noqa: BLE001 - best-effort interrupt must not block pause
            logger.debug("Best-effort ComfyUI interrupt during pause failed: %s", exc)
    return build_project_detail(project_id)


_SFX_AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".aiff"})


def _validate_sfx_audio(audio_path: Path) -> None:
    """Verify an uploaded SFX file is a valid decodable audio stream."""
    if audio_path.suffix.lower() in {".wav", ".flac", ".ogg", ".aiff"}:
        try:
            info = sf.info(str(audio_path))
            if info.frames <= 0 or info.samplerate <= 0:
                raise ValueError("Empty audio stream")
            return
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Could not decode uploaded SFX audio file.",
            ) from exc

    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                "--",
                str(audio_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if "audio" not in (proc.stdout or "").lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded SFX file does not contain a valid audio stream.",
            )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="FFprobe is not installed on the server.",
        ) from exc
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not decode uploaded SFX audio file.",
        ) from exc


@serialized
def upload_shot_sfx(
    project_id: str,
    shot_id: str,
    file: UploadFile,
    *,
    gain_db: float | None = None,
    duck_db: float | None = None,
) -> ProjectDetail:
    """Attach a per-shot diegetic SFX/foley audio file (mvdirector 0.8+)."""
    _require_safe_id(shot_id, "shot id")
    raw_name = (file.filename or "").strip()
    if not raw_name or "\x00" in raw_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select a valid audio file for the shot SFX.",
        )
    ext = Path(raw_name.replace("\\", "/")).suffix.lower()
    if ext not in _SFX_AUDIO_SUFFIXES:
        allowed = ", ".join(sorted(_SFX_AUDIO_SUFFIXES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported SFX format '{ext or raw_name}'. Allowed: {allowed}.",
        )
    if gain_db is not None and (not math.isfinite(gain_db) or not (-40.0 <= gain_db <= 24.0)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="sfx_gain_db must be a finite number between -40.0 and 24.0 dB.",
        )
    if duck_db is not None and (not math.isfinite(duck_db) or not (-40.0 <= duck_db <= 0.0)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="sfx_duck_db must be a finite number between -40.0 and 0.0 dB.",
        )

    _ = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "shot_sfx", "shot_id": shot_id},
        current_request_context(),
    )
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before attaching per-shot SFX.",
        )
    manifest = project.load_manifest()
    try:
        old_sfx_rel = manifest.shot(shot_id).sfx_path
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shot '{shot_id}' not found.",
        ) from exc

    sfx_dir = project.root / "assets" / "sfx"
    sfx_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = sfx_dir / f".sfx_{shot_id}_{uuid.uuid4().hex[:8]}{ext}"
    target_path = sfx_dir / f"{shot_id}.wav"
    try:
        _save_upload_stream(file, tmp_path)
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded SFX audio file is empty.",
            )
        _validate_sfx_audio(tmp_path)
        _strip_audio_to_wav(tmp_path, target_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    # Remove previous SFX file if the extension changed.
    if old_sfx_rel:
        old_path = project.path(old_sfx_rel)
        if (
            old_path != target_path
            and not old_path.is_symlink()
            and old_path.resolve().is_relative_to(sfx_dir.resolve())
        ):
            old_path.unlink(missing_ok=True)

    with project.edit_manifest() as editable:
        shot = editable.shot(shot_id)
        shot.sfx_path = project.rel(target_path)
        if gain_db is not None:
            shot.sfx_gain_db = gain_db
        if duck_db is not None:
            shot.sfx_duck_db = duck_db

    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


@serialized
def clear_shot_sfx(project_id: str, shot_id: str) -> ProjectDetail:
    """Remove an attached per-shot diegetic SFX/foley file."""
    _require_safe_id(shot_id, "shot id")
    _ = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project has no manifest yet.",
        )
    sfx_dir_resolved = (project.root / "assets" / "sfx").resolve()
    with project.edit_manifest() as editable:
        try:
            shot = editable.shot(shot_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shot '{shot_id}' not found.",
            ) from exc
        old_sfx_rel = shot.sfx_path
        shot.sfx_path = None
        shot.sfx_gain_db = 0.0
        shot.sfx_duck_db = -6.0

    if old_sfx_rel:
        old_path = project.path(old_sfx_rel)
        if (
            not old_path.is_symlink()
            and old_path.is_file()
            and old_path.resolve().is_relative_to(sfx_dir_resolved)
        ):
            old_path.unlink(missing_ok=True)

    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


def _validate_driving_video(video_path: Path) -> None:
    """Validate uploaded driving video via ``mvdirector.media.probe``."""
    try:
        info = mvd_media.probe(video_path)
    except (MVDError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not decode uploaded driving video file.",
        ) from exc
    if info.width is None or info.height is None or info.width <= 0 or info.height <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded driving video does not contain a valid video stream.",
        )
    if not math.isfinite(info.duration) or not (
        MIN_DRIVING_VIDEO_SECONDS <= info.duration <= MAX_DRIVING_VIDEO_SECONDS
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Driving video duration must be between {MIN_DRIVING_VIDEO_SECONDS:.1f}s "
                f"and {MAX_DRIVING_VIDEO_SECONDS:.1f}s."
            ),
        )


def _invalidate_shot_video_approval(
    meta: Mapping[str, Any],
    shot_id: str,
) -> tuple[str, dict[str, str]]:
    video_approvals = dict(meta["video_approvals"])
    video_approvals[shot_id] = "pending"
    next_stage = "videos_review" if meta["stage"] == "assembled" else str(meta["stage"])
    return next_stage, video_approvals


@serialized
def upload_shot_driving_video(
    project_id: str,
    shot_id: str,
    file: UploadFile,
    *,
    lock_mouth: bool = True,
) -> ProjectDetail:
    """Attach a per-shot choreography driving video under ``inputs/driving_videos/``."""
    _require_safe_id(shot_id, "shot id")
    raw_name = (file.filename or "").strip()
    if not raw_name or "\x00" in raw_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select a valid video file for the shot driving video.",
        )
    ext = Path(raw_name.replace("\\", "/")).suffix.lower()
    if ext not in _DRIVING_VIDEO_SUFFIXES:
        allowed = ", ".join(sorted(_DRIVING_VIDEO_SUFFIXES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported driving video format '{ext or raw_name}'. Allowed: {allowed}.",
        )

    meta = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "driving_video", "shot_id": shot_id},
        current_request_context(),
    )
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before attaching a per-shot driving video.",
        )
    manifest = project.load_manifest()
    try:
        shot_before = manifest.shot(shot_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shot '{shot_id}' not found.",
        ) from exc
    if "driving_video" not in type(shot_before).model_fields:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="driving_video needs a newer mvdirector than the one installed.",
        )
    if "lock_mouth" not in type(shot_before).model_fields:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="lock_mouth needs a newer mvdirector than the one installed.",
        )
    old_driving_rel = shot_before.driving_video

    inputs_dir = project.root / "inputs"
    driving_dir = inputs_dir / "driving_videos"
    if inputs_dir.is_symlink() or driving_dir.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project driving_videos directory is symlinked.",
        )
    driving_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = project.root.resolve()
    resolved_driving_dir = driving_dir.resolve()
    if not resolved_driving_dir.is_relative_to(resolved_root):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project driving_videos directory escapes project root.",
        )

    tmp_path = driving_dir / f".drv_{shot_id}_{uuid.uuid4().hex[:8]}{ext}"
    target_path = driving_dir / f"{shot_id}{ext}"
    if target_path.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Target driving video path is symlinked.",
        )
    try:
        _save_upload_stream(file, tmp_path, max_bytes=MAX_DRIVING_VIDEO_BYTES)
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded driving video file is empty.",
            )
        _validate_driving_video(tmp_path)
        _atomic_replace(tmp_path, target_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    if old_driving_rel:
        with suppress(MVDError, OSError):
            old_path = project.path(old_driving_rel)
            if (
                old_path != target_path
                and not old_path.is_symlink()
                and old_path.resolve().is_relative_to(resolved_driving_dir)
            ):
                old_path.unlink(missing_ok=True)

    with project.edit_manifest() as editable:
        shot = editable.shot(shot_id)
        shot.driving_video = project.rel(target_path)
        shot.driving_video_prompt = None
        shot.lock_mouth = bool(lock_mouth)

    next_stage, video_approvals = _invalidate_shot_video_approval(meta, shot_id)
    project.storage.push()
    _save_project_meta(
        project_id,
        stage=next_stage,
        video_approvals=video_approvals,
    )
    return build_project_detail(project_id)


@serialized
def clear_shot_driving_video(project_id: str, shot_id: str) -> ProjectDetail:
    """Remove an attached per-shot choreography driving video."""
    _require_safe_id(shot_id, "shot id")
    meta = get_project_row(project_id)
    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "driving_video", "shot_id": shot_id, "action": "clear"},
        current_request_context(),
    )
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project has no manifest yet.",
        )
    driving_dir_resolved = (project.root / "inputs" / "driving_videos").resolve()
    with project.edit_manifest() as editable:
        try:
            shot = editable.shot(shot_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shot '{shot_id}' not found.",
            ) from exc
        if "driving_video" not in type(shot).model_fields:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="driving_video needs a newer mvdirector than the one installed.",
            )
        old_driving_rel = shot.driving_video
        shot.driving_video = None
        shot.driving_video_prompt = None

    if old_driving_rel:
        with suppress(MVDError, OSError):
            old_path = project.path(old_driving_rel)
            if (
                not old_path.is_symlink()
                and old_path.is_file()
                and old_path.resolve().is_relative_to(driving_dir_resolved)
            ):
                old_path.unlink(missing_ok=True)

    next_stage, video_approvals = _invalidate_shot_video_approval(meta, shot_id)
    project.storage.push()
    _save_project_meta(
        project_id,
        stage=next_stage,
        video_approvals=video_approvals,
    )
    return build_project_detail(project_id)


def _sync_after_sketch_reset(
    meta: dict[str, Any],
    shot_id: str,
    *,
    reset_still: bool,
) -> tuple[str, bool, dict[str, str], dict[str, str]]:
    still_approvals = dict(meta["still_approvals"])
    video_approvals = dict(meta["video_approvals"])
    video_prompts_approved = bool(meta["video_prompts_approved"])
    next_stage = str(meta["stage"])
    if reset_still:
        still_approvals[shot_id] = "pending"
        video_approvals[shot_id] = "pending"
        video_prompts_approved = False
        if next_stage in ("video_prompts_review", "videos_review", "assembled"):
            next_stage = "stills_review"
    return next_stage, video_prompts_approved, still_approvals, video_approvals


@serialized
def upload_shot_sketch(
    project_id: str,
    shot_id: str,
    file: UploadFile,
    *,
    analyze_with_llm: bool = False,
    reset_still: bool = False,
) -> ProjectDetail:
    _require_safe_id(shot_id, "shot id")
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before attaching a shot framing sketch.",
        )
    manifest = project.load_manifest()
    try:
        manifest.shot(shot_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shot '{shot_id}' not found.",
        ) from exc

    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "shot_sketch", "shot_id": shot_id},
        ctx,
    )
    pil = style_refs.read_and_validate_image(
        file,
        max_upload_bytes=get_settings().max_upload_bytes,
        label="Shot framing sketch",
    )
    project.sketches_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = project.sketches_dir / f".sketch_{shot_id}_{uuid.uuid4().hex[:8]}.png"
    try:
        pil.save(tmp_path, format="PNG")
        use_llm = bool(analyze_with_llm and not meta["demo_mode"])
        if use_llm:
            op = OperationContext(
                operation="stills",
                project_id=project_id,
                ctx=ctx,
                demo_mode=False,
                shot_ids=(shot_id,),
                metadata={"sketch_analyze": True},
            )
            with scoped_project(project, op) as scoped:
                _release_local_comfy_for_llm(scoped)
                mvd_api.attach_shot_sketch(
                    scoped,
                    shot_id,
                    tmp_path,
                    analyze_with_llm=True,
                    reset_still=reset_still,
                )
                scoped.storage.push()
        else:
            mvd_api.attach_shot_sketch(
                project,
                shot_id,
                tmp_path,
                analyze_with_llm=False,
                reset_still=reset_still,
            )
            project.storage.push()
    finally:
        pil.close()
        tmp_path.unlink(missing_ok=True)

    next_stage, video_prompts_approved, still_approvals, video_approvals = _sync_after_sketch_reset(
        meta, shot_id, reset_still=reset_still
    )
    _save_project_meta(
        project_id,
        stage=next_stage,
        video_prompts_approved=video_prompts_approved,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
    )
    return build_project_detail(project_id)


@serialized
def clear_shot_sketch(
    project_id: str,
    shot_id: str,
    *,
    reset_still: bool = False,
) -> ProjectDetail:
    _require_safe_id(shot_id, "shot id")
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project has no manifest yet.",
        )
    manifest = project.load_manifest()
    try:
        old_rel = manifest.shot(shot_id).sketch_image
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shot '{shot_id}' not found.",
        ) from exc

    mvd_api.attach_shot_sketch(project, shot_id, clear=True, reset_still=reset_still)
    if old_rel:
        sketches_resolved = project.sketches_dir.resolve()
        old_path = project.path(old_rel)
        if (
            not old_path.is_symlink()
            and old_path.is_file()
            and old_path.resolve().is_relative_to(sketches_resolved)
        ):
            old_path.unlink(missing_ok=True)
    project.storage.push()

    next_stage, video_prompts_approved, still_approvals, video_approvals = _sync_after_sketch_reset(
        meta, shot_id, reset_still=reset_still
    )
    _save_project_meta(
        project_id,
        stage=next_stage,
        video_prompts_approved=video_prompts_approved,
        still_approvals=still_approvals,
        video_approvals=video_approvals,
    )
    return build_project_detail(project_id)


def _validate_recolor_hex_param(value: str | None) -> str | None:
    try:
        return validate_recolor_hex(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@serialized
def upload_shot_recolor_mask(
    project_id: str,
    shot_id: str,
    file: UploadFile,
    *,
    recolor_hex: str | None = None,
) -> ProjectDetail:
    """Attach a grayscale assembly-time masked-recolor image to a shot."""
    _require_safe_id(shot_id, "shot id")
    cleaned_hex = _validate_recolor_hex_param(recolor_hex)
    ctx = current_request_context()
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before attaching a shot recolor mask.",
        )
    manifest = project.load_manifest()
    try:
        manifest.shot(shot_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shot '{shot_id}' not found.",
        ) from exc

    get_extensions().execution_hook.check_policy(
        "upload_inputs",
        {"project_id": project_id, "kind": "recolor_mask", "shot_id": shot_id},
        ctx,
    )
    pil = style_refs.read_and_validate_image(
        file,
        max_upload_bytes=get_settings().max_upload_bytes,
        label="Shot recolor mask",
    )
    assets_dir = project.root / "assets"
    masks_dir = assets_dir / "masks"
    if assets_dir.is_symlink() or masks_dir.is_symlink():
        pil.close()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project masks directory is symlinked.",
        )
    masks_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = project.root.resolve()
    resolved_masks = masks_dir.resolve()
    if not resolved_masks.is_relative_to(resolved_root):
        pil.close()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project masks directory resolves outside project root.",
        )
    dest_path = masks_dir / f"{shot_id}_recolor_mask.png"
    if dest_path.is_symlink() or not dest_path.resolve().is_relative_to(resolved_masks):
        pil.close()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Recolor mask destination is invalid or symlinked.",
        )
    had_existing = dest_path.is_file()
    tmp_path = masks_dir / f".mask_{shot_id}_{uuid.uuid4().hex[:8]}.png"
    gray = pil.convert("L")
    try:
        gray.save(tmp_path, format="PNG")
        os.replace(tmp_path, dest_path)
    finally:
        gray.close()
        pil.close()
        tmp_path.unlink(missing_ok=True)

    rel_mask = f"assets/masks/{shot_id}_recolor_mask.png"
    try:
        with project.edit_manifest() as editable:
            shot = editable.shot(shot_id)
            shot.post_recolor_mask = rel_mask
            if cleaned_hex is not None:
                shot.post_recolor_hex = cleaned_hex
    except KeyError as exc:
        if not had_existing:
            dest_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shot '{shot_id}' not found.",
        ) from exc
    project.storage.push()
    next_stage = "videos_review" if meta["stage"] == "assembled" else meta["stage"]
    _save_project_meta(project_id, stage=next_stage)
    return build_project_detail(project_id)


@serialized
def clear_shot_recolor_mask(
    project_id: str,
    shot_id: str,
    *,
    clear_hex: bool = False,
) -> ProjectDetail:
    """Remove an attached per-shot masked-recolor image (and optionally its hex tint)."""
    _require_safe_id(shot_id, "shot id")
    meta = get_project_row(project_id)
    project = open_project(project_id)
    if not project.state.has_manifest():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project has no manifest yet.",
        )
    masks_dir_resolved = (project.root / "assets" / "masks").resolve()
    with project.edit_manifest() as editable:
        try:
            shot = editable.shot(shot_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shot '{shot_id}' not found.",
            ) from exc
        old_rel = shot.post_recolor_mask
        shot.post_recolor_mask = None
        if clear_hex:
            shot.post_recolor_hex = None

    if old_rel:
        try:
            old_path = project.path(old_rel)
            if (
                not old_path.is_symlink()
                and old_path.is_file()
                and old_path.resolve().is_relative_to(masks_dir_resolved)
            ):
                old_path.unlink(missing_ok=True)
        except (MVDError, OSError, ValueError):
            logger.warning("Skipping cleanup of invalid recolor mask path for shot %s", shot_id)

    project.storage.push()
    next_stage = "videos_review" if meta["stage"] == "assembled" else meta["stage"]
    _save_project_meta(project_id, stage=next_stage)
    return build_project_detail(project_id)


def _read_regular_bindings_bytes(path: Path) -> bytes:
    """Read a bindings file without following symlinks, capped at ``_MAX_BINDINGS_BYTES``."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        fh = os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise
    with fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("not a regular file")
        if st.st_size > _MAX_BINDINGS_BYTES:
            raise ValueError(f"larger than {_MAX_BINDINGS_BYTES} bytes")
        data = fh.read(_MAX_BINDINGS_BYTES + 1)
    if len(data) > _MAX_BINDINGS_BYTES:
        raise ValueError(f"larger than {_MAX_BINDINGS_BYTES} bytes")
    return data


def _sanitize_profile_warning(text: str) -> str:
    """Collapse newlines/control characters, redact data paths, and cap warning length."""
    cleaned = "".join(" " if (ord(ch) < 0x20 or ord(ch) == 0x7F) else ch for ch in text)
    collapsed = " ".join(cleaned.split())
    return redact_data_paths(collapsed)[:300]


def _validate_bindings_payload(filename: str, data: bytes) -> None:
    """Validate raw ``*.bindings.json`` bytes so invalid files always surface a warning."""
    text = data.decode("utf-8")
    bindings = WorkflowBindings.model_validate_json(text)
    stem = filename.removesuffix(".bindings.json")
    meta = WorkflowTemplate(stem, bindings, graph={}).effective_profile(profile_id=stem)
    if not (meta.id or stem):
        raise ValueError("empty profile id")


def list_project_profiles(
    project_id: str,
    *,
    modality: Literal["image", "video"] | None = None,
    include_bundled: bool = False,
) -> ProjectProfilesOut:
    """List workflow profiles available to a project with policy allow/block status.

    Project bindings are read one file at a time from regular, non-symlinked files inside the
    project's workflows folder, so a single malformed file is reported in ``warnings`` instead
    of hiding every other profile, and symlinks never pull in files from outside the project.
    """
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    effective_policy = project.config.policy
    resolver = get_extensions().profile_filter_resolver
    profile_filter = (
        resolver.resolve(project_id, project, current_request_context())
        if resolver is not None
        else None
    )
    profiles_out: list[WorkflowProfileInfoOut] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()

    def _collect(directory: Path | None, source: Literal["project", "bundled"]) -> None:
        try:
            items = mvd_api.list_bundled_profiles(
                policy=effective_policy,
                profile_filter=profile_filter,
                modality=modality,
                directory=directory,
            )
        except ConfigError as exc:
            warnings.append(_sanitize_profile_warning(str(exc)))
            return
        for info in items:
            if info.profile_id in seen_ids:
                continue
            seen_ids.add(info.profile_id)
            raw = info.to_dict()
            profiles_out.append(
                WorkflowProfileInfoOut(
                    profile_id=raw["profile_id"],
                    bindings_file=raw["bindings_file"],
                    description=raw["description"],
                    allowed=raw["allowed"],
                    rejection_reason=raw["rejection_reason"],
                    profile=raw["profile"],
                    source=source,
                )
            )

    wf_dir = project.path(project.config.comfy.workflows_dir)
    try:
        can_scan_wf_dir = (
            not wf_dir.is_symlink()
            and wf_dir.is_dir()
            and wf_dir.resolve().is_relative_to(project.root.resolve())
        )
    except OSError as exc:
        reason = exc.strerror or "unreadable"
        warnings.append(_sanitize_profile_warning(f"Skipped workflows folder: {reason}"))
        can_scan_wf_dir = False

    if can_scan_wf_dir:
        try:
            raw_entries = list(wf_dir.iterdir())
        except OSError as exc:
            reason = exc.strerror or "unreadable"
            warnings.append(_sanitize_profile_warning(f"Skipped workflows folder: {reason}"))
            raw_entries = []
        entries: list[Path] = []
        for entry in sorted(raw_entries, key=lambda p: p.name):
            if (
                not entry.name.endswith(".bindings.json")
                or ".." in entry.name
                or not _SAFE_BINDINGS_FILENAME_RE.match(entry.name)
            ):
                continue
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
            except OSError as exc:
                reason = exc.strerror or "unreadable"
                warnings.append(
                    _sanitize_profile_warning(f"Skipped bindings file {entry.name}: {reason}")
                )
                continue
            entries.append(entry)
        with tempfile.TemporaryDirectory(prefix="sf_profiles_") as staging_raw:
            staging = Path(staging_raw)
            for entry in entries:
                try:
                    data = _read_regular_bindings_bytes(entry)
                    _validate_bindings_payload(entry.name, data)
                except (OSError, UnicodeDecodeError, ConfigError, ValueError) as exc:
                    # strerror omits the absolute path that str(OSError) would embed.
                    reason = (
                        (exc.strerror or "unreadable") if isinstance(exc, OSError) else str(exc)
                    )
                    warnings.append(
                        _sanitize_profile_warning(f"Skipped bindings file {entry.name}: {reason}")
                    )
                    continue
                staged = staging / entry.name
                staged.write_bytes(data)
                try:
                    _collect(staging, "project")
                finally:
                    staged.unlink(missing_ok=True)
    if include_bundled:
        _collect(None, "bundled")

    return ProjectProfilesOut(
        profiles=profiles_out,
        configured_workflows=dict(project.config.comfy.workflows),
        configured_profiles={
            pid: entry.model_dump(mode="json") for pid, entry in project.config.profiles.items()
        },
        policy=effective_policy.model_dump(mode="json"),
        warnings=warnings,
    )


def get_project_routing_config(project_id: str) -> ProjectRoutingConfigOut:
    """Return project-level declarative profiles, routing rules, policy, and escalations."""
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    cfg = project.config
    return ProjectRoutingConfigOut(
        profiles={pid: entry.model_dump(mode="json") for pid, entry in cfg.profiles.items()},
        routing=cfg.routing.model_dump(mode="json"),
        policy=cfg.policy.model_dump(mode="json"),
        profile_escalations=[
            rule.model_dump(mode="json") for rule in cfg.retry.profile_escalations
        ],
    )


@serialized
def update_project_routing_config(
    project_id: str,
    req: UpdateProjectRoutingRequest,
) -> ProjectRoutingConfigOut:
    """Update project-level declarative profiles, routing rules, policy, and escalations."""
    meta = get_project_row(project_id)
    provided = req.model_fields_set
    get_extensions().execution_hook.check_policy(
        "update_routing",
        {"project_id": project_id, "fields": sorted(provided)},
        current_request_context(),
    )
    project = open_project(project_id)
    if not provided:
        return get_project_routing_config(project_id)

    next_cfg = project.config.model_copy(deep=True)
    if "profiles" in provided and req.profiles is not None:
        if meta["demo_mode"] and req.profiles:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Switch to Live GPU mode before configuring custom workflow profiles.",
            )
        validated_profiles = {}
        for pid, entry in req.profiles.items():
            validated_wf = _validate_workflow_bindings_filename(
                project, entry.workflow, f"profile '{pid}'"
            )
            validated_profiles[pid] = entry.model_copy(update={"workflow": validated_wf})
        next_cfg.profiles = validated_profiles
    if "routing" in provided and req.routing is not None:
        next_cfg.routing = req.routing
    if "policy" in provided and req.policy is not None:
        next_cfg.policy = req.policy
    if "profile_escalations" in provided and req.profile_escalations is not None:
        next_cfg.retry.profile_escalations = list(req.profile_escalations)

    _write_project_config(project.root, next_cfg)
    project.storage.push()
    _save_project_meta(project_id)
    return ProjectRoutingConfigOut(
        profiles={pid: entry.model_dump(mode="json") for pid, entry in next_cfg.profiles.items()},
        routing=next_cfg.routing.model_dump(mode="json"),
        policy=next_cfg.policy.model_dump(mode="json"),
        profile_escalations=[
            rule.model_dump(mode="json") for rule in next_cfg.retry.profile_escalations
        ],
    )


def get_qc_report(project_id: str, *, by_profile: bool = True) -> QcReportOut:
    """Return markdown and structured per-profile QC summary for a planned project."""
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    if _is_unsafe_local_state_file(project, "manifest.json"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project manifest path must be a regular file inside the project workspace.",
        )
    if not _has_safe_manifest(project):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before generating a QC report.",
        )
    manifest = _load_manifest_safe(project)
    if manifest is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before generating a QC report.",
        )
    markdown = mvd_api.qc_report(project, markdown=True, by_profile=by_profile)
    by_profile_dict = (
        {pid: tally.to_dict() for pid, tally in mvd_report.summarize_by_profile(manifest).items()}
        if by_profile
        else {}
    )
    stats = mvd_report.attempt_stats(manifest)
    return QcReportOut(
        markdown=markdown,
        by_profile=by_profile_dict,
        attempt_stats=stats.to_dict() if hasattr(stats, "to_dict") else {},
    )


def calibrate_project_qc(project_id: str, *, by_profile: bool = False) -> CalibrateQcOut:
    """Suggest QC threshold adjustments from reviewer approvals/rejections."""
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    if _is_unsafe_local_state_file(project, "manifest.json"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project manifest path must be a regular file inside the project workspace.",
        )
    if not _has_safe_manifest(project):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plan the project before calibrating QC thresholds.",
        )
    try:
        report = mvd_api.calibrate(project, by_profile=by_profile)
    except ConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=redact_data_paths(str(exc)),
        ) from exc
    return CalibrateQcOut(by_profile=by_profile, report=report)


def _measure_audio_qc_safe(
    project: Project, audio_path: Path | None = None
) -> BroadcastAudioReportOut | None:
    if _is_unsafe_local_state_file(project, "analysis.json"):
        return None
    if audio_path is None:
        safe_mix = _resolve_project_file_no_symlink(project, project.config.inputs.mix)
        if safe_mix is None or not safe_mix.is_file():
            return None
    try:
        report = mvd_api.audio_qc(project, audio_path=audio_path)
    except (MVDError, OSError, ValueError):
        return None
    problems = report.problems()
    return BroadcastAudioReportOut(
        integrated_lufs=report.integrated_lufs,
        true_peak_dbtp=report.true_peak_dbtp,
        splice_clicks=list(report.splice_clicks),
        problems=problems,
        summary=report.summary(),
        clean=not problems,
    )


def run_audio_qc(project_id: str) -> BroadcastAudioReportOut:
    """Run streaming ITU-R BS.1770-4 LUFS, 4x True Peak, and splice-click QA on the project mix."""
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    inputs_dir = _require_safe_inputs_dir(project)
    _require_safe_input_path(
        project, project.config.inputs.mix, label="mix", disallow_paths=(inputs_dir,)
    )
    if _is_unsafe_local_state_file(project, "analysis.json"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project analysis path must be a regular file inside the project workspace.",
        )
    report = mvd_api.audio_qc(project)
    problems = report.problems()
    return BroadcastAudioReportOut(
        integrated_lufs=report.integrated_lufs,
        true_peak_dbtp=report.true_peak_dbtp,
        splice_clicks=list(report.splice_clicks),
        problems=problems,
        summary=report.summary(),
        clean=not problems,
    )


@serialized
def polish_project_audio(
    project_id: str,
    preset: audio_polish.AudioPolishPreset = "streaming",
) -> AudioPolishResultOut:
    """Non-destructively polish ``inputs/mix.wav`` using two-pass EBU R128 mastering."""
    _ = get_project_row(project_id)
    project = open_project(project_id)
    # Validate targets upfront so symlinked mix/backup/meta never trigger wasted DSP work.
    mix_path, _backup, _meta = audio_polish.require_safe_polish_targets(project)
    # On a re-polish the live mix is already polished; "before" must describe the original.
    original = audio_polish.safe_original_backup_path(project)
    before = _measure_audio_qc_safe(project, audio_path=original or mix_path)
    spec = audio_polish.polish_project_mix(project, preset)
    after = _measure_audio_qc_safe(project, audio_path=mix_path)
    audio_polish.record_polish_loudness(
        project,
        before.integrated_lufs if before else None,
        after.integrated_lufs if after else None,
    )
    project.storage.push()
    _save_project_meta(project_id)
    return AudioPolishResultOut(
        preset=spec.id,
        preset_label=spec.label,
        before=before,
        after=after,
        project=build_project_detail(project_id),
    )


def serve_polish_original(project_id: str) -> Response:
    """Stream the pre-polish original mix so the UI can A/B it against the polished one.

    The backup is a dotfile, which the generic ``/files`` endpoint deliberately refuses,
    so it gets this dedicated, fixed-path route instead of loosening that rule.
    """
    _ = get_project_row(project_id)
    ctx = current_request_context()
    project = open_project(project_id, read_only=True)
    original = audio_polish.polished_original_file(project)
    rel = project.rel(original)
    response = get_extensions().workspace_provider.build_file_response(
        project_id,
        rel,
        ctx,
    )
    response.headers.setdefault("Cache-Control", "no-cache")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


@serialized
def revert_project_audio_polish(project_id: str) -> ProjectDetail:
    """Restore ``inputs/mix.wav`` to its pre-polish original audio."""
    _ = get_project_row(project_id)
    project = open_project(project_id)
    audio_polish.revert_project_mix(project)
    project.storage.push()
    _save_project_meta(project_id)
    return build_project_detail(project_id)


def _load_project_analysis_and_manifest(
    project: Project,
) -> tuple[Analysis | None, Manifest | None]:
    analysis: Analysis | None = None
    try:
        analysis = _load_analysis_safe(project)
    except MVDError:
        analysis = None

    manifest: Manifest | None = None
    if _has_safe_manifest(project):
        try:
            _, manifest = mvd_api.load_status(project)
        except MVDError:
            manifest = None
    return analysis, manifest


def _serialize_shorts_profile(
    spec: shorts.ShortsProfileSpec,
    default_clips: int,
) -> ShortsProfileInfoOut:
    return ShortsProfileInfoOut(
        id=spec.id,
        label=spec.label,
        min_clips=spec.min_clips,
        max_clips=spec.max_clips,
        scale_max_clips=spec.scale_max_clips,
        default_clips=default_clips,
        min_seconds=spec.min_seconds,
        max_seconds=spec.max_seconds,
        default_reframe=spec.default_reframe,
        rollout_pacing=spec.rollout_pacing,
        strategy_summary=spec.strategy_summary,
    )


def _serialize_planned_short(clip: shorts.PlannedShort) -> PlannedShortOut:
    return PlannedShortOut(
        id=clip.id,
        title=clip.title,
        category=clip.category,
        category_label=clip.category_label,
        reason=clip.reason,
        start=clip.start,
        end=clip.end,
        duration=clip.duration,
        score=clip.score,
        section=clip.section,
        chapter_ids=list(clip.chapter_ids),
        lyric_excerpt=clip.lyric_excerpt,
        hook_text=clip.hook_text,
        bar_count=clip.bar_count,
        is_loop=clip.is_loop,
        rollout_day=clip.rollout_day,
        segments=[
            ShortSegmentOut(
                start=seg.start,
                end=seg.end,
                label=seg.label,
                chapter_id=seg.chapter_id,
            )
            for seg in clip.segments
        ],
    )


def _build_shorts_state(project_id: str, project: Project) -> ShortsStateOut:
    meta = get_project_row(project_id)
    analysis, manifest = _load_project_analysis_and_manifest(project)
    source_video = shorts.resolve_source_video(
        project,
        meta,
        source="auto",
        manifest=manifest,
        analysis=analysis,
    )

    profile_info: ShortsProfileInfoOut | None = None
    if source_video is not None and source_video.duration > 0:
        chapter_count = (
            len(manifest.chapters)
            if (manifest and manifest.chapters)
            else (len(analysis.chapters) if (analysis and analysis.chapters) else 0)
        )
        effective_mode = manifest.mode if manifest else project.config.mode
        spec, default_clips = shorts.detect_shorts_profile(
            duration=source_video.duration,
            mode=effective_mode,
            chapter_count=chapter_count,
        )
        profile_info = _serialize_shorts_profile(spec, default_clips)

    stored = shorts.load_shorts_metadata(project)
    clips_out: list[ShortClipOut] = []
    if stored and isinstance(stored.get("clips"), list):
        for raw_clip in stored["clips"]:
            if not isinstance(raw_clip, dict):
                continue
            video_rel = raw_clip.get("video_path")
            if not isinstance(video_rel, str) or not video_rel:
                continue
            try:
                video_abs = project.path(video_rel)
            except MVDError:
                continue
            if not video_abs.is_file() or video_abs.is_symlink():
                continue
            try:
                clips_out.append(ShortClipOut.model_validate(raw_clip))
            except ValidationError:
                continue

    return ShortsStateOut(
        available=source_video is not None,
        source_kind=source_video.source_kind if source_video else None,
        source_video_path=source_video.relative_path if source_video else None,
        source_duration=source_video.duration if source_video else None,
        profile=profile_info,
        aspect_ratio=stored.get("aspect_ratio") if stored else None,
        reframe_mode=stored.get("reframe_mode") if stored else None,
        generated_at=stored.get("generated_at") if stored else None,
        clips=clips_out,
    )


def get_project_shorts(project_id: str) -> ShortsStateOut:
    """Return shorts generation availability, detected profile, and existing rendered clips."""
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    return _build_shorts_state(project_id, project)


def plan_project_shorts(project_id: str, req: PlanShortsRequest) -> ShortsPlanOut:
    """Plan recommended short clips from the assembled final video without rendering."""
    meta = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    analysis, manifest = _load_project_analysis_and_manifest(project)
    source_video = shorts.resolve_source_video(
        project,
        meta,
        source=req.source,
        manifest=manifest,
        analysis=analysis,
    )
    if source_video is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Assemble a preview or render the final video before planning shorts.",
        )

    effective_mode = manifest.mode if manifest else project.config.mode
    spec, default_clips, planned = shorts.plan_shorts(
        duration=source_video.duration,
        mode=effective_mode,
        analysis=analysis,
        manifest=manifest,
        clip_count=req.clip_count,
        min_duration=req.min_duration,
        max_duration=req.max_duration,
        profile_override=req.profile_override,
    )
    return ShortsPlanOut(
        source_kind=source_video.source_kind,
        source_video_path=source_video.relative_path,
        source_duration=source_video.duration,
        profile=_serialize_shorts_profile(spec, default_clips),
        clips=[_serialize_planned_short(c) for c in planned],
    )


@serialized
def generate_project_shorts(project_id: str, req: GenerateShortsRequest) -> ShortsStateOut:
    """Plan (or use custom clip specs) and render short clips from the final video."""
    meta = get_project_row(project_id)
    project = open_project(project_id)
    analysis, manifest = _load_project_analysis_and_manifest(project)
    source_video = shorts.resolve_source_video(
        project,
        meta,
        source=req.source,
        manifest=manifest,
        analysis=analysis,
    )
    if source_video is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Assemble a preview or render the final video before generating shorts.",
        )

    effective_mode = manifest.mode if manifest else project.config.mode
    chapter_count = (
        len(manifest.chapters)
        if (manifest and manifest.chapters)
        else (len(analysis.chapters) if (analysis and analysis.chapters) else 0)
    )
    spec, _ = shorts.detect_shorts_profile(
        duration=source_video.duration,
        mode=effective_mode,
        chapter_count=chapter_count,
        profile_override=req.profile_override,
    )

    if req.clips:
        if source_video.duration < 2.0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Final video is too short to generate shorts clips.",
            )
        planned: list[shorts.PlannedShort] = []
        for idx, custom in enumerate(req.clips, start=1):
            start_s = min(max(0.0, custom.start), max(0.0, source_video.duration - 2.0))
            end_s = min(source_video.duration, max(start_s + 2.0, custom.end))
            custom_segments = [
                shorts.ShortSegment(
                    start=min(max(0.0, seg.start), max(0.0, source_video.duration - 2.0)),
                    end=min(source_video.duration, max(seg.start + 2.0, seg.end)),
                    label=seg.label.strip(),
                    chapter_id=seg.chapter_id,
                )
                for seg in custom.segments
            ]
            planned.append(
                shorts.PlannedShort(
                    id=f"short_{idx:02d}",
                    title=custom.title.strip(),
                    category=custom.category,
                    category_label=shorts.CATEGORY_LABELS[custom.category],
                    reason=custom.reason.strip() or f"Custom clip ({start_s:.1f}s – {end_s:.1f}s)",
                    start=round(start_s, 2),
                    end=round(end_s, 2),
                    duration=round(end_s - start_s, 2),
                    score=1.0,
                    section=custom.section,
                    chapter_ids=list(custom.chapter_ids),
                    lyric_excerpt=custom.lyric_excerpt,
                    hook_text=custom.hook_text,
                    bar_count=custom.bar_count,
                    is_loop=custom.is_loop or custom.category == "seamless_loop",
                    rollout_day=custom.rollout_day,
                    segments=custom_segments,
                )
            )
    else:
        spec, _, planned = shorts.plan_shorts(
            duration=source_video.duration,
            mode=effective_mode,
            analysis=analysis,
            manifest=manifest,
            clip_count=req.clip_count,
            min_duration=req.min_duration,
            max_duration=req.max_duration,
            profile_override=req.profile_override,
        )

    reframe_mode = req.reframe_mode or spec.default_reframe
    shorts.render_shorts(
        project=project,
        source_video=source_video,
        profile_id=spec.id,
        clips=planned,
        aspect_ratio=req.aspect_ratio,
        reframe_mode=reframe_mode,
    )
    project.storage.push()
    _save_project_meta(project_id)
    return _build_shorts_state(project_id, project)


@serialized
def delete_project_short(project_id: str, short_id: str) -> ShortsStateOut:
    """Delete a single generated short clip from the project."""
    _ = get_project_row(project_id)
    project = open_project(project_id)
    try:
        shorts.delete_short_clip(project, short_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    project.storage.push()
    _save_project_meta(project_id)
    return _build_shorts_state(project_id, project)


@serialized
def clear_project_shorts(project_id: str) -> ShortsStateOut:
    """Remove all generated short clips from the project."""
    _ = get_project_row(project_id)
    project = open_project(project_id)
    shorts.clear_all_shorts(project)
    project.storage.push()
    _save_project_meta(project_id)
    return _build_shorts_state(project_id, project)


def list_providers(capability: str | None = None) -> list[ProviderMetadataOut]:
    """Return metadata schemas for all registered BYOK provider adapters."""
    registry = get_provider_registry()
    valid_caps = ("llm", "media_engine", "transcription", "audio_analysis")
    if capability is not None and capability not in valid_caps:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unsupported capability '{capability}'. Must be one of: {', '.join(valid_caps)}."
            ),
        )
    cap: Any = capability
    return [ProviderMetadataOut.model_validate(schema) for schema in registry.list_schemas(cap)]


def _serialize_studio_settings(stored: studio_settings.StudioSettings) -> StudioSettingsOut:
    registry = get_provider_registry()
    has_secrets: dict[str, dict[str, bool]] = {}
    env_secrets: dict[str, dict[str, bool]] = {}
    legacy_extras: dict[str, Any] = {
        "env_allowed_comfy_hosts": list(get_settings().allowed_comfy_hosts),
    }

    for adapter in registry.list_adapters():
        pid = adapter.metadata.id
        for field_schema in adapter.metadata.config_fields:
            if field_schema.field_type == "secret":
                is_saved = bool(stored.get_secret(pid, field_schema.key))
                has_secrets.setdefault(pid, {})[field_schema.key] = is_saved
                env_vars = (
                    (field_schema.env_var, *field_schema.alt_env_vars)
                    if field_schema.env_var
                    else field_schema.alt_env_vars
                )
                is_env = any(studio_settings.env_key_configured(v) for v in env_vars if v)
                if env_vars:
                    env_secrets.setdefault(pid, {})[field_schema.key] = is_env
                if field_schema.legacy_has_key:
                    legacy_extras[field_schema.legacy_has_key] = is_saved
                if field_schema.legacy_env_key:
                    legacy_extras[field_schema.legacy_env_key] = is_env
            elif field_schema.legacy_key:
                default = [] if field_schema.field_type == "string_list" else field_schema.default
                val = stored.get_config(pid, field_schema.key, default)
                if field_schema.field_type == "string_list":
                    val = list(val) if isinstance(val, list) else []
                legacy_extras[field_schema.legacy_key] = val

    return StudioSettingsOut(
        media_engine_id=stored.media_engine_id,
        provider_configs={pid: dict(cfg) for pid, cfg in stored.provider_configs.items()},
        has_secrets=has_secrets,
        env_secrets=env_secrets,
        env_allowed_hosts=list(get_settings().allowed_comfy_hosts),
        llm_provider=stored.llm_provider,
        llm_model=stored.llm_model,
        llm_base_url=stored.llm_base_url,
        llm_stream=bool(stored.llm_stream),
        llm_max_tokens=stored.llm_max_tokens,
        qc_llm_provider=stored.qc_llm_provider,
        qc_llm_model=stored.qc_llm_model,
        qc_llm_base_url=stored.qc_llm_base_url,
        qc_llm_stream=bool(stored.qc_llm_stream),
        audio_listen=stored.audio_listen,
        audio_llm_provider=stored.audio_llm_provider,
        audio_llm_model=stored.audio_llm_model,
        audio_llm_base_url=stored.audio_llm_base_url,
        audio_llm_stream=bool(stored.audio_llm_stream),
        **legacy_extras,
    )


def get_studio_settings() -> StudioSettingsOut:
    """Return studio-wide connection defaults with all secrets redacted to boolean flags."""
    return _serialize_studio_settings(studio_settings.load_studio_settings())


def update_studio_settings(req: UpdateStudioSettingsRequest) -> StudioSettingsOut:
    """Validate and persist studio-wide connection defaults and write-only credentials."""
    with studio_settings.settings_lock():
        stored = studio_settings.load_studio_settings()
        provided = req.model_fields_set
        registry = get_provider_registry()
        legacy_map = registry.legacy_field_map()
        extras = dict(req.model_extra or {})

        if "media_engine_id" in provided and req.media_engine_id:
            if registry.get("media_engine", req.media_engine_id) is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Unsupported media_engine_id '{req.media_engine_id}'.",
                )
            stored.media_engine_id = req.media_engine_id

        # Merge legacy flat keys into structured updates so one code path validates both.
        incoming_configs: dict[str, dict[str, Any]] = {
            pid: dict(cfg) for pid, cfg in (req.provider_configs or {}).items()
        }
        incoming_secrets: dict[str, dict[str, str | None]] = {
            pid: dict(secs) for pid, secs in (req.provider_secrets or {}).items()
        }
        for legacy_key, raw_val in extras.items():
            if legacy_key not in legacy_map:
                continue
            pid, field_schema = legacy_map[legacy_key]
            if field_schema.field_type == "secret":
                if raw_val is not None:
                    incoming_secrets.setdefault(pid, {})[field_schema.key] = raw_val
            else:
                incoming_configs.setdefault(pid, {})[field_schema.key] = raw_val

        # Snapshot prior URL values for every provider being updated so origin-bound
        # write-only credentials are invalidated if any provider's URL origin changes
        # (including moving from an unset implicit loopback default to a remote origin).
        old_provider_urls: dict[tuple[str, str], str | None] = {}
        for pid in incoming_configs:
            adapter = registry.find_by_id(pid)
            if adapter is None:
                continue
            for field_schema in adapter.metadata.config_fields:
                if field_schema.field_type == "url" and field_schema.key in incoming_configs[pid]:
                    prev_url = stored.get_config(pid, field_schema.key)
                    old_provider_urls[(pid, field_schema.key)] = (
                        prev_url.strip() if isinstance(prev_url, str) and prev_url.strip() else None
                    )

        # Validate & apply non-secret config updates (allowed_hosts first for URL checks).
        for pid, cfg_patch in incoming_configs.items():
            adapter = registry.find_by_id(pid)
            if adapter is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Unknown provider '{pid}' in provider_configs.",
                )
            schema_by_key = {
                f.key: f for f in adapter.metadata.config_fields if f.field_type != "secret"
            }
            # Process string_list (e.g., allowed_hosts) before URL fields.
            ordered_keys = sorted(
                cfg_patch.keys(),
                key=lambda k: (
                    0
                    if (k in schema_by_key and schema_by_key[k].field_type == "string_list")
                    else 1
                ),
            )
            for key in ordered_keys:
                if key not in schema_by_key:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Unknown config field '{key}' for provider '{pid}'.",
                    )
                field_schema = schema_by_key[key]
                val = cfg_patch[key]
                if field_schema.field_type == "string_list":
                    if val is None:
                        hosts = []
                    elif not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"{pid}.{key} must be a list of strings.",
                        )
                    else:
                        hosts = studio_settings.validate_allowed_hosts(val)
                    stored.set_config(pid, key, hosts)
                elif field_schema.field_type == "url":
                    if val is None:
                        stored.set_config(pid, key, None)
                    elif not isinstance(val, str):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"{pid}.{key} must be a string.",
                        )
                    else:
                        studio_settings._reject_control_chars(val, f"{pid}.{key}")
                        if not val.strip():
                            stored.set_config(pid, key, None)
                        elif adapter.metadata.capability == "media_engine":
                            extra_hosts = stored.get_config(pid, "allowed_hosts", [])
                            extra = extra_hosts if isinstance(extra_hosts, list) else []
                            validated = _validate_comfy_url(
                                val,
                                extra_allowed_hosts=extra,
                            )
                            stored.set_config(pid, key, validated)
                        else:
                            stored.set_config(pid, key, studio_settings.validate_llm_base_url(val))
                elif key == "header_name":
                    if val is None:
                        stored.set_config(pid, key, None)
                    elif not isinstance(val, str):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"{pid}.{key} must be a string.",
                        )
                    else:
                        studio_settings._reject_control_chars(val, f"{pid}.{key}")
                        if not val.strip():
                            stored.set_config(pid, key, None)
                        else:
                            stored.set_config(pid, key, studio_settings.validate_header_name(val))
                elif adapter.metadata.capability == "media_engine" and key == "username":
                    if val is None:
                        stored.set_config(pid, key, None)
                    elif not isinstance(val, str):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"{pid}.{key} must be a string.",
                        )
                    else:
                        cleaned_user = studio_settings.validate_basic_auth_username(val)
                        stored.set_config(pid, key, cleaned_user or None)
                elif adapter.metadata.capability == "transcription" and key == "model":
                    if val is not None and not isinstance(val, str):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"{pid}.{key} must be a string.",
                        )
                    validated_tm = studio_settings.validate_optional_transcription_model(val)
                    stored.set_config(pid, key, validated_tm)
                elif field_schema.field_type == "select":
                    if val is None:
                        continue
                    if not isinstance(val, str):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"{pid}.{key} must be a string.",
                        )
                    studio_settings._reject_control_chars(val, f"{pid}.{key}")
                    cleaned_sel = val.strip()
                    valid_opts = {opt.value for opt in field_schema.options}
                    if valid_opts and cleaned_sel not in valid_opts:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Invalid value '{cleaned_sel}' for {pid}.{key}.",
                        )
                    stored.set_config(pid, key, cleaned_sel or None)
                else:
                    if val is not None and not isinstance(val, str):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"{pid}.{key} must be a string.",
                        )
                    cleaned_txt = studio_settings.apply_secret_update(
                        stored.get_config(pid, key),
                        val,
                        f"{pid}.{key}",
                    )
                    stored.set_config(pid, key, cleaned_txt)

        # Invalidate write-only secrets on any provider whose configured URL origin changed
        # (including moving from an unset implicit loopback default to a remote host).
        for (pid, url_key), old_url in old_provider_urls.items():
            new_url = stored.get_config(pid, url_key)
            origin_changed = (
                not studio_settings.same_url_origin(old_url, new_url)
                if old_url is not None
                else (
                    isinstance(new_url, str)
                    and bool(new_url.strip())
                    and not _is_loopback_url(new_url)
                )
            )
            if origin_changed:
                adapter = registry.find_by_id(pid)
                if adapter is None:
                    continue
                sec_patch = incoming_secrets.get(pid, {})
                for field_schema in adapter.metadata.config_fields:
                    if (
                        field_schema.field_type == "secret"
                        and sec_patch.get(field_schema.key) is None
                    ):
                        stored.set_secret(pid, field_schema.key, None)

        old_provider_origins: dict[str, set[tuple[str, str, int]]] = {}
        for prev_slot_prov, prev_slot_url in (
            (stored.llm_provider, stored.llm_base_url),
            (stored.qc_llm_provider, stored.qc_llm_base_url),
            (stored.audio_llm_provider, stored.audio_llm_base_url),
        ):
            if prev_slot_prov and prev_slot_url:
                prev_origin = studio_settings.url_origin(prev_slot_url)
                if prev_origin is not None:
                    old_provider_origins.setdefault(prev_slot_prov, set()).add(prev_origin)

        if "llm_provider" in provided and req.llm_provider is not None:
            primary_changed = req.llm_provider != stored.llm_provider
            stored.llm_provider = req.llm_provider
            if primary_changed:
                if "llm_base_url" not in provided:
                    stored.llm_base_url = None
                if "llm_stream" not in provided:
                    stored.llm_stream = False
        if "llm_model" in provided:
            if req.llm_model is None:
                stored.llm_model = None
            else:
                cleaned_llm_model = studio_settings.validate_llm_model_name(
                    req.llm_model, "llm_model"
                )
                stored.llm_model = cleaned_llm_model or None
        if "llm_base_url" in provided:
            if req.llm_base_url is None:
                stored.llm_base_url = None
            else:
                studio_settings._reject_control_chars(req.llm_base_url, "llm_base_url")
                stored.llm_base_url = (
                    studio_settings.validate_llm_base_url(req.llm_base_url)
                    if req.llm_base_url.strip()
                    else None
                )
        primary_meta = _llm_metadata(stored.llm_provider)
        if primary_meta is None or not primary_meta.supports_streaming:
            stored.llm_stream = False
        elif "llm_stream" in provided and req.llm_stream is not None:
            stored.llm_stream = bool(req.llm_stream)
        if "llm_max_tokens" in provided:
            stored.llm_max_tokens = req.llm_max_tokens

        if "audio_listen" in provided and req.audio_listen is not None:
            stored.audio_listen = req.audio_listen

        for prefix in ("qc_llm", "audio_llm"):
            prov_key = f"{prefix}_provider"
            model_key = f"{prefix}_model"
            url_key = f"{prefix}_base_url"
            stream_key = f"{prefix}_stream"
            validated_model: str | None = None
            if model_key in provided:
                raw_model = getattr(req, model_key)
                if raw_model is not None and raw_model.strip():
                    validated_model = studio_settings.validate_llm_model_name(raw_model, model_key)
                elif raw_model is not None:
                    studio_settings.validate_llm_model_name(raw_model, model_key)
            validated_url: str | None = None
            if url_key in provided:
                raw_url = getattr(req, url_key)
                if raw_url is not None and raw_url.strip():
                    validated_url = studio_settings.validate_llm_base_url(raw_url)
                elif raw_url is not None:
                    studio_settings._reject_control_chars(raw_url, url_key)

            prev_prov = getattr(stored, prov_key)
            if prov_key in provided:
                raw_prov = getattr(req, prov_key)
                if not raw_prov:
                    setattr(stored, prov_key, None)
                    setattr(stored, model_key, None)
                    setattr(stored, url_key, None)
                    setattr(stored, stream_key, False)
                else:
                    provider_changed = raw_prov != prev_prov
                    setattr(stored, prov_key, raw_prov)
                    if provider_changed:
                        if model_key not in provided:
                            setattr(stored, model_key, None)
                        if url_key not in provided:
                            setattr(stored, url_key, None)
                        if stream_key not in provided:
                            setattr(stored, stream_key, False)

            active_prov = getattr(stored, prov_key)
            if active_prov is not None:
                if model_key in provided:
                    setattr(stored, model_key, validated_model)
                if url_key in provided:
                    setattr(stored, url_key, validated_url)
                aux_meta = _llm_metadata(active_prov)
                if aux_meta is None or not aux_meta.supports_streaming:
                    setattr(stored, stream_key, False)
                elif stream_key in provided and getattr(req, stream_key) is not None:
                    setattr(stored, stream_key, bool(getattr(req, stream_key)))

        # Invalidate write-only LLM keys bound to a previous origin when a slot's base_url
        # changes to a new non-official origin unless the key is re-supplied in the same request.
        for slot_prov, slot_url in (
            (stored.llm_provider, stored.llm_base_url),
            (stored.qc_llm_provider, stored.qc_llm_base_url),
            (stored.audio_llm_provider, stored.audio_llm_base_url),
        ):
            if not slot_prov or not slot_url:
                continue
            secret_info = _llm_secret_field(slot_prov)
            if secret_info is None:
                continue
            secret_key = secret_info[0]
            if incoming_secrets.get(slot_prov, {}).get(secret_key) is not None:
                continue
            new_origin = studio_settings.url_origin(slot_url)
            if new_origin is None:
                continue
            slot_meta = _llm_metadata(slot_prov)
            official_origin = slot_meta.official_origin if slot_meta is not None else None
            if official_origin is not None and new_origin == official_origin:
                continue
            prior_origins = old_provider_origins.get(slot_prov, set())
            if slot_meta is not None and slot_meta.requires_base_url:
                # A key saved before any URL was bound must not follow the first URL set later
                # to a remote host (same policy as provider_configs base_url changes above).
                first_remote_bind = not prior_origins and not _is_loopback_url(slot_url)
                if first_remote_bind or (prior_origins and new_origin not in prior_origins):
                    stored.set_secret(slot_prov, secret_key, None)
            elif new_origin not in prior_origins:
                stored.set_secret(slot_prov, secret_key, None)

        # Apply write-only secret updates generically per provider_id -> field_key.
        for pid, sec_patch in incoming_secrets.items():
            adapter = registry.find_by_id(pid)
            if adapter is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Unknown provider '{pid}' in provider_secrets.",
                )
            valid_secret_keys = {
                f.key for f in adapter.metadata.config_fields if f.field_type == "secret"
            }
            for key, raw_val in sec_patch.items():
                if key not in valid_secret_keys:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Unknown secret field '{key}' for provider '{pid}'.",
                    )
                updated_secret = studio_settings.apply_secret_update(
                    stored.get_secret(pid, key), raw_val, f"{pid}.{key}"
                )
                stored.set_secret(pid, key, updated_secret)

        # Validate configured split QC / audio LLM defaults against mvdirector's LLMConfig rules.
        eff_env = studio_settings.build_llm_environ(stored)
        for prefix in ("qc_llm", "audio_llm"):
            active_prov = getattr(stored, f"{prefix}_provider")
            if active_prov is not None:
                _build_optional_llm_config(
                    OptionalLlmConfig(
                        provider=active_prov,
                        model=getattr(stored, f"{prefix}_model"),
                        base_url=getattr(stored, f"{prefix}_base_url"),
                        stream=bool(getattr(stored, f"{prefix}_stream")),
                    ),
                    field_label=prefix,
                    environ=eff_env,
                    allow_custom_provider_origin=True,
                )

        studio_settings.save_studio_settings(stored)
        return _serialize_studio_settings(stored)


def test_llm_connection(req: TestLlmRequest) -> TestLlmResponse:
    """Run a quick JSON (+ optional vision) check via the registered LLMProvider adapter."""
    stored = studio_settings.load_studio_settings()
    provider = req.provider or stored.llm_provider or studio_settings.default_llm_provider()
    adapter = get_provider_registry().get("llm", provider)
    if not isinstance(adapter, LLMProvider):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"LLM provider '{provider}' is not registered.",
        )
    meta = adapter.metadata
    same_provider = provider == stored.llm_provider
    raw_model = (
        req.model if req.model is not None else (stored.llm_model or "" if same_provider else "")
    )
    model = studio_settings.validate_llm_model_name(raw_model, "model")
    if not model and meta.is_local and meta.model_placeholder:
        model = meta.model_placeholder
    raw_base_url = (
        req.base_url
        if req.base_url is not None
        else (stored.llm_base_url if same_provider else None)
    )
    base_url = (
        studio_settings.validate_llm_base_url(raw_base_url)
        if raw_base_url and raw_base_url.strip()
        else None
    )

    environ = studio_settings.build_llm_environ(stored)
    has_override_base = bool(req.base_url and req.base_url.strip())
    secret_info = _llm_secret_field(provider)
    if (
        secret_info is not None
        and not (req.api_key and req.api_key.strip())
        and (has_override_base or base_url)
        and not _same_studio_llm_origin(stored, base_url, provider=provider, is_override=True)
    ):
        # Never forward stored/host cloud API keys to an unconfigured custom base_url override.
        environ.pop(secret_info[1], None)
        for alt in secret_info[2]:
            environ.pop(alt, None)

    if req.api_key is not None:
        studio_settings._reject_control_chars(req.api_key, "api_key")

    stream = (
        (stored.llm_stream if same_provider and meta.supports_streaming else False)
        if req.stream is None
        else bool(req.stream)
    )
    res = adapter.verify_connection(
        model=model,
        base_url=base_url,
        api_key=req.api_key,
        stream=stream,
        check_vision=req.check_vision,
        environ=environ,
    )
    return TestLlmResponse(
        ok=res.ok,
        provider=res.provider,
        model=res.model,
        json_ok=res.json_ok,
        json_detail=res.json_detail,
        json_error_kind=cast(Any, res.json_error_kind),
        json_seconds=res.json_seconds,
        vision=res.vision,
        vision_detail=res.vision_detail,
        vision_error_kind=cast(Any, res.vision_error_kind),
        vision_seconds=res.vision_seconds,
    )


def run_provider_action(
    provider_id: str,
    action_id: str,
    req: ProviderActionRequest,
) -> ProviderActionResponse:
    """Execute an adapter-declared action (e.g. pulling a local model) with SSRF validation."""
    safe_provider_id = _require_safe_id(provider_id, "provider id")
    safe_action_id = _require_safe_id(action_id, "action id")
    adapter = get_provider_registry().find_by_id(safe_provider_id)
    if not isinstance(adapter, LLMProvider):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provider '{safe_provider_id}' does not support actions.",
        )
    action_schema = next((a for a in adapter.metadata.actions if a.id == safe_action_id), None)
    if action_schema is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Action '{safe_action_id}' is not registered on provider '{safe_provider_id}'.",
        )
    stored = studio_settings.load_studio_settings()
    raw_url = (
        req.base_url.strip()
        if req.base_url and req.base_url.strip()
        else (
            stored.llm_base_url
            if stored.llm_provider == safe_provider_id and stored.llm_base_url
            else adapter.metadata.default_base_url_placeholder
        )
    )
    validated_url = _validate_comfy_url(raw_url) if raw_url else None
    input_schema_by_key = {f.key: f for f in action_schema.input_fields}
    unknown_keys = [k for k in req.payload if k not in input_schema_by_key]
    if unknown_keys:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown action payload field(s): {', '.join(sorted(unknown_keys))}.",
        )
    cleaned_payload: dict[str, Any] = {}
    for field_key, field_schema in input_schema_by_key.items():
        if field_key not in req.payload or req.payload[field_key] is None:
            if field_schema.required:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Missing required action payload field '{field_key}'.",
                )
            continue
        raw_val = req.payload[field_key]
        if not isinstance(raw_val, str):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Action payload field '{field_key}' must be a string.",
            )
        max_len = 200 if field_key == "model" else 500
        if len(raw_val) > max_len:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Action payload field '{field_key}' must be at most {max_len} characters.",
            )
        cleaned_val = studio_settings.validate_llm_model_name(raw_val, field_key)
        if field_schema.required and not cleaned_val:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Action payload field '{field_key}' cannot be blank.",
            )
        cleaned_payload[field_key] = cleaned_val
    result = adapter.run_action(action_id, cleaned_payload, base_url=validated_url)
    return ProviderActionResponse(ok=result.ok, detail=result.detail, data=result.data)


def pull_ollama_model(req: PullOllamaModelRequest) -> PullOllamaModelResponse:
    """Backwards-compatible wrapper delegating model pulls to the local LLM adapter action."""
    model = studio_settings.validate_llm_model_name(req.model, "model")
    if not model:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Model name cannot be blank.",
        )
    target_provider = next(
        (
            a.metadata.id
            for a in get_provider_registry().list_adapters("llm")
            if any(act.id == "pull_model" for act in a.metadata.actions)
        ),
        None,
    )
    if target_provider is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No registered LLM provider supports model pulling.",
        )
    res = run_provider_action(
        target_provider,
        "pull_model",
        ProviderActionRequest(payload={"model": model}, base_url=req.base_url),
    )
    return PullOllamaModelResponse(ok=res.ok, model=model, detail=res.detail)


def check_project_comfy_wiring(project_id: str) -> ComfyWiringReportOut:
    """Verify ComfyUI reachability, ``/object_info`` nodes, and project workflow bindings."""
    meta = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    demo_mode = bool(meta["demo_mode"])
    transport: httpx.BaseTransport | None = None
    try:
        if demo_mode:
            transport = _DemoComfyServer().transport()
        else:
            _validate_comfy_url(project.config.comfy.base_url)
            stored = studio_settings.load_studio_settings()
            studio_headers = _studio_comfy_headers_for_url(stored, project.config.comfy.base_url)
            if studio_headers:
                transport = _HeaderInjectingTransport(studio_headers)
        report = mvd_setup.check_comfy_wiring(project.root, comfy_transport=transport)
    finally:
        if transport is not None:
            transport.close()
    return ComfyWiringReportOut(
        url=redact_url(report.url),
        reachable=report.reachable,
        node_count=report.node_count,
        comfy_error=redact_data_paths(report.comfy_error) if report.comfy_error else None,
        workflows_ok=list(report.workflows_ok),
        missing_exports=[redact_data_paths(x) for x in report.missing_exports],
        issues=[
            ComfyWiringIssueOut(label=redact_data_paths(label), detail=redact_data_paths(detail))
            for label, detail in report.issues
        ],
        ok=report.ok,
    )


def inspect_environment(
    *,
    comfy_url: str | None = None,
    ollama_url: str | None = None,
) -> EnvironmentReportOut:
    """Probe local tools, installed mvdirector extras, Ollama, and ComfyUI readiness."""
    stored = studio_settings.load_studio_settings()
    raw_comfy = comfy_url if comfy_url and comfy_url.strip() else stored.active_media_base_url()
    local_meta = _llm_metadata(stored.llm_provider)
    raw_ollama = (
        ollama_url
        if ollama_url and ollama_url.strip()
        else (stored.llm_base_url if local_meta is not None and local_meta.is_local else None)
    )
    validated_comfy = _validate_comfy_url(raw_comfy) if raw_comfy and raw_comfy.strip() else None
    validated_ollama = (
        _validate_comfy_url(raw_ollama) if raw_ollama and raw_ollama.strip() else None
    )
    has_override_comfy = bool(comfy_url and comfy_url.strip())
    comfy_headers = _studio_comfy_headers_for_url(
        stored, validated_comfy, is_override=has_override_comfy
    )
    report = mvd_api.inspect_environment(
        comfy_url=validated_comfy,
        comfy_headers=comfy_headers or None,
        ollama_url=validated_ollama,
    )
    ffmpeg_compat = ffmpeg_check.check_ffmpeg_compatibility()
    return EnvironmentReportOut(
        python_version=report.python_version,
        platform_label=report.platform_label,
        ffmpeg_ok=report.ffmpeg_ok and ffmpeg_compat.ffmpeg_installed,
        ffprobe_ok=report.ffprobe_ok and ffmpeg_compat.ffprobe_installed,
        tools_ok=report.tools_ok and ffmpeg_compat.ok,
        ffmpeg_version=ffmpeg_compat.version,
        ffmpeg_compatible=ffmpeg_compat.ok,
        ffmpeg_error=ffmpeg_compat.error,
        available_encoders=sorted(mvd_media.available_encoders()) if report.ffmpeg_ok else [],
        extras=[
            ExtraStatusOut(name=e.name, installed=e.installed, purpose=e.purpose)
            for e in report.extras
        ],
        ollama=OllamaProbeOut(
            url=redact_url(report.ollama.url),
            reachable=report.ollama.reachable,
            models=list(report.ollama.models),
            error=report.ollama.error,
        ),
        comfy=ComfyProbeOut(
            url=redact_url(report.comfy.url),
            reachable=report.comfy.reachable,
            devices=list(report.comfy.devices),
            vram_total_gb=report.comfy.vram_total_gb,
            vram_free_gb=report.comfy.vram_free_gb,
            comfy_version=report.comfy.comfy_version,
            error=report.comfy.error,
        ),
    )


def cleanup_project_assets(
    project_id: str,
    *,
    delete: bool = False,
    retention_days: int | None = None,
) -> CleanupPlanOut:
    """Preview or delete superseded takes and orphaned generations via mvdirector.api.clean."""
    if retention_days is not None and (
        isinstance(retention_days, bool) or retention_days < 0 or retention_days > 3650
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="retention_days must be an integer between 0 and 3650.",
        )
    ctx = current_request_context()
    lock_cm = get_extensions().lock_provider.acquire(project_id, ctx) if delete else nullcontext()
    # Deleting must never race a render that has written files it has not recorded yet.
    claim_cm = _claim_render_targets(project_id, None, exclusive=True) if delete else nullcontext()
    with claim_cm, lock_cm:
        _ = get_project_row(project_id)
        project = open_project(project_id, read_only=not delete)
        if not project.state.has_manifest():
            return CleanupPlanOut(deleted=delete)
        plan = mvd_api.clean(project, delete=delete, retention_days=retention_days)
        if delete and plan.files:
            _save_project_meta(project_id)
    return CleanupPlanOut(
        superseded_count=len(plan.superseded),
        orphaned_count=len(plan.orphaned),
        file_count=len(plan.files),
        size_bytes=plan.size_bytes,
        files=[project.rel(p) for p in plan.files],
        deleted=delete,
    )


def resolve_project_file(project_id: str, relative_path: str) -> Path:
    """Safely resolve a project asset/input/output file for streaming to the client."""
    _ = get_project_row(project_id)
    project = open_project(project_id, read_only=True)
    return resolve_local_project_file(project.root, project, relative_path)


def serve_project_file(project_id: str, relative_path: str) -> Response:
    """Authorize access, validate path prefix, and serve via the active ``WorkspaceProvider``."""
    _ = get_project_row(project_id)
    safe_rel = validate_servable_relative_path(relative_path)
    return get_extensions().workspace_provider.build_file_response(
        project_id,
        safe_rel,
        current_request_context(),
    )
