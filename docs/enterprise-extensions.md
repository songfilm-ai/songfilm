# Enterprise & Multi-Tenant Extension Seams

SongFilm is licensed under the [Mozilla Public License 2.0](../LICENSE). Open-source SongFilm remains single-user and local by default (SQLite, local workspaces, in-process locks, daemon threads, no authentication).

To build a multi-tenant or enterprise product in a separate private repository **without forking or modifying MPL-2.0 files**, import `songfilm_api` (backend) and `songfilm-ui` (frontend) and plug into the extension seams below.

---

## 1. Backend Extension Seams (`songfilm_api.extensions`)

All 13 backend extension protocols and their local single-user defaults live in [`backend/src/songfilm_api/extensions.py`](../backend/src/songfilm_api/extensions.py); most are re-exported from `songfilm_api` (import `ProfileFilterResolver`, `BackgroundRemovalResolver`, and `BackgroundRemovalHook` directly from `songfilm_api.extensions`).

| Seam | Default (OSS) | Multi-Tenant / Enterprise Role |
| --- | --- | --- |
| `AuthProvider` | `AnonymousAuthProvider` (`tenant_id="default"`) | Authenticate requests (JWT/OIDC/session cookie) and return a validated `RequestContext(tenant_id, user_id, roles, metadata)`. Bound automatically on `/api/projects/*`, `/api/settings/*`, `/api/mix/*`, and `/api/environment`. |
| `MetadataStore` | `SQLiteMetadataStore` | Store studio project metadata, approvals (optionally implementing `merge_project_approvals(...)` for atomic JSONB approval merges), final render status, and Co-Director chat history in PostgreSQL/MySQL with strict `tenant_id` scoping. |
| `WorkspaceProvider` | `LocalWorkspaceProvider` | Namespace ephemeral workspaces (`<base>/<tenant_id>/<project_id>`), wire `mvdirector.Project` with DB `StateStore` + S3/R2 `AssetStorage`, purge object-storage prefixes on delete, and serve media via signed redirect URLs (`build_file_response`). |
| `LockProvider` | `LocalLockProvider` (tenant-keyed `RLock`) | Replace in-process locks with distributed per-project or per-shot leases (Redis / PostgreSQL advisory locks with TTL and fencing epochs). |
| `ComfyProviderResolver` | `DefaultComfyProviderResolver` | Route workloads (`reference`, `plates`, `still`, `video`, `upscale`) with optional `shot_class` (`"driving_video"`, `"hero"`, `"draft"`, `"broll"`) to separate GPU worker pools, sticky warm workers, or hybrid cloud video APIs. |
| `LLMProviderResolver` | `None` (uses `mvdirector.llm.build_llm`) | Intercept SongFilm's direct LLM/VLM calls (`co_director`, `style_refs`) for per-tenant token metering, RPM/TPM queuing, and fallback models. |
| `ProjectScoper` | `None` | Wrap a `Project` with ephemeral runtime config for a billable operation (e.g. leasing an on-demand remote LLM endpoint for `plan`, Vision QC in `stills`/`videos`, and `assistant_chat` without mutating `project.yaml`). |
| `JobRunner` | `ThreadJobRunner` (context-propagating daemon thread) | Enqueue and cancel (`cancel_final_render`) long-running offline final renders onto Celery, Redis/RQ, Temporal, or Cloud Tasks instead of running in-process threads. Also supports optional `is_final_render_active(project_id, ctx)` and `current_cancel_event(project_id, ctx)`. |
| `EventPublisher` | `NoOpEventPublisher` | Stream live `RunEvent` dicts and project lifecycle events (`stage_changed`, `final_render_updated`) to Redis Pub/Sub for SSE/WebSocket push and observability. |
| `PipelineStageHook` (`pipeline_stage_hook`) | `None` | `prepare_stage_kwargs(stage: PipelineStage, project, op, kwargs) -> Mapping[str, Any] | None` injects per-stage kwargs across all 16 `PipelineStage` values via `resolve_stage_kwargs(...)` without coupling host logic into OSS `service.py`. |
| `ProfileFilterResolver` (`profile_filter_resolver`) | `None` | `resolve(project_id, project, ctx) -> ProfileFilterHook | None` filters eligible workflow profiles returned by `GET /api/projects/{id}/profiles` and routed during generation. |
| `BackgroundRemovalResolver` (`background_removal_resolver`) | `None` (cutouts disabled; uploads keep their original background) | `resolve(project_id, project, *, demo_mode, ctx)` returns an mvdirector `BackgroundRemovalHook` (e.g. a GPU segmentation model) used when an upload sets `clean_background: true`. SongFilm composites the subject on neutral grey `#EBEBEB` and saves it as a derived `cutouts/<stem>_cutout.png` sibling bound to the source's content. Generation conditions on the cutout, while the original stays verbatim for display, provenance and QC. Return `None` to decline for that request. |
| `ExecutionHook` | `NoOpExecutionHook` | Enforce hosted policies (`create_project`, `rename_project`, `delete_project`, `update_mode`, `upload_inputs`, `update_shot_profiles`, `batch_regenerate_shots`, `start_final_render`, `cancel_final_render`, `start_autopilot`, `update_routing`, `merge_or_delete_shot`), wrap billable stages in `operation_scope()` for reserve-to-settle credit ledgers and concurrency caps, and react to `on_stage_transition()` (e.g., pre-warming the video GPU pool when a project enters `stills_review`). |

