// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useState } from "react";
import { CheckCircle2, HelpCircle, KeyRound, Server, Settings, Sparkles, X } from "lucide-react";
import { api } from "../api";
import type {
  AudioListenMode,
  ComfyAuthType,
  ComfyWiringReport,
  EngineSettingsUpdate,
  EnvironmentReport,
  LipsyncFallbackMode,
  LlmErrorKind,
  LlmProvider,
  OptionalLlmConfig,
  PipelineSettingsUpdate,
  ProjectDetail,
  ReferenceNotation,
  StudioSettings,
  TestLlmResponse,
  UpdateStudioSettingsRequest,
  VocalsMode,
} from "../types";

interface SettingsModalProps {
  open: boolean;
  project: ProjectDetail | null;
  allowDemoMode?: boolean;
  onClose: () => void;
  onUpdateEngineSettings: (data: EngineSettingsUpdate) => Promise<void>;
  onUpdatePipelineSettings?: (data: PipelineSettingsUpdate) => Promise<void>;
}

type SettingsTab = "studio" | "project" | "advanced";

const LLM_PROVIDERS: Array<{ value: LlmProvider; label: string; modelHint: string }> = [
  { value: "ollama", label: "Ollama (local / LAN)", modelHint: "gemma3:12b" },
  { value: "anthropic", label: "Anthropic (Claude)", modelHint: "claude-sonnet-4-20250514" },
  { value: "openai", label: "OpenAI", modelHint: "gpt-4o" },
  { value: "gemini", label: "Google Gemini", modelHint: "gemini-2.5-flash" },
  { value: "openai_compatible", label: "OpenAI-Compatible", modelHint: "model-name" },
];

const COMFY_AUTH_TYPES: Array<{ value: ComfyAuthType; label: string }> = [
  { value: "none", label: "None (open / local)" },
  { value: "basic", label: "Login & Password (HTTP Basic Auth)" },
  { value: "bearer", label: "Bearer Token (Authorization: Bearer)" },
  { value: "header", label: "Custom Header (e.g. X-API-Key)" },
];

interface HelpEntry {
  title: string;
  what: string;
  on: string;
  off: string;
}

const ADVANCED_HELP: Record<string, HelpEntry> = {
  cache_enabled: {
    title: "Render Cache",
    what: "Saves generated frames and clips keyed by exact prompt, seed, and inputs under .comfy_cache.",
    on: "Turn ON if you iterate or re-run often — unchanged shots load instantly without spending GPU time.",
    off: "Leave OFF if disk space is tight or you always want fresh renders from scratch.",
  },
  dedup_uploads: {
    title: "Deduplicate Reference Uploads",
    what: "Hashes cast sheets, set plates, and props before uploading to ComfyUI so identical files are sent once.",
    on: "Turn ON for remote, LAN, or cloud GPUs to eliminate repeated upload latency between shots.",
    off: "Leave OFF when ComfyUI runs locally on the same machine (auto-configured for localhost).",
  },
  sort_batch_for_cache: {
    title: "Optimize Batch Order",
    what: "Groups shots sharing the same workflow, setting, or reference image together during generation.",
    on: "Turn ON to keep ComfyUI text encoders and reference caches warm for faster batch runs.",
    off: "Leave OFF if you prefer shots to render strictly in chronological song order.",
  },
  vision_blind_observer: {
    title: "Strict Double-Check Vision QC",
    what: "Runs a two-pass vision AI audit where pass 1 describes the image blind and pass 2 checks for errors.",
    on: "Turn ON for maximum accuracy catching subtle hallucinations or costume drift without confirmation bias.",
    off: "Leave OFF for faster, lower-cost single-pass vision QC during quick drafts.",
  },
  in_place_repair: {
    title: "Targeted Still Repair",
    what: "When a still nearly passes QC, edits the existing image in place instead of regenerating from scratch.",
    on: "Turn ON to preserve a great composition while fixing small flaws in fewer retries.",
    off: "Leave OFF if your ComfyUI still workflow does not accept reference-image editing.",
  },
  smart_cutaway_rescue: {
    title: "Smart Cutaway Rescue",
    what: "If a lip-sync shot still looks out of sync after retries, converts it into an atmospheric b-roll cutaway.",
    on: "Turn ON in Autopilot or fast turnarounds so a stubborn singing clip never ruins the final video.",
    off: "Leave OFF if you strictly want the singer on camera and prefer to fix it manually.",
  },
  keep_vision_passing_lipsync: {
    title: "Keep Good Singing Takes",
    what: "When a singing shot runs out of retries and its best take failed only lip-sync QC while passing Vision QC, keeps that take and queues it for review.",
    on: "Leave ON: lip-sync scoring misreads soft, whispered and reverb-heavy vocals, so a good-looking take is usually worth a look.",
    off: "Turn OFF to always apply the Lip-Sync Fallback below instead (a non-singing performance shot or b-roll).",
  },
  cleanup_after_download: {
    title: "Clean Up ComfyUI After Download",
    what: "Once SongFilm has saved a generated file, deletes its entry from ComfyUI's history so a long run does not fill the server's memory.",
    on: "Leave ON for long or unattended runs, especially on shared or rented GPUs.",
    off: "Turn OFF if you browse ComfyUI's own history or queue to inspect past jobs.",
  },
  audio_mirror_pad: {
    title: "Audio Mirror Tail Padding",
    what: "Pads the tail of short audio slices with a smooth mirrored waveform instead of hard silence.",
    on: "Turn ON if your joint audio-video model produces clicks or mouth freezes at the end of clips.",
    off: "Leave OFF by default unless you observe end-of-clip audio boundary artifacts.",
  },
  closeup_face_panel: {
    title: "Close-Up Face Detail Reference",
    what: "Uses the cropped face-detail panel as the primary reference on close-up shots for single-reference still workflows.",
    on: "Turn ON if your still workflow only accepts one reference_image and you want sharper facial likeness in tight close-ups.",
    off: "Leave OFF when your still workflow already exposes reference_image_2 or reference_face (which automatically binds both body and face).",
  },
  reference_notation: {
    title: "Reference Prompt Notation",
    what: "Controls how mvdirector references attached character, set, and starting-frame images in composed still and R2V video prompts.",
    on: "Use Tags (@image1 / @image2) for R2V models that expect explicit image/video tags (@image1 = starting frame, @image2+ = character/set refs).",
    off: "Use Prose (default) for models that understand natural-language phrases like 'first/second attached reference image'.",
  },
  vision_identity: {
    title: "Vision Face Identity Check",
    what: "Uses the vision LLM to compare a cropped singer face against the locked reference sheet (facial structure only) when using MediaPipe.",
    on: "Keep ON (default) to catch face drift in close-ups and clips — adds 1 vision LLM call per still/clip with a large face.",
    off: "Turn OFF on slow local Ollama models or tight API budgets if you want faster QC without the extra vision identity call.",
  },
  nag_enabled: {
    title: "Distilled Workflow NAG",
    what: "Enables ComfySwitchNode-gated Normalized Attention Guidance (e.g. LTX2_NAG / WanVideoNAG) on cfg=1 distilled video workflows whenever a negative prompt is present.",
    on: "Turn ON if your distilled LTX/Wan workflow includes a NAG switch node and you want stronger negative-prompt steering.",
    off: "Leave OFF (default) for standard workflows without NAG switch nodes.",
  },
  broll_min_clip_seconds: {
    title: "B-Roll Pacing Floor",
    what: "Sets a shorter minimum clip duration for high-intensity non-vocal B-roll passages while keeping sung lip-sync shots at or above min_clip_seconds (2.5s default).",
    on: "Set e.g. 1.2–2.0s for faster visual cuts during drops and instrumental breaks.",
    off: "Leave blank to use the same minimum duration as sung lip-sync shots.",
  },
  i2v_fps: {
    title: "Non-Lipsync I2V FPS",
    what: "Optional lower generation frame rate (must be < project FPS, e.g. 12 fps before 2× VFI) for non-lipsync I2V clips.",
    on: "Set to half FPS (e.g. 12) when your I2V workflow performs 2× frame interpolation for faster renders.",
    off: "Leave blank to render all video shots at full project FPS.",
  },
  max_props: {
    title: "Max Hero Props",
    what: "Maximum number of recurring hero props the planner can extract into Visual Bible props (0–30).",
    on: "Set higher (up to 30) for prop-heavy narratives; 3 is the default.",
    off: "Set to 0 to disable automatic hero prop declaration during planning.",
  },
  opening_seconds: {
    title: "Opening Hook Window",
    what: "Shots starting within the first N seconds of the song are treated as opening-hook priority shots (default 8.0s).",
    on: "Keeps opening shots prioritized in planning, review ordering, and extra retry budget.",
    off: "Set to 0 to disable opening-hook priority.",
  },
  opening_extra_attempts: {
    title: "Opening Extra Attempts",
    what: "Extra QC retry attempts granted to opening-hook shots on top of the base retry budget (default 2).",
    on: "Higher values improve first-impression quality on the opening seconds.",
    off: "Set to 0 to give opening shots the same retry budget as the rest of the video.",
  },
  opening_threshold_margin: {
    title: "Opening QC Margin",
    what: "Extra QC pass-threshold margin (0.0–0.3) applied to opening-hook shots.",
    on: "Raise (e.g. 0.05–0.10) to hold opening shots to a stricter automated QC bar.",
    off: "Leave at 0.0 for standard QC thresholds.",
  },
  keep_still_on_video_fail: {
    title: "Keep Still on Video Fail",
    what: "Preserves a QC-passed still frame when video generation fails or exhausts retries instead of regenerating the still.",
    on: "Keep ON (default) so video retries reuse the approved starting frame without wasting still renders.",
    off: "Turn OFF to allow regenerating the still frame if video generation fails.",
  },
  pin_character_details: {
    title: "Pin Character Details",
    what: "Pins Visual Bible character appearance and invariant details into composed still and motion prompts.",
    on: "Keep ON (default) for stronger character consistency across shots.",
    off: "Turn OFF if your workflow relies purely on reference images without repeated text traits.",
  },
};

function parseOptionalNumber(
  raw: string,
  label: string,
  opts?: { integer?: boolean }
): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) {
    throw new Error(`${label} must be a valid number.`);
  }
  if (opts?.integer && !Number.isInteger(parsed)) {
    throw new Error(`${label} must be a whole number.`);
  }
  return parsed;
}

function buildOptionalLlmPayload(
  provider: LlmProvider | "",
  model: string,
  baseUrl: string,
  stream: boolean
): OptionalLlmConfig | null {
  if (!provider) return null;
  return {
    provider,
    model: model.trim() || null,
    base_url: providerUsesBaseUrl(provider) ? baseUrl.trim() || null : null,
    stream: providerSupportsStream(provider) ? stream : false,
  };
}

function isLocalComfyUrl(url: string): boolean {
  const cleaned = url.trim().toLowerCase();
  if (!cleaned) return true;
  return /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\]|host\.docker\.internal)(:\d+)?(\/|$)/.test(
    cleaned
  );
}

function modelPlaceholderFor(provider: LlmProvider): string {
  return LLM_PROVIDERS.find((p) => p.value === provider)?.modelHint ?? "gemma3:12b";
}

function defaultModelForProvider(provider: LlmProvider): string {
  return provider === "openai_compatible" ? "" : modelPlaceholderFor(provider);
}

function providerUsesBaseUrl(provider: LlmProvider): boolean {
  return provider === "ollama" || provider === "openai_compatible";
}

function providerSupportsStream(provider: LlmProvider): boolean {
  return provider === "openai" || provider === "openai_compatible";
}

function llmErrorHint(kind?: LlmErrorKind, provider?: string): string | null {
  switch (kind) {
    case "auth":
      return "Authentication failed — check or re-enter your API key in Studio & Keys.";
    case "quota":
      return "Provider billing or quota is exhausted — check your account credits/plan.";
    case "rate_limit":
      return "Rate limited by the provider — wait a moment and retry.";
    case "not_found":
      return provider === "ollama"
        ? "Model is not installed on this Ollama server yet — click Pull Model below."
        : "Model name was not found on this provider — double-check the model ID.";
    case "unreachable":
      return "LLM server is unreachable — verify the server is running and the Base URL is correct.";
    default:
      return null;
  }
}

