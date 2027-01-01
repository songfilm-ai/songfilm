# Hardware Requirements

SongFilm is split across up to three machines, and each has different needs:

1. **The studio machine** runs SongFilm (FastAPI backend + React UI) and `mvdirector`. It does audio analysis, stem separation, lyric alignment, quality checks and final assembly with FFmpeg. It does **not** need a GPU.
2. **The GPU machine** runs ComfyUI, which renders every image, video clip and upscale. This is where almost all the hardware cost is. It can be the same computer as the studio machine, a PC on your network, or a cloud GPU (RunPod, Vast.ai, Lambda, …).
3. **The LLM** plans shots and runs vision checks. A cloud API (Claude, OpenAI, Gemini) needs no hardware. A local Ollama model needs RAM or VRAM, and shares it with ComfyUI if both run on one machine.

Demo Mode uses none of the GPU or LLM hardware: any computer that runs Python 3.11+ (3.12 or 3.13 recommended) and Node.js 20 can try the whole pipeline with synthetic output.

> [!NOTE]
> SongFilm and `mvdirector` are model-agnostic: the GPU requirements depend entirely on the ComfyUI workflows you choose. Paid ComfyUI Partner/API nodes move the rendering to the vendor, and the GPU machine can then be a CPU-only ComfyUI.

---

## GPU machine (ComfyUI)

Size the GPU machine for the largest workflow you run. Weight files on disk are a lower bound: peak VRAM is higher, because activations and the VAE decode add to it.