`SongFilmExtensions` also accepts three hook/control fields: `prompt_overlay_hook_factory` (per-request `PromptOverlayHook`), `prompt_event_sink_factory` (privacy-safe `PromptEventSink`), and `co_director_extra_controls` (up to 128 extra control descriptions appended to the Co-Director's `REAL STUDIO CONTROLS` prompt).

### Composing the FastAPI App

Pass your `SongFilmExtensions`, additional routers (auth, billing, SSE streams, job cancellation), custom lifespan, and middleware/exception-handler configuration to `create_app()`:

```python
from contextlib import asynccontextmanager
from fastapi import APIRouter, FastAPI
from songfilm_api import Settings, SongFilmExtensions
from songfilm_api.main import create_app

@asynccontextmanager
async def enterprise_lifespan(app: FastAPI):
    # Initialize Postgres pool, Redis client, telemetry, etc.
    yield

app = create_app(
    settings=Settings(),
    extensions=SongFilmExtensions(
        auth_provider=MyJwtAuthProvider(),
        metadata_store=MyPostgresMetadataStore(pool),
        workspace_provider=MyR2WorkspaceProvider(r2_client),
        lock_provider=MyRedisLockProvider(redis),
        comfy_provider_resolver=MyPooledComfyRouter(pools),
        llm_provider_resolver=MyMeteredLLMResolver(limiter),
        job_runner=MyCeleryJobRunner(celery_app),
        event_publisher=MyRedisEventPublisher(redis),
        execution_hook=MyCreditLedgerHook(ledger),
    ),
    extra_routers=[auth_router, billing_router, sse_router],
    extra_lifespan=enterprise_lifespan,
    configure_app=register_enterprise_middleware,
    title="SongFilm Cloud API",
)
```

`extra_routers` and `configure_app` run **before** the optional static SPA catch-all route (`/{full_path:path}`), so enterprise endpoints are never shadowed.

### Optional `ExecutionHook` Methods (duck-typed)

SongFilm looks these up with `getattr` on the installed `ExecutionHook`, so they are **not** part of `NoOpExecutionHook` and a host only implements the ones it needs. Every hook failure or `None`/falsy result falls back to the built-in local behavior.

| Method | Called when | Contract |
|---|---|---|
| `separate_stems(*, project_id, project, mix_path, vocals_out, drums_out=None, model, device) -> bool` | Preparing a project from a full mix, and when a live lip-sync project has only a mix (isolating `vocals.wav`). | Write the isolated vocals (and optionally drums) to the given paths and return `True`. Returning `False` (or raising) falls back to local Demucs. |
| `transcribe_audio(*, project_id, project, audio_path, model_size, language, multilingual) -> Transcript \| None` | Auto-transcribing lyrics for a live vocal track with no lyrics, and in `prepare`. | Return an `mvdirector` `Transcript`, or `None` to use local `faster-whisper`. Hosts that run Whisper elsewhere should apply `mvdirector.audio.lyrics.filter_hallucinated_segments` to their raw segments. |
| `on_live_progress(project_id, snapshot \| None) -> None` | A tracked operation starts, changes stage (`snapshot` dict with `operation`, `label`, `completed_items`, `total_items`, `percent`, `elapsed_seconds`, ...) and ends (`None`). | Mirror worker-local progress to shared storage so `GET /api/projects/{id}/progress` stays live across processes. Exceptions are swallowed. |
| `on_plan_milestone(project_id, key, payload_dict, ctx, *, publish_sse=True) -> None` | Planning emits each canonical milestone (`stem_lyric_sync`, `audio_analysis`, `treatment_cast`, `shot_planning`) or enriches `stem_lyric_sync` in place (`publish_sse=False`). | Persist and/or stream planning milestone cards to clients without emitting duplicate SSE events on in-place enrichment. |
| `analyze_audio(*, project_id, project, apply_tuning, mode, analyze_kwargs) -> tuple[Project, Analysis] \| Analysis \| None` | Running audio analysis during planning (not in demo mode). | Run beat/harmony/Stem Autopsy analysis on a worker and return the result, or `None` to run `mvdirector.api.analyze()` locally. A bare `Analysis` is written to `analysis.json` locally; the analysis files are then pushed to workspace storage. |
| `assemble_video(*, project_id, project, assemble_kwargs) -> Path \| str \| None` | Every `mvdirector.api.assemble()` call (draft assembly and final renders; not in demo mode). | Assemble on a worker and return the output path, which must be a regular, non-symlink file inside the project root; anything else (or `None`) falls back to local assembly. |
| `on_plan_regenerated(project_id, project, *, phase, ctx) -> None` | After a **re-plan** succeeds (the project already had a manifest) and stale plan assets were wiped, after staged portraits are re-applied and storage is pushed. Not called on a project's first plan, on failed or cancelled plans, or when an unchanged plan is reused. | Clear host-side state that pointed at the wiped assets (for example DB render metadata or derived caches). `phase` is `full`, `treatment` or `shots`. Exceptions are logged and never abort the saved plan. |

When `transcribe_audio` is implemented it is also forwarded into `mvdirector.api.analyze(..., transcriber=...)`, so analysis of stem-pack projects reuses the host's remote Whisper. Storage backends may also implement optional incremental/cleanup helpers (`push_file`, `push_paths`, `pull_file`, `list_relative_paths`, `delete_object`, `delete_objects`, `delete_prefix`, `delete_file`) for fine-grained sync and remote cleanup.

Raise `ComfyCancelledError` from `separate_stems`, `transcribe_audio`, `analyze_audio`, or `assemble_video` when the user pauses Autopilot or cancels a render (check `_AUTOPILOT_PAUSE_EVENTS` or your own cancel signal): SongFilm propagates it instead of falling back to slow local CPU processing. Intermediate artifacts (isolated `vocals.wav`, transcribed lyrics, word timestamps, config) are pushed to the project's `AssetStorage.push_file` as soon as they are produced, when the storage implements it.

### Security Invariants

- **`RequestContext.tenant_id`** is validated on construction with `mvdirector.models.validate_safe_id` (rejecting path traversal, slashes, whitespace, and dotfiles).
- **`update_mode` policy gate**: `ExecutionHook.check_policy("update_mode", ...)` runs *before* URL validation or config persistence so hosted deployments can block tenant-supplied `comfy_url` / `llm_*` overrides with `403 Forbidden`.
- **Media authorization**: `serve_project_file()` verifies project access through `MetadataStore.get_project(project_id, ctx)` before calling `WorkspaceProvider.build_file_response()`.
- **`StateStore`-agnostic checks**: SongFilm checks `project.state.has_manifest()` and `project.load_analysis()` instead of assuming local `manifest.json` / `analysis.json` files.

---

## 2. Frontend Extension Seams (`frontend/src/`)

[`frontend/src/index.ts`](../frontend/src/index.ts) exports the studio root (`App` / `SongFilmStudio`), stage components, API client configuration hooks, and React composition context:

### API Client Configuration (`configureApiClient`)

Call `configureApiClient()` once before rendering the studio to attach auth headers, session cookies, a custom `fetchImpl`, signed media URL builders, or global `401`/`402` error handlers:

```tsx
import { configureApiClient } from "songfilm-ui";

configureApiClient({
  baseUrl: "https://api.example.com",
  credentials: "include",
  getHeaders: async () => ({
    Authorization: `Bearer ${await auth.getAccessToken()}`,
    "X-Tenant-Id": tenantStore.currentTenantId,
  }),
  onError: (err) => {
    if (err.status === 401) auth.redirectToLogin();
    if (err.status === 402) billing.openUpgradeModal(err.message);
  },
  buildFileUrl: (projectId, relativePath, cacheBust) =>
    signMediaUrl(projectId, relativePath, cacheBust),
});
```

### Studio Features, UI Slots, and Live Subscriptions (`StudioConfig` / `StudioProvider`)

Render `<SongFilmStudio config={...} />` (or wrap with `<StudioProvider config={...}>`) to customize branding, hide local-only engine settings, inject enterprise chrome, stream real-time updates, and trigger GPU pre-warming on stage transitions:

```tsx
import { SongFilmStudio } from "songfilm-ui";

export function EnterpriseStudioShell() {
  return (
    <SongFilmStudio
      config={{
        brandName: "SongFilm Cloud",
        brandSubtitle: "Managed Multi-Tenant Studio",
        features: {
          showEngineSettings: false,
          allowDemoMode: false,
          defaultDemoMode: false,
        },
        slots: {
          headerRight: <AccountAndCreditsMenu />,
          topBanner: <WorkspaceNoticeBanner />,
          projectBanner: (project) => <GpuQueueBanner project={project} />,
          stageSummary: (project, stage) => <StageUsageSummary project={project} stage={stage} />,
          // `sidebarTop` and `sidebarBottom` are also available if your host mounts `<ProjectSidebar />` separately.
        },
        subscribeToProject: (projectId, { onRefreshRequested }) => {
          const es = new EventSource(`/api/enterprise/projects/${projectId}/events`);
          es.addEventListener("run_event", () => onRefreshRequested());
          return () => es.close();
        },
        onStageChange: (project, step) => {
          if (step === "stills") {
            void fetch(`/api/enterprise/projects/${project.id}/prewarm-video`, { method: "POST" });
          }
        },
      }}
    />
  );
}
```
