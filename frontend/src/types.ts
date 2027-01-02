// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * TypeScript interfaces matching the SongFilm backend schemas and mvdirector Manifest/Analysis.
 */

export type ProjectStage =
  | "inputs"
  | "prompts_review"
  | "stills_review"
  | "video_prompts_review"
  | "videos_review"
  | "assembled";

export type ProjectMode = "standard" | "mix";
export type VocalMode = "solo" | "duet" | "group" | "instrumental";
export type LipsyncBackend = "mediapipe" | "stable_syncnet";
export type ShotType = "lipsync" | "performance" | "broll";
export type VideoStyle = "lipsync" | "narrative" | "visual";
export type ContinuityMode = "cut" | "reframe" | "continue";
export type PlateAngle = "wide" | "reverse" | "side" | "detail";
export type SeedPhotoAngle = "front" | "profile" | "three_quarter" | "face" | "back";
export type ReferenceSeedMode = "direct" | "generate";
export type ReferenceSheetLayout = "row" | "grid" | "columns" | "headless_3panel";
export type ReferenceBackground = "white" | "grey";
export type LetterboxAspect = "none" | "21:9" | "2.39:1";
export type DraftGridLayout = "auto" | "2x2" | "3x2";
export type DraftGridMode = "sheet" | "stills" | "r2v" | "both";
export type TransitionMode = "cut" | "blend" | "whip" | "whip_right" | "flash" | "dip_black";
export type ColorGradePreset =
  | "none"
  | "kodak_2383"
  | "teal_amber"
  | "neon_noir"
  | "warm_35mm"
  | "bleach_bypass"
  | "portra_dusk"
  | "cinestill_night"
  | "faded_pastel"
  | "neutral_film";
export type LipsyncFallbackMode = "performance" | "broll";
export type StemRole =
  | "lead_vocals"
  | "backing_vocals"
  | "vocals"
  | "drums"
  | "percussion"
  | "bass"
  | "guitar"
  | "keys"
  | "strings"
  | "synth"
  | "brass"
  | "woodwinds"
  | "instrumental"
  | "fx"
  | "other";
export type Framing = "close_up" | "medium_close" | "medium" | "wide";
export type AssetStatus = "pending" | "passed" | "exhausted";
export type CheckStatus = "passed" | "failed" | "skipped";

export interface StemPackItem {
  id: string;
  name: string;
  role: StemRole;
  path: string;
}

export type AudioPolishPreset = "streaming" | "punchy" | "warm";

export interface AudioPolishResult {
  preset: AudioPolishPreset;
  preset_label: string;
  before?: BroadcastAudioReport | null;
  after?: BroadcastAudioReport | null;
  project: ProjectDetail;
}

export interface InputsStatus {
  has_mix: boolean;
  mix_path?: string | null;
  has_vocals: boolean;
  has_drums: boolean;
  has_lyrics: boolean;
  has_style: boolean;
  has_tracklist?: boolean;
  tracklist_path?: string | null;
  tracklist_text?: string;
  lyrics_text: string;
  style_text: string;
  music_style: string;
  director_guidance: string;
  exclusions?: string[];
  style_references: string[];
  style_reference_descriptions?: Record<string, string>;
  style_reference_notes: string;
  max_style_ref_images: number;
  stems?: StemPackItem[];
  audio_polished?: boolean;
  audio_polish_preset?: AudioPolishPreset | null;
  /** Integrated loudness of the pre-polish original (for loudness-matched A/B). */
  audio_original_lufs?: number | null;
  /** Integrated loudness of the current polished mix (for loudness-matched A/B). */
  audio_polished_lufs?: number | null;
  /** Timestamp of the last polish pass so the A/B player cache-busts only on polish changes. */
  audio_polished_at?: string | null;
}

export interface TimeSpan {
  start: number;
  end: number;
}

export interface LyricLine {
  text: string;
  section?: string | null;
  start?: number | null;
  end?: number | null;
  timing_source: "aligned" | "estimated" | "manual" | "none";
}

export interface VocalTurn {
  start: number;
  end: number;
  voice: string;
  median_f0_hz?: number | null;
}

export interface TrackProfile {
  languages: string[];
  multilingual: boolean;
  vocal_mode: VocalMode;
  rap_or_fast_vocal: boolean;
  drop_or_chop_heavy: boolean;
  extreme_vocals: boolean;
  non_4_4_or_free_time: boolean;
  beats_per_bar_hint?: number | null;
  syllables_per_second?: number | null;
  intensity_contrast?: number | null;
  reasons: string[];
}

export interface MusicalFeatures {
  key?: string | null;
  mode?: "major" | "minor" | null;
  camelot?: string | null;
  brightness: string;
  spectral_centroid_hz: number;
  percussiveness: string;
  percussive_ratio: number;
  dynamic_range: string;
  dynamic_range_db: number;
  onset_density: number;
  summary: string;
}

export interface AnalyzedChapter {
  id: string;
  title: string;
  artist?: string | null;
  start: number;
  end: number;
  bpm: number;
  downbeat_offset?: number;
  energy: number;
  mood_tags: string[];
  genre_tags: string[];
  theme_prompt?: string | null;
  clip_prompts?: string[];
  lyrics?: string | null;
}

export interface AudioCues {
  first_lift?: number | null;
  main_peak?: number | null;
  second_peak?: number | null;
  breakdown?: number | null;
  confidence: "low" | "medium" | "high";
}

export interface AlignmentWarning {
  kind:
    | "unvoiced_lyric"
    | "high_consonant_bleed"
    | "unaligned_vocal_window"
    | "boundary_word_cut";
  start: number;
  end: number;
  detail: string;
}

export interface BroadcastAudioQA {
  integrated_lufs: number;
  true_peak_dbtp: number;
  splice_clicks: number[];
}

