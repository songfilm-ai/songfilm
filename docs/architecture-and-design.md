# SongFilm Architecture & Engineering Guide

This document is written by engineers, for engineers. It explains how **SongFilm** is built and architected, how the separated [`frontend/`](../frontend/) and [`backend/`](../backend/) packages communicate, how the backend orchestrates [`mvdirector`](https://github.com/songfilm-ai/mvdirector) and [`weaveshift`](https://github.com/songfilm-ai/weaveshift), how cloudless and cloud execution paths work under the hood, and how to extend the system cleanly.

---

## 1. System Topology & Package Boundaries

SongFilm is split into two independent packages with **zero shared runtime code**:

- **[`frontend/`](../frontend/) (`songfilm-ui`)**: A React 18 + TypeScript + Vite + Tailwind CSS v4 Single-Page Application (SPA) with two top-level workspaces (**Music Video** and **Audio Mix**), a studio-wide **Settings** modal, and an **AI Co-Director** drawer.
- **[`backend/`](../backend/) (`songfilm-api`)**: A FastAPI + SQLite service that imports `mvdirector` and `weaveshift` as Python libraries (`/api/projects/*`, `/api/settings/*`, `/api/mix/*`, `/api/environment`, `/api/health`).

The **only** coupling between frontend and backend is the HTTP+JSON REST contract, defined on the backend in [`schemas.py`](../backend/src/songfilm_api/schemas.py) and [`mix_schemas.py`](../backend/src/songfilm_api/mix_schemas.py) and mirrored on the frontend in [`types.ts`](../frontend/src/types.ts).

```mermaid
flowchart TB
    subgraph Browser["Browser Client (frontend/ — Vite dev server :5173 or static /app/static)"]
        App["App.tsx (Root State, Workspace Router & Job Polling)"]
        Header["Header.tsx (Stage Stepper, Video/Mix Switch, Settings & Co-Director Triggers)"]
        VideoViews["Music Video Views\nDropStartView → BlueprintView → CastAndWorldView\n→ CinemaReviewDesk (Stills/Videos) → StageAssemble\n(+ AutopilotMonitor)"]
        MixUI["mix/AudioMixStudio.tsx\n(4-Step WeaveShift Wizard & History)"]
        Modals["SettingsModal.tsx (General / Advanced + DynamicProviderForm)\nCoDirectorPanel.tsx (Live Shot Monitor & Fix Cards)"]
        ApiClient["api.ts (Typed Fetch Wrapper & projectFileUrl)"]
    end

    subgraph FastAPI["FastAPI Backend (backend/ — Uvicorn :8000)"]
        Main["main.py (create_app, CORS, RequestBodyLimitMiddleware,\nMVDError/ProjectLocked/ComfyResourceError/LLMQuotaError/422/424 Handlers)"]
        ProjRouter["routers/projects.py (/api/projects/*)"]
        SettingsRouter["routers/settings.py (/api/settings/*)"]
        MixRouter["routers/mix.py (/api/mix/*)"]
        Service["service.py (Stage Gates, Orchestration, Live Progress,\nAutopilot & Offline Final Render)"]
        Support["Domain Modules\ncore/ · adapters/ · assistant.py · audio_polish.py · audio_intel.py\nband_photo.py · cutouts.py · lipsync_inspection.py · shot_merge.py\nshorts.py · style_refs.py · studio_settings.py · ffmpeg_check.py · compat_legacy.py · demo.py"]
        MixSvc["mix_service.py + mix_profiles.py\n(Async WeaveShift Jobs & Mix-to-Video Bridge)"]
        Ext["extensions.py (13 Pluggable OSS / Enterprise Protocols + 3 Hook/Control Fields)"]
    end

    subgraph Persistence["Local Persistence (SONGFILM_DATA_DIR, default backend/data/)"]
        SQLite[("SQLite WAL\nsongfilm.db")]
        SettingsFile[("Studio Secrets & Defaults\nstudio_settings.json (0600)")]
        SharedWF[("Shared ComfyUI Workflows\nworkflows/*.json")]
        Workspaces[("Project & Mix Workspaces\nprojects/<id>/ · mixes/")]
    end

    subgraph Engines["Python Engines + External Providers"]
        MVD["mvdirector (>=2.20.0,<3.0)\n(analyze, plan, lint_assets, generate, qc, assemble)"]
        WS["weaveshift (>=1.0.0)\n(track analysis, transition scoring, render, cue sheets)"]
        Providers["Execution Backends\nDemoComfyProvider | Registered Local/GGUF Media & LLM Adapters\n| Remote BYOK LLM & GPU Providers"]
    end

    App --> Header & VideoViews & MixUI & Modals
    VideoViews & MixUI & Modals --> ApiClient
    ApiClient -- "REST /api/*" --> Main
    Main --> ProjRouter & SettingsRouter & MixRouter
    ProjRouter & SettingsRouter --> Service & Support & Ext
    MixRouter --> MixSvc
    Service & Support & MixSvc --> SQLite & SettingsFile & SharedWF & Workspaces
    Service & Support --> MVD
    MixSvc --> WS
    MVD --> Providers
```

---

## 2. Core Engineering Philosophy (YAGNI, DRY, KISS)

1. **One Canonical Snapshot Response (`ProjectDetail`) — KISS**:
   Every project mutation endpoint returns the full `ProjectDetail` DTO built by `service.build_project_detail(project_id)`. Frontend views simply `await api.*(...)` and pass the returned snapshot to `onUpdated(updatedProject)` without stitching partial patches or maintaining complex client caches.
2. **Never Duplicate Engine Logic — DRY**:
   SongFilm is a studio orchestration layer over `mvdirector` and `weaveshift`, not a fork. Beat/bar/vocal analysis, planning, prompt composition (`compose_still_prompt`, `compose_motion_prompt`), ComfyUI execution, QC gates (`ImageQC`, `VideoQC`, Vision QC), retry ladders, and assembly all execute inside `mvdirector.api`. Continuous audio mixing and cue sheets execute inside `weaveshift`.
3. **Local-First Single-User Default with Clean Extension Seams — YAGNI**:
   Open-source SongFilm runs with zero external infrastructure (SQLite WAL, local directories, in-process locks, daemon threads, no auth). Hosted multi-tenant deployments plug in authentication, PostgreSQL, S3/R2, Redis locks, pooled GPU routers, and external job queues through [`extensions.py`](../backend/src/songfilm_api/extensions.py) and [`studio.tsx`](../frontend/src/studio.tsx) without modifying MPL-2.0 files (see [Enterprise & Multi-Tenant Extension Seams](enterprise-extensions.md)).

---

## 3. On-Disk Layout & Dual-Store Data Model

### 3.1 `SONGFILM_DATA_DIR` Directory Layout

All persistent state lives under `SONGFILM_DATA_DIR` (defaults to `backend/data/`):

```text
<SONGFILM_DATA_DIR>/
├── songfilm.db                    # SQLite WAL DB (studio metadata, approvals, chat, mix jobs)
├── studio_settings.json           # Studio-wide ComfyUI/LLM defaults & write-only API keys (0600)
├── workflows/                     # Shared ComfyUI *.api.json & *.bindings.json auto-seeded into projects
├── mixes/                         # WeaveShift Audio Mix Studio uploaded tracks, previews & rendered mixes
└── projects/
    └── proj_<12hex>/              # 100% valid standalone mvdirector CLI workspace
        ├── project.yaml           # mvdirector ProjectConfig (non-secret settings)
        ├── analysis.json          # Beat grid, bars, vocal windows, musical_features, cues, broadcast_qa
        ├── manifest.json          # VisualBible, cast, sets, props, shots, attempts, QC reports
        ├── shorts.json            # Planned/rendered YouTube Shorts metadata (shorts.py)
        ├── .run.lock              # mvdirector LocalStateStore PID writer lock
        ├── inputs/                # mix.wav, vocals.wav, drums.wav, lyrics.txt, style.md, stems/, style_refs/, .mix_original.wav
        ├── workflows/             # Project-local ComfyUI *.api.json & *.bindings.json
        ├── assets/                # reference/, plates/, props/, stills/, videos/, segments/, sfx/, sketches/
        └── output/                # Assembled master MP4, YouTube .chapters.txt, output/shorts/*.mp4
```

### 3.2 What Lives in SQLite vs. the `mvdirector` Workspace

- **`mvdirector` workspace (`projects/<id>/`)** owns creative and generation truth (`project.yaml`, `analysis.json`, `manifest.json`, `inputs/`, `assets/`, `output/`). Any project folder can be inspected or operated on directly with the `mvd` CLI.
- **SQLite (`songfilm.db`)** owns studio workflow state that `mvdirector` intentionally omits: project list/metadata, wizard stage, two-phase still & video approval maps, exclusions, background `final_render` and `autopilot` job state, AI Co-Director chat history, and Audio Mix Studio (`weaveshift`) tracks and jobs.

```mermaid
erDiagram
    PROJECTS ||--o{ CHAT_MESSAGES : "has"
    PROJECTS ||--|| MVD_WORKSPACE : "maps to disk folder"
    MVD_WORKSPACE ||--o| ANALYSIS_JSON : "contains"
    MVD_WORKSPACE ||--o| MANIFEST_JSON : "contains"
    MANIFEST_JSON ||--|| VISUAL_BIBLE : "embeds"
    MANIFEST_JSON ||--o{ SHOT : "contains"
    MIX_JOBS ||--o| MIX_JOBS : "plan_job_id"

    PROJECTS {
        string id PK "proj_<12hex>"
        string title "Song title"
        string mode "standard | mix"
        string music_style "Genre / tempo / vibe"
        string director_guidance "Visual brief & camera style"
        string exclusions_json "JSON list of Do Not Show items"
        int demo_mode "1 = DemoComfyProvider, 0 = Live"
        string stage "inputs | prompts_review | stills_review | video_prompts_review | videos_review | assembled"
        int prompts_approved "0 or 1"
        int video_prompts_approved "0 or 1"
        string still_approvals_json "JSON map: shot_id -> pending|approved|rejected"
        string video_approvals_json "JSON map: shot_id -> pending|approved|rejected"
        string last_events_json "JSON array of RunEvent dicts"
        string assembled_video_path "Relative path e.g. output/Title.mp4"
        string final_render_json "Optional offline FinalRenderJob state"
        string autopilot_json "Optional AutopilotJob state"
        string created_at "ISO-8601 UTC"
        string updated_at "ISO-8601 UTC"
    }

    CHAT_MESSAGES {
        string id PK "msg_<12hex>"
        string project_id FK "references PROJECTS.id"
        string role "user | assistant"
        string content "Markdown message text"
        string shot_id "Optional focused shot e.g. s001"
        string suggested_fix_json "Optional SuggestedShotFix JSON"
        string created_at "ISO-8601 UTC (microseconds; replies sort after their message)"
    }

    MIX_FILES {
        string id PK "Uploaded/rendered audio file id"
        string filename "Original display name"
        string stored_name "Sanitized on-disk filename under mixes/"
        string kind "upload | render | snippet | cue_csv"
        int size_bytes "File size"
        string info_json "Audio metadata (duration, sample_rate, channels)"
        string created_at "ISO-8601 UTC"
    }

    MIX_JOBS {
        string id PK "WeaveShift job id"
        string kind "plan_two_track | execute_two_track | preview_two_track | plan_setlist | execute_setlist | preview_setlist"
        string status "queued | analyzing | scoring | rendering | done | failed"
        string profile_name "Built-in or custom TOML profile"
        string plan_job_id "Links preview/execute jobs to their plan"
        string plan_payload_json "Optional serialized plan request payload"
        string result_json "Scores, transition points, rendered outputs"
        string error "Optional failure message"
        string created_at "ISO-8601 UTC"
        string updated_at "ISO-8601 UTC"
    }
```

### 3.3 Why `still_approvals` and `video_approvals` Live in SQLite

In `mvdirector`'s native review policy, `Shot.review` tracks final clip acceptance. In SongFilm, the director reviews every shot **twice** (first approving every still before spending GPU time on video generation, then approving every video clip before final assembly). Persisting `still_approvals_json` and `video_approvals_json` in SQLite provides clean two-phase gating while staying synchronized with `mvdirector.api.approve` and `mvdirector.api.reject`. Approving a QC-passed still also sets mvdirector's `AssetState.reviewer_approved` (when the installed release has it) so video QC judges only motion after that approved Frame 1; picking another take or a newly repaired still clears it. Every still or video approval also records the approved attempt and shot type on the manifest (`reviewer_approved_attempt`, `reviewer_approved_shot_type`), and approvals are re-checked when the project is read: a recorded approval whose attempt or type no longer matches the manifest counts as pending. Legacy projects (`approval_schema_version` 0) get a one-time backfill that resets suspect approvals (fallback conversions, missing or non-reviewable takes, restarted stills) to pending. An explicit shot-type switch sets `Shot.user_locked_type` and clears `Shot.fallback_from` (and the `fallback` review reason), and legacy self-referential records (`fallback_from == type`) are healed on read, on non-type edits and during the backfill, so a restored shot is not treated as a fallback; a switch between lip-sync and non-lip-sync supersedes the old video; `ProjectDetail.video_engine_mismatches` lists clips rendered by the wrong engine for the shot's current type. Set and prop edits keep existing approvals unless the request sets `reset_affected_approvals`. Swapping a shot's selected still take (`choose_project_take`) claims shot-level render targets to fence concurrent generation, resets stale videos with `reviewer_reset=True` and clears their reviewer-approval metadata when supported by the installed `mvdirector` signature (`_mvd_target_accepts`), and merges approval updates atomically without clobbering concurrent sibling shot edits.

Planning progress is reported through four canonical milestones, in order: `stem_lyric_sync` (1. Vocal Separation & Lyric Sync), `audio_analysis` (2. Beat & Section Analysis), `treatment_cast` (3. Visual World & Cast Design) and `shot_planning` (4. Directing Shots). `stem_lyric_sync` is emitted as soon as vocals and lyrics are prepared and is then enriched in place, without a second SSE event, once full analysis finishes. When `apply_tuning` changes `project.yaml` during analysis, the file is pushed to storage alongside `analysis.json` so the UI and remote storage see the auto-tuned `planning.max_lipsync_share`.

Re-planning a project that already has a manifest wipes the plan-derived assets that the new plan invalidates, both locally and in remote storage. *Regenerate Plan* and *Rethink Story* (`phase` `full` / `treatment`) remove cast, set and prop assets (`assets/reference/` except `staged_portraits/` and `preplan/`, `assets/plates/`, `assets/props/`) as well as shot and render outputs (stills, videos, draft grids, `output/`, `shorts/`, `shorts.json`, still choices, `assets/sfx/`) and clear `final_render`. *Save & Apply Story to Shots* (`phase` `shots`) keeps cast, set and prop assets and wipes only shot and render outputs. `inputs/`, `project.yaml`, `analysis.json` and branding/cover art are never touched, and a project's first plan never wipes anything. Paths are resolved symlink-free inside the project root, and remote deletion uses one listing plus a batched delete.

---

## 4. Pipeline Stage State Machine & Pre-Spend Guardrails

The studio progresses through six persisted stages (`ProjectStage`), enforced by backend preconditions in [`service.py`](../backend/src/songfilm_api/service.py):

```mermaid
stateDiagram-v2
    direction TB
    [*] --> inputs: POST /api/projects (mvd_api.init_project)

    state "1. inputs" as inputs
    state "2. prompts_review" as prompts_review
    state "3. stills_review" as stills_review
    state "4A. video_prompts_review" as video_prompts_review
    state "4B. videos_review" as videos_review
    state "5. assembled" as assembled

    inputs --> inputs: POST /inputs, /inputs/stems, /inputs/polish,\n/prepare, /tune, /inputs/sample, /brief
    inputs --> prompts_review: POST /plan (mvd_api.analyze + mvd_api.plan)

    prompts_review --> prompts_review: PUT /prompts, PATCH /bible,\nGET /assets/lint
    prompts_review --> stills_review: POST /prompts/approve

    stills_review --> stills_review: References / Band Photo / Plates / Props\nPOST /stills/generate, /draft-grid, /stills/{shot_id}/review
    stills_review --> video_prompts_review: All shot stills approved

    video_prompts_review --> video_prompts_review: PUT /prompts (motion_prompt)
    video_prompts_review --> videos_review: POST /video-prompts/approve

    videos_review --> videos_review: POST /videos/generate, /shots/{shot_id}/sfx,\nPOST /videos/{shot_id}/review
    videos_review --> assembled: All clips approved + POST /assemble\n(or Rough Cut preview / Final Render / Shorts)
```

### Enforced Preconditions & Pre-Spend Guardrails
- **Unconditional upload metadata stripping:** Every audio ingest path (including `mix_service.py`) runs through FFmpeg with `-map_metadata -1 -fflags +bitexact -vn` (no raw copy fast-path). Uploaded images are Pillow EXIF-transposed and re-encoded to metadata-free PNGs.
- **Multi-stem pack safety (`upload_stem_pack`)**: Streams `.zip`/`.wav`/`.mp3`/`.flac` uploads to an isolated staging directory and delegates zip-slip/zip-bomb/symlink-hardened extraction and instrument classification to `mvdirector.audio.stem_pack.ingest_stem_sources`.
- **Stage gates**:
  - `generate_reference_sheets` / `lock_reference_sheet` reject `visual` (characterless) projects (`400`).
  - `generate_project_stills` requires `prompts_approved == True`.
  - `approve_video_prompts` requires all stills approved; `generate_project_videos` requires `video_prompts_approved == True`.
  - `assemble_project_video(force=False)` requires all video clips approved and calls `mvd_api.approve(...)` beforehand so `mvdirector`'s internal `review.is_ready(shot)` passes cleanly.
- **Asset coverage lint**: `GET /api/projects/{id}/assets/lint` exposes `mvdirector.api.lint_assets` findings (`CoverageLintCard.tsx` with one-click Hero Prop creation). Since mvdirector 2.16.0 these come from structured shot bindings (`ShotSpec.focal_objects`, props, settings, characters) rather than nouns in prompt prose, so projects planned before 2.16 show undeclared-prop findings only after re-planning. Pricing and billing UI/endpoints live outside open-source SongFilm (injectable via `StudioSlots.stageSummary` and `extra_routers`).
- **Opening-hook priority**: Shots within `planning.opening_seconds` (`shot.is_opening == True`) get extra retry budget, optional QC threshold margin, an `Opening` badge, and sort first in the review queue (`frontend/src/lib/reviewQueue.ts`).

---

## 5. Execution Model: Sync Requests, Background Jobs & Live Progress

SongFilm combines synchronous stage endpoints with three asynchronous background job runners and lock-free progress polling:

| Execution Path | Trigger Endpoint | Blocking vs. Async | Persistence & UI Updates |
| --- | --- | --- | --- |
| **Single-stage generation** (plan, analyze, casting, stills, regenerate, videos, references, plates, props) | `POST /api/projects/{id}/{plan,analyze,casting/prepare-all,stills/generate,shots/regenerate,videos/generate,...}` | Sync HTTP by default, or `202 Accepted` (`AsyncJobAcceptedOut`) via `_launch_oss_background_job()` when `async_mode=true` on the 6 stage endpoints (`plan`, `analyze`, `casting/prepare-all`, `stills/generate`, `shots/regenerate`, `videos/generate`). Long stage runs use per-shot/project target fencing (`_claim_render_targets`) and short-lived manifest-merge locks (`hold_project_lock=False`) instead of holding `@serialized` across GPU work. | Live ComfyUI node/step progress and `RunEvent` updates are isolated per operation in `_LIVE_PROGRESS_STACKS` and routed via context-bound `_CURRENT_LIVE_PROGRESS_ENTRIES` and shot ownership (`_owner_shot_ids`, `_accepts_run_events`) so overlapping single-shot, disjoint-batch, and project-wide stages (`plates`, `references`, `props`, `draft_grid`) never corrupt each other's counters or resurrect closed entries; polled **without locking** via `GET /api/projects/{id}/progress` (`LiveGenerationBar.tsx`). |
| **Autopilot** (hands-free end-to-end pipeline) | `POST /api/projects/{id}/autopilot`, `/autopilot/resume` & `/autopilot/pause` | Async daemon worker thread | Persisted in `projects.autopilot_json`; `App.tsx` polls `GET /api/projects/{id}` every 1.5s while active. Pause/restart races are prevented by checking `_autopilot_worker_alive(project_id)` (`409` while draining). |
| **Offline Final Render** (full-res re-render + assembly) | `POST /api/projects/{id}/final-render` | Async via `JobRunner` (`ThreadJobRunner` by default, propagating `RequestContext`) | Persisted in `projects.final_render_json`; `App.tsx` polls every 3s and fires browser tab title + chime notification on completion. |
| **Audio Mix Studio jobs** (WeaveShift plan / preview / render) | `POST /api/mix/jobs/*` | Async local worker threads (`mix_service.py`) | Persisted in SQLite `mix_jobs` table; polled by `useMixJob.ts`. |

**Checkpoint Autopilot:** `StartAutopilotRequest.checkpoints` (`treatment`, `casting`, `hero_section`, `stills`, `screening_room`) makes Autopilot pause (`status: "paused_at_checkpoint"`, `active_checkpoint`) at each requested step; an empty list runs the legacy 1-click pipeline. Resuming drops the checkpoints already passed. The optional `auto_prepare_cast_after_plan` flag (on both `/autopilot` and `/autopilot/resume`) controls cast and set preview preparation after planning:

- `true` prepares them (in Mix Mode too, where chapter set previews are prepared); `false` skips preparation.
- Omitted, standard projects keep the earlier rules, and Mix Mode prepares sets only when `casting` is a remaining checkpoint.
- In Mix Mode with `treatment` requested and the flag not `true`, Autopilot pauses at `treatment` after planning, or when the plan has sets but none has a preview yet.
- In either mode, when preparation was skipped and no character reference or set preview is prepared, Autopilot pauses at `treatment` instead of showing an empty `casting` checkpoint, even if `treatment` was not requested. Resuming from there with `auto_prepare_cast_after_plan: false` continues to stills without pausing at `casting`.

While the hero-section, stills and videos steps run, `_update_autopilot_progress_from_event()` updates the job's `completed_shots` and `current_shot_id` from `RunEvent`s as each still or clip passes. `total_shots` and `completed_shots` are reset at the start of each step. A shot counts as complete when its still or clip passed QC, was approved in `still_approvals` / `video_approvals`, or was accepted by the reviewer; a `rejected` approval never counts. A progress save is skipped once the stored job is paused or replaced by a newer run (`_autopilot_row_superseded()`), so a pause from another process is never overwritten with `running`.

**Crash / Restart Recovery:** On startup (`db.init_db()`), `_fail_interrupted_renders()` and `_fail_interrupted_mix_jobs()` mark any `queued`/`running`/`analyzing`/`scoring`/`rendering` jobs left over from a previous server process as `failed` with a clear restart message so the UI never hangs indefinitely.

---

## 6. Execution Backends Under the Hood (Cloudless vs. Cloud)

How SongFilm wires `mvdirector` to the active backend depending on `demo_mode`, environment variables, and Studio Settings:

1. **Provider Resolution (`_comfy_provider()` in `service.py`)**:
   - First asks `extensions.comfy_provider_resolver.resolve(...)`.
   - In **Demo Mode** (`demo_mode=True`), `DefaultComfyProviderResolver` returns `DemoComfyProvider` (from [`demo.py`](../backend/src/songfilm_api/demo.py)), which synthesizes geometric storyboard PNGs (with micro-checker + film grain so Laplacian sharpness exceeds `ImageQC`'s `150.0` threshold) and FFmpeg `testsrc2` MP4s.
   - In **Live Mode** (`demo_mode=False`), if `SONGFILM_LOCAL_GGUF=true`, SongFilm selects `LocalGgufComfyProvider` ([`adapters/media_local_gguf.py`](../backend/src/songfilm_api/adapters/media_local_gguf.py)), which rewrites `UNETLoader`/`CLIPLoader` nodes matching the configured model names to `UnetLoaderGGUF`/`CLIPLoaderGGUF` at queue time, caps edge resolution to `SONGFILM_LOCAL_GGUF_MAX_EDGE`, tightens `VAEDecodeTiled`, and calls `/free` on model-loader signature transitions (skipping redundant `/free` calls when weights are already loaded).
   - Otherwise, `mvdirector`'s `StaticComfyProvider` connects over HTTP(S) to the project's `comfy.base_url` (local, LAN, or cloud GPU).
   - Every provider is wrapped in `_ProgressTrackingComfyProvider`, which forwards render-engine step progress to `GET /api/projects/{id}/progress` and—when local LLM and render servers share VRAM—delegates local LLM eviction to the registered adapter's `prepare_for_media_run()` on VRAM ownership transitions (with `evict_on_exit=False` by default, freeing render-server VRAM lazily when switching back to the local LLM).
2. **Studio Settings & Credential Injection ([`studio_settings.py`](../backend/src/songfilm_api/studio_settings.py) & `core/registry.py`)**:
   - `studio_settings.json` stores `media_engine_id`, generic `provider_configs` and write-only `provider_secrets` keyed by registered `provider_id` (plus role defaults `llm_*`, `qc_llm_*`, `audio_listen`, `audio_llm_*`; legacy flat keys are migrated/aliased). HTTP responses expose `has_secrets` and `env_secrets` maps, never plaintext secrets.
   - `sync_process_env()` overlays configured adapter secrets into `os.environ` at startup and on every `PATCH /api/settings` (restoring original shell env vars if cleared), while `_apply_studio_runtime_credentials()` temporarily attaches auth headers and optional partner keys onto `project.config.comfy` in memory inside a `try...finally` block without ever persisting secrets into `project.yaml` (`_HeaderInjectingTransport` is used separately for direct render-server probes and wiring checks).
3. **Shared Workflow Seeding (`_seed_studio_workflows()`)**:
   - Copies `*.api.json` and `*.bindings.json` from `<SONGFILM_DATA_DIR>/workflows/` into each project's `workflows/` folder when missing or when only `mvdirector`'s untouched placeholder template exists.
4. **Demo Mode Safeguards in `service.py`**:
   - `_ensure_reference_if_needed()` auto-generates and locks a reference sheet per performer when `skip_preflight=True` and the still workflow binds `reference_image`.
   - `_demo_qc_context(demo_mode=True)` uses a thread-local `ContextVar` (`_DEMO_QC_ACTIVE`) so only Demo Mode requests skip MediaPipe face/mouth analyzers while concurrent Live Mode requests keep full QC active.
   - `inputs/word_timestamps.json` is initialized to `[]` in Demo Mode (avoiding local Whisper transcription downloads) and cleared when switching to Live Mode.

---

## 7. Additional Backend Subsystems

- **Multimodal AI Co-Director ([`assistant.py`](../backend/src/songfilm_api/assistant.py))**:
  - Resolves target shot from explicit dropdown, regex (`s002`, `shot 2`), or default.
  - Scope is decided by the LLM itself (since v2.16.0; no keyword gate): the `STRICT GUARDRAIL` system-prompt tail and the structured `_LLMCoDirectorReply.on_topic` flag. An off-topic reply never carries a `SuggestedShotFix` and is never auto-applied; a blank refusal is replaced with a standard one. A live-LLM error falls back to the local heuristic reply, which is never auto-applied. With no LLM configured (demo / LLM disabled), the local heuristic answers every message.
  - In Live Mode, builds multimodal content blocks (`VisionJudge.specification`, still & video QC reports, `image_block(still)`, and sampled video frames via `media.extract_frames`), calls `llm.complete_json(..., schema=_LLMCoDirectorReply)`, validates any `SuggestedShotFix`, and persists messages to SQLite.
  - One-click **Apply & Redo** (`POST /api/projects/{id}/assistant/apply-fix`) atomically edits `manifest.json` via `project.edit_manifest()` (also supporting `repair_instruction` -> `service.repair_project_still(...)` and `suggested_bible_rule`) and optionally triggers `review_project_still` / `review_project_video` with `regenerate_now=True`.
- **Reference sheets & turnarounds ([`service.py`](../backend/src/songfilm_api/service.py))**:
  - Generated reference sheets pass a Vision QC audit (`audit_reference_sheet`) with one automatic retry on drift; the better attempt is kept and its verdict is stored in a `.qc.json` sidecar and shown as `turnaround_qc`. The Studio prompt preview uses mvdirector's 4-tier reference order (bodies, set plate, props, faces).
  - `POST /api/projects/{id}/references/synthesize-turnaround` builds a 4-angle character turnaround from uploaded photos, before or after planning. Pre-plan results are staged under `assets/reference/preplan/`, survive plan regeneration and are applied to the manifest when the plan is created.
  - **Opt-in neutral-gray cutouts ([`cutouts.py`](../backend/src/songfilm_api/cutouts.py))**: with `clean_background: true` and a registered `background_removal_resolver`, uploads also save a neutral-gray cutout beside the original (`<asset_dir>/cutouts/<stem>_cutout.png`, via mvdirector's `save_derived_cutout`). mvdirector conditions generation on it only while it matches the source's current bytes. Originals and `.panel_sources.json` provenance are never overwritten, and re-uploading without the flag removes the old cutout.
  - `POST /api/projects/{id}/plates/{set_name}/turnaround` (`GeneratePlateTurnaroundRequest.preserve_uploaded_angles`, default `true`) forwards to mvdirector's `generate_plate_turnaround`, seeding from `scene.panel()` when the set has no main plate. The flag is only passed when the installed mvdirector accepts it, so older releases still work.
  - `POST /api/projects/{id}/references/replace-panel` swaps one angle panel (`front`, `three_quarter`, `profile`, `face`, `back`) for a real photo and keeps the other angles; while a plan is running the swap is staged and applied when it finishes.
  - **Turnaround layout (SF-146):** `POST /references/lock` (`LockReferenceRequest.layout`: `row`, `grid`, `columns`, `headless_3panel`, `auto`) and `POST /references/upload` (optional `layout` form field) forward the layout to mvdirector's `lock_reference`. When no layout is passed, a `<sheet>.layout.json` sidecar (written by synthesis, seeding and locking, copied across panel replacement and audit retries, and pushed to remote storage) supplies it, so a `1536x1536` 2x2 `grid` sheet locks on a default `reference.layout: row` project. Unannotated square portraits and invalid aspect ratios are still rejected.
  - **Realism and Auto (SF-136, SF-211):** realism is decided by mvdirector's typed-first `is_realistic_visual_style()`, backed by a cached LLM verdict in `refs/style_realism.json` (with a concise `style_directive` holding only visual medium and look cues). Pre-plan synthesis builds `VisualBible.style` from that directive, then `music_style`, and falls back to `director_guidance` / a non-starter `inputs/style.md` only when both are empty. The first explicit post-plan `is_realistic_style` override snapshots the planner's value; `PATCH /inputs` with `is_realistic_style: null` (Auto) restores it and clears the cache. `GET` project detail never calls the LLM; it only pulls a missing `refs/style_realism.json`. `ProjectDetail.turnaround_auto_preserve_uploaded_angles` reports what Auto will do, and `ProjectDetail.reference_turnaround_warnings` carries plain-English turnaround warnings persisted in `.panel_sources.json`.
  - **Upload style-domain check (SF-135):** on realistic, base-wardrobe intakes, `_check_upload_portrait_style_domain()` classifies each uploaded portrait's rendering medium through mvdirector's `check_upload_style_domain_mismatch` (`classify_source_portrait_medium`: photo vs. stylized/CG/illustrated, no face matching). It runs outside project and manifest locks and fails open when vision is unavailable. Under Auto, a mismatched or mixed upload restyles all four angles with a warning; an explicit `preserve_uploaded_angles: true` keeps them and warns.
  - **Post-paste QC provenance (SF-135):** when verbatim panels replace part of an audited sheet, `_record_post_paste_qc_provenance()` runs mvdirector's single-pass, non-retrying `audit_post_composition_reference_sheet` if `qc.vision_identity` is enabled (it compares faces across panels, so it needs identity consent), or marks the sidecar `post_composition_audit: "unverified"`. `TurnaroundQCOut` exposes `panels_replaced_post_audit`, `replaced_panels`, `post_composition_audit` and `post_composition_passed`; a replaced sheet never reads as `passed` unless `post_composition_passed` is `true`, and the Studio badge shows **QC Unverified · Panels Replaced**. Canonical `<sheet>.png.qc.json` and legacy `<sheet>.qc.json` copies are removed locally and remotely.
  - **Unlocked candidates (SF-137):** `lock=False` uploads (`upload_multi_reference_photos`) and `mode=generate` synthesis (`synthesize_character_turnaround`) finalize each candidate with `_finalize_unlocked_turnaround_candidates()`, the same way as the locked path: the candidate's layout and `panel_names` come from its `<cand>.layout.json` (or the layout defaults, so a 2x2 `grid` with `back` keeps its slots); with preserve on, uploaded angles are pasted verbatim, the sheet is recomposed in slot order, full-resolution originals are kept under `<cand_stem>.originals/`, and the single-pass post-paste QC above runs (gated on `qc.vision_identity`); and `<cand>.panel_sources.json` (with warnings), `<cand>.layout.json` and the QC sidecar are written and pushed to storage. With preserve off, the AI pixels are kept and every panel is recorded as `ai_generated`. `ProjectDetail.reference_panel_sources` includes these candidates. On `POST /references/lock`, the candidate's panel sources are aligned to the locked panels, and `promote_candidate_original_panels()` copies the saved originals (regular, contained, size-checked PNGs only) onto the locked panel files; a panel that cannot be restored is marked `ai_generated` with a warning. `invalidate_candidate_original_panel()` drops one saved original, locally and remotely, and marks that panel `ai_generated`.
  - Locking a 2x2 turnaround sheet (seeded or pre-plan synthesized) rebinds the four crops to `front` / `profile` / `back` / `face` by content through mvdirector's `assign_grid_panels_by_content`, so back-of-head and multi-figure crops never land in face identity slots (positional split on mvdirector < 2.6.0).
  - Assembling a cut writes `<cut>.selection.json` with a fingerprint of each shot's selected clip, timing and transition; `ProjectDetail.assembled_video_stale` / `assembled_stale_shot_ids` (computed at read time, not stored in SQLite) flag a cut whose takes changed afterwards, and `assembled_video_version` keys the player URL to the cut itself.
  - Shot-only prompt edits and text-only bible edits save the manifest without re-uploading project media (`_edit_manifest_metadata`).
- **Shot merge / delete & timeline controls ([`shot_merge.py`](../backend/src/songfilm_api/shot_merge.py), [`service.py`](../backend/src/songfilm_api/service.py))**:
  - `POST /api/projects/{id}/shots/{shot_id}/merge` (`MergeOrDeleteShotRequest.merge_into`: `prev` or `next`; omitted means `prev`, or `next` for the first shot) deletes a shot and folds its span into the neighbor through mvdirector's `shot_edit.merge_or_delete_shot_in_manifest`, the inverse of Shot Split. The timeline stays contiguous, the neighbor keeps its still and its still approval, only its video is invalidated (approval back to `pending`), `video_prompts_approved` resets to `False`, and the deleted shot's approvals, assembled cut and any final render are cleared (stage steps back from `assembled` to `videos_review`). Returns `409` while `_claim_render_targets`, an offline final render, its cancellation cleanup, or Autopilot is active, and `400`/`404` for invalid/unknown shots, a single-shot project, or a merged span over the duration cap.
  - Additional studio API endpoints cover section markers (`PATCH /section-markers`), workflow profiles & routing (`GET /profiles`, `PUT /routing`), QC reports & calibration (`GET /qc-report`, `POST /qc/calibrate`), `suppress_polyphonic_lipsync` toggling in `PATCH /settings`, and automatic `camera_move` resync/clearing when motion prompts are edited.
- **Lip-sync QA inspection ([`lipsync_inspection.py`](../backend/src/songfilm_api/lipsync_inspection.py))**: `ProjectDetail.shot_lipsync_inspection` iterates over all manifest shots and includes every shot with lipsync QC metrics or overlapping aligned words, reporting the mouth box, M/B/P/W phoneme anchors (10 MiB / 10,000-word caps, path-contained), the recommended tail-cutaway time, vocal-core correlation and tail mouth drift. Setting `tail_cutaway_at_seconds` (and optionally `tail_cutaway_source_shot_id`) through `PUT /api/projects/{id}/prompts` makes assembly cut to B-roll cover at that point.
- **Non-Destructive Audio Polish ([`audio_polish.py`](../backend/src/songfilm_api/audio_polish.py))**:
  - Runs two-pass FFmpeg EBU R128 mastering (`streaming` -14 LUFS, `punchy` -11 LUFS, `warm` -14 LUFS) into `inputs/mix.wav` while backing up the untouched original to `inputs/.mix_original.wav` (served via `GET /api/projects/{id}/inputs/polish/original` for loudness-matched A/B listening and one-click revert).
- **Band / Group Photo Splitter ([`band_photo.py`](../backend/src/songfilm_api/band_photo.py))**:
  - Uses `MediaPipeFaceAnalyzer` to detect faces in a group photo, computes neighbor-aware head-and-shoulders crops, and locks each tagged member via `mvd_api.lock_reference(..., character=<id>, single=True)`.
- **YouTube Shorts / Reels Engine ([`shorts.py`](../backend/src/songfilm_api/shorts.py))**:
  - Classifies projects into `single_song` (3–5 clips, 15–35s), `short_medium_mix` (5–8 clips, 25–45s), or `full_mix` (8–12 clips, 30–45s), enforces the 1.5s scrub test, musical phrase-grid alignment (4/8/16 bars), <=59s Content-ID cap, and staggered rollout scheduling, then renders 9:16 (`crop` or `blur_pad`) or 16:9 MP4s to `output/shorts/` with FFmpeg.
  - **Single-pass render hook (SF-185):** `generate_project_shorts()` / `render_shorts()` take optional keyword-only `clip_render_hook` (`ShortClipRenderHook` returning a `ShortClipRenderPlan`: `video_filter`, `filter_complex`, medley `segment_video_filters` + `post_concat_video_filter`, RGBA `overlay_image_path`, `post_render`) and `batch_metadata_hook` (`ShortsBatchMetadataHook`). The plan is applied inside the one FFmpeg render pass; filters, overlay paths (regular, non-symlink files) and `[0.0, 1.0]` ratios are validated first, and new artifacts are removed if `post_render` fails. Both default to `None`.
  - **Framing metadata (SF-185):** `ShortClipOut` (`crop_center_x`, `crop_center_y`, `face_detected`, `safe_zone_ok`, `safe_zone_warnings` as `SafeZoneWarningOut`) and `ShortsStateOut` (`crop_center_x`, `crop_x_ratio`, `face_detected`, `safe_zone_ok`, `safe_zone_warnings`, `safe_zone_targets`) are persisted in `shorts.json`, returned by `GET /api/projects/{id}/shorts`, and refreshed when a clip is deleted. Legacy or malformed optional fields are ignored.
  - **Deletion cleanup (SF-186):** `delete_short_clip` and `clear_all_shorts` delete `{id}.mp4`, `{id}.jpg` and the `.{id}.pre_title_card.mp4` backup (bulk clear also removes orphaned backups) locally and in remote storage (`delete_objects`, falling back to `delete_object` / `delete_file`), refusing symlinked artifacts or a symlinked `output/shorts/`.
- **Audio Mix Studio & Mix-to-Video Bridge ([`mix_service.py`](../backend/src/songfilm_api/mix_service.py), [`mix_profiles.py`](../backend/src/songfilm_api/mix_profiles.py), [`routers/mix.py`](../backend/src/songfilm_api/routers/mix.py))**:
  - Wraps `weaveshift` for multi-track upload, format parity validation, 8 built-in or custom TOML scoring profiles, async plan/preview/execute jobs, CSV video cue sheets, and `POST /api/mix/jobs/{execute_job_id}/send-to-video`, which creates a Long-Form Mix (`mode: "mix"`) SongFilm project pre-loaded with the rendered mix and tracklist. The request's optional `mix_config` (including `visual_pacing` and `loop_blend`) is validated and applied before any audio is copied, so a rejected setting leaves the project untouched. A `mix.*` field the installed mvdirector does not support returns HTTP 400 instead of being dropped.

---

## 8. Frontend Architecture & Component Data Flow

The frontend uses plain React state flowing top-down from [`App.tsx`](../frontend/src/App.tsx) (wrapped in [`StudioProvider`](../frontend/src/studio.tsx) for enterprise slots/feature flags) with no Redux or external state store:

```mermaid
flowchart TD
    Main["main.tsx / index.ts"] --> App["App.tsx\nOwns: workspace, projects, activeProject, activeStep,\nshowAutopilotView, settingsOpen, coDirectorOpen, focusedShotId\nPolls: final_render (3s) & autopilot (1.5s)"]

    App --> Header["Header.tsx\nVideo/Mix Switcher, Dynamic Stepper,\nNew video, Ask the AI, Settings"]
    App --> Settings["SettingsModal.tsx\nTabs: General | Advanced (+ DynamicProviderForm)"]
    App --> CoDir["CoDirectorPanel.tsx\nLive Shot Monitor, Chat & Fix Cards"]

    App -- "workspace = mix" --> MixStudio["mix/AudioMixStudio.tsx\nMixStepUpload → MixStepProfile →\nMixStepGenerate → MixStepResult (+ History)"]

    App -- "workspace = video" --> StepRouter{"activeStep / showAutopilotView"}
    StepRouter -- "inputs / no project" --> DropStart["DropStartView.tsx\nProject Picker, Audio/Stem Drop, BandLineupBuilder,\nAudioPolishPanel, MoodboardList, Exclusions, PlanningProgress"]
    StepRouter -- "autopilot" --> AutoMon["AutopilotMonitor.tsx\nLive Phase Progress, Pause & Take Control"]
    StepRouter -- "prompts" --> Blueprint["BlueprintView.tsx\nMusical Feel, Visual Bible, Cast/Sets, ShotCastPicker,\nExclusionsInput, MentionTextarea, PlanningProgress, slots.stageSummary"]
    StepRouter -- "cast" --> CastWorld["CastAndWorldView.tsx\nCharacter Turnarounds, BandPhotoModal, TurnaroundQcBadge,\nLiveGenerationBar, Set Plates & Edits, Hero Props"]
    StepRouter -- "stills / videos" --> ReviewDesk["CinemaReviewDesk.tsx (phase: stills | videos)\nLiveGenerationBar, CoverageLintCard, Embedded CoDirectorPanel,\nLip-Sync QA Bar, Opening-First Queue, QCBadges, OtherTakes, SFX Attach"]
    StepRouter -- "assemble" --> Assemble["StageAssemble.tsx\nRough Cut, Master Cinema Player, Timeline,\nOffline Final Render, ShortsGeneratorPanel, Cleanup"]

    DropStart & Blueprint & CastWorld & ReviewDesk & Assemble & CoDir --> ApiClient["api.ts\nTyped REST Client & projectFileUrl()"]
```

### Key Frontend Patterns
- **Media Streaming (`projectFileUrl`)**: `<img src>`, `<video src>`, and `<audio src>` stream directly from `GET /api/projects/{id}/files/{path}` (supporting HTTP `Range` requests for video/audio seeking) with optional `?v=` cache-busting when a shot is redone. Large grids use `preload="none"` with the shot's still as `poster` to avoid firing dozens of simultaneous range requests.
- **Preserving Unsaved Edits ([`lib/mergeDraft.ts`](../frontend/src/lib/mergeDraft.ts))**: Because every mutation and Co-Director reply returns a fresh `ProjectDetail`, prompt editors track the server value each field was seeded from and only overwrite untouched fields (`mergeField` / `mergeById`). Views are keyed by `activeProject.id` in `App.tsx` so drafts never leak across projects.
- **Pure Unit-Tested Helpers (`frontend/src/lib/*.ts`)**: Business rules for Markdown parsing (XSS-safe AST, no `innerHTML`), draft merging, opening-first review queue ordering, take selection, Lip-Sync QA helpers, turnaround QC, `@` story mentions, continuity assets, exclusions, and WeaveShift helpers live in pure TypeScript modules tested via Node's built-in test runner (`npm test`).

---

## 9. Security Architecture & Threat Mitigations

| Threat Vector | How SongFilm Mitigates It | Code Location |
| --- | --- | --- |
| **Path Traversal (`../`) & Symlink Escapes** | 1. All IDs (`project_id`, `shot_id`, `state`, `character`, `tenant_id`) match `SAFE_ID` (`^[A-Za-z0-9][A-Za-z0-9_-]*\Z`, forbidding trailing newlines).<br/>2. File paths resolve via `Project.path()` and must stay under `inputs/`, `assets/`, or `output/` (blocking `project.yaml`, `.run.lock`, hidden dotfiles, and symlinks leaving allowed roots).<br/>3. `_open_local_file_response()` opens sensitive backups with `O_NOFOLLOW` and streams directly from the file descriptor. | [`service.py`](../backend/src/songfilm_api/service.py), [`extensions.py`](../backend/src/songfilm_api/extensions.py) |
| **SSRF via `comfy_url` / `llm_base_url`** | Shared normalizing, DNS-aware validation restricts schemes to `http`/`https`, rejects embedded credentials and invalid ports (`400`), blocks cloud metadata endpoints in all encodings (FQDN, IPv4-mapped IPv6, decimal/hex, link-local), and blocks loopback/private IPs for `comfy_url` unless explicitly allowlisted in `SONGFILM_ALLOWED_COMFY_HOSTS` / Studio Settings. | [`service.py`](../backend/src/songfilm_api/service.py), [`studio_settings.py`](../backend/src/songfilm_api/studio_settings.py) |
| **Secret Exposure** | Studio API keys and render-server credentials are stored in `studio_settings.json` with `0o600` permissions (atomic write), never written to `project.yaml`, and never returned over HTTP (`has_secrets` / `env_secrets` presence maps keyed by `provider_id`). Engine error strings pass through `redact_data_paths()` so absolute server paths are never leaked. | [`studio_settings.py`](../backend/src/songfilm_api/studio_settings.py), [`config.py`](../backend/src/songfilm_api/config.py) |
| **Unauthenticated Access (OSS Local Default)** | No auth by design for local single-user use; bind to loopback or front with a VPN/authenticating proxy. All routers (`/api/projects/*`, `/api/settings/*`, `/api/mix/*`, `/api/environment`) bind the `AuthProvider` dependency so enterprise deployments can enforce auth uniformly. | [`SECURITY.md`](../SECURITY.md), [`extensions.py`](../backend/src/songfilm_api/extensions.py) |
| **Upload DoS & Unbounded Payloads** | `RequestBodyLimitMiddleware` ([`body_limit.py`](../backend/src/songfilm_api/body_limit.py)) enforces streaming byte limits (multipart: `SONGFILM_MAX_REQUEST_MB`; JSON: 32 MiB) before Starlette spools to disk. `_save_upload_stream()` streams in 64 KB chunks with per-file `SONGFILM_MAX_UPLOAD_MB` caps; images are capped at 50 MiB in memory. Text fields have strict `max_length` caps. | [`body_limit.py`](../backend/src/songfilm_api/body_limit.py), [`service.py`](../backend/src/songfilm_api/service.py), [`schemas.py`](../backend/src/songfilm_api/schemas.py) |
| **Lost Updates & Background Races** | Short-lived `@serialized` / `lock_provider` locks plus per-shot target fencing (`_claim_render_targets`) prevent interleaved writes while allowing concurrent non-overlapping edits; audio replacements use temp-file + atomic `os.replace`; Autopilot restart/delete checks `_autopilot_worker_alive()` (`409` while stopping). | [`service.py`](../backend/src/songfilm_api/service.py) |
| **Command Injection** | All `ffmpeg` / `ffprobe` calls pass explicit `list[str]` argv with `shell=False` and validated extensions; generation routes enforce `Depends(require_compatible_ffmpeg)` (`424 Failed Dependency` when `showfreqs:rate` or `xfade:expr` is missing). | [`service.py`](../backend/src/songfilm_api/service.py), [`ffmpeg_check.py`](../backend/src/songfilm_api/ffmpeg_check.py), [`audio_polish.py`](../backend/src/songfilm_api/audio_polish.py), [`shorts.py`](../backend/src/songfilm_api/shorts.py), [`demo.py`](../backend/src/songfilm_api/demo.py) |
| **Mass Assignment** | Request models inherit from `StrictSchema` (`ConfigDict(extra="forbid")`), rejecting unknown fields with `422` (`UpdateStudioSettingsRequest` uses `extra="allow"` + `_reject_unknown_extra_fields` to accept adapter-declared legacy keys dynamically while still rejecting unknown fields with `422`; `RequestValidationError` sanitizes non-finite floats). | [`schemas.py`](../backend/src/songfilm_api/schemas.py), [`mix_schemas.py`](../backend/src/songfilm_api/mix_schemas.py), [`main.py`](../backend/src/songfilm_api/main.py) |

---

## 10. Developer Recipe: Adding a New Feature End-to-End

1. **Define Schemas ([`schemas.py`](../backend/src/songfilm_api/schemas.py))**: Subclass `StrictSchema` (`extra="forbid"`) for request bodies and add any new fields to `ProjectDetail`.
2. **Implement Orchestration ([`service.py`](../backend/src/songfilm_api/service.py) or a focused domain module)**: Use `@serialized` (or `_claim_render_targets` + short-lived manifest merges for long-running stages), validate path/shot IDs with `_require_safe_id()`, call `mvdirector.api.*`, and return `build_project_detail(project_id)`.
3. **Expose Route ([`routers/projects.py`](../backend/src/songfilm_api/routers/projects.py))**: Register the FastAPI endpoint with `response_model=ProjectDetail`.
4. **Add Backend Tests (`backend/tests/`)**: Cover happy path and boundary/error cases (`400`, `404`, `422`), then run `.venv/bin/pytest -n auto`, `.venv/bin/ruff check . ../scripts`, `.venv/bin/ruff format --check . ../scripts`, `.venv/bin/mypy && .venv/bin/mypy ../scripts`, `python3 scripts/check_oss_model_agnostic.py`, and `python3 scripts/check_prompt_writers.py`.
5. **Mirror Types & API Client ([`types.ts`](../frontend/src/types.ts) & [`api.ts`](../frontend/src/api.ts))**: Update `ProjectDetail` and add the typed `api.*` method.
6. **Wire into the UI View (`frontend/src/components/*.tsx`)**: Call `api.*`, pass the returned `ProjectDetail` to `onUpdated(updated)`, add unit tests in `frontend/tests/` for any pure logic in `frontend/src/lib/`, and run `npm run typecheck && npm test && npm run build`.
