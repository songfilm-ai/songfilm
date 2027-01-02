# SongFilm Backend (`songfilm-api`)

FastAPI + SQLite backend service that wraps [`mvdirector.api`](https://github.com/songfilm-ai/mvdirector) and [`weaveshift`](https://github.com/songfilm-ai/weaveshift) for SongFilm Studio.

For a full engineer-to-engineer walkthrough of the architecture, data model, sync/async execution, and `mvdirector` integration details, see **[`docs/architecture-and-design.md`](../docs/architecture-and-design.md)**. For cloudless and cloud local runbooks, see **[`docs/getting-started.md`](../docs/getting-started.md)**.

---

## Request Pipeline & Module Layering

```mermaid
flowchart LR
    Req["HTTP Request\n(/api/*)"] --> Middleware["main.py + body_limit.py\nCORS, Streaming Body Limits,\nError Handlers (400/402/409/422/424/503)"]
    Middleware --> Routers["routers/\nprojects.py · settings.py · mix.py\n(AuthProvider + StrictSchema)"]
    Routers --> Service["service.py\nStage Gates, Live Progress,\nAutopilot, Final Render"]
    Routers --> Domain["Domain Modules\nassistant · audio_polish · band_photo\nshorts · studio_settings · mix_service"]
    Service & Domain --> DB[("db.py + studio_settings.py\nSQLite WAL + studio_settings.json")]
    Service & Domain --> Engines["mvdirector.api & weaveshift\n(data/projects/ · data/mixes/)"]
    Service -. "demo_mode / local_gguf" .-> Providers["demo.py / adapters/media_local_gguf.py /\nRemote ComfyUI"]
```

---

## Module Map

```text
backend/
├── pyproject.toml
├── .env.example                 # Configuration template (see docs/configuration.md)
├── src/songfilm_api/
│   ├── main.py                  # FastAPI app factory (create_app), CORS, body limits, MVDError/ProjectLocked/ComfyResourceError/LLMQuotaError/422/424 handlers, /api/health, /api/environment
│   ├── config.py                # Environment-driven settings (SONGFILM_* variables) and path redaction
│   ├── body_limit.py            # Streaming RequestBodyLimitMiddleware (multipart & JSON caps)
│   ├── db.py                    # SQLite WAL schema, migrations & restart recovery (projects, chat_messages, mix_files, mix_jobs)
│   ├── extensions.py            # 13 pluggable OSS/Enterprise protocols (AuthProvider, MetadataStore, WorkspaceProvider, LockProvider, ComfyProviderResolver, LLMProviderResolver, ProjectScoper, JobRunner, EventPublisher, PipelineStageHook, ProfileFilterResolver, BackgroundRemovalResolver, ExecutionHook) + 3 hook/control fields
│   ├── core/                    # Capability-based BYOK provider interfaces (`providers.py`) and registry (`registry.py`)
│   ├── studio_settings.py       # Provider-keyed studio defaults & write-only secrets via core/registry.py (studio_settings.json, 0600, SSRF-hardened URL validation)
│   ├── schemas.py               # Strict Pydantic request/response schemas (extra="forbid"; UpdateStudioSettingsRequest uses extra="allow" + validator for adapter legacy keys)
│   ├── service.py               # Pipeline orchestration over mvdirector.api, per-shot _claim_render_targets fencing, optional async_mode stage jobs, @serialized locks, live progress, Autopilot & offline Final Render
│   ├── assistant.py             # Multimodal AI Co-Director (VisionJudge + image_block + LLM-native topic routing + prompt fixer)
│   ├── audio_intel.py           # Optional audio-native style/lyric refinement delegating to registered `audio_analysis` adapters
│   ├── audio_polish.py          # Non-destructive two-pass FFmpeg EBU R128 mastering + .mix_original.wav A/B backup
│   ├── band_photo.py            # MediaPipe group-photo face detection & neighbor-aware member cropping
│   ├── cutouts.py               # Opt-in neutral-gray cutout generation (`save_derived_cutout`) via BackgroundRemovalResolver
│   ├── lipsync_inspection.py    # Lip-sync QA inspection payloads (mouth box, M/B/P/W phoneme anchors, tail cutaway metrics)
│   ├── shot_merge.py            # Shot delete/merge timeline integration over `mvdirector.shot_edit`
│   ├── ffmpeg_check.py          # FFmpeg 7.0+ capability check (`showfreqs:rate`, `xfade:expr` -> 424 Failed Dependency)
│   ├── compat_legacy.py         # Backwards-compatibility shims for legacy mvdirector releases & project metadata
│   ├── shorts.py                # Intelligent YouTube Shorts / Reels clip planner & FFmpeg 9:16 / 16:9 renderer
│   ├── style_refs.py            # Style reference moodboard image validation, storage, and visual note synthesis
│   ├── adapters/                # Isolated BYOK provider & local GGUF adapters (registered in adapters/__init__.py)
│   ├── demo.py                  # DemoComfyProvider (ComfyEndpointProvider) for local execution without GPU/LLM
│   ├── mix_profiles.py          # Pydantic TOML validation & built-in loader for weaveshift scoring profiles
│   ├── mix_schemas.py           # Strict Pydantic request/response schemas for Audio Mix Studio
│   ├── mix_service.py           # Async local-thread orchestration over weaveshift (plan/preview/execute/cues/video bridge)
│   └── routers/
│       ├── projects.py          # /api/projects/* CRUD, pipeline stages, polish, shorts, autopilot, final render, Co-Director & media streaming
│       ├── settings.py          # /api/settings/* studio defaults, dynamic /providers metadata & provider actions, LLM connection tests & Ollama model pull
│       └── mix.py               # /api/mix/* profiles, tracks, 2-track/setlist mix jobs, cues & video bridge
└── tests/                       # 90+ pytest modules covering API, pipeline, security, extensions, and mvdirector integration
    ├── conftest.py              # Shared pytest client fixture
    ├── test_api.py              # End-to-end API, pipeline, Co-Director & security test suite
    ├── test_audio_intel.py      # Audio-native LLM target resolution & fallback tests
    ├── test_choose_take.py      # Multi-take selection tests
    ├── test_extensions.py       # Enterprise extension seam tests
    ├── test_license_headers.py  # Enforces MPL-2.0 LICENSE file and source notices
    ├── test_local_gguf.py       # Local GGUF graph-rewriting & opt-in provider tests
    ├── test_mix_api.py          # End-to-end Audio Mix Studio, cues, video bridge & security tests
    ├── test_shorts.py           # YouTube Shorts planning & FFmpeg rendering tests
    ├── test_studio_settings.py  # Studio settings persistence, SSRF & env sync tests
    └── test_mvdirector_*.py     # Engine feature integration suites (070, 080, 080b2, 080b4, 13_apis, latest, pilot_leverage)
```

---

## Configuration

All settings come from environment variables (`SONGFILM_DATA_DIR`, `SONGFILM_CORS_ORIGINS`, `SONGFILM_MAX_UPLOAD_MB`, `SONGFILM_MAX_REQUEST_MB`, `SONGFILM_MAX_STYLE_REF_IMAGES`, `SONGFILM_ALLOWED_COMFY_HOSTS`, `SONGFILM_STATIC_DIR`, `SONGFILM_LIVE_WORKFLOWS`, `SONGFILM_LOCAL_GGUF*`, `SONGFILM_WHISPER_MODEL`, `SONGFILM_STEM_*`, `SONGFILM_AUDIO_*`, `SONGFILM_ALLOW_DEMUCS`, `SONGFILM_MAX_MIX_TRACK_DURATION_SEC`, `SONGFILM_MAX_SETLIST_TOTAL_DURATION_SEC`, plus `COMFY_URL` and provider API keys for Live Mode) or from **Settings → General** in the UI (`<SONGFILM_DATA_DIR>/studio_settings.json`). None of them are required for Demo Mode.

- Template: [`.env.example`](.env.example).
- Full reference: [`docs/configuration.md`](../docs/configuration.md).

---

## Development & Verification

Requires Python 3.11+ and `ffmpeg` / `ffprobe` (**FFmpeg 7.0+** or a build supporting `showfreqs:rate` and `xfade:expr`; generation endpoints return `424 Failed Dependency` otherwise) on your `PATH`. Clone `mvdirector` (a stable `v2.x` tag, `>=2.20.0`) and `weaveshift` (the pinned `v1.2.0` release tag, `git clone --branch v1.2.0`) next to this repository first (`../../mvdirector` and `../../weaveshift` relative to this folder).

**macOS / Linux:**

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -e ../../mvdirector -e ../../weaveshift -e ".[dev]"

# Optional extras: Anthropic SDK (OpenAI & Gemini need no extra), local stems/alignment, and neural SyncNet QC
.venv/bin/pip install -e "../../mvdirector[anthropic,stems,align]" -e ".[syncnet]"

# Run the server (defaults to http://127.0.0.1:8000; pass --host/--port to change)
.venv/bin/uvicorn songfilm_api.main:app --reload

# Run tests, linter, formatter check, type checker, and OSS boundary guards
# (audio DSP + ComfyUI probes are stubbed; add --real-audio or SONGFILM_TEST_REAL_AUDIO=1 for the full DSP run)
.venv/bin/pytest -n auto
.venv/bin/ruff check . ../scripts
.venv/bin/ruff format --check . ../scripts
.venv/bin/mypy && .venv/bin/mypy ../scripts
python3 ../scripts/check_oss_model_agnostic.py
python3 ../scripts/check_prompt_writers.py
```

**Windows (PowerShell):**

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -e ..\..\mvdirector -e ..\..\weaveshift -e ".[dev]"

# Optional extras: Anthropic SDK (OpenAI & Gemini need no extra), local stems/alignment, and neural SyncNet QC
.\.venv\Scripts\pip install -e "..\..\mvdirector[anthropic,stems,align]" -e ".[syncnet]"

# Run the server (defaults to http://127.0.0.1:8000; pass --host/--port to change)
.\.venv\Scripts\uvicorn songfilm_api.main:app --reload

# Run tests, linter, formatter check, type checker, and OSS boundary guards
.\.venv\Scripts\pytest -n auto
.\.venv\Scripts\ruff check . ..\scripts
.\.venv\Scripts\ruff format --check . ..\scripts
.\.venv\Scripts\mypy; .\.venv\Scripts\mypy ..\scripts
python ..\scripts\check_oss_model_agnostic.py
python ..\scripts\check_prompt_writers.py
```