export interface BroadcastAudioReport extends BroadcastAudioQA {
  problems: string[];
  summary: string;
  clean: boolean;
}

export interface StemTrackInfo {
  id: string;
  name: string;
  role: StemRole;
  path: string;
  active_fraction: number;
  energy_share: number;
  active_spans: TimeSpan[];
}

export interface StemArrangement {
  stems: StemTrackInfo[];
  backing_vocal_windows: TimeSpan[];
  rhythm_drops: number[];
  summary: string;
}

export interface Analysis {
  schema_version: number;
  duration: number;
  tempo_bpm: number;
  beats: number[];
  bars: number[];
  bar_intensity: number[];
  vocal_windows: TimeSpan[];
  vocal_turns?: VocalTurn[];
  lyric_lines: LyricLine[];
  track_profile?: TrackProfile | null;
  alignment_warnings?: AlignmentWarning[];
  broadcast_qa?: BroadcastAudioQA | null;
  musical_features?: MusicalFeatures | null;
  cues?: AudioCues | null;
  stems?: StemArrangement | null;
  chapters?: AnalyzedChapter[];
}

export interface CheckResult {
  name: string;
  status: CheckStatus;
  hard: boolean;
  score?: number | null;
  weight: number;
  detail: string;
  fix_hint?: string | null;
  metrics: Record<string, number>;
}

export interface QCReport {
  passed: boolean;
  score: number;
  checks: CheckResult[];
}

export interface Attempt {
  number: number;
  strategy: string;
  seed: number;
  prompt: string;
  params: Record<string, unknown>;
  path?: string | null;
  qc?: QCReport | null;
  sync_delay_seconds?: number;
  actual_fps?: number | null;
  regressed?: boolean;
  error?: string | null;
  created_at: string;
}

export interface PhonemeAnchor {
  time: number;
  relative_time: number;
  phoneme: "M" | "B" | "P" | "W";
  kind: "bilabial_closure" | "lip_rounding";
  word: string;
}

export interface ShotLipsyncInspection {
  mouth_box?: [number, number, number, number] | number[] | null;
  phoneme_anchors: PhonemeAnchor[];
  tail_cutaway_recommended_at_seconds?: number | null;
  vocal_core_correlation?: number | null;
  tail_mouth_drift?: number | null;
}

export interface RetryOverride {
  unbind_props?: string[];
  drop_plate?: boolean;
  plate_angle?: PlateAngle | null;
  framing?: Framing | null;
  face_visibility?: string | null;
  camera_move?: string | null;
}

export interface AssetState {
  status: AssetStatus;
  attempts: Attempt[];
  attempts_allowed: number;
  selected_attempt?: number | null;
  prompt_override?: string | null;
  retry_override?: RetryOverride | null;
  param_overrides: Record<string, unknown>;
  director_note?: string | null;
  accepted_by_reviewer: boolean;
  upscaled_path?: string | null;
  upscaled_from_attempt?: number | null;
}

export interface Review {
  required: boolean;
  reasons: string[];
  decision?: "approved" | "rejected" | null;
  note?: string | null;
  decided_at?: string | null;
}

export interface AudioSlice {
  path: string;
  start: number;
  end: number;
  head_handle: number;
  mute_spans?: [number, number][];
}

export interface Shot {
  id: string;
  index: number;
  start: number;
  end: number;
  type: ShotType;
  framing: Framing;
  section?: string | null;
  chapter_id?: string | null;
  setting: string;
  character?: string | null;
  characters: string[];
  singers?: string[];
  wardrobe?: string | null;
  character_wardrobes?: Record<string, string>;
  lyrics: string;
  fallback_from?: ShotType | null;
  intensity: number;
  still_prompt: string;
  motion_prompt: string;
  allow_cuts: boolean;
  props: string[];
  previz_video?: string | null;
  previz_depth_video?: string | null;
  previz_frame?: string | null;
  look_direction?: "" | "screen_left" | "screen_right" | "camera";
  ots_shoulder?: "" | "left" | "right";
  continuity?: ContinuityMode;
  plate_angle?: PlateAngle | null;
  sketch_image?: string | null;
  sketch_guidance?: string;
  draft_grid_sheet?: string | null;
  end_frame_path?: string | null;
  camera_path_zoom?: number | null;
  sfx_path?: string | null;
  sfx_gain_db?: number;
  sfx_duck_db?: number;
  driving_video?: string | null;
  driving_video_prompt?: string | null;
  lock_mouth?: boolean;
  audio_slice: AudioSlice;
  num_frames: number;
  still: AssetState;
  video: AssetState;
  review: Review;
  spec?: ShotSpec | null;
  is_opening?: boolean;
  still_restarts?: number;
  rejection_count?: number;
}

export interface MixChapter {
  id: string;
  index: number;
  start: number;
  end: number;
  title: string;
  artist?: string | null;
  bpm: number;
  downbeat_offset?: number;
  energy: number;
  mood_tags?: string[];
  genre_tags?: string[];
  environment: string;
  palette: string;
  lighting: string;
  motion_style: string;
  shot_ids: string[];
}

export interface MixChapterUpdate {
  id: string;
  title?: string;
  artist?: string | null;
  environment?: string;
  palette?: string;
  lighting?: string;
  motion_style?: string;
}

export interface MixHudConfig {
  enabled: boolean;
  show_title: boolean;
  watermark: string;
  show_spectrum: boolean;
  position: "bottom_left" | "bottom_right" | "top_left" | "top_right";
}

export interface MixConfig {
  visual_source: "clips" | "stills";
  visual_pacing?: MixVisualPacing;
  clips_per_segment: number;
  clip_seconds: number;
  xfade_seconds: number;
  loop_blend?: MixLoopBlend;
  chapter_fade_seconds: number;
  beat_pulse: number;
  default_segment_seconds: number;
  chapters_sidecar: boolean;
  hud: MixHudConfig;
}

