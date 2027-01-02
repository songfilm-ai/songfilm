# Configuration Reference

SongFilm has no hardcoded hosts, ports, secrets, or filesystem paths. Everything that varies between machines or deployments is read from environment variables. Every variable is optional for local Demo Mode.

- **Backend** variables are read when the process starts. Set them in your shell (`export VAR=...` on macOS/Linux, `$env:VAR = "..."` in Windows PowerShell), or copy [`backend/.env.example`](../backend/.env.example) to `backend/.env` and load it before starting `uvicorn` (see `.env.example` for both bash and PowerShell snippets).
- **Frontend** variables are read by Vite from the shell or from `frontend/.env` / `frontend/.env.local`. Start from [`frontend/.env.example`](../frontend/.env.example).

---

## Backend (`backend/`)

| Variable | Default | Description |
| --- | --- | --- |
| `SONGFILM_DATA_DIR` | `backend/data/` | Directory holding the SQLite database (`songfilm.db`) and every project workspace (`projects/<project_id>/`). Use an absolute path outside the source tree in production. |
| `SONGFILM_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated browser origins that may call the API. Add your UI origin when the UI and API are hosted on different origins. |
| `SONGFILM_MAX_UPLOAD_MB` | `1024` | Maximum size of a single uploaded file (audio, stem pack `.zip`, or style reference image — images are also capped at 50 MiB in memory), in megabytes. Must be a positive integer. |
| `SONGFILM_MAX_REQUEST_MB` | *(derived)* | Maximum total size of one multipart upload request (several files at once), in megabytes, enforced while the body streams in so oversized or never-ending uploads are cut off before they fill the disk. Defaults to `max(4 × SONGFILM_MAX_UPLOAD_MB, min(64 × SONGFILM_MAX_UPLOAD_MB, 2048)) + 64`, enough for a full `/inputs` upload or a 64-file stem pack. JSON bodies are separately capped at 32 MiB. Must be a positive integer. |
| `SONGFILM_MAX_STYLE_REF_IMAGES` | `10` | Maximum number of optional style reference images allowed per project. Must be a positive integer. |
| `SONGFILM_STATIC_DIR` | *(unset)* | Path to a built `frontend/dist/`. When set, the API also serves the UI (and its client-side routes) so a single process or container hosts the whole app. The Docker image sets this to `/app/static`. |
| `SONGFILM_ALLOWED_COMFY_HOSTS` | `127.0.0.1,localhost` | Comma-separated hosts that a user may set as a project's `comfy_url` even though they resolve to loopback or private addresses. Prefix an entry with `.` to allow a domain suffix (e.g. `.gpu.internal`). Public hosts are always allowed; cloud metadata hosts are always blocked. |
| `SONGFILM_WHISPER_MODEL` | *(empty; defers to Studio Settings / `large-v3-turbo`)* | `faster-whisper` model size used by Live Mode `mvd prepare` (`POST /api/projects/{id}/prepare`). |
| `SONGFILM_STEM_MODEL` | *(empty; defers to `htdemucs`)* | Demucs stem-separation model used by Live Mode `mvd prepare`. |
| `SONGFILM_STEM_DEVICE` | `auto` | Compute device for Demucs stem separation (`auto`, `cpu`, `cuda`, or `mps`). |
| `SONGFILM_AUDIO_INTEL_MODE` | `local` | Controls optional audio-native LLM refinement during `mvd prepare` (`local` or `off`). Inactive unless `SONGFILM_AUDIO_LLM_BASE_URL` and `SONGFILM_AUDIO_LLM_MODEL` are also set. |
| `SONGFILM_AUDIO_LLM_BASE_URL` | *(unset)* | Optional OpenAI-compatible `http://` or `https://` base URL (e.g. `http://127.0.0.1:8080/v1`) accepting `input_audio` blocks for audio-grounded style/lyric refinement. Falls back silently if unsupported. |
| `SONGFILM_AUDIO_LLM_MODEL` | *(unset)* | Model name sent to `SONGFILM_AUDIO_LLM_BASE_URL` (required when `SONGFILM_AUDIO_LLM_BASE_URL` is set). |
| `SONGFILM_AUDIO_LLM_API_KEY` | *(unset)* | Optional bearer token for `SONGFILM_AUDIO_LLM_BASE_URL`. Use `https://` for non-loopback endpoints. |
| `SONGFILM_LIVE_WORKFLOWS` | *(unset)* | JSON object mapping Live-mode roles (`t2i`, `still`, `lipsync`, `i2v`, plus any optional roles) to `*.bindings.json` files in the shared workflows folder. When unset, `<SONGFILM_DATA_DIR>/workflows/live_workflows.json` is used if present; otherwise a deprecated built-in map applies (with a warning). |
| `SONGFILM_LOCAL_GGUF` | `false` | Opt-in (`true`/`1`) local low-memory adapter (`LocalGgufComfyProvider`) that swaps matching ComfyUI loaders for ComfyUI-GGUF loaders, caps resolution, tightens `VAEDecodeTiled`, and calls `/free` on model-loader transitions. Requires `SONGFILM_LOCAL_GGUF_UNET` and `SONGFILM_LOCAL_GGUF_UNET_MATCH`. Keep `false` when targeting remote/cloud GPUs. |
| `SONGFILM_LOCAL_GGUF_UNET` | *(unset)* | GGUF UNet filename loaded by `UnetLoaderGGUF` in place of matching `UNETLoader` nodes. |
| `SONGFILM_LOCAL_GGUF_UNET_MATCH` | *(unset)* | Case-insensitive text in a `UNETLoader`'s `unet_name` that selects it for replacement; graphs without a match pass through untouched. |
| `SONGFILM_LOCAL_GGUF_CLIP` | *(unset)* | Optional GGUF text-encoder filename for `CLIPLoaderGGUF` (keeps the original encoder `type`). Requires `SONGFILM_LOCAL_GGUF_CLIP_MATCH`. |
| `SONGFILM_LOCAL_GGUF_CLIP_MATCH` | *(unset)* | Case-insensitive text in a `CLIPLoader`'s `clip_name` that selects it for replacement. |
| `SONGFILM_LOCAL_GGUF_MAX_EDGE` | `768` | Maximum longer-edge pixel dimension for resize nodes in rewritten graphs. Must be a positive integer. |
| `SONGFILM_ALLOW_DEMUCS` | `false` | Opt-in flag enabling neural vocal separation (`vocal_method="demucs"` / `"auto"`) in the WeaveShift Audio Mix Studio. Requires `demucs` and `torch` installed in the backend environment. |
| `SONGFILM_MAX_MIX_TRACK_DURATION_SEC` | `7200` | Maximum duration (in seconds) allowed for a single uploaded Audio Mix Studio track (default 2 hours). |
| `SONGFILM_MAX_SETLIST_TOTAL_DURATION_SEC` | `14400` | Maximum combined duration (in seconds) across all tracks in a single Audio Mix Studio setlist plan (default 4 hours). |

