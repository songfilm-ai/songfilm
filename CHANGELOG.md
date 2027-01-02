# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). From `1.0.0` on, breaking changes to the public REST API, SQLite schema, or on-disk project layout require a new major version.

## [Unreleased]

## [2.20.0] - 2027-01-02

Minor release: turnaround candidates created with `lock=False` now keep the creator's uploaded angles verbatim, run the same post-paste QC provenance as a locked sheet and report their panel sources, and Approve & Lock carries all of it over to the locked sheet (SF-137). The mvdirector floor stays `>=2.20.0`.

### Added

- **Candidate original-panel helpers** (#148, SF-137): `service.promote_candidate_original_panels(project, candidate_path, locked_panels, panel_sources, *, cleanup=True)` copies a candidate's saved full-resolution uploaded panels (`<cand_stem>.originals/<angle>.png`) onto the locked panel paths and returns the promoted paths. `service.invalidate_candidate_original_panel(project, candidate_path, panel_name)` removes one saved original locally and remotely and marks that panel `ai_generated` in the candidate's `.panel_sources.json`. Both only touch regular, non-symlinked files inside the project's reference directory, and promotion only accepts PNGs within the upload size limit.
- **Panel sources for unlocked candidates** (#148, SF-137): `ProjectDetail.reference_panel_sources` (upload responses and `GET /api/projects/{id}`) now also lists unlocked reference candidates, not just locked and pre-plan sheets.

### Fixed

- **Verbatim panels on `lock=False` candidates** (#148, SF-137): `upload_multi_reference_photos` (with or without a source-photo audit judge) and `synthesize_character_turnaround` with `mode="generate"` applied verbatim panel preservation, post-paste QC and `.panel_sources.json` only when locking. With `lock=False`, creators reviewing candidates got 100% AI panels and the uploaded originals were deleted with the staging directory. Each candidate is now finalized like a locked sheet: its layout and `panel_names` come from `<cand>.layout.json` (so a 2x2 `grid` with `back` keeps its `back` slot and never grows to five panels), uploaded angles are pasted verbatim and the sheet is recomposed in slot order, the originals are kept under `<cand_stem>.originals/`, the single-pass post-paste QC provenance runs (gated on `qc.vision_identity`, otherwise `post_composition_audit: "unverified"` with no vision call), and the panel-source, warning, layout and QC sidecars are written and pushed to storage. With preserve off, AI pixels are kept and all panels are recorded as `ai_generated`.
- **Lock keeps candidate provenance** (#148, SF-137): `POST /api/projects/{id}/references/lock` aligns the candidate's panel sources to the locked panels, keeps its warnings, post-composition QC provenance and layout `panel_names`, and restores the full-resolution uploaded panels onto the locked panel files. A panel whose original cannot be restored is marked `ai_generated` with a warning.

### Compatibility

- No REST API, SQLite schema or on-disk layout breaks. `reference_panel_sources` gains entries for candidates; existing entries are unchanged. Candidates written by earlier releases have no `.originals/` directory and lock as before.
- Requires mvdirector `>=2.20.0,<3.0` (unchanged); tested against mvdirector v2.20.1.

## [2.19.0] - 2027-01-02

Minor release: 2x2 turnaround sheets keep their layout when locked, realism is decided by mvdirector and survives Auto reset, stylized portrait uploads on realistic projects are restyled instead of pasted verbatim, pasted panels never show a stale "QC Pass", Shorts gain a single-pass per-clip render hook and persisted framing metadata, deleting a short also removes its title-card backup, and the floors move to mvdirector `>=2.20.0` and weaveshift `>=1.2.0`.

### Added

- **Turnaround layout on lock and upload** (#138, SF-146): `LockReferenceRequest.layout` (`row`, `grid`, `columns`, `headless_3panel`, `auto`) on `POST /api/projects/{id}/references/lock` and an optional `layout` form field on `POST /api/projects/{id}/references/upload` are forwarded to mvdirector's `lock_reference`. A `<sheet>.layout.json` sidecar records the layout, so a `1536x1536` 2x2 `grid` turnaround (seeded, synthesized, audited or panel-replaced) locks cleanly on a default `reference.layout: row` project. Unannotated square portraits and invalid aspect ratios are still rejected.
- **Turnaround warnings and Auto signal on `ProjectDetail`** (#141, SF-136): `reference_turnaround_warnings` (per-sheet plain-English warnings, persisted in `.panel_sources.json`) and `turnaround_auto_preserve_uploaded_angles` (what Auto will do, derived from mvdirector's realism helper) let the Studio label its Auto turnaround actions without client-side regexes.
- **Upload style-domain check** (#145, SF-135): on realistic, base-wardrobe projects, uploaded portraits are classified by rendering medium (photo vs. stylized/CG/illustrated) through mvdirector's `check_upload_style_domain_mismatch`. Under Auto, a stylized or mixed upload restyles all four angles instead of pasting them verbatim, with a creator-facing warning; an explicit `preserve_uploaded_angles: true` is honoured with a warning. The check is a medium classification only (no face matching), runs outside project locks, and fails open when vision is unavailable.
- **Post-paste turnaround QC provenance** (#145, SF-135): `TurnaroundQCOut` adds `panels_replaced_post_audit`, `replaced_panels`, `post_composition_audit` and `post_composition_passed`. When verbatim panels replace part of an audited sheet, mvdirector's single-pass `audit_post_composition_reference_sheet` re-checks the composed sheet, or the old verdict is marked `unverified`. A replaced sheet never reports `passed: true` unless `post_composition_passed` is `true`, and the Studio badge shows **QC Unverified · Panels Replaced**.
- **Shorts per-clip render hook and framing metadata** (#139, SF-185): `generate_project_shorts()` / `render_shorts()` accept optional keyword-only `clip_render_hook` and `batch_metadata_hook` (default `None`). A hook can supply per-clip `video_filter`, `filter_complex`, per-segment medley filters, an RGBA overlay and a `post_render` callback that all run inside the single FFmpeg pass, so clips are no longer re-encoded two or three times. `ShortClipOut` adds `crop_center_x`, `crop_center_y`, `face_detected`, `safe_zone_ok` and `safe_zone_warnings`, and `ShortsStateOut` adds the batch `crop_center_x`, `crop_x_ratio`, `face_detected`, `safe_zone_ok`, `safe_zone_warnings` and `safe_zone_targets`. They are persisted in `shorts.json` and survive reloads; legacy `shorts.json` files still load.

### Changed

- **mvdirector floor raised to `>=2.20.0`**: the upload style-domain check and post-composition audit (#145) need mvdirector 2.20.0. README, `backend/README.md`, `docs/getting-started.md` and `backend/pyproject.toml` are updated.
- **weaveshift pin bumped to `v1.2.0`** (#147, SF-158): CI (`ci.yml`, `nightly-real-audio.yml`), the Docker image (`WEAVESHIFT_SPEC`) and the setup instructions install weaveshift `v1.2.0`, and `backend/pyproject.toml` requires `weaveshift>=1.2.0,<2.0`. weaveshift 1.2.0 keeps Demucs-backed transitions from cueing past Track B's opening vocal or trimming into Track A's closing vocal phrase.
- **One realism check** (#141, SF-136): SongFilm's own non-photorealistic regexes are retired in favour of mvdirector's typed-first `is_realistic_visual_style()`. Pre-plan turnaround synthesis now builds `VisualBible.style` and `is_realistic_style` from `music_style`, `director_guidance` and a non-starter `inputs/style.md`, so "cinematic live action" and "Natural skin texture" no longer leak into stylized projects. OSS `mode: "generate"` turnaround calls let the backend's Auto decide `preserve_uploaded_angles`; `mode: "direct"` still keeps uploaded angles.
- **Post-paste Vision audit needs identity consent** (#145, SF-135): the post-composition audit compares faces across panels, so it only runs when `qc.vision_identity` is enabled. Otherwise the pasted sheet is marked `unverified` and no vision call is made.
- **Clean `Style:` directive** (#146, SF-211): the realism classifier also returns a short `style_directive` (visual medium and look only), stored in `refs/style_realism.json`. Pre-plan turnaround `Style:` prefers it, then `music_style`, and uses narrative `director_guidance` or `inputs/style.md` only when both are empty.

### Fixed

- **Auto reset restores the planner's realism** (#146, SF-211): the first explicit post-plan `is_realistic_style` override snapshots the planner's value; `PATCH /inputs` with `is_realistic_style: null` (Auto) restores it to the manifest and clears `refs/style_realism.json` locally and remotely. An explicit choice survives later style-text edits until cleared (#141).
- **One-off realism overrides stay one-off** (#146, SF-211): a per-request `is_realistic_style` on a multi-photo upload no longer changes the project's stored realism.
- **Stateless pods agree on the Auto label** (#146, SF-211): `GET` project detail pulls a missing `refs/style_realism.json` (no LLM call) so API pods and workers report the same verdict. A realism guess from the no-LLM fallback is no longer stored as a typed boolean.
- **Stale QC sidecars removed** (#145, SF-135): both the canonical `<sheet>.png.qc.json` and the legacy `<sheet>.qc.json` are removed locally and remotely when a sheet's panels are replaced.
- **Deleting a short removes its title-card backup** (#140, SF-186): `delete_short_clip` and `clear_all_shorts` also delete `.{id}.pre_title_card.mp4` backups (including orphans not in `shorts.json`) locally and in remote storage, with path-containment and symlink checks.

## [2.18.0] - 2027-01-02

Minor release: Checkpoint Autopilot no longer stops at an unprepared Characters & Places checkpoint (Mix Mode pauses at the Shot Plan instead), Autopilot shot counts update live as each still or clip passes, and weaveshift is pinned to the v1.1.0 release tag.

### Added

- **`auto_prepare_cast_after_plan`** (#135, SF-172): optional boolean on `POST /api/projects/{id}/autopilot` and `POST /api/projects/{id}/autopilot/resume`. `true` prepares cast and set previews right after planning (now also in Mix Mode); `false` skips that preparation. Omitted keeps the previous preparation rules for standard projects.

### Changed

- **weaveshift is pinned to a release tag** (#143): CI (`ci.yml`, `nightly-real-audio.yml`), the Docker image (`WEAVESHIFT_SPEC`) and the setup instructions now use weaveshift `v1.1.0` instead of its `main` branch, and `backend/pyproject.toml` requires `weaveshift>=1.1.0,<2.0`. A newer weaveshift is adopted by bumping the tag.
- **Mix Mode Autopilot pauses at the Shot Plan** (#135, SF-172): when `checkpoints` includes `treatment` and `auto_prepare_cast_after_plan` is not `true`, a Mix project pauses at `treatment` after planning (or when its plan has sets but none has a preview) instead of running straight on to a `casting` checkpoint with 0 sets prepared. Mix Mode now prepares chapter set previews when `auto_prepare_cast_after_plan` is `true` or `casting` is a remaining checkpoint (it never did before), so resuming from `treatment` with `casting` requested prepares the sets and pauses at `casting`.
- **No empty Characters & Places checkpoint** (#135, SF-172): in both modes, when cast/set preparation was skipped and no character reference or set preview is prepared, Autopilot pauses at `treatment` instead of `casting`, even if `treatment` was not requested. Resuming from that `treatment` pause with `auto_prepare_cast_after_plan: false` continues to stills without looping back.
- **Live Autopilot shot counts** (#136, SF-175): during the hero-section, stills and videos steps, `completed_shots` and `current_shot_id` on the project's `autopilot` job update as each still or clip passes, instead of only when the whole step ends. `total_shots` and `completed_shots` are reset at the start of each step, so the videos step no longer starts from the stills count.
- **Docs** (#142, SF-179): `docs/configuration.md` and `docs/getting-started.md` describe Mix `visual_pacing`, `loop_blend` and `clip_seconds`. `docs/architecture-and-design.md` documents Checkpoint Autopilot, and the README setup comment now asks for an mvdirector tag `>=2.19.0` (it still said `>=2.17.0`). The Docker `MVDIRECTOR_SPEC` example in `docs/getting-started.md` now uses mvdirector `v2.20.0`; the floor stays `>=2.19.0`.

### Fixed

- **Autopilot completion counts honour approvals** (#136, SF-175): `completed_shots` counts only stills and clips that passed QC or were approved. A rejected still or clip is no longer counted, and an approved or reviewer-accepted clip is counted even when its QC status is not `passed`. Before, any shot with a selected asset counted.
- **Pause is not overwritten by progress** (#136, SF-175): a per-shot progress save is skipped once the stored Autopilot job is paused or replaced by a newer run, so a pause made from another process is not turned back into `running`.

## [2.17.0] - 2027-01-01

Minor release: Mix projects get a Visual Pacing choice and Loop Blend control in the API and Studio, and the mvdirector floor moves to v2.19.0.

### Added

- **Mix Visual Pacing** (#134, SF-179): `visual_pacing` (`visual_acts`, `living_scene`, `unified_pool`, `per_track`) is accepted by `PATCH` mix config, the pipeline settings (`mix_visual_pacing`) and `send-to-video`'s new optional `mix_config`. The Inputs and Assemble stages add a **Visual Pacing** selector. New projects get Visual Acts from mvdirector's project template; an existing project whose `project.yaml` has no `visual_pacing` keeps the `per_track` behaviour.
- **Loop Blend** (#134): `loop_blend` (`xfade` or `smoothstep`) is exposed in the same places. Living Scene always uses `smoothstep`, and the selector is locked while it is chosen.

### Changed

- **Mix clip length default** (#134): `mix_clip_seconds` defaults to `8.0` (was `6.0`), matching mvdirector 2.19.0. The allowed range stays `4.0`–`8.0`.
- **Stricter mix config** (#134): a `mix.*` field the installed mvdirector does not support returns HTTP 400 instead of being silently ignored, and booleans are rejected for numeric mix fields. `send-to-video` validates `mix_config` before it copies audio or changes the project.
- **mvdirector floor**: `backend/pyproject.toml` now requires `mvdirector>=2.19.0,<3.0`.

## [2.16.0] - 2026-12-31

Minor release: the Co-Director decides what is on-topic itself, with no keyword gate in front of it, and the mvdirector floor moves to v2.17.0 (audio-measured vocal delivery and a structured Vision QC defect taxonomy).

### Changed

- **Co-Director scope comes from the LLM** (#129, SF-118): the ~250-word English regex gate (`_OFF_TOPIC_PATTERNS`, `_VIDEO_DOMAIN_KEYWORDS`, `_CREATIVE_DIRECTION_KEYWORDS`, `_is_obviously_off_topic`) is removed. Free-form, non-English and subtle mood or pacing direction now reaches the Co-Director instead of being refused for lacking an English keyword. Scope is enforced by the system prompt's `STRICT GUARDRAIL` and the structured `on_topic` flag.
- **Off-topic and error safety** (#129): an off-topic reply always drops any `suggested_fix` and never auto-applies; a blank refusal is replaced with the standard refusal; an empty on-topic reply counts as an LLM error; and replies from the error fallback never auto-apply, even with `auto_apply=true`.
- **mvdirector floor**: `backend/pyproject.toml` now requires `mvdirector>=2.17.0,<3.0`.

### Known limitations

- With no LLM configured (demo mode or LLM disabled), every message gets the local heuristic reply, including off-topic ones. A message containing a fix keyword can therefore produce a suggested prompt edit, which is applied to the focused shot if `auto_apply=true`.

## [2.15.0] - 2026-12-30

Minor release: the mvdirector floor moves to v2.16.0 (structured shot semantics, typed QC waivers and structured preflight coverage).

### Changed

- **mvdirector floor** (#130, SF-117): `backend/pyproject.toml` now requires `mvdirector>=2.16.0,<3.0`. In mvdirector 2.16.0, `mvd assets --lint` / `lint_assets` reports recurring hero objects from the shot writer's structured `ShotSpec.focal_objects` instead of nouns found in prompt prose. Projects planned before 2.16 get no undeclared-prop findings until re-planned, and may see more QC retries because legacy regex waivers were narrowed.

### Tests

- **F8 lint fixture** (#130): binds the recurring lantern via `ShotSpec.focal_objects`.

## [2.14.0] - 2026-12-30

Minor release: delete or merge a shot into its neighbor, and the mvdirector floor moves to v2.15.0.

### Added

- **Shot delete/merge** (#125, SF-88): `POST /api/projects/{id}/shots/{shot_id}/merge` with optional `merge_into` (`prev` | `next`) removes a shot and folds its duration into the neighbor via `mvdirector.shot_edit`. The neighbor keeps its still and still approval, only its video approval resets to `pending`; the deleted shot's approvals, the assembled video and the final render are cleared, and an `assembled` project steps back to `videos_review`. Returns `409` during an offline final render, its cleanup, or Autopilot.

### Changed

- **Requires `mvdirector>=2.15.0`** (captions/chapters, shot merge, stem-aware planning, planner-set composited surfaces, smoother still Ken Burns).

## [2.13.0] - 2026-12-30

Minor release: set turnarounds keep uploaded angle photos, and the mvdirector floor moves to v2.14.0.

### Added

- **`preserve_uploaded_angles` on set turnarounds** (#124, SF-83): `GeneratePlateTurnaroundRequest.preserve_uploaded_angles` (default `true`) is forwarded to `mvdirector.api.generate_plate_turnaround`, so creator-uploaded `wide`/`reverse`/`side`/`detail` photos are kept verbatim and only missing angles are synthesized. No GPU job runs when all four are uploaded.

### Changed

- **Turnaround seed fallback** (#124): `POST /api/projects/{id}/plates/{set_name}/turnaround` seeds from an uploaded angle panel (`scene.panel()`) when the set has no main plate instead of failing.
- **Requires `mvdirector>=2.14.0`**.

## [2.12.0] - 2026-12-29

Minor release: fixes for restored shot types and still-take promotion, and the mvdirector floor moves to v2.13.0.

### Fixed

- **Restored shot types no longer look like fallbacks:** an explicit shot-type switch (single or bulk prompt update, assistant shot fix, or an `@`-mention that promotes a `broll` cutaway) clears `Shot.fallback_from` and the `fallback` review reason. Self-referential legacy records (`fallback_from == type`) are healed on read, on non-type edits and in the v0 -> v1 approval backfill, so restored shots stay approvable while genuine fallbacks still reset to pending. Assistant context and Co-Director summaries no longer say "converted from lipsync to lipsync" (#123).
- **Still-take promotion clears stale video approval:** superseding the video on an engine switch or a still-take swap (`choose_project_take(kind="still")`) also clears its reviewer-approval metadata (#123).

### Changed

- Requires `mvdirector>=2.13.0` (Frame-1 mouth-posture inheritance, still open-mouth pre-flight, lip-sync target-face attribution).

## [2.11.0] - 2026-12-29

Minor release: motion edits now re-sync or clear a stale planned camera move, and the polyphonic lip-sync toggle is exposed in pipeline settings. Requires `mvdirector>=2.12.0`.

### Added

- **Polyphonic lip-sync toggle** (#121, SF-30): `PipelineSettings.suppress_polyphonic_lipsync` (default `true`) and `UpdatePipelineSettingsRequest.suppress_polyphonic_lipsync` (strict bool) map to mvdirector's `planning.suppress_polyphonic_lipsync`.

### Changed

- **Motion edits re-sync `camera_move`** (#121, SF-30): editing a shot's `motion_prompt` or `spec.motion_action`, a chapter `motion_style`, a video review rejection with a new prompt, a batch regeneration override, or an assistant shot fix now parses the camera move from the new text and sets or clears `shot.spec.camera_move`, including relit driving-video shots. Unchanged echoes keep the existing move, an explicit `spec.camera_move` in the same request wins, spec motion edits are no longer overwritten by a chapter edit in the same request, and chapter edits never overwrite a custom relit prompt. An edit that names no camera move now composes as static instead of keeping the planned move.
- **mvdirector floor:** `backend/pyproject.toml` now requires `mvdirector>=2.12.0,<3.0`.

## [2.10.0] - 2026-12-28

Minor release: opt-in neutral-grey reference cutouts, lip-sync QA inspection data with review-desk controls, and turnaround synthesis by default for post-plan portrait uploads. Requires `mvdirector>=2.10.0`.

### Added

- **Opt-in neutral-grey reference cutouts** (#116, SF-74): a model-agnostic `SongFilmExtensions.background_removal_resolver` (`BackgroundRemovalResolver`) and `clean_background: bool = False` on portrait, multi-photo, turnaround, pre-plan panel, replace-panel, Band Photo Splitter and prop-lock uploads. Cutouts are saved as derived siblings (`<asset>/cutouts/<stem>_cutout.png`) through mvdirector's `save_derived_cutout`, so generation conditions on them while the verbatim originals and `.panel_sources.json` provenance stay untouched. Derived face crops reuse the primary face crop box. Uploading without `clean_background` removes the stale cutout, including on stateless workers. With no resolver registered, the original is used. New response fields: `DetectBandMembersResponse.recommend_clean_background`, `PreplanTurnaroundOut.cutouts`, `ProjectDetail.reference_cutouts`.
- **Lip-sync QA inspection** (#117, SF-75): `ProjectDetail.shot_lipsync_inspection` exposes each lip-sync shot's mouth box, M/B/P/W phoneme anchors, recommended tail-cutaway time, vocal-core correlation and tail mouth drift. The word file is size-capped and path-contained. `ShotPromptUpdate` accepts `tail_cutaway_at_seconds` / `tail_cutaway_source_shot_id`, validated against the shot duration and existing shot IDs. The Studio's video review adds a Lip-Sync QA bar: one-frame steps (`,` / `.`), a draggable mouth mask, and clickable phoneme and tail-cutaway ticks that account for the clip's head handle.

### Changed

- **Post-plan portrait uploads synthesize a turnaround by default** (#119, SF-21): when a media generator is available, uploading a portrait in the Storyboard or Characters & Places view queues a 4-panel turnaround (`mode: "generate"`, keeping the uploaded angles) instead of locking a single photo. It falls back to the direct lock when no generator is configured or the request fails with 502/503/504. Locked turnaround sheets show their `turnaround_qc` badge, and the band lineup builder can stage multiple angle photos per member.
- **mvdirector floor:** `backend/pyproject.toml` now requires `mvdirector>=2.10.0,<3.0`. That version also caps numpy below 2.6, because numpy 2.6.0 otherwise resolves with a numba pre-release that breaks `import librosa`.

## [2.9.0] - 2026-12-28

Minor release: an editable `singers` field kept in sync with section vocalists, and faster interactive hot paths. Requires `mvdirector>=2.9.0`.

### Added

- **`ShotPromptUpdate.singers`** (#114, SF-18): an optional, validated list of character IDs that persists through fast shot patches and full manifest edits. Unknown IDs, and `characters` + `singers` combinations that contradict each other, are rejected with HTTP 400.

### Changed

- **Singers follow section vocalists** (#114, SF-18): shot-type toggles, `@mention` edits and character edits now align `shot.singers` with the section's declared vocalists through mvdirector's `resolve_section_vocalists()`, instead of copying `shot.characters` or keeping stale singers. Toggling to `lipsync` in a unison or full-cast section expands the lineup, non-`lipsync` shots carry no singers, and unlabeled sections keep valid existing singers.
- **Hot-path latency** (#115, SF-42): project detail, prompt edits, still/video review, approve-all and pipeline-settings requests reuse the already-loaded project and manifest instead of reloading them. QC markdown is rendered from the loaded manifest. A pipeline-settings update pushes only the project config file when targeted storage sync is available.
- **mvdirector floor:** `backend/pyproject.toml` now requires `mvdirector>=2.9.0,<3.0`. The pre-2.9 section-vocalist fallback (and its phrase list) has been removed.

## [2.8.0] - 2026-12-28

Minor release: source-photo ground-truth turnaround QC and verbatim uploaded photos with a zero-GPU direct reference mode. Requires `mvdirector>=2.8.0`.

### Added

- **Source-photo turnaround QC** (#110, SF-53): uploaded character photos (EXIF-transposed, metadata-stripped PNGs) are passed to mvdirector's `audit_reference_sheet(..., source_photos=...)` as identity ground truth, kept across retries, and recorded in the QC sidecar. `TurnaroundQCOut` gains `reason`, `attempts`, `source_photo_audit` and `source_photo_count`.
- **Direct reference mode and verbatim photos** (#111, SF-54): `synthesize_character_turnaround(mode="direct")` builds the reference sheet from the uploaded angle photos with no GPU job, metadata stripped and a `face` panel derived from the front photo. In `mode="generate"`, uploaded angles replace their synthesized panels (`preserve_uploaded_angles`, on by default except for stylized looks or wardrobe overrides). `PreplanTurnaroundOut` adds `mode`, `panel_sources` and `warnings`, and `ProjectDetail.reference_panel_sources` badges each panel `original` or `ai_generated`.

### Changed

- **mvdirector floor:** `backend/pyproject.toml` now requires `mvdirector>=2.8.0,<3.0`. With an older mvdirector, the `source_photos` argument is rejected and turnaround QC is skipped.

## [2.7.0] - 2026-12-27

Minor release: the 35% hybrid singing-share default, and support for mvdirector 2.7.0 transitions. Requires `mvdirector>=2.7.0`.

### Changed

- **Singing-on-camera default is now 35% (hybrid/narrative)** (#108). `ProjectDetail.max_lipsync_share` takes its default from the installed mvdirector `PlanningConfig`. The Stage 1 and drop-start pickers recommend "Hybrid / narrative (35%)", keep "Balanced (45%)", and add a custom percentage. The UI sends a share only when the user changes it, so genre auto-tuning (rap lifts to 60%) keeps working for untouched projects.
- **mvdirector floor:** `backend/pyproject.toml` now requires `mvdirector>=2.7.0,<3.0`.

### Fixed

- **mvdirector 2.7.0 transitions** (#108): `TransitionMode` (API schema and frontend type) accepts `whip_right` and `dip_black`, and the Stage 5 picker offers "Whip Pan (Right)" and "Dip to Black". Without this, `PipelineSettings` failed type-checking against mvdirector 2.7.0. A test now checks that `TransitionMode` covers every mvdirector `VideoConfig.transition` value.

## [2.6.0] - 2026-12-27

Minor release: assembled-cut staleness tracking with new `ProjectDetail` fields (#105) and content-bound turnaround panels (#104). Requires `mvdirector>=2.6.0`.

### Added

- **Assembled cut staleness:** assembling a cut writes `<cut>.selection.json` next to the MP4 with a fingerprint of each shot's selected clip, timing, and transition. `ProjectDetail` gains `assembled_video_version` (an opaque cache-busting token combining the sidecar build timestamp when present with the cut file's mtime/size), `assembled_video_stale`, and `assembled_stale_shot_ids`, so a take promoted or redone after assembly shows the cut as out of date instead of silently serving the old MP4. Legacy and MIX cuts without a selection sidecar still derive `assembled_video_version` from the local cut file's mtime/size when available and are never flagged as stale.

### Fixed

- **Turnaround panels bound by content:** locking a 2x2 turnaround sheet (seeded or pre-plan synthesized) now rebinds the four crops to `front` / `profile` / `back` / `face` by what each shows, through mvdirector's `assign_grid_panels_by_content` (mvdirector>=2.6.0; older versions keep the positional split). Back-of-head and multi-figure crops no longer land in face identity slots.

### Changed

- **mvdirector floor:** `backend/pyproject.toml` now requires `mvdirector>=2.6.0,<3.0`.

## [2.5.5] - 2026-12-23

Minor feature release: manifest approval sync, legacy approval backfill, shot-type locks and scoped set/prop edits (#98); faster prompt and bible edits (#99); reference-sheet Vision QC and 4-tier preview parity (#100); pre-plan character turnaround synthesis (#101); and per-angle reference panel replacement (#102). Requires **`mvdirector>=2.5.5,<3.0`**. Existing projects and the SQLite schema load unchanged; legacy projects get a one-time approval backfill on first load.

### Added

- **Approval sync with mvdirector** (`service.py`, #98): still and video approvals record `reviewer_approved`, the approved attempt and shot type on the manifest, clear any rescue suggestion, and set the video review decision. Choosing another take, editing prompts and assistant fixes clear them.
- **Legacy approval backfill** (`backfill_manifest_approval_schema`, #98): one time per project, approvals from before `approval_schema_version` 1 are reset to pending when the shot fell back from another type, has no reviewable take, restarted its still, or similar.
- **Read-time approval checks** (`resolve_effective_approvals`, #98): project detail, Approve All, video prompt approval and assembly gating only count approvals whose attempt and shot type still match.
- **Shot-type locks and engine mismatches** (`service.py`, `assistant.py`, `schemas.py`, #98): explicit shot-type switches set `Shot.user_locked_type`; switching between lip-sync and non-lip-sync supersedes the video (earlier takes stay in the Take Picker). `ProjectDetail.video_engine_mismatches` lists clips rendered for a different type.
- **Scoped set/prop invalidation** (#98): set and prop edits keep approvals by default; `reset_affected_approvals: true` resets only the shots that use the edited set or prop. `shot_converted` run events are forwarded as project events.
- **Reference-sheet Vision QC** (`service.py`, `schemas.py`, #100): generated sheets are audited with one automatic retry on drift, keeping the better attempt; verdicts are stored as `.qc.json` sidecars and exposed as `turnaround_qc`. Auto-generated references make two candidates when a judge is configured.
- **Pre-plan turnaround synthesis** (`POST /api/projects/{id}/references/synthesize-turnaround`, #101): builds a 4-angle character turnaround from uploaded photos before or after planning; pre-plan results are staged under `assets/reference/preplan/`, kept across plan regeneration and applied when the plan is created.
- **Per-angle panel replacement** (`POST /api/projects/{id}/references/replace-panel`, #102): replaces one reference angle with a real photo and keeps the others; during an active plan the swap is staged and applied afterwards.

### Changed

- **Faster prompt and bible edits** (`service.py`, #99): shot-only prompt edits use a fast patch path and, with text-only bible edits, save the manifest without re-uploading project media (`_edit_manifest_metadata`); config and style writes push only the changed files.
- **Prompt preview parity** (`service.py`, #100): the Studio preview uses mvdirector's 4-tier reference order (bodies, set plate, props, faces).
- **mvdirector floor** (`backend/pyproject.toml`): `mvdirector>=2.5.5,<3.0`.

## [2.5.4] - 2026-12-22

Patch release: auto-bind cast and singers when a shot is switched to a singer type, and carry Studio still approvals into mvdirector (#95). Still requires **`mvdirector>=2.5.2,<3.0`**; with `mvdirector` `v2.5.4` installed it also uses the video-specific attempt budget and the `reviewer_approved` flag. Existing projects and the SQLite schema load unchanged.

### Added

- **Auto-bind on singer shot-type toggle** (`service.py`, `assistant.py`): switching a shot to `lipsync` or `performance` (shot edits or the assistant) without a cast keeps a valid legacy `shot.character`, otherwise binds roster members named in the shot's prompts (ordered by first mention, longest name first, capitalized single-word names only) or falls back to the primary character; lip-sync shots also get `singers`. A toggle to `lipsync` resets rear/silhouette/obscured/hands-only face visibility to frontal and framings outside `qc.video.lipsync_framings` to `planning.lipsync_widest_framing`, unless the same request sets them. The still is marked for regeneration when the cast or staging changes.
- **Studio still approvals reach mvdirector** (`service.py`): approving a QC-passed still (single or *Approve All*) sets `AssetState.reviewer_approved` when `mvdirector` supports it, so video QC treats that still as an approved Frame 1. Choosing another take or selecting a newly repaired still clears it.

### Changed

- **Video attempt budget** (`service.py`): video resets from take selection and upscale re-queues use `attempt_budget(kind=VIDEO)` when `mvdirector` supports it (falling back to the shared budget on older releases).

## [2.5.3] - 2026-12-22

Patch release: wipe stale plan-derived assets on re-plan (#93). Requires **`mvdirector>=2.5.2,<3.0`**. Existing projects and the SQLite schema load unchanged.

### Fixed

- **Stale assets after re-plan (`service.py`):** a successful re-plan of a project that already had a manifest now deletes the plan-derived assets the new plan invalidates, locally and in remote storage, so cloned or re-planned projects no longer show old cast/set/prop galleries, locked sheets, plates, props, stills, videos, renders, `shorts.json`, still choices, `assets/sfx/` or stale `final_render` metadata. `phase` `full`/`treatment` wipes cast, set, prop and shot assets (keeping `assets/reference/staged_portraits/`); `phase` `shots` wipes only shot and render outputs. `inputs/`, `project.yaml`, `analysis.json` and branding are never deleted; first plans, failed or cancelled plans and reused plans never wipe.

### Added

- **`ExecutionHook.on_plan_regenerated(project_id, project, *, phase, ctx)`** (optional, duck-typed): called after a re-plan's wipe, staged-portrait re-apply and storage push, so hosts can clear companion DB/R2 state.

## [2.5.2] - 2026-12-22

Patch release: canonical planning milestones and auto-tune sync (#91). Requires **`mvdirector>=2.5.2,<3.0`**, which persists the auto-tuned `planning.max_lipsync_share` during `plan`. Existing projects and the SQLite schema load unchanged.

### Fixed

- **Canonical 1..4 planning milestones (`service.py`):** the order is now `1. Vocal Separation & Lyric Sync`, `2. Beat & Section Analysis`, `3. Visual World & Cast Design`, `4. Directing Shots`. `stem_lyric_sync` is emitted right after vocal and lyric preparation, removing the 0/4 → 2/4 progress jump, and is enriched in place (`_enrich_cached_plan_milestone(..., overwrite=True, publish_sse=False)`) once full analysis completes, with no duplicate SSE event. Mix and visual-style projects short-circuit to `has_vocals: false`.
- **Auto-tuned `project.yaml` sync (`service.py`):** when `apply_tuning` changes the config during analysis, `project.yaml` is pushed to storage alongside the analysis outputs.

## [2.5.1] - 2026-12-21

Patch release: parallel live-progress isolation and hardened still-take video resets (#79). Requires **`mvdirector>=2.5.0,<3.0`** and runs against mvdirector `v2.5.1` (while remaining rolling-deploy compatible with `v2.5.0`). Existing projects and the SQLite schema load unchanged.

### Fixed

- **Parallel live-progress isolation (`service.py`):** ComfyUI progress callbacks and `RunEvent` updates now route strictly via context-bound `_CURRENT_LIVE_PROGRESS_ENTRIES` and per-entry shot ownership (`_owner_shot_ids`, `_accepts_run_events`) in `_LIVE_PROGRESS_STACKS`, so overlapping single-shot redos, disjoint batches, and project-wide stages (`plates`, `references`, `props`, `draft_grid`) never corrupt each other's progress counters or resurrect closed entries.
- **Still-take swap video reset (`choose_project_take`):** claims shot-level render targets to prevent concurrent generation races, passes `reviewer_reset=True` only when supported by the installed `mvdirector` version (`_mvd_target_accepts`), uses shot-scoped fast patches (`patch_shots` / `push_paths`) when available, and merges approval updates atomically without clobbering concurrent shot edits.

## [2.5.0] - 2026-12-21

Minor release: latency redesign companion changes (#82) with the workflow/UX (#86) and `@Character` binding (#87) batches. It requires **`mvdirector>=2.5.0,<3.0`** and runs on mvdirector `v2.5.0`. Existing projects and the SQLite schema load unchanged; new request fields are optional.

### Added

- **Shot-scoped fast patch:** shot edits, rejections and approvals go through `Project.merge_shot_updates()` when mvdirector exposes it, persisting and uploading only the touched shot. Approvals use an atomic `merge_project_approvals` when the metadata store offers one.
- **Multi-pool forwarding:** the progress-reporting ComfyUI wrapper forwards `ShotAwareComfyProvider.lease_for_shot` / `shot_pool_limit`, so hosts can route shots to several pools in one generation pass.
- **`max_broll_share`** on the project input endpoints (validated `0.0`–`1.0` or `null`) and in the Drop Start view, to keep performers on screen.
- **`@Character` mentions** in prompt edits, review/repair notes, batch regenerate and Co-Director fixes bind that roster member to the shot, so compiled prompts carry their Visual Bible appearance, wardrobe and exact cast count.
- Bulk **Set to Singing**, clickable Performance/Singing pills, and an inline reason when **Render Final 1080p** is disabled.

### Changed

- **mvdirector is installed from its newest stable release tag** in CI, the nightly job and the Docker image (`MVDIRECTOR_TRACK` now defaults to `release`). `MVDIRECTOR_TRACK=latest` still opts into mvdirector's CI-gated `latest` tag; only songfilm-enterprise tracks `latest` by default.
- Toggling a shot between Performance and Singing keeps its still approvals; only switching between b-roll and a singer shot resets them. Tagging a performer on a Mood (b-roll) shot switches it to Performance or Singing unless you opt out.
- `BatchRegenerateShotsRequest` note and override limits match single-shot review (2000 and 4000 characters).
- Prompt previews show the same `Picture 1..N` reference order, close-up face panel and set-plate slot the runner uses.

### Fixed

- Fast-path shot rejection validation errors return HTTP 400 like the regular reject path.
- A failed or zero-attempt repair rolls back `@Character` mention changes, and plain prompt overrides keep existing mention bindings.

## [2.4.0] - 2026-12-21

Minor release: Set A follow-up fixes (#85). Lyric edits no longer leave a stale analysis behind, project file handling refuses symlinked or non-regular paths, and hosts can register extra Co-Director controls. It requires **`mvdirector>=2.4.0,<3.0`** and runs on mvdirector `v2.4.1`. No REST API or on-disk layout changes.

### Added

- **`SongFilmExtensions.co_director_extra_controls`** and `assistant.build_co_director_system_prompt(...)`: hosted or enterprise wrappers can list extra Studio UI controls for the AI Co-Director (deduplicated, sanitized to single lines, capped at 32 entries of 400 characters) without editing the open-source prompt. The open-source prompt now lists only controls that exist in the open-source Studio.

### Fixed

- **Stale analysis after lyric edits:** saving inputs, section markers, prepare/transcription results, or demo samples now compares the edited `inputs/lyrics.txt` (parsed with mvdirector's `parse_lyrics`) with the cached `analysis.lyric_lines`. When the sections or lines differ, `analysis.json` is invalidated instead of showing a split-brain preview. Unchanged lyrics, including files with a UTF-8 BOM, keep the cached analysis.
- **Path safety:** `manifest.json` / `analysis.json` that are symlinks or directories are refused by the local state store and the Co-Director. Audio Polish validates the mix, backup, and metadata paths (no symlinked parent folders, nothing outside the project) before running DSP or writing files. Demo inputs and workflows refuse symlinked target folders, and uploads, stem packs, tracklists, and style references write atomically to validated paths.
- Invalid `inputs.lyrics` paths in section-marker updates return a client error instead of an uncaught `MVDError`.

## [2.3.0] - 2026-12-21

Minor release: fixes from the non-QC beta QA report (#81). Users can now set section boundaries and a singers mode that persists with the project inputs, and Stage 4 review state is preserved through still edits. It requires **`mvdirector>=2.4.0,<3.0`** and runs on mvdirector `v2.4.0`. The REST API gains one endpoint and optional fields only.

### Added

- **Section boundaries:** `PATCH /api/projects/{id}/section-markers` stores up to 64 `{label, start, end}` markers in `music.section_markers` and immediately re-times matching lyric lines in `analysis.json`. `ProjectDetail` gains `section_markers` and `unmatched_section_markers` (markers with no matching `[Section]` header, outside the track, or out of lyric order).
- **Singers mode & singing share:** `vocals` (`auto` / `solo` / `multi`) and `max_lipsync_share` (0–1) on the inputs PATCH and the multipart `/inputs` upload (`vocals_mode`, `max_lipsync_share`, `clear_max_lipsync_share`).
- Co-Director answers are limited to controls that actually exist in Studio.

### Changed

- `vocals` and `max_lipsync_share` persist across `POST`/`PUT`/`PATCH /inputs` (explicit `null` / `clear_max_lipsync_share` restores unlimited), and boolean values are rejected. `prepare_project_from_audio` no longer writes runtime credentials or demo overrides into `project.yaml`.
- Exclusion lists drop compound entries (`cash and jewelry`) whose parts are already listed, in the backend and the Studio UI, using a linear-time splitter (no polynomial regex).
- Studio copy: "Profile & Match Pacing", "Prepare Stems & Lyrics"; band-roster presets use neutral vocalist roles.

### Fixed

- Saving an empty section-marker list when none were set no longer deletes `analysis.json` and forces a full re-analysis.
- Still edits no longer drop the project out of `videos_review` / `video_prompts_review` once clips exist.

## [2.2.0] - 2026-12-21

Minor release: Studio adopts mvdirector `2.3.0`'s Prompt Compiler (Cuts 1–3). Shot edits write the typed `ShotSpec`, previews come from the same compiled attempt the renderer uses, and structured retry overrides are visible in Studio. It requires **`mvdirector>=2.3.0,<3.0`** and runs on mvdirector `v2.3.0`. The REST API gains optional response fields only; existing projects migrate on load.

### Added

- **Effective prompt fields:** `composed_prompts[shot_id]` now carries `effective_still_scene` and `effective_motion_action` (prompt override, relight prompt, or spec text, in resolver precedence) alongside the compiled still and motion previews, which reflect any active `retry_override`.
- **Retry override chips:** Studio shot history, redo, still, and video views show active `RetryOverride` levers (dropped plate, plate angle, framing, face visibility, unbound props, camera move).
- **Prompt-writer CI gate:** `scripts/check_prompt_writers.py` fails CI on direct writes to `still_prompt` / `motion_prompt` / `framing` outside `update_shot_spec`.

### Changed

- The Prompts stage edits a shot's **Scene Description** (`ShotSpec.still_scene`) and motion text, with the compiled prompts shown read-only.
- Assistant, Studio redo/edit handlers, and the demo project patch `ShotSpec` through `update_shot_spec` instead of mutating raw prompt strings; Vision QC specifications use the active overlay hook and the asset kind being judged.

### Fixed

- Saving the Prompts stage (or an Assistant shot fix) without changing a shot's text no longer clears its prompt/retry overrides, promotes them into the spec, or resets its still/video approvals.
- Motion edits on relit driving-video shots update `driving_video_prompt`, so the edit actually renders.
- Still replacement and upgrade resets clear stale retry overrides; edits that change framing, face visibility, camera move, or plate prune only the conflicting override axes.

## [2.1.1] - 2026-12-19

Patch release: Co-Director chat ordering, still repairs that show the newly generated image, and live progress that resets between takes of the same shot. It still requires **`mvdirector>=2.1.0,<3.0`** and runs on mvdirector `v2.2.1`. There are no REST API, SQLite schema, or project-layout changes.

### Fixed

- **Co-Director chat order (`assistant.py`, `#76`):** chat messages get microsecond `created_at` timestamps, and each reply is stamped strictly after the message it answers, so a user message and its reply made in the same second can no longer swap places in the history.
- **Still repair shows the new image (`service.py`, `#76`):** after an in-place still repair, the newly generated attempt is selected by default (and needs approval again) even when QC rejects it, instead of falling back to an earlier take. A repair that produced no image keeps the current selection. Selecting the new attempt waits out brief manifest locks held by concurrent lock-free renders, so a finished repair no longer fails with `ProjectLocked`.
- **Live progress on same-shot retries (`service.py`, `#77`):** when a new attempt starts on the same shot, live progress resets percent, steps, node, and queue position and leaves the `done` state, so the next take no longer starts at the previous take's 100%. Terminal `asset_passed` / `asset_exhausted` events, which report the take that was kept (possibly an earlier one), do not trigger that reset or rewind the attempt number.

## [2.1.0] - 2026-12-19

Minor release: edits no longer wait for slow renders, prompt-feedback telemetry hooks, and queue receipt headers. It now requires **`mvdirector>=2.1.0,<3.0`** and runs on mvdirector `v2.1.0`. There are no breaking REST API, SQLite schema, or project-layout changes.

### Added

- **Queue receipt headers for browsers (`main.py`, `#74`):** CORS now exposes `X-SongFilm-Queued`, `X-SongFilm-Job-Id`, `X-SongFilm-Queue-Position`, `X-SongFilm-Queue-Label`, `X-SongFilm-Queue-Message`, and `X-SongFilm-Operation`, so browser clients can read queue receipts.
- **Prompt event sink hook (`extensions.py`, `#72`):** optional `SongFilmExtensions.prompt_event_sink_factory`. Stage calls pass the sink to mvdirector's `prompt_event_sink`.
- **Rejection reasons (`schemas.py`, `#72`):** an allowlisted `ShotRejectionReason` (`wrong_framing`, `crowd_cloning`, `wardrobe_drift`, `identity_drift`, `bad_lipsync`, `camera_motion`, `artifact_or_glitch`, `style_mismatch`, `other`), with optional `rejection_reason` on `ShotDecisionRequest` and `rejection_reasons_by_shot` on `BatchRegenerateShotsRequest`.
- **`user_edit` telemetry (`service.py`, `#72`):** prompt updates report which typed `ShotSpec` fields changed and whether the raw override is on, through the sink. Failures never block the edit, and no prose, lyrics, or secrets are sent.
- **OSS boundary check (`scripts/check_oss_model_agnostic.py`, `#72`):** CI fails if vendor or model names appear in OSS core modules.

### Changed

- **Edits no longer wait for slow renders (`service.py`, `assistant.py`, `#74`):** stills, videos, single-shot redo/repair, batch regeneration, assembly, and Co-Director Apply Fix now hold the project lock only for short manifest and metadata updates, not for the whole GPU/FFmpeg run. Prompt edits, approvals, and cleanup previews go through right away while a render is running. When the installed mvdirector supports it, renders pass `hold_project_lock=False` so the engine merges only the shot fields it changed. Older engines keep the old behavior.
- **Render claims stop clashing renders (`service.py`, `#74`):** each running render reserves its shots. Starting a second render of a reserved shot, including Apply Fix with `regenerate_now`, returns `409` before anything is edited. Renders of other shots still run in parallel. Deleting assets (`POST /cleanup`) returns `409` while any render or assembly is running, so files a render has written but not yet recorded are never deleted.
- **Live progress with overlapping runs (`service.py`, `#74`):** when two runs overlap on a project, live progress is now tracked per run, so the run still going stays visible after the other one finishes.
- **Primary character sync (`service.py`, `demo.py`, `#72`):** `manifest.primary_character` is kept in sync when the character roster changes, characters are promoted or deleted, and band photos are cropped.
- **mvdirector floor raised to `2.1.0` (`backend/pyproject.toml`):** the floor is now `>=2.1.0`, because SongFilm uses `Manifest.primary_character`, the prompt telemetry types, and the lock-free render API (`hold_project_lock`) added there.

### Fixed

- **`ProjectDetail` JSON round trip (`schemas.py`, `#73`):** validation now removes the view-only fields the serializer adds (`is_opening`, `turnaround_qc`), so a `ProjectDetail` or `PrepareResultOut` dumped to JSON can be validated again. Unknown fields are still rejected.

## [2.0.0] - 2026-12-18

Major release migrating SongFilm Studio onto **`mvdirector>=2.0.0,<3.0`** (`v2.0.0`, Prompt Pipeline v2.0 compiler) and removing OSS pricing comparison and commercial gating UI/fields in favor of host extension hooks.

### Breaking Changes

- **Requires `mvdirector>=2.0.0,<3.0` (`backend/pyproject.toml`, `scripts/resolve_mvdirector_tag.py`):** updated the engine dependency pin and `--track release` semver bounds (`>=2.0.0,<3.0.0`) for `mvdirector` `v2.0.0`.
- **Removed OSS pricing comparison UI and commercial gating fields (`#70`):** removed `CostComparisonCard`, `costFormatting`, and commercial pricing/gating fields from Studio REST schemas, service settings, and frontend types/components. Host applications now inject profile eligibility policies through `SongFilmExtensions.profile_filter_resolver`.

### Added

- **Prompt Pipeline v2.0 Studio integration (`#69`):** extended `ShotPromptUpdate` and `ComposedShotPrompts` with typed `ShotSpecUpdate` (strictly validated enum axes), `RawOverrideUpdate`, resolved framing/camera move, and Tier 0 `ClampRecord` banners in `StagePrompts.tsx`. Added `SongFilmExtensions.prompt_overlay_hook_factory` (receiving project `analysis` when supported) so host overlays match generation-time prompts in Studio preview.
- **Host profile filter hook (`#70`):** exposed `profile_filter_resolver` on `SongFilmExtensions` to bind host-provided profile filters into `mvdirector.comfy.router.use_profile_filter`.

### Changed

- **Unified Studio prompt preview and bidirectional edit sync (`#69`):** routed Studio prompt preview through the same `mvdirector` `compose_still_prompt`/`compose_motion_prompt` path used by the generation runner, while computing resolved intents for Tier 0 clamp banners and syncing legacy prompt/framing/camera-angle edits bidirectionally with `shot.spec`.
- **mvdirector now comes from its `latest` tag instead of the newest release tag (`#68`):** CI, the nightly real-audio workflow and the Dockerfile install the commit mvdirector's `latest` tag points at; mvdirector moves that tag only to `main` commits whose CI passed. `scripts/resolve_mvdirector_tag.py` gains `--track latest|release` (default `latest`, falling back to release mode when no `latest` tag exists), and `--format pip-spec` pins the tag's commit SHA so the Docker install layer rebuilds exactly when it moves. `--build-arg MVDIRECTOR_TRACK=release` restores the previous behavior; `MVDIRECTOR_SPEC` still pins an explicit ref.
- **`latest` is now CI-gated (`#68`):** the "Update latest tag" workflow runs when CI completes for a push to `main` and moves `latest` only if that run passed, and only forward, so `songfilm-enterprise` (which follows `songfilm`'s `latest`) only installs green builds.

## [1.5.8] - 2026-12-18

Autopilot QC and progress patch; now requires **`mvdirector>=1.17.1,<2.0`** and runs on mvdirector `v1.17.1`. There are no SongFilm API, schema or project-layout changes.

### Fixed

- **Wave 2 hero stills are QC-gated (#66):** checkpoint autopilot no longer force-approves `EXHAUSTED` hero stills. It records the real `stills_qc_pass_rate` and `failed_shot_ids`, honors explicit reviewer approvals/rejections, renders hero videos only for QC-passed or approved stills, and pauses at `hero_section` without assembling a blank preview when every hero still fails QC.
- **Retry ETA and progress bar (#66):** `EtaTracker` drops a stale "less than a minute" estimate when the last remaining shot runs well past normal pace, and `LiveGenerationBar` uses the server's `completed_items` with a per-batch reset, so parallel jobs no longer inflate or rewind the bar.

### Changed

- **mvdirector v1.17.1 floor:** picks up plan-time workflow capability hydration (stationary lip-sync `supports_camera_motion: false` from `.bindings.json`), stationary lip-sync motion and framing variety, narrative and continuity fidelity fixes, and cached SyncNet visual features for faster CPU video QC.

## [1.5.7] - 2026-12-17

Dependency release; now requires **`mvdirector>=1.17.0,<2.0`** and runs on mvdirector `v1.17.0`. There are no SongFilm API, schema or project-layout changes.

- **mvdirector v1.17.0 floor (#64):** picks up the planner, composer and cutaway-rescue quality fixes (framing overrides, secondary/flashback wardrobes, treatment rule-conflict repair, clause-aware prompt trimming and grammar repair, lyric-less lip-sync reconciliation, hands-only insert scrubbing, bible-grounded cutaway rescue, texture-only genre hints) and the new `supports_camera_motion` workflow capability for stationary talking-head lip-sync workflows.

## [1.5.6] - 2026-12-16

Patch release; still requires **`mvdirector>=1.14.0,<2.0`** and runs on mvdirector `v1.16.0`. There are no SongFilm API, schema or project-layout changes.

- **Full-file analysis fingerprint (#62):** media files are now fingerprinted with a full streaming SHA-256 (constant memory) instead of size plus three 64 KiB samples, so an in-place edit anywhere in an audio file, even one that keeps the file size, re-runs analysis. Fingerprints stay project-relative and portable across workers and object storage. New markers are stamped `"format": "full_sha256_v1"`, and the multi-take coverage settings are now treated as planning-only.
- **No re-analysis on upgrade (#62):** a v1.5.4 (absolute-path/mtime) or v1.5.5 (sampled) marker is verified with its original rules and, if it still matches, upgraded in place to `full_sha256_v1`, so existing projects keep their `analysis.json`. Once upgraded, the legacy rules are never used again.
- **Corrupt-marker hardening (#62):** an unreadable, truncated, wrong-typed or pathologically nested `.analysis_fingerprint.json` is treated as a cache miss (re-analyze) instead of raising.

## [1.5.5] - 2026-12-16

Patch release; still requires **`mvdirector>=1.14.0,<2.0`** and also runs on mvdirector `v1.16.0`. There are no SongFilm API, schema or project-layout changes.

- **Worker-portable analysis fingerprint (#60):** fingerprint keys use project-relative paths, and large media files hash their size plus 64 KiB samples from the start, middle and end instead of `mtime`, so the same audio pulled by another worker or from object storage reuses `analysis.json`. Existing projects re-analyze once after upgrading because the fingerprint format changed. Planning-only video settings (`cut_mode`, `transition_typing`, `motion_include_lyrics`, `lipsync_min_vocal_fraction`, `auto_generate_end_frames`, `max_clip_seconds`) no longer invalidate the cached analysis.
- **Derived-set casting resilience (#60):** `prepare_all_casting` no longer skips a derived set whose parent has only panel references (it falls back to the parent's `wide` or first panel), and a derived set whose parent no longer exists is cast as a standalone set instead of being dropped.

## [1.5.4] - 2026-12-15

Patch release; still requires **`mvdirector>=1.14.0,<2.0`**. There are no SongFilm API, schema or project-layout changes.

- **Analysis cache survives resolution changes (#58):** video pixel dimensions (`width`, `height`, `draft_width`, `draft_height`) no longer feed the analysis fingerprint, so changing draft or final resolution between the treatment and shots phases (for example, by cloud scoping) reuses `analysis.json` instead of re-running about 80 s of audio analysis. Settings analysis does read, such as `fps` and `beats_per_bar`, still invalidate the cache.

## [1.5.3] - 2026-12-15

Patch release; requires **`mvdirector>=1.14.0,<2.0`** (raised in #56). There are no SongFilm API, schema or project-layout changes.

- **Picks up mvdirector v1.14.0 (#56):**
  - Vision QC fails shots that miss or reverse an explicit direction beat, such as a static camera on a requested dolly or an opposite action.
  - 2-4 s single takes are planned with one camera move and one primary action.
  - Moving lip-sync shots no longer get a frozen-background lock.
  - Fewer non-eye-level angle false positives.
  - Planning-only learned rules are kept out of per-shot diffusion prompts.

## [1.5.2] - 2026-12-15

Patch release; requires **`mvdirector>=1.13.1,<2.0`** (raised in #53).

- **Live progress keeps publishing during long renders (#54):** host `ExecutionHook.on_live_progress` now receives snapshots on every shot completion/restart and on ComfyUI state or item changes (throttled to every 2s while running), so cross-process `/progress` no longer freezes at `0/N` or lets its Redis entry expire mid-render. Hook delivery is serialized per project, so snapshots arrive in order and none can land after an operation's clearing `None`.
- **Phase 2 analysis reuse survives `style.md` edits (#54):** the analysis fingerprint marker also stores an audio-only fingerprint (excluding `inputs/style.md` and `inputs.style`), so `phase="shots"` reuses `analysis.json` when zero-prompt direction rewrote `inputs/style.md` between phases; any audio, stem, lyric, timestamp or DSP change still re-runs analysis. Remote storage now receives the correct `.songfilm_analysis_fingerprint.json` marker (previously `.analysis_fingerprint.json`).

## [1.5.1] - 2026-12-15

Patch release; still requires **`mvdirector>=1.11.0,<2.0`**.

- **Phase 2 reuses cached audio analysis (#51):** shot planning (`phase="shots"`) no longer re-runs DSP and stem analysis (about 2m 26s per track) when the treatment phase already wrote a reusable `analysis.json` and its fingerprint still matches the inputs and audio settings. Changed inputs or a missing `analysis.json` still trigger a full analysis with tuning; `treatment` and `full` plans are unchanged.

## [1.5.0] - 2026-12-14

Backwards-compatible release; still requires **`mvdirector>=1.11.0,<2.0`**. The new `ExecutionHook` methods are optional and duck-typed, so existing hosts and the OSS `NoOpExecutionHook` are unaffected. Forwarding `transcribe_audio` into `analyze()` takes effect with **`mvdirector>=1.13.0`** (it is skipped automatically on older releases).

- **Remote analysis and assembly hooks (#49):** host `ExecutionHook`s can now implement optional `analyze_audio(...)` and `assemble_video(...)` to offload beat/harmony/Stem Autopsy analysis and FFmpeg assembly to a CPU worker. Analysis offload accepts either a `(Project, Analysis)` tuple or a bare `Analysis` (persisted to `analysis.json` locally), pushes `analysis.json`, `stem_autopsy_events.json`, `blind_gut_profile.json` and `.analysis_fingerprint.json` to workspace storage, and falls back to local `mvdirector.api.analyze()` on any failure. All four `mvdirector.api.assemble()` call sites share one helper that only accepts a returned path that is a regular, non-symlink file inside the project root.
- **Remote transcription during analysis (#49):** an installed `transcribe_audio` hook is now forwarded to `mvdirector.api.analyze(..., transcriber=...)`, so stem-pack projects offload Whisper instead of falling back to local CPU. A failing hook falls back to local `faster-whisper`.
- **Stale vocals marker no longer resurrects (#49):** `inputs/.vocals_from_mix` is deleted from both local disk and remote storage (via `storage.delete_object`, when available) once isolated vocals are persisted, so a later pull cannot bring the marker back, re-run Demucs and invalidate `analysis.json`.

## [1.4.0] - 2026-12-14

Backwards-compatible release; still requires **`mvdirector>=1.11.0,<2.0`**. The new `ExecutionHook` methods are optional and duck-typed, so existing hosts and the OSS `NoOpExecutionHook` are unaffected.

- **Remote audio preparation hooks (#47):** host `ExecutionHook`s can now implement optional `separate_stems(...)` and `transcribe_audio(...)` to offload Demucs vocal/drum separation and Whisper lyric transcription (for example to a GPU worker). Both are tried before the local CPU path in `prepare_project_from_audio`, in the lip-sync vocal isolation step and in automatic lyric transcription, and any hook failure or `None` result falls back to local processing. A user pause raised by a hook (`ComfyCancelledError`) is propagated rather than silently falling back to slow local CPU work. The local `demucs` / `faster-whisper` availability checks now only apply when the hook did not handle the step.
- **Live progress hook (#47):** an optional `on_live_progress(project_id, snapshot | None)` hook receives progress snapshots when a tracked operation starts, changes stage and ends (`None`), so a host can mirror worker-local progress to shared storage for `GET /progress`.
- **Early persistence (#47):** the isolated `vocals.wav`, transcribed lyrics, inferred-lyrics marker, word timestamps, auto-transcribe marker and project config are pushed to workspace storage as soon as they are produced (best-effort, via `storage.push_file` when available), so a retried or re-queued plan skips the heavy audio work.
- **Cooperative pause during planning (#47):** an Autopilot pause is now honoured between the vocal-isolation, transcription and analysis sub-steps of planning instead of only after the whole plan finishes.
- **Story treatment step initialisation (#47):** Checkpoint Autopilot now reports `current_step="treatment"` from the start when it will pause at the treatment checkpoint, instead of briefly showing `plan`.
- **Lyrics on clip cards (#44):** lyrics are displayed on clip cards, the review desk, the timeline and shorts.
- **Version display in Settings & health endpoint (#46):** `GET /api/health` now returns `version`, and the Settings modal footer shows the SongFilm version number.

## [1.3.0] - 2026-12-14

Requires **`mvdirector>=1.11.0,<2.0`** (two-phase planning).

- **Story treatment checkpoint (#43):** `PlanProjectRequest` gains `phase` (`full` | `treatment` | `shots`, default `full`) and `director_guidance`, and Checkpoint Autopilot gains a `treatment` checkpoint that pauses after the Story Treatment is drafted (no GPU spend) so it can be edited before shots are directed. Mix mode rejects non-`full` phases; `shots` requires an existing treatment manifest (`409`).
- **Automatic lyric transcription:** projects with a live vocal track and no lyrics are transcribed locally before analysis and planning, and stale word timestamps are cleared when the audio changes.

## [1.2.0] - 2026-12-14

Requires **`mvdirector>=1.10.0,<2.0`** (in-place plate edits and set dressing). Rolls up the
changes previously tagged as `v1.1.0`.

Model-agnostic Live mode. SongFilm no longer names or detects specific image or video models:
Live workflows, size grids, and lip-sync audio offsets come from operator configuration and each
workflow's bindings `profile` block. Existing deployments keep working through deprecated
fallbacks in `songfilm_api/compat_legacy.py`, except for the local Mac adapter (see Removed).

### Added

- **`POST /api/projects/{id}/plates/{set_name}/edit`:** edits a locked set plate, or one
  turnaround panel (`angle`: `wide`/`reverse`/`side`/`detail`), in place from a short instruction
  (`count` 1–4, optional `lock`), wrapping `mvdirector.api.edit_plate`. Runs as the new
  `plate_edit` pipeline stage. Returns `400` when the plate or panel is not locked and `404` for
  an unknown set. The Cast & World view gets an inline **Edit Plate (In-Place)** form.
- **Set dressing and continuity fields in the UI types:** `SetDesign.set_dressing` is shown as
  badges on set cards; `Shot.previz_frame`, `look_direction` and `ots_shoulder` are typed.
- **`POST /api/projects/{id}/analyze`:** runs audio analysis (beats, sections, vocals, lyric
  timing) on its own, optionally as an async job (`?async_mode=true`, operation `"analyze"`).
  The result is cached with the same fingerprint `/plan` uses, so a later plan reuses it when the
  audio, lyrics, style and title are unchanged and re-analyzes otherwise. Lets clients show
  analysis results and collect optional creative input while analysis runs. Returns the project
  unchanged once it has been planned; `409` if no song has been uploaded.

### Changed

- **Cached audio analysis ignores visual direction.** When the installed `mvdirector` advertises
  `tuning.ANALYSIS_IGNORES_DIRECTOR_GUIDANCE`, the analysis fingerprint hashes only the musical
  portion of `inputs/style.md`, so editing or auto-generating director guidance, style-reference
  notes or "Never show" exclusions no longer forces `/plan` to re-analyze the audio. Music style,
  lyrics, title and the audio itself still do. Older engines keep the strict whole-file hash.

- **Configurable Live workflow map:** `SONGFILM_LIVE_WORKFLOWS` (JSON) or
  `<SONGFILM_DATA_DIR>/workflows/live_workflows.json` maps `t2i`, `still`, `lipsync`, `i2v` (and
  optional roles) to bindings files.
- **Declared size grids and audio offsets:** new Live projects take `video.size_multiple` from the
  video workflows' `profile.resolution.size_multiple` and `video.audio_vae_offset_seconds` from the
  lip-sync workflow's `profile.temporal.audio_vae_offset_seconds`.
- **Generic local GGUF adapter (`SONGFILM_LOCAL_GGUF`):** swaps `UNETLoader` / `CLIPLoader` nodes
  whose model names match `SONGFILM_LOCAL_GGUF_UNET_MATCH` / `SONGFILM_LOCAL_GGUF_CLIP_MATCH` for
  the configured GGUF files, with the same resolution, tiling, and memory-flush behavior as before.
- **mvdirector 1.3 workflow profiles and routing (requires `mvdirector>=1.3.0`):**
  `GET /api/projects/{id}/profiles` lists project (and optionally bundled) workflow profiles with
  their policy allow/block status; unreadable bindings files are skipped and reported in
  `warnings`, and symlinked bindings files are ignored. `GET`/`PUT /api/projects/{id}/routing`
  read and update declarative profiles, routing rules, licensing/hardware policy, and retry
  profile escalations.
- **Per-profile QC:** `GET /api/projects/{id}/qc-report` returns the QC markdown with a per-profile
  breakdown and attempt statistics; `POST /api/projects/{id}/qc/calibrate` suggests QC thresholds
  from reviewer approvals, optionally per profile.
- **Shot fields and masked recolor:** shot prompt updates accept image/video roles, palette mode,
  anchor asset ids, capability requirements, image/video profile overrides, and a `#RRGGBB`
  recolor tint; `POST`/`DELETE /api/projects/{id}/shots/{shot_id}/recolor-mask` attach or clear a
  grayscale recolor mask.
- **Pipeline settings:** `step_down_fps`, `paper_grain_strength`, `still_prompt_cue`,
  `motion_prompt_cue`, `skip_lipsync_when_mouth_hidden`, and `enforce_approved_anchors`.

### Deprecated

- The built-in Live workflow map, size grids inferred from video workflow node classes, and the
  lip-sync audio offset inferred from workflow file names. Each still applies, with a warning,
  when nothing is configured or declared.

### Removed

- **`SONGFILM_LOCAL_LTX_GGUF`, `SONGFILM_LOCAL_LTX_UNET_GGUF`, `SONGFILM_LOCAL_LTX_CLIP_GGUF`,
  `SONGFILM_LOCAL_LTX_MAX_EDGE`** and their model-specific defaults. They are reported at startup
  if still set; configure `SONGFILM_LOCAL_GGUF*` instead (see `docs/configuration.md`).
- Model-specific workflow measurements and recipes from `docs/hardware.md`; hardware guidance is
  now workflow-agnostic.

### Fixed

- **Starter lyrics placeholder:** new projects (every mode, including Mix) no longer keep the CLI
  scaffold text in `inputs/lyrics.txt`; it is cleared on creation. Placeholder detection now uses
  mvdirector's exact template match, so real lyrics typed below the template are no longer hidden
  from the UI or overwritten by `prepare`.

## [1.0.0] - 2026-12-01

First stable `1.0.0` release of SongFilm Studio, pinning the engine dependency to **`mvdirector>=1.1.0,<2.0`**.

### Added

- **Forensic Co-Director, Visual Bible rules & `mvdirector 1.1.0` studio passthroughs:** upgraded the AI Co-Director with forensic inspection, added Visual Bible rule enforcement (`visualBibleRules`), and wired `mvdirector 1.1.0` configuration passthroughs across the backend and UI.
- **Hardware requirements guide ([`docs/hardware.md`](docs/hardware.md)):** added minimum, recommended, and ideal hardware sizing (VRAM, system RAM, install sizes, and per-project disk space) for the GPU machine, studio machine, and local LLM.
- **Model-aware `llm.max_tokens` & vocal slicing defaults:** wired `llm_max_tokens` across studio and project settings (supporting `mvdirector` auto-detection) and updated default vocal slicing settings.

### Changed

- **Engine dependency pin:** updated `backend/pyproject.toml` to require `mvdirector>=1.1.0,<2.0`.
- **Plain-language UI & simplified Settings modal:** replaced internal IDs and pipeline jargon with plain labels (`Shot 4`, *Mood shot* / *Singing*, *Keep out of the video*, *Ask the AI*) and streamlined the Settings modal tabs.
- **CI maintenance:** upgraded GitHub Actions workflows to Node.js 24-compatible action versions.

### Security

- **CodeQL hardening:** resolved all 16 GitHub CodeQL code scanning alerts across the backend and frontend.

## [0.9.0] - 2026-11-30

### Added

- **First-run friendly studio:** the start screen is now three numbered steps (*Add your song → Choose a look → Make the video*), with plain-language style choices (Singer performance, Story, Mood visuals), one optional description box, and everything else (lyrics, music description, things to avoid, reference images, track polish, long-mix mode) folded under **More options**. A **Preview mode** notice explains when no video generator is connected, with a button to connect one. Every later step opens with a guide bar ("Step 4 of 6 · Storyboard": what it is, what to do, what comes next), the header uses plain step names (Your Song, Shot Plan, Characters & Places, Storyboard, Video Clips, Finish), and buttons and headings across the steps drop pipeline jargon. Finish folds color, sound check and encoder options behind one toggle. No API or mvdirector changes; fonts and colors are unchanged.
- **Plain labels everywhere:** shots read as *Shot 4* instead of `s004`, outfits as *Street coat (main outfit)* instead of `street_coat (base look)`, and shot types as *Mood shot* / *Singing*. "Never Show / Global Exclusions" is now **Keep out of the video**; the Storyboard's Framing / Continuity / Set Angle are **How close / After the last shot / View of the place**; the AI panel is **Ask the AI** throughout, without prompt or manifest jargon. The shot-detail fields wrap instead of being cut off when the AI panel is open. Display only: saved ids and the API are unchanged.
- **Settings for new mvdirector options:** Settings gains **Keep Good Singing Takes** (`retry.keep_vision_passing_lipsync`: a singing shot that ran out of retries keeps its best take for review when that take failed only lip-sync QC and passed Vision QC, instead of falling back to a non-singing shot) and **Clean Up ComfyUI After Download** (`comfy.cleanup_after_download`: delete each job from ComfyUI's history once its output is saved). Both are on by default in mvdirector. With an mvdirector that predates them, the toggles are hidden, the API reports them as `null`, and setting one returns 400. Demo Mode's built-in ComfyUI stand-in now honors the history delete.
- **Re-renders resume instead of starting over:** the final render no longer upscales every clip again. With an mvdirector that fingerprints its upscales (`AssetState.upscaled_key`), only clips that are new or whose workflow, size, fps, seed or take changed are upscaled, so a re-render after one fix takes minutes instead of hours. `POST /api/projects/{id}/final-render` accepts `force_upscale: true` to redo every clip. With an older mvdirector the render behaves as before.
- **Upscale readiness warnings:** the Stage 6B final-render card now shows a warning, and Settings an amber badge, when a live project has no usable upscale workflow (none selected, or its bindings file cannot be loaded), explaining that the final render will regenerate every clip at full resolution instead. The FlashVSR v1.1 workflow used with this lives in the studio workflows folder (`flashvsr_upscale.bindings.json`).
- **More realistic time-left estimate:** the progress bar no longer divides total elapsed time by finished items. It times each item from when the previous one finished, leaves out the first item (model load and cold start), uses the median of the most recent items, counts the item in progress by how long it has run, and shows a range ("about 20 to 30 min left") once it has a real pace. It says "estimating time left…" instead of guessing, and handles items that finish together and pages reopened mid-run (`frontend/src/lib/etaEstimate.ts`).
- **Stop GPU feedback:** after a stop is accepted, the button stays on "Stopping…" and the status line reports how long ago the stop was requested, because ComfyUI only stops between steps and a long step can keep running for a minute or more. If the run carries on, with a retry of the same shot or with the next shot, it says so and lets you stop again.
- **Pre-spend coverage lint, Hero Props, opening-hook priority & rejection-aware cost comparison:**
  - Added `GET /api/projects/{id}/assets/lint`, `POST /api/projects/{id}/props/{generate,lock}`, `VisualBibleUpdate.props`, `PipelineSettings.max_props`, Hero Props management in `CastAndWorldView.tsx`, and `CoverageLintCard.tsx` with one-click *"Create prop"* creation.
  - Added opening-hook configuration (`opening_seconds`, `opening_extra_attempts`, `opening_threshold_margin`), `Shot.is_opening`, `Opening` badges, and opening-first review queue ordering (`frontend/src/lib/reviewQueue.ts`).
  - Added optional studio pricing rates (`StudioSettings.still_price_usd`, `video_price_per_second_usd`), `GET /api/projects/{id}/cost-estimate`, and `CostComparisonCard.tsx` displaying first-pass vs. rejection-adjusted expected cost and p90 range.
- **Keep-still, character-pinning & upload metadata hygiene:**
  - Wired `keep_still_on_video_fail` and `pin_character_details` across `PipelineSettings`, `service.py`, and `SettingsModal.tsx`.
  - Enforced unconditional FFmpeg metadata stripping (`-map_metadata -1 -fflags +bitexact -vn`) on all uploaded audio (including `mix_service.py` with `.wave` muxer support) alongside PNG EXIF stripping.
- **`mvdirector 0.8.0b4` studio upgrade:**
  - **Split Vision QC LLM & threshold shorthands:** Studio defaults (`PATCH /api/settings`) and per-project settings (`PATCH /api/projects/{id}/settings`) now support routing Vision QC to a separate faster/cheaper model (`qc_llm`), with inline connection testing and top-level `vision_spec` / `vision_artifacts` / `vision_character` threshold shorthands that propagate to both image and video QC gates.
  - **Native audio listening pass (`audio_listen`, `audio_llm`):** exposes `auto` / `always` / `never` native MP3 listening pass settings and an optional audio-capable LLM override in Studio and Project settings (plus `POST /api/projects/{id}/plan`), automatically reusing a Gemini `qc_llm` when configured.
  - **Beat-locked assembly intercut & hardware/parallel encoding:** Stage 5 Finishing & Post-Processing now exposes `assembly_intercut` (with min-intensity and beat-anticipation controls), FFmpeg `encoder` selection (`libx264`, `auto`, `h264_videotoolbox`, `h264_nvenc`), and parallel `assembly_workers` (1–8), while `GET /api/environment` reports verified host H.264 encoders (`available_encoders`).
  - **Vision face identity toggle, B-roll pacing floor & distilled workflow knobs:** exposes `vision_identity` (with tooltip noting the extra VLM call on MediaPipe), `broll_min_clip_seconds` (in Stage 1, `POST /api/projects/{id}/plan`, and Advanced Settings), `i2v_fps`, and `nag_enabled`, and keeps planning/assembly-only `video.*` toggles out of `_analysis_fingerprint()` so changing them never triggers needless audio re-analysis.
- **MPL-2.0 Licensing**: Added the Mozilla Public License 2.0 (`LICENSE`), package metadata (`backend/pyproject.toml`, `frontend/package.json`), three-line MPL-2.0 source file notices, and `backend/tests/test_license_headers.py` enforcement.
- **Song Interpretation, Acoustic Musical Features & Mix Chapter Lyrics (`mvdirector 0.6.0`)**: Surfaces `Analysis.musical_features` (`MusicalFeatures`: key/mode, brightness, percussiveness, dynamic range, onset density), editable `VisualBible.interpretation` (`SongInterpretation` + `SectionBeat` arc) in Stage 2 and `PUT /api/projects/{id}/prompts`, per-chapter `lyrics` excerpts in Long-Form Mix Mode (`AnalyzedChapter.lyrics`), and feeds musical features + song interpretation/section beats into the AI Co-Director.
- **Long-Form Mix Mode (`mvdirector 0.5.0+`, `mode: "mix"`)**: Create and produce continuous 60–90+ minute DJ sets, album mixes, and ambient streams with tracklist/cue sheet upload & editing (`.json` including WeaveShift setlist exports, `.yaml`, `.cue`, `.txt`), windowed per-chapter analysis, per-chapter visual theme editing (`MixChapter`: `title`, `artist`, `environment`, `palette`, `lighting`, `motion_style`), seamless loop units (`clips` or `stills` with camera drift & beat pulse), Now-Playing HUD overlays, incremental segment caching (`assets/segments/`), chapter-targeted generation/approval/assembly, and YouTube `.chapters.txt` sidecars.
- **Track Profiling & Auto-Tuning (`mvdirector 0.5.0`, `POST /api/projects/{id}/tune` & `auto_tune`)**: Automatically detects song characteristics (`TrackProfile`: languages & multilingual code-switching, solo/duet/group/instrumental vocal mode, rap/fast vocals, drop/chop intensity contrast, extreme vocals, non-4/4 meter) and previews or applies optimal `project.yaml` parameter adjustments.
- **Single-File Audio Preparation (`mvdirector 0.4.0+`, `POST /api/projects/{id}/prepare`)**: Separates vocal and optional drum stems from a single mix track, transcribes word-timestamped lyrics (`inputs/word_timestamps.json`), and infers initial lyrics and style notes (with `DemoStemSeparator` and `DemoTranscriber` in Demo Mode and Demucs + faster-whisper in Live Mode).
- **Duet Vocal Diarization & Neural Lip-Sync (`mvdirector 0.4.0+`)**: Exposes `Analysis.vocal_turns`, per-shot active `singers`, duet `audio_slice.mute_spans`, and selectable `qc.lipsync_backend` (`mediapipe` or `stable_syncnet`).
- Project community and operational docs: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, GitHub issue/PR templates, and a CI workflow for backend and frontend checks.
- [`docs/configuration.md`](docs/configuration.md), a reference for every environment variable plus deployment notes, with `backend/.env.example` and `frontend/.env.example` templates.
- `SONGFILM_MAX_UPLOAD_MB` backend setting. Malformed values stop the server at startup with a clear error.
- `SONGFILM_UI_PORT` and `SONGFILM_API_PROXY_TARGET` for the Vite dev server, and a build-time `VITE_API_BASE_URL` for hosting the UI and API on different origins.
- Storage cleanup endpoints (`GET`/`POST /api/projects/{id}/cleanup`) and a Stage 5 cleanup panel wrapping `mvdirector 0.2+`'s `mvd clean`.
- Singing-to-camera share control (`max_lipsync_share`) on `POST /api/projects/{id}/plan` and Stage 1, exposing `mvdirector 0.3+`'s `planning.max_lipsync_share`.
- **Suno & DAW multi-stem pack ingestion (`mvdirector 0.7+`):** `POST`/`DELETE /api/projects/{id}/inputs/stems` and a Stage 1 multi-stem pack uploader accepting `.zip` archives or multiple `.wav`/`.mp3`/`.flac` stems, delegating hardened extraction and canonical role classification to `mvdirector.audio.stem_pack`, routing lead vocals/drums/synthesized mix automatically, and displaying `Analysis.stems` and `Analysis.musical_features` in Stage 2 and the AI Co-Director.
- **Non-lipsync standard-mode video styles (`mvdirector 0.7+`):** `video_style` (`lipsync`, `narrative`, `visual`) on project creation, `POST /api/projects/{id}/plan`, Stage 1, Stage 2, Stage 3, Demo Mode, and the AI Co-Director, allowing `narrative` and characterless `visual` projects to run without vocals or lyrics and hiding character/reference UI for `visual` projects.
- **`mvdirector 0.8.0b1` studio upgrade:**
  - **Pipeline Settings API (`PATCH /api/projects/{id}/settings`) & UI:** exposes phrase-aware DP slicing (`phrase_dp_slicing`), vocal-onset cut shifting (`prefer_vocal_onset`), VAE audio shift & mirror tail padding, lip-sync delay compensation, RGB color grade presets (`portra_dusk`, `cinestill_night`, `faded_pastel`, `neutral_film`), film grain, beat-preserving `xfade` transitions (`blend`, `whip`, `flash`), `continue`-seam color-drift correction, metadata stripping, two-pass blind-observer VLM QC, targeted in-place still repair, smart cutaway rescue, and ComfyUI caching/upload-dedup/VRAM-floor/prompt-budget controls across Stage 1, Stage 5, and Engine Settings.
  - **Structural Cues, Alignment Diagnostics & Broadcast Audio QA:** surfaces `Analysis.cues`, Camelot key notation, `Analysis.alignment_warnings`, and ITU-R BS.1770-4 LUFS / 4× True Peak / splice-click `Analysis.broadcast_qa` in Stage 2, Stage 5, and the AI Co-Director, plus an on-demand `GET /api/projects/{id}/audio-qc` endpoint.
  - **Visual Continuity, World-State Ledger & Diegetic SFX:** adds `VisualBible.world_facts` editing and per-shot `continuity` (`cut` / `reframe` / `continue`) & `camera_path_zoom` in Stage 2, `POST`/`DELETE /api/projects/{id}/shots/{shot_id}/sfx` for per-shot diegetic SFX/foley with gain & song ducking in Stage 4, and `GET /api/environment` (`mvd setup --check-only`) diagnostics with SSRF validation.
  - Maps `ComfyResourceError` (insufficient GPU VRAM) to HTTP `503`.
- Lip-sync fallback (`fallback_from`) and advisory lip-sync review badges in Stage 4, plus fallback/review context in the AI Co-Director.
- Single-user mode: authentication was removed (no accounts, JWTs, or `/api/auth/*`); an automatic SQLite migration drops the legacy `users` table and `projects.user_id` column.
- Multi-stage `Dockerfile` and optional `SONGFILM_STATIC_DIR` so one container serves the UI and API.
- `frontend` unit tests (`npm test`) for the Markdown parser and draft-merge helpers, using Node's built-in runner.
- Delete-project confirmation modal; `Escape` and `role="dialog"` on both project modals.
- Markdown rendering (tables, code, lists, emphasis) in Co-Director replies and the QC report.

### Changed

- **Lip-sync QC blocks only with SyncNet:** Live Mode no longer forces `qc.video.lipsync_blocking: true` on the MediaPipe backend. Its mouth-vs-loudness score ranked each take's own vocal at chance against other shots' vocals (55 singing takes from one music video), so blocking on it burned InfiniteTalk retries and replaced good singing takes with silent fallbacks. Low MediaPipe scores now queue the shot for review ("Check lip-sync"). The `stable_syncnet` backend still blocks. Existing projects pick this up at run time without their `project.yaml` being rewritten.
- **New Live projects default to SyncNet lip-sync QC when PyTorch is installed:** On the same 55 takes, SyncNet ranked each take's own vocal above other shots' vocals at a 0.82 mean rank percentile (MediaPipe: 0.51, chance). PyTorch is the new optional `syncnet` extra (`pip install -e "backend[syncnet]"`), and the Docker image installs CPU PyTorch by default (`--build-arg SYNCNET=0` builds without it). Without PyTorch, new projects use MediaPipe, and a SyncNet project runs its lip-sync QC on MediaPipe instead of failing. Projects going Live from Demo Mode get the same default; existing Live projects keep their saved backend.
- **SyncNet lip-sync QC is advisory, with decoy scoring:** With an mvdirector that supports `qc.video.lipsync_decoy_shifts`, SyncNet projects score each clip against its vocal circularly shifted by 0.6, 0.9, 1.2 and 1.5 s. A take is flagged "Check lip-sync" when the real vocal doesn't beat every shifted copy, but it is never re-rendered for it. On the 55 takes the rule passed 75% of right vocals and 29% of wrong ones (vs 76% of wrong ones at the plain 0.40 threshold), and 96% of takes a person had confirmed in sync. It's advisory until reviews show it's worth the re-renders. On older mvdirector releases, SyncNet keeps blocking at `lipsync_min`.
- **Final render is 1080p in the UI:** the 720p / 1080p toggle on the final-render card is gone and the card always renders 1080p. The API still accepts both resolutions.
- Upgraded engine dependency to **`mvdirector>=0.6.0`** (`v0.6.0`) across `backend/pyproject.toml`, `Dockerfile`, and `.circleci/config.yml`, and updated the default LLM provider/model to `ollama` (`gemma3:12b`).
- Documentation now uses portable, repository-relative setup commands instead of machine-specific absolute paths.
- Demo Mode `enrich_demo_manifest` now provides three distinct sets and leaves `wardrobe` unset on `broll` cutaways to match `mvdirector 0.3+`.
- The backend version is defined once in `songfilm_api/__init__.py` and reused by the package metadata and the OpenAPI schema.
- Live Mode now uses `mvdirector`'s default ComfyUI poll interval instead of a duplicated literal.
- `mvdirector>=0.8.0b1` is now declared as the minimum supported engine version.
- The default `SONGFILM_CORS_ORIGINS` no longer includes the unused `http://localhost:3000`.

### Fixed

- **Final render left shots stuck as pending:** a full-resolution regeneration resets every shot's video to `pending`, and a run that stopped early (interrupt or GPU failure) never restored them, so a later upscale skipped them. Shots the run did not finish now get their previous state back.
- **Upscale final render started when it could not succeed:** SongFilm's approvals can say "approved" while mvdirector still has a shot's video `pending`; the upscale pass skips such shots silently and assembly then fails. The render now stops up front with a 409 naming the shots.
- **Upload DoS:** request bodies are now bounded while they stream in (`SONGFILM_MAX_REQUEST_MB` for multipart, 32 MiB for JSON). Previously Starlette spooled an entire multipart body to disk before the per-file `SONGFILM_MAX_UPLOAD_MB` check ran, so an oversized or never-ending upload could fill the disk.
- **SSRF:** the cloud-metadata blocklist for `llm_base_url` could be bypassed with IPv4-mapped IPv6 (`[::ffff:169.254.169.254]`), trailing-dot names (`metadata.google.internal.`), decimal/hex IPs, or other link-local metadata addresses (`169.254.170.2`). Both `llm_base_url` and `comfy_url` (including allowlisted hosts) now share one normalizing, DNS-aware check.
- **Auth seam:** `/api/mix/*` routes skipped the `AuthProvider` dependency used by `/api/projects` and `/api/settings`, so deployments that plug in authentication left the Audio Mix API (including `send-to-video`, which creates and imports into projects) unauthenticated.
- **Autopilot pause race:** a paused run keeps finishing its current step; restarting Autopilot (or deleting the project) in that window let two workers run at once and the old worker overwrite the new run's status. Restart/delete now return `409` until the old worker exits, and post-pause progress saves no longer flip the status back to `running`.
- Project titles reject NUL/control characters and Unicode bidi override characters (`422`).
- A missing `ffmpeg` now returns `503` from Shorts rendering and audio polish (previously `500`), matching audio uploads and the documented contract.
- Multipart `exclusions`/`do_not_show` form fields now reuse the JSON schemas' validation (`validate_exclusions_list`) instead of a drifting copy.

- Concurrent requests to one project (for example approving several shots at once) could overwrite each other's approvals; mutations are now serialized per project.
- Unsaved prompt edits in Stage 2 and Stage 4A were discarded whenever fresh server data arrived (for example after a Co-Director reply). Only untouched fields are refreshed now.
- `PATCH /api/projects/{id}/mode` returned `500` for a `comfy_url` with an out-of-range port, and accepted non-numeric ports on allowlisted hosts; both are `400` now.
- The Co-Director refused legitimate direction such as "make it darker" or "warmer please" as off-topic.
- Path-traversal and hidden-file gaps in the file server and the reference/plate lock endpoints (`403`); symlinks that leave the allowed folders are rejected.
- Audio replacement is atomic, so a failed conversion no longer corrupts the existing track; a missing `ffmpeg` returns `503`.
- Prompt and multipart text fields were unbounded; they are size-capped now. Oversized lyrics no longer leave audio half-applied.
- Whitespace-only project titles are rejected.
- Switching projects mid-request could show stale data or another project's drafts.
- Stage 4B no longer opens dozens of simultaneous video range requests (`preload="none"` with posters).
- Documentation still described accounts, JWTs, and tenant isolation after authentication was removed.

## [0.1.0]

### Added

- Initial SongFilm studio: FastAPI + SQLite backend wrapping `mvdirector`, React + Vite frontend, five-stage human-in-the-loop workflow, Demo Mode provider, AI Co-Director, and end-to-end tests.

[1.0.0]: https://github.com/songfilm-ai/songfilm/releases/tag/v1.0.0
[0.9.0]: https://github.com/songfilm-ai/songfilm/releases/tag/v0.9.0
[0.1.0]: https://github.com/songfilm-ai/songfilm/releases/tag/v0.1.0