export interface MixConfigUpdate {
  visual_source?: "clips" | "stills";
  visual_pacing?: MixVisualPacing;
  clips_per_segment?: number;
  clip_seconds?: number;
  xfade_seconds?: number;
  loop_blend?: MixLoopBlend;
  chapter_fade_seconds?: number;
  beat_pulse?: number;
  default_segment_seconds?: number;
  chapters_sidecar?: boolean;
  hud?: Partial<MixHudConfig>;
}

export interface WardrobeState {
  id: string;
  description: string;
}

export type PostCompositionAuditStatus = "passed" | "warning" | "unverified" | "skipped";

export interface TurnaroundQC {
  passed: boolean;
  score: number;
  issues: string[];
  reason?: string;
  attempts?: number | null;
  source_photo_audit?: "applied" | "skipped_identity_disabled" | "not_applicable" | null;
  source_photo_count?: number;
  panels_replaced_post_audit?: boolean;
  replaced_panels?: string[];
  post_composition_audit?: PostCompositionAuditStatus | null;
  post_composition_passed?: boolean | null;
}

export type TurnaroundPanelSource = "original" | "ai_generated";

export interface PreplanTurnaround {
  character?: string | null;
  state?: string | null;
  mode?: ReferenceSeedMode;
  layout?: string;
  sheet?: string | null;
  panels: Record<string, string>;
  panel_sources?: Record<string, TurnaroundPanelSource>;
  warnings?: string[];
  qc?: TurnaroundQC | null;
  staged_at?: number | null;
}

export interface ReferenceSet {
  sheet?: string | null;
  panels: Record<string, string>;
  video?: string | null;
  turnaround_qc?: TurnaroundQC | null;
}

export interface Character {
  name: string;
  appearance: string;
  invariants: string;
  wardrobe: WardrobeState[];
  references: Record<string, ReferenceSet>;
}

export interface SetDesign {
  name: string;
  sections: string[];
  description: string;
  set_dressing?: string[];
  movement: string;
  parent_set?: string | null;
  plate?: string | null;
  sheet?: string | null;
  panels?: Record<string, string>;
}

export interface DraftGridSheet {
  id: string;
  section?: string | null;
  layout: "2x2" | "3x2";
  sheet_path: string;
  shot_ids: string[];
  panel_paths: Record<string, string>;
  video_path?: string | null;
  created_at: string;
}

export interface PropDesign {
  id: string;
  name: string;
  description: string;
  sections: string[];
  plate?: string | null;
}

export interface CoverageFinding {
  noun: string;
  count: number;
  sections: string[];
  shot_ids: string[];
  suggested_command: string;
  entity_kind: "prop" | "set" | "character";
  declared: boolean;
  locked: boolean;
}

export interface AssetsLintResponse {
  findings: CoverageFinding[];
}

export interface InterruptComfyResponse {
  interrupted: boolean;
  demo_mode: boolean;
  detail: string;
}

export interface SectionBeat {
  section: string;
  emotion: string;
  visual_beat: string;
  camera_energy: string;
}

export interface SongInterpretation {
  meaning: string;
  tone: string;
  music_feel: string;
  visual_motifs: string[];
  section_beats: SectionBeat[];
}

export interface WorldFact {
  entity: string;
  attribute: string;
  value: string;
  start_shot: number;
  irreversible: boolean;
}

export interface VisualBible {
  interpretation?: SongInterpretation | null;
  concept: string;
  style: string;
  palette: string;
  lighting: string;
  negative_prompt: string;
  settings: SetDesign[];
  props?: PropDesign[];
  exclusions?: string[];
  world_facts?: WorldFact[];
  rules: string[];
}

export interface Manifest {
  schema_version: number;
  mode?: ProjectMode;
  title: string;
  duration: number;
  fps: number;
  created_at: string;
  updated_at: string;
  character?: Character;
  characters?: Record<string, Character>;
  visual_bible: VisualBible;
  chapters?: MixChapter[];
  shots: Shot[];
  draft_grids?: DraftGridSheet[];
  total_generations: number;
}

export function getPrimaryCharacter(manifest?: Manifest | null): Character | null {
  if (!manifest) return null;
  if (manifest.character) return manifest.character;
  const entries = Object.values(manifest.characters || {});
  return entries.length > 0 ? entries[0] : null;
}

export interface PromptClampRecord {
  axis: string;
  requested: string;
  clamped_to: string;
  constraint: "content_safety" | "model_capabilities" | "lipsync_framing_floor" | string;
  reason: string;
}

export interface ShotSpec {
  framing?: string | null;
  camera_angle?: string;
  camera_move?: string;
  face_visibility?: string;
  mouth_state?: string | null;
  lighting_override?: string | null;
  identity_anchor_mode?: string | null;
  still_scene?: string;
  motion_action?: string;
  diegetic_text?: string | null;
  atmosphere_cue?: string;
  negative_additions?: string[];
}

export interface RawPromptOverride {
  still?: string | null;
  motion?: string | null;
  bypass_structured_render?: boolean;
}

export interface ComposedShotPrompts {
  shot_id: string;
  composed_still_prompt: string;
  composed_motion_prompt: string;
  effective_still_scene?: string;
  effective_motion_action?: string;
  resolved_framing?: string | null;
  resolved_camera_move?: string | null;
  clamps?: PromptClampRecord[];
}

export interface RunEventItem {
  kind: string;
  asset: string;
  shot_id: string;
  attempt: number;
  strategy: string;
  passed?: boolean | null;
  score?: number | null;
  issues: string[];
  error?: string | null;
  generations_used: number;
  message: string;
}

