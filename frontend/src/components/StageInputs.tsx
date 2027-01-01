// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import {
  AudioWaveform,
  Upload,
  Music,
  Mic,
  MicOff,
  Sparkles,
  Wand2,
  CheckCircle2,
  ArrowRight,
  Disc,
  Disc3,
  FileAudio,
  ImagePlus,
  ListMusic,
  Sliders,
  Layers,
  Trash2,
  X,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import { useSpeechDictation } from "../hooks/useSpeechDictation";
import { mergeIncomingLyrics } from "../lib/inputDraftSync";
import {
  SINGING_SHARE_PRESET_VALUES,
  formatLipsyncSharePercent,
  normalizeLipsyncShareOption,
  resolveLipsyncShareUpdate,
} from "../lib/lipsyncShare";
import type {
  MixConfigUpdate,
  MixVisualPacing,
  ProjectDetail,
  ProjectMode,
  TuneResult,
  VideoStyle,
  VocalsMode,
} from "../types";
import { AudioPolishPanel } from "./AudioPolishPanel";
import { ExclusionsInput } from "./ExclusionsInput";
import { HelpTooltip, PHRASE_SLICING_HELP, VOCAL_ONSET_HELP } from "./HelpTooltip";
import { MoodboardList } from "./MoodboardList";

interface StageInputsProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail, advanceToPrompts?: boolean) => void;
  onOpenAudioMix?: () => void;
}

