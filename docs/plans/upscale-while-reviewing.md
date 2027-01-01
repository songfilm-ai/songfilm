# Plan: upscale while you review (background per-shot upscale)

Status: **Phase A shipped in `mvdirector` and wired in SongFilm (`_mvd_run_guardrail_kwargs(..., lock_free=True)` -> `hold_project_lock=False`); Phases B–E
(SongFilm background coordinator & UI) not started.** Phase A (`mvdirector.api.upscale(...,
hold_project_lock=False)` with per-shot manifest merges and stale-result discard) is shipped and
already called by SongFilm's final render path; remaining estimated effort for Phases B–E is 3 to 4
days. Read [README](README.md) for what is already built.

## Goal

Today nothing is upscaled until every shot is approved and you press "Render Final". A ~70-shot
render then takes about 3.3 hours (at roughly 3.5 minutes per shot). Instead, start upscaling each shot as soon as it
is approved, in the background, so that by the time review is finished most of the work is done and the
final render is mostly assembly. The wait is hidden behind time you spend reviewing anyway.

## Prerequisites (must be merged and released first)

- **Resume** (mvdirector PR 64 plus SongFilm PR 43): upscale results carry a fingerprint
  (`AssetState.upscaled_key`), so "is this shot's upscale still valid?" has a cheap, correct answer. A
  background worker is unsafe without it: re-approving a shot with a new take, or editing the workflow,
  would otherwise leave stale clips or redo everything.
- **Oversize guard** (same PR 64), so one odd clip cannot stall the background worker for 30 minutes.
- Recommended: concurrent upscale (mvdirector PR 62) if you run on serverless.
- Recommended: the improved time-left estimate (SongFilm PR 40) for the new progress chip.

## What makes this hard (updated for current codebase)

1. ~~**mvdirector holds the project lock for the whole upscale.**~~ **Resolved (Phase A shipped):**
   `mvdirector.api.upscale(..., hold_project_lock=False)` runs ComfyUI without holding `.run.lock`
   and acquires `project.acquire_run_lock(wait_seconds=15.0)` briefly per shot (`merge_on_save=True`),
   discarding stale outputs if `selected_attempt` changed or status became `PENDING`. SongFilm
   already invokes `mvd_api.upscale` with `hold_project_lock=False` via
   `_mvd_run_guardrail_kwargs(..., lock_free=True)`.
2. ~~**`upscale_videos` loads the manifest once and saves the whole file after each shot.**~~
   **Resolved (Phase A shipped):** `merge_on_save=True` reloads the manifest under the short-wait
   lock and merges only that shot's upscale fields.
3. **SongFilm's `GET /progress` exposes one top foreground entry per project.** SongFilm now tracks
   overlapping operations via `_LIVE_PROGRESS_STACKS` and context-bound
   `_CURRENT_LIVE_PROGRESS_ENTRIES`, but `GET /progress` still returns the top `_LIVE_PROGRESS`
   entry, so Phase C still needs a separate `background` progress channel/field for background
   upscales.
4. **`@serialized` takes a per-project lock** (via `lock_provider`) around mutating operations such as
   approvals and generation. A background job must never hold it for a whole upscale; only for the short
   manifest writes.
5. **One GPU queue on the open-source setup.** ComfyUI runs prompts first in, first out. A 3.5-minute
   upscale in flight delays any regeneration you start, so review feels slower.
6. **`JobRunner` only knows `submit_final_render`** (`extensions.py`; `ThreadJobRunner` is the local
   implementation). Enterprise deployments implement their own runner and meter GPU time and
   entitlements (`allow_upscale_1080p`, `check_policy("start_final_render")`), so a new job kind needs a
   matching extension point.

## Design

### Phase A: make upscaling safe to run beside other work (`mvdirector`) — **Shipped**
Implemented via `mvdirector.api.upscale(..., hold_project_lock=False)` (instead of a separate
`upscale_shots` function), passing `merge_on_save=True` to `upscale_videos` with short-wait
per-shot locking and stale-result discard. SongFilm already passes `hold_project_lock=False` via
`_mvd_run_guardrail_kwargs(..., lock_free=True)`. Original
design notes:

- New `mvdirector.api.upscale_shots(project, shot_ids, *, comfy_provider, width, height, on_shot_done,
  max_concurrency)` that **does not hold `run_lock` across the GPU job**. Per shot:
  1. Under `project.edit_manifest()`: read the shot, decide skip/job from the key (existing logic), and
     capture `(attempt_number, source path, key)`. Release.
  2. Run the ComfyUI job with no lock held.
  3. Under `project.edit_manifest()` again: **re-read the shot and verify** the selected take is still
     `attempt_number` and its status/review is still ready. If yes, write `upscaled_path`,
     `upscaled_from_attempt`, `upscaled_key`; if not, delete the new file and write nothing (a stale
     result guard).
- Mutate only that shot's fields inside the lock; never save a manifest object loaded earlier. Keep the
  current whole-pass `upscale` for the CLI and the final render until they are migrated.
- Tests: a slow stub upscale, with approvals and take selection happening on other threads during it;
  assert no `ProjectLocked`, no lost writes (stress with many shots and random concurrent edits), and
  that a take changed mid-job is discarded.