export type MixVisualSource = "clips" | "stills";
export type MixVisualPacing = "visual_acts" | "living_scene" | "unified_pool" | "per_track";
export type MixLoopBlend = "xfade" | "smoothstep";
export type MixHudPosition = "bottom_left" | "bottom_right" | "top_left" | "top_right";
export type FinalRenderResolution = "720p" | "1080p";
export type FinalRenderStatus = "queued" | "running" | "completed" | "failed" | "cancelled";
export type AutopilotStatus = "queued" | "running" | "paused" | "completed" | "failed";

export interface AutopilotJob {
  status: AutopilotStatus;
  draft: boolean;
  current_step: string;
  step_index: number;
  total_steps: number;
  completed_shots: number;
  total_shots: number;
  current_shot_id?: string | null;
  output_path?: string | null;
  error?: string | null;
  started_at: string;
  finished_at?: string | null;
}

export interface LiveProgressInfo {
  active: boolean;
  operation?: string | null;
  label?: string | null;
  shot_id?: string | null;
  attempt?: number | null;
  completed_items: number;
  total_items: number;
  comfy_state?: string | null;
  step?: number | null;
  total_steps?: number | null;
  percent?: number | null;
  overall_percent?: number | null;
  node?: string | null;
  queue_position?: number | null;
  elapsed_seconds: number;
  message?: string | null;
}

export interface FinalRenderJob {
  status: FinalRenderStatus;
  resolution: FinalRenderResolution;
  width: number;
  height: number;
  mode: "upscale" | "regenerate";
  completed_shots: number;
  total_shots: number;
  current_shot_id?: string | null;
  output_path?: string | null;
  error?: string | null;
  started_at: string;
  finished_at?: string | null;
}

export interface ProjectSummary {
  id: string;
  title: string;
  music_style: string;
  director_guidance: string;
  demo_mode: boolean;
  mode?: ProjectMode;
  stage: ProjectStage;
  prompts_approved: boolean;
  video_prompts_approved: boolean;
  shot_count: number;
  chapter_count?: number;
  final_render_status?: FinalRenderStatus | null;
  autopilot_status?: AutopilotStatus | null;
  created_at: string;
  updated_at: string;
}

export type LlmProvider = string;

export interface ProviderSelectOption {
  value: string;
  label: string;
}

export interface ConfigFieldSchema {
  key: string;
  label: string;
  field_type: "text" | "secret" | "url" | "select" | "string_list";
  required?: boolean;
  placeholder?: string;
  hint?: string;
  default?: unknown;
  options?: ProviderSelectOption[];
  visible_when?: Record<string, string | string[]> | null;
}

export interface ProviderActionSchema {
  id: string;
  label: string;
  description?: string;
  input_fields?: ConfigFieldSchema[];
}

export interface ProviderMetadata {
  id: string;
  display_name: string;
  capability: "llm" | "media_engine" | "transcription" | "audio_analysis" | string;
  description?: string;
  is_local: boolean;
  uses_base_url: boolean;
  requires_base_url: boolean;
  default_base_url_placeholder?: string;
  model_placeholder?: string;
  supports_streaming: boolean;
  supports_vision: boolean;
  supports_audio: boolean;
  config_fields: ConfigFieldSchema[];
  actions: ProviderActionSchema[];
}

export interface ProviderActionRequest {
  payload?: Record<string, unknown>;
  base_url?: string | null;
}

export interface ProviderActionResponse {
  ok: boolean;
  detail: string;
  data?: Record<string, unknown>;
}

export type ComfyAuthType = "none" | "bearer" | "basic" | "header";
export type VocalsMode = "auto" | "solo" | "multi";
export type ReferenceNotation = "prose" | "tags";
export type LlmErrorKind =
  | ""
  | "auth"
  | "quota"
  | "rate_limit"
  | "not_found"
  | "unreachable"
  | "error";

export interface StudioSettings {
  media_engine_id: string;
  provider_configs: Record<string, Record<string, unknown>>;
  has_secrets: Record<string, Record<string, boolean>>;
  env_secrets: Record<string, Record<string, boolean>>;
  env_allowed_hosts: string[];

  llm_provider: LlmProvider;
  llm_model: string | null;
  llm_base_url: string | null;
  llm_stream: boolean;
  llm_max_tokens?: number | null;

  qc_llm_provider: LlmProvider | null;
  qc_llm_model: string | null;
  qc_llm_base_url: string | null;
  qc_llm_stream: boolean;

  audio_listen: AudioListenMode;
  audio_llm_provider: LlmProvider | null;
  audio_llm_model: string | null;
  audio_llm_base_url: string | null;
  audio_llm_stream: boolean;
}

export interface UpdateStudioSettingsRequest {
  media_engine_id?: string;
  provider_configs?: Record<string, Record<string, unknown>>;
  provider_secrets?: Record<string, Record<string, string>>;

  llm_provider?: LlmProvider;
  llm_model?: string | null;
  llm_base_url?: string | null;
  llm_stream?: boolean;
  llm_max_tokens?: number | null;

  qc_llm_provider?: LlmProvider | "" | null;
  qc_llm_model?: string | null;
  qc_llm_base_url?: string | null;
  qc_llm_stream?: boolean;

  audio_listen?: AudioListenMode;
  audio_llm_provider?: LlmProvider | "" | null;
  audio_llm_model?: string | null;
  audio_llm_base_url?: string | null;
  audio_llm_stream?: boolean;
}

export interface TestLlmRequest {
  provider?: LlmProvider;
  model?: string | null;
  base_url?: string | null;
  api_key?: string | null;
  stream?: boolean;
  check_vision?: boolean;
}

export interface TestLlmResponse {
  ok: boolean;
  provider: string;
  model: string;
  json_ok: boolean;
  json_detail: string;
  json_error_kind?: LlmErrorKind;
  json_seconds: number;
  vision: string;
  vision_detail: string;
  vision_error_kind?: LlmErrorKind;
  vision_seconds: number;
}

