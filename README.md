# SongFilm — AI Music Video Director Studio

SongFilm is a web studio for turning a song into a music video with a human in the loop. You upload a track, stems, and lyrics. SongFilm plans a shot list, generates first-frame stills and video clips, lets you approve or redo every shot, and assembles a frame-accurate master cut. An AI Co-Director sidebar can inspect any shot and propose prompt fixes.

It is a UI and local API on top of [`mvdirector`](https://github.com/songfilm-ai/mvdirector) (audio analysis, planning, ComfyUI generation, quality checks, and assembly) and [`weaveshift`](https://github.com/songfilm-ai/weaveshift) (profile-driven continuous audio mixing, transition scoring/previews, and video cue sheets).

> [!NOTE]
> **Project status: v2.17.0 (stable, requires `mvdirector>=2.19.0,<3.0`).** SongFilm follows [Semantic Versioning](https://semver.org/): breaking changes to the REST API, SQLite schema, or on-disk project layout require a major version bump. SongFilm is built for local and small-team use. Read [`SECURITY.md`](SECURITY.md) and the [deployment notes](docs/configuration.md#deployment-notes) before exposing it to the internet.

---

## Features

- **Six-step music video workflow.** Your Song → Shot Plan → Characters & Places → Storyboard → Video Clips → Finish, with approval gates and an optional hands-free Autopilot mode.
- **Lead singer photo upload & band/group photo splitter.** Upload a real portrait of your lead singer (with automatic EXIF orientation) or upload a band/group photo to detect faces via MediaPipe, crop individual members, and tag roles (`Lead Singer`, `Guitarist`, `Soprano`, `Alto`, `Baritone`, etc.) before locking character references.
- **Standard Song & Long-Form Mix modes.** Produce single-track narrative/lip-sync music videos (`mode: "standard"`) with acoustic musical-style analysis (`MusicalFeatures`) and director `SongInterpretation` / per-section arcs, or 30–90+ minute continuous DJ sets and album mixes (`mode: "mix"`) with per-chapter visual themes and optional per-chapter lyric excerpts, seamless loop units (`clips` or `stills` with camera drift & beat pulse), Now-Playing HUD overlays, incremental segment caching, and YouTube `.chapters.txt` sidecars.
- **Audio Mix Studio (`weaveshift`).** Switch to the **Audio Mix** workspace to upload and order WAV/MP3 tracks, validate format parity, pick from 8 built-in scoring profiles (`edm`, `smooth`, `vocal_trance`, `vocal_trance_strict`, `lounge`, `jazz`, `heart`, `cinematic`) or validate custom TOML profiles, audition transition previews with score breakdowns, render WAV/MP3 continuous mixes, generate CSV video cue sheets, and send any rendered mix straight into a SongFilm Music Video project.
- **Single-file audio preparation (`mvd prepare`) & Track Auto-Tuning (`mvd tune`).** Upload just a master mix to automatically separate vocal/drum stems and transcribe word-timestamped lyrics, then profile the track (languages/multilingual code-switching, duet vs. solo, rap/fast vocals, drop/chop dynamics) to auto-tune `project.yaml` parameters.
- **DAW & audio-generator multi-stem packs.** Drop a stem `.zip` archive or loose `.wav`/`.mp3`/`.flac` stems in Stage 1 to classify instruments, route lead vocals and drums automatically, synthesize a master mix if none was uploaded, and feed stem arrangement context into planning.
- **Three standard-mode video styles.** Choose `lipsync` (default, with `max_lipsync_share` hybrid cutaway control), `narrative` (recurring characters without lip-sync), or `visual` (100% characterless b-roll); non-lipsync styles do not require vocals or lyrics.
- **Demo Mode with no GPU or API keys.** A built-in synthetic ComfyUI provider and rule-based director run the full pipeline locally, so you can try everything in minutes.
- **Live Mode.** Point a project at any ComfyUI server (local, AWS, Vast.ai, Lambda, CoreWeave, RunPod, etc.) and any LLM provider (Ollama `gemma3:12b` by default, or Anthropic, OpenAI, Gemini, or any OpenAI-compatible server), with selectable MediaPipe or neural StableSyncNet lip-sync QC.
- **AI Co-Director.** Ask about any shot or mix chapter. With a vision-capable LLM it looks at the generated still and sampled video frames, then offers one-click prompt fixes. It stays on topic and only helps with music video work.
- **Automated QC.** `mvdirector` scores every still and clip (dimensions, sharpness, duration, temporal stability, lip-sync) before you review it.
- **Voice dictation** for style and direction notes (Web Speech API in Chromium browsers).
- **Single-user, no sign-in.** Open the app and start working. There is no authentication, so keep it on your own machine or behind a VPN or authenticating proxy (see [SECURITY.md](SECURITY.md)).

## How it fits together

```mermaid
flowchart LR
    UI["frontend/\nReact + Vite SPA"] -- "REST /api/*" --> API["backend/\nFastAPI + SQLite"]
    API --> MVD["mvdirector\n(analyze, plan, generate, QC, assemble)"]
    MVD -- "Demo Mode" --> Demo["Built-in synthetic provider"]
    MVD -- "Live Mode" --> Comfy["Your ComfyUI server"]
    MVD -- "Live Mode" --> LLM["Your LLM provider"]
```

| Directory | What it is |
| --- | --- |
| [`backend/`](backend/README.md) | FastAPI service: project state (SQLite), stage gates, studio settings, Autopilot, Shorts, Audio Polish, WeaveShift Audio Mix API, and the AI Co-Director. Wraps `mvdirector.api` and `weaveshift`. |
| [`frontend/`](frontend/README.md) | React 18 + TypeScript + Vite + Tailwind CSS single-page studio (Music Video + Audio Mix workspaces). |
| [`docs/`](docs/) | Getting started (cloudless Demo, cloudless Local GPU + Ollama, and Cloud Live Mode), [hardware requirements](docs/hardware.md), configuration, architecture, and enterprise extension guides. |

The two apps are deliberately separate so they can be developed, tested, and deployed independently.

---

## Quick Start (Docker)

The multi-stage [`Dockerfile`](Dockerfile) bundles the React UI, FastAPI backend, `mvdirector`, and FFmpeg into a single container on port `8000` (single-user mode, no sign-in required):

```bash
docker build -t songfilm .
docker run --rm -p 127.0.0.1:8000:8000 -v songfilm-data:/data songfilm
```

Publishing on `127.0.0.1` keeps the unauthenticated app off your network. Open **`http://localhost:8000`** in your browser. Project workspaces and the SQLite database persist in the `songfilm-data` volume (`/data`). See the [Getting Started Guide](docs/getting-started.md#option-b-single-container-docker-setup) for passing live ComfyUI / LLM environment variables or overriding `MVDIRECTOR_SPEC` / `WEAVESHIFT_SPEC`.

---

## Quick start (Demo Mode)

### Prerequisites

| Tool | Version | Notes |
| --- | --- | --- |
| Python | 3.11+ | 3.12 or 3.13 recommended (`winget install Python.Python.3.12` on Windows) |
| Node.js + npm | 20+ | `winget install OpenJS.NodeJS.LTS` on Windows |
| ffmpeg + ffprobe | any recent | `brew install ffmpeg` (macOS), `sudo apt-get install ffmpeg` (Debian/Ubuntu), or `winget install Gyan.FFmpeg` (Windows) |
| git | | `mvdirector` is installed from source (`winget install Git.Git` on Windows) |

*(On Windows, restart your terminal after installing with `winget` so `py`, `node`, `ffmpeg`, and `git` are on your `PATH`.)*

### 1. Clone the repositories side by side

`mvdirector` and `weaveshift` are not yet published on PyPI, so install them from sibling checkouts:

```bash
git clone https://github.com/songfilm-ai/songfilm.git
git clone https://github.com/songfilm-ai/mvdirector.git          # checkout a stable v2.x tag >=2.17.0 (or --branch latest)
git clone --branch v1.1.0 https://github.com/songfilm-ai/weaveshift.git   # the weaveshift release SongFilm pins
```

```text
your-workspace/
├── mvdirector/
├── weaveshift/
└── songfilm/
```

### 2. Start the backend (`http://127.0.0.1:8000`)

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

Check `http://127.0.0.1:8000/api/health`. The interactive API docs are at `http://127.0.0.1:8000/docs`.

### 3. Start the frontend (`http://localhost:5173`)

In a second terminal:

```bash
cd songfilm/frontend
npm install
npm run dev
```

Open `http://localhost:5173`, create a project, and click **Try a sample song** to run the whole pipeline on a synthesized 120 BPM track.

For a full walkthrough—including **Cloudless Full Local Mode** (local Ollama + local ComfyUI / Apple Silicon GGUF) and **Cloud / Live Mode** (cloud LLMs + RunPod/Vast.ai/LAN GPUs)—see the **[Getting Started Guide](docs/getting-started.md)**. To size a GPU or pick a cloud instance, see **[Hardware Requirements](docs/hardware.md)**.

---

## Configuration

Nothing machine-specific is hardcoded. Ports, the API proxy target, storage location, secrets, CORS origins, upload limits, and ComfyUI/LLM endpoints all come from environment variables, and every one of them is optional for Demo Mode. Templates are in [`backend/.env.example`](backend/.env.example) and [`frontend/.env.example`](frontend/.env.example). The full reference is in **[docs/configuration.md](docs/configuration.md)**.

## Documentation

- **[Getting Started](docs/getting-started.md):** installation, the six-step walkthrough, the AI Co-Director, and Live Mode.
- **[Configuration Reference](docs/configuration.md):** every environment variable, per-project defaults, and deployment notes.
- **[Architecture & System Design](docs/architecture-and-design.md):** system boundaries, the dual-layer state model (SQLite + `mvdirector` workspace), the stage state machine, and the security model.
- **[Enterprise & Multi-Tenant Extension Seams](docs/enterprise-extensions.md):** pluggable backend protocols (`SongFilmExtensions`) and frontend composition hooks (`configureApiClient`, `StudioConfig`) for wrapping SongFilm in a private hosted product without forking.
- **[Backend Guide](backend/README.md)** and **[Frontend Guide](frontend/README.md):** module maps and developer commands.

## Development

```bash
# Backend: tests, lint, format, types, and OSS boundary checks (on Windows PowerShell, use .\.venv\Scripts\...)
cd backend
.venv/bin/pytest -n auto
.venv/bin/ruff check . ../scripts
.venv/bin/ruff format --check . ../scripts
.venv/bin/mypy && .venv/bin/mypy ../scripts
cd ..
python3 scripts/check_oss_model_agnostic.py
python3 scripts/check_prompt_writers.py

# Frontend: types, unit tests, and production build (same on macOS, Linux, and Windows)
cd frontend
npm run typecheck
npm test
npm run build
```

CI runs the same checks on every pull request via GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)), plus a nightly real-audio DSP suite ([`.github/workflows/nightly-real-audio.yml`](.github/workflows/nightly-real-audio.yml)).

## Contributing

Contributions are welcome. Read [`CONTRIBUTING.md`](CONTRIBUTING.md) for setup, conventions, and the pull request checklist. Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

Bugs in the generation engine itself (planning, ComfyUI bindings, QC, assembly) usually belong in [`mvdirector`](https://github.com/songfilm-ai/mvdirector/issues).

## Security

Please do **not** open public issues for vulnerabilities. See [`SECURITY.md`](SECURITY.md) for how to report them privately.

## License

SongFilm is licensed under the [Mozilla Public License 2.0](LICENSE). You can use it in commercial and closed-source products. If you modify an MPL-covered file and distribute the result, you must make that file's source available under the MPL.

The underlying [`mvdirector`](https://github.com/songfilm-ai/mvdirector) engine is also licensed under the Mozilla Public License 2.0. Models and ComfyUI workflows you connect in Live Mode have their own licenses; check that they allow your intended use, especially for commercial work.

## Acknowledgments

- [`mvdirector`](https://github.com/songfilm-ai/mvdirector), the music video engine underneath SongFilm (MPL-2.0).
- [`weaveshift`](https://github.com/songfilm-ai/weaveshift), the continuous audio mix and cue-sheet engine by Sherwin Lu (MIT).
- [ComfyUI](https://github.com/Comfy-Org/ComfyUI) for image and video generation.
- [FastAPI](https://fastapi.tiangolo.com/), [React](https://react.dev/), [Vite](https://vite.dev/), [Tailwind CSS](https://tailwindcss.com/), and [Lucide](https://lucide.dev/).
