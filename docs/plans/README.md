# Upscale efficiency plans

How to make the draft-to-1080p upscale cheaper and more predictable. Written after benchmarking a
sample video super-resolution (VSR) workflow graph on a ~70-shot project.

## What the measurements said

- A 105-frame clip takes about **190 to 210 s** to upscale to 1080p on an RTX 6000 Ada, about **1.9 s per
  frame**, almost regardless of the draft size or the upscale multiplier (3.4x versus 4.0x differed by
  7%; the sampling modes were no faster). A whole 71-shot render is about **3.3 to 4 hours** serial.
- Cost follows the **output** frame size and the **number of frames**, so changing the draft resolution
  does not speed up the upscale. What helps: fewer frames, fewer redone clips, hiding the wait, more
  workers.
- 17% of the frames upscaled are never played (handles and rounding up to `8n+1`).
- Mixed-resolution leftover clips (e.g. 1280x704 clips mixed among 576x320 drafts) can take over
  21 minutes at a 4x multiplier and hit the 30-minute job limit.

## Status

| # | Change | Status |
|---|---|---|
| 1 | Don't redo finished shots (resume) | **Merged.** mvdirector PR 64, SongFilm PR 43 |
| 6 | Guard against off-size clips | **Merged.** mvdirector PR 64 |
| 2 | [Trim to the frames the cut uses](trim-before-upscale.md) | **Shipped in `mvdirector`** (`upscale.trim_handles` / `trim_margin_frames`, including intercut/coverage/xfade/cross-FPS support and mandatory slice-before-VSR in v2.18.0); optional SongFilm Settings UI toggle not yet exposed |
| 3 | [Upscale while you review](upscale-while-reviewing.md) | **Phase A shipped** (`mvdirector` `hold_project_lock=False`, wired via SongFilm's `_mvd_run_guardrail_kwargs(..., lock_free=True)`); SongFilm Phases B–E (background coordinator & UI) remain planned |
| - | Concurrent upscale across workers | **Merged.** mvdirector PR 62 (helps on serverless only) |

Ideas considered and parked: generating non-lip-sync clips at 12 fps (needs interpolation, and the
benchmarked 24 fps VSR graph hard-codes 24 fps in `CreateVideo`, so a 12 fps clip would play at
double speed), using neural VSR only on shots that need it, and exact 16:9 draft sizes (would need
a 1024x576 draft, over three times the pixels, to fix a 1.25% squish).

## Remaining work when you pick this up

1. Build SongFilm Phases B–E of the [background-upscale plan](upscale-while-reviewing.md)
   (`UpscaleCoordinator`, dedicated background progress channel in `GET /progress`, and Settings /
   Video Clips UI). Phase A (per-shot lock-free upscaling in `mvdirector`) is already shipped.
2. Optionally expose `mvdirector`'s shipped `upscale.trim_handles` / `upscale.trim_margin_frames`
   settings in SongFilm's `PipelineSettings` and **Settings → Advanced**.

## Reference numbers (for sanity checks)

| Case (RTX 6000 Ada, 105-frame clip) | Time |
|---|---|
| 576x320 at 4.0x, models loaded | 208 s |
| 576x320 at 3.4x | 193 s |
| 1280x704 at 2.0x | 294 s |
| 1280x704 at 1.55x | 193 s |
| 1280x704 at 4.0x (the stall) | over 1,260 s, hit the 1,800 s limit |

Note when benchmarking: ComfyUI returns an identical graph and seed from cache in about 8 seconds, so
change the seed between timed runs.