export interface PullOllamaModelRequest {
  model: string;
  base_url?: string | null;
}

export interface PullOllamaModelResponse {
  ok: boolean;
  model: string;
  detail: string;
}

export interface ComfyWiringIssue {
  label: string;
  detail: string;
}

export interface ComfyWiringReport {
  url: string;
  reachable: boolean;
  node_count?: number | null;
  comfy_error?: string | null;
  workflows_ok: string[];
  missing_exports: string[];
  issues: ComfyWiringIssue[];
  ok: boolean;
}

export interface AutoOptimizeRequest {
  comfy_url?: string | null;
  llm_enabled?: boolean;
  apply?: boolean;
  respect_existing?: boolean;
}

export interface AutoOptimizeResult {
  cache_enabled: boolean;
  dedup_uploads: boolean;
  sort_batch_for_cache: boolean;
  min_free_vram_gb?: number | null;
  vision_blind_observer: boolean;
  in_place_repair: boolean;
  probed_vram_total_gb?: number | null;
  probed_vram_free_gb?: number | null;
  comfy_reachable: boolean;
  applied: boolean;
  project?: ProjectDetail | null;
}

export interface EngineSettingsUpdate {
  demo_mode: boolean;
  mode?: ProjectMode;
  auto_tune?: boolean;
  comfy_url?: string;
  llm_provider?: LlmProvider;
  llm_model?: string;
  llm_base_url?: string;
  llm_enabled?: boolean;
  llm_stream?: boolean;
  llm_max_tokens?: number | null;
  auto_optimize?: boolean;
  lipsync_backend?: LipsyncBackend;
  mix_config?: MixConfigUpdate;
}

export type AudioListenMode = "auto" | "always" | "never";
export type VideoEncoder = "libx264" | "auto" | "h264_nvenc" | "h264_videotoolbox";

export interface OptionalLlmConfig {
  provider: LlmProvider;
  model?: string | null;
  base_url?: string | null;
  stream?: boolean;
}

export interface PipelineSettings {
  vocals?: VocalsMode;
  closeup_face_panel?: boolean;
  reference_background?: ReferenceBackground;
  reference_layout?: ReferenceSheetLayout;
  llm_stream?: boolean;
  llm_max_tokens?: number | null;
  phrase_dp_slicing: boolean;
  prefer_vocal_onset: boolean;
  min_clip_seconds?: number;
  broll_min_clip_seconds?: number | null;
  audio_listen?: AudioListenMode;
  audio_llm?: OptionalLlmConfig | null;
  max_props?: number;
  opening_seconds?: number;
  pin_character_details?: boolean;
  audio_vae_offset_seconds: number;
  audio_mirror_pad: boolean;
  sync_delay_compensation: boolean;
  lipsync_min_confidence: number;
  desync_face_fraction_min: number;
  transition: TransitionMode;
  transition_seconds: number;
  color_grade: ColorGradePreset;
  film_grain: number;
  step_down_fps?: number | null;
  fps_rational?: string | null;
  paper_grain_strength?: number;
  letterbox_aspect?: LetterboxAspect;
  color_drift_correction: boolean;
  live_action_color_match?: boolean;
  strip_metadata: boolean;
  encoder?: VideoEncoder;
  assembly_workers?: number;
  assembly_intercut?: boolean;
  assembly_intercut_min_intensity?: number;
  assembly_intercut_anticipation_frames?: number;
  qc_llm?: OptionalLlmConfig | null;
  vision_identity?: boolean;
  vision_spec?: number | null;
  vision_artifacts?: number | null;
  vision_character?: number | null;
  vision_blind_observer: boolean;
  opening_threshold_margin?: number;
  opening_extra_attempts?: number;
  keep_still_on_video_fail?: boolean;
  max_still_restarts?: number;
  max_gpu_seconds_per_run?: number | null;
  in_place_repair: boolean;
  lipsync_fallback_mode: LipsyncFallbackMode;
  smart_cutaway_rescue: boolean;
  smart_cutaway_max_correlation: number;
  /** Null when the installed mvdirector predates the option (it cannot be changed then). */
  keep_vision_passing_lipsync?: boolean | null;
  /** Null when the installed mvdirector predates the option (it cannot be changed then). */
  cleanup_after_download?: boolean | null;
  reference_notation?: ReferenceNotation;
  lipsync_workflow?: string | null;
  upscale_workflow?: string | null;
  hero_video_workflow?: string | null;
  broll_video_workflow?: string | null;
  plates_image_workflow?: string | null;
  draft_video_workflow?: string | null;
  skin_fix_workflow?: string | null;
  i2v_fps?: number | null;
  nag_enabled?: boolean;
  cache_enabled: boolean;
  dedup_uploads: boolean;
  sort_batch_for_cache: boolean;
  min_free_vram_gb?: number | null;
  max_prompt_chars?: number | null;
  mix_visual_source?: MixVisualSource;
  mix_visual_pacing?: MixVisualPacing;
  mix_clips_per_segment?: number;
  mix_clip_seconds?: number;
  mix_xfade_seconds?: number;
  mix_loop_blend?: MixLoopBlend;
  mix_beat_pulse?: number;
  mix_hud_enabled?: boolean;
  mix_hud_show_title?: boolean;
  mix_hud_watermark?: string;
  mix_hud_show_spectrum?: boolean;
  mix_hud_position?: MixHudPosition;
}

export type PipelineSettingsUpdate = Partial<Omit<PipelineSettings, "min_clip_seconds">>;

export interface ExtraStatus {
  name: string;
  installed: boolean;
  purpose: string;
}

export interface OllamaProbe {
  url: string;
  reachable: boolean;
  models: string[];
  error?: string | null;
}

