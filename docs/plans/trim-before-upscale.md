# Plan: upscale only the frames the cut uses (trim before upscale)

Status: **core shipped in `mvdirector`; SongFilm UI toggle not yet exposed.** Implemented in
`mvdirector` under `upscale.trim_handles` (default `false`) and `upscale.trim_margin_frames`
(default `3`) with `UpscaleWindow` / `played_window` / `plan_upscale_windows` / `media.with_window`,
extended to support `assembly_intercut`, `multi_take_coverage`, `xfade`, and cross-FPS (`i2v_fps`)
clips, plus mandatory slice-before-VSR on multi-take coverage and intercut shots (`mvdirector`
`v2.18.0`). SongFilm has not yet surfaced `upscale.trim_handles` in `PipelineSettings` or
**Settings → Advanced**. The historical design proposal below is retained for context.

## Goal

Every clip is generated longer than the shot it serves, and the upscaler is paid per frame. Cut each
clip down to the frames the final edit actually plays (plus a small safety margin) before it is
uploaded for upscaling, and make assembly read the trimmed result correctly.

## Why, with numbers

Measured on a 71-shot sample project (24 fps, `handle_seconds: 0.25`, `frame_multiple: 8`):

| | frames |
|---|---|
| Frames upscaled today (whole clips) | 6,319 |
| Frames the hard-cut edit plays | 5,242 |
| Never used (handles + rounding up to `8n+1`) | 1,077 (17%) |

Upscale cost at a 1080p output is about **1.9 s per frame** (193 to 208 s for 103 to 105 frames on an
RTX 6000 Ada in the benchmarked VSR workflow). That assumes cost is linear in frames, which has **not** been
measured on short clips; every benchmark clip was 103 to 105 frames. Check this first (see Day 1).

Realistic saving once a safety margin is kept (see "Edge artifacts"):

| margin per side | frames kept | saving | time at 1.9 s/frame |
|---|---|---|---|
| none | 5,242 | 17.0% | 3.3 h to 2.8 h |
| 2 frames | 5,526 | 12.6% | 3.3 h to 2.9 h |
| 4 frames | 5,810 | 8.1% | 3.3 h to 3.0 h |

The benchmarked causal VSR model also adds a fixed 4 frames per clip internally ("Extended sequence 105 -> 109", then removes
2 at each end), so shorter clips pay a slightly larger relative overhead.

## Is it worth it?

It saves about 0.3 to 0.5 hours on a 3.3 hour render, and it touches the assembler, which is the
riskiest code in the pipeline. Do it **after** resume ([README](README.md), already built) has
removed the re-render cost, and only if the full render time still hurts. A cheaper way to get a
similar win is cutting upscale work per shot (for example upscaling b-roll with a lighter method),
which is a product decision rather than an engineering one.

## How assembly plays a clip today

All in `mvdirector/src/mvdirector/assemble.py` (function names are stable; line numbers drift).