export const SettingsModal: React.FC<SettingsModalProps> = ({
  open,
  project,
  allowDemoMode = true,
  onClose,
  onUpdateEngineSettings,
  onUpdatePipelineSettings,
}) => {
  const [tab, setTab] = useState<SettingsTab>("studio");

  // Studio-wide connection & credentials state
  const [studio, setStudio] = useState<StudioSettings | null>(null);
  const [loadingStudio, setLoadingStudio] = useState(false);
  const [studioComfyUrl, setStudioComfyUrl] = useState("");
  const [studioAllowedHosts, setStudioAllowedHosts] = useState("");
  const [studioAuthType, setStudioAuthType] = useState<ComfyAuthType>("none");
  const [studioComfyUser, setStudioComfyUser] = useState("");
  const [studioComfyPassword, setStudioComfyPassword] = useState("");
  const [clearComfyPassword, setClearComfyPassword] = useState(false);
  const [studioComfyToken, setStudioComfyToken] = useState("");
  const [clearComfyToken, setClearComfyToken] = useState(false);
  const [studioComfyHeaderName, setStudioComfyHeaderName] = useState("X-API-Key");
  const [studioComfyOrgKey, setStudioComfyOrgKey] = useState("");
  const [clearComfyOrgKey, setClearComfyOrgKey] = useState(false);

  const [studioLlmProvider, setStudioLlmProvider] = useState<LlmProvider>("ollama");
  const [studioLlmModel, setStudioLlmModel] = useState("gemma3:12b");
  const [studioLlmBaseUrl, setStudioLlmBaseUrl] = useState("");
  const [studioLlmStream, setStudioLlmStream] = useState(false);
  const [studioQcLlmProvider, setStudioQcLlmProvider] = useState<LlmProvider | "">("");
  const [studioQcLlmModel, setStudioQcLlmModel] = useState("");
  const [studioQcLlmBaseUrl, setStudioQcLlmBaseUrl] = useState("");
  const [studioQcLlmStream, setStudioQcLlmStream] = useState(false);
  const [studioAudioListen, setStudioAudioListen] = useState<AudioListenMode>("auto");
  const [studioAudioLlmProvider, setStudioAudioLlmProvider] = useState<LlmProvider | "">("");
  const [studioAudioLlmModel, setStudioAudioLlmModel] = useState("");
  const [studioAudioLlmBaseUrl, setStudioAudioLlmBaseUrl] = useState("");
  const [studioAudioLlmStream, setStudioAudioLlmStream] = useState(false);
  const [anthropicKey, setAnthropicKey] = useState("");
  const [clearAnthropicKey, setClearAnthropicKey] = useState(false);
  const [openaiKey, setOpenaiKey] = useState("");
  const [clearOpenaiKey, setClearOpenaiKey] = useState(false);
  const [geminiKey, setGeminiKey] = useState("");
  const [clearGeminiKey, setClearGeminiKey] = useState(false);
  const [openaiCompatKey, setOpenaiCompatKey] = useState("");
  const [clearOpenaiCompatKey, setClearOpenaiCompatKey] = useState(false);
  const [studioStillPriceUsd, setStudioStillPriceUsd] = useState("");
  const [studioVideoPricePerSecUsd, setStudioVideoPricePerSecUsd] = useState("");
  const [studioWhisperModel, setStudioWhisperModel] = useState("");

  // Per-project engine & pipeline state
  const [draftDemoMode, setDraftDemoMode] = useState(true);
  const [draftComfyUrl, setDraftComfyUrl] = useState("");
  const [draftLlmProvider, setDraftLlmProvider] = useState<LlmProvider>("ollama");
  const [draftLlmModel, setDraftLlmModel] = useState("");
  const [draftLlmBaseUrl, setDraftLlmBaseUrl] = useState("");
  const [draftLlmEnabled, setDraftLlmEnabled] = useState(true);
  const [draftLlmStream, setDraftLlmStream] = useState(false);
  const [draftQcLlmProvider, setDraftQcLlmProvider] = useState<LlmProvider | "">("");
  const [draftQcLlmModel, setDraftQcLlmModel] = useState("");
  const [draftQcLlmBaseUrl, setDraftQcLlmBaseUrl] = useState("");
  const [draftQcLlmStream, setDraftQcLlmStream] = useState(false);
  const [draftAudioListen, setDraftAudioListen] = useState<AudioListenMode>("auto");
  const [draftAudioLlmProvider, setDraftAudioLlmProvider] = useState<LlmProvider | "">("");
  const [draftAudioLlmModel, setDraftAudioLlmModel] = useState("");
  const [draftAudioLlmBaseUrl, setDraftAudioLlmBaseUrl] = useState("");
  const [draftAudioLlmStream, setDraftAudioLlmStream] = useState(false);

  const [draftVocals, setDraftVocals] = useState<VocalsMode>("auto");
  const [draftCloseupFacePanel, setDraftCloseupFacePanel] = useState(false);
  const [draftReferenceNotation, setDraftReferenceNotation] = useState<ReferenceNotation>("prose");
  const [draftLipsyncWorkflow, setDraftLipsyncWorkflow] = useState("");
  const [draftUpscaleWorkflow, setDraftUpscaleWorkflow] = useState("");
  const [draftHeroVideoWorkflow, setDraftHeroVideoWorkflow] = useState("");
  const [draftBrollVideoWorkflow, setDraftBrollVideoWorkflow] = useState("");
  const [draftDraftVideoWorkflow, setDraftDraftVideoWorkflow] = useState("");
  const [draftPlatesImageWorkflow, setDraftPlatesImageWorkflow] = useState("");
  const [draftSkinFixWorkflow, setDraftSkinFixWorkflow] = useState("");
  const [draftI2vFps, setDraftI2vFps] = useState("");
  const [draftNagEnabled, setDraftNagEnabled] = useState(false);
  const [draftBrollMinClip, setDraftBrollMinClip] = useState("");
  const [draftCacheEnabled, setDraftCacheEnabled] = useState(false);
  const [draftDedupUploads, setDraftDedupUploads] = useState(false);
  const [draftSortBatch, setDraftSortBatch] = useState(false);
  const [draftMinFreeVram, setDraftMinFreeVram] = useState("");
  const [draftMaxPromptChars, setDraftMaxPromptChars] = useState("");
  const [draftAudioVaeOffset, setDraftAudioVaeOffset] = useState("0");
  const [draftAudioMirrorPad, setDraftAudioMirrorPad] = useState(false);
  const [draftVisionIdentity, setDraftVisionIdentity] = useState(true);
  const [draftVisionSpec, setDraftVisionSpec] = useState("");
  const [draftVisionArtifacts, setDraftVisionArtifacts] = useState("");
  const [draftVisionCharacter, setDraftVisionCharacter] = useState("");
  const [draftBlindObserver, setDraftBlindObserver] = useState(false);
  const [draftInPlaceRepair, setDraftInPlaceRepair] = useState(false);
  const [draftFallbackMode, setDraftFallbackMode] = useState<LipsyncFallbackMode>("performance");
  const [draftSmartCutaway, setDraftSmartCutaway] = useState(false);
  // Null when the installed mvdirector predates the option: the toggle is hidden and not saved.
  const [draftKeepVisionPassing, setDraftKeepVisionPassing] = useState<boolean | null>(null);
  const [draftCleanupAfterDownload, setDraftCleanupAfterDownload] = useState<boolean | null>(null);
  const [draftMaxProps, setDraftMaxProps] = useState("3");
  const [draftOpeningSeconds, setDraftOpeningSeconds] = useState("8");
  const [draftOpeningExtraAttempts, setDraftOpeningExtraAttempts] = useState("2");
  const [draftOpeningThresholdMargin, setDraftOpeningThresholdMargin] = useState("0");
  const [draftKeepStillOnVideoFail, setDraftKeepStillOnVideoFail] = useState(true);
  const [draftMaxStillRestarts, setDraftMaxStillRestarts] = useState("1");
  const [draftPinCharacterDetails, setDraftPinCharacterDetails] = useState(true);

  // Diagnostics & status
  const [envReport, setEnvReport] = useState<EnvironmentReport | null>(null);
  const [checkingEnv, setCheckingEnv] = useState(false);
  const [wiringReport, setWiringReport] = useState<ComfyWiringReport | null>(null);
  const [checkingWiring, setCheckingWiring] = useState(false);
  const [optimizing, setOptimizing] = useState(false);
  const [llmTestResult, setLlmTestResult] = useState<TestLlmResponse | null>(null);
  const [lastTestedLlmTarget, setLastTestedLlmTarget] = useState<{
    provider: LlmProvider;
    model: string;
    baseUrl: string;
    stream: boolean;
    checkVision?: boolean;
  } | null>(null);
  const [testingLlm, setTestingLlm] = useState(false);
  const [pullingModel, setPullingModel] = useState(false);
  const [pullNotice, setPullNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activeHelp, setActiveHelp] = useState<{
    key: string;
    left: number;
    top: number;
  } | null>(null);

  const hydrateStudioDraft = (data: StudioSettings) => {
    setStudio(data);
    setStudioComfyUrl(data.comfy_url ?? "");
    setStudioAllowedHosts(data.allowed_comfy_hosts.join(", "));
    setStudioAuthType(data.comfy_auth_type ?? "none");
    setStudioComfyUser(data.comfy_username ?? "");
    setStudioComfyHeaderName(data.comfy_header_name ?? "X-API-Key");
    setStudioComfyPassword("");
    setClearComfyPassword(false);
    setStudioComfyToken("");
    setClearComfyToken(false);
    setStudioComfyOrgKey("");
    setClearComfyOrgKey(false);
    setStudioLlmProvider(data.llm_provider ?? "ollama");
    setStudioLlmModel(data.llm_model ?? "");
    setStudioLlmBaseUrl(data.llm_base_url ?? "");
    setStudioLlmStream(Boolean(data.llm_stream));
    setStudioQcLlmProvider(data.qc_llm_provider ?? "");
    setStudioQcLlmModel(data.qc_llm_model ?? "");
    setStudioQcLlmBaseUrl(data.qc_llm_base_url ?? "");
    setStudioQcLlmStream(Boolean(data.qc_llm_stream));
    setStudioAudioListen(data.audio_listen ?? "auto");
    setStudioAudioLlmProvider(data.audio_llm_provider ?? "");
    setStudioAudioLlmModel(data.audio_llm_model ?? "");
    setStudioAudioLlmBaseUrl(data.audio_llm_base_url ?? "");
    setStudioAudioLlmStream(Boolean(data.audio_llm_stream));
    setAnthropicKey("");
    setClearAnthropicKey(false);
    setOpenaiKey("");
    setClearOpenaiKey(false);
    setGeminiKey("");
    setClearGeminiKey(false);
    setOpenaiCompatKey("");
    setClearOpenaiCompatKey(false);
    setStudioStillPriceUsd(data.still_price_usd != null ? String(data.still_price_usd) : "");
    setStudioVideoPricePerSecUsd(
      data.video_price_per_second_usd != null ? String(data.video_price_per_second_usd) : ""
    );
    setStudioWhisperModel(data.whisper_model ?? "");
  };

  const hydrateProjectDraft = (proj: ProjectDetail) => {
    setDraftDemoMode(proj.demo_mode);
    setDraftComfyUrl(proj.comfy_url || "");
    setDraftLlmProvider(proj.llm_provider || "ollama");
    setDraftLlmModel(proj.llm_model || "");
    setDraftLlmBaseUrl(proj.llm_base_url || "");
    setDraftLlmEnabled(proj.demo_mode ? true : Boolean(proj.llm_enabled ?? true));
    setDraftLlmStream(Boolean(proj.llm_stream ?? proj.pipeline_settings?.llm_stream));
    const ps = proj.pipeline_settings;
    setDraftQcLlmProvider(ps?.qc_llm?.provider ?? "");
    setDraftQcLlmModel(ps?.qc_llm?.model ?? "");
    setDraftQcLlmBaseUrl(ps?.qc_llm?.base_url ?? "");
    setDraftQcLlmStream(Boolean(ps?.qc_llm?.stream));
    setDraftAudioListen(ps?.audio_listen ?? "auto");
    setDraftAudioLlmProvider(ps?.audio_llm?.provider ?? "");
    setDraftAudioLlmModel(ps?.audio_llm?.model ?? "");
    setDraftAudioLlmBaseUrl(ps?.audio_llm?.base_url ?? "");
    setDraftAudioLlmStream(Boolean(ps?.audio_llm?.stream));
    setDraftVocals(ps?.vocals ?? "auto");
    setDraftCloseupFacePanel(Boolean(ps?.closeup_face_panel));
    setDraftReferenceNotation(ps?.reference_notation ?? "prose");
    const cleanWf = (val?: string | null) => (val && !val.startsWith("demo_") ? val : "");
    setDraftLipsyncWorkflow(cleanWf(ps?.lipsync_workflow));
    setDraftUpscaleWorkflow(cleanWf(ps?.upscale_workflow));
    setDraftHeroVideoWorkflow(cleanWf(ps?.hero_video_workflow));
    setDraftBrollVideoWorkflow(cleanWf(ps?.broll_video_workflow));
    setDraftDraftVideoWorkflow(cleanWf(ps?.draft_video_workflow));
    setDraftPlatesImageWorkflow(cleanWf(ps?.plates_image_workflow));
    setDraftSkinFixWorkflow(cleanWf(ps?.skin_fix_workflow));
    setDraftI2vFps(ps?.i2v_fps != null ? String(ps.i2v_fps) : "");
    setDraftNagEnabled(Boolean(ps?.nag_enabled));
    setDraftBrollMinClip(
      ps?.broll_min_clip_seconds != null ? String(ps.broll_min_clip_seconds) : ""
    );
    setDraftCacheEnabled(Boolean(ps?.cache_enabled));
    setDraftDedupUploads(Boolean(ps?.dedup_uploads));
    setDraftSortBatch(Boolean(ps?.sort_batch_for_cache));
    setDraftMinFreeVram(ps?.min_free_vram_gb != null ? String(ps.min_free_vram_gb) : "");
    setDraftMaxPromptChars(ps?.max_prompt_chars != null ? String(ps.max_prompt_chars) : "");
    setDraftAudioVaeOffset(String(ps?.audio_vae_offset_seconds ?? 0));
    setDraftAudioMirrorPad(Boolean(ps?.audio_mirror_pad));
    setDraftVisionIdentity(ps?.vision_identity ?? true);
    setDraftVisionSpec(ps?.vision_spec != null ? String(ps.vision_spec) : "");
    setDraftVisionArtifacts(ps?.vision_artifacts != null ? String(ps.vision_artifacts) : "");
    setDraftVisionCharacter(ps?.vision_character != null ? String(ps.vision_character) : "");
    setDraftBlindObserver(Boolean(ps?.vision_blind_observer));
    setDraftInPlaceRepair(Boolean(ps?.in_place_repair));
    setDraftFallbackMode(ps?.lipsync_fallback_mode ?? "performance");
    setDraftSmartCutaway(Boolean(ps?.smart_cutaway_rescue));
    setDraftKeepVisionPassing(ps?.keep_vision_passing_lipsync ?? null);
    setDraftCleanupAfterDownload(ps?.cleanup_after_download ?? null);
    setDraftMaxProps(ps?.max_props != null ? String(ps.max_props) : "3");
    setDraftOpeningSeconds(ps?.opening_seconds != null ? String(ps.opening_seconds) : "8");
    setDraftOpeningExtraAttempts(
      ps?.opening_extra_attempts != null ? String(ps.opening_extra_attempts) : "2"
    );
    setDraftOpeningThresholdMargin(
      ps?.opening_threshold_margin != null ? String(ps.opening_threshold_margin) : "0"
    );
    setDraftKeepStillOnVideoFail(ps?.keep_still_on_video_fail ?? true);
    setDraftMaxStillRestarts(ps?.max_still_restarts != null ? String(ps.max_still_restarts) : "1");
    setDraftPinCharacterDetails(ps?.pin_character_details ?? true);
  };

  useEffect(() => {
    if (!open) return;
    setTab(project ? "project" : "studio");
    setEnvReport(null);
    setWiringReport(null);
    setLlmTestResult(null);
    setLastTestedLlmTarget(null);
    setPullNotice(null);
    setSavedNotice(null);
    setError(null);
    setActiveHelp(null);

    let cancelled = false;
    setLoadingStudio(true);
    api
      .getStudioSettings()
      .then((data) => {
        if (!cancelled) hydrateStudioDraft(data);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Could not load studio settings");
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingStudio(false);
      });

    return () => {
      cancelled = true;
    };
    // Only reset modal UI state and reload studio settings when the modal opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open || !project) return;
    hydrateProjectDraft(project);
  }, [project, open]);

  if (!open) return null;

  const isLocal = isLocalComfyUrl(draftComfyUrl);
  const isCloudLlm = !draftDemoMode && draftLlmEnabled && draftLlmProvider !== "ollama";
  const detectedSetupLabel = draftDemoMode
    ? "Local Demo Mode"
    : !isLocal && isCloudLlm
      ? "100% Cloud (Remote GPU + Cloud LLM)"
      : isLocal && !isCloudLlm
        ? "Local Setup (Local GPU + Local LLM)"
        : isLocal && isCloudLlm
          ? "Hybrid (Local GPU + Cloud LLM)"
          : "Hybrid (Remote GPU + Local LLM)";

  const handleComfyUrlChange = (nextUrl: string) => {
    setDraftComfyUrl(nextUrl);
    setDraftDedupUploads(!isLocalComfyUrl(nextUrl));
  };

  const handleAutoOptimizePipeline = async () => {
    if (!project) return;
    setOptimizing(true);
    setError(null);
    setSavedNotice(null);
    try {
      const effectiveDemoMode = allowDemoMode && draftDemoMode;
      const res = await api.autoOptimizeProject(project.id, {
        comfy_url: !effectiveDemoMode && draftComfyUrl.trim() ? draftComfyUrl.trim() : undefined,
        llm_enabled: effectiveDemoMode ? false : draftLlmEnabled,
        apply: false,
        respect_existing: false,
      });
      setDraftCacheEnabled(res.cache_enabled);
      setDraftSortBatch(res.sort_batch_for_cache);
      setDraftDedupUploads(res.dedup_uploads);
      setDraftBlindObserver(res.vision_blind_observer);
      setDraftInPlaceRepair(res.in_place_repair);
      setDraftMinFreeVram(res.min_free_vram_gb != null ? String(res.min_free_vram_gb) : "");
      const vramNote =
        res.comfy_reachable && res.probed_vram_total_gb != null
          ? ` (probed ${res.probed_vram_total_gb.toFixed(1)} GiB GPU VRAM)`
          : "";
      setSavedNotice(
        `Applied recommended settings for ${detectedSetupLabel}${vramNote}. Click Save Settings to keep.`
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Auto-optimize failed");
    } finally {
      setOptimizing(false);
    }
  };

  const buildStudioUpdatePayload = (): UpdateStudioSettingsRequest => {
    const hosts = studioAllowedHosts
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const payload: UpdateStudioSettingsRequest = {
      comfy_url: studioComfyUrl.trim() || "",
      allowed_comfy_hosts: hosts,
      comfy_auth_type: studioAuthType,
      comfy_username: studioComfyUser.trim() || "",
      comfy_header_name: studioAuthType === "header" ? studioComfyHeaderName.trim() || "" : undefined,
      llm_provider: studioLlmProvider,
      llm_model: studioLlmModel.trim() || "",
      llm_base_url: providerUsesBaseUrl(studioLlmProvider) ? studioLlmBaseUrl.trim() || "" : "",
      llm_stream: providerSupportsStream(studioLlmProvider) ? studioLlmStream : false,
      qc_llm_provider: studioQcLlmProvider,
      qc_llm_model: studioQcLlmProvider ? studioQcLlmModel.trim() || "" : "",
      qc_llm_base_url:
        studioQcLlmProvider && providerUsesBaseUrl(studioQcLlmProvider)
          ? studioQcLlmBaseUrl.trim() || ""
          : "",
      qc_llm_stream:
        studioQcLlmProvider && providerSupportsStream(studioQcLlmProvider)
          ? studioQcLlmStream
          : false,
      audio_listen: studioAudioListen,
      ...(studioAudioListen !== "never"
        ? {
            audio_llm_provider: studioAudioLlmProvider,
            audio_llm_model: studioAudioLlmProvider ? studioAudioLlmModel.trim() || "" : "",
            audio_llm_base_url:
              studioAudioLlmProvider && providerUsesBaseUrl(studioAudioLlmProvider)
                ? studioAudioLlmBaseUrl.trim() || ""
                : "",
            audio_llm_stream:
              studioAudioLlmProvider && providerSupportsStream(studioAudioLlmProvider)
                ? studioAudioLlmStream
                : false,
          }
        : {}),
    };
    if (clearComfyPassword) payload.comfy_password = "";
    else if (studioComfyPassword.trim()) payload.comfy_password = studioComfyPassword.trim();

    if (clearComfyToken) payload.comfy_token = "";
    else if (studioComfyToken.trim()) payload.comfy_token = studioComfyToken.trim();

    if (clearComfyOrgKey) payload.comfy_org_api_key = "";
    else if (studioComfyOrgKey.trim()) payload.comfy_org_api_key = studioComfyOrgKey.trim();

    if (clearAnthropicKey) payload.anthropic_api_key = "";
    else if (anthropicKey.trim()) payload.anthropic_api_key = anthropicKey.trim();

    if (clearOpenaiKey) payload.openai_api_key = "";
    else if (openaiKey.trim()) payload.openai_api_key = openaiKey.trim();

    if (clearGeminiKey) payload.gemini_api_key = "";
    else if (geminiKey.trim()) payload.gemini_api_key = geminiKey.trim();

    if (clearOpenaiCompatKey) payload.openai_compatible_api_key = "";
    else if (openaiCompatKey.trim()) payload.openai_compatible_api_key = openaiCompatKey.trim();

    const parsedStillPrice = parseOptionalNumber(studioStillPriceUsd, "Cost per still (USD)");
    if (parsedStillPrice !== null && parsedStillPrice < 0) {
      throw new Error("Cost per still (USD) must be >= 0.");
    }
    const parsedVideoPrice = parseOptionalNumber(
      studioVideoPricePerSecUsd,
      "Cost per video second (USD)"
    );
    if (parsedVideoPrice !== null && parsedVideoPrice < 0) {
      throw new Error("Cost per video second (USD) must be >= 0.");
    }
    payload.still_price_usd = parsedStillPrice;
    payload.video_price_per_second_usd = parsedVideoPrice;
    payload.whisper_model = (studioWhisperModel ||
      "") as UpdateStudioSettingsRequest["whisper_model"];

    return payload;
  };

  const handleCheckEnvironment = async () => {
    setCheckingEnv(true);
    setError(null);
    try {
      let probeComfyUrl: string | undefined;
      let probeOllamaUrl: string | undefined;
      if (tab === "studio") {
        // Persist Studio connection/auth settings first so diagnostics test the exact values entered.
        const updated = await api.updateStudioSettings(buildStudioUpdatePayload());
        hydrateStudioDraft(updated);
        probeComfyUrl = updated.comfy_url || undefined;
        probeOllamaUrl =
          updated.llm_provider === "ollama" && updated.llm_base_url
            ? updated.llm_base_url
            : undefined;
      } else {
        probeComfyUrl =
          !draftDemoMode && draftComfyUrl.trim() ? draftComfyUrl.trim() : undefined;
        probeOllamaUrl =
          !draftDemoMode && draftLlmProvider === "ollama" && draftLlmBaseUrl.trim()
            ? draftLlmBaseUrl.trim()
            : undefined;
      }
      const report = await api.getEnvironment({
        comfy_url: probeComfyUrl,
        ollama_url: probeOllamaUrl,
      });
      setEnvReport(report);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Environment diagnostics failed");
    } finally {
      setCheckingEnv(false);
    }
  };

  const activeDraftApiKeyForProvider = (provider: LlmProvider): string | undefined => {
    if (provider === "anthropic" && anthropicKey.trim()) return anthropicKey.trim();
    if (provider === "openai" && openaiKey.trim()) return openaiKey.trim();
    if (provider === "gemini" && geminiKey.trim()) return geminiKey.trim();
    if (provider === "openai_compatible" && openaiCompatKey.trim()) return openaiCompatKey.trim();
    return undefined;
  };

  const handleCheckWiring = async () => {
    if (!project) return;
    setCheckingWiring(true);
    setError(null);
    try {
      const report = await api.checkComfyWiring(project.id);
      setWiringReport(report);
    } catch (err) {
      setError(err instanceof Error ? err.message : "ComfyUI workflow wiring check failed");
    } finally {
      setCheckingWiring(false);
    }
  };

  const handleTestLlm = async (override?: {
    provider: LlmProvider;
    model: string;
    baseUrl: string;
    stream: boolean;
    checkVision?: boolean;
  }) => {
    setTestingLlm(true);
    setError(null);
    setLlmTestResult(null);
    setPullNotice(null);
    try {
      const provider =
        override?.provider ?? (tab === "studio" ? studioLlmProvider : draftLlmProvider);
      const model = (
        override?.model ?? (tab === "studio" ? studioLlmModel : draftLlmModel)
      ).trim();
      const baseUrl = providerUsesBaseUrl(provider)
        ? (override?.baseUrl ?? (tab === "studio" ? studioLlmBaseUrl : draftLlmBaseUrl)).trim()
        : "";
      const stream = providerSupportsStream(provider)
        ? override !== undefined
          ? override.stream
          : tab === "studio"
            ? studioLlmStream
            : draftLlmStream
        : undefined;
      const target = {
        provider,
        model,
        baseUrl,
        stream: Boolean(stream),
        checkVision: override?.checkVision ?? true,
      };
      setLastTestedLlmTarget(target);
      const result = await api.testLlmConnection({
        provider,
        model: model || undefined,
        base_url: baseUrl || undefined,
        api_key: activeDraftApiKeyForProvider(provider),
        stream,
        check_vision: target.checkVision,
      });
      setLlmTestResult(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "LLM test failed");
    } finally {
      setTestingLlm(false);
    }
  };

  const handlePullOllamaModel = async (modelName: string) => {
    setPullingModel(true);
    setError(null);
    setPullNotice(null);
    try {
      const baseUrl = (
        lastTestedLlmTarget?.baseUrl ??
        (tab === "studio" ? studioLlmBaseUrl : draftLlmBaseUrl)
      ).trim();
      const res = await api.pullOllamaModel({
        model: modelName,
        base_url: baseUrl || undefined,
      });
      if (res.ok) {
        const notice = res.detail || `Pulled '${res.model}'.`;
        setPullNotice(`${notice} Re-testing LLM...`);
        await handleTestLlm(lastTestedLlmTarget ?? undefined);
        setPullNotice(notice);
      } else {
        setError(res.detail || `Failed to pull '${res.model}'.`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ollama model pull failed");
    } finally {
      setPullingModel(false);
    }
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setSavedNotice(null);
    try {
      if (studio !== null) {
        const updatedStudio = await api.updateStudioSettings(buildStudioUpdatePayload());
        hydrateStudioDraft(updatedStudio);
      }

      if (project) {
        const effectiveDemoMode = allowDemoMode && draftDemoMode;
        const enginePayload: EngineSettingsUpdate = effectiveDemoMode
          ? { demo_mode: true, llm_enabled: false, auto_optimize: false }
          : {
              demo_mode: false,
              comfy_url: draftComfyUrl.trim() || undefined,
              llm_provider: draftLlmProvider,
              llm_model: draftLlmModel.trim() || undefined,
              llm_base_url: providerUsesBaseUrl(draftLlmProvider) ? draftLlmBaseUrl.trim() : "",
              llm_enabled: draftLlmEnabled,
              llm_stream: providerSupportsStream(draftLlmProvider) ? draftLlmStream : false,
              auto_optimize: false,
            };
        await onUpdateEngineSettings(enginePayload);
        if (onUpdatePipelineSettings) {
          const parsedVram = parseOptionalNumber(draftMinFreeVram, "Min Free VRAM (GiB)");
          const parsedPromptChars = parseOptionalNumber(draftMaxPromptChars, "Max Prompt Chars", {
            integer: true,
          });
          const parsedBrollMin = parseOptionalNumber(draftBrollMinClip, "B-Roll Pacing Floor (s)");
          const parsedI2vFps = parseOptionalNumber(draftI2vFps, "Non-Lipsync I2V FPS", {
            integer: true,
          });
          const parsedVisionSpec = parseOptionalNumber(draftVisionSpec, "Vision Spec Min");
          const parsedVisionArtifacts = parseOptionalNumber(
            draftVisionArtifacts,
            "Vision Artifacts Min"
          );
          const parsedVisionCharacter = parseOptionalNumber(
            draftVisionCharacter,
            "Vision Character Min"
          );
          const parsedVaeOffset = Number(draftAudioVaeOffset);
          if (draftAudioVaeOffset.trim() !== "" && !Number.isFinite(parsedVaeOffset)) {
            throw new Error("VAE Audio Offset (s) must be a valid number.");
          }
          const parsedMaxProps = parseOptionalNumber(draftMaxProps, "Max Hero Props", {
            integer: true,
          });
          const parsedMaxStillRestarts = parseOptionalNumber(
            draftMaxStillRestarts,
            "Max Still Restarts",
            { integer: true }
          );
          if (parsedMaxProps !== null && (parsedMaxProps < 0 || parsedMaxProps > 30)) {
            throw new Error("Max Hero Props must be between 0 and 30.");
          }
          if (
            parsedMaxStillRestarts !== null &&
            (parsedMaxStillRestarts < 0 || parsedMaxStillRestarts > 10)
          ) {
            throw new Error("Max Still Restarts must be between 0 and 10.");
          }
          const parsedOpeningSeconds = parseOptionalNumber(
            draftOpeningSeconds,
            "Opening Hook Window (s)"
          );
          if (parsedOpeningSeconds !== null && parsedOpeningSeconds < 0) {
            throw new Error("Opening Hook Window (s) must be >= 0.");
          }
          const parsedOpeningExtra = parseOptionalNumber(
            draftOpeningExtraAttempts,
            "Opening Extra Attempts",
            { integer: true }
          );
          if (parsedOpeningExtra !== null && parsedOpeningExtra < 0) {
            throw new Error("Opening Extra Attempts must be >= 0.");
          }
          const parsedOpeningMargin = parseOptionalNumber(
            draftOpeningThresholdMargin,
            "Opening QC Margin"
          );
          if (parsedOpeningMargin !== null && (parsedOpeningMargin < 0 || parsedOpeningMargin > 0.3)) {
            throw new Error("Opening QC Margin must be between 0 and 0.3.");
          }
          await onUpdatePipelineSettings({
            vocals: draftVocals,
            closeup_face_panel: draftCloseupFacePanel,
            reference_notation: draftReferenceNotation,
            ...(!effectiveDemoMode && draftLipsyncWorkflow
              ? { lipsync_workflow: draftLipsyncWorkflow }
              : {}),
            ...(!effectiveDemoMode
              ? {
                  upscale_workflow: draftUpscaleWorkflow,
                  hero_video_workflow: draftHeroVideoWorkflow,
                  broll_video_workflow: draftBrollVideoWorkflow,
                  draft_video_workflow: draftDraftVideoWorkflow,
                  plates_image_workflow: draftPlatesImageWorkflow,
                  skin_fix_workflow: draftSkinFixWorkflow,
                }
              : {}),
            llm_stream: providerSupportsStream(draftLlmProvider) ? draftLlmStream : false,
            qc_llm: buildOptionalLlmPayload(
              draftQcLlmProvider,
              draftQcLlmModel,
              draftQcLlmBaseUrl,
              draftQcLlmStream
            ),
            audio_listen: draftAudioListen,
            ...(draftAudioListen !== "never"
              ? {
                  audio_llm: buildOptionalLlmPayload(
                    draftAudioLlmProvider,
                    draftAudioLlmModel,
                    draftAudioLlmBaseUrl,
                    draftAudioLlmStream
                  ),
                }
              : {}),
            broll_min_clip_seconds: parsedBrollMin,
            i2v_fps: parsedI2vFps,
            nag_enabled: draftNagEnabled,
            max_props: parsedMaxProps ?? 3,
            opening_seconds: parsedOpeningSeconds ?? 8,
            opening_extra_attempts: parsedOpeningExtra ?? 2,
            opening_threshold_margin: parsedOpeningMargin ?? 0,
            keep_still_on_video_fail: draftKeepStillOnVideoFail,
            max_still_restarts: parsedMaxStillRestarts ?? 1,
            pin_character_details: draftPinCharacterDetails,
            cache_enabled: draftCacheEnabled,
            dedup_uploads: draftDedupUploads,
            sort_batch_for_cache: draftSortBatch,
            min_free_vram_gb: parsedVram,
            max_prompt_chars: parsedPromptChars,
            audio_vae_offset_seconds: Number.isFinite(parsedVaeOffset) ? parsedVaeOffset : 0,
            audio_mirror_pad: draftAudioMirrorPad,
            vision_identity: draftVisionIdentity,
            vision_spec: parsedVisionSpec,
            vision_artifacts: parsedVisionArtifacts,
            vision_character: parsedVisionCharacter,
            vision_blind_observer: draftBlindObserver,
            in_place_repair: draftInPlaceRepair,
            lipsync_fallback_mode: draftFallbackMode,
            smart_cutaway_rescue: draftSmartCutaway,
            ...(draftKeepVisionPassing !== null
              ? { keep_vision_passing_lipsync: draftKeepVisionPassing }
              : {}),
            ...(draftCleanupAfterDownload !== null
              ? { cleanup_after_download: draftCleanupAfterDownload }
              : {}),
          });
        }
      }
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save settings");
    } finally {
      setSaving(false);
    }
  };

  const openHelpFor = (key: string, el: HTMLElement) => {
    const rect = el.getBoundingClientRect();
    const popW = 290;
    const popH = 175;
    let left = rect.right + 10;
    if (left + popW > window.innerWidth - 12) {
      left = Math.max(12, rect.left - popW - 10);
    }
    let top = rect.top - 12;
    if (top + popH > window.innerHeight - 12) {
      top = Math.max(12, window.innerHeight - popH - 12);
    }
    setActiveHelp({ key, left, top });
  };

  const renderSecretInput = (opts: {
    label: string;
    placeholder: string;
    value: string;
    onChange: (val: string) => void;
    saved: boolean;
    envSet?: boolean;
    cleared: boolean;
    onToggleClear: () => void;
    hint?: string;
  }) => {
    const isActive = (opts.saved && !opts.cleared) || Boolean(opts.envSet);
    return (
      <div className="space-y-1">
        <div className="flex items-center justify-between gap-2">
          <label className="text-[11px] font-medium text-[#E6DFD3]">{opts.label}</label>
          <div className="flex items-center gap-1.5">
            {opts.cleared ? (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-[#E5534B]/15 text-[#F6A6A1]">
                Will clear on save
              </span>
            ) : opts.saved ? (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-[#2DD4BF]/15 text-[#2DD4BF]">
                Saved
              </span>
            ) : opts.envSet ? (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-[#3B82F6]/15 text-[#93C5FD]">
                Set via env
              </span>
            ) : (
              <span className="text-[10px] text-[#7D766D]">Not set</span>
            )}
            {opts.saved && (
              <button
                type="button"
                onClick={opts.onToggleClear}
                className="text-[10px] text-[#A8A095] hover:text-[#F6A6A1] underline cursor-pointer"
              >
                {opts.cleared ? "Undo" : "Clear"}
              </button>
            )}
          </div>
        </div>
        <input
          type="password"
          autoComplete="new-password"
          value={opts.value}
          disabled={opts.cleared}
          onChange={(e) => opts.onChange(e.target.value)}
          placeholder={isActive ? "•••••••• (replace)" : opts.placeholder}
          className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6] disabled:opacity-45"
        />
        {opts.hint && <p className="text-[10px] text-[#8E877D]">{opts.hint}</p>}
      </div>
    );
  };

  const renderToggleRow = (
    key: string,
    label: string,
    hint: string,
    checked: boolean,
    onChange: (next: boolean) => void
  ) => (
    <div className="flex items-start justify-between gap-2.5 p-2.5 rounded-xl bg-[#12110F] border border-[#2E2B26]">
      <label className="flex items-start gap-2.5 cursor-pointer flex-1 min-w-0">
        <input
          type="checkbox"
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
          className="mt-0.5 rounded border-[#3A3630] bg-[#1D1B18] accent-[#F26430] shrink-0"
        />
        <div className="min-w-0">
          <div className="text-xs font-medium text-[#F4EFE6] leading-snug">{label}</div>
          <div className="text-[11px] text-[#A8A095] leading-snug mt-0.5">{hint}</div>
        </div>
      </label>
      <button
        type="button"
        aria-label={`Explain ${label}`}
        onMouseEnter={(e) => openHelpFor(key, e.currentTarget)}
        onMouseLeave={() => setActiveHelp(null)}
        onFocus={(e) => openHelpFor(key, e.currentTarget)}
        onBlur={() => setActiveHelp(null)}
        onClick={(e) => {
          e.stopPropagation();
          openHelpFor(key, e.currentTarget);
        }}
        className="w-5 h-5 rounded-full bg-[#1D1B18] border border-[#3A3630] text-[#A8A095] hover:text-[#F4EFE6] hover:border-[#60A5FA] flex items-center justify-center shrink-0 cursor-help transition"
      >
        <HelpCircle className="w-3.5 h-3.5" />
      </button>
    </div>
  );

  const renderAuxLlmFields = (opts: {
    title: string;
    subtitle: string;
    inheritLabel: string;
    provider: LlmProvider | "";
    onProviderChange: (val: LlmProvider | "") => void;
    model: string;
    onModelChange: (val: string) => void;
    baseUrl: string;
    onBaseUrlChange: (val: string) => void;
    stream: boolean;
    onStreamChange: (val: boolean) => void;
    checkVision?: boolean;
  }) => (
    <div className="pt-2.5 border-t border-[#2E2B26] space-y-2">
      <div className="flex items-center justify-between gap-2">
        <div>
          <div className="text-[11px] font-semibold text-[#E6DFD3]">{opts.title}</div>
          <div className="text-[10px] text-[#8E877D]">{opts.subtitle}</div>
        </div>
        {opts.provider && (
          <button
            type="button"
            disabled={testingLlm}
            onClick={() =>
              void handleTestLlm({
                provider: opts.provider as LlmProvider,
                model: opts.model,
                baseUrl: opts.baseUrl,
                stream: opts.stream,
                checkVision: opts.checkVision ?? true,
              })
            }
            className="text-[11px] font-semibold text-[#93C5FD] hover:text-[#BFDBFE] cursor-pointer disabled:opacity-50 shrink-0"
          >
            {testingLlm ? "Testing..." : "Test"}
          </button>
        )}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        <div>
          <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">Provider</label>
          <select
            value={opts.provider}
            onChange={(e) => {
              const next = e.target.value as LlmProvider | "";
              opts.onProviderChange(next);
              opts.onModelChange(next ? defaultModelForProvider(next) : "");
              if (!next || !providerUsesBaseUrl(next)) opts.onBaseUrlChange("");
              if (!next || !providerSupportsStream(next)) opts.onStreamChange(false);
            }}
            className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6]"
          >
            <option value="">{opts.inheritLabel}</option>
            {LLM_PROVIDERS.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
          </select>
        </div>
        {opts.provider && (
          <div>
            <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">Model</label>
            <input
              type="text"
              value={opts.model}
              onChange={(e) => opts.onModelChange(e.target.value)}
              placeholder={modelPlaceholderFor(opts.provider)}
              className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
            />
          </div>
        )}
      </div>
      {opts.provider && providerUsesBaseUrl(opts.provider) && (
        <div>
          <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
            Base URL{" "}
            <span className="text-[#8E877D]">
              {opts.provider === "openai_compatible" ? "(required)" : "(optional)"}
            </span>
          </label>
          <input
            type="url"
            value={opts.baseUrl}
            onChange={(e) => opts.onBaseUrlChange(e.target.value)}
            placeholder={
              opts.provider === "ollama" ? "http://127.0.0.1:11434" : "http://127.0.0.1:1234/v1"
            }
            className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
          />
        </div>
      )}
      {opts.provider && providerSupportsStream(opts.provider) && (
        <label className="flex items-center gap-2 text-[11px] text-[#E6DFD3] cursor-pointer">
          <input
            type="checkbox"
            checked={opts.stream}
            onChange={(e) => opts.onStreamChange(e.target.checked)}
            className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
          />
          <span>Stream Responses (SSE)</span>
        </label>
      )}
    </div>
  );

  const renderDiagnosticsPanel = () => (
    <div className="p-3.5 rounded-xl bg-[#12110F] border border-[#2E2B26] space-y-2.5">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <span className="font-semibold text-[#F4EFE6]">Connection Tests</span>
        <div className="flex items-center gap-3">
          <button
            type="button"
            disabled={testingLlm}
            onClick={() => void handleTestLlm()}
            className="text-xs font-semibold text-[#93C5FD] hover:text-[#BFDBFE] cursor-pointer disabled:opacity-50"
          >
            {testingLlm ? "Testing LLM..." : "Test LLM"}
          </button>
          <button
            type="button"
            disabled={checkingEnv}
            onClick={handleCheckEnvironment}
            className="text-xs font-semibold text-[#2DD4BF] hover:text-[#6CE5D7] cursor-pointer disabled:opacity-50"
          >
            {checkingEnv ? "Checking..." : "Test ComfyUI & Env"}
          </button>
          {project && (
            <button
              type="button"
              disabled={checkingWiring}
              onClick={handleCheckWiring}
              className="text-xs font-semibold text-[#F0A500] hover:text-[#F8C85C] cursor-pointer disabled:opacity-50"
            >
              {checkingWiring ? "Checking..." : "Check Workflows"}
            </button>
          )}
        </div>
      </div>

      {envReport ? (
        <div className="space-y-1.5 pt-1 text-[11px]">
          <div className="grid grid-cols-3 gap-2">
            <div className="p-2 rounded-lg bg-[#1D1B18] border border-[#2E2B26] flex items-center justify-between">
              <span className="text-[#A8A095]">FFmpeg</span>
              <span className={envReport.tools_ok ? "text-[#2DD4BF]" : "text-[#E5534B]"}>
                {envReport.tools_ok
                  ? envReport.ffmpeg_version
                    ? `OK (${envReport.ffmpeg_version})`
                    : "OK"
                  : envReport.ffmpeg_ok
                    ? "Upgrade"
                    : "Missing"}
              </span>
            </div>
            <div className="p-2 rounded-lg bg-[#1D1B18] border border-[#2E2B26] flex items-center justify-between">
              <span className="text-[#A8A095]">Ollama</span>
              <span className={envReport.ollama.reachable ? "text-[#2DD4BF]" : "text-[#7D766D]"}>
                {envReport.ollama.reachable ? `${envReport.ollama.models.length} mdl` : "Offline"}
              </span>
            </div>
            <div className="p-2 rounded-lg bg-[#1D1B18] border border-[#2E2B26] flex items-center justify-between">
              <span className="text-[#A8A095]">ComfyUI</span>
              <span className={envReport.comfy.reachable ? "text-[#2DD4BF]" : "text-[#E5534B]"}>
                {envReport.comfy.reachable
                  ? envReport.comfy.vram_free_gb != null
                    ? `${envReport.comfy.vram_free_gb.toFixed(1)}G`
                    : "Online"
                  : "Offline"}
              </span>
            </div>
          </div>
          {envReport.ffmpeg_error && (
            <div className="text-[11px] text-[#F6A6A1] bg-[#E5534B]/10 border border-[#E5534B]/30 rounded-lg px-2.5 py-1.5">
              FFmpeg: {envReport.ffmpeg_error}
            </div>
          )}
          {!envReport.comfy.reachable && envReport.comfy.error && (
            <div className="text-[11px] text-[#F6A6A1] bg-[#E5534B]/10 border border-[#E5534B]/30 rounded-lg px-2.5 py-1.5">
              ComfyUI: {envReport.comfy.error}
            </div>
          )}
          {envReport.available_encoders && envReport.available_encoders.length > 0 && (
            <div className="text-[11px] text-[#A8A095] flex flex-wrap items-center gap-1.5">
              <span>H.264 Encoders:</span>
              {envReport.available_encoders.map((enc) => (
                <span
                  key={enc}
                  className="px-1.5 py-0.5 rounded bg-[#26231F] border border-[#3A3630] text-[#E6DFD3] font-mono text-[10px]"
                >
                  {enc}
                </span>
              ))}
            </div>
          )}
        </div>
      ) : (
        <p className="text-[11px] text-[#A8A095]">
          Probes FFmpeg, Ollama, authenticated ComfyUI VRAM, and verifies LLM JSON + vision support.
        </p>
      )}

      {wiringReport && (
        <div
          className={`p-2.5 rounded-lg border text-[11px] space-y-1.5 ${
            wiringReport.ok
              ? "bg-[#2DD4BF]/10 border-[#2DD4BF]/35 text-[#CCFBF1]"
              : "bg-[#F0A500]/10 border-[#F0A500]/35 text-[#FDE68A]"
          }`}
        >
          <div className="flex items-center justify-between gap-2 font-semibold">
            <span>
              Workflow Wiring ({wiringReport.reachable ? "ComfyUI Online" : "ComfyUI Offline"}
              {wiringReport.node_count != null ? ` · ${wiringReport.node_count} nodes` : ""})
            </span>
            <span>{wiringReport.ok ? "All Ready" : "Needs Attention"}</span>
          </div>
          {wiringReport.workflows_ok.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[#A8A095]">Ready:</span>
              {wiringReport.workflows_ok.map((wf) => (
                <span
                  key={wf}
                  className="px-1.5 py-0.5 rounded bg-[#2DD4BF]/15 text-[#2DD4BF] font-mono text-[10px]"
                >
                  {wf}
                </span>
              ))}
            </div>
          )}
          {wiringReport.missing_exports.length > 0 && (
            <div className="text-[#F6A6A1]">
              Missing exported API JSON:{" "}
              <span className="font-mono">{wiringReport.missing_exports.join(", ")}</span>
            </div>
          )}
          {wiringReport.comfy_error && (
            <div className="text-[#F6A6A1]">ComfyUI: {wiringReport.comfy_error}</div>
          )}
          {wiringReport.issues.map((issue, idx) => (
            <div key={`${issue.label}-${idx}`} className="text-[#F6A6A1]">
              <strong>{issue.label}:</strong> {issue.detail}
            </div>
          ))}
        </div>
      )}

      {llmTestResult && (
        <div
          className={`p-2.5 rounded-lg border text-[11px] space-y-1 ${
            llmTestResult.ok
              ? "bg-[#2DD4BF]/10 border-[#2DD4BF]/35 text-[#CCFBF1]"
              : "bg-[#E5534B]/10 border-[#E5534B]/35 text-[#F6A6A1]"
          }`}
        >
          <div className="flex items-center justify-between font-semibold">
            <span className="flex items-center gap-1.5">
              {llmTestResult.ok && <CheckCircle2 className="w-3.5 h-3.5 text-[#2DD4BF]" />}
              LLM ({llmTestResult.provider} / {llmTestResult.model || "default"})
            </span>
            <span>
              JSON: {llmTestResult.json_ok ? `OK (${llmTestResult.json_seconds}s)` : "Failed"} ·
              Vision: {llmTestResult.vision}
            </span>
          </div>
          {llmTestResult.json_detail && <div>JSON: {llmTestResult.json_detail}</div>}
          {llmErrorHint(llmTestResult.json_error_kind, llmTestResult.provider) && (
            <div className="text-[#FDE68A]">
              {llmErrorHint(llmTestResult.json_error_kind, llmTestResult.provider)}
            </div>
          )}
          {llmTestResult.vision_detail && <div>Vision: {llmTestResult.vision_detail}</div>}
          {llmErrorHint(llmTestResult.vision_error_kind, llmTestResult.provider) && (
            <div className="text-[#FDE68A]">
              {llmErrorHint(llmTestResult.vision_error_kind, llmTestResult.provider)}
            </div>
          )}
          {!llmTestResult.ok &&
            llmTestResult.provider === "ollama" &&
            llmTestResult.json_error_kind === "not_found" &&
            llmTestResult.model && (
              <div className="pt-1">
                <button
                  type="button"
                  disabled={pullingModel}
                  onClick={() => void handlePullOllamaModel(llmTestResult.model)}
                  className="px-2.5 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#60A5FA]/50 text-[#BFDBFE] font-semibold text-[11px] cursor-pointer disabled:opacity-50"
                >
                  {pullingModel ? `Pulling ${llmTestResult.model}...` : `Pull ${llmTestResult.model}`}
                </button>
              </div>
            )}
          {pullNotice && <div className="text-[#2DD4BF]">{pullNotice}</div>}
        </div>
      )}
    </div>
  );

  const helpContent = activeHelp ? ADVANCED_HELP[activeHelp.key] : null;

  return (
    <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
      <form
        onSubmit={handleSave}
        role="dialog"
        aria-modal="true"
        aria-label="Workspace Settings"
        className="w-full max-w-xl bg-[#1D1B18] border border-[#3A3630] rounded-2xl shadow-2xl overflow-hidden flex flex-col max-h-[90vh]"
      >
        {/* Header */}
        <div className="px-5 py-4 border-b border-[#2E2B26] flex items-center justify-between gap-3 shrink-0">
          <div>
            <div className="flex items-center gap-2">
              <Settings className="w-4 h-4 text-[#F0A500]" />
              <h2 className="text-sm font-bold text-[#F4EFE6]">Settings</h2>
              {project && (
                <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-[#12110F] border border-[#2E2B26] text-[11px] text-[#E6DFD3]">
                  <span
                    className={`w-2 h-2 rounded-full ${
                      project.demo_mode ? "bg-[#F0A500]" : "bg-[#2DD4BF]"
                    }`}
                  />
                  {project.demo_mode ? "Demo Mode" : "Live GPU"}
                </span>
              )}
            </div>
            <p className="text-[11px] text-[#A8A095] mt-0.5">
              Configure ComfyUI servers, authentication, LLM providers, API keys, and pipeline
              tuning.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close settings"
            className="p-1.5 rounded-lg text-[#A8A095] hover:text-[#F4EFE6] hover:bg-[#26231F] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Tabs */}
        <div className="grid grid-cols-3 gap-1 p-1.5 mx-5 mt-4 rounded-xl bg-[#12110F] border border-[#2E2B26] text-xs shrink-0">
          <button
            type="button"
            onClick={() => {
              setActiveHelp(null);
              setTab("studio");
            }}
            className={`py-1.5 rounded-lg font-semibold transition cursor-pointer ${
              tab === "studio"
                ? "bg-[#26231F] text-[#F4EFE6] shadow"
                : "text-[#A8A095] hover:text-[#F4EFE6]"
            }`}
          >
            Studio &amp; Keys
          </button>
          <button
            type="button"
            onClick={() => {
              setActiveHelp(null);
              setTab("project");
            }}
            className={`py-1.5 rounded-lg font-semibold transition cursor-pointer ${
              tab === "project"
                ? "bg-[#26231F] text-[#F4EFE6] shadow"
                : project
                  ? "text-[#A8A095] hover:text-[#F4EFE6]"
                  : "text-[#6E685F] hover:text-[#A8A095]"
            }`}
          >
            Project Engine
          </button>
          <button
            type="button"
            onClick={() => {
              setActiveHelp(null);
              setTab("advanced");
            }}
            className={`py-1.5 rounded-lg font-semibold transition cursor-pointer ${
              tab === "advanced"
                ? "bg-[#26231F] text-[#F4EFE6] shadow"
                : project
                  ? "text-[#A8A095] hover:text-[#F4EFE6]"
                  : "text-[#6E685F] hover:text-[#A8A095]"
            }`}
          >
            Advanced Pipeline
          </button>
        </div>

        {/* Body */}
        <div
          className="p-5 pb-6 space-y-4 overflow-y-auto flex-1 min-h-0 text-xs"
          onScroll={() => setActiveHelp(null)}
        >
          {tab === "studio" ? (
            loadingStudio ? (
              <div className="py-8 text-center text-[#A8A095]">Loading studio settings...</div>
            ) : (
              <>
                {/* ComfyUI Server & Auth */}
                <div className="p-4 rounded-xl bg-[#161412] border border-[#2E2B26] space-y-3">
                  <div className="flex items-center gap-2 text-[#F0A500] font-semibold">
                    <Server className="w-3.5 h-3.5" />
                    <span>ComfyUI Server &amp; Authentication</span>
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                      Default ComfyUI Server URL
                    </label>
                    <input
                      type="url"
                      value={studioComfyUrl}
                      onChange={(e) => setStudioComfyUrl(e.target.value)}
                      placeholder="http://127.0.0.1:8188 (or LAN / cloud HTTPS URL)"
                      className="w-full px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                    />
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                      Allowed LAN / Remote Hosts (comma-separated)
                    </label>
                    <input
                      type="text"
                      value={studioAllowedHosts}
                      onChange={(e) => setStudioAllowedHosts(e.target.value)}
                      placeholder="192.168.1.50, .ts.net, host.docker.internal"
                      className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                    />
                    <p className="text-[10px] text-[#8E877D] mt-1">
                      Add private LAN or Tailscale IPs/domains here so you don&apos;t need{" "}
                      <code>SONGFILM_ALLOWED_COMFY_HOSTS</code>. Always allowed:{" "}
                      {(studio?.env_allowed_comfy_hosts ?? ["127.0.0.1", "localhost"]).join(", ")}.
                    </p>
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                      Server Authentication
                    </label>
                    <select
                      value={studioAuthType}
                      onChange={(e) => setStudioAuthType(e.target.value as ComfyAuthType)}
                      className="w-full px-2.5 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6]"
                    >
                      {COMFY_AUTH_TYPES.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  {studioAuthType === "basic" && (
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                      <div>
                        <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                          Username
                        </label>
                        <input
                          type="text"
                          autoComplete="username"
                          value={studioComfyUser}
                          onChange={(e) => setStudioComfyUser(e.target.value)}
                          placeholder="comfy"
                          className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                        />
                      </div>
                      {renderSecretInput({
                        label: "Password",
                        placeholder: "Server password",
                        value: studioComfyPassword,
                        onChange: setStudioComfyPassword,
                        saved: Boolean(studio?.has_comfy_password),
                        cleared: clearComfyPassword,
                        onToggleClear: () => setClearComfyPassword((v) => !v),
                      })}
                    </div>
                  )}

                  {studioAuthType === "bearer" &&
                    renderSecretInput({
                      label: "Bearer Token",
                      placeholder: "eyJ... or proxy token",
                      value: studioComfyToken,
                      onChange: setStudioComfyToken,
                      saved: Boolean(studio?.has_comfy_token),
                      cleared: clearComfyToken,
                      onToggleClear: () => setClearComfyToken((v) => !v),
                    })}

                  {studioAuthType === "header" && (
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                      <div>
                        <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                          Header Name
                        </label>
                        <input
                          type="text"
                          value={studioComfyHeaderName}
                          onChange={(e) => setStudioComfyHeaderName(e.target.value)}
                          placeholder="X-API-Key"
                          className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                        />
                      </div>
                      {renderSecretInput({
                        label: "Header Value / Key",
                        placeholder: "API key value",
                        value: studioComfyToken,
                        onChange: setStudioComfyToken,
                        saved: Boolean(studio?.has_comfy_token),
                        cleared: clearComfyToken,
                        onToggleClear: () => setClearComfyToken((v) => !v),
                      })}
                    </div>
                  )}

                  <div className="pt-1 border-t border-[#2E2B26]">
                    {renderSecretInput({
                      label: "Comfy.org API Key (Optional — Paid Cloud API Nodes)",
                      placeholder: "comfyui-...",
                      value: studioComfyOrgKey,
                      onChange: setStudioComfyOrgKey,
                      saved: Boolean(studio?.has_comfy_org_api_key),
                      envSet: Boolean(studio?.env_comfy_org_api_key),
                      cleared: clearComfyOrgKey,
                      onToggleClear: () => setClearComfyOrgKey((v) => !v),
                      hint: "Forwarded in POST /prompt extra_data.api_key_comfy_org for ComfyUI API nodes (Kling, Veo, Nano Banana, Seedance, etc.).",
                    })}
                  </div>
                </div>

                {/* LLM Defaults & API Keys */}
                <div className="p-4 rounded-xl bg-[#161412] border border-[#2E2B26] space-y-3">
                  <div className="flex items-center gap-2 text-[#2DD4BF] font-semibold">
                    <KeyRound className="w-3.5 h-3.5" />
                    <span>Default LLM &amp; Provider API Keys</span>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <div>
                      <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                        Default Provider
                      </label>
                      <select
                        value={studioLlmProvider}
                        onChange={(e) => {
                          const next = e.target.value as LlmProvider;
                          setStudioLlmProvider(next);
                          setStudioLlmModel(defaultModelForProvider(next));
                        }}
                        className="w-full px-2.5 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6]"
                      >
                        {LLM_PROVIDERS.map((p) => (
                          <option key={p.value} value={p.value}>
                            {p.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                        Default Model
                      </label>
                      <input
                        type="text"
                        value={studioLlmModel}
                        onChange={(e) => setStudioLlmModel(e.target.value)}
                        placeholder={modelPlaceholderFor(studioLlmProvider)}
                        className="w-full px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                      />
                    </div>
                  </div>

                  {providerUsesBaseUrl(studioLlmProvider) && (
                    <div>
                      <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                        LLM Server Base URL{" "}
                        <span className="text-[#8E877D]">
                          {studioLlmProvider === "openai_compatible"
                            ? "(required)"
                            : "(optional — defaults to http://127.0.0.1:11434)"}
                        </span>
                      </label>
                      <input
                        type="url"
                        value={studioLlmBaseUrl}
                        onChange={(e) => setStudioLlmBaseUrl(e.target.value)}
                        placeholder={
                          studioLlmProvider === "ollama"
                            ? "http://127.0.0.1:11434"
                            : "http://127.0.0.1:1234/v1"
                        }
                        className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                      />
                    </div>
                  )}

                  {providerSupportsStream(studioLlmProvider) && (
                    <label className="flex items-start gap-2 text-[11px] text-[#E6DFD3] cursor-pointer">
                      <input
                        type="checkbox"
                        checked={studioLlmStream}
                        onChange={(e) => setStudioLlmStream(e.target.checked)}
                        className="mt-0.5 rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                      />
                      <span>
                        <strong>Stream Responses (SSE)</strong>{" "}
                        <span className="text-[#8E877D]">
                          — prevents Cloudflare / proxy 100s timeouts on long planning replies
                        </span>
                      </span>
                    </label>
                  )}

                  {renderAuxLlmFields({
                    title: "Split Vision QC LLM (Optional)",
                    subtitle:
                      "Route still/video Vision QC to a faster or cheaper vision model while keeping your primary LLM for planning.",
                    inheritLabel: "Same as primary LLM",
                    provider: studioQcLlmProvider,
                    onProviderChange: setStudioQcLlmProvider,
                    model: studioQcLlmModel,
                    onModelChange: setStudioQcLlmModel,
                    baseUrl: studioQcLlmBaseUrl,
                    onBaseUrlChange: setStudioQcLlmBaseUrl,
                    stream: studioQcLlmStream,
                    onStreamChange: setStudioQcLlmStream,
                    checkVision: true,
                  })}

                  <div className="pt-2.5 border-t border-[#2E2B26] space-y-2">
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 items-end">
                      <div>
                        <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                          Native Audio Listening Pass
                        </label>
                        <select
                          value={studioAudioListen}
                          onChange={(e) =>
                            setStudioAudioListen(e.target.value as AudioListenMode)
                          }
                          className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6]"
                        >
                          <option value="auto">Auto (when planner lacks native audio)</option>
                          <option value="always">Always run listening pass</option>
                          <option value="never">Never (text &amp; DSP features only)</option>
                        </select>
                      </div>
                      <p className="text-[10px] text-[#8E877D]">
                        When enabled, runs 1 native MP3 listening call (using Audio LLM or Gemini
                        Vision QC LLM) so text-only planners hear groove, timbre &amp; delivery.
                      </p>
                    </div>
                    {studioAudioListen !== "never" &&
                      renderAuxLlmFields({
                        title: "Audio Listening LLM Override (Optional)",
                        subtitle:
                          "Audio-capable model (e.g. Gemini) for the listening pass. Defaults to Vision QC LLM when Gemini.",
                        inheritLabel: "Auto (use Gemini QC LLM if set)",
                        provider: studioAudioLlmProvider,
                        onProviderChange: setStudioAudioLlmProvider,
                        model: studioAudioLlmModel,
                        onModelChange: setStudioAudioLlmModel,
                        baseUrl: studioAudioLlmBaseUrl,
                        onBaseUrlChange: setStudioAudioLlmBaseUrl,
                        stream: studioAudioLlmStream,
                        onStreamChange: setStudioAudioLlmStream,
                        checkVision: false,
                      })}
                  </div>

                  {(() => {
                    const activeCloudProviders = Array.from(
                      new Set(
                        [studioLlmProvider, studioQcLlmProvider, studioAudioLlmProvider].filter(
                          (p): p is LlmProvider => Boolean(p) && p !== "ollama"
                        )
                      )
                    );
                    if (activeCloudProviders.length === 0) return null;
                    return (
                      <div className="pt-2 border-t border-[#2E2B26] space-y-2.5">
                        {activeCloudProviders.includes("anthropic") &&
                          renderSecretInput({
                            label: "Anthropic API Key",
                            placeholder: "sk-ant-...",
                            value: anthropicKey,
                            onChange: setAnthropicKey,
                            saved: Boolean(studio?.has_anthropic_api_key),
                            envSet: Boolean(studio?.env_anthropic_api_key),
                            cleared: clearAnthropicKey,
                            onToggleClear: () => setClearAnthropicKey((v) => !v),
                          })}
                        {activeCloudProviders.includes("openai") &&
                          renderSecretInput({
                            label: "OpenAI API Key",
                            placeholder: "sk-...",
                            value: openaiKey,
                            onChange: setOpenaiKey,
                            saved: Boolean(studio?.has_openai_api_key),
                            envSet: Boolean(studio?.env_openai_api_key),
                            cleared: clearOpenaiKey,
                            onToggleClear: () => setClearOpenaiKey((v) => !v),
                          })}
                        {activeCloudProviders.includes("gemini") &&
                          renderSecretInput({
                            label: "Google Gemini API Key",
                            placeholder: "AIza...",
                            value: geminiKey,
                            onChange: setGeminiKey,
                            saved: Boolean(studio?.has_gemini_api_key),
                            envSet: Boolean(studio?.env_gemini_api_key),
                            cleared: clearGeminiKey,
                            onToggleClear: () => setClearGeminiKey((v) => !v),
                          })}
                        {activeCloudProviders.includes("openai_compatible") &&
                          renderSecretInput({
                            label: "OpenAI-Compatible API Key",
                            placeholder: "Optional server / OpenRouter key",
                            value: openaiCompatKey,
                            onChange: setOpenaiCompatKey,
                            saved: Boolean(studio?.has_openai_compatible_api_key),
                            envSet: Boolean(studio?.env_openai_compatible_api_key),
                            cleared: clearOpenaiCompatKey,
                            onToggleClear: () => setClearOpenaiCompatKey((v) => !v),
                          })}
                      </div>
                    );
                  })()}

                  <p className="text-[10px] text-[#8E877D]">
                    Secrets are stored locally in <code>studio_settings.json</code> (owner-only
                    permissions), never written to project YAML files, and never sent back to the
                    browser.
                  </p>
                </div>

                <div className="p-3.5 rounded-xl bg-[#161412] border border-[#2E2B26] space-y-2.5">
                  <div className="text-[10px] uppercase tracking-wider text-[#2DD4BF] font-semibold">
                    Audio Transcription (Whisper Model)
                  </div>
                  <p className="text-[11px] text-[#A8A095]">
                    Defaults to <code>large-v3-turbo</code> (~1.6 GB) for best multilingual
                    accuracy. Pick <code>small</code> or <code>medium</code> for faster CPU-only
                    runs.
                  </p>
                  <select
                    aria-label="Whisper transcription model"
                    value={studioWhisperModel}
                    onChange={(e) => setStudioWhisperModel(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6]"
                  >
                    <option value="">Default (large-v3-turbo)</option>
                    <option value="large-v3-turbo">large-v3-turbo (~1.6 GB · best accuracy)</option>
                    <option value="large-v3">large-v3 (~3.0 GB)</option>
                    <option value="medium">medium (~1.5 GB)</option>
                    <option value="small">small (~500 MB · faster on CPU)</option>
                    <option value="base">base (~150 MB · lightest)</option>
                    <option value="tiny">tiny (~75 MB · fastest)</option>
                  </select>
                </div>

                <div className="p-3.5 rounded-xl bg-[#161412] border border-[#2E2B26] space-y-2.5">
                  <div className="text-[10px] uppercase tracking-wider text-[#2DD4BF] font-semibold">
                    Generation Pricing (Optional Cost Estimates)
                  </div>
                  <p className="text-[11px] text-[#A8A095]">
                    Optional unit pricing for first-pass vs. retry-adjusted cost comparisons in the
                    studio review desk. Leave blank to hide cost cards.
                  </p>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <label className="space-y-1">
                      <span className="text-[11px] text-[#A8A095]">Cost per Still (USD)</span>
                      <input
                        type="number"
                        step="0.001"
                        min="0"
                        placeholder="unset (e.g. 0.02)"
                        value={studioStillPriceUsd}
                        onChange={(e) => setStudioStillPriceUsd(e.target.value)}
                        className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="text-[11px] text-[#A8A095]">
                        Cost per Video Second (USD)
                      </span>
                      <input
                        type="number"
                        step="0.001"
                        min="0"
                        placeholder="unset (e.g. 0.05)"
                        value={studioVideoPricePerSecUsd}
                        onChange={(e) => setStudioVideoPricePerSecUsd(e.target.value)}
                        className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                      />
                    </label>
                  </div>
                </div>

                {renderDiagnosticsPanel()}
              </>
            )
          ) : !project ? (
            <div className="p-4 rounded-xl bg-[#161412] border border-[#2E2B26] space-y-2">
              <div className="font-semibold text-[#F4EFE6]">
                {tab === "project" ? "Project Engine Settings" : "Advanced Pipeline Settings"}
              </div>
              <p className="text-[11px] text-[#A8A095] leading-relaxed">
                {tab === "project"
                  ? "Project Engine settings (Demo vs. Live GPU mode and per-project ComfyUI / LLM overrides) apply to an individual project."
                  : "Advanced Pipeline settings (render cache, reference upload deduplication, VRAM floor, vision QC, and lip-sync repair) apply to an individual project."}
              </p>
              <p className="text-[11px] text-[#2DD4BF]">
                Open an existing project or create a new one, then open Settings to configure this
                tab.
              </p>
            </div>
          ) : tab === "project" ? (
            <>
              {allowDemoMode && (
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => setDraftDemoMode(true)}
                    className={`p-3 rounded-xl border text-left transition cursor-pointer ${
                      draftDemoMode
                        ? "bg-[#F0A500]/15 border-[#F0A500] text-[#F4EFE6]"
                        : "bg-[#12110F] border-[#2E2B26] text-[#D8D1C6] hover:border-[#47423A]"
                    }`}
                  >
                    <div className="font-semibold">Local Demo Mode</div>
                    <div className="text-[11px] text-[#A8A095] mt-0.5">
                      No GPU or API keys needed
                    </div>
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      if (draftDemoMode) {
                        const nextComfy = studioComfyUrl.trim() || studio?.comfy_url || "";
                        if (nextComfy) handleComfyUrlChange(nextComfy);
                        setDraftLlmProvider(studioLlmProvider);
                        setDraftLlmModel(studioLlmModel);
                        setDraftLlmBaseUrl(studioLlmBaseUrl);
                        setDraftLlmStream(studioLlmStream);
                        setDraftQcLlmProvider(studioQcLlmProvider);
                        setDraftQcLlmModel(studioQcLlmModel);
                        setDraftQcLlmBaseUrl(studioQcLlmBaseUrl);
                        setDraftQcLlmStream(studioQcLlmStream);
                        setDraftAudioListen(studioAudioListen);
                        setDraftAudioLlmProvider(studioAudioLlmProvider);
                        setDraftAudioLlmModel(studioAudioLlmModel);
                        setDraftAudioLlmBaseUrl(studioAudioLlmBaseUrl);
                        setDraftAudioLlmStream(studioAudioLlmStream);
                      }
                      setDraftDemoMode(false);
                    }}
                    className={`p-3 rounded-xl border text-left transition cursor-pointer ${
                      !draftDemoMode
                        ? "bg-[#1FB6A6]/15 border-[#1FB6A6] text-[#F4EFE6]"
                        : "bg-[#12110F] border-[#2E2B26] text-[#D8D1C6] hover:border-[#47423A]"
                    }`}
                  >
                    <div className="font-semibold">Live GPU (ComfyUI + LLM)</div>
                    <div className="text-[11px] text-[#A8A095] mt-0.5">
                      Local PC, LAN, or cloud GPU
                    </div>
                  </button>
                </div>
              )}

              {!allowDemoMode || !draftDemoMode ? (
                <div className="space-y-3">
                  <div>
                    <div className="flex items-center justify-between mb-1">
                      <label className="text-[11px] font-medium text-[#E6DFD3]">
                        Project ComfyUI Endpoint
                      </label>
                      <span className="text-[11px] text-[#2DD4BF]">
                        {isLocal ? "Local · Upload Dedup OFF" : "Remote · Upload Dedup ON"}
                      </span>
                    </div>
                    <input
                      type="url"
                      value={draftComfyUrl}
                      onChange={(e) => handleComfyUrlChange(e.target.value)}
                      placeholder={studio?.comfy_url || "http://127.0.0.1:8188"}
                      className="w-full px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                    />
                    <p className="text-[10px] text-[#8E877D] mt-1">
                      Uses authentication and Comfy.org API key from{" "}
                      <button
                        type="button"
                        onClick={() => setTab("studio")}
                        className="text-[#2DD4BF] underline cursor-pointer"
                      >
                        Studio &amp; Keys
                      </button>
                      .
                    </p>
                  </div>

                  <label className="flex items-center gap-2 text-xs text-[#E6DFD3] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={draftLlmEnabled}
                      onChange={(e) => setDraftLlmEnabled(e.target.checked)}
                      className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                    />
                    Enable LLM direction, prompt rewrites &amp; vision QC
                  </label>

                  {draftLlmEnabled && (
                    <div className="space-y-2.5">
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        <div>
                          <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                            LLM Provider
                          </label>
                          <select
                            value={draftLlmProvider}
                            onChange={(e) => {
                              const next = e.target.value as LlmProvider;
                              setDraftLlmProvider(next);
                              setDraftLlmModel(defaultModelForProvider(next));
                            }}
                            className="w-full px-2.5 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6]"
                          >
                            {LLM_PROVIDERS.map((p) => (
                              <option key={p.value} value={p.value}>
                                {p.label}
                              </option>
                            ))}
                          </select>
                        </div>
                        <div>
                          <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                            LLM Model
                          </label>
                          <input
                            type="text"
                            value={draftLlmModel}
                            onChange={(e) => setDraftLlmModel(e.target.value)}
                            placeholder={modelPlaceholderFor(draftLlmProvider)}
                            className="w-full px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                          />
                        </div>
                      </div>

                      {providerUsesBaseUrl(draftLlmProvider) && (
                        <div>
                          <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                            LLM Base URL Override{" "}
                            <span className="text-[#8E877D]">(optional)</span>
                          </label>
                          <input
                            type="url"
                            value={draftLlmBaseUrl}
                            onChange={(e) => setDraftLlmBaseUrl(e.target.value)}
                            placeholder={
                              studio?.llm_base_url ||
                              (draftLlmProvider === "openai_compatible"
                                ? "http://127.0.0.1:1234/v1"
                                : "http://127.0.0.1:11434")
                            }
                            className="w-full px-3 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] font-mono placeholder-[#6E685F] focus:outline-none focus:border-[#1FB6A6]"
                          />
                        </div>
                      )}

                      {providerSupportsStream(draftLlmProvider) && (
                        <label className="flex items-start gap-2 text-[11px] text-[#E6DFD3] cursor-pointer">
                          <input
                            type="checkbox"
                            checked={draftLlmStream}
                            onChange={(e) => setDraftLlmStream(e.target.checked)}
                            className="mt-0.5 rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                          />
                          <span>
                            <strong>Stream Responses (SSE)</strong>{" "}
                            <span className="text-[#8E877D]">
                              — avoids proxy idle timeouts on long planning replies
                            </span>
                          </span>
                        </label>
                      )}

                      {renderAuxLlmFields({
                        title: "Project Split Vision QC LLM (Optional)",
                        subtitle: "Override Vision QC to a separate faster/cheaper vision model.",
                        inheritLabel: "Same as project primary LLM",
                        provider: draftQcLlmProvider,
                        onProviderChange: setDraftQcLlmProvider,
                        model: draftQcLlmModel,
                        onModelChange: setDraftQcLlmModel,
                        baseUrl: draftQcLlmBaseUrl,
                        onBaseUrlChange: setDraftQcLlmBaseUrl,
                        stream: draftQcLlmStream,
                        onStreamChange: setDraftQcLlmStream,
                        checkVision: true,
                      })}

                      <div className="pt-2 border-t border-[#2E2B26] space-y-2">
                        <div>
                          <label className="block text-[11px] font-medium text-[#E6DFD3] mb-1">
                            Native Audio Listening Pass
                          </label>
                          <select
                            value={draftAudioListen}
                            onChange={(e) =>
                              setDraftAudioListen(e.target.value as AudioListenMode)
                            }
                            className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6]"
                          >
                            <option value="auto">Auto (when planner lacks native audio)</option>
                            <option value="always">Always run listening pass</option>
                            <option value="never">Never (text &amp; DSP features only)</option>
                          </select>
                        </div>
                        {draftAudioListen !== "never" &&
                          renderAuxLlmFields({
                            title: "Project Audio Listening LLM (Optional)",
                            subtitle:
                              "Audio-capable model for the pre-plan MP3 listening pass (defaults to Gemini QC LLM).",
                            inheritLabel: "Auto (use Gemini QC LLM if set)",
                            provider: draftAudioLlmProvider,
                            onProviderChange: setDraftAudioLlmProvider,
                            model: draftAudioLlmModel,
                            onModelChange: setDraftAudioLlmModel,
                            baseUrl: draftAudioLlmBaseUrl,
                            onBaseUrlChange: setDraftAudioLlmBaseUrl,
                            stream: draftAudioLlmStream,
                            onStreamChange: setDraftAudioLlmStream,
                            checkVision: false,
                          })}
                      </div>
                    </div>
                  )}
                </div>
              ) : (
                <p className="text-[11px] text-[#A8A095] leading-relaxed">
                  Runs the built-in synthetic ComfyUI &amp; rule director locally so you can test
                  the full workflow without a GPU or API keys.
                </p>
              )}

              {renderDiagnosticsPanel()}
            </>
          ) : (
            <div className="space-y-3">
              <div className="p-3 rounded-xl bg-[#3B82F6]/12 border border-[#3B82F6]/35 flex flex-wrap items-center justify-between gap-2.5 text-[11px] text-[#BFDBFE]">
                <div className="space-y-0.5 flex-1 min-w-[200px]">
                  <div>
                    Detected setup: <strong className="text-[#F4EFE6]">{detectedSetupLabel}</strong>
                  </div>
                  <div className="text-[#93C5FD]">
                    Hover any <strong>?</strong> icon to see what each setting does.
                  </div>
                </div>
                <button
                  type="button"
                  disabled={optimizing}
                  onClick={() => void handleAutoOptimizePipeline()}
                  className="px-3 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#60A5FA]/45 text-[#E6DFD3] text-[11px] font-semibold inline-flex items-center gap-1.5 cursor-pointer transition shrink-0 disabled:opacity-50"
                >
                  <Sparkles className="w-3.5 h-3.5 text-[#60A5FA]" />
                  {optimizing ? "Probing GPU..." : "Auto-Optimize for Setup"}
                </button>
              </div>

              <div className="text-[10px] uppercase tracking-wider text-[#F0A500] font-semibold">
                Speed &amp; GPU Efficiency
              </div>
              <div className="space-y-2">
                {renderToggleRow(
                  "cache_enabled",
                  "Render Cache",
                  "Reuse identical renders across runs to save GPU time",
                  draftCacheEnabled,
                  setDraftCacheEnabled
                )}
                {renderToggleRow(
                  "dedup_uploads",
                  "Deduplicate Reference Uploads",
                  "Avoid re-uploading cast/set images to remote GPUs",
                  draftDedupUploads,
                  setDraftDedupUploads
                )}
                {renderToggleRow(
                  "sort_batch_for_cache",
                  "Optimize Batch Order",
                  "Group similar shots together for faster GPU throughput",
                  draftSortBatch,
                  setDraftSortBatch
                )}
                {draftCleanupAfterDownload !== null &&
                  renderToggleRow(
                    "cleanup_after_download",
                    "Clean Up ComfyUI After Download",
                    "Remove finished jobs from ComfyUI's history once saved",
                    draftCleanupAfterDownload,
                    setDraftCleanupAfterDownload
                  )}
              </div>

              <div className="grid grid-cols-2 gap-2.5 pt-1">
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A8A095]">Min Free VRAM (GiB)</span>
                  <input
                    type="number"
                    step="0.5"
                    min="0.5"
                    max="256"
                    placeholder="off"
                    value={draftMinFreeVram}
                    onChange={(e) => setDraftMinFreeVram(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A8A095]">Max Prompt Chars</span>
                  <input
                    type="number"
                    min="120"
                    max="8000"
                    placeholder="off"
                    value={draftMaxPromptChars}
                    onChange={(e) => setDraftMaxPromptChars(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </label>
              </div>

              <div className="text-[10px] uppercase tracking-wider text-[#2DD4BF] font-semibold pt-2">
                Quality Checks &amp; Audio Sync
              </div>
              <div className="space-y-2">
                {renderToggleRow(
                  "vision_identity",
                  "Vision Face Identity Check",
                  "Compare cropped singer faces against reference sheet (+1 VLM call per close-up)",
                  draftVisionIdentity,
                  setDraftVisionIdentity
                )}
                {renderToggleRow(
                  "vision_blind_observer",
                  "Strict Double-Check Vision QC",
                  "Unbiased two-pass AI review for higher visual accuracy",
                  draftBlindObserver,
                  setDraftBlindObserver
                )}
                {renderToggleRow(
                  "in_place_repair",
                  "Targeted Still Repair",
                  "Fix small flaws in place instead of starting over",
                  draftInPlaceRepair,
                  setDraftInPlaceRepair
                )}
                {renderToggleRow(
                  "smart_cutaway_rescue",
                  "Smart Cutaway Rescue",
                  "Auto-swap stubborn out-of-sync singing shots to b-roll",
                  draftSmartCutaway,
                  setDraftSmartCutaway
                )}
                {draftKeepVisionPassing !== null &&
                  renderToggleRow(
                    "keep_vision_passing_lipsync",
                    "Keep Good Singing Takes",
                    "Review a take that only failed lip-sync instead of replacing it",
                    draftKeepVisionPassing,
                    setDraftKeepVisionPassing
                  )}
                {renderToggleRow(
                  "audio_mirror_pad",
                  "Audio Mirror Tail Padding",
                  "Smooth mirrored tail instead of silence on short clips",
                  draftAudioMirrorPad,
                  setDraftAudioMirrorPad
                )}
                {renderToggleRow(
                  "closeup_face_panel",
                  "Close-Up Face Detail Reference",
                  "Use cropped face panel on close-ups for single-reference workflows",
                  draftCloseupFacePanel,
                  setDraftCloseupFacePanel
                )}
                {renderToggleRow(
                  "keep_still_on_video_fail",
                  "Keep Still on Video Fail",
                  "Preserve passed still frame when video generation fails or retries",
                  draftKeepStillOnVideoFail,
                  setDraftKeepStillOnVideoFail
                )}
                {!draftKeepStillOnVideoFail && (
                  <label className="block space-y-1 px-3 py-2 rounded-xl bg-[#12110F] border border-[#2E2B26]">
                    <span className="text-[11px] font-medium text-[#A8A095]">
                      Max Automatic Still Restarts per Shot (0–10)
                    </span>
                    <input
                      type="number"
                      step="1"
                      min="0"
                      max="10"
                      value={draftMaxStillRestarts}
                      onChange={(e) => setDraftMaxStillRestarts(e.target.value)}
                      className="w-full px-2.5 py-1.5 bg-[#1D1B18] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                    />
                  </label>
                )}
                {renderToggleRow(
                  "pin_character_details",
                  "Pin Character Details",
                  "Include Visual Bible character appearance and invariants in composed prompts",
                  draftPinCharacterDetails,
                  setDraftPinCharacterDetails
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 pt-1">
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A8A095]">Vision Spec Min (0–1)</span>
                  <input
                    type="number"
                    step="0.01"
                    min="0"
                    max="1"
                    placeholder="default (0.60)"
                    value={draftVisionSpec}
                    onChange={(e) => setDraftVisionSpec(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A8A095]">Vision Artifacts Min (0–1)</span>
                  <input
                    type="number"
                    step="0.01"
                    min="0"
                    max="1"
                    placeholder="default (0.50)"
                    value={draftVisionArtifacts}
                    onChange={(e) => setDraftVisionArtifacts(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A8A095]">Vision Character Min (0–1)</span>
                  <input
                    type="number"
                    step="0.01"
                    min="0"
                    max="1"
                    placeholder="default (0.40)"
                    value={draftVisionCharacter}
                    onChange={(e) => setDraftVisionCharacter(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </label>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 pt-1">
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A8A095]">VAE Audio Offset (s)</span>
                  <input
                    type="number"
                    step="0.005"
                    min="-0.25"
                    max="0.25"
                    value={draftAudioVaeOffset}
                    onChange={(e) => setDraftAudioVaeOffset(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A8A095]">Lip-Sync Fallback</span>
                  <select
                    value={draftFallbackMode}
                    onChange={(e) => setDraftFallbackMode(e.target.value as LipsyncFallbackMode)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6]"
                  >
                    <option value="performance">Performance shot</option>
                    <option value="broll">B-roll cutaway</option>
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A8A095]">Vocals Casting</span>
                  <select
                    value={draftVocals}
                    onChange={(e) => setDraftVocals(e.target.value as VocalsMode)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6]"
                  >
                    <option value="auto">Auto (solo / duet)</option>
                    <option value="solo">Solo lead only</option>
                    <option value="multi">Multi-vocalist</option>
                  </select>
                </label>
              </div>

              <div className="text-[10px] uppercase tracking-wider text-[#F26430] font-semibold pt-2 flex flex-wrap items-center gap-2">
                <span>Workflows, Pacing &amp; R2V / Upscale (mvdirector 0.8.0b4)</span>
                {project.workflow_capabilities?.r2v_lipsync && (
                  <span className="px-1.5 py-0.5 rounded bg-[#F26430]/15 border border-[#F26430]/35 text-[#FFB394] normal-case tracking-normal">
                    R2V Lip-Sync Active
                  </span>
                )}
                {project.workflow_capabilities?.upscale_ready && (
                  <span className="px-1.5 py-0.5 rounded bg-[#2DD4BF]/15 border border-[#2DD4BF]/35 text-[#2DD4BF] normal-case tracking-normal">
                    {project.workflow_capabilities.upscale_latent_refine
                      ? "Latent-Refine Upscale Ready"
                      : "Upscale Ready"}
                  </span>
                )}
                {!project.demo_mode &&
                  project.workflow_capabilities &&
                  !project.workflow_capabilities.upscale_ready && (
                    <span
                      className="px-1.5 py-0.5 rounded bg-[#F0A500]/15 border border-[#F0A500]/35 text-[#F0A500] normal-case tracking-normal"
                      title="Final renders will re-generate clips at full resolution instead of upscaling."
                    >
                      {project.workflow_capabilities.upscale_configured
                        ? "Upscale workflow not loadable"
                        : "No upscale workflow"}
                    </span>
                  )}
              </div>

              <div className="space-y-2">
                {renderToggleRow(
                  "nag_enabled",
                  "Distilled Workflow NAG",
                  "Enable NAG switch nodes on cfg=1 video workflows when negative_prompt is set",
                  draftNagEnabled,
                  setDraftNagEnabled
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 pt-1">
                <div className="space-y-1">
                  <div className="flex items-center gap-1">
                    <label className="text-[11px] text-[#A8A095]">
                      B-Roll Pacing Floor (s, max {project.pipeline_settings?.min_clip_seconds ?? 2.5}s)
                    </label>
                    <button
                      type="button"
                      aria-label="Help for B-Roll Pacing Floor"
                      onMouseEnter={(e) => openHelpFor("broll_min_clip_seconds", e.currentTarget)}
                      onMouseLeave={() => setActiveHelp(null)}
                      onFocus={(e) => openHelpFor("broll_min_clip_seconds", e.currentTarget)}
                      onBlur={() => setActiveHelp(null)}
                      className="text-[#7D766D] hover:text-[#60A5FA] cursor-help"
                    >
                      <HelpCircle className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <input
                    type="number"
                    step="0.1"
                    min="0.5"
                    max={project.pipeline_settings?.min_clip_seconds ?? 2.5}
                    placeholder="same as lip-sync"
                    value={draftBrollMinClip}
                    onChange={(e) => setDraftBrollMinClip(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </div>
                <div className="space-y-1">
                  <div className="flex items-center gap-1">
                    <label className="text-[11px] text-[#A8A095]">Non-Lipsync I2V FPS</label>
                    <button
                      type="button"
                      aria-label="Help for Non-Lipsync I2V FPS"
                      onMouseEnter={(e) => openHelpFor("i2v_fps", e.currentTarget)}
                      onMouseLeave={() => setActiveHelp(null)}
                      onFocus={(e) => openHelpFor("i2v_fps", e.currentTarget)}
                      onBlur={() => setActiveHelp(null)}
                      className="text-[#7D766D] hover:text-[#60A5FA] cursor-help"
                    >
                      <HelpCircle className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <input
                    type="number"
                    step="1"
                    min="1"
                    max="60"
                    placeholder="project FPS (24)"
                    value={draftI2vFps}
                    onChange={(e) => setDraftI2vFps(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </div>
              </div>

              <div className="text-[10px] uppercase tracking-wider text-[#2DD4BF] font-semibold pt-2">
                Planning, Props &amp; Opening Hook
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5 pt-1">
                <div className="space-y-1">
                  <div className="flex items-center gap-1">
                    <label className="text-[11px] text-[#A8A095]">Max Hero Props (0–30)</label>
                    <button
                      type="button"
                      aria-label="Help for Max Hero Props"
                      onMouseEnter={(e) => openHelpFor("max_props", e.currentTarget)}
                      onMouseLeave={() => setActiveHelp(null)}
                      onFocus={(e) => openHelpFor("max_props", e.currentTarget)}
                      onBlur={() => setActiveHelp(null)}
                      className="text-[#7D766D] hover:text-[#60A5FA] cursor-help"
                    >
                      <HelpCircle className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <input
                    type="number"
                    step="1"
                    min="0"
                    max="30"
                    value={draftMaxProps}
                    onChange={(e) => setDraftMaxProps(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </div>
                <div className="space-y-1">
                  <div className="flex items-center gap-1">
                    <label className="text-[11px] text-[#A8A095]">Opening Hook Window (s)</label>
                    <button
                      type="button"
                      aria-label="Help for Opening Hook Window"
                      onMouseEnter={(e) => openHelpFor("opening_seconds", e.currentTarget)}
                      onMouseLeave={() => setActiveHelp(null)}
                      onFocus={(e) => openHelpFor("opening_seconds", e.currentTarget)}
                      onBlur={() => setActiveHelp(null)}
                      className="text-[#7D766D] hover:text-[#60A5FA] cursor-help"
                    >
                      <HelpCircle className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <input
                    type="number"
                    step="0.5"
                    min="0"
                    value={draftOpeningSeconds}
                    onChange={(e) => setDraftOpeningSeconds(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </div>
                <div className="space-y-1">
                  <div className="flex items-center gap-1">
                    <label className="text-[11px] text-[#A8A095]">Opening Extra Attempts</label>
                    <button
                      type="button"
                      aria-label="Help for Opening Extra Attempts"
                      onMouseEnter={(e) => openHelpFor("opening_extra_attempts", e.currentTarget)}
                      onMouseLeave={() => setActiveHelp(null)}
                      onFocus={(e) => openHelpFor("opening_extra_attempts", e.currentTarget)}
                      onBlur={() => setActiveHelp(null)}
                      className="text-[#7D766D] hover:text-[#60A5FA] cursor-help"
                    >
                      <HelpCircle className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <input
                    type="number"
                    step="1"
                    min="0"
                    value={draftOpeningExtraAttempts}
                    onChange={(e) => setDraftOpeningExtraAttempts(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </div>
                <div className="space-y-1">
                  <div className="flex items-center gap-1">
                    <label className="text-[11px] text-[#A8A095]">Opening QC Margin (0–0.3)</label>
                    <button
                      type="button"
                      aria-label="Help for Opening QC Margin"
                      onMouseEnter={(e) => openHelpFor("opening_threshold_margin", e.currentTarget)}
                      onMouseLeave={() => setActiveHelp(null)}
                      onFocus={(e) => openHelpFor("opening_threshold_margin", e.currentTarget)}
                      onBlur={() => setActiveHelp(null)}
                      className="text-[#7D766D] hover:text-[#60A5FA] cursor-help"
                    >
                      <HelpCircle className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <input
                    type="number"
                    step="0.01"
                    min="0"
                    max="0.3"
                    value={draftOpeningThresholdMargin}
                    onChange={(e) => setDraftOpeningThresholdMargin(e.target.value)}
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 pt-1">
                <div className="space-y-1">
                  <div className="flex items-center gap-1">
                    <label className="text-[11px] text-[#A8A095]">Reference Notation</label>
                    <button
                      type="button"
                      aria-label="Help for Reference Prompt Notation"
                      onMouseEnter={(e) => openHelpFor("reference_notation", e.currentTarget)}
                      onMouseLeave={() => setActiveHelp(null)}
                      onFocus={(e) => openHelpFor("reference_notation", e.currentTarget)}
                      onBlur={() => setActiveHelp(null)}
                      className="text-[#7D766D] hover:text-[#60A5FA] cursor-help"
                    >
                      <HelpCircle className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <select
                    value={draftReferenceNotation}
                    onChange={(e) =>
                      setDraftReferenceNotation(e.target.value as ReferenceNotation)
                    }
                    className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6]"
                  >
                    <option value="prose">Prose (first/second image)</option>
                    <option value="tags">Tags (@image1 / @image2)</option>
                  </select>
                </div>

                {!draftDemoMode &&
                  (project.workflow_capabilities?.available_workflows?.length ?? 0) > 0 && (
                    <>
                      <label className="space-y-1">
                        <span className="text-[11px] text-[#A8A095]">Lip-Sync Workflow</span>
                        <select
                          value={draftLipsyncWorkflow}
                          onChange={(e) => setDraftLipsyncWorkflow(e.target.value)}
                          className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                        >
                          <option value="">Keep current</option>
                          {project.workflow_capabilities!.available_workflows.map((wf) => (
                            <option key={wf} value={wf}>
                              {wf}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-[#A8A095]">Final Upscale Workflow</span>
                        <select
                          value={draftUpscaleWorkflow}
                          onChange={(e) => setDraftUpscaleWorkflow(e.target.value)}
                          className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                        >
                          <option value="">Disabled (full-res regen)</option>
                          {project.workflow_capabilities!.available_workflows.map((wf) => (
                            <option key={wf} value={wf}>
                              {wf}
                            </option>
                          ))}
                        </select>
                      </label>
                      {(
                        [
                          [
                            "Hero Video",
                            draftHeroVideoWorkflow,
                            setDraftHeroVideoWorkflow,
                          ],
                          [
                            "B-Roll Video",
                            draftBrollVideoWorkflow,
                            setDraftBrollVideoWorkflow,
                          ],
                          [
                            "Draft Preview Video",
                            draftDraftVideoWorkflow,
                            setDraftDraftVideoWorkflow,
                          ],
                          [
                            "Set Plates Image",
                            draftPlatesImageWorkflow,
                            setDraftPlatesImageWorkflow,
                          ],
                          [
                            "Skin Fix Pass",
                            draftSkinFixWorkflow,
                            setDraftSkinFixWorkflow,
                          ],
                        ] as const
                      ).map(([label, val, setter]) => (
                        <label key={label} className="space-y-1">
                          <span className="text-[11px] text-[#A8A095]">{label}</span>
                          <select
                            aria-label={label}
                            value={val}
                            onChange={(e) => setter(e.target.value)}
                            className="w-full px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-mono"
                          >
                            <option value="">Default (inherit)</option>
                            {project.workflow_capabilities!.available_workflows.map((wf) => (
                              <option key={wf} value={wf}>
                                {wf}
                              </option>
                            ))}
                          </select>
                        </label>
                      ))}
                    </>
                  )}
              </div>
            </div>
          )}

          {savedNotice && (
            <div className="p-2.5 rounded-xl bg-[#2DD4BF]/12 border border-[#2DD4BF]/35 text-[#CCFBF1] text-[11px]">
              {savedNotice}
            </div>
          )}

          {error && (
            <div className="p-2.5 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-[11px]">
              {error}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-5 py-3.5 border-t border-[#2E2B26] flex justify-end gap-2 shrink-0 bg-[#1D1B18]">
          <button
            type="button"
            onClick={onClose}
            className="px-3.5 py-1.5 rounded-lg text-xs text-[#A8A095] hover:text-[#F4EFE6] cursor-pointer"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={saving || (!project && tab !== "studio")}
            className="px-4 py-1.5 rounded-lg text-xs font-bold bg-[#F26430] hover:bg-[#FF7847] text-[#141311] disabled:opacity-50 cursor-pointer disabled:cursor-not-allowed"
          >
            {saving ? "Saving..." : "Save Settings"}
          </button>
        </div>
      </form>

      {/* Non-clipped Floating Help Popover */}
      {activeHelp && helpContent && (
        <div
          style={{ left: activeHelp.left, top: activeHelp.top }}
          className="fixed z-[60] w-[290px] p-3.5 rounded-xl bg-[#1D1B18] border border-[#60A5FA]/60 shadow-2xl pointer-events-none space-y-2 text-xs"
        >
          <div className="font-bold text-[#F4EFE6]">{helpContent.title}</div>
          <p className="text-[#D8D1C6] leading-relaxed">{helpContent.what}</p>
          <div className="pt-2 border-t border-[#2E2B26] space-y-1.5 text-[11px]">
            <div className="text-[#2DD4BF] leading-snug">
              <strong>Turn ON:</strong> <span className="text-[#E6DFD3]">{helpContent.on}</span>
            </div>
            <div className="text-[#A8A095] leading-snug">
              <strong>Leave OFF:</strong> {helpContent.off}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
