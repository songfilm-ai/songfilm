# Hardware Requirements

SongFilm is split across up to three machines, and each has different needs:

1. **The studio machine** runs SongFilm (FastAPI backend + React UI) and `mvdirector`. It does audio analysis, stem separation, lyric alignment, quality checks and final assembly with FFmpeg. It does **not** need a GPU.
2. **The GPU machine** runs ComfyUI, which renders every image, video clip and upscale. This is where almost all the hardware cost is. It can be the same computer as the studio machine, a PC on your network, or a cloud GPU (RunPod, Vast.ai, Lambda, …).
3. **The LLM** plans shots and runs vision checks. A cloud API (Claude, OpenAI, Gemini) needs no hardware. A local Ollama model needs RAM or VRAM, and shares it with ComfyUI if both run on one machine.

Demo Mode uses none of the GPU or LLM hardware: any computer that runs Python 3.12 and Node.js 20 can try the whole pipeline with synthetic output.

> [!NOTE]
> The numbers below come from the workflows shipped in [`backend/data/workflows/`](../backend/data/workflows/) and from production runs on an NVIDIA RTX 6000 Ada (48 GB). `mvdirector` itself works with any ComfyUI model, so a lighter or heavier workflow set changes the GPU requirements. Paid ComfyUI API nodes (Kling, Seedance, Nano Banana, …) move the rendering to the vendor, and the GPU machine can then be a CPU-only ComfyUI.

---

## Summary