### Phase B: a coordinator in SongFilm
A per-project in-process `UpscaleCoordinator` (new module `upscale_background.py`):

- **Triggers (enqueue a shot):** after `review_project_video` approves it, in `approve_all_videos`, and
  on re-approval with a new take. **Dequeue/invalidate:** when a shot is rejected or reset (mvdirector's
  `AssetState.reset()` already clears the upscale fields). **Resume on startup:** scan projects with the
  setting on for approved shots whose key is missing or stale.
- **Worker loop:** `max_concurrency` shots at a time (1 on the open-source single pod, the provider's
  limit on serverless), each via `upscale_shots` from Phase A, using `_comfy_provider(..., workload=
  "upscale")` and the same scoped project as the final render.
- **Setting:** per-project `upscale_while_reviewing` (default **off**). With it off, nothing changes.
- **Pause rules:** do not start a new shot while a foreground generation or render job is active for the
  project; resume when it ends. Do not preempt an upscale already running (it finishes within about 4
  minutes); show "waiting for the current upscale" instead. On serverless there is no contention, so no
  pause is needed.
- **Failure handling:** retry a shot up to 3 times with backoff; then mark it failed in project meta and
  surface it; one failed shot never stops the others. Treat a vanished or unreachable endpoint (seen in
  practice: "job failed: unknown error" when a pod disappeared) as a pause with a visible banner, not a
  retry storm.
- **Enterprise:** add `JobRunner.submit_background_upscale(project_id, shot_ids, target, ctx)` (default
  implementation in `ThreadJobRunner`), run entitlement and quota checks through the existing
  `check_policy` hook with a new operation name, and meter the GPU seconds like the final render.

### Phase C: progress on its own channel
- Change `_LIVE_PROGRESS` to be keyed by `(project_id, channel)` with channels `"foreground"` and
  `"background_upscale"`, or add a `background` object to `GET /progress`
  (`{active, completed, total, current_shot_id, eta, failed}`). Keep the old response shape for the
  foreground channel so existing clients keep working.
- Feed the background chip from the same `EtaTracker` used by the main bar.

### Phase D: the UI
- A switch under **Settings → Advanced** and on the Video Clips stage: "Upscale approved shots in the
  background".
- A small progress chip (not the main `LiveGenerationBar`), with its own Stop button that cancels queued
  shots and lets the running one finish.
- A per-shot badge on the filmstrip: queued, upscaling, done, stale, failed.
- The final-render card says how many shots are already upscaled, and the button becomes "Assemble final
  master" when all are. `service._run_final_render_job` needs no change: resume already skips valid
  shots.

### Phase E: make the final render a pure assemble when everything is ready
`_ensure_videos_ready_for_upscale` and the existing resume path already handle this; add the "N of M
already upscaled" line and skip the GPU lease when nothing needs upscaling.

## Money and timing, honestly

- On a **pod billed by the hour**, background upscaling uses time the pod is up anyway for review, but it
  can keep the pod alive longer than you would otherwise. On **serverless** it costs the same total
  GPU-seconds as the final render, just earlier; nothing is wasted unless a shot is re-approved after
  being upscaled.
- Wasted work is bounded by re-approvals. Consider starting the queue only once the draft preview cut
  exists, or after a threshold of shots is approved, so early tweaks do not trigger upscales you will throw
  away.
- The final-render card is 1080p only since PR 40 (`StageAssemble.tsx`), so the background target is too.
  If output size becomes selectable, the key already makes a change invalidate exactly the right shots.

## Tests to write

1. Coordinator state machine with a fake clock and a fake `upscale_shots`: enqueue on approve, dedupe,
   re-approve invalidates, reject dequeues, startup scan, pause during foreground work, retry/backoff,
   failure isolation, stop.
2. **Locking:** an approval during a running background upscale succeeds (no 409) and the manifest ends
   with both the approval and the upscale result; run it 200 times with random interleavings.
3. The toggle off means zero new threads and zero behavior change (assert on thread count and calls).
4. Progress: foreground and background channels do not clobber each other; the old response shape is
   unchanged.
5. UI: badge states, the chip, and Stop; the final-render card text for all-upscaled and partial.
6. End to end on a pod (small project): approve shots one at a time and check each gets upscaled, then
   Render Final and check it only assembles.

## Acceptance criteria
- No approval, take selection or regeneration is ever blocked by, or lost to, a background upscale.
- With the toggle on, a project whose shots are approved over time finishes its final render in
  assembly time (minutes), not upscale time (hours).
- With the toggle off, behavior is identical to today.
- A failed shot, an unreachable endpoint, and a backend restart all end in a visible, recoverable state.

## Day 1 checklist
1. Write the Phase A stress test first and watch it fail against today's `upscale_videos`.
2. Implement `upscale_shots` with the per-shot lock and the stale-result guard; make the test pass.
3. Only then start the SongFilm coordinator.
4. Decide the open questions below with the owner before building the UI.

## Open questions
- Default on or off, and per project or per studio?
- Start the queue immediately on approval, or only after the draft preview cut?
- On the single-pod setup, is "wait up to 4 minutes for the in-flight upscale" acceptable, or should
  starting generation interrupt it?
- Entitlements and billing in the hosted product: is background upscale part of the same
  `allow_upscale_1080p` entitlement, and does a canceled upscale bill?
