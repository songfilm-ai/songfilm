// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Cohesive API client for SongFilm Backend.
 */

import {
  configureApiClient,
  getApiClientConfig,
  mergeRequestHeaders,
  resetApiClientConfig,
  resolveApiUrl,
  resolveProjectFileUrl,
  type ApiClientConfig,
  type ApiErrorContext,
} from "./lib/apiConfig";
import type { CharacterEntryPayload } from "./lib/bandRoster";
import type {
  ApplySuggestedFixRequest,
  AssistantChatResponse,
  AssetsLintResponse,
  AudioListenMode,
  AudioPolishPreset,
  AudioPolishResult,
  AutoOptimizeRequest,
  AutoOptimizeResult,
  BandMemberCommit,
  BroadcastAudioReport,
  ChatMessage,
  CleanupPlan,
  ComfyWiringReport,
  ContinuityMode,
  DetectBandMembersResponse,
  DraftGridLayout,
  DraftGridMode,
  EngineSettingsUpdate,
  EnvironmentReport,
  FinalRenderResolution,
  Framing,
  GenerateShortsPayload,
  InterruptComfyResponse,
  LiveProgressInfo,
  MixCapabilities,
  MixChapterUpdate,
  MixConfigUpdate,
  MixJob,
  MixTrackInfo,
  OutputFormat,
  PipelineSettingsUpdate,
  PlateAngle,
  PrepareResult,
  PropDesign,
  ReferenceSeedMode,
  ReferenceSheetLayout,
  ProjectDetail,
  ProjectMode,
  ProjectSummary,
  ProviderActionRequest,
  ProviderActionResponse,
  ProviderMetadata,
  PullOllamaModelRequest,
  PullOllamaModelResponse,
  ScoringProfile,
  ShortsPlan,
  ShortsProfile,
  ShortsSourceKind,
  ShortsState,
  SendMixToVideoRequest,
  SetDesign,
  SetlistExecuteResult,
  SetlistMode,
  SetlistPlanResult,
  ShotType,
  SongInterpretation,
  StudioSettings,
  TestLlmRequest,
  TestLlmResponse,
  TuneResult,
  TwoTrackExecuteResult,
  TwoTrackMode,
  TwoTrackPlanResult,
  UpdateStudioSettingsRequest,
  ValidateTrackSetResponse,
  VideoCueSheet,
  VideoStyle,
  VocalMethod,
  VocalsMode,
  WardrobeState,
  WorldFact,
} from "./types";

export { configureApiClient, resetApiClientConfig, type ApiClientConfig, type ApiErrorContext };

// Origin of the backend API when it is served from a different host than the UI
// (e.g. "https://api.example.com"). Empty means same-origin, which the Vite dev proxy provides.
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function formatErrorDetail(payload: unknown, status: number): string {
  if (typeof payload === "object" && payload !== null && "detail" in payload) {
    const raw = (payload as { detail: unknown }).detail;
    if (typeof raw === "string") {
      return raw;
    }
    if (Array.isArray(raw)) {
      const messages = raw
        .map((item) => {
          if (typeof item === "string") return item;
          if (typeof item === "object" && item !== null) {
            const obj = item as { loc?: unknown[]; msg?: unknown };
            const loc = Array.isArray(obj.loc)
              ? obj.loc.filter((part) => part !== "body").join(".")
              : "";
            const msg = typeof obj.msg === "string" ? obj.msg : JSON.stringify(item);
            return loc ? `${loc}: ${msg}` : msg;
          }
          return String(item);
        })
        .filter(Boolean);
      if (messages.length > 0) {
        return messages.join("; ");
      }
    }
    return JSON.stringify(raw);
  }
  return `Request failed (${status})`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const cfg = getApiClientConfig();
  const extraHeaders = cfg.getHeaders ? await cfg.getHeaders() : undefined;
  const headers = mergeRequestHeaders(init.headers, extraHeaders, {
    hasBody: Boolean(init.body),
    isFormData: init.body instanceof FormData,
  });

  const fetchFn = cfg.fetchImpl ?? fetch;
  const credentials = init.credentials ?? cfg.credentials;
  const res = await fetchFn(resolveApiUrl(path, API_BASE_URL), {
    ...init,
    headers,
    ...(credentials !== undefined ? { credentials } : {}),
  });
  if (res.status === 204) {
    return undefined as T;
  }

  let payload: unknown = null;
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    payload = await res.json();
  } else {
    payload = await res.text();
  }

  if (!res.ok) {
    const error = new ApiError(formatErrorDetail(payload, res.status), res.status);
    cfg.onError?.(error, {
      path,
      method: (init.method ?? "GET").toUpperCase(),
      status: res.status,
    });
    throw error;
  }

  return payload as T;
}