export const StageInputs: React.FC<StageInputsProps> = ({
  project,
  onUpdated,
  onOpenAudioMix,
}) => {
  const [projectMode, setProjectMode] = useState<ProjectMode>(project.mode || "standard");
  const [autoTune, setAutoTune] = useState<boolean>(Boolean(project.auto_tune));
  const [lyrics, setLyrics] = useState(project.inputs.lyrics_text);
  const [tracklistText, setTracklistText] = useState(project.inputs.tracklist_text || "");
  const [tracklistFile, setTracklistFile] = useState<File | null>(null);
  const [musicStyle, setMusicStyle] = useState(project.music_style);
  const [guidance, setGuidance] = useState(project.director_guidance);
  const [exclusions, setExclusions] = useState<string[]>(
    project.inputs.exclusions ?? project.exclusions ?? []
  );
  const [mixFile, setMixFile] = useState<File | null>(null);
  const [vocalsFile, setVocalsFile] = useState<File | null>(null);
  const [drumsFile, setDrumsFile] = useState<File | null>(null);

  // Mix mode configuration state
  const [visualSource, setVisualSource] = useState<"clips" | "stills">(
    project.mix_config?.visual_source || "clips"
  );
  const [visualPacing, setVisualPacing] = useState<MixVisualPacing>(
    project.mix_config?.visual_pacing || "visual_acts"
  );
  const [clipsPerSegment, setClipsPerSegment] = useState<number>(
    project.mix_config?.clips_per_segment ?? 3
  );
  const [clipSeconds, setClipSeconds] = useState<number>(
    project.mix_config?.clip_seconds ?? 8.0
  );
  const [xfadeSeconds, setXfadeSeconds] = useState<number>(
    project.mix_config?.xfade_seconds ?? 1.0
  );
  const [beatPulse, setBeatPulse] = useState<number>(
    project.mix_config?.beat_pulse ?? 0.35
  );
  const [defaultSegmentSeconds, setDefaultSegmentSeconds] = useState<number>(
    project.mix_config?.default_segment_seconds ?? 240.0
  );
  const [chaptersSidecar, setChaptersSidecar] = useState<boolean>(
    project.mix_config?.chapters_sidecar ?? true
  );
  const [hudEnabled, setHudEnabled] = useState<boolean>(
    project.mix_config?.hud.enabled ?? true
  );
  const [hudShowTitle, setHudShowTitle] = useState<boolean>(
    project.mix_config?.hud.show_title ?? true
  );
  const [hudWatermark, setHudWatermark] = useState<string>(
    project.mix_config?.hud.watermark ?? ""
  );
  const [hudShowSpectrum, setHudShowSpectrum] = useState<boolean>(
    project.mix_config?.hud.show_spectrum ?? true
  );
  const [hudPosition, setHudPosition] = useState<
    "bottom_left" | "bottom_right" | "top_left" | "top_right"
  >(project.mix_config?.hud.position || "bottom_left");

  const [ideaPrompt, setIdeaPrompt] = useState("");
  const [videoStyle, setVideoStyle] = useState<VideoStyle>(project.video_style ?? "lipsync");
  const [vocalsMode, setVocalsMode] = useState<VocalsMode>(
    project.pipeline_settings?.vocals ?? "auto"
  );
  const [lipsyncSharePreset, setLipsyncSharePreset] = useState<string>(() =>
    normalizeLipsyncShareOption(project.max_lipsync_share)
  );
  const [performersAlwaysOnScreen, setPerformersAlwaysOnScreen] = useState<boolean>(
    () => project.max_broll_share === 0
  );
  const [separateDrumsOnPrepare, setSeparateDrumsOnPrepare] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const [tuning, setTuning] = useState(false);
  const [tuneResult, setTuneResult] = useState<TuneResult | null>(null);
  const [phraseDpSlicing, setPhraseDpSlicing] = useState<boolean>(
    Boolean(project.pipeline_settings?.phrase_dp_slicing)
  );
  const [preferVocalOnset, setPreferVocalOnset] = useState<boolean>(
    Boolean(project.pipeline_settings?.prefer_vocal_onset)
  );
  const [brollMinClipSeconds, setBrollMinClipSeconds] = useState<string>(
    project.pipeline_settings?.broll_min_clip_seconds != null
      ? String(project.pipeline_settings.broll_min_clip_seconds)
      : ""
  );
  const [saving, setSaving] = useState(false);
  const [planning, setPlanning] = useState(false);
  const [loadingSample, setLoadingSample] = useState(false);
  const [draftingBrief, setDraftingBrief] = useState(false);
  const [uploadingStems, setUploadingStems] = useState(false);
  const [clearingStems, setClearingStems] = useState(false);
  const [uploadingStyleRefs, setUploadingStyleRefs] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const stemPackItems = project.inputs.stems ?? [];
  const styleRefs = project.inputs.style_references ?? [];
  const maxStyleRefs = project.inputs.max_style_ref_images ?? 10;
  const remainingStyleRefSlots = Math.max(0, maxStyleRefs - styleRefs.length);

  const prevProjectIdRef = useRef<string>(project.id);
  const exclusionsKey = JSON.stringify(project.inputs.exclusions ?? project.exclusions ?? []);
  const mixConfigKey = JSON.stringify(project.mix_config ?? null);

  useEffect(() => {
    const switchedProject = prevProjectIdRef.current !== project.id;
    prevProjectIdRef.current = project.id;
    setProjectMode(project.mode || "standard");
    setAutoTune(Boolean(project.auto_tune));
    setLyrics((prev) =>
      mergeIncomingLyrics(prev, project.inputs.lyrics_text, {
        overwriteNonEmpty: switchedProject,
      })
    );
    setTracklistText(project.inputs.tracklist_text || "");
    setMusicStyle(project.music_style);
    setGuidance(project.director_guidance);
    setExclusions(project.inputs.exclusions ?? project.exclusions ?? []);
    setVideoStyle(project.video_style ?? "lipsync");
    setVocalsMode(project.pipeline_settings?.vocals ?? "auto");
    setLipsyncSharePreset(normalizeLipsyncShareOption(project.max_lipsync_share));
    setPerformersAlwaysOnScreen(project.max_broll_share === 0);
    if (project.mix_config) {
      setVisualSource(project.mix_config.visual_source);
      setVisualPacing(project.mix_config.visual_pacing || "visual_acts");
      setClipsPerSegment(project.mix_config.clips_per_segment);
      setClipSeconds(project.mix_config.clip_seconds);
      setXfadeSeconds(project.mix_config.xfade_seconds);
      setBeatPulse(project.mix_config.beat_pulse);
      setDefaultSegmentSeconds(project.mix_config.default_segment_seconds);
      setChaptersSidecar(project.mix_config.chapters_sidecar);
      setHudEnabled(project.mix_config.hud.enabled);
      setHudShowTitle(project.mix_config.hud.show_title);
      setHudWatermark(project.mix_config.hud.watermark || "");
      setHudShowSpectrum(project.mix_config.hud.show_spectrum);
      setHudPosition(project.mix_config.hud.position);
    }
    setPhraseDpSlicing(Boolean(project.pipeline_settings?.phrase_dp_slicing));
    setPreferVocalOnset(Boolean(project.pipeline_settings?.prefer_vocal_onset));
    setBrollMinClipSeconds(
      project.pipeline_settings?.broll_min_clip_seconds != null
        ? String(project.pipeline_settings.broll_min_clip_seconds)
        : ""
    );
  }, [
    project.id,
    project.mode,
    project.auto_tune,
    project.inputs.lyrics_text,
    project.inputs.tracklist_text,
    project.music_style,
    project.director_guidance,
    exclusionsKey,
    project.video_style,
    project.max_lipsync_share,
    project.max_broll_share,
    mixConfigKey,
    project.pipeline_settings?.vocals,
    project.pipeline_settings?.phrase_dp_slicing,
    project.pipeline_settings?.prefer_vocal_onset,
    project.pipeline_settings?.broll_min_clip_seconds,
  ]);

  const styleDictation = useSpeechDictation((transcript) => {
    setMusicStyle((prev) => (prev ? `${prev} ${transcript}` : transcript));
  });

  const guidanceDictation = useSpeechDictation((transcript) => {
    setGuidance((prev) => (prev ? `${prev} ${transcript}` : transcript));
  });

  const buildMixConfigPatch = (): MixConfigUpdate => ({
    visual_source: visualSource,
    visual_pacing: visualPacing,
    clips_per_segment: clipsPerSegment,
    clip_seconds: clipSeconds,
    xfade_seconds: xfadeSeconds,
    beat_pulse: beatPulse,
    default_segment_seconds: defaultSegmentSeconds,
    chapters_sidecar: chaptersSidecar,
    hud: {
      enabled: hudEnabled,
      show_title: hudShowTitle,
      watermark: hudWatermark,
      show_spectrum: hudShowSpectrum,
      position: hudPosition,
    },
  });

  const handleSwitchMode = async (newMode: ProjectMode) => {
    setProjectMode(newMode);
    setError(null);
    setStatusMsg(null);
    try {
      const updated = await api.updateMode(project.id, {
        demo_mode: project.demo_mode,
        mode: newMode,
        auto_tune: autoTune,
        mix_config: newMode === "mix" ? buildMixConfigPatch() : undefined,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to switch project mode");
    }
  };

  const handleSaveInputs = async (): Promise<ProjectDetail | null> => {
    setError(null);
    setStatusMsg(null);
    setSaving(true);
    try {
      let updated: ProjectDetail;
      const mixPatch = projectMode === "mix" ? buildMixConfigPatch() : undefined;
      const lipsyncUpdate =
        projectMode === "standard"
          ? resolveLipsyncShareUpdate(lipsyncSharePreset, project.max_lipsync_share, true)
          : { shouldSend: false, value: null };
      const isUnlimitedLipsync = lipsyncUpdate.shouldSend && lipsyncUpdate.value === null;
      const parsedLipsyncShare: number | null | undefined = lipsyncUpdate.shouldSend
        ? lipsyncUpdate.value
        : undefined;
      const parsedBrollShare: number | null | undefined =
        projectMode !== "standard"
          ? undefined
          : videoStyle === "visual"
            ? project.max_broll_share === 0
              ? null
              : undefined
            : performersAlwaysOnScreen
              ? 0
              : project.max_broll_share === 0
                ? null
                : undefined;
      if (!mixFile && !vocalsFile && !drumsFile && !tracklistFile) {
        updated = await api.updateTextInputs(project.id, {
          lyrics,
          music_style: musicStyle,
          director_guidance: guidance,
          exclusions,
          tracklist_text: projectMode === "mix" ? tracklistText : undefined,
          mode: projectMode,
          auto_tune: autoTune,
          mix_config: mixPatch,
          video_style: projectMode === "standard" ? videoStyle : undefined,
          vocals: projectMode === "standard" ? vocalsMode : undefined,
          max_lipsync_share:
            parsedLipsyncShare === null ||
            (typeof parsedLipsyncShare === "number" && Number.isFinite(parsedLipsyncShare))
              ? parsedLipsyncShare
              : undefined,
          ...(parsedBrollShare !== undefined ? { max_broll_share: parsedBrollShare } : {}),
        });
      } else {
        const form = new FormData();
        if (mixFile) form.append("mix", mixFile);
        if (vocalsFile) form.append("vocals", vocalsFile);
        if (drumsFile) form.append("drums", drumsFile);
        if (tracklistFile) form.append("tracklist_file", tracklistFile);
        else if (projectMode === "mix") form.append("tracklist_text", tracklistText);
        form.append("lyrics_text", lyrics);
        form.append("music_style", musicStyle);
        form.append("director_guidance", guidance);
        form.append("exclusions", JSON.stringify(exclusions));
        form.append("mode", projectMode);
        if (projectMode === "standard") {
          form.append("video_style", videoStyle);
          form.append("vocals_mode", vocalsMode);
          if (isUnlimitedLipsync) {
            form.append("clear_max_lipsync_share", "true");
          } else if (
            typeof parsedLipsyncShare === "number" &&
            Number.isFinite(parsedLipsyncShare)
          ) {
            form.append("max_lipsync_share", String(parsedLipsyncShare));
          }
          if (videoStyle !== "visual" && performersAlwaysOnScreen) {
            form.append("max_broll_share", "0");
          } else if (project.max_broll_share === 0) {
            form.append("clear_max_broll_share", "true");
          }
        }
        updated = await api.uploadInputs(project.id, form);
        if (mixPatch) {
          updated = await api.updateMode(project.id, {
            demo_mode: updated.demo_mode,
            mode: projectMode,
            auto_tune: autoTune,
            mix_config: mixPatch,
          });
        }
      }
      setMixFile(null);
      setVocalsFile(null);
      setDrumsFile(null);
      setTracklistFile(null);
      setStatusMsg(
        projectMode === "mix"
          ? "Mix track, tracklist chapters, loop settings, and style guidance saved."
          : "Track, stems, lyrics, and style guidance saved."
      );
      onUpdated(updated, false);
      return updated;
    } catch (err) {
      // Clear pending file uploads on failure so a corrupt file does not block subsequent saves.
      if (mixFile || vocalsFile || drumsFile || tracklistFile) {
        setMixFile(null);
        setVocalsFile(null);
        setDrumsFile(null);
        setTracklistFile(null);
      }
      setError(err instanceof Error ? err.message : "Failed to save inputs");
      return null;
    } finally {
      setSaving(false);
    }
  };

  const handleLoadSample = async () => {
    setError(null);
    setStatusMsg(null);
    setLoadingSample(true);
    try {
      const updated = await api.loadSampleInputs(project.id);
      setMixFile(null);
      setVocalsFile(null);
      setDrumsFile(null);
      setTracklistFile(null);
      setLyrics(updated.inputs.lyrics_text);
      setStatusMsg(
        projectMode === "mix"
          ? "Sample 36s 3-chapter continuous electronic mix & tracklist loaded!"
          : "Sample 120 BPM mix, vocal stem, drum stem, lyrics, and style loaded!"
      );
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load sample track");
    } finally {
      setLoadingSample(false);
    }
  };

  const handlePrepareFromMix = async () => {
    setError(null);
    setStatusMsg(null);
    const saved = await handleSaveInputs();
    if (!saved) return;
    if (!saved.inputs.has_mix) {
      setError("Upload a Full Audio Track (Mix) first before running Prepare.");
      return;
    }
    setPreparing(true);
    try {
      const res = await api.prepareProject(project.id, {
        overwrite: true,
        separate_drums: separateDrumsOnPrepare,
      });
      setStatusMsg(
        `mvd prepare complete (${res.tempo_bpm.toFixed(0)} BPM, ${res.vocal_windows} vocal window${res.vocal_windows === 1 ? "" : "s"}, ${res.transcribed_words} words transcribed)!`
      );
      onUpdated(res.project, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Audio preparation failed");
    } finally {
      setPreparing(false);
    }
  };

  const handleTuneProject = async (apply: boolean) => {
    setError(null);
    setStatusMsg(null);
    const saved = await handleSaveInputs();
    if (!saved) return;
    if (!saved.inputs.has_mix) {
      setError("Upload an Audio Track (or load sample track) before running Track Auto-Tune.");
      return;
    }
    setTuning(true);
    try {
      const res = await api.tuneProject(project.id, { apply, force: false });
      setTuneResult(res);
      if (apply) {
        setStatusMsg(
          `Applied ${res.adjustments.length} auto-tuned parameter adjustment${res.adjustments.length === 1 ? "" : "s"} to project.yaml.`
        );
      }
      onUpdated(res.project, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Track profiling & tuning failed");
    } finally {
      setTuning(false);
    }
  };

  const handleDraftBrief = async () => {
    if (!ideaPrompt.trim()) return;
    setError(null);
    setStatusMsg(null);
    setDraftingBrief(true);
    try {
      const updated = await api.draftBrief(project.id, {
        idea: ideaPrompt.trim(),
        vibe: musicStyle.trim() || undefined,
        exclusions,
      });
      setLyrics(updated.inputs.lyrics_text);
      setStatusMsg("Drafted lyrics and director brief from concept!");
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to draft brief");
    } finally {
      setDraftingBrief(false);
    }
  };

  const handleUploadStemPack = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const selected = Array.from(files);
    setError(null);
    setStatusMsg(null);
    setUploadingStems(true);
    try {
      const updated = await api.uploadStemPack(project.id, selected);
      const count = updated.inputs.stems?.length ?? 0;
      setStatusMsg(
        `Ingested ${count} stem${count === 1 ? "" : "s"} into inputs/stems/ and routed lead vocals, drums, and mix automatically.`
      );
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to ingest stem pack");
    } finally {
      setUploadingStems(false);
    }
  };

  const handleClearStemPack = async () => {
    setError(null);
    setStatusMsg(null);
    setClearingStems(true);
    try {
      const updated = await api.clearStemPack(project.id);
      setStatusMsg("Cleared extracted multi-stem pack from inputs/stems/.");
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to clear stem pack");
    } finally {
      setClearingStems(false);
    }
  };

  const handleUploadStyleRefs = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const selected = Array.from(files);
    if (selected.length > remainingStyleRefSlots) {
      setError(
        `You can upload at most ${maxStyleRefs} style reference images (${remainingStyleRefSlots} slot${remainingStyleRefSlots === 1 ? "" : "s"} remaining).`
      );
      return;
    }
    setError(null);
    setStatusMsg(null);
    setUploadingStyleRefs(true);
    try {
      const updated = await api.uploadStyleReferences(project.id, selected);
      setStatusMsg(
        `Added ${selected.length} style reference image${selected.length === 1 ? "" : "s"}. Visual style notes updated for mvdirector.`
      );
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to upload style reference images");
    } finally {
      setUploadingStyleRefs(false);
    }
  };

  const handleGeneratePrompts = async () => {
    setError(null);
    setStatusMsg(null);
    const hasExistingWork = Boolean(
      project.prompts_approved ||
        project.video_prompts_approved ||
        Object.values(project.still_approvals).includes("approved") ||
        Object.values(project.video_approvals).includes("approved") ||
        project.manifest?.shots.some(
          (s) => s.still.attempts.length > 0 || s.video.attempts.length > 0
        )
    );
    if (
      hasExistingWork &&
      !window.confirm(
        "Re-running Analyze & Plan will overwrite existing shot prompts and reset approvals. Continue?"
      )
    ) {
      return;
    }
    const saved = await handleSaveInputs();
    if (!saved) return;
    if (!saved.inputs.has_mix) {
      setError(
        "Please upload an Audio Track (or click 'Load Sample Track & Stems') before generating prompts."
      );
      return;
    }
    setPlanning(true);
    try {
      const planLipsyncUpdate =
        projectMode === "standard" && videoStyle === "lipsync"
          ? resolveLipsyncShareUpdate(lipsyncSharePreset, saved.max_lipsync_share, true)
          : { shouldSend: false, value: null };
      const maxLipsyncShare = planLipsyncUpdate.shouldSend ? planLipsyncUpdate.value : undefined;
      const trimmedBrollFloor = brollMinClipSeconds.trim();
      const maxBrollFloor = project.pipeline_settings?.min_clip_seconds ?? 2.5;
      let parsedBrollFloor: number | null = null;
      if (projectMode === "standard" && trimmedBrollFloor !== "") {
        const val = Number(trimmedBrollFloor);
        if (!Number.isFinite(val) || val <= 0 || val > maxBrollFloor) {
          setError(`B-roll min (s) must be between 0.1 and ${maxBrollFloor}s.`);
          return;
        }
        parsedBrollFloor = val;
      }
      const planned = await api.planProject(
        project.id,
        hasExistingWork,
        maxLipsyncShare,
        projectMode === "standard" ? videoStyle : undefined,
        {
          mode: projectMode,
          apply_tuning: autoTune,
          auto_tune: autoTune,
          vocals: projectMode === "standard" && videoStyle === "lipsync" ? vocalsMode : undefined,
          phrase_dp_slicing: phraseDpSlicing,
          prefer_vocal_onset: preferVocalOnset,
          ...(projectMode === "standard"
            ? {
                broll_min_clip_seconds: parsedBrollFloor,
                ...(videoStyle !== "visual" && performersAlwaysOnScreen
                  ? { max_broll_share: 0 }
                  : project.max_broll_share === 0
                    ? { max_broll_share: null }
                    : {}),
              }
            : {}),
        }
      );
      onUpdated(planned, true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "mvdirector planning failed");
    } finally {
      setPlanning(false);
    }
  };

  return (
    <div className="max-w-5xl mx-auto space-y-6">
      {/* Top Banner */}
      <div className="bg-gradient-to-r from-indigo-950/70 via-slate-900 to-fuchsia-950/50 border border-slate-800 rounded-2xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wider text-indigo-400">
            Stage 1 · {projectMode === "mix" ? "Long-Form Mix, Tracklist & Visual Style" : "Audio, Stems, Lyrics & Style Guidance"}
          </span>
          <h2 className="text-xl font-bold text-white mt-0.5">
            {projectMode === "mix"
              ? "Upload Your Long-Form Mix, Cue Chapters & Loop Settings"
              : "Upload Your Track, Stems & Direct the Visual Style"}
          </h2>
          <p className="text-xs text-slate-400 mt-1">
            {projectMode === "mix"
              ? "Supply a continuous DJ mix or album audio file and optional tracklist (.json, .yaml, .cue, .txt). mvdirector analyzes per-chapter BPM/energy and plans seamless loop units with HUD overlays."
              : "Supply your song mix, vocal/drum stems, lyrics, and dictate or type your creative direction. mvdirector will analyze beats/bars and generate the visual bible and shot prompts."}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <div className="inline-flex bg-slate-950 p-1 rounded-xl border border-slate-800">
            <button
              type="button"
              onClick={() => void handleSwitchMode("standard")}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer ${
                projectMode === "standard"
                  ? "bg-indigo-600 text-white shadow"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Music className="w-3.5 h-3.5" /> Standard Song
            </button>
            <button
              type="button"
              onClick={() => void handleSwitchMode("mix")}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer ${
                projectMode === "mix"
                  ? "bg-violet-600 text-white shadow"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Disc3 className="w-3.5 h-3.5" /> Long-Form Mix
            </button>
          </div>
          <button
            type="button"
            disabled={loadingSample}
            onClick={handleLoadSample}
            className="px-4 py-2.5 rounded-xl bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-100 text-xs font-semibold flex items-center gap-2 shrink-0 transition cursor-pointer disabled:opacity-50"
          >
            <Sparkles className="w-4 h-4 text-amber-400" />
            {loadingSample
              ? "Synthesizing..."
              : projectMode === "mix"
                ? "Load Sample Mix & Tracklist"
                : "Load Sample Track & Stems"}
          </button>
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-300 text-xs">
          {error}
        </div>
      )}
      {statusMsg && (
        <div className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-emerald-300 text-xs flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          {statusMsg}
        </div>
      )}

      {/* Audio & Stems Upload Grid */}
      <div className={`grid grid-cols-1 ${projectMode === "mix" ? "md:grid-cols-2" : "md:grid-cols-3"} gap-4`}>
        {/* Main Audio Track */}
        <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-5 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between mb-2">
              <span className="text-xs font-bold text-white flex items-center gap-1.5">
                <Music className="w-4 h-4 text-indigo-400" />{" "}
                {projectMode === "mix" ? "Full Continuous Mix Audio *" : "Full Audio Track (Mix) *"}
              </span>
              {project.inputs.has_mix && (
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-300 font-medium">
                  Ready
                </span>
              )}
            </div>
            <p className="text-[11px] text-slate-400 mb-3">
              Master mix (WAV, MP3, FLAC, M4A). Used for beat analysis and final soundtrack muxing.
            </p>
          </div>

          <div className="space-y-2">
            {project.inputs.has_mix && (
              <audio
                controls
                preload="metadata"
                src={projectFileUrl(
                  project.id,
                  project.inputs.mix_path || "inputs/mix.wav",
                  project.updated_at
                )}
                className="w-full h-8"
              />
            )}
            <div className="flex items-center gap-1.5">
              <label className="flex-1 min-w-0 flex items-center justify-center gap-2 px-3 py-2.5 rounded-xl bg-slate-950 hover:bg-slate-800/70 border border-dashed border-slate-700 text-xs text-slate-300 cursor-pointer transition">
                <Upload className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
                <span className="truncate">
                  {mixFile ? mixFile.name : project.inputs.has_mix ? "Replace Mix Audio" : "Choose Audio File"}
                </span>
                <input
                  type="file"
                  accept="audio/*"
                  className="hidden"
                  onChange={(e) => {
                    setMixFile(e.target.files?.[0] || null);
                    e.target.value = "";
                  }}
                />
              </label>
              {mixFile && (
                <button
                  type="button"
                  title="Clear selected mix file"
                  onClick={() => setMixFile(null)}
                  className="p-2 rounded-xl bg-slate-950 hover:bg-slate-800 border border-slate-700 text-slate-400 hover:text-white transition cursor-pointer shrink-0"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
            {onOpenAudioMix && (
              <button
                type="button"
                onClick={onOpenAudioMix}
                className="w-full py-1.5 px-2.5 rounded-lg bg-fuchsia-500/10 hover:bg-fuchsia-500/20 border border-fuchsia-500/30 text-[11px] font-medium text-fuchsia-200 inline-flex items-center justify-center gap-1.5 cursor-pointer transition"
              >
                <AudioWaveform className="w-3.5 h-3.5 text-fuchsia-400" />
                Build continuous mix with WeaveShift →
              </button>
            )}
          </div>
        </div>

        {projectMode === "standard" ? (
          <>
            {/* Vocal Stem */}
            <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-5 flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between mb-2">
                  <span className="text-xs font-bold text-white flex items-center gap-1.5">
                    <FileAudio className="w-4 h-4 text-fuchsia-400" /> Vocal Stem
                    {videoStyle !== "lipsync" && (
                      <span className="text-[10px] font-medium text-slate-400">(Optional)</span>
                    )}
                  </span>
                  {project.inputs.has_vocals && (
                    <span className="text-[10px] px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-300 font-medium">
                      Ready
                    </span>
                  )}
                </div>
                <p className="text-[11px] text-slate-400 mb-3">
                  Isolated vocal stem (<code className="font-mono text-slate-300">inputs/vocals.wav</code>) for vocal activity detection &amp; lip-sync
                  slices.
                </p>
              </div>

              <div className="space-y-2">
                {project.inputs.has_vocals && (
                  <audio
                    controls
                    preload="metadata"
                    src={projectFileUrl(project.id, "inputs/vocals.wav", project.updated_at)}
                    className="w-full h-8"
                  />
                )}
                <div className="flex items-center gap-1.5">
                  <label className="flex-1 min-w-0 flex items-center justify-center gap-2 px-3 py-2.5 rounded-xl bg-slate-950 hover:bg-slate-800/70 border border-dashed border-slate-700 text-xs text-slate-300 cursor-pointer transition">
                    <Upload className="w-3.5 h-3.5 text-fuchsia-400 shrink-0" />
                    <span className="truncate">
                      {vocalsFile
                        ? vocalsFile.name
                        : project.inputs.has_vocals
                          ? "Replace Vocal Stem"
                          : "Choose Vocal Stem"}
                    </span>
                    <input
                      type="file"
                      accept="audio/*"
                      className="hidden"
                      onChange={(e) => {
                        setVocalsFile(e.target.files?.[0] || null);
                        e.target.value = "";
                      }}
                    />
                  </label>
                  {vocalsFile && (
                    <button
                      type="button"
                      title="Clear selected vocal stem"
                      onClick={() => setVocalsFile(null)}
                      className="p-2 rounded-xl bg-slate-950 hover:bg-slate-800 border border-slate-700 text-slate-400 hover:text-white transition cursor-pointer shrink-0"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              </div>
            </div>

            {/* Drum Stem */}
            <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-5 flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between mb-2">
                  <span className="text-xs font-bold text-white flex items-center gap-1.5">
                    <Disc className="w-4 h-4 text-cyan-400" /> Drum Stem (Optional)
                  </span>
                  {project.inputs.has_drums && (
                    <span className="text-[10px] px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-300 font-medium">
                      Ready
                    </span>
                  )}
                </div>
                <p className="text-[11px] text-slate-400 mb-3">
                  Isolated drum stem (<code className="font-mono text-slate-300">inputs/drums.wav</code>) for sharper downbeat &amp; bar grid locking.
                </p>
              </div>

              <div className="space-y-2">
                {project.inputs.has_drums && (
                  <audio
                    controls
                    preload="metadata"
                    src={projectFileUrl(project.id, "inputs/drums.wav", project.updated_at)}
                    className="w-full h-8"
                  />
                )}
                <div className="flex items-center gap-1.5">
                  <label className="flex-1 min-w-0 flex items-center justify-center gap-2 px-3 py-2.5 rounded-xl bg-slate-950 hover:bg-slate-800/70 border border-dashed border-slate-700 text-xs text-slate-300 cursor-pointer transition">
                    <Upload className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
                    <span className="truncate">
                      {drumsFile
                        ? drumsFile.name
                        : project.inputs.has_drums
                          ? "Replace Drum Stem"
                          : "Choose Drum Stem"}
                    </span>
                    <input
                      type="file"
                      accept="audio/*"
                      className="hidden"
                      onChange={(e) => {
                        setDrumsFile(e.target.files?.[0] || null);
                        e.target.value = "";
                      }}
                    />
                  </label>
                  {drumsFile && (
                    <button
                      type="button"
                      title="Clear selected drum stem"
                      onClick={() => setDrumsFile(null)}
                      className="p-2 rounded-xl bg-slate-950 hover:bg-slate-800 border border-slate-700 text-slate-400 hover:text-white transition cursor-pointer shrink-0"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              </div>
            </div>
          </>
        ) : (
          /* Mix Mode Configuration Card */
          <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-5 space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-bold text-white flex items-center gap-1.5">
                <Sliders className="w-4 h-4 text-violet-400" /> Long-Form Mix Loop &amp; HUD Settings
              </span>
              <span className="text-[10px] px-2 py-0.5 rounded-full bg-violet-500/20 text-violet-300 font-medium">
                {visualSource === "stills" ? "Hero Stills + Camera Drift" : "Loop Video Clips"}
              </span>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs">
              <label className="block col-span-2 sm:col-span-3">
                <span className="text-[10px] text-slate-400 block mb-1">Visual Pacing</span>
                <select
                  value={visualPacing}
                  onChange={(e) => setVisualPacing(e.target.value as MixVisualPacing)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-white"
                >
                  <option value="visual_acts">
                    Visual Acts (Recommended — 3–4 cohesive chapters, ~1.5–2 min cycle)
                  </option>
                  <option value="living_scene">
                    Living Scene (1 seamless locked-camera ambient loop/track, zero mid-song cuts)
                  </option>
                  <option value="unified_pool">
                    Unified Mix Pool (All clips shuffled across the mix with cooldown)
                  </option>
                  <option value="per_track">
                    Per-Track Loops (Classic isolated per-track clip loop)
                  </option>
                </select>
                <span className="text-[10px] text-slate-500 block mt-1">
                  {visualPacing === "visual_acts"
                    ? "Groups long mixes into cohesive visual acts (~12–15 clips per act) so visuals evolve over the hour without short mid-song loops."
                    : visualPacing === "living_scene"
                      ? "Generates 1 stationary ambient loop per track using smooth circular dissolves—lowest GPU cost with distinct per-track scenes."
                      : visualPacing === "unified_pool"
                        ? "Shuffles clips across the whole mix with adjacent-track cooldown so no clip repeats mid-song."
                        : "Each track cycles only its own clips (tip: use 4–6 clips/track on long songs to reduce repetition)."}
                </span>
              </label>
              <label className="block">
                <span className="text-[10px] text-slate-400 block mb-1">Visual Source</span>
                <select
                  value={visualSource}
                  onChange={(e) => setVisualSource(e.target.value as "clips" | "stills")}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-white"
                >
                  <option value="clips">Video Loop Clips</option>
                  <option value="stills">Hero Stills Only (Fast)</option>
                </select>
              </label>
              <label className="block">
                <span className="text-[10px] text-slate-400 block mb-1">
                  {visualPacing === "living_scene"
                    ? "Loops / Chapter (Locked to 1)"
                    : "Loops / Chapter (1–6)"}
                </span>
                <input
                  type="number"
                  min={1}
                  max={6}
                  disabled={visualPacing === "living_scene"}
                  value={visualPacing === "living_scene" ? 1 : clipsPerSegment}
                  onChange={(e) => setClipsPerSegment(Math.max(1, Math.min(6, Number(e.target.value) || 1)))}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-white disabled:opacity-50"
                />
              </label>
              <label className="block">
                <span className="text-[10px] text-slate-400 block mb-1">Loop Clip (4–8s)</span>
                <input
                  type="number"
                  min={4}
                  max={8}
                  step={0.5}
                  value={clipSeconds}
                  onChange={(e) => setClipSeconds(Math.max(4, Math.min(8, Number(e.target.value) || 8)))}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-white"
                />
              </label>
              <label className="block">
                <span className="text-[10px] text-slate-400 block mb-1">Crossfade (0.25–3s)</span>
                <input
                  type="number"
                  min={0.25}
                  max={3}
                  step={0.05}
                  value={xfadeSeconds}
                  onChange={(e) => setXfadeSeconds(Math.max(0.25, Math.min(3, Number(e.target.value) || 1.0)))}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-white"
                />
              </label>
              <label className="block">
                <span className="text-[10px] text-slate-400 block mb-1">Beat Pulse (0–1)</span>
                <input
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  value={beatPulse}
                  onChange={(e) => setBeatPulse(Math.max(0, Math.min(1, Number(e.target.value) || 0)))}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-white"
                />
              </label>
              <label className="block">
                <span className="text-[10px] text-slate-400 block mb-1">HUD Position</span>
                <select
                  value={hudPosition}
                  onChange={(e) =>
                    setHudPosition(
                      e.target.value as "bottom_left" | "bottom_right" | "top_left" | "top_right"
                    )
                  }
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-white"
                >
                  <option value="bottom_left">Bottom Left</option>
                  <option value="bottom_right">Bottom Right</option>
                  <option value="top_left">Top Left</option>
                  <option value="top_right">Top Right</option>
                </select>
              </label>
            </div>

            <div className="flex flex-wrap items-center gap-3 pt-1 text-[11px] text-slate-300">
              <label className="flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={hudEnabled}
                  onChange={(e) => setHudEnabled(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950"
                />
                Now-Playing HUD
              </label>
              {hudEnabled && (
                <>
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={hudShowTitle}
                      onChange={(e) => setHudShowTitle(e.target.checked)}
                      className="rounded border-slate-700 bg-slate-950"
                    />
                    Track Title
                  </label>
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={hudShowSpectrum}
                      onChange={(e) => setHudShowSpectrum(e.target.checked)}
                      className="rounded border-slate-700 bg-slate-950"
                    />
                    Audio Spectrum
                  </label>
                  <input
                    type="text"
                    value={hudWatermark}
                    onChange={(e) => setHudWatermark(e.target.value)}
                    placeholder="HUD Watermark (optional)"
                    className="px-2 py-1 rounded bg-slate-950 border border-slate-800 text-[11px] text-white w-40"
                  />
                </>
              )}
              <label className="flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={chaptersSidecar}
                  onChange={(e) => setChaptersSidecar(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950"
                />
                YouTube .chapters.txt
              </label>
            </div>
          </div>
        )}
      </div>

      {/* mvdirector 0.4/0.5: One-Command Audio Prep (mvd prepare) & Track Auto-Tune (mvd tune) */}
      <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-5 space-y-4">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
          <div>
            <h3 className="text-xs font-bold text-white flex items-center gap-1.5">
              <Wand2 className="w-4 h-4 text-indigo-400" />
              {projectMode === "mix"
                ? "Track Profiling & Auto-Match Pacing (mvd tune)"
                : "Single-File Stem Preparation (mvd prepare) & Auto-Match Pacing (mvd tune)"}
            </h3>
            <p className="text-[11px] text-slate-400 mt-0.5">
              {projectMode === "mix"
                ? "Inspect your audio track profile and match shot pacing parameters before planning."
                : "Only have a master mix? Run Prepare Stems & Lyrics to separate vocals/drums and transcribe word-timestamped lyrics, or run Profile & Match Pacing to adapt cut pace, duet turns, and lip-sync thresholds (does not pitch-correct audio)."}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            {projectMode === "standard" && (
              <>
                <label className="flex items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer mr-1">
                  <input
                    type="checkbox"
                    checked={separateDrumsOnPrepare}
                    onChange={(e) => setSeparateDrumsOnPrepare(e.target.checked)}
                    className="rounded border-slate-700 bg-slate-950"
                  />
                  Separate drums
                </label>
                <button
                  type="button"
                  disabled={preparing || saving || planning}
                  onClick={handlePrepareFromMix}
                  className="px-3.5 py-2 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/30 border border-indigo-500/40 text-indigo-200 text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
                >
                  <FileAudio className="w-3.5 h-3.5 text-indigo-400" />
                  {preparing ? "Preparing Stems & Lyrics..." : "Prepare Stems & Lyrics (mvd prepare)"}
                </button>
              </>
            )}
            <button
              type="button"
              disabled={tuning || saving || planning}
              onClick={() => void handleTuneProject(false)}
              className="px-3.5 py-2 rounded-xl bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
            >
              <Sliders className="w-3.5 h-3.5 text-amber-400" />
              {tuning ? "Profiling Pacing..." : "Profile & Match Pacing"}
            </button>
          </div>
        </div>

        {tuneResult && (
          <div className="p-4 rounded-xl bg-slate-950/90 border border-slate-800 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-bold text-white">Detected Track Profile:</span>
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-indigo-500/20 text-indigo-300 font-semibold uppercase">
                  {tuneResult.profile.vocal_mode}
                </span>
                {tuneResult.profile.languages.length > 0 && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-cyan-500/20 text-cyan-300 font-medium">
                    Languages: {tuneResult.profile.languages.join(", ")}
                    {tuneResult.profile.multilingual ? " (Multilingual)" : ""}
                  </span>
                )}
                {tuneResult.profile.rap_or_fast_vocal && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-300 font-medium">
                    Fast / Rap
                    {tuneResult.profile.syllables_per_second != null
                      ? ` (${tuneResult.profile.syllables_per_second.toFixed(1)} syll/s)`
                      : ""}
                  </span>
                )}
                {tuneResult.profile.drop_or_chop_heavy && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-fuchsia-500/20 text-fuchsia-300 font-medium">
                    Drop / Chop Heavy
                  </span>
                )}
                {tuneResult.profile.extreme_vocals && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-rose-500/20 text-rose-300 font-medium">
                    Extreme Vocals
                  </span>
                )}
              </div>
              {tuneResult.adjustments.length > 0 && !tuneResult.applied_to_yaml && (
                <button
                  type="button"
                  disabled={tuning}
                  onClick={() => void handleTuneProject(true)}
                  className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold transition cursor-pointer disabled:opacity-50"
                >
                  Apply {tuneResult.adjustments.length} Adjustment{tuneResult.adjustments.length === 1 ? "" : "s"}
                </button>
              )}
            </div>

            {tuneResult.profile.reasons.length > 0 && (
              <ul className="text-[11px] text-slate-400 list-disc list-inside space-y-0.5">
                {tuneResult.profile.reasons.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            )}

            {tuneResult.adjustments.length > 0 ? (
              <div className="space-y-1.5 pt-1">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                  Recommended Config Adjustments {tuneResult.applied_to_yaml ? "(Applied)" : "(Preview)"}
                </div>
                {tuneResult.adjustments.map((adj) => (
                  <div
                    key={adj.key}
                    className="text-[11px] p-2 rounded-lg bg-slate-900 border border-slate-800 flex flex-wrap items-center justify-between gap-2"
                  >
                    <div>
                      <code className="font-mono text-indigo-300">{adj.key}</code>:{" "}
                      <span className="text-slate-400">{JSON.stringify(adj.current)}</span> →{" "}
                      <span className="text-emerald-300 font-semibold">
                        {JSON.stringify(adj.recommended)}
                      </span>
                    </div>
                    <span className="text-slate-400 text-[10px]">{adj.reason}</span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-[11px] text-emerald-300">
                All project parameters already match the optimal profile for this track.
              </p>
            )}
          </div>
        )}
      </div>

      {/* Suno / DAW Multi-Stem Pack Upload (mvdirector 0.7+) */}
      {projectMode === "standard" && (
      <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Layers className="w-4 h-4 text-emerald-400" />
              <span className="text-xs font-bold text-white">
                Suno &amp; DAW Multi-Stem Pack (Optional)
              </span>
              {stemPackItems.length > 0 && (
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-300 font-medium">
                  {stemPackItems.length} stem{stemPackItems.length === 1 ? "" : "s"} detected
                </span>
              )}
            </div>
            <p className="text-[11px] text-slate-400 mt-0.5">
              Drop a Suno stem <code className="font-mono text-slate-300">.zip</code> archive (Auto
              Split, Split from Mix, Premier) or multiple{" "}
              <code className="font-mono text-slate-300">.wav/.mp3/.flac</code> stems. Clean lead
              vocals, drums, harmonic key analysis, per-shot active instrumentation, and a
              synthesized master mix are routed automatically.
            </p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {stemPackItems.length > 0 && (
              <button
                type="button"
                disabled={clearingStems || uploadingStems}
                onClick={handleClearStemPack}
                className="px-3 py-2 rounded-xl bg-slate-950 hover:bg-rose-950/60 border border-slate-700 hover:border-rose-500/40 text-xs text-slate-300 hover:text-rose-200 flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
              >
                <Trash2 className="w-3.5 h-3.5" />
                {clearingStems ? "Clearing..." : "Clear Stems"}
              </button>
            )}
            <label className="px-3.5 py-2 rounded-xl bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/40 text-emerald-200 text-xs font-semibold flex items-center gap-1.5 cursor-pointer transition">
              <Upload className="w-3.5 h-3.5" />
              {uploadingStems ? "Extracting Stems..." : "Upload Stem Pack (.zip / stems)"}
              <input
                type="file"
                multiple
                accept=".zip,.wav,.mp3,.flac,application/zip,audio/*"
                disabled={uploadingStems || clearingStems}
                className="hidden"
                onChange={(e) => {
                  void handleUploadStemPack(e.target.files);
                  e.target.value = "";
                }}
              />
            </label>
          </div>
        </div>

        {stemPackItems.length > 0 && (
          <div className="flex flex-wrap gap-2 pt-1">
            {stemPackItems.map((stem) => (
              <span
                key={stem.id}
                title={stem.path}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-950 border border-slate-800 text-[11px] text-slate-200"
              >
                <span className="font-medium">{stem.name}</span>
                <span className="px-1.5 py-0.5 rounded bg-slate-800 text-emerald-300 font-mono text-[10px]">
                  {stem.role}
                </span>
              </span>
            ))}
          </div>
        )}
      </div>
      )}

      {/* Style, Voice Dictation & Lyrics / Tracklist Section */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Left: Music Style & Director Guidance with Voice Dictation */}
        <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 space-y-5">
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="text-xs font-bold text-white">
                Music Style &amp; Genre{" "}
                <span className="text-[10px] font-normal text-slate-400">(Optional)</span>
              </label>
              <button
                type="button"
                onClick={styleDictation.toggle}
                className={`px-2.5 py-1 rounded-lg text-[11px] font-medium flex items-center gap-1.5 transition cursor-pointer ${
                  styleDictation.isListening
                    ? "bg-rose-600 text-white animate-pulse"
                    : "bg-slate-800 hover:bg-slate-700 text-slate-300"
                }`}
              >
                {styleDictation.isListening ? (
                  <>
                    <MicOff className="w-3 h-3" /> Stop Dictating
                  </>
                ) : (
                  <>
                    <Mic className="w-3 h-3 text-indigo-400" /> Dictate Style
                  </>
                )}
              </button>
            </div>
            <input
              type="text"
              value={musicStyle}
              onChange={(e) => setMusicStyle(e.target.value)}
              placeholder="e.g. Dark synthwave, 120 BPM, pulsing analog bass, ethereal vocals"
              className="w-full px-3.5 py-2.5 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500"
            />
            {styleDictation.error && (
              <p className="text-[11px] text-amber-400 mt-1">{styleDictation.error}</p>
            )}
          </div>

          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="text-xs font-bold text-white">
                Director Visual Guidance &amp; Aesthetic Brief{" "}
                <span className="text-[10px] font-normal text-slate-400">(Optional)</span>
              </label>
              <button
                type="button"
                onClick={guidanceDictation.toggle}
                className={`px-2.5 py-1 rounded-lg text-[11px] font-medium flex items-center gap-1.5 transition cursor-pointer ${
                  guidanceDictation.isListening
                    ? "bg-rose-600 text-white animate-pulse"
                    : "bg-slate-800 hover:bg-slate-700 text-slate-300"
                }`}
              >
                {guidanceDictation.isListening ? (
                  <>
                    <MicOff className="w-3 h-3" /> Listening...
                  </>
                ) : (
                  <>
                    <Mic className="w-3 h-3 text-fuchsia-400" /> Dictate Guidance
                  </>
                )}
              </button>
            </div>
            <textarea
              rows={5}
              value={guidance}
              onChange={(e) => setGuidance(e.target.value)}
              placeholder="Dictate or type camera style, lighting, wardrobe, locations, color palette, mood..."
              className="w-full px-3.5 py-2.5 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500 leading-relaxed"
            />
            {guidanceDictation.error && (
              <p className="text-[11px] text-amber-400 mt-1">{guidanceDictation.error}</p>
            )}
          </div>

          <ExclusionsInput
            variant="slate"
            value={exclusions}
            onChange={setExclusions}
          />

          {/* Optional Style Reference Images */}
          <div className="pt-3 border-t border-slate-800/80 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div>
                <label className="text-xs font-bold text-white flex items-center gap-1.5">
                  <ImagePlus className="w-3.5 h-3.5 text-fuchsia-400" />
                  Style Reference Images{" "}
                  <span className="text-[10px] font-normal text-slate-400">(Optional)</span>
                </label>
                <p className="text-[11px] text-slate-400 mt-0.5">
                  Upload up to {maxStyleRefs} mood/style images. Their visual style is combined
                  with your text direction for mvdirector planning, and the primary image seeds set
                  plates.
                </p>
              </div>
              <span className="text-[10px] px-2 py-0.5 rounded-full bg-slate-800 text-slate-300 font-medium shrink-0">
                {styleRefs.length} / {maxStyleRefs}
              </span>
            </div>

            <label
              className={`flex items-center justify-center gap-2 px-3 py-2.5 rounded-xl bg-slate-950 border border-dashed border-slate-700 text-xs text-slate-300 transition ${
                uploadingStyleRefs || remainingStyleRefSlots === 0
                  ? "opacity-50 cursor-not-allowed"
                  : "hover:bg-slate-800/70 cursor-pointer"
              }`}
            >
              <Upload className="w-3.5 h-3.5 text-fuchsia-400" />
              <span>
                {uploadingStyleRefs
                  ? "Uploading style references..."
                  : remainingStyleRefSlots === 0
                    ? `Limit reached (${maxStyleRefs} images)`
                    : `Add Style Reference Images (${remainingStyleRefSlots} slot${remainingStyleRefSlots === 1 ? "" : "s"} left)`}
              </span>
              <input
                type="file"
                accept="image/png,image/jpeg,image/webp"
                multiple
                disabled={uploadingStyleRefs || remainingStyleRefSlots === 0}
                className="hidden"
                onChange={(e) => {
                  void handleUploadStyleRefs(e.target.files);
                  e.target.value = "";
                }}
              />
            </label>

            {styleRefs.length > 0 && (
              <MoodboardList
                project={project}
                onUpdated={(updated) => onUpdated(updated, false)}
                onError={setError}
              />
            )}

            {project.inputs.style_reference_notes && (
              <div className="p-3 rounded-xl bg-slate-950/80 border border-slate-800/90">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-fuchsia-300 mb-1">
                  Synthesized Visual Style Notes (fed into mvdirector)
                </div>
                <pre className="text-[11px] text-slate-300 whitespace-pre-wrap font-sans leading-relaxed">
                  {project.inputs.style_reference_notes}
                </pre>
              </div>
            )}
          </div>

          {/* Broadcast Audio Polish (Non-Destructive Two-Pass Mastering) */}
          {project.inputs.has_mix && (
            <div className="pt-3 border-t border-slate-800/80">
              <AudioPolishPanel
                project={project}
                onUpdated={(updated) => onUpdated(updated, false)}
                onError={setError}
              />
            </div>
          )}

          {/* Optional AI Concept Brief Drafter (mvd brief) */}
          <div className="pt-3 border-t border-slate-800/80">
            <label className="block text-[11px] font-semibold text-slate-400 mb-1.5">
              Need inspiration? Draft Lyrics &amp; Visual Brief from a 1-line Concept (
              <code className="font-mono text-indigo-300">mvd brief</code>)
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                value={ideaPrompt}
                onChange={(e) => setIdeaPrompt(e.target.value)}
                placeholder="e.g. Rain-soaked cyberpunk rooftop performance at midnight"
                className="flex-1 px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500"
              />
              <button
                type="button"
                disabled={draftingBrief || !ideaPrompt.trim()}
                onClick={handleDraftBrief}
                className="px-3.5 py-2 rounded-xl bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-xs font-semibold text-indigo-300 flex items-center gap-1.5 transition cursor-pointer shrink-0"
              >
                <Wand2 className="w-3.5 h-3.5" />
                {draftingBrief ? "Drafting..." : "Draft Brief"}
              </button>
            </div>
          </div>
        </div>

        {/* Right: Lyrics Editor (Standard) OR Tracklist / Cue Sheet Editor (Mix) */}
        {projectMode === "mix" ? (
          <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 flex flex-col justify-between">
            <div>
              <div className="flex items-center justify-between mb-1.5">
                <label className="text-xs font-bold text-white flex items-center gap-1.5">
                  <ListMusic className="w-4 h-4 text-violet-400" />
                  Tracklist / Cue Sheet{" "}
                  <span className="text-[10px] font-normal text-slate-400">
                    (.json, .yaml, .cue, .txt, or WeaveShift setlist; optional per-track lyrics
                    excerpts)
                  </span>
                </label>
                <label className="text-[11px] text-violet-400 hover:text-violet-300 cursor-pointer font-medium">
                  Upload tracklist
                  <input
                    type="file"
                    accept=".json,.yaml,.yml,.cue,.txt"
                    className="hidden"
                    onChange={async (e) => {
                      const f = e.target.files?.[0];
                      if (f) {
                        setTracklistFile(f);
                        const text = await f.text();
                        setTracklistText(text);
                      }
                    }}
                  />
                </label>
              </div>
              <p className="text-[11px] text-slate-400 mb-3">
                Enter timestamps like <code className="font-mono text-slate-300">00:00 Artist - Track Title</code>,
                a JSON/YAML array, a <code className="font-mono text-slate-300">.cue</code> sheet, or leave blank to
                auto-segment every {defaultSegmentSeconds}s.
              </p>
              <textarea
                rows={13}
                value={tracklistText}
                onChange={(e) => {
                  setTracklistFile(null);
                  setTracklistText(e.target.value);
                }}
                placeholder={
                  "00:00 Neon Pulse - Horizon\n00:12 Velvet Circuit - Drift\n00:24 Solar Echo - Afterglow"
                }
                className="w-full px-3.5 py-2.5 bg-slate-950 border border-slate-800 rounded-xl text-xs font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:border-violet-500 leading-relaxed"
              />
            </div>
          </div>
        ) : (
          <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 flex flex-col justify-between">
            <div>
              <div className="flex items-center justify-between mb-1.5">
                <label className="text-xs font-bold text-white">
                  Song Lyrics (<code className="font-mono text-indigo-300">[Section]</code> tags &amp; lines)
                  {videoStyle !== "lipsync" && (
                    <span className="ml-1.5 text-[10px] font-medium text-slate-400">
                      (Optional for {videoStyle})
                    </span>
                  )}
                </label>
                <label className="text-[11px] text-indigo-400 hover:text-indigo-300 cursor-pointer font-medium">
                  Upload .txt file
                  <input
                    type="file"
                    accept=".txt,.md"
                    className="hidden"
                    onChange={async (e) => {
                      const f = e.target.files?.[0];
                      if (f) {
                        const text = await f.text();
                        setLyrics(text);
                      }
                    }}
                  />
                </label>
              </div>
              <p className="text-[11px] text-slate-400 mb-3">
                Use <code className="font-mono text-slate-300">[Intro]</code>,{" "}
                <code className="font-mono text-slate-300">[Verse 1]</code>,{" "}
                <code className="font-mono text-slate-300">[Chorus]</code> tags to mark sections.
                Multi-singer cues like{" "}
                <code className="font-mono text-slate-300">[Verse 1: Singer A]</code> automatically snap
                shot cuts to section transitions.
              </p>
              <textarea
                rows={11}
                value={lyrics}
                onChange={(e) => setLyrics(e.target.value)}
                placeholder={"[Intro]\n[Verse 1]\nNeon reflections across the midnight rain\n..."}
                className="w-full px-3.5 py-2.5 bg-slate-950 border border-slate-800 rounded-xl text-xs font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:border-indigo-500 leading-relaxed"
              />
            </div>
          </div>
        )}
      </div>

      {/* Action Footer */}
      <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-4 flex flex-wrap items-center justify-between gap-3">
        <button
          type="button"
          disabled={saving || planning}
          onClick={handleSaveInputs}
          className="px-4 py-2.5 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold transition cursor-pointer disabled:opacity-50"
        >
          {saving ? "Saving..." : "Save Inputs"}
        </button>

        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
            <input
              type="checkbox"
              checked={autoTune}
              onChange={(e) => setAutoTune(e.target.checked)}
              disabled={planning || saving}
              className="rounded border-slate-700 bg-slate-950"
            />
            <span className="text-[11px] text-slate-300">Auto-tune on analyze</span>
          </label>

          {projectMode === "standard" && (
            <>
              <label className="flex items-center gap-2 text-xs text-slate-300">
                <span className="text-[11px] text-slate-400">Video style:</span>
                <select
                  value={videoStyle}
                  onChange={(e) => setVideoStyle(e.target.value as VideoStyle)}
                  disabled={planning || saving}
                  title="mvdirector 0.7+ planning.video_style: choose Lip-sync (default), Narrative (recurring characters without lip-sync), or Visual (100% characterless b-roll)."
                  className="px-2.5 py-2 rounded-xl bg-slate-950 border border-slate-800 text-xs text-slate-200 focus:outline-none focus:border-indigo-500"
                >
                  <option value="lipsync">Lip-sync (default)</option>
                  <option value="narrative">Narrative (no lip-sync)</option>
                  <option value="visual">Visual / B-Roll (characterless)</option>
                </select>
              </label>
              {project.manifest && videoStyle !== (project.video_style ?? "lipsync") && (
                <span className="text-[11px] text-amber-300">
                  Takes effect when you re-run Analyze &amp; Plan
                </span>
              )}

              {videoStyle === "lipsync" && (
                <>
                  <label className="flex items-center gap-2 text-xs text-slate-300">
                    <span className="text-[11px] text-slate-400">Singing on camera:</span>
                    <select
                      value={lipsyncSharePreset}
                      onChange={(e) => setLipsyncSharePreset(e.target.value)}
                      disabled={planning || saving}
                      title="mvdirector 0.3+ max_lipsync_share: caps singing-to-camera shots and turns the rest into cutaways with the vocal playing."
                      className="px-2.5 py-2 rounded-xl bg-slate-950 border border-slate-800 text-xs text-slate-200 focus:outline-none focus:border-indigo-500"
                    >
                      <option value="0.35">Hybrid / narrative (35% default)</option>
                      <option value="0.45">Balanced (45%)</option>
                      <option value="0.7">Performance-heavy (70%)</option>
                      <option value="0.2">Narrative / cutaways (20%)</option>
                      <option value="unlimited">All sung shots (100%)</option>
                      {!SINGING_SHARE_PRESET_VALUES.has(lipsyncSharePreset) &&
                        Number.isFinite(Number(lipsyncSharePreset)) && (
                          <option value={lipsyncSharePreset}>
                            Custom ({formatLipsyncSharePercent(lipsyncSharePreset)}%)
                          </option>
                        )}
                    </select>
                  </label>
                  <label className="flex items-center gap-2 text-xs text-slate-300">
                    <span className="text-[11px] text-slate-400">Vocals:</span>
                    <select
                      value={vocalsMode}
                      onChange={(e) => setVocalsMode(e.target.value as VocalsMode)}
                      disabled={planning || saving}
                      title="planning.vocals: Auto detects solo or duet singers; Solo locks all singing lip-sync shots to the primary protagonist so secondary story characters never sing."
                      className="px-2.5 py-2 rounded-xl bg-slate-950 border border-slate-800 text-xs text-slate-200 focus:outline-none focus:border-indigo-500"
                    >
                      <option value="auto">Auto (solo / duet)</option>
                      <option value="solo">Solo lead only</option>
                      <option value="multi">Multi-vocalist</option>
                    </select>
                  </label>
                </>
              )}

              {videoStyle !== "visual" && (
                <label
                  className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer"
                  title="Sets planning.max_broll_share to 0 so non-singing beats stay performance shots with performers on screen instead of empty-room cutaways."
                >
                  <input
                    type="checkbox"
                    checked={performersAlwaysOnScreen}
                    onChange={(e) => setPerformersAlwaysOnScreen(e.target.checked)}
                    disabled={planning || saving}
                    className="rounded border-slate-700 bg-slate-950"
                  />
                  <span className="text-[11px] text-slate-300">
                    Performers always on screen (no empty cutaways)
                  </span>
                </label>
              )}

              <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={phraseDpSlicing}
                  disabled={planning || saving}
                  onChange={(e) => setPhraseDpSlicing(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950 text-indigo-500 focus:ring-indigo-500"
                />
                <span>Phrase-aware slicing</span>
                <HelpTooltip {...PHRASE_SLICING_HELP} />
              </label>

              {videoStyle === "lipsync" && (
                <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={preferVocalOnset}
                    disabled={planning || saving}
                    onChange={(e) => setPreferVocalOnset(e.target.checked)}
                    className="rounded border-slate-700 bg-slate-950 text-indigo-500 focus:ring-indigo-500"
                  />
                  <span>Vocal-onset cuts</span>
                  <HelpTooltip {...VOCAL_ONSET_HELP} />
                </label>
              )}

              <label
                className="flex items-center gap-1.5 text-[11px] text-slate-300"
                title={`Optional shorter minimum clip duration (<= ${project.pipeline_settings?.min_clip_seconds ?? 2.5}s) for high-intensity non-vocal B-roll cuts.`}
              >
                <span className="text-slate-400">B-roll min (s):</span>
                <input
                  type="number"
                  step="0.1"
                  min="0.5"
                  max={project.pipeline_settings?.min_clip_seconds ?? 2.5}
                  placeholder="auto"
                  disabled={planning || saving}
                  value={brollMinClipSeconds}
                  onChange={(e) => setBrollMinClipSeconds(e.target.value)}
                  className="w-16 px-2 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs font-mono text-slate-200 focus:outline-none focus:border-indigo-500"
                />
              </label>
            </>
          )}

          <button
            type="button"
            disabled={planning || saving}
            onClick={handleGeneratePrompts}
            className="px-6 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-fuchsia-600 hover:from-indigo-500 hover:to-fuchsia-500 text-white text-xs font-bold shadow-lg shadow-indigo-600/25 flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
          >
            {planning ? (
              "Running mvdirector Analyze & Plan..."
            ) : (
              <>
                {projectMode === "mix"
                  ? "Analyze Chapters & Plan Mix Loops"
                  : "Analyze Audio & Generate Prompts"}{" "}
                <ArrowRight className="w-4 h-4" />
              </>
            )}
          </button>
        </div>
      </div>
    </div>
  );
};
