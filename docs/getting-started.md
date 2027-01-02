# Getting Started with SongFilm Studio

This guide walks you through installing, running, and creating music videos in **SongFilm** on your laptop across every supported mode:

1. **Cloudless — Demo Mode** (zero GPU, zero LLM, zero API keys — instant offline sandbox).
2. **Cloudless — Full Local Mode** (local Ollama LLM + local ComfyUI GPU on your laptop/desktop, including Apple Silicon Macs with quantized GGUF weights).
3. **Cloud / Live Mode** (SongFilm running on your laptop while calling real cloud LLMs like Claude/OpenAI/Gemini and a remote/cloud GPU ComfyUI server like RunPod, Vast.ai, Lambda, or a LAN workstation).

---

## 1. Choose Your Execution Mode

| Mode | LLM (Planning, Vision QC, Co-Director) | Image & Video GPU (ComfyUI) | Cost / Cloud Required | Best For |
| --- | --- | --- | --- | --- |
| **Cloudless: Demo Mode** *(default)* | Built-in rule-based synthesizer | In-memory `DemoComfyProvider` (synthetic PNGs/MP4s) | \$0 / Offline | Testing UI, workflows, API development, CI |
| **Cloudless: Full Local** | Local **Ollama** (`gemma3:12b` default) | Local **ComfyUI** (`http://127.0.0.1:8188`; optional `SONGFILM_LOCAL_GGUF=true` on Apple Silicon) | \$0 / Offline | Privacy-first local runs on Mac (36 GB+ unified memory) or NVIDIA workstation |
| **Cloud / Live Mode** | **Anthropic**, **OpenAI**, **Gemini**, or **OpenAI-Compatible** (optionally split Vision QC LLM) | Cloud GPU **ComfyUI** (RunPod, Vast.ai, Lambda, CoreWeave, LAN/Tailscale) or Comfy.org API nodes | Paid API + GPU | Production-quality renders at full speed |
| **Hybrid Mode** | Any mix (e.g., Cloud Gemini/Claude + Local ComfyUI, or Local Ollama + RunPod ComfyUI) | Local or Remote ComfyUI | Partial | Best quality/cost balance on a laptop |

```mermaid
flowchart LR
    subgraph Laptop["Your Laptop (macOS / Linux / Windows)"]
        Browser["Web Browser\nhttp://localhost:5173"]
        Vite["Frontend Dev Server (Vite)\nPort 5173"]
        FastAPI["Backend API (FastAPI / Uvicorn)\nPort 8000"]
        Engines["mvdirector + weaveshift\n+ FFmpeg / FFprobe"]
        DB[("SQLite DB\nbackend/data/songfilm.db")]
        Settings[("Studio Settings\nbackend/data/studio_settings.json")]
        Disk[("Workspaces & Shared Workflows\nbackend/data/{projects,workflows,mixes}/")]
    end

    subgraph Cloudless["Cloudless Engines (On-Laptop)"]
        Demo["DemoComfyProvider\n(demo_mode = true)"]
        LocalOllama["Local Ollama\nhttp://127.0.0.1:11434"]
        LocalComfy["Local ComfyUI\nhttp://127.0.0.1:8188"]
    end

    subgraph Cloud["Cloud / Remote Engines (demo_mode = false)"]
        CloudLLM["Cloud LLM APIs\nAnthropic / OpenAI / Gemini / vLLM"]
        CloudComfy["Remote ComfyUI GPU\nRunPod / Vast.ai / Lambda / LAN"]
    end

    Browser --> Vite
    Vite -- "Proxies /api/*" --> FastAPI
    FastAPI --> DB & Settings & Engines
    Engines --> Disk
    Engines -. "Demo" .-> Demo
    Engines -. "Local Live" .-> LocalOllama & LocalComfy
    Engines -. "Cloud Live" .-> CloudLLM & CloudComfy
```

---

## 2. Prerequisites

> Demo Mode runs on any laptop. For Full Local or Cloud / Live Mode, see **[Hardware Requirements](hardware.md)** for minimum, recommended and ideal GPU, RAM and disk.

Install the following tools on your laptop:

- **macOS (Homebrew):**
  ```bash
  brew install python@3.12 node ffmpeg git
  ```