export interface ComfyProbe {
  url: string;
  reachable: boolean;
  devices: string[];
  vram_total_gb?: number | null;
  vram_free_gb?: number | null;
  comfy_version?: string | null;
  error?: string | null;
}

export interface EnvironmentReport {
  python_version: string;
  platform_label: string;
  ffmpeg_ok: boolean;
  ffprobe_ok: boolean;
  tools_ok: boolean;
  ffmpeg_version?: string | null;
  ffmpeg_compatible?: boolean;
  ffmpeg_error?: string | null;
  available_encoders?: string[];
  extras: ExtraStatus[];
  ollama: OllamaProbe;
  comfy: ComfyProbe;
}

export interface WorkflowCapabilities {
  r2v_lipsync: boolean;
  r2v_i2v: boolean;
  upscale_configured: boolean;
  upscale_ready: boolean;
  upscale_latent_refine: boolean;
  available_workflows: string[];
}

export interface SectionMarkerItem {
  label: string;
  start: number;
  end: number;
}

export interface ProjectDetail {
  id: string;
  title: string;
  music_style: string;
  director_guidance: string;
  exclusions?: string[];
  demo_mode: boolean;
  mode?: ProjectMode;
  auto_tune?: boolean;
  stage: ProjectStage;
  prompts_approved: boolean;
  video_prompts_approved: boolean;
  still_approvals: Record<string, string>;
  video_approvals: Record<string, string>;
  last_events: RunEventItem[];
  assembled_video_path?: string | null;
  assembled_video_version?: string | null;
  assembled_video_stale?: boolean;
  assembled_stale_shot_ids?: string[];
  final_render?: FinalRenderJob | null;
  autopilot?: AutopilotJob | null;
  max_lipsync_share?: number | null;
  max_broll_share?: number | null;
  video_style?: VideoStyle;
  section_markers?: SectionMarkerItem[];
  unmatched_section_markers?: string[];
  pipeline_settings?: PipelineSettings;
  workflow_capabilities?: WorkflowCapabilities;
  comfy_url?: string;
  llm_provider?: LlmProvider;
  llm_model?: string;
  llm_base_url?: string | null;
  llm_enabled?: boolean;
  llm_stream?: boolean;
  llm_max_tokens?: number | null;
  lipsync_backend?: LipsyncBackend;
  mix_config?: MixConfig;
  cached_segments_count?: number;
  chapters_sidecar_path?: string | null;
  youtube_chapters_text?: string | null;
  youtube_chapters_warnings?: string[];
  created_at: string;
  updated_at: string;
  inputs: InputsStatus;
  analysis?: Analysis | null;
  manifest?: Manifest | null;
  /** Changes on every (re-)plan; echo as `base_plan_id` when saving a blueprint draft. */
  plan_id?: string | null;
  /** Shot id -> when a still was picked by hand from its other takes (ISO time). */
  still_chosen_at?: Record<string, string>;
  composed_prompts: Record<string, ComposedShotPrompts>;
  reference_candidates: string[];
  turnaround_qc?: Record<string, TurnaroundQC>;
  reference_panel_sources?: Record<string, Record<string, TurnaroundPanelSource>>;
  reference_turnaround_warnings?: Record<string, string[]>;
  turnaround_auto_preserve_uploaded_angles?: boolean;
  preplan_turnarounds?: Record<string, PreplanTurnaround>;
  plate_candidates: string[];
  prop_candidates?: string[];
  opening_shot_ids?: string[];
  shot_lipsync_inspection?: Record<string, ShotLipsyncInspection>;
  qc_report_markdown?: string | null;
}

