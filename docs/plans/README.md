# Upscale efficiency plans

How to make the draft-to-1080p upscale cheaper and more predictable. Written after benchmarking the
Stock FlashVSR graph on a sample ~70-shot project.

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
| 2 | [Trim to the frames the cut uses](trim-before-upscale.md) | Planned; modest payoff (8 to 12%) |
| 3 | [Upscale while you review](upscale-while-reviewing.md) | Planned; biggest win, highest risk |
| - | Concurrent upscale across workers | Merged. mvdirector PR 62 (helps on serverless only) |

Ideas considered and parked: generating non-lip-sync clips at 12 fps (needs interpolation, and the
FlashVSR graph hard-codes 24 fps in `CreateVideo`, so a 12 fps clip would play at double speed), using
FlashVSR only on shots that need it, and exact 16:9 draft sizes (would need a 1024x576 draft, over three
times the pixels, to fix a 1.25% squish).

## Suggested order when you pick this up

1. Run a real project twice and confirm the second render skips every clip (the open item in PR 43).
   mvdirector PRs 62 and 64 and SongFilm PRs 40 and 43 are merged.
2. Do Phase A of the background-upscale plan (per-shot locking in mvdirector). It is the riskiest part
   and every other phase depends on it.
3. Decide whether trim-before-upscale is still worth doing after you see real render times with resume.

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