| Tier | GPU machine | What to expect |
| --- | --- | --- |
| **Minimum** | 24 GB VRAM, 64 GB system RAM, 200 GB free SSD — or Apple Silicon with 36 GB+ unified memory using the [local GGUF adapter](getting-started.md#step-43--apple-silicon--low-vram-setup-optional) | Draft-resolution renders. Large video models are offloaded to system RAM or quantized, so clips are slow. |
| **Recommended** | 48 GB VRAM, 64 GB system RAM, 300 GB free NVMe SSD | A large video model and its text encoder fit together at int8 / fp8 with room for the VAE decode, so nothing is offloaded. |
| **Ideal** | 80–96 GB VRAM, 128 GB system RAM, 500 GB+ NVMe SSD | Image and video models stay loaded together, a local LLM fits on the same GPU, and there is headroom for larger upscales. |

- SongFilm sends ComfyUI's `/free` between the still and video phases, so image and video models never need to be loaded at the same time. Clicking **Auto-Optimize for Setup** in Settings suggests and applies a free-VRAM guard (`min_free_vram_gb`).
- Describe each workflow's limits (size grid, frame rule, audio offset, VRAM class) in its bindings `profile` block; SongFilm applies the declared size grid and lip-sync audio offset automatically.
- **Use an SSD.** Loading tens of GB of weights from a spinning disk or a slow network volume can take longer than rendering the clip.
- **Apple Silicon:** run ComfyUI and Ollama natively on macOS (Docker on a Mac cannot reach the Apple GPU). Expect renders to be several times slower than on a 48 GB NVIDIA card; a Mac is good for drafts and stills, and a cloud GPU for final renders. Some custom nodes (for example CUDA-only upscalers) do not run on a Mac.

---

## Studio machine (SongFilm + mvdirector)

The studio machine runs on macOS, Linux or Windows, on any modern 64-bit CPU. The work it does on the CPU:

| Task | Library | Notes |
| --- | --- | --- |
| Stem separation | Demucs | The heaviest CPU job, a few minutes per song on CPU. Set `SONGFILM_STEM_DEVICE=cuda` or `mps` to use a GPU. Skipped if you upload your own stems. |
| Lyric alignment | faster-whisper (`large-v3-turbo`) | Runs once per song; about 1.5 GB of weights in the Hugging Face cache. |
| Lip-sync and face checks | SyncNet (CPU PyTorch) and MediaPipe | Runs on every rendered clip. Build the Docker image with `SYNCNET=0` for a smaller image without PyTorch. |
| Assembly, Shorts, Audio Polish | FFmpeg | Short bursts at the end of a run. |

- **RAM:** 8 GB works, 16 GB is comfortable (Demucs and Whisper are the peaks).
- **Disk:** about 5 GB for the code, Python environment and audio models (see [Install size](#install-size)), plus about 5 GB free per song project (see [Per project](#per-project)).
- **Network:** with a remote GPU, every reference image and clip moves over the network. Turn on **Deduplicate Reference Uploads** so sheets and plates are sent once.

---

## Local LLM (Ollama)

A cloud LLM needs nothing here. For a local model, the LLM must support vision, because quality checks look at the rendered images.

| Model | Download | Fits on |
| --- | --- | --- |
| `gemma3:12b` *(default)* | ~8 GB | Machines with 32 GB+ RAM or VRAM in total |
| `qwen2.5vl:7b` | ~6 GB | 16–24 GB laptops; also lower `llm.shots_per_request` to 5–10 |

When Ollama and ComfyUI run on the same machine, SongFilm evicts the Ollama model on LLM→ComfyUI transitions and frees ComfyUI's VRAM lazily when switching back to the local LLM, so the two take turns. That keeps both working on one GPU, at the cost of reloading the models between steps. Run only one large model in Ollama at a time: a second large model left loaded makes vision checks time out.

---

## Install size

### Studio machine

| Item | Size | |
| --- | --- | --- |
| SongFilm backend Python environment (includes `mvdirector`, `weaveshift`, PyTorch) | 1.7 GB | measured (macOS) |
| Frontend `node_modules` (only needed to build or develop the UI) | 0.13 GB | measured |
| SyncNet lip-sync check weights (`~/.cache/mvdirector/syncnet`) | 1.5 GB | measured |
| MediaPipe face models (`~/.cache/mvdirector/mediapipe`) | 0.01 GB | measured |
| faster-whisper `large-v3-turbo` (Hugging Face cache) | ~1.6 GB | estimate |
| Demucs stem separation weights | ~0.3 GB | estimate |
| **Total before projects** | **~5 GB** | |
| Each project | see [Per project](#per-project) | |

The default Docker image bundles the Python environment, FFmpeg, and CPU PyTorch (`SYNCNET=1`), and downloads SyncNet and MediaPipe weights on first use into `~/.cache/mvdirector/` inside the container (set `MVD_SYNCNET_CACHE_DIR` / `MVD_MEDIAPIPE_CACHE_DIR` under `/data` to persist them across container recreations). It does **not** install the optional `mvdirector[stems]` (Demucs) or `mvdirector[align]` (`faster-whisper`) extras by default; install those extras explicitly if you need in-container stem separation or transcription.

### Local LLM (only if you use Ollama)

| Model | Size | |
| --- | --- | --- |
| `gemma3:12b` | 8.2 GB | measured |
| `qwen2.5vl:7b` | ~6 GB | estimate |

### Per project

Projects live on the studio machine under `<SONGFILM_DATA_DIR>/projects/`. Measured on finished 3–4 minute songs rendered at 1280×704 (70-odd shots, with every retry kept):

| Part of a project | Size | Notes |
| --- | --- | --- |
| Audio inputs | ~100 MB for a mix plus separated vocals; ~580 MB with a 10-stem WAV pack | Stems are the largest single item in most projects. |
| Character sheets, set plates, props | 60–80 MB | |
| Stills | ~210 MB | About 1–2 MB per still, including rejected attempts. |
| Video clips | 290–370 MB | About 1.5–2 MB per 720p take; these runs kept 180–270 takes. |
| Audio slices for lip-sync | ~50 MB | |
| Final video | 100–170 MB per 720p export; ~230 MB for a draft cut | Each export you keep adds another file. |
| Shorts | ~9 MB each | |
| **Typical finished song** | **1.3–1.4 GB** | measured |
| Long-form mix (`mode: mix`) | ~2.2 GB measured on one mix | Cached loop segments add ~0.7 GB. |

Things that make a project bigger:

- **Upscaled clips.** A 2× upscale has four times the pixels, so expect each upscaled clip, and the final export built from them, to be several times larger than the 720p version (not yet measured).
- **Retries.** Every rejected still and clip stays on disk until you run `mvd clean` (Storage Cleanup in the UI).
- **The render cache** (`comfy.cache_enabled`, off by default) keeps a copy of each render under `<project>/.comfy_cache`.
- **Assembly** writes trimmed copies of the clips before joining them, so it briefly needs about as much free space again as the final video.

**Plan on 5 GB free per song** to cover upscales, retries and a few exports, and **10 GB per long-form mix**. A 50 GB data volume holds about ten finished songs.

On the GPU machine, ComfyUI also keeps its own copy of every uploaded reference and every rendered output in its `input/` and `output/` folders. These are not cleaned up automatically, so clear them now and then, especially on a cloud volume you pay for by the gigabyte.

---

## Example setups

| Setup | Studio machine | GPU | LLM |
| --- | --- | --- | --- |
| **Try it out** | Any laptop | None (Demo Mode) | None (built-in) |
| **Laptop + cloud** *(most common)* | Any laptop with 16 GB RAM | Rented 48 GB GPU on RunPod, Vast.ai or Lambda | Claude, OpenAI or Gemini |
| **Home workstation** | Same PC | 24 GB GPU + 64 GB RAM, or a 48 GB GPU | Ollama or a cloud LLM |
| **Fully offline Mac** | MacBook Pro / Mac Studio, 64 GB+ | Same Mac, local GGUF adapter | Ollama |
| **Single cloud VM** | Same VM | 80 GB GPU with 128 GB RAM | Ollama on the same GPU |