export interface CropBox {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface DetectedBandMember {
  index: number;
  face_box: CropBox;
  crop_box: CropBox;
  suggested_id: string;
  suggested_name: string;
}

export interface DetectBandMembersResponse {
  upload_id: string;
  group_image_path: string;
  image_width: number;
  image_height: number;
  members: DetectedBandMember[];
  warning?: string | null;
}

export interface BandMemberCommit {
  id: string;
  name: string;
  crop_box: CropBox;
  is_primary?: boolean;
  appearance?: string;
  invariants?: string;
}

export interface TuneAdjustment {
  key: string;
  current: unknown;
  recommended: unknown;
  reason: string;
  applied?: boolean;
}

export interface TuneResult {
  profile: TrackProfile;
  adjustments: TuneAdjustment[];
  applied_to_yaml: boolean;
  report: string;
  project: ProjectDetail;
}

export interface PrepareResult {
  tempo_bpm: number;
  duration: number;
  vocal_windows: number;
  transcribed_words: number;
  inferred_with_llm: boolean;
  project: ProjectDetail;
}

export interface SuggestedShotFix {
  shot_id: string;
  still_prompt?: string | null;
  motion_prompt?: string | null;
  framing?: Framing | null;
  shot_type?: ShotType | null;
  setting?: string | null;
  target_asset: "still" | "video" | "prompt_only";
  rationale: string;
  suggested_bible_rule?: string | null;
  repair_instruction?: string | null;
}

export interface ApplySuggestedFixRequest {
  shot_id: string;
  still_prompt?: string | null;
  motion_prompt?: string | null;
  framing?: Framing | null;
  shot_type?: ShotType | null;
  setting?: string | null;
  target_asset?: "still" | "video" | "prompt_only";
  regenerate_now?: boolean;
  rationale?: string;
  suggested_bible_rule?: string | null;
  repair_instruction?: string | null;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  shot_id?: string | null;
  suggested_fix?: SuggestedShotFix | null;
  created_at: string;
}

export interface CleanupPlan {
  superseded_count: number;
  orphaned_count: number;
  file_count: number;
  size_bytes: number;
  files: string[];
  deleted: boolean;
}

export type ShortsProfile = "single_song" | "short_medium_mix" | "full_mix";
export type ShortsAspectRatio = "9:16" | "16:9";
export type ShortsReframeMode = "crop" | "blur_pad";
export type ShortsSourceKind = "auto" | "final_master" | "draft_preview";
export type ShortsCategory =
  | "drop"
  | "vocal_hook"
  | "bridge"
  | "switch_up"
  | "emotional_lyric"
  | "seamless_loop"
  | "visual_breakdown"
  | "seamless_transition"
  | "peak_drop"
  | "tracklist_reveal"
  | "vibe_anchor"
  | "hidden_gem"
  | "mini_medley"
  | "beat_matched_handoff"
  | "mood_shift"
  | "opening_anchor"
  | "closing_anchor"
  | "highlight";

export interface ShortSegment {
  start: number;
  end: number;
  label: string;
  chapter_id?: string | null;
}

export interface ShortsProfileInfo {
  id: ShortsProfile;
  label: string;
  min_clips: number;
  max_clips: number;
  scale_max_clips: number;
  default_clips: number;
  min_seconds: number;
  max_seconds: number;
  default_reframe: ShortsReframeMode;
  rollout_pacing: string;
  strategy_summary: string;
}

export interface PlannedShort {
  id: string;
  title: string;
  category: ShortsCategory;
  category_label: string;
  reason: string;
  start: number;
  end: number;
  duration: number;
  score: number;
  section?: string | null;
  chapter_ids: string[];
  lyric_excerpt?: string | null;
  hook_text?: string | null;
  bar_count?: number | null;
  is_loop?: boolean;
  rollout_day?: number;
  segments?: ShortSegment[];
}

export interface ShortClip extends PlannedShort {
  aspect_ratio: ShortsAspectRatio;
  reframe_mode: ShortsReframeMode;
  video_path: string;
  thumbnail_path?: string | null;
  created_at: string;
}

export interface ShortsPlan {
  source_kind: "final_master" | "draft_preview";
  source_video_path: string;
  source_duration: number;
  profile: ShortsProfileInfo;
  clips: PlannedShort[];
}

export interface ShortsState {
  available: boolean;
  source_kind?: "final_master" | "draft_preview" | null;
  source_video_path?: string | null;
  source_duration?: number | null;
  profile?: ShortsProfileInfo | null;
  aspect_ratio?: ShortsAspectRatio | null;
  reframe_mode?: ShortsReframeMode | null;
  generated_at?: string | null;
  clips: ShortClip[];
}

export interface GenerateShortsPayload {
  clip_count?: number;
  min_duration?: number;
  max_duration?: number;
  profile_override?: ShortsProfile;
  source?: ShortsSourceKind;
  aspect_ratio?: ShortsAspectRatio;
  reframe_mode?: ShortsReframeMode;
  clips?: Array<{
    start: number;
    end: number;
    title: string;
    category: ShortsCategory;
    reason?: string;
    section?: string | null;
    chapter_ids?: string[];
    lyric_excerpt?: string | null;
    hook_text?: string | null;
    bar_count?: number | null;
    is_loop?: boolean;
    rollout_day?: number;
    segments?: ShortSegment[];
  }>;
}

export interface AssistantChatResponse {
  message: ChatMessage;
  on_topic: boolean;
  applied: boolean;
  project: ProjectDetail;
}

export function getActiveAttempt(state: AssetState): Attempt | null {
  if (state.selected_attempt !== null && state.selected_attempt !== undefined) {
    const found = state.attempts.find((a) => a.number === state.selected_attempt);
    if (found) return found;
  }
  return state.attempts.length > 0 ? state.attempts[state.attempts.length - 1] : null;
}

const VALID_FRAMING_VALUES: ReadonlySet<string> = new Set([
  "close_up",
  "medium_close",
  "medium",
  "wide",
]);

export function getEffectiveFraming(shot: Shot): Framing {
  const candidates = [shot.still?.retry_override?.framing, shot.spec?.framing, shot.framing];
  for (const cand of candidates) {
    if (typeof cand === "string" && VALID_FRAMING_VALUES.has(cand)) {
      return cand as Framing;
    }
  }
  return shot.framing;
}

export function getEffectiveStillScene(
  shot: Shot,
  composedPrompts?: Readonly<Record<string, ComposedShotPrompts>> | null
): string {
  const fromApi = composedPrompts?.[shot.id]?.effective_still_scene;
  if (fromApi !== undefined && fromApi.length > 0) return fromApi;
  return shot.still?.prompt_override?.trim() || shot.still_prompt || "";
}

export function getEffectiveMotionAction(
  shot: Shot,
  composedPrompts?: Readonly<Record<string, ComposedShotPrompts>> | null
): string {
  const fromApi = composedPrompts?.[shot.id]?.effective_motion_action;
  if (fromApi !== undefined && fromApi.length > 0) return fromApi;
  if (shot.video?.prompt_override?.trim()) return shot.video.prompt_override.trim();
  if (shot.driving_video && shot.driving_video_prompt?.trim()) {
    return shot.driving_video_prompt.trim();
  }
  return shot.motion_prompt || "";
}

export function mergeRetryOverrides(
  stillOverride?: RetryOverride | null,
  videoOverride?: RetryOverride | null
): RetryOverride | null {
  if (!stillOverride && !videoOverride) return null;
  if (!stillOverride) return videoOverride ?? null;
  if (!videoOverride) return stillOverride;
  const unbindProps = Array.from(
    new Set([...(stillOverride.unbind_props ?? []), ...(videoOverride.unbind_props ?? [])])
  );
  return {
    unbind_props: unbindProps,
    drop_plate: stillOverride.drop_plate,
    plate_angle: stillOverride.plate_angle ?? null,
    framing: stillOverride.framing ?? null,
    face_visibility: stillOverride.face_visibility ?? null,
    camera_move: videoOverride.camera_move ?? stillOverride.camera_move ?? null,
  };
}

export function formatRetryOverrideChips(override?: RetryOverride | null): string[] {
  if (!override) return [];
  const chips: string[] = [];
  if (override.drop_plate) chips.push("Plate dropped");
  if (override.plate_angle) chips.push(`Plate: ${override.plate_angle}`);
  if (override.framing) chips.push(`Framing: ${override.framing.replace(/_/g, " ")}`);
  if (override.face_visibility) {
    chips.push(`Face: ${override.face_visibility.replace(/_/g, " ")}`);
  }
  if (override.camera_move) chips.push(`Camera: ${override.camera_move.replace(/_/g, " ")}`);
  for (const pid of override.unbind_props ?? []) {
    if (pid) chips.push(`Unbound prop: ${pid}`);
  }
  return chips;
}

// --- Audio Mix Studio (WeaveShift) -------------------------------------------

export interface ScoringProfile {
  name: string;
  description: string;
  weights: Record<string, number>;
  preferences: Record<string, number | boolean>;
  limits: Record<string, number>;
}

export interface MixCapabilities {
  demucs_allowed: boolean;
  demucs_installed: boolean;
  demucs_available: boolean;
  max_upload_mb: number;
  max_track_duration_sec: number;
  max_setlist_total_duration_sec: number;
  builtin_profiles: string[];
}

export interface MixTrackInfo {
  id: string;
  filename: string;
  samplerate: number;
  channels: number;
  subtype: string;
  format: string;
  duration_sec: number;
  lossless: boolean;
}

export interface TrackMismatch {
  field: string;
  first_track_id: string;
  first_value: unknown;
  track_id: string;
  value: unknown;
}

export interface ValidateTrackSetResponse {
  compatible: boolean;
  mismatches: TrackMismatch[];
}

export type MixJobKind =
  | "plan_two_track"
  | "execute_two_track"
  | "preview_two_track"
  | "plan_setlist"
  | "execute_setlist"
  | "preview_setlist";

export type MixJobStatus =
  | "queued"
  | "analyzing"
  | "scoring"
  | "rendering"
  | "done"
  | "failed";

export type TwoTrackMode =
  | "all"
  | "vocal_safe"
  | "beat_aligned"
  | "quick_cut"
  | "smooth"
  | "profile"
  | "vocal_ducked"
  | "long_blend";

export type SetlistMode =
  | "recommended"
  | "vocal_safe"
  | "beat_aligned"
  | "quick_cut"
  | "smooth"
  | "profile"
  | "vocal_ducked"
  | "long_blend"
  | "natural";

export type VocalMethod = "auto" | "heuristic" | "none" | "demucs";
export type OutputFormat = "wav" | "mp3";

export interface CandidateTransitionTiming {
  a_fade_start_sec: number;
  a_cut_sec: number;
  b_cue_sec: number;
  overlap_sec: number;
  b_gain_db: number;
  trim_a_tail_sec: number;
  new_song_starts_in_mix_sec: number;
  new_song_starts_in_mix_timestamp: string;
  track_b_source_cue_timestamp: string;
}

export interface CandidateComponentScores {
  vocal_collision_risk: number;
  beat_alignment: number;
  energy: number;
  placement: number;
  loudness: number;
  compatibility: number;
}

export interface RankedCandidate {
  rank: number;
  name: string;
  score: number;
  recommendation: "recommended" | "alternate";
  verdict: string;
  transition: CandidateTransitionTiming;
  component_scores: CandidateComponentScores;
  notes: string[];
}

export interface TwoTrackPlanResult {
  recommended_name: string;
  ranked: RankedCandidate[];
  track_a_title?: string;
  track_b_title?: string;
  track_a_info: Record<string, unknown>;
  track_b_info: Record<string, unknown>;
}

export interface TwoTrackExecuteResult {
  output_file_id: string;
  snippet_file_id: string;
  candidate_name?: string;
  output_format?: OutputFormat;
}

export interface SetlistJunction {
  index: number;
  from_title: string;
  to_title: string;
  selected_candidate: string;
  override_mode: string | null;
  mix_transition_start_sec: number;
  next_track_source_zero_in_mix_sec?: number;
  ranked: RankedCandidate[];
}

export interface SetlistPlanResult {
  tracks: string[];
  junctions: SetlistJunction[];
  wav_infos: Record<string, unknown>[];
  track_source_zero_in_mix_sec?: number[];
}

export interface SnippetInfo {
  junction_index: number;
  label: string;
  file_id: string;
}

export interface SetlistExecuteResult {
  output_file_id: string;
  duration_sec: number;
  final_gain_db: number;
  output_format?: OutputFormat;
  snippets: SnippetInfo[];
}

export interface MixJob<TResult = Record<string, unknown>> {
  id: string;
  kind: MixJobKind;
  status: MixJobStatus;
  profile_name: string | null;
  plan_job_id: string | null;
  result: TResult | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface VideoCueRow {
  title: string;
  bpm_detected: number | null;
  duration_sec: number;
  final_start_sec: number | null;
  transition_out_sec: number | null;
  first_lift_sec: number | null;
  first_lift_final_sec: number | null;
  main_peak_sec: number | null;
  main_peak_final_sec: number | null;
  second_peak_sec: number | null;
  second_peak_final_sec: number | null;
  breakdown_sec: number | null;
  breakdown_final_sec: number | null;
  confidence: string;
  notes: string;
}

export interface VideoCueSheet {
  plan_job_id: string;
  cues: VideoCueRow[];
  csv_file_id: string;
}

export interface SendMixToVideoRequest {
  target_project_id?: string | null;
  title?: string;
  music_style?: string;
  director_guidance?: string;
  demo_mode?: boolean;
  video_style?: VideoStyle;
  include_timeline_in_guidance?: boolean;
  mix_config?: MixConfigUpdate;
}
