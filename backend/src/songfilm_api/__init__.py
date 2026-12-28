# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""SongFilm Music Video Studio backend package."""

from __future__ import annotations

__version__ = "2.10.0"

from songfilm_api.config import Settings, get_settings, set_settings
from songfilm_api.extensions import (
    DEFAULT_REQUEST_CONTEXT,
    AnonymousAuthProvider,
    AuthProvider,
    ComfyProviderResolver,
    DefaultComfyProviderResolver,
    EventPublisher,
    ExecutionHook,
    JobRunner,
    LLMProviderResolver,
    LLMPurpose,
    LocalLockProvider,
    LocalWorkspaceProvider,
    LockProvider,
    MetadataStore,
    NoOpEventPublisher,
    NoOpExecutionHook,
    OperationContext,
    OperationKind,
    PipelineStage,
    PipelineStageHook,
    ProjectScoper,
    RequestContext,
    SongFilmExtensions,
    SQLiteMetadataStore,
    ThreadJobRunner,
    WorkloadKind,
    WorkspaceProvider,
    current_request_context,
    get_extensions,
    resolve_stage_kwargs,
    set_extensions,
    use_request_context,
)

__all__ = [
    "__version__",
    "AnonymousAuthProvider",
    "AuthProvider",
    "ComfyProviderResolver",
    "DEFAULT_REQUEST_CONTEXT",
    "DefaultComfyProviderResolver",
    "EventPublisher",
    "ExecutionHook",
    "JobRunner",
    "LLMProviderResolver",
    "LLMPurpose",
    "LocalLockProvider",
    "LocalWorkspaceProvider",
    "LockProvider",
    "MetadataStore",
    "NoOpEventPublisher",
    "NoOpExecutionHook",
    "OperationContext",
    "OperationKind",
    "PipelineStage",
    "PipelineStageHook",
    "ProjectScoper",
    "RequestContext",
    "SQLiteMetadataStore",
    "Settings",
    "SongFilmExtensions",
    "ThreadJobRunner",
    "WorkloadKind",
    "WorkspaceProvider",
    "current_request_context",
    "get_extensions",
    "get_settings",
    "resolve_stage_kwargs",
    "set_extensions",
    "set_settings",
    "use_request_context",
]