| Tier | GPU machine (ComfyUI) | Studio machine (SongFilm) | What you get |
| --- | --- | --- | --- |
| **Minimum** | NVIDIA 24 GB VRAM (RTX 3090 / 4090, L4, RTX A5000), 64 GB system RAM, 200 GB free SSD — **or** Apple Silicon with 36 GB unified memory using the [GGUF adapter](getting-started.md#step-43--apple-silicon--low-vram-mac-setup-optional) | 4 CPU cores, 8 GB RAM, 20 GB free disk | Draft-resolution renders. Video models are partly offloaded to system RAM or quantized to Q4, so clips are slow. FlashVSR upscaling does not run on a Mac. |
| **Recommended** | NVIDIA 48 GB VRAM (RTX 6000 Ada, L40S, RTX A6000), 64 GB system RAM, 300 GB free NVMe SSD | 8 CPU cores, 16 GB RAM, 50 GB free SSD | Every shipped workflow at 720p with int8 / fp8 weights and no offloading. This is the setup SongFilm is tested on. |
| **Ideal** | NVIDIA 80–96 GB VRAM (A100 / H100 80 GB, H200, RTX PRO 6000 Blackwell), 128 GB system RAM, 500 GB+ NVMe SSD | 8+ cores with a CUDA GPU or Apple Silicon (for faster stem separation), 32 GB RAM, 100 GB+ SSD | Image and video models stay loaded together, a local LLM fits on the same GPU, and there is headroom for larger upscales. |

The studio machine figures assume a cloud LLM. Add the local LLM requirements below if you run Ollama.

---

## GPU machine (ComfyUI)

### What the shipped workflows load

Sizes are the weight files on disk. Peak VRAM is higher, because activations and the VAE decode add to it.

| Workflow | Stage | Main models | Weights on disk |
| --- | --- | --- | --- |
| `qwen_t2i`, `qwen_edit_still` | Character sheets, set plates, props, stills | Qwen-Image 2.1 int8 (~7 GB) + Qwen 3.5 9B prompt encoder int8 (~9 GB) + Qwen3-VL 8B int8 (~9 GB) + VAE | ~26 GB per graph (~34 GB for both encoder variants) |
| `ltx_i2v` | Video clips (non-singing) | LTX-2.5 22B distilled int8 + Gemma 4 12B text encoder int8 + Gemma 4 E2B + video/audio VAEs + 2× latent upscaler | ~40 GB |
| `ltx_lipsync` | Singing clips | LTX-2.3 22B dev fp8 (27 GB) + distilled LoRA (2.6 GB) + Gemma 3 12B fp4 (8.8 GB) + 2× latent upscaler | ~40 GB |
| `infinitetalk_lipsync` *(alternative)* | Singing clips | Wan 2.1 I2V 14B fp8 + UMT5-XXL fp8 + LightX2V LoRA + InfiniteTalk | ~25 GB |
| `flashvsr_upscale` | Final upscale | FlashVSR 1.1 (CUDA only: needs the SpargeAttn kernel) | a few GB |

**Why 48 GB is the recommended tier:** a 22B video transformer at int8 / fp8 is about 22–27 GB by itself, and the text encoder adds 9–13 GB. On 48 GB both fit with room for the VAE decode, so nothing is offloaded. On 24 GB, ComfyUI swaps parts of the model to system RAM on every clip, which works but is much slower and needs plenty of system RAM. The Q4 GGUF adapter (`SONGFILM_LOCAL_LTX_GGUF=true`) brings LTX's peak from about 40–48 GB down to about 18–22 GB, at some cost in quality, and caps clip resolution at `SONGFILM_LOCAL_LTX_MAX_EDGE` (768 px by default). When rendering local LTX-2.5 GGUF singing clips, keep singing shots in `close_up` or `medium_close` framing (`planning.lipsync_widest_framing`); wider `medium` shots leave too few pixels on the mouth at Q4 quantization and tend to fuse teeth during lip-sync.

**Lighter optional local workflows:**
- **Stills (`MOSS-Image Turbo`):** fits in ~8 GB VRAM, making it a practical local alternative when Qwen-Image 2.1's ~26 GB footprint is too large for an 8–16 GB GPU or smaller unified-memory machine.
- **Upscaling (`Relay VSR 2×`):** optional local 2× video upscaler with lower VRAM and host-RAM pressure than FlashVSR; cap clip chunks with `max_chunk_seconds: 10` so long takes stay within VRAM limits.

SongFilm already sends ComfyUI's `/free` between the still and video phases, so image and video models never need to be loaded at the same time. A free-VRAM guard (`min_free_vram_gb`) is suggested automatically from the probed card size.

### System RAM

Plan for **64 GB**. FlashVSR upscaling peaked at about 26–38 GB of host RAM per clip in testing, and ComfyUI's model offloading on 24 GB cards also uses system RAM. Cloud and serverless workers with 32 GB or less can run out of memory during upscaling.

### Disk

See [Install size](#install-size) for the full breakdown. In short: about 80 GB for the default image and video models, about 150 GB for every shipped workflow, and 200–300 GB free to leave room for model updates.

**Use an SSD.** Loading 25–40 GB of weights from a spinning disk or a slow network volume can take longer than rendering the clip.

### Measured speed

FlashVSR upscaling on an RTX 6000 Ada, 105-frame clips (about 4.4 s at 24 fps):

| Clip | Upscale factor | Time |
| --- | --- | --- |
| 576×320 draft | 4.0× | ~200 s warm, ~250 s cold |
| 576×320 draft | 3.4× | ~193 s |
| 1280×704 | 2.0× | ~294 s |
| 1280×704 | 1.55× | ~193 s |

From these per-clip times, upscaling a whole 71-shot video one clip at a time is estimated at about **4 hours** (a full upscale run has not been measured yet). At 4.0× on a 1280×704 clip the run exceeded 21 minutes, so keep final upscales at 2× or below. The upscale factor changes the time far less than the input resolution does.

### Apple Silicon

Run ComfyUI and Ollama natively on macOS: Docker on a Mac cannot reach the Apple GPU.

- **16 GB** unified memory runs the SongFilm studio machine comfortably and can handle lightweight local stills (such as `MOSS-Image Turbo`), but does not fit local 22B LTX video models — pair a 16 GB Mac with a cloud GPU for video clips and upscaling.
- **36 GB** unified memory is the floor for local video, and only with the GGUF adapter. Stills with Qwen-Image fit comfortably.
- **64 GB+** (M-series Max) is a better fit, and **128 GB+** (Max / Ultra) can keep the int8 weights without GGUF.
- Expect renders to be several times slower than on a 48 GB NVIDIA card. A Mac is good for drafts and stills; for final renders, point SongFilm at a cloud GPU (see [Cloud / Live Mode](getting-started.md#5-running-cloud--live-mode-laptop-app--real-cloud-llm--cloud-gpu)).
- FlashVSR upscaling needs CUDA and does not run on a Mac.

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

When Ollama and ComfyUI run on the same machine, SongFilm unloads the Ollama model before each ComfyUI job and frees ComfyUI's VRAM afterwards, so the two take turns. That keeps both working on one GPU, at the cost of reloading the models between steps. Run only one large model in Ollama at a time: a second large model left loaded makes vision checks time out.

---

## Install size

Sizes marked *measured* come from a working install; the rest are estimates from the published weight files. Python environments are larger on Linux with CUDA PyTorch than on macOS.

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

The Docker image bundles the Python environment, FFmpeg and CPU PyTorch; the Whisper, SyncNet and Demucs weights download on first use into the `/data` volume or user cache.

### Local LLM (only if you use Ollama)

| Model | Size | |
| --- | --- | --- |
| `gemma3:12b` | 8.2 GB | measured |
| `qwen2.5vl:7b` | ~6 GB | estimate |

### GPU machine

| Item | Size | |
| --- | --- | --- |
| ComfyUI + its Python environment | 2 GB on macOS (measured); ~6–8 GB on Linux with CUDA PyTorch | |
| Custom nodes (GGUF, video helpers, FlashVSR + SpargeAttn, Wan / InfiniteTalk wrapper) | ~1–3 GB | estimate |
| **Qwen-Image 2.1** stills and sheets (`qwen_t2i` + `qwen_edit_still`): UNet 6.8 GB, two prompt encoders 8.8 GB each, Qwen3-VL 8.7 GB, VAE 0.6 GB | **~34 GB** | measured |
| **LTX-2.3** singing clips (`ltx_lipsync`): checkpoint 27 GB, distilled LoRA 2.6 GB, Gemma 3 text encoder 8.8 GB + LoRA 0.6 GB, upscaler 0.95 GB | **~40 GB** | measured |
| **LTX-2.5** non-singing clips (`ltx_i2v`): 22B int8 transformer, Gemma 4 12B + E2B encoders, video/audio VAEs, upscaler | ~40 GB | estimate |
| **Wan 2.1 + InfiniteTalk** (`infinitetalk_lipsync`, alternative to LTX-2.3 for singing) | ~25 GB | estimate |
| **FlashVSR 1.1** upscaling (`flashvsr_upscale`) | ~3 GB | estimate |
| LTX-2.5 Q4 GGUF weights (only for the Mac / low-VRAM adapter) | ~20 GB | estimate |

| Model set | Approximate total, including ComfyUI |
| --- | --- |
| Stills + singing clips (Qwen + LTX-2.3) | ~80 GB (a working install here is 78 GB) |
| Default set: Qwen + both LTX variants + FlashVSR | ~125 GB |
| Every shipped workflow, including Wan / InfiniteTalk | ~150 GB |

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

### Totals

Downloads can need extra room while they are in progress, and a single cloud VM that also runs Ollama and the studio adds the two smaller tables above. Plan on **200 GB free** as a minimum and **300 GB+** if you will try other models. On RunPod and similar hosts, put the models on a persistent network volume so they are not downloaded again for every pod.

---

## Example setups

| Setup | Studio machine | GPU | LLM |
| --- | --- | --- | --- |
| **Try it out** | Any laptop | None (Demo Mode) | None (built-in) |
| **Laptop + cloud** *(most common)* | Any laptop with 16 GB RAM | Rented 48 GB GPU (RTX 6000 Ada / L40S) on RunPod, Vast.ai or Lambda | Claude, OpenAI or Gemini |
| **Home workstation** | Same PC | RTX 4090 24 GB + 64 GB RAM, or RTX 6000 Ada 48 GB | Ollama `gemma3:12b` or a cloud LLM |
| **Fully offline Mac** | MacBook Pro / Mac Studio, 64 GB+ | Same Mac, GGUF adapter | Ollama `qwen2.5vl:7b` or `gemma3:12b` |
| **Single cloud VM** | Same VM | A100 80 GB / H100 80 GB with 128 GB RAM | Ollama on the same GPU |