- **Debian / Ubuntu:**
  ```bash
  sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip ffmpeg git
  # Plus Node.js 20+ (e.g. via NodeSource or nvm)
  ```
- **Windows (PowerShell with `winget`):**
  ```powershell
  winget install Python.Python.3.12 OpenJS.NodeJS.LTS Gyan.FFmpeg Git.Git
  ```
  *(Restart your terminal after installing so `py`, `node`, `npm`, `ffmpeg`, `ffprobe`, and `git` are on your `PATH`.)*

Verify all tools are available:
```bash
# macOS / Linux (on Windows PowerShell, use `py --version` instead of `python3 --version`)
python3 --version
node --version && npm --version
ffmpeg -version && ffprobe -version
```

Clone `songfilm`, [`mvdirector`](https://github.com/songfilm-ai/mvdirector), and [`weaveshift`](https://github.com/songfilm-ai/weaveshift) side by side (the two engines are installed from sibling source checkouts):

```bash
git clone https://github.com/songfilm-ai/songfilm.git
git clone https://github.com/songfilm-ai/mvdirector.git          # checkout a stable v2.x tag >=2.20.0 (or --branch latest)
git clone --branch v1.2.0 https://github.com/songfilm-ai/weaveshift.git   # the weaveshift release SongFilm pins
```

Expected workspace layout:
```text
your-workspace/
├── mvdirector/
├── weaveshift/
└── songfilm/
```

---

## 3. Running Locally (Cloudless Demo Mode — Fastest Setup)

### Option A: Two-Process Dev Setup (Recommended for Engineers)

#### Step 3.1 — Set Up & Start the Backend (`http://127.0.0.1:8000`)

**macOS / Linux:**
```bash
cd songfilm/backend
python3 -m venv .venv
.venv/bin/pip install -e ../../mvdirector -e ../../weaveshift -e ".[dev]"
.venv/bin/uvicorn songfilm_api.main:app --reload
```

**Windows (PowerShell):**
```powershell
cd songfilm\backend
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -e ..\..\mvdirector -e ..\..\weaveshift -e ".[dev]"
.\.venv\Scripts\uvicorn songfilm_api.main:app --reload
```

Verify the backend is up:
- Health check: `http://127.0.0.1:8000/api/health` → `{"status":"ok","version":"2.20.0","engine":"mvdirector","mix_engine":"weaveshift"}`
- Environment diagnostics: `http://127.0.0.1:8000/api/environment`
- Interactive Swagger / OpenAPI docs: `http://127.0.0.1:8000/docs`

#### Step 3.2 — Set Up & Start the Frontend (`http://localhost:5173`)

In a second terminal:
```bash
cd songfilm/frontend
npm install
npm run dev
```

Vite automatically proxies `/api/*` to `http://127.0.0.1:8000` (override with `SONGFILM_API_PROXY_TARGET` / `SONGFILM_UI_PORT`; see [Configuration Reference](configuration.md)).

Open **`http://localhost:5173`** in your browser (Chrome or Edge recommended for microphone voice dictation). New projects start in **Demo Mode** by default: drop any audio file—or click **Try a sample song**—to run the entire pipeline offline in seconds.

### Option B: Single-Container Docker Setup

If you prefer not to install Python, Node.js, or FFmpeg locally:

```bash
cd songfilm
docker build -t songfilm .
docker run --rm -p 127.0.0.1:8000:8000 -v songfilm-data:/data songfilm
```

Open **`http://localhost:8000`**. The `127.0.0.1:` prefix keeps the unauthenticated app off your local network.

- The Docker build and CI install one pinned `weaveshift` release tag (currently `v1.2.0`, the `WEAVESHIFT_SPEC` build arg and `WEAVESHIFT_TAG` in CI); a newer weaveshift is adopted by bumping that tag.
- By default, the Docker build and CI install the newest stable `mvdirector` release tag matching `>=2.0` and `<3.0` (for example `v2.20.0`), so SongFilm always runs on a tagged mvdirector release. Use `--build-arg MVDIRECTOR_TRACK=latest` to install the commit mvdirector's CI-gated `latest` tag points at instead (songfilm-enterprise tracks `latest` by default). Pin an explicit branch, tag, or fork of `mvdirector` or `weaveshift` with build args:
  ```bash
  docker build \
    --build-arg MVDIRECTOR_SPEC="git+https://github.com/songfilm-ai/mvdirector.git@v2.20.0" \
    --build-arg WEAVESHIFT_SPEC="git+https://github.com/songfilm-ai/weaveshift.git@v1.2.0" \
    -t songfilm .
  ```
- Pass live ComfyUI and LLM credentials into the container:
  ```bash
  docker run --rm -p 127.0.0.1:8000:8000 -v songfilm-data:/data \
    -e COMFY_URL="http://host.docker.internal:8188" \
    -e SONGFILM_ALLOWED_COMFY_HOSTS="127.0.0.1,localhost,host.docker.internal" \
    -e ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY" \
    songfilm
  ```

---

## 4. Running Cloudless Full Local Mode (Local Ollama + Local GPU ComfyUI)

You can run real LLM planning, Vision QC, and real ComfyUI still/video generation **100% locally on your laptop or desktop** with zero cloud API keys.

### Step 4.1 — Start Local Ollama (Vision LLM)

1. Install [Ollama](https://ollama.com) and start the server (`ollama serve`, listens on `http://127.0.0.1:11434`).
2. Pull the default vision-capable model (or click **Test LLM** in SongFilm's **Settings → General**, which shows a **Pull Model** button whenever a local Ollama model is missing):
   ```bash
   ollama pull gemma3:12b
   ```

### Step 4.2 — Start Local ComfyUI & Place Shared Workflows

1. Start [ComfyUI](https://github.com/Comfy-Org/ComfyUI) locally on `http://127.0.0.1:8188` with your image and video models installed (see the [`mvdirector` Local Quickstart](https://github.com/songfilm-ai/mvdirector/blob/main/docs/local-quickstart.md) and [Workflows Guide](https://github.com/songfilm-ai/mvdirector/blob/main/docs/workflows.md)).
2. Place your exported ComfyUI API workflows (`*.api.json`) and binding maps (`*.bindings.json`) in the **shared Studio workflows folder**:
   ```text
   <SONGFILM_DATA_DIR>/workflows/        # default: songfilm/backend/data/workflows/
   ├── live_workflows.json               # which bindings file each role uses (see below)
   ├── t2i.api.json
   ├── t2i.bindings.json
   ├── still.api.json
   ├── still.bindings.json
   ├── i2v.api.json
   ├── i2v.bindings.json
   ├── lipsync.api.json
   └── lipsync.bindings.json
   ```
   `live_workflows.json` maps each Live-mode role to a bindings file, so you can name the files
   however you like (or set `SONGFILM_LIVE_WORKFLOWS` instead):
   ```json
   {"t2i": "t2i.bindings.json", "still": "still.bindings.json",
    "lipsync": "lipsync.bindings.json", "i2v": "i2v.bindings.json"}
   ```
   Declare each workflow's limits in its bindings `profile` block. SongFilm applies the video
   workflows' declared `resolution.size_multiple` and the lip-sync workflow's
   `temporal.audio_vae_offset_seconds` to new Live projects automatically.
   SongFilm automatically seeds any `.api.json` / `.bindings.json` files from `<SONGFILM_DATA_DIR>/workflows/` into each project's `workflows/` directory when a project is created or opened (without overwriting files you customized per project).

### Step 4.3 — Apple Silicon / Low-VRAM Setup (Optional)

If your video model does not fit in memory at full precision (for example on a 36 GB Apple Silicon
Mac), install [`ComfyUI-GGUF`](https://github.com/city96/ComfyUI-GGUF) in ComfyUI, download
quantized GGUF weights for the model, and tell SongFilm which loaders to swap:

```bash
export SONGFILM_LOCAL_GGUF=true
export SONGFILM_LOCAL_GGUF_UNET="<your-video-model>-Q4_K_M.gguf"
export SONGFILM_LOCAL_GGUF_UNET_MATCH="<text in the full-precision unet_name>"
# Optional: also swap the text encoder
# export SONGFILM_LOCAL_GGUF_CLIP="<your-text-encoder>-Q4_K_M.gguf"
# export SONGFILM_LOCAL_GGUF_CLIP_MATCH="<text in the full-precision clip_name>"
export SONGFILM_LOCAL_GGUF_MAX_EDGE=768
.venv/bin/uvicorn songfilm_api.main:app --reload
```

What `SONGFILM_LOCAL_GGUF=true` does automatically:
- Rewrites `UNETLoader` nodes whose model name contains `SONGFILM_LOCAL_GGUF_UNET_MATCH` (and
  matching `CLIPLoader` nodes, when configured) to `UnetLoaderGGUF` / `CLIPLoaderGGUF` at queue
  time. Graphs without a match, such as your image workflows, are left untouched.
- Caps resize nodes in rewritten graphs to `SONGFILM_LOCAL_GGUF_MAX_EDGE` (default `768`) and
  tightens `VAEDecodeTiled` tile/temporal sizes.
- Calls ComfyUI `/free` on model-loader transitions (whenever the loaded model signature changes) so previously loaded weights are unloaded without redundant reloads.

> [!TIP]
> **Automatic Local VRAM Handoff:** Whenever both Ollama and ComfyUI run on loopback (`127.0.0.1` / `localhost`), SongFilm automatically evicts active Ollama models when transitioning from LLM work to rendering, and releases ComfyUI VRAM lazily when switching back to the local LLM so the two do not fight for the same unified memory or GPU VRAM.

### Step 4.4 — Switch the Project to Live Mode in the UI

1. Click **Settings** in the top header.
2. In the **General** tab:
   - Under **Project Mode**, switch from **Local Demo Mode** to **Live GPU Mode**.
   - Set **Default Render Server URL** to `http://127.0.0.1:8188`.
   - Under **Default LLM & Provider API Keys**, keep **Default Provider** as `Ollama` with **Default Model** `gemma3:12b`, and click **Test LLM**.
   - Run **Test Render Engine & Env** and **Check Workflows** to verify every workflow node, model file, and LLM endpoint is reachable.
   - Click **Save Settings**.

---

## 5. Running Cloud / Live Mode (Laptop App → Real Cloud LLM + Cloud GPU)

In Cloud / Live Mode, you run SongFilm's UI and FastAPI backend on your laptop while offloading LLM reasoning to cloud APIs (Anthropic, OpenAI, Gemini, or vLLM) and GPU rendering to a remote ComfyUI server (RunPod, Vast.ai, Lambda, CoreWeave, or a GPU box on your LAN/Tailscale).

### Step 5.1 — Install Optional Cloud LLM & Audio Prep Extras

`mvdirector` talks to OpenAI and Gemini directly over `httpx` (no extra required), and uses optional extras for Anthropic, local stem separation, and word-timestamp alignment. Install what you need into `songfilm/backend/.venv`:

**macOS / Linux:**
```bash
cd songfilm/backend
# Only needed if you use llm.provider: anthropic (OpenAI and Gemini require no extra)
.venv/bin/pip install -e "../../mvdirector[anthropic]"

# Optional: local stem separation (Demucs) & word-timestamp transcription (faster-whisper)
# for Live Mode `POST /api/projects/{id}/prepare`
.venv/bin/pip install -e "../../mvdirector[stems,align]"

# Recommended: neural SyncNet lip-sync QC (PyTorch). New Live projects use it when installed;
# without it they use MediaPipe lip-sync QC, which is advisory only.
.venv/bin/pip install -e ".[syncnet]"
```

**Windows (PowerShell):**
```powershell
cd songfilm\backend
# Only needed if you use llm.provider: anthropic (OpenAI and Gemini require no extra)
.\.venv\Scripts\pip install -e "..\..\mvdirector[anthropic]"

# Optional: local stem separation (Demucs) & word-timestamp transcription (faster-whisper)
.\.venv\Scripts\pip install -e "..\..\mvdirector[stems,align]"

# Recommended: neural SyncNet lip-sync QC (PyTorch)
.\.venv\Scripts\pip install -e ".[syncnet]"
```

### Step 5.2 — Configure Cloud Credentials & Remote ComfyUI

You have two equivalent ways to configure credentials and endpoints:

#### Way 1: Via the **Settings** Modal in the UI (Recommended)
Open **Settings → General** in SongFilm:
1. **Render Engine**: Set **Default Render Server URL** to your remote GPU endpoint (e.g., `https://<pod-id>-8188.proxy.runpod.net` or `http://192.168.1.50:8188`).
   - **Private / LAN / Tailscale IPs**: Add the host or domain suffix (e.g. `192.168.1.50` or `.ts.net`) to **Allowed LAN / Remote Hosts (comma-separated)** (this protects against SSRF while letting you reach private GPUs).
   - **Server Authentication**: If your remote ComfyUI sits behind a reverse proxy or auth gateway, configure `Basic Auth`, `Bearer Token`, or `Custom Header` (`X-API-Key`, etc.).
   - **Comfy.org API Key** *(optional)*: Set this if your ComfyUI workflows invoke paid ComfyUI Cloud / Partner API nodes.
2. **Default LLM & Provider API Keys**:
   - Choose a **Default Provider** (`Anthropic`, `OpenAI`, `Gemini`, or `OpenAI-Compatible`), enter a **Default Model**, and paste your API key.
   - *(Optional)* Configure a **Split Vision QC LLM** and **Audio Listen** (`auto` reuses an audio-capable model to listen to your MP3 before planning).
3. Click **Test LLM** and **Save Settings**.

Secrets saved in the UI are stored atomically in `<SONGFILM_DATA_DIR>/studio_settings.json` with `0600` (owner-only) permissions on POSIX systems, are never returned over HTTP (only `has_secrets` / `env_secrets` presence maps keyed by provider ID), and are never written into `project.yaml`.

#### Way 2: Via `backend/.env` or Shell Environment Variables
Copy [`backend/.env.example`](../backend/.env.example) to `backend/.env` and load it before starting `uvicorn`:

```bash
export COMFY_URL="https://<pod-id>-8188.proxy.runpod.net"
export ANTHROPIC_API_KEY="sk-ant-..."     # and/or OPENAI_API_KEY, GEMINI_API_KEY
export SONGFILM_LOCAL_GGUF=false          # keep false for remote/cloud GPUs!
# Only needed if your remote GPU is on a private IP/LAN/Tailscale:
# export SONGFILM_ALLOWED_COMFY_HOSTS="127.0.0.1,localhost,192.168.1.50,.ts.net"
.venv/bin/uvicorn songfilm_api.main:app --reload
```

### Step 5.3 — Provision Workflows & Verify Remote Wiring

1. Ensure your exported `.api.json` and `.bindings.json` workflows matching the models installed on your remote ComfyUI server are placed in `<SONGFILM_DATA_DIR>/workflows/` (or directly in `<SONGFILM_DATA_DIR>/projects/<project_id>/workflows/`).
2. In the UI, open **Settings**:
   - In **General**, switch **Project Mode** to **Live GPU Mode**.
   - In **Advanced**, turn **Deduplicate Reference Uploads (`dedup_uploads`)** ON so character sheets, set plates, and props are uploaded to your cloud GPU once instead of on every shot.
   - Click **Check Workflows** (`GET /api/projects/{id}/comfy-wiring`) to confirm every required node class and checkpoint/LoRA filename exists on the remote GPU before spending credits.

---

## 6. Studio Walkthrough: From Audio Track to Final Cut

SongFilm offers two top-level workspaces in the header: **Music Video** (`mvdirector`) and **Audio Mix** (`weaveshift`). Within **Music Video**, the start screen has three numbered sections (**Add your song**, **Choose a look**, **Make the video**). Click **Go step by step** to direct each stage with approval gates, or **Make my video** to run hands-free **Autopilot**. Every later step shows a "Step N of M" guide bar that says what the step is for and which button to click next; in Demo Mode a **Preview mode** notice explains that the output is placeholders and links to Settings.

```mermaid
flowchart TD
    Start(["1. Your Song\n(DropStartView)"]) --> Prep["Optional: Audio Polish (EBU R128),\nPrepare Stems/Lyrics (mvd prepare),\nor Auto-Tune (mvd tune)"]
    Prep --> Plan["Analyze & Plan\n(mvd analyze + mvd plan)"]
    Plan --> Blueprint["2. Shot Plan\n(BlueprintView)\nReview Musical Feel, Visual Bible,\nCast, Sets, Props & Shot Prompts"]

    Blueprint -- "Edit or Ask the AI" --> Blueprint
    Blueprint -- "Approve Shot Plan" --> Cast["3. Characters & Places\n(CastAndWorldView)\nLock Character Sheets / Band Photo Splitter,\nSet Plates & Hero Props"]

    Cast --> Stills["4. Storyboard\n(CinemaReviewDesk - Stills)\nCoverage Lint, Generate Stills, Inspect QC & Takes,\nOpening-Hook First Review"]
    Stills -- "Reject / Redo or AI Fix" --> Stills
    Stills -- "All Stills Approved" --> Videos["5. Video Clips\n(CinemaReviewDesk - Videos)\nReview Motion Prompts, Generate Clips,\nAdd Diegetic SFX & Inspect QC"]

    Videos -- "Reject / Redo or AI Fix" --> Videos
    Videos -- "All Clips Approved" --> Finish["6. Finish\n(StageAssemble)\nPreview, Final Video (1080p),\nYouTube Shorts & Storage Cleanup"]

    Start -. "Or: Make my video (Autopilot)" .-> Auto["AutopilotMonitor\nHands-free end-to-end execution\n(Pause / Take Control anytime)"]
    Auto -. "Done" .-> Finish
```

### Step-by-Step Guide

1. **Your Song (`DropStartView`)**:
   - Drop your master mix (`.wav`, `.mp3`, `.flac`, `.m4a`)—or click **Try a sample song** to try Demo Mode immediately.
   - Choose a look: **Singer performance** (`lipsync`), **Story** (`narrative`), or **Mood visuals** (characterless `visual`). Under **More options**, switch to **Video for a long mix** (continuous DJ sets / album mixes with chapters, loop units, and Now-Playing HUD).
   - Optionally drop a **DAW / audio-generator multi-stem pack** (`.zip` or multiple stems), run **Audio Polish** (non-destructive two-pass FFmpeg EBU R128 mastering with loudness-matched A/B compare), run **Prepare Stems & Lyrics (`mvd prepare`)**, or **Profile & Match Pacing (`mvd tune`)**.
   - Add lyrics, style notes (or dictate via microphone), style reference moodboard images, and global exclusions (**Keep out of the video**); all of these live under **More options**. A compound exclusion such as `cash and jewelry` is dropped when its parts are already listed.
   - Adjust **How much singing on camera** (`max_lipsync_share`, 0–1, or unlimited; the default is the 35% hybrid/narrative mix, and untouched projects keep genre auto-tuning). You can also set the `vocals` mode (`auto`, `solo`, `multi`) via `PATCH /api/projects/{id}/inputs` or multipart `/inputs` upload; both survive re-uploads.
   - **Section boundaries:** if automatic lyric timing puts a `[Section]` in the wrong place, set its start/end seconds (`PATCH /api/projects/{id}/section-markers`, up to 64 markers; requires mvdirector `>=2.4.0`). Matching lines are re-timed immediately (`timing_source: manual`), and any marker that matches no `[Section]` header or contradicts lyric order comes back in `unmatched_section_markers`. Removing a saved marker invalidates the analysis so automatic timing is rebuilt on the next plan; saving an empty list when none were set changes nothing.
   - Click **Go step by step** (analyze & plan) or **Make my video** (Autopilot).
2. **Shot Plan (`BlueprintView`)**:
   - Inspect acoustic `MusicalFeatures`, `SongInterpretation`, structural cues, and broadcast audio QA.
   - Edit the Visual Bible, characters, wardrobe states, sets, world facts, and per-shot **Scene Description** (still scene) / motion text / `continuity` (`cut`, `reframe`, `continue`). Edits are written to the shot's typed `ShotSpec` (`still_scene` / `motion_action`); the fully compiled still and motion prompts are shown read-only, and any active retry override (for example a dropped set plate, unbound prop, or locked camera) appears as a chip. Saving without changing a shot's text keeps its overrides and approvals. Changing a shot's motion text also re-reads its camera move from the new wording: a named move ("slow push in", "orbit") replaces the planned one, and text with no camera move clears it so the clip composes as a static shot. Use `@` mentions to reference cast, sets, and props consistently.
   - Click **Approve Shot Plan** (or **Let the AI finish** to hand the rest to Autopilot). (The **Coverage Lint** card surfaces on the Storyboard / Review Desk before generation.)
3. **Characters & Places (`CastAndWorldView`)** *(Standard Song `lipsync`/`narrative` modes)*:
   - Lock 4-panel character reference sheets (`mvd reference`), upload a real lead portrait, or use the **Band Photo Splitter** (MediaPipe face detection + role tagging). Uploaded angle photos can be used **directly** as the reference sheet (`POST /api/projects/{id}/references/synthesize-turnaround` with `mode=direct`: no GPU, EXIF/GPS stripped, a `face` close-up derived from the front photo) or sent through GPU turnaround synthesis (`mode=generate`), which keeps uploaded angles verbatim by default (`preserve_uploaded_angles`) and judges the synthesized sheet against the uploaded photos as identity ground truth (`turnaround_qc.source_photo_audit`). `reference_panel_sources` reports which panels are `original` and which are `ai_generated`, for locked sheets and for unlocked candidates alike.
   - Generated reference sheets are checked by Vision QC (one automatic retry on drift); each candidate shows its QC verdict before you lock it.
   - Candidates you review before locking (uploads and `mode=generate` synthesis with `lock=false`) already contain your uploaded angles verbatim, with the same post-paste QC provenance and panel sources as a locked sheet. **Approve & Lock** carries them over and restores your full-resolution uploads on the locked panels.
   - After planning, uploading a portrait queues a 4-panel turnaround built around your photo when a generator is configured (otherwise the photo is locked directly), and locked sheets show their QC badge. The band lineup builder accepts several angle photos per member. Uploads can pass `clean_background: true` to also save a neutral-gray cutout for generation when the host provides a background-removal model.
   - On a realistic project, uploading a stylized, CG or illustrated portrait (or a mix of photo and stylized angles) makes **Auto** restyle all four angles instead of pasting your upload verbatim, and the Studio shows a warning. Choose to keep the original angles to override it. If you replace panels on a sheet that already passed QC, its badge shows **QC Unverified · Panels Replaced** until the composed sheet is re-audited; that re-audit compares faces, so it only runs when identity QC (`qc.vision_identity`) is enabled.
   - 2x2 grid turnaround sheets (for example `1536x1536`) lock on projects whose `reference.layout` is `row`: the layout is recorded next to the sheet, or pass `layout` to `POST /api/projects/{id}/references/lock` or `/references/upload`.
   - API: build a 4-angle turnaround from uploaded photos, even before planning (`POST /api/projects/{id}/references/synthesize-turnaround`), or swap one angle for a real photo (`POST /api/projects/{id}/references/replace-panel`). Pre-plan turnarounds are kept when the plan is regenerated.
   - Generate and lock empty **Places** (set plates, `mvd plates`) and recurring **Key objects** (hero props, `mvd props`).
   - API: `POST /api/projects/{id}/plates/{set_name}/turnaround` builds a 4-angle set turnaround (`wide`, `reverse`, `side`, `detail`). Creator-uploaded angle photos are kept verbatim and only missing angles are synthesized (`preserve_uploaded_angles`, default `true`; no GPU job when all four angles are uploaded). A set with only an uploaded angle panel and no main plate can still seed a turnaround.
   - To change one detail of a locked place (move a lamp, add a chair) without regenerating it, click **Edit Plate (In-Place)** on the set card, type the change, and click **Apply In-Place Edit** (`POST /api/projects/{id}/plates/{set_name}/edit`, `mvd plates edit`). Set cards also show the set's **Set dressing** items, the static objects that are baked into every plate of that place.
   - Click **Continue to Storyboard**, or **Let the AI pick & continue** to skip locking.
4. **Storyboard (`CinemaReviewDesk`, Stills phase)**:
   - Click **Make all pictures** (or **Make this picture only**) with live per-node progress (`LiveGenerationBar`).
   - An approval stays tied to the exact take and shot type you approved: picking another take, editing the shot's prompts or switching its type sends it back to pending, and switching a shot between lip-sync and another type replaces its clip (earlier takes stay available). Switching an auto-converted shot back to its original type (for example a fallback cutaway restored to lip-sync) clears its "converted from" fallback flag, so the shot is approvable again and no longer shows as switched. Picking a different still take resets that shot's video so the next render uses the new still instead of reverting to an older clip. Editing a set or prop keeps approvals unless you choose to reset the affected shots.
   - Opening-hook shots (`is_opening`) surface first with an **Opening** badge. Compare multiple takes (`OtherTakes`), inspect `mvdirector` QC badges, approve, redo, or ask the AI (**Ask the AI**) for a one-click prompt fix.
5. **Video Clips (`CinemaReviewDesk`, Videos phase)**:
   - Review/edit motion prompts, click **Make all clips**, attach optional per-shot diegetic **SFX/foley** with song ducking, inspect lip-sync & temporal QC, and approve all clips.
   - On lip-sync clips, the **Lip-Sync QA** bar steps one frame at a time (`,` / `.`), overlays a draggable mouth mask, and marks M/B/P/W lip closures and the recommended tail-cutaway point. Click a mark to jump to it.
6. **Finish (`StageAssemble`)**:
   - Click **Make free draft preview** (or **Free preview now (pictures fill in missing clips)**), then **Make the final video** for the offline 1080p render. Finishing options (beat-locked intercut, color grade, film grain, transitions, sound check, hardware H.264 encoder & parallel workers) are folded under **Color, sound check & advanced options**.
   - Use **Make short clips** (`ShortsGeneratorPanel`) to plan and render phrase-aligned 9:16 / 16:9 YouTube Shorts / Reels with a staggered rollout schedule. Each short's crop centre, face detection and safe-zone checks are saved with it and shown again after a reload. Deleting a short also removes its hidden pre-title-card backup.
   - Use **Storage Cleanup** (`mvd clean`) to reclaim disk space from superseded takes.

### Audio Mix Studio (`weaveshift`)

Switch to **Audio Mix** in the top header to upload and order WAV/MP3 tracks, pick a scoring profile (`edm`, `smooth`, `vocal_trance`, `vocal_trance_strict`, `lounge`, `jazz`, `heart`, `cinematic`, or custom TOML), audition transition previews, render a continuous mix + CSV video cue sheet, and under **Turn This Mix Into a Music Video (SongFilm Bridge)** click **Create New Video Project** (and then **Open in Music Video Studio**) to launch a pre-populated Long-Form Mix project.

In a Long-Form Mix project, **Visual Pacing** (in the Finish stage) chooses how clips are spread across the mix: **Visual Acts** (cohesive chapters grouped into 3–4 Acts that share a world), **Living Scene** (one locked-camera loop per track), **Unified Mix Pool** (clips shuffled across the whole mix) or **Per-Track Loops** (each chapter cycles only its own clips). Switching between Visual Acts, Unified Mix Pool and Per-Track Loops re-renders chapters on CPU without regenerating clips. **Loop Blend** (`xfade` or `smoothstep`) sets how a clip loops back into itself; Living Scene always uses `smoothstep`. Mix clips default to 8 seconds (4–8 allowed). These settings need mvdirector 2.19.0 or later.

When Autopilot runs a Long-Form Mix project with a Shot Plan (`treatment`) checkpoint, it pauses there after planning so you can review the chapters before any set previews are made. Pass `auto_prepare_cast_after_plan: true` to `POST /api/projects/{id}/autopilot` (or `/autopilot/resume`) to prepare chapter set previews right after planning instead. While Autopilot generates stills and clips, its shot counter goes up as each one passes or is approved; rejected shots are not counted.

---

## 7. Collaborating with the AI Co-Director

Click **Ask the AI** in the top header (or **Ask the AI** on any shot) at any time:
- Displays a live monitor of the focused shot's still and video clip.
- In Live Mode with a vision LLM, inspects the actual rendered still and sampled video frames alongside QC reports, lyrics, and Visual Bible rules.
- Proposes structured **Prompt Fix Cards** with one-click **Apply Prompt Fix**, **Apply & Redo Still**, or **Apply & Redo Video**.
- Enforces a music-video domain guardrail so unrelated queries are politely declined.

---

## 8. Running Tests, Linter & Type Checks

```bash
# Backend verification (on Windows PowerShell, use .\.venv\Scripts\...)
cd songfilm/backend
.venv/bin/pytest -n auto
.venv/bin/ruff check . ../scripts
.venv/bin/ruff format --check . ../scripts
.venv/bin/mypy && .venv/bin/mypy ../scripts
cd ..
python3 scripts/check_oss_model_agnostic.py
python3 scripts/check_prompt_writers.py

# Frontend verification (same on macOS, Linux, and Windows)
cd songfilm/frontend
npm run typecheck
npm test
npm run build
```