A malformed integer, device, mode, or URL value (for example `SONGFILM_MAX_UPLOAD_MB=abc` or `SONGFILM_AUDIO_LLM_BASE_URL=file:///etc/passwd`) stops the server at startup with an error that names the variable.

### Variables consumed by `mvdirector` (Live Mode only)

Projects in **Live Mode** call a real ComfyUI server and a language model through [`mvdirector`](https://github.com/songfilm-ai/mvdirector). Demo Mode needs none of these.

| Variable | Default | Description |
| --- | --- | --- |
| `COMFY_URL` | `http://127.0.0.1:8188` | ComfyUI server used by projects that have not set an explicit `comfy_url`. |
| `COMFY_ORG_API_KEY` | *(none)* | Optional Comfy.org cloud/partner API node key managed by the ComfyUI media adapter and overlaid via `studio_settings.sync_process_env()`. |
| `ANTHROPIC_API_KEY` | *(none)* | Key for the `anthropic` LLM provider (`pip install "mvdirector[anthropic]"`). By default `mvdirector` uses local `ollama` (`gemma3:12b`). |
| `OPENAI_API_KEY` / `GEMINI_API_KEY` / `GOOGLE_API_KEY` | *(none)* | Keys for the `openai` and `gemini` providers. Switch planner or dedicated Vision QC providers per studio (`PATCH /api/settings`) or per project (`PATCH /api/projects/{id}/mode`, `PATCH /api/projects/{id}/settings`). |
| `MVD_LLM_KEY` | *(none)* | Optional API key for the `openai_compatible` LLM adapter, overlaid via `studio_settings.sync_process_env()`. |

See the [mvdirector documentation](https://github.com/songfilm-ai/mvdirector#readme) for the full list, including `MVD_ALLOWED_ENV_VARS` and the `ollama` / `openai_compatible` providers.

### Studio-Wide Defaults (`PATCH /api/settings`)

Saved in `<SONGFILM_DATA_DIR>/studio_settings.json` (`0600`) and applied to newly created projects (editable in **Settings → General**):

| Setting | Default | Purpose |
| --- | --- | --- |
| `media_engine_id` | `"comfyui"` | Active registered media-engine adapter ID. |
| `provider_configs` / `provider_secrets` | `{}` / `{}` | Generic per-provider configuration and write-only secrets keyed by registered `provider_id` (HTTP `GET /api/settings` exposes `has_secrets` / `env_secrets` maps, never plaintext secrets). |
| `llm_provider`, `llm_model`, `llm_base_url`, `llm_stream`, `llm_max_tokens` | `"ollama"` / `null` *(provider default, e.g. `gemma3:12b`)* / `null` / `false` / `null` | Primary studio-wide LLM routing defaults. |
| `qc_llm_provider`, `qc_llm_model`, `qc_llm_base_url`, `qc_llm_stream` | *(inherits primary LLM)* | Dedicated Vision QC model routing (flat fields on `PATCH /api/settings`). |
| `audio_listen`, `audio_llm_provider`, `audio_llm_model`, `audio_llm_base_url`, `audio_llm_stream` | `"auto"` / *(optional)* | Native MP3 listening pass before planning (reuses an audio-capable `qc_llm` when available; flat fields on `PATCH /api/settings`). |

### Per-project settings

Each project workspace contains an `mvdirector` `project.yaml`. SongFilm writes these Studio defaults when a project is created, and you can edit them via `PATCH /api/projects/{id}/settings`:

| Setting | Studio value | Why |
| --- | --- | --- |
| `qc_llm` / `audio_llm` (`provider`, `model`, `base_url`, `stream`) | *(inherits studio defaults)* | Nested per-project `OptionalLlmConfig` overrides for Vision QC and native MP3 listening (`audio_listen`: `"auto"` \| `"always"` \| `"never"`). |
| `vision_spec` / `vision_artifacts` / `vision_character` | *(mvdirector defaults)* | Per-project hard-minimum Vision QC shorthands applied to both image and video gates. |
| `mode` | `"standard"` or `"mix"` | Selects single-song lip-sync/narrative pipeline vs. 30–90+ minute long-form mix pipeline (`mix` config section). |
| `mix.visual_pacing` | `visual_acts` for new projects (`per_track` when the key is missing) | Mix Mode only (mvdirector ≥ 2.19.0). How the clip budget is spread across the mix: `visual_acts` groups 6+ tracks into 3–4 Acts that share a world and palette; `living_scene` plans one locked-camera ambient loop per track; `unified_pool` shuffles clips across the whole mix; `per_track` cycles only each chapter's own clips. Set it in the Finish stage (**Visual Pacing**), the Mix config API, or `send-to-video`'s `mix_config`. |
| `mix.loop_blend` | `xfade` | Mix Mode only. How a clip blends back into itself when it loops: `xfade` or `smoothstep`. Living Scene always uses `smoothstep`, and the **Loop Blend** selector is locked while it is chosen. |
| `mix.clip_seconds` | `8.0` (range `4.0`–`8.0`) | Mix Mode only. Length of each generated clip; Mix projects also raise `video.max_clip_seconds` to this value. |
| `auto_tune` | `true` | Automatically adapts `project.yaml` settings to the detected `TrackProfile` during `mvd analyze` / `mvd tune`. |
| `video.max_clip_seconds` | `4.0` (in Mix Mode, the larger of `4.0` and `mix.clip_seconds`, which defaults to `8.0`) | Shorter clips make each review iteration faster (`STUDIO_MAX_CLIP_SECONDS` in `service.py`). |
| `video.broll_min_clip_seconds` | *(optional)* | Allows faster high-intensity instrumental B-roll cuts while sung lip-sync shots stay readable. |
| `video.assembly_intercut` / `encoder` / `assembly_workers` | `false` / `"libx264"` / `1` | Beat-locked assembly intercutting, HW H.264 encoders (`auto`, `h264_videotoolbox`, `h264_nvenc`), and parallel FFmpeg workers (1–8). |
| `planning.max_props` | `3` (`0..30`) | Controls maximum Visual Bible hero props and N-slot prop reference binding. |
| `planning.opening_seconds` / `retry.opening_extra_attempts` | `8.0` / `2` | Gives opening-hook shots extra retry budget, stricter QC margin, and opening-first review ordering. |
| `retry.keep_still_on_video_fail` / `planning.pin_character_details` | `true` / `true` | Preserves approved stills across video retries and keeps character invariants pinned in prompts. |
| `planning.suppress_polyphonic_lipsync` | `true` | Moves solo lip-sync shots that overlap harmony or stacked-vocal passages to mouth-locked Performance. Set `false` (`suppress_polyphonic_lipsync` in `PATCH /api/projects/{id}/settings`) to keep solo lip-sync there. |
| `llm.provider` / `llm.model` | `"ollama"` / `"gemma3:12b"` | Zero-cost local vision LLM default in `mvdirector`. |
| `qc.lipsync_backend` | `"stable_syncnet"` for new Live projects when PyTorch is installed (`backend[syncnet]`), else `"mediapipe"` | Selects neural StableSyncNet lip-sync scoring or MediaPipe mouth-vs-loudness correlation. Lip-sync QC never triggers retries except on an mvdirector without decoy scoring, where SyncNet blocks a take below `qc.video.lipsync_min`. MediaPipe flags a low score for review. SyncNet also scores each clip against its vocal shifted out of time and flags it when the real vocal doesn't beat every shifted copy. A SyncNet project on a host without PyTorch runs on MediaPipe. |
| `qc.video.lipsync_decoy_shifts` | `[0.6, 0.9, 1.2, 1.5]` for SyncNet projects, `[]` for MediaPipe (needs mvdirector with decoy scoring) | Circular vocal shifts (seconds) used as decoys. A saved non-empty list is kept. `decoy_best` and `decoy_margin` are recorded on each take's `lipsync` check. |
| `retry.keep_vision_passing_lipsync` | `true` (mvdirector default; needs a recent mvdirector) | When a singing shot runs out of retries and its best take failed only lip-sync QC while passing Vision QC, keep that take and queue it for review instead of applying `retry.lipsync_fallback_mode`. Settings → **Keep Good Singing Takes**. |
| `comfy.cleanup_after_download` | `true` (mvdirector default; needs a recent mvdirector) | Delete each job from ComfyUI's history once its output is saved locally. SongFilm does not set `comfy.output_dir`, so files in ComfyUI's output folder are left alone. Settings → Advanced → **Clean Up Server History After Download**. |
| `comfy.poll_interval` | `0` in Demo Mode, mvdirector's default in Live Mode | Demo renders are synchronous. |
| `qc.on_missing_dependency` | `skip` in Demo Mode, `fail` in Live Mode | Synthetic demo media cannot pass face/lip-sync checks. |

---

## Frontend (`frontend/`)

| Variable | Scope | Default | Description |
| --- | --- | --- | --- |
| `SONGFILM_UI_PORT` | Dev server | `5173` | Port for `npm run dev`. |
| `SONGFILM_API_PROXY_TARGET` | Dev server | `http://127.0.0.1:8000` | Backend URL that the Vite dev server proxies `/api/*` to. |
| `VITE_API_BASE_URL` | Build time (bundled) | *(empty: same origin)* | Origin of the backend when the built UI is served from a different host, e.g. `https://api.example.com`. Leave empty when a reverse proxy serves the UI and routes `/api` to the backend. |

> [!NOTE]
> Only `VITE_*` variables are embedded in the browser bundle. Never put secrets in them.

---

## Deployment notes

SongFilm is developed and tested as a single-node application. For anything beyond local use:

1. **Remember there is no authentication.** Bind to loopback or put an authenticating reverse proxy / VPN in front. Set `SONGFILM_DATA_DIR` explicitly and back it up: it holds both the database and the generated media.
2. **Build the UI** with `npm run build` and serve `frontend/dist/` as static files.
3. **Serve both behind one HTTPS origin** (recommended). Route `/api/*` to `uvicorn songfilm_api.main:app` and everything else to `frontend/dist/`. No CORS or `VITE_API_BASE_URL` is needed in that layout. If you host them separately, set `VITE_API_BASE_URL` at build time and add the UI origin to `SONGFILM_CORS_ORIGINS`.
4. **Use HTTPS** if the app is reachable over a network, since nothing in the API is authenticated or encrypted on its own.
5. **Start with a single worker process.** By default, single-stage generation requests run inside the HTTP request (raise your proxy's read timeout, or pass `async_mode=true` on supported stage endpoints for `202 Accepted` background execution); Final Render and Autopilot already run in background threads via `JobRunner` / `_OSS_BACKGROUND_LOCK`. Stills and video generation use per-shot render target fencing (`_claim_render_targets`) with `hold_project_lock=False` so non-overlapping edits and approvals can run concurrently, while short-lived locks protect manifest merges and writers in other processes receive `409 Conflict` from `mvdirector`'s project lock.
6. **Install `ffmpeg` and `ffprobe`** on the host's `PATH`. Non-WAV uploads (and WAVs at other sample rates) are converted with `ffmpeg`; without it those uploads fail with `503`. The Docker image ships it.

See [`SECURITY.md`](../SECURITY.md) for the threat model and [Architecture & System Design](architecture-and-design.md) for how the pieces fit together.