- `clip_timing(shot, video, still, sync_delay_compensation)` returns a `ClipTiming`:
  `in_point = max(0, head_handle + delay)` seconds, `sync_delay` (lip-sync delay for LIPSYNC shots or
  the take's `optimal_in_offset`, clamped to the handles), and `drop_first_frame` (CONTINUE shots
  that reuse the previous clip's last frame). The class docstring calls it "the single source of
  truth shared with the runner"; keep it that way.
- `plan_clips()` builds a `ClipPlan` per shot: `frames` (from `frame_counts`, the timeline frames for
  the shot), `head_handle`, `tail_handle = audio_slice.end - shot.end`, `sync_delay`,
  `drop_first_frame`. It substitutes `shot.video.upscaled_path` for the draft clip when
  `upscaled_from_attempt` matches the selected take.
- The ffmpeg command (search for `effective_ss`) seeks `-ss max(0, head_handle + sync_delay)`, conforms
  with `fps=`, optionally `trim=start_frame=1` for `drop_first_frame`, pads with `tpad`, and takes
  exactly `plan.frames (+ extra_frames)` frames.
- Other readers of the same numbers: the color-drift step (`source_frame_index(head_handle +
  sync_delay, drop_first_frame, 0, fps, source_fps)`), the xfade overlap
  (`tail_handle - max(0, sync_delay)`), and the intercut windows
  (`_partition_intercut_windows`, `_intercut_window`: sub-clips of one source cut at moving
  `head_handle` cursors). `mix_assemble.py` also substitutes `upscaled_path`.

So a trimmed clip is only safe if every one of those readers sees consistent `head_handle` and
`tail_handle` values for it.

## Design

### 1. One function computes the window
Add to `assemble.py`, next to `clip_timing`:

```
played_window(shot, video, still, *, fps, source_fps, frames, margin_frames,
              sync_delay_compensation) -> Window(start_frame, frame_count, margin_head, margin_tail)
```

It derives the source-clip frame range from `clip_timing` and `source_frame_index` (never re-implement
the timing math), adds `1` frame when `drop_first_frame`, then widens by `margin_frames` per side,
clamped to the clip (`0 .. clip_frames`). Both the upscaler (to trim) and `plan_clips` (to read) call it.

### 2. Trim before upload
New `media.with_window(video_path, cache_dir, start_frame, frame_count)`, modeled on `media.with_size`
(added in mvdirector PR 64): cached per source and window, atomic write, source untouched. Use a
frame-accurate `trim=start_frame=N:end_frame=M,setpts=PTS-STARTPTS` re-encode (`libx264`, `-crf` about 12,
`yuv420p`). Call it in `upscale_videos` before `ensure_upload_audio_track`, after the oversize guard.

### 3. Record the window
Add `AssetState.upscaled_window: UpscaleWindow | None` (`start_frame`, `frames`, `margin_head`,
`margin_tail`, `source_fps`). **Include the window in `upscaled_key`** so a changed shot timing or
sync delay marks the result stale (resume already keys on workflow, size, fps, seed, take). Update
`reset()` to clear it, regenerate `schemas/manifest.schema.json` (`mvd schema schemas`), and note in the
changelog that older mvdirector cannot read the new manifest.

### 4. Teach assembly about a trimmed clip
In `plan_clips`, when the upscaled clip is used **and** `upscaled_window` is set, rewrite the plan so
the unchanged readers keep working:

- `head_handle := margin_head_seconds - sync_delay`, so `effective_ss = head_handle + sync_delay =
  margin_head_seconds` inside the trimmed clip.
- `tail_handle := margin_tail_seconds` (the xfade code subtracts `max(0, sync_delay)` itself).
- `drop_first_frame` unchanged: the window already includes that extra frame.

Apply the same rewrite in `mix_assemble.py`, or skip trimming for mix mode (simpler; do this first).

### 5. Config and guards *(shipped in `mvdirector` under `upscale.trim_handles` / `upscale.trim_margin_frames`)*
- Originally proposed as `video.upscale_trim` / `video.upscale_trim_margin_frames`; shipped in
  `mvdirector` as `upscale.trim_handles: bool = False` and `upscale.trim_margin_frames: int = 3`,
  with full support for `assembly_intercut`, `multi_take_coverage`, `xfade`, and `i2v_fps` (and
  mandatory slicing for coverage/intercut shots in `v2.18.0`), while still enforcing the minimum
  frame window required by causal VSR workflows.
- Keep `draft=True` assembly untouched; it never reads upscaled clips.

### 6. SongFilm
Nothing required for `mvdirector`-configured projects (`service._run_final_render_job` already calls
`mvd_api.upscale`); add a project setting in `PipelineSettings` / **Settings → Advanced** if you
want `upscale.trim_handles` surfaced in the UI.

## Edge artifacts: why the margin matters
Causal VSR workflows stream with a temporal cache and discard frames at both ends (the benchmarked node logs "Removed the first
2 frames duplicated internally" and "Removed 2 padded frame(s) from the end"). Frames near a clip's
ends can look worse than the middle. Today the handles absorb that, because the cut plays the middle of
the clip. Trimming exactly to the played frames would put the weakest frames on screen. Check this with
the Day 1 experiment and pick the margin from what you see, not from this document.

## Tests to write

1. **Window math** (pure): for a grid of `head_handle`, `sync_delay` (negative, zero, positive, clamped),
   `drop_first_frame`, `frames`, `fps`, `source_fps`, assert the frames played from the trimmed window
   equal the frames played from the original clip. Reuse `ClipTiming.source_frame` as the oracle.
2. **Golden assembly**: generate a clip with a burned-in frame counter (`ffmpeg -f lavfi -i testsrc2`
   with `drawtext=%{n}`), run the upscale with a stub client that returns its input, assemble with and
   without `upscale_trim`, and assert the output frames are identical.
3. Guards: intercut on, transitions, `i2v_fps`, short window, near-whole window all leave the clip
   untrimmed and the key unchanged apart from the window field.
4. Key: changing the shot timing or the take's sync delay marks the result stale; unchanged does not.
5. Manifest: schema test passes; an old manifest (no field) loads; `reset()` clears the window.

## Rollout
Flag default off, so merging changes nothing. Turn it on for one project, compare against a full
upscale (below), then decide on a default. Because the window is part of the key, switching the flag
only redoes the clips it changes.

## Day 1 checklist
1. Time a 65-frame and a 113-frame clip at the same settings to confirm cost is linear in frames. If it
   is not, the saving above is wrong; stop and re-estimate.
2. Upscale one shot twice, whole clip and trimmed with margins 0, 2, 4, and compare the first and last
   8 frames of the played range (PSNR/SSIM against the whole-clip result, and by eye at the cut).
3. Decide the default margin and whether transitions are in scope for v1.
4. Implement `played_window` and its tests first (no ffmpeg), then `media.with_window`, then the
   manifest field and key, then the `plan_clips` rewrite, then the golden test.

## Risks
- Off-by-one in the head rewrite shows up as a one-frame shift in lip-sync shots. The golden test is
  the guard; run it on a LIPSYNC shot with a non-zero `sync_delay`.
- Re-encoding the trimmed input adds a generation of compression before VSR upscaling. Use a high-quality
  setting; it is a draft-quality clip anyway.
- Any new reader of `head_handle` added to assembly later must go through the rewritten plan.