export function projectFileUrl(projectId: string, relativePath: string, cacheBust?: string): string {
  return resolveProjectFileUrl(projectId, relativePath, API_BASE_URL, cacheBust);
}

export const api = {
  // Projects
  listProjects(): Promise<ProjectSummary[]> {
    return request<ProjectSummary[]>("/api/projects");
  },

  createProject(data: {
    title: string;
    music_style: string;
    director_guidance: string;
    exclusions?: string[];
    demo_mode: boolean;
    mode?: ProjectMode;
    video_style?: VideoStyle;
  }): Promise<ProjectDetail> {
    return request<ProjectDetail>("/api/projects", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  getProject(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}`);
  },

  getProjectProgress(projectId: string): Promise<LiveProgressInfo> {
    return request<LiveProgressInfo>(`/api/projects/${encodeURIComponent(projectId)}/progress`);
  },

  renameProject(projectId: string, title: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    });
  },

  deleteProject(projectId: string): Promise<void> {
    return request<void>(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: "DELETE",
    });
  },

  updateMode(projectId: string, data: EngineSettingsUpdate): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/mode`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
  },

  updateSettings(
    projectId: string,
    data: PipelineSettingsUpdate
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/settings`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
  },

  updateProjectSettings(
    projectId: string,
    data: PipelineSettingsUpdate
  ): Promise<ProjectDetail> {
    return api.updateSettings(projectId, data);
  },

  checkComfyWiring(projectId: string): Promise<ComfyWiringReport> {
    return request<ComfyWiringReport>(
      `/api/projects/${encodeURIComponent(projectId)}/comfy-wiring`
    );
  },

  autoOptimizeProject(
    projectId: string,
    data?: AutoOptimizeRequest
  ): Promise<AutoOptimizeResult> {
    return request<AutoOptimizeResult>(
      `/api/projects/${encodeURIComponent(projectId)}/auto-optimize`,
      {
        method: "POST",
        body: JSON.stringify(data ?? {}),
      }
    );
  },

  getAudioQc(projectId: string): Promise<BroadcastAudioReport> {
    return request<BroadcastAudioReport>(
      `/api/projects/${encodeURIComponent(projectId)}/audio-qc`
    );
  },

  polishAudio(
    projectId: string,
    preset: AudioPolishPreset = "streaming"
  ): Promise<AudioPolishResult> {
    return request<AudioPolishResult>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/polish`,
      {
        method: "POST",
        body: JSON.stringify({ preset }),
      }
    );
  },

  /** Streamable URL of the pre-polish original mix, for Original / Polished A/B listening. */
  polishOriginalUrl(projectId: string, cacheBust?: string): string {
    const path = `/api/projects/${encodeURIComponent(projectId)}/inputs/polish/original`;
    const query = cacheBust ? `?${new URLSearchParams({ v: cacheBust }).toString()}` : "";
    return resolveApiUrl(`${path}${query}`, API_BASE_URL);
  },

  revertPolishAudio(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/polish/revert`,
      {
        method: "POST",
      }
    );
  },

  getEnvironment(params?: {
    comfy_url?: string;
    ollama_url?: string;
  }): Promise<EnvironmentReport> {
    const query = new URLSearchParams();
    if (params?.comfy_url) query.set("comfy_url", params.comfy_url);
    if (params?.ollama_url) query.set("ollama_url", params.ollama_url);
    const qs = query.toString();
    return request<EnvironmentReport>(`/api/environment${qs ? `?${qs}` : ""}`);
  },

  listProviders(capability?: string): Promise<ProviderMetadata[]> {
    const qs = capability ? `?capability=${encodeURIComponent(capability)}` : "";
    return request<ProviderMetadata[]>(`/api/settings/providers${qs}`);
  },

  runProviderAction(
    providerId: string,
    actionId: string,
    data?: ProviderActionRequest
  ): Promise<ProviderActionResponse> {
    return request<ProviderActionResponse>(
      `/api/settings/providers/${encodeURIComponent(providerId)}/actions/${encodeURIComponent(actionId)}`,
      {
        method: "POST",
        body: JSON.stringify(data ?? {}),
      }
    );
  },

  getStudioSettings(): Promise<StudioSettings> {
    return request<StudioSettings>("/api/settings");
  },

  updateStudioSettings(data: UpdateStudioSettingsRequest): Promise<StudioSettings> {
    return request<StudioSettings>("/api/settings", {
      method: "PATCH",
      body: JSON.stringify(data),
    });
  },

  testLlmConnection(data?: TestLlmRequest): Promise<TestLlmResponse> {
    return request<TestLlmResponse>("/api/settings/test-llm", {
      method: "POST",
      body: JSON.stringify(data ?? {}),
    });
  },

  pullOllamaModel(data: PullOllamaModelRequest): Promise<PullOllamaModelResponse> {
    return request<PullOllamaModelResponse>("/api/settings/pull-ollama-model", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  // Inputs & Brief
  uploadInputs(projectId: string, formData: FormData): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/inputs`, {
      method: "POST",
      body: formData,
    });
  },

  updateTextInputs(
    projectId: string,
    data: {
      lyrics: string;
      music_style: string;
      director_guidance: string;
      exclusions?: string[];
      tracklist_text?: string | null;
      tracklist_format?: "txt" | "json" | "yaml" | "cue" | null;
      mode?: ProjectMode;
      auto_tune?: boolean;
      mix_config?: MixConfigUpdate;
      video_style?: VideoStyle;
      vocals?: "auto" | "solo" | "multi";
      max_lipsync_share?: number | null;
      max_broll_share?: number | null;
    }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/inputs/text`, {
      method: "PUT",
      body: JSON.stringify(data),
    });
  },

  patchInputs(
    projectId: string,
    data: {
      lyrics?: string;
      music_style?: string;
      director_guidance?: string;
      exclusions?: string[];
      tracklist_text?: string | null;
      tracklist_format?: "txt" | "json" | "yaml" | "cue" | null;
      mode?: ProjectMode;
      auto_tune?: boolean;
      mix_config?: MixConfigUpdate;
      video_style?: VideoStyle;
      vocals?: "auto" | "solo" | "multi";
      max_lipsync_share?: number | null;
      max_broll_share?: number | null;
    }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/inputs`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
  },

  updateSectionMarkers(
    projectId: string,
    sectionMarkers: Array<{ label: string; start: number; end: number }>
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/section-markers`,
      {
        method: "PATCH",
        body: JSON.stringify({ section_markers: sectionMarkers }),
      }
    );
  },

  uploadStemPack(projectId: string, files: File[]): Promise<ProjectDetail> {
    const form = new FormData();
    for (const file of files) {
      form.append("files", file);
    }
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/stems`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  clearStemPack(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/stems`,
      {
        method: "DELETE",
      }
    );
  },

  prepareAudio(projectId: string, file: File, overwrite = false): Promise<ProjectDetail> {
    const form = new FormData();
    form.append("file", file);
    form.append("overwrite", String(overwrite));
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/prepare`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  uploadTracklist(projectId: string, file: File): Promise<ProjectDetail> {
    const form = new FormData();
    form.append("file", file);
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/tracklist`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  clearTracklist(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/tracklist`,
      {
        method: "DELETE",
      }
    );
  },

  uploadStyleReferences(projectId: string, files: File[]): Promise<ProjectDetail> {
    const form = new FormData();
    for (const file of files) {
      form.append("files", file);
    }
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/style-references`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  updateStyleReferenceDescription(
    projectId: string,
    filename: string,
    description: string
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/style-references/${encodeURIComponent(filename)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ description }),
      }
    );
  },

  deleteStyleReference(projectId: string, filename: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/inputs/style-references/${encodeURIComponent(filename)}`,
      {
        method: "DELETE",
      }
    );
  },

  loadSampleInputs(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/inputs/sample`, {
      method: "POST",
    });
  },

  prepareProject(
    projectId: string,
    data: { overwrite?: boolean; separate_drums?: boolean } = {}
  ): Promise<PrepareResult> {
    return request<PrepareResult>(`/api/projects/${encodeURIComponent(projectId)}/prepare`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  tuneProject(
    projectId: string,
    data: { apply?: boolean; force?: boolean } = {}
  ): Promise<TuneResult> {
    return request<TuneResult>(`/api/projects/${encodeURIComponent(projectId)}/tune`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  draftBrief(
    projectId: string,
    data: { idea: string; vibe?: string; duration?: number; exclusions?: string[] }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/brief`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  // Planning & Prompts Review
  planProject(
    projectId: string,
    force = false,
    maxLipsyncShare?: number | null,
    videoStyle?: VideoStyle,
    options?: {
      mode?: ProjectMode;
      apply_tuning?: boolean;
      auto_tune?: boolean;
      vocals?: VocalsMode;
      phrase_dp_slicing?: boolean;
      prefer_vocal_onset?: boolean;
      broll_min_clip_seconds?: number | null;
      max_broll_share?: number | null;
      audio_listen?: AudioListenMode;
      exclusions?: string[];
    }
  ): Promise<ProjectDetail> {
    const body: {
      force: boolean;
      max_lipsync_share?: number | null;
      max_broll_share?: number | null;
      mode?: ProjectMode;
      apply_tuning?: boolean;
      auto_tune?: boolean;
      video_style?: VideoStyle;
      vocals?: VocalsMode;
      phrase_dp_slicing?: boolean;
      prefer_vocal_onset?: boolean;
      broll_min_clip_seconds?: number | null;
      audio_listen?: AudioListenMode;
      exclusions?: string[];
    } = { force };
    if (maxLipsyncShare !== undefined) {
      body.max_lipsync_share = maxLipsyncShare;
    }
    if (options?.max_broll_share !== undefined) {
      body.max_broll_share = options.max_broll_share;
    }
    if (options?.mode !== undefined) {
      body.mode = options.mode;
    }
    if (options?.apply_tuning !== undefined) {
      body.apply_tuning = options.apply_tuning;
    }
    if (options?.auto_tune !== undefined) {
      body.auto_tune = options.auto_tune;
    }
    if (videoStyle !== undefined) {
      body.video_style = videoStyle;
    }
    if (options?.vocals !== undefined) {
      body.vocals = options.vocals;
    }
    if (options?.phrase_dp_slicing !== undefined) {
      body.phrase_dp_slicing = options.phrase_dp_slicing;
    }
    if (options?.prefer_vocal_onset !== undefined) {
      body.prefer_vocal_onset = options.prefer_vocal_onset;
    }
    if (options?.broll_min_clip_seconds !== undefined) {
      body.broll_min_clip_seconds = options.broll_min_clip_seconds;
    }
    if (options?.audio_listen !== undefined) {
      body.audio_listen = options.audio_listen;
    }
    if (options?.exclusions !== undefined) {
      body.exclusions = options.exclusions;
    }
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/plan`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  updatePrompts(
    projectId: string,
    data: {
      visual_bible?: {
        interpretation?: SongInterpretation | null;
        concept?: string;
        style?: string;
        palette?: string;
        lighting?: string;
        negative_prompt?: string;
        character_name?: string;
        character_appearance?: string;
        character_invariants?: string;
        wardrobe?: WardrobeState[];
        characters?: CharacterEntryPayload[];
        settings?: SetDesign[];
        props?: PropDesign[];
        world_facts?: WorldFact[];
        exclusions?: string[];
        rules?: string[];
      };
      chapters?: MixChapterUpdate[];
      shots?: Array<{
        id: string;
        type?: ShotType;
        framing?: Framing;
        setting?: string;
        wardrobe?: string;
        characters?: string[];
        props?: string[];
        still_prompt?: string;
        motion_prompt?: string;
        allow_cuts?: boolean;
        continuity?: ContinuityMode;
        plate_angle?: PlateAngle | null;
        camera_path_zoom?: number | null;
        sfx_gain_db?: number;
        sfx_duck_db?: number;
        lock_mouth?: boolean;
      }>;
      /**
       * `ProjectDetail.plan_id` the draft was built from. The server answers 409 instead of
       * saving if the project was re-planned since. Send it for whole-blueprint saves.
       */
      base_plan_id?: string;
    }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/prompts`, {
      method: "PUT",
      body: JSON.stringify(data),
    });
  },

  updateBible(
    projectId: string,
    data: {
      interpretation?: SongInterpretation | null;
      concept?: string;
      style?: string;
      palette?: string;
      lighting?: string;
      negative_prompt?: string;
      character_name?: string;
      character_appearance?: string;
      character_invariants?: string;
      wardrobe?: WardrobeState[];
      settings?: SetDesign[];
      props?: PropDesign[];
      world_facts?: WorldFact[];
      exclusions?: string[];
      rules?: string[];
    }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/bible`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
  },

  uploadShotSfx(
    projectId: string,
    shotId: string,
    file: File,
    opts?: { gain_db?: number; duck_db?: number }
  ): Promise<ProjectDetail> {
    const form = new FormData();
    form.append("file", file);
    if (opts?.gain_db !== undefined) form.append("gain_db", String(opts.gain_db));
    if (opts?.duck_db !== undefined) form.append("duck_db", String(opts.duck_db));
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/sfx`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  clearShotSfx(projectId: string, shotId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/sfx`,
      { method: "DELETE" }
    );
  },

  uploadDrivingVideo(
    projectId: string,
    shotId: string,
    file: File,
    opts?: { lock_mouth?: boolean }
  ): Promise<ProjectDetail> {
    const form = new FormData();
    form.append("file", file);
    if (opts?.lock_mouth !== undefined) {
      form.append("lock_mouth", String(opts.lock_mouth));
    }
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/driving-video`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  deleteDrivingVideo(projectId: string, shotId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/driving-video`,
      { method: "DELETE" }
    );
  },

  uploadShotSketch(
    projectId: string,
    shotId: string,
    file: File,
    opts?: { analyze_with_llm?: boolean; reset_still?: boolean }
  ): Promise<ProjectDetail> {
    const form = new FormData();
    form.append("file", file);
    if (opts?.analyze_with_llm !== undefined) {
      form.append("analyze_with_llm", String(opts.analyze_with_llm));
    }
    if (opts?.reset_still !== undefined) {
      form.append("reset_still", String(opts.reset_still));
    }
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/sketch`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  clearShotSketch(
    projectId: string,
    shotId: string,
    opts?: { reset_still?: boolean }
  ): Promise<ProjectDetail> {
    const query =
      opts?.reset_still !== undefined ? `?reset_still=${String(opts.reset_still)}` : "";
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/sketch${query}`,
      { method: "DELETE" }
    );
  },

  approveStillPrompts(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/prompts/approve`,
      { method: "POST" }
    );
  },

  // References & Plates
  generateReferences(
    projectId: string,
    data: { state?: string; character?: string; count?: number } = {}
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/references/generate`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  lockReference(
    projectId: string,
    data: { image_path: string; state?: string; character?: string; single?: boolean }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/references/lock`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  uploadReference(
    projectId: string,
    file: File,
    opts: { state?: string; character?: string; single?: boolean } = {}
  ): Promise<ProjectDetail> {
    const form = new FormData();
    form.append("file", file);
    if (opts.state) form.append("state", opts.state);
    if (opts.character) form.append("character", opts.character);
    if (opts.single !== undefined) form.append("single", String(opts.single));
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/references/upload`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  uploadReferencesMulti(
    projectId: string,
    files: File[],
    opts: {
      angles?: string[];
      state?: string;
      character?: string;
      mode?: ReferenceSeedMode;
      layout?: ReferenceSheetLayout;
      include_back?: boolean;
      count?: number;
      lock?: boolean;
      preserve_uploaded_angles?: boolean;
    } = {}
  ): Promise<ProjectDetail> {
    const form = new FormData();
    for (const file of files) {
      form.append("files", file);
    }
    if (opts.angles && opts.angles.length > 0) {
      const hasAnyAngle = opts.angles.some((a) => a.trim().length > 0);
      if (hasAnyAngle) {
        for (const angle of opts.angles) {
          form.append("angles", angle.trim());
        }
      }
    }
    if (opts.state) form.append("state", opts.state);
    if (opts.character) form.append("character", opts.character);
    if (opts.mode) form.append("mode", opts.mode);
    if (opts.layout) form.append("layout", opts.layout);
    if (opts.include_back !== undefined) form.append("include_back", String(opts.include_back));
    if (opts.count !== undefined) form.append("count", String(opts.count));
    if (opts.lock !== undefined) form.append("lock", String(opts.lock));
    if (opts.preserve_uploaded_angles !== undefined) {
      form.append("preserve_uploaded_angles", String(opts.preserve_uploaded_angles));
    }
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/references/upload-multi`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  synthesizeCharacterTurnaround(
    projectId: string,
    files: File[],
    opts: {
      angles?: string[];
      character?: string;
      character_name?: string;
      appearance?: string;
      wardrobe?: string;
      state?: string;
      mode?: ReferenceSeedMode;
      preserve_uploaded_angles?: boolean;
      layout?: ReferenceSheetLayout;
      include_back?: boolean;
      count?: number;
      lock?: boolean;
    } = {}
  ): Promise<ProjectDetail> {
    const form = new FormData();
    for (const file of files) {
      form.append("files", file);
    }
    if (opts.angles && opts.angles.length > 0) {
      const hasAnyAngle = opts.angles.some((a) => a.trim().length > 0);
      if (hasAnyAngle) {
        for (const angle of opts.angles) {
          form.append("angles", angle.trim());
        }
      }
    }
    if (opts.character) form.append("character", opts.character);
    if (opts.character_name) form.append("character_name", opts.character_name);
    if (opts.appearance) form.append("appearance", opts.appearance);
    if (opts.wardrobe) form.append("wardrobe", opts.wardrobe);
    if (opts.state) form.append("state", opts.state);
    if (opts.mode) form.append("mode", opts.mode);
    if (opts.preserve_uploaded_angles !== undefined) {
      form.append("preserve_uploaded_angles", String(opts.preserve_uploaded_angles));
    }
    if (opts.layout) form.append("layout", opts.layout);
    if (opts.include_back !== undefined) form.append("include_back", String(opts.include_back));
    if (opts.count !== undefined) form.append("count", String(opts.count));
    if (opts.lock !== undefined) form.append("lock", String(opts.lock));
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/references/synthesize-turnaround`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  detectBandMembers(projectId: string, file: File): Promise<DetectBandMembersResponse> {
    const form = new FormData();
    form.append("file", file);
    return request<DetectBandMembersResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/references/detect-members`,
      {
        method: "POST",
        body: form,
      }
    );
  },

  commitBandMembers(
    projectId: string,
    data: { upload_id: string; members: BandMemberCommit[] }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/references/commit-members`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  upsertCharacter(projectId: string, data: CharacterEntryPayload): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/characters`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  deleteCharacter(projectId: string, characterId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}`,
      { method: "DELETE" }
    );
  },

  generatePlates(
    projectId: string,
    data: {
      set_name?: string;
      count?: number;
      style_ref_path?: string;
      use_style_ref?: boolean;
    } = {}
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/plates/generate`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  lockPlate(
    projectId: string,
    data: { image_path: string; set_name: string }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/plates/lock`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  generatePlateTurnaround(
    projectId: string,
    setName: string,
    data: { count?: number; lock?: boolean; inset?: number } = {}
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/plates/${encodeURIComponent(setName)}/turnaround`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  editPlate(
    projectId: string,
    setName: string,
    data: {
      instruction: string;
      angle?: "wide" | "reverse" | "side" | "detail" | null;
      count?: number;
      lock?: boolean;
    }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/plates/${encodeURIComponent(setName)}/edit`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  generateProps(
    projectId: string,
    data: { prop?: string; count?: number } = {}
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/props/generate`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  lockProp(
    projectId: string,
    data: { image_path: string; prop: string }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/props/lock`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  fetchAssetsLint(
    projectId: string,
    params?: { min_shots?: number; min_sections?: number }
  ): Promise<AssetsLintResponse> {
    const query = new URLSearchParams();
    if (params?.min_shots !== undefined) query.set("min_shots", String(params.min_shots));
    if (params?.min_sections !== undefined) query.set("min_sections", String(params.min_sections));
    const qs = query.toString();
    return request<AssetsLintResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/assets/lint${qs ? `?${qs}` : ""}`
    );
  },

  generateDraftGrid(
    projectId: string,
    data: {
      section?: string | null;
      shots?: string[];
      layout?: DraftGridLayout;
      mode?: DraftGridMode;
      draft?: boolean;
      overwrite?: boolean;
      apply_to_shots?: boolean;
      run_qc?: boolean;
    } = {}
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/draft-grid`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  // Stills Generation & Review
  generateStills(
    projectId: string,
    data: { shot_ids?: string[]; chapters?: string[]; skip_preflight?: boolean; draft?: boolean } = {}
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/stills/generate`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  /** Use one of a shot's other takes (even one QC rejected) instead of the current one. */
  chooseTake(
    projectId: string,
    shotId: string,
    data: { kind: "still" | "video"; attempt: number }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/takes/choose`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  reviewStill(
    projectId: string,
    shotId: string,
    data: {
      decision: "approve" | "reject";
      note?: string;
      prompt_override?: string;
      regenerate_now?: boolean;
    }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/stills/${encodeURIComponent(shotId)}/review`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  repairStill(
    projectId: string,
    shotId: string,
    data: {
      instruction?: string;
      prompt_override?: string;
      attempts?: number;
      draft?: boolean;
    } = {}
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/repair-still`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  approveAllStills(projectId: string, chapters?: string[]): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/stills/approve-all`,
      {
        method: "POST",
        body: chapters && chapters.length > 0 ? JSON.stringify({ chapters }) : undefined,
      }
    );
  },

  // Video Prompts & Video Clips Generation / Review
  approveVideoPrompts(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/video-prompts/approve`,
      { method: "POST" }
    );
  },

  generateVideos(
    projectId: string,
    data: { shot_ids?: string[]; chapters?: string[]; draft?: boolean; canary?: boolean } = {}
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/videos/generate`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  reviewVideo(
    projectId: string,
    shotId: string,
    data: {
      decision: "approve" | "reject";
      note?: string;
      prompt_override?: string;
      regenerate_now?: boolean;
      draft?: boolean;
    }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/videos/${encodeURIComponent(shotId)}/review`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  approveAllVideos(projectId: string, chapters?: string[]): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/videos/approve-all`,
      {
        method: "POST",
        body: chapters && chapters.length > 0 ? JSON.stringify({ chapters }) : undefined,
      }
    );
  },

  // Assembly & Offline Final Render
  assembleVideo(
    projectId: string,
    force = false,
    draft = true,
    options?: { chapters?: string[]; rebuild_cache?: boolean }
  ): Promise<ProjectDetail> {
    const body: {
      force: boolean;
      draft: boolean;
      chapters?: string[];
      rebuild_cache?: boolean;
    } = { force, draft };
    if (options?.chapters && options.chapters.length > 0) {
      body.chapters = options.chapters;
    }
    if (options?.rebuild_cache !== undefined) {
      body.rebuild_cache = options.rebuild_cache;
    }
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/assemble`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  startFinalRender(
    projectId: string,
    resolution: FinalRenderResolution
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/final-render`, {
      method: "POST",
      body: JSON.stringify({ resolution }),
    });
  },

  cancelFinalRender(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/final-render/cancel`,
      {
        method: "POST",
      }
    );
  },

  // Shorts / Reels Generator
  getShorts(projectId: string): Promise<ShortsState> {
    return request<ShortsState>(`/api/projects/${encodeURIComponent(projectId)}/shorts`);
  },

  planShorts(
    projectId: string,
    data?: {
      clip_count?: number;
      min_duration?: number;
      max_duration?: number;
      profile_override?: ShortsProfile;
      source?: ShortsSourceKind;
    }
  ): Promise<ShortsPlan> {
    return request<ShortsPlan>(`/api/projects/${encodeURIComponent(projectId)}/shorts/plan`, {
      method: "POST",
      body: JSON.stringify(data ?? {}),
    });
  },

  generateShorts(projectId: string, data?: GenerateShortsPayload): Promise<ShortsState> {
    return request<ShortsState>(`/api/projects/${encodeURIComponent(projectId)}/shorts/generate`, {
      method: "POST",
      body: JSON.stringify(data ?? {}),
    });
  },

  deleteShort(projectId: string, shortId: string): Promise<ShortsState> {
    return request<ShortsState>(
      `/api/projects/${encodeURIComponent(projectId)}/shorts/${encodeURIComponent(shortId)}`,
      { method: "DELETE" }
    );
  },

  clearShorts(projectId: string): Promise<ShortsState> {
    return request<ShortsState>(`/api/projects/${encodeURIComponent(projectId)}/shorts`, {
      method: "DELETE",
    });
  },

  startAutopilot(
    projectId: string,
    data?: { draft?: boolean; video_style?: VideoStyle; mode?: "standard" | "mix" }
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}/autopilot`, {
      method: "POST",
      body: JSON.stringify(data ?? { draft: true }),
    });
  },

  pauseAutopilot(projectId: string): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/autopilot/pause`,
      { method: "POST" }
    );
  },

  interruptComfy(projectId: string): Promise<InterruptComfyResponse> {
    return request<InterruptComfyResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/comfy/interrupt`,
      { method: "POST" }
    );
  },

  // Storage Cleanup (mvd clean)
  previewCleanup(projectId: string, retentionDays?: number | null): Promise<CleanupPlan> {
    const query =
      retentionDays != null ? `?retention_days=${encodeURIComponent(String(retentionDays))}` : "";
    return request<CleanupPlan>(`/api/projects/${encodeURIComponent(projectId)}/cleanup${query}`);
  },

  runCleanup(projectId: string, retentionDays?: number | null): Promise<CleanupPlan> {
    const query =
      retentionDays != null ? `?retention_days=${encodeURIComponent(String(retentionDays))}` : "";
    return request<CleanupPlan>(`/api/projects/${encodeURIComponent(projectId)}/cleanup${query}`, {
      method: "POST",
    });
  },

  // AI Co-Director Assistant
  listAssistantMessages(projectId: string): Promise<ChatMessage[]> {
    return request<ChatMessage[]>(
      `/api/projects/${encodeURIComponent(projectId)}/assistant/messages`
    );
  },

  chatWithAssistant(
    projectId: string,
    data: {
      message: string;
      shot_id?: string | null;
      inspect_media?: boolean;
      auto_apply?: boolean;
    }
  ): Promise<AssistantChatResponse> {
    return request<AssistantChatResponse>(
      `/api/projects/${encodeURIComponent(projectId)}/assistant/chat`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  applyAssistantFix(
    projectId: string,
    data: ApplySuggestedFixRequest
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/projects/${encodeURIComponent(projectId)}/assistant/apply-fix`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },

  clearAssistantMessages(projectId: string): Promise<void> {
    return request<void>(
      `/api/projects/${encodeURIComponent(projectId)}/assistant/messages`,
      { method: "DELETE" }
    );
  },
};

export function mixFileUrl(fileId: string): string {
  return resolveApiUrl(
    `/api/mix/tracks/${encodeURIComponent(fileId)}/stream`,
    API_BASE_URL
  );
}

export const mixApi = {
  getCapabilities(): Promise<MixCapabilities> {
    return request<MixCapabilities>("/api/mix/capabilities");
  },

  listBuiltinProfiles(): Promise<ScoringProfile[]> {
    return request<ScoringProfile[]>("/api/mix/profiles/builtin");
  },

  validateProfileToml(toml: string): Promise<ScoringProfile> {
    return request<ScoringProfile>("/api/mix/profiles/validate", {
      method: "POST",
      body: JSON.stringify({ toml }),
    });
  },

  uploadTrack(file: File): Promise<MixTrackInfo> {
    const form = new FormData();
    form.append("file", file);
    return request<MixTrackInfo>("/api/mix/tracks/upload", {
      method: "POST",
      body: form,
    });
  },

  loadSampleTracks(): Promise<MixTrackInfo[]> {
    return request<MixTrackInfo[]>("/api/mix/tracks/sample", { method: "POST" });
  },

  validateTrackSet(trackIds: string[]): Promise<ValidateTrackSetResponse> {
    return request<ValidateTrackSetResponse>("/api/mix/tracks/validate-set", {
      method: "POST",
      body: JSON.stringify({ track_ids: trackIds }),
    });
  },

  deleteTrack(trackId: string): Promise<void> {
    return request<void>(`/api/mix/tracks/${encodeURIComponent(trackId)}`, {
      method: "DELETE",
    });
  },

  planTwoTrack(params: {
    trackAId: string;
    trackBId: string;
    profileName: string;
    profileToml?: string | null;
    mode?: TwoTrackMode;
    vocalMethod?: VocalMethod;
  }): Promise<MixJob<TwoTrackPlanResult>> {
    return request<MixJob<TwoTrackPlanResult>>("/api/mix/jobs/plan", {
      method: "POST",
      body: JSON.stringify({
        track_a_id: params.trackAId,
        track_b_id: params.trackBId,
        profile_name: params.profileName,
        profile_toml: params.profileToml || null,
        mode: params.mode ?? "all",
        vocal_method: params.vocalMethod ?? "heuristic",
      }),
    });
  },

  previewTwoTrack(
    planJobId: string,
    candidateName: string
  ): Promise<MixJob<TwoTrackExecuteResult>> {
    return request<MixJob<TwoTrackExecuteResult>>(
      `/api/mix/jobs/${encodeURIComponent(planJobId)}/preview`,
      {
        method: "POST",
        body: JSON.stringify({ candidate_name: candidateName }),
      }
    );
  },

  executeTwoTrack(
    planJobId: string,
    candidateName: string,
    outputFormat: OutputFormat = "wav"
  ): Promise<MixJob<TwoTrackExecuteResult>> {
    return request<MixJob<TwoTrackExecuteResult>>(
      `/api/mix/jobs/${encodeURIComponent(planJobId)}/execute`,
      {
        method: "POST",
        body: JSON.stringify({
          candidate_name: candidateName,
          output_format: outputFormat,
        }),
      }
    );
  },

  planSetlist(params: {
    trackIds: string[];
    titles?: string[];
    profileName: string;
    profileToml?: string | null;
    transitionMode?: SetlistMode;
    vocalMethod?: VocalMethod;
    transitionOverrides?: Array<Record<string, unknown>> | null;
  }): Promise<MixJob<SetlistPlanResult>> {
    return request<MixJob<SetlistPlanResult>>("/api/mix/jobs/setlist/plan", {
      method: "POST",
      body: JSON.stringify({
        track_ids: params.trackIds,
        titles: params.titles ?? null,
        profile_name: params.profileName,
        profile_toml: params.profileToml || null,
        transition_mode: params.transitionMode ?? "profile",
        vocal_method: params.vocalMethod ?? "heuristic",
        transition_overrides: params.transitionOverrides ?? null,
      }),
    });
  },

  previewSetlist(planJobId: string): Promise<MixJob<SetlistExecuteResult>> {
    return request<MixJob<SetlistExecuteResult>>(
      `/api/mix/jobs/${encodeURIComponent(planJobId)}/preview-setlist`,
      { method: "POST" }
    );
  },

  executeSetlist(
    planJobId: string,
    outputFormat: OutputFormat = "wav",
    makeSnippets = true
  ): Promise<MixJob<SetlistExecuteResult>> {
    return request<MixJob<SetlistExecuteResult>>(
      `/api/mix/jobs/${encodeURIComponent(planJobId)}/execute-setlist`,
      {
        method: "POST",
        body: JSON.stringify({
          make_snippets: makeSnippets,
          output_format: outputFormat,
        }),
      }
    );
  },

  listJobs(): Promise<MixJob[]> {
    return request<MixJob[]>("/api/mix/jobs");
  },

  getJob<TResult = Record<string, unknown>>(jobId: string): Promise<MixJob<TResult>> {
    return request<MixJob<TResult>>(`/api/mix/jobs/${encodeURIComponent(jobId)}`);
  },

  deleteJob(jobId: string): Promise<void> {
    return request<void>(`/api/mix/jobs/${encodeURIComponent(jobId)}`, {
      method: "DELETE",
    });
  },

  generateCues(planJobId: string, candidateName?: string | null): Promise<VideoCueSheet> {
    return request<VideoCueSheet>(`/api/mix/jobs/${encodeURIComponent(planJobId)}/cues`, {
      method: "POST",
      body: JSON.stringify({ candidate_name: candidateName ?? null }),
    });
  },

  sendToVideoProject(
    executeJobId: string,
    data: SendMixToVideoRequest
  ): Promise<ProjectDetail> {
    return request<ProjectDetail>(
      `/api/mix/jobs/${encodeURIComponent(executeJobId)}/send-to-video`,
      {
        method: "POST",
        body: JSON.stringify(data),
      }
    );
  },
};
