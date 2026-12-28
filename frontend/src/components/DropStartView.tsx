// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  Disc,
  ImagePlus,
  ListChecks,
  Loader2,
  Mic,
  MicOff,
  Music,
  Sparkles,
  Trash2,
  Upload,
  Wand2,
  Zap,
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
import { stageLabel } from "../lib/stepGuide";
import { MAX_MUSIC_STYLE_CHARS, MAX_VIBE_CHARS, splitStyleFields } from "../lib/styleFields";
import { isTurnaroundGenerationAvailable } from "../lib/turnaroundQc";
import { useStudioConfig } from "../studio";
import type { ProjectDetail, ProjectMode, ProjectSummary, VideoStyle } from "../types";
import { AudioPolishPanel } from "./AudioPolishPanel";
import { BandLineupBuilder } from "./BandLineupBuilder";
import { ExclusionsInput } from "./ExclusionsInput";
import { HelpTooltip, PHRASE_SLICING_HELP, VOCAL_ONSET_HELP } from "./HelpTooltip";
import { MoodboardList } from "./MoodboardList";
import { PlanningProgress } from "./PlanningProgress";
import { PreviewModeNotice } from "./PreviewModeNotice";

interface DropStartViewProps {
  project: ProjectDetail | null;
  projects: ProjectSummary[];
  defaultDemoMode?: boolean;
  onSelectProject: (projectId: string) => void;
  onDeleteProject: (projectId: string) => Promise<void>;
  onProjectCreated: (project: ProjectDetail) => void;
  onUpdated: (project: ProjectDetail, advanceStep?: "prompts" | "autopilot") => void;
  /** Opens Settings, where a video generator is connected. */
  onOpenSettings?: () => void;
  /** Bumped each time Settings closes, so the Preview mode notice re-checks the generator. */
  settingsVersion?: number;
}

const LYRICS_PLACEHOLDER =
  "[Verse 1]\nPaste your lyrics here, one line per sung line\nSection tags in square brackets are kept as labels, not sung\n\n[Chorus]\nPaste the same lyrics you gave Suno";

const TRACKLIST_EXTS = new Set([".json", ".yaml", ".yml", ".cue", ".csv"]);
const AUDIO_EXTS = new Set([".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac", ".opus", ".aiff"]);
const MUSIC_VIDEO_ACCEPT =
  ".wav,.mp3,.flac,.m4a,.ogg,.aac,.opus,.aiff,.zip,audio/*,application/zip";
const MIX_ACCEPT =
  ".wav,.mp3,.flac,.m4a,.ogg,.aac,.opus,.aiff,.json,.yaml,.yml,.cue,.csv,audio/*";

function fileExt(name: string): string {
  const idx = name.lastIndexOf(".");
  return idx >= 0 ? name.slice(idx).toLowerCase() : "";
}

function titleFromFilename(name: string): string {
  const stem = name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").trim();
  return stem ? stem.slice(0, 80) : "Untitled Film";
}

function hydrateStyleFields(project: ProjectDetail | null) {
  return splitStyleFields(project?.music_style, project?.director_guidance);
}

export const DropStartView: React.FC<DropStartViewProps> = ({
  project,
  projects,
  defaultDemoMode = true,
  onSelectProject,
  onDeleteProject,
  onProjectCreated,
  onUpdated,
  onOpenSettings,
  settingsVersion = 0,
}) => {
  const { features } = useStudioConfig();
  const [mode, setMode] = useState<ProjectMode>(project?.mode ?? "standard");
  const [videoStyle, setVideoStyle] = useState<VideoStyle>(project?.video_style ?? "lipsync");
  const [musicStyle, setMusicStyle] = useState(() => hydrateStyleFields(project).musicStyle);
  const [vibe, setVibe] = useState(() => hydrateStyleFields(project).vibe);
  const [exclusions, setExclusions] = useState<string[]>(
    project?.inputs.exclusions ?? project?.exclusions ?? []
  );
  const [lyrics, setLyrics] = useState(project?.inputs.lyrics_text ?? "");
  const [lipsyncShare, setLipsyncShare] = useState<string>(() =>
    normalizeLipsyncShareOption(project?.max_lipsync_share)
  );
  const [performersAlwaysOnScreen, setPerformersAlwaysOnScreen] = useState<boolean>(
    () => project?.max_broll_share === 0
  );
  const [phraseDp, setPhraseDp] = useState(() =>
    project?.stage === "inputs"
      ? Boolean(project.inputs.has_vocals)
      : Boolean(project?.pipeline_settings?.phrase_dp_slicing ?? project?.inputs.has_vocals)
  );
  const [preferVocalOnset, setPreferVocalOnset] = useState(() =>
    project?.stage === "inputs"
      ? Boolean(project.inputs.has_vocals) && (project.video_style ?? "lipsync") === "lipsync"
      : Boolean(
          project?.pipeline_settings?.prefer_vocal_onset ??
            (Boolean(project?.inputs.has_vocals) &&
              (project?.video_style ?? "lipsync") === "lipsync")
        )
  );
  const userTouchedLipsyncShareRef = useRef(false);
  const userTouchedPhraseDpRef = useRef(false);
  const userTouchedPreferVocalOnsetRef = useRef(false);
  const [showMore, setShowMore] = useState(false);
  // Whether a new project would render for real (a video generator is connected). Null until
  // known. Mirrors ensureProject: Demo Mode unless defaultDemoMode is off or a ComfyUI URL is set.
  const [generatorConnected, setGeneratorConnected] = useState<boolean | null>(
    defaultDemoMode ? null : true
  );
  const [showAllProjects, setShowAllProjects] = useState(false);
  const [ideaPrompt, setIdeaPrompt] = useState("");
  const [dragActive, setDragActive] = useState(false);

  const [busyLabel, setBusyLabel] = useState<string | null>(null);
  // Which bottom-bar button started the current work, so it can show its own spinner.
  const [pendingCta, setPendingCta] = useState<"review" | "autopilot" | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Errors from the "make the video" buttons are shown next to them, not at the top of the page.
  const [ctaError, setCtaError] = useState<string | null>(null);
  const activeProjectIdRef = useRef<string | null>(project?.id ?? null);
  const justCreatedProjectIdRef = useRef<string | null>(null);
  const busyOpRef = useRef(0);
  const busyOpActiveRef = useRef(false);
  const autoSaveSeqRef = useRef(0);
  const autoSaveChainRef = useRef<Promise<void>>(Promise.resolve());
  const activeAutoSavesByProjectRef = useRef<Map<string, number>>(new Map());
  const lastSavedBrollRef = useRef<number | null>(project?.max_broll_share ?? null);
  const lyricsRef = useRef(lyrics);
  const musicStyleRef = useRef(musicStyle);
  const vibeRef = useRef(vibe);
  const exclusionsRef = useRef(exclusions);
  const modeRef = useRef(mode);
  const videoStyleRef = useRef(videoStyle);
  const lipsyncShareRef = useRef(lipsyncShare);
  const performersAlwaysOnScreenRef = useRef(performersAlwaysOnScreen);
  lyricsRef.current = lyrics;
  musicStyleRef.current = musicStyle;
  vibeRef.current = vibe;
  exclusionsRef.current = exclusions;
  modeRef.current = mode;
  videoStyleRef.current = videoStyle;
  lipsyncShareRef.current = lipsyncShare;
  performersAlwaysOnScreenRef.current = performersAlwaysOnScreen;

  useEffect(
    () => () => {
      busyOpRef.current += 1;
      busyOpActiveRef.current = false;
      autoSaveSeqRef.current += 1;
    },
    []
  );

  useEffect(() => {
    activeProjectIdRef.current = project?.id ?? null;
    autoSaveSeqRef.current += 1;
    lastSavedBrollRef.current = project?.max_broll_share ?? null;
    if (project && justCreatedProjectIdRef.current === project.id) {
      justCreatedProjectIdRef.current = null;
      setLyrics((prev) => mergeIncomingLyrics(prev, project.inputs.lyrics_text));
      if (!userTouchedLipsyncShareRef.current) {
        const syncedShare = normalizeLipsyncShareOption(project.max_lipsync_share);
        lipsyncShareRef.current = syncedShare;
        setLipsyncShare(syncedShare);
      }
      return;
    }
    busyOpRef.current += 1;
    busyOpActiveRef.current = false;
    setBusyLabel(null);
    setPendingCta(null);
    setMode(project?.mode ?? "standard");
    setVideoStyle(project?.video_style ?? "lipsync");
    const hydrated = hydrateStyleFields(project);
    setMusicStyle(hydrated.musicStyle);
    setVibe(hydrated.vibe);
    setExclusions(project?.inputs.exclusions ?? project?.exclusions ?? []);
    setLyrics(project?.inputs.lyrics_text ?? "");
    const nextShare = normalizeLipsyncShareOption(project?.max_lipsync_share);
    lipsyncShareRef.current = nextShare;
    setLipsyncShare(nextShare);
    setPerformersAlwaysOnScreen(project?.max_broll_share === 0);
    const hasVocals = Boolean(project?.inputs.has_vocals);
    const nextVideoStyle = project?.video_style ?? "lipsync";
    userTouchedLipsyncShareRef.current = false;
    userTouchedPhraseDpRef.current = false;
    userTouchedPreferVocalOnsetRef.current = false;
    setPhraseDp(
      project?.stage === "inputs"
        ? hasVocals
        : Boolean(project?.pipeline_settings?.phrase_dp_slicing ?? hasVocals)
    );
    setPreferVocalOnset(
      project?.stage === "inputs"
        ? hasVocals && nextVideoStyle === "lipsync"
        : Boolean(
            project?.pipeline_settings?.prefer_vocal_onset ??
              (hasVocals && nextVideoStyle === "lipsync")
          )
    );
  }, [project?.id]);

  const lastSyncedBrollProjectIdRef = useRef<string | null>(project?.id ?? null);
  useEffect(() => {
    const nextProjectId = project?.id ?? null;
    if (nextProjectId !== lastSyncedBrollProjectIdRef.current) {
      lastSyncedBrollProjectIdRef.current = nextProjectId;
      return;
    }
    if (nextProjectId && (activeAutoSavesByProjectRef.current.get(nextProjectId) ?? 0) > 0) {
      return;
    }
    const serverBroll = project?.max_broll_share ?? null;
    lastSavedBrollRef.current = serverBroll;
    performersAlwaysOnScreenRef.current = serverBroll === 0;
    setPerformersAlwaysOnScreen(serverBroll === 0);
  }, [project?.id, project?.max_broll_share]);

  const lastSyncedLipsyncProjectIdRef = useRef<string | null>(project?.id ?? null);
  useEffect(() => {
    const nextProjectId = project?.id ?? null;
    if (nextProjectId !== lastSyncedLipsyncProjectIdRef.current) {
      lastSyncedLipsyncProjectIdRef.current = nextProjectId;
      return;
    }
    if (nextProjectId && (activeAutoSavesByProjectRef.current.get(nextProjectId) ?? 0) > 0) {
      return;
    }
    if (userTouchedLipsyncShareRef.current) return;
    const syncedShare = normalizeLipsyncShareOption(project?.max_lipsync_share);
    lipsyncShareRef.current = syncedShare;
    setLipsyncShare(syncedShare);
  }, [project?.id, project?.max_lipsync_share]);

  useEffect(() => {
    if (project?.stage !== "inputs") return;
    const hasVocals = Boolean(project.inputs.has_vocals);
    if (!userTouchedPhraseDpRef.current) {
      setPhraseDp(hasVocals);
    }
    if (!userTouchedPreferVocalOnsetRef.current) {
      setPreferVocalOnset(hasVocals && videoStyle === "lipsync");
    }
  }, [project?.id, project?.stage, project?.inputs.has_vocals, videoStyle]);

  const dictation = useSpeechDictation((transcript) => {
    setVibe((prev) => (prev ? `${prev} ${transcript}` : transcript));
  });
  const styleDictation = useSpeechDictation((transcript) => {
    setMusicStyle((prev) => (prev ? `${prev} ${transcript}` : transcript));
  });

  useEffect(() => {
    if (!defaultDemoMode) return;
    let canceled = false;
    api
      .getStudioSettings()
      .then((studio) => {
        const mediaUrl = String(
          studio.provider_configs?.[studio.media_engine_id]?.base_url ?? ""
        ).trim();
        if (!canceled) setGeneratorConnected(Boolean(mediaUrl));
      })
      .catch(() => {
        if (!canceled) setGeneratorConnected(false);
      });
    return () => {
      canceled = true;
    };
  }, [defaultDemoMode, settingsVersion]);

  const beginBusyOp = (
    label: string,
    cta: "review" | "autopilot" | null = null
  ): number | null => {
    if (busyOpActiveRef.current) return null;
    busyOpActiveRef.current = true;
    const token = ++busyOpRef.current;
    setBusyLabel(label);
    if (cta !== null) setPendingCta(cta);
    return token;
  };

  const endBusyOp = (token: number, clearCta = false) => {
    if (busyOpRef.current === token) {
      busyOpActiveRef.current = false;
      setBusyLabel(null);
      if (clearCta) setPendingCta(null);
    }
  };

  const isCurrentOp = (token: number, expectedProjectId: string | null): boolean =>
    busyOpRef.current === token && activeProjectIdRef.current === expectedProjectId;

  const ensureProject = async (
    fallbackTitle: string,
    opToken: number,
    initialMode?: ProjectMode,
    forceDemoMode?: boolean
  ): Promise<ProjectDetail | null> => {
    if (project) return project;
    const initMode = initialMode ?? modeRef.current;
    const initStyle = videoStyleRef.current;
    const initLyrics = lyricsRef.current;
    const initMusicStyle = musicStyleRef.current.trim();
    const initVibe = vibeRef.current.trim();
    const initExclusions = exclusionsRef.current;
    const initAlwaysOnScreen = performersAlwaysOnScreenRef.current;
    let demoMode = forceDemoMode !== undefined ? forceDemoMode : defaultDemoMode;
    if (forceDemoMode === undefined && demoMode) {
      try {
        const studio = await api.getStudioSettings();
        if (!isCurrentOp(opToken, null)) return null;
        const mediaUrl = String(
          studio.provider_configs?.[studio.media_engine_id]?.base_url ?? ""
        ).trim();
        if (mediaUrl) {
          demoMode = false;
        }
      } catch {
        // Fall back to defaultDemoMode if studio settings cannot be read.
      }
      if (!isCurrentOp(opToken, null)) return null;
    }
    let created = await api.createProject({
      title: fallbackTitle,
      music_style: initMusicStyle,
      director_guidance: initVibe,
      exclusions: initExclusions,
      demo_mode: demoMode,
      mode: initMode,
      video_style: initStyle,
    });
    if (!isCurrentOp(opToken, null)) return null;
    const initLipsyncUpdate =
      initMode === "standard" && initStyle === "lipsync"
        ? resolveLipsyncShareUpdate(
            lipsyncShareRef.current,
            created.max_lipsync_share,
            userTouchedLipsyncShareRef.current
          )
        : { shouldSend: false, value: null };
    const shouldWriteBroll = initMode === "standard" && initStyle !== "visual" && initAlwaysOnScreen;
    if (shouldWriteBroll || initLipsyncUpdate.shouldSend) {
      try {
        created = await api.updateTextInputs(created.id, {
          lyrics: initLyrics,
          music_style: initMusicStyle,
          director_guidance: initVibe,
          exclusions: initExclusions,
          ...(shouldWriteBroll ? { max_broll_share: 0 } : {}),
          ...(initLipsyncUpdate.shouldSend ? { max_lipsync_share: initLipsyncUpdate.value } : {}),
        });
        if (initLipsyncUpdate.shouldSend) {
          userTouchedLipsyncShareRef.current = false;
        }
      } catch {
        // Non-blocking: local controls stay intact and explicit submit retries.
      }
      if (!isCurrentOp(opToken, null)) return null;
    }
    lastSavedBrollRef.current = created.max_broll_share ?? null;
    activeProjectIdRef.current = created.id;
    justCreatedProjectIdRef.current = created.id;
    onProjectCreated(created);
    return created;
  };

  const handleSmartFiles = async (fileList: FileList | File[] | null) => {
    if (!fileList || fileList.length === 0) return;
    if (busyOpActiveRef.current) return;
    const files = Array.from(fileList);
    setError(null);
    setStatusMsg(null);

    const tracklists: File[] = [];
    const zips: File[] = [];
    const audios: File[] = [];
    const rejected: File[] = [];

    for (const file of files) {
      const ext = fileExt(file.name);
      if (AUDIO_EXTS.has(ext)) {
        audios.push(file);
      } else if (!isMix && ext === ".zip") {
        zips.push(file);
      } else if (isMix && TRACKLIST_EXTS.has(ext)) {
        tracklists.push(file);
      } else {
        rejected.push(file);
      }
    }

    if (rejected.length > 0) {
      const names = rejected.map((f) => `"${f.name}"`).join(", ");
      setError(
        isMix
          ? `Unsupported file type: ${names}. Upload an audio file (.wav, .mp3, .flac, .m4a, .ogg, .aac, .opus, .aiff) or a structured setlist (.json, .yaml, .yml, .cue, .csv).`
          : `Unsupported file type: ${names}. Upload an audio file (.wav, .mp3, .flac, .m4a, .ogg, .aac, .opus, .aiff) or a stem .zip archive.`
      );
      return;
    }

    const opToken = beginBusyOp("Getting your song ready...");
    if (opToken === null) return;
    let activeTargetId: string | null = project?.id ?? null;
    try {
      await autoSaveChainRef.current;
      if (!isCurrentOp(opToken, activeTargetId)) {
        return;
      }
      autoSaveSeqRef.current += 1;
      const inferredMode: ProjectMode = tracklists.length > 0 ? "mix" : modeRef.current;
      let current = await ensureProject(titleFromFilename(files[0].name), opToken, inferredMode);
      if (!current) {
        return;
      }
      activeTargetId = current.id;

      if (zips.length > 0 || audios.length > 1) {
        current = await api.uploadStemPack(current.id, [...zips, ...audios]);
        if (!isCurrentOp(opToken, current.id)) {
          return;
        }
        setStatusMsg(
          `Ingested ${current.inputs.stems?.length ?? 0} stems and routed lead vocals, drums, and master mix automatically.`
        );
      } else if (audios.length === 1) {
        current = await api.prepareAudio(current.id, audios[0], true);
        if (!isCurrentOp(opToken, current.id)) {
          return;
        }
        setStatusMsg(`"${audios[0].name}" is ready. Next, choose a look (step 2).`);
      }

      if (tracklists.length > 0) {
        current = await api.uploadTracklist(current.id, tracklists[0]);
        if (!isCurrentOp(opToken, current.id)) {
          return;
        }
        modeRef.current = "mix";
        setMode("mix");
        setStatusMsg(
          `Imported WeaveShift / setlist "${tracklists[0].name}" — switched to Long-Form Mix Mode.`
        );
      }

      if (!isCurrentOp(opToken, current.id)) {
        return;
      }

      const nextLyrics = mergeIncomingLyrics(lyricsRef.current, current.inputs.lyrics_text);
      setLyrics(nextLyrics);
      const savedFields = hydrateStyleFields(current);
      const savedExclusions = current.inputs.exclusions ?? current.exclusions ?? [];
      const currentExclusions = exclusionsRef.current;
      const exclusionsChanged =
        currentExclusions.length !== savedExclusions.length ||
        currentExclusions.some((item, idx) => item !== savedExclusions[idx]);
      const brollSync =
        current.mode === "standard"
          ? resolveMaxBrollShareUpdate(current, undefined, current.max_broll_share ?? null, false)
          : undefined;
      const brollChanged = brollSync !== undefined && brollSync !== (current.max_broll_share ?? null);
      const needsTextSync =
        (nextLyrics.trim() && nextLyrics !== (current.inputs.lyrics_text ?? "")) ||
        musicStyleRef.current.trim() !== savedFields.musicStyle ||
        vibeRef.current.trim() !== savedFields.vibe ||
        exclusionsChanged ||
        brollChanged;
      if (needsTextSync) {
        try {
          current = await api.updateTextInputs(current.id, {
            lyrics: nextLyrics,
            music_style: musicStyleRef.current.trim(),
            director_guidance: vibeRef.current.trim(),
            exclusions: currentExclusions,
            ...(brollChanged ? { max_broll_share: brollSync } : {}),
          });
        } catch {
          // Non-blocking: local state retains the draft inputs and explicit submit will persist.
        }
      }
      if (!isCurrentOp(opToken, current.id)) {
        return;
      }
      lastSavedBrollRef.current = current.max_broll_share ?? null;
      onUpdated(current);
    } catch (err) {
      if (isCurrentOp(opToken, activeTargetId)) {
        setError(err instanceof Error ? err.message : "Could not process dropped files");
      }
    } finally {
      endBusyOp(opToken);
    }
  };

  const handleLoadSample = async () => {
    const opToken = beginBusyOp("Loading the sample song...");
    if (opToken === null) return;
    let activeTargetId: string | null = project?.id ?? null;
    setError(null);
    setStatusMsg(null);
    try {
      await autoSaveChainRef.current;
      if (!isCurrentOp(opToken, activeTargetId)) {
        return;
      }
      autoSaveSeqRef.current += 1;
      const current = await ensureProject("Demo Track", opToken, undefined, defaultDemoMode);
      if (!current) {
        return;
      }
      activeTargetId = current.id;
      const updated = await api.loadSampleInputs(current.id);
      if (!isCurrentOp(opToken, current.id)) {
        return;
      }
      lastSavedBrollRef.current = updated.max_broll_share ?? null;
      setLyrics(updated.inputs.lyrics_text);
      setStatusMsg("Sample song loaded. Next, choose a look (step 2).");
      onUpdated(updated);
    } catch (err) {
      if (isCurrentOp(opToken, activeTargetId)) {
        setError(err instanceof Error ? err.message : "Could not load sample track");
      }
    } finally {
      endBusyOp(opToken);
    }
  };

  const handleDraftIdea = async () => {
    if (!ideaPrompt.trim()) return;
    const opToken = beginBusyOp("Drafting lyrics & visual brief from idea...");
    if (opToken === null) return;
    let activeTargetId: string | null = project?.id ?? null;
    setError(null);
    setStatusMsg(null);
    try {
      await autoSaveChainRef.current;
      if (!isCurrentOp(opToken, activeTargetId)) {
        return;
      }
      autoSaveSeqRef.current += 1;
      const current = await ensureProject(ideaPrompt.trim().slice(0, 60), opToken);
      if (!current) {
        return;
      }
      activeTargetId = current.id;
      const updated = await api.draftBrief(current.id, {
        idea: ideaPrompt.trim(),
        vibe: [musicStyleRef.current.trim(), vibeRef.current.trim()].filter(Boolean).join(" — ") || undefined,
        exclusions: exclusionsRef.current,
      });
      if (!isCurrentOp(opToken, current.id)) {
        return;
      }
      lastSavedBrollRef.current = updated.max_broll_share ?? null;
      setLyrics(updated.inputs.lyrics_text);
      const drafted = hydrateStyleFields(updated);
      setMusicStyle(drafted.musicStyle);
      setVibe(drafted.vibe);
      setExclusions(updated.inputs.exclusions ?? updated.exclusions ?? []);
      setStatusMsg("Drafted lyrics and director brief from concept!");
      onUpdated(updated);
    } catch (err) {
      if (isCurrentOp(opToken, activeTargetId)) {
        setError(err instanceof Error ? err.message : "Failed to draft brief");
      }
    } finally {
      endBusyOp(opToken);
    }
  };

  const handleUploadStyleRefs = async (files: FileList | File[] | null) => {
    const selected = files ? Array.from(files) : [];
    if (selected.length === 0) return;
    const opToken = beginBusyOp("Uploading moodboard references...");
    if (opToken === null) return;
    let activeTargetId: string | null = project?.id ?? null;
    setError(null);
    try {
      await autoSaveChainRef.current;
      if (!isCurrentOp(opToken, activeTargetId)) {
        return;
      }
      autoSaveSeqRef.current += 1;
      const current = await ensureProject("Untitled Film", opToken);
      if (!current) {
        return;
      }
      activeTargetId = current.id;
      const updated = await api.uploadStyleReferences(current.id, selected);
      if (!isCurrentOp(opToken, current.id)) {
        return;
      }
      lastSavedBrollRef.current = updated.max_broll_share ?? null;
      onUpdated(updated);
    } catch (err) {
      if (isCurrentOp(opToken, activeTargetId)) {
        setError(err instanceof Error ? err.message : "Could not upload style images");
      }
    } finally {
      endBusyOp(opToken);
    }
  };

  const resolveMaxBrollShareUpdate = (
    target: ProjectDetail,
    alwaysOnScreenOverride?: boolean,
    savedBrollOverride?: number | null,
    clearOnVisual = true,
    modeOverride?: ProjectMode,
    styleOverride?: VideoStyle
  ): number | null | undefined => {
    const savedBroll =
      savedBrollOverride !== undefined
        ? savedBrollOverride
        : activeProjectIdRef.current === target.id
          ? lastSavedBrollRef.current
          : (target.max_broll_share ?? null);
    const effectiveMode = modeOverride ?? modeRef.current;
    const effectiveStyle = styleOverride ?? videoStyleRef.current;
    if (effectiveMode !== "standard") return undefined;
    if (effectiveStyle === "visual") {
      return clearOnVisual && savedBroll === 0 ? null : undefined;
    }
    const effectiveAlways = alwaysOnScreenOverride ?? performersAlwaysOnScreenRef.current;
    if (effectiveAlways) return 0;
    return savedBroll === 0 ? null : undefined;
  };

  const persistTextInputs = async (
    target: ProjectDetail,
    opToken: number,
    exclusionsOverride?: string[],
    vibeOverride?: string,
    alwaysOnScreenOverride?: boolean,
    modeOverride?: ProjectMode,
    styleOverride?: VideoStyle
  ): Promise<ProjectDetail> => {
    const brollUpdate = resolveMaxBrollShareUpdate(
      target,
      alwaysOnScreenOverride,
      undefined,
      true,
      modeOverride,
      styleOverride
    );
    const effectiveMode = modeOverride ?? modeRef.current;
    const effectiveStyle = styleOverride ?? videoStyleRef.current;
    const lipsyncUpdate =
      effectiveMode === "standard" && effectiveStyle === "lipsync"
        ? resolveLipsyncShareUpdate(
            lipsyncShareRef.current,
            target.max_lipsync_share,
            userTouchedLipsyncShareRef.current
          )
        : { shouldSend: false, value: null };
    const updated = await api.updateTextInputs(target.id, {
      lyrics: lyricsRef.current,
      music_style: musicStyleRef.current.trim(),
      director_guidance: (vibeOverride ?? vibeRef.current).trim(),
      exclusions: exclusionsOverride ?? exclusionsRef.current,
      ...(brollUpdate !== undefined ? { max_broll_share: brollUpdate } : {}),
      ...(lipsyncUpdate.shouldSend ? { max_lipsync_share: lipsyncUpdate.value } : {}),
    });
    if (isCurrentOp(opToken, target.id)) {
      lastSavedBrollRef.current = updated.max_broll_share ?? null;
      if (lipsyncUpdate.shouldSend) {
        userTouchedLipsyncShareRef.current = false;
      }
    }
    return updated;
  };

  const handleAutoSaveTextInputs = async (
    exclusionsOverride?: string[],
    vibeOverride?: string,
    alwaysOnScreenOverride?: boolean
  ) => {
    if (!project || busyLabel || busyOpActiveRef.current) return;
    if (exclusionsOverride !== undefined) exclusionsRef.current = exclusionsOverride;
    if (vibeOverride !== undefined) vibeRef.current = vibeOverride;
    if (alwaysOnScreenOverride !== undefined) {
      performersAlwaysOnScreenRef.current = alwaysOnScreenOverride;
    }
    const targetId = project.id;
    const saved = hydrateStyleFields(project);
    const savedLyrics = project.inputs.lyrics_text ?? "";
    const savedExclusions = project.inputs.exclusions ?? project.exclusions ?? [];
    const nextExclusions = exclusionsRef.current;
    const nextVibe = vibeRef.current;
    const nextMusicStyle = musicStyleRef.current.trim();
    const nextLyrics = lyricsRef.current;
    const exclusionsSame =
      nextExclusions.length === savedExclusions.length &&
      nextExclusions.every((item, idx) => item === savedExclusions[idx]);
    const clearOnVisual = project.video_style === "visual";
    const activeForProject = activeAutoSavesByProjectRef.current.get(targetId) ?? 0;
    if (activeForProject === 0) {
      const brollUpdate = resolveMaxBrollShareUpdate(
        project,
        performersAlwaysOnScreenRef.current,
        lastSavedBrollRef.current,
        clearOnVisual
      );
      if (
        nextMusicStyle === saved.musicStyle &&
        nextVibe.trim() === saved.vibe &&
        nextLyrics === savedLyrics &&
        exclusionsSame &&
        (brollUpdate === undefined || brollUpdate === lastSavedBrollRef.current)
      ) {
        return;
      }
    }
    const seq = ++autoSaveSeqRef.current;
    activeAutoSavesByProjectRef.current.set(targetId, activeForProject + 1);
    const prevChain = autoSaveChainRef.current;
    const runSave = async () => {
      let decremented = false;
      const releaseActive = () => {
        if (decremented) return;
        decremented = true;
        const cur = activeAutoSavesByProjectRef.current.get(targetId) ?? 0;
        if (cur <= 1) activeAutoSavesByProjectRef.current.delete(targetId);
        else activeAutoSavesByProjectRef.current.set(targetId, cur - 1);
      };
      try {
        await prevChain;
        if (activeProjectIdRef.current !== targetId || autoSaveSeqRef.current !== seq) {
          return;
        }
        const brollUpdate = resolveMaxBrollShareUpdate(
          project,
          performersAlwaysOnScreenRef.current,
          lastSavedBrollRef.current,
          clearOnVisual
        );
        const updated = await api.updateTextInputs(targetId, {
          lyrics: lyricsRef.current,
          music_style: musicStyleRef.current.trim(),
          director_guidance: vibeRef.current.trim(),
          exclusions: exclusionsRef.current,
          ...(brollUpdate !== undefined ? { max_broll_share: brollUpdate } : {}),
        });
        if (activeProjectIdRef.current === targetId) {
          lastSavedBrollRef.current = updated.max_broll_share ?? null;
          if (autoSaveSeqRef.current === seq) {
            releaseActive();
            onUpdated(updated);
          }
        }
      } catch {
        // Non-blocking background save; explicit submit will retry and surface errors.
      } finally {
        releaseActive();
      }
    };
    autoSaveChainRef.current = runSave();
    await autoSaveChainRef.current;
  };

  const handleReviewStepByStep = async () => {
    if (busyOpActiveRef.current) return;
    if (!project || !project.inputs.has_mix) {
      setCtaError(
        `Add ${mode === "mix" ? "your mix" : "a song"} first (step 1), or click “Try a sample song”.`
      );
      return;
    }
    const opToken = beginBusyOp("Saving your choices...", "review");
    if (opToken === null) return;
    const targetId = project.id;
    setCtaError(null);
    autoSaveSeqRef.current += 1;
    try {
      await autoSaveChainRef.current;
      if (!isCurrentOp(opToken, targetId)) {
        return;
      }
      const activeMode = modeRef.current;
      const activeStyle = videoStyleRef.current;
      if (activeMode !== project.mode) {
        await api.updateMode(targetId, { demo_mode: project.demo_mode, mode: activeMode });
        if (!isCurrentOp(opToken, targetId)) {
          return;
        }
      }
      const brollUpdate = resolveMaxBrollShareUpdate(
        project,
        undefined,
        undefined,
        true,
        activeMode,
        activeStyle
      );
      const lipsyncUpdateBeforePersist =
        activeMode === "standard" && activeStyle === "lipsync"
          ? resolveLipsyncShareUpdate(
              lipsyncShareRef.current,
              project.max_lipsync_share,
              userTouchedLipsyncShareRef.current
            )
          : { shouldSend: false, value: null };
      await persistTextInputs(
        project,
        opToken,
        undefined,
        undefined,
        undefined,
        activeMode,
        activeStyle
      );
      if (!isCurrentOp(opToken, targetId)) {
        return;
      }
      setBusyLabel("Listening to your song and planning the shots...");
      const maxShare = lipsyncUpdateBeforePersist.shouldSend
        ? lipsyncUpdateBeforePersist.value
        : undefined;
      const planned = await api.planProject(targetId, true, maxShare, activeStyle, {
        phrase_dp_slicing: phraseDp,
        prefer_vocal_onset: preferVocalOnset,
        exclusions: exclusionsRef.current,
        ...(brollUpdate !== undefined ? { max_broll_share: brollUpdate } : {}),
      });
      if (!isCurrentOp(opToken, targetId)) {
        return;
      }
      onUpdated(planned, "prompts");
    } catch (err) {
      if (isCurrentOp(opToken, targetId)) {
        setCtaError(err instanceof Error ? err.message : "Planning failed");
      }
    } finally {
      endBusyOp(opToken, true);
    }
  };

  const handleOneClickAutopilot = async () => {
    if (busyOpActiveRef.current) return;
    if (!project || !project.inputs.has_mix) {
      setCtaError(
        `Add ${mode === "mix" ? "your mix" : "a song"} first (step 1), or click “Try a sample song”.`
      );
      return;
    }
    const opToken = beginBusyOp("Starting your video...", "autopilot");
    if (opToken === null) return;
    const targetId = project.id;
    setCtaError(null);
    autoSaveSeqRef.current += 1;
    try {
      await autoSaveChainRef.current;
      if (!isCurrentOp(opToken, targetId)) {
        return;
      }
      const activeMode = modeRef.current;
      const activeStyle = videoStyleRef.current;
      await persistTextInputs(
        project,
        opToken,
        undefined,
        undefined,
        undefined,
        activeMode,
        activeStyle
      );
      if (!isCurrentOp(opToken, targetId)) {
        return;
      }
      const started = await api.startAutopilot(targetId, {
        draft: true,
        video_style: activeStyle,
        mode: activeMode,
      });
      if (!isCurrentOp(opToken, targetId)) {
        return;
      }
      onUpdated(started, "autopilot");
    } catch (err) {
      if (isCurrentOp(opToken, targetId)) {
        setCtaError(err instanceof Error ? err.message : "Could not start making the video");
      }
    } finally {
      endBusyOp(opToken, true);
    }
  };

  const isMix = mode === "mix";
  const stemItems = project?.inputs.stems ?? [];
  const styleRefs = project?.inputs.style_references ?? [];
  const maxStyleRefs = project?.inputs.max_style_ref_images ?? 10;

  const hasSong = Boolean(project?.inputs.has_mix);
  const hasLyrics = Boolean(project?.inputs.lyrics_text?.trim());
  // An existing project says for itself; before one exists, show what a new one would be.
  const previewMode = project ? project.demo_mode : generatorConnected === false;
  const busy = Boolean(busyLabel);
  const canGenerateLineupTurnaround = isTurnaroundGenerationAvailable(project, {
    allowDemoMode: features.allowDemoMode,
    studioMediaConfigured: generatorConnected,
  });

  const stepBadge = (n: number, done: boolean) => (
    <span
      aria-hidden="true"
      className={`w-6 h-6 rounded-full flex items-center justify-center text-[11px] font-bold shrink-0 ${
        done
          ? "bg-[#1FB6A6]/20 border border-[#1FB6A6]/50 text-[#6CE5D7]"
          : "bg-[#F26430]/15 border border-[#F26430]/45 text-[#FF8A60]"
      }`}
    >
      {done ? "✓" : n}
    </span>
  );

  const fileInput = (
    <input
      type="file"
      multiple
      accept={isMix ? MIX_ACCEPT : MUSIC_VIDEO_ACCEPT}
      disabled={busy}
      className="hidden"
      onChange={(e) => {
        void handleSmartFiles(e.target.files);
        e.target.value = "";
      }}
    />
  );

  const styleOptions: Array<{
    id: VideoStyle;
    title: string;
    desc: string;
    dot: string;
    activeCls: string;
  }> = [
    {
      id: "lipsync",
      title: "Singer performance",
      desc: "Your singer sings the song on camera, mixed with mood shots.",
      dot: "bg-[#3B82F6]",
      activeCls: "bg-[#3B82F6]/12 border-[#3B82F6] text-[#F4EFE6]",
    },
    {
      id: "narrative",
      title: "Story",
      desc: "Characters act out a story. Nobody sings on camera.",
      dot: "bg-[#1FB6A6]",
      activeCls: "bg-[#1FB6A6]/12 border-[#1FB6A6] text-[#F4EFE6]",
    },
    {
      id: "visual",
      title: "Mood visuals",
      desc: "Scenery and atmosphere, no people. Great for instrumentals.",
      dot: "bg-[#F26430]",
      activeCls: "bg-[#F26430]/12 border-[#F26430] text-[#F4EFE6]",
    },
  ];

  return (
    <div className="max-w-4xl mx-auto space-y-6 py-2">
      {/* Hero: what this does, in one line, and the three steps it takes */}
      <div className="text-center space-y-3">
        <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[#F4EFE6]">
          {isMix ? "Turn your mix into a video" : "Turn your song into a music video"}
        </h1>
        <p className="text-xs sm:text-sm text-[#A8A095] max-w-xl mx-auto">
          Add {isMix ? "your mix" : "a song"} and choose a look. The AI director plans the shots, films them and edits
          them to your music. You can change anything along the way.
        </p>
        <ol className="flex flex-wrap items-center justify-center gap-2 text-[11px] text-[#A8A095]">
          {[isMix ? "Add your mix" : "Add your song", "Choose a look", "Make the video"].map((label, idx) => (
            <li key={label} className="inline-flex items-center gap-2">
              {idx > 0 && <ArrowRight className="w-3 h-3 text-[#5C564D]" aria-hidden="true" />}
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-[#1D1B18] border border-[#2E2B26]">
                <span className="font-bold text-[#FF8A60]">{idx + 1}</span>
                <span className="text-[#E6DFD3]">{label}</span>
              </span>
            </li>
          ))}
        </ol>
      </div>

      {previewMode && <PreviewModeNotice onOpenSettings={onOpenSettings} />}

      {error && (
        <div role="alert" className="p-3.5 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
          {error}
        </div>
      )}
      {statusMsg && (
        <div className="p-3.5 rounded-xl bg-[#1FB6A6]/12 border border-[#1FB6A6]/35 text-[#8EECE1] text-xs flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0 text-[#2DD4BF]" />
          <span>{statusMsg}</span>
        </div>
      )}

      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 sm:p-6 space-y-6 shadow-2xl shadow-black/40">
        {/* Step 1: add your song */}
        <section aria-labelledby="start-step-1" className="space-y-3">
          <h2 id="start-step-1" className="flex items-center gap-2.5 text-sm font-bold text-[#F4EFE6]">
            {stepBadge(1, hasSong)}
            {isMix ? "Add your mix" : "Add your song"}
          </h2>
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragActive(true);
            }}
            onDragLeave={() => setDragActive(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragActive(false);
              if (busy || busyOpActiveRef.current) return;
              void handleSmartFiles(e.dataTransfer.files);
            }}
            className={`rounded-2xl border-2 border-dashed p-6 text-center space-y-4 transition ${
              dragActive
                ? isMix
                  ? "border-[#1FB6A6] bg-[#1FB6A6]/10"
                  : "border-[#3B82F6] bg-[#3B82F6]/10"
                : hasSong
                  ? "border-[#1FB6A6]/40 bg-[#12110F]"
                  : "border-[#38342E] bg-[#12110F] hover:border-[#524C42]"
            }`}
          >
            <div className="flex flex-col items-center gap-2">
              <div
                className={`w-12 h-12 rounded-2xl border flex items-center justify-center ${
                  hasSong
                    ? "bg-[#1FB6A6]/15 border-[#1FB6A6]/40 text-[#2DD4BF]"
                    : isMix
                      ? "bg-[#1FB6A6]/15 border-[#1FB6A6]/40 text-[#2DD4BF]"
                      : "bg-[#3B82F6]/15 border-[#3B82F6]/40 text-[#60A5FA]"
                }`}
              >
                {busy ? (
                  <Loader2 className="w-6 h-6 animate-spin" />
                ) : hasSong ? (
                  <CheckCircle2 className="w-6 h-6" />
                ) : isMix ? (
                  <Disc className="w-6 h-6" />
                ) : (
                  <Music className="w-6 h-6" />
                )}
              </div>
              <div className="text-sm font-semibold text-[#F4EFE6]">
                {busyLabel
                  ? busyLabel
                  : hasSong && project
                    ? `“${project.title}” is ready`
                    : isMix
                      ? "Drag your mix here"
                      : "Drag your song here"}
              </div>
              {!hasSong && !busy && (
                <p className="text-[11px] text-[#A8A095]">
                  {isMix
                    ? "An audio file of the mix, plus its track list if you have one."
                    : "MP3, WAV, FLAC, M4A and other audio files."}
                </p>
              )}
            </div>

            {hasSong && project && (
              <div className="max-w-md mx-auto space-y-2">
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
                <div className="flex flex-wrap items-center justify-center gap-2">
                  {project.inputs.has_vocals && (
                    <span className="px-2.5 py-1 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[11px] text-[#6CE5D7]">
                      ✓ Vocals found
                    </span>
                  )}
                  {hasLyrics && (
                    <span className="px-2.5 py-1 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[11px] text-[#6CE5D7]">
                      ✓ Lyrics found
                    </span>
                  )}
                  {stemItems.length > 0 && (
                    <span className="px-2.5 py-1 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[11px] text-[#6CE5D7]">
                      ✓ {stemItems.length} separate tracks
                    </span>
                  )}
                  {project.inputs.has_tracklist && (
                    <span className="px-2.5 py-1 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[11px] text-[#6CE5D7]">
                      ✓ Track list
                    </span>
                  )}
                </div>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-center gap-2.5">
              <label
                className={`px-4 py-2 rounded-xl text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer transition shadow-sm ${
                  hasSong
                    ? "bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] font-semibold"
                    : "bg-[#F26430] hover:bg-[#FF7847] text-[#141311]"
                } ${busy ? "opacity-50 pointer-events-none" : ""}`}
              >
                <Upload className="w-3.5 h-3.5" />
                {hasSong
                  ? isMix
                    ? "Use a different mix"
                    : "Use a different song"
                  : isMix
                    ? "Choose your mix"
                    : "Choose a song"}
                {fileInput}
              </label>
              {!hasSong && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleLoadSample}
                  className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer transition disabled:opacity-50"
                >
                  <Sparkles className="w-3.5 h-3.5 text-[#60A5FA]" />
                  Try a sample song
                </button>
              )}
            </div>
            {!hasSong && !isMix && (
              <p className="text-[10px] text-[#7D766D]">
                Have the vocals and instruments as separate files? Drop them all at once, or as one
                .zip.
              </p>
            )}
          </div>
        </section>

        {/* Step 2: choose a look */}
        <section
          aria-labelledby="start-step-2"
          className={`space-y-3 transition ${hasSong ? "" : "opacity-60"}`}
        >
          <h2 id="start-step-2" className="flex items-center gap-2.5 text-sm font-bold text-[#F4EFE6]">
            {stepBadge(2, false)}
            Choose a look
          </h2>
          {!isMix && (
            <div role="radiogroup" aria-label="Video type" className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              {styleOptions.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  role="radio"
                  disabled={busy}
                  aria-checked={videoStyle === opt.id}
                  onClick={() => setVideoStyle(opt.id)}
                  className={`p-3.5 rounded-xl border text-left transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed space-y-1.5 ${
                    videoStyle === opt.id
                      ? opt.activeCls
                      : "bg-[#12110F] border-[#2E2B26] text-[#D8D1C6] hover:border-[#47423A]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2 text-xs font-bold">
                    <span className="flex items-center gap-2">
                      <span className={`w-2 h-2 rounded-full shrink-0 ${opt.dot}`} />
                      {opt.title}
                    </span>
                    {videoStyle === opt.id && <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />}
                  </div>
                  <p className="text-[11px] text-[#A8A095] leading-relaxed">{opt.desc}</p>
                </button>
              ))}
            </div>
          )}

          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <label htmlFor="drop-creative-vibe" className="text-xs font-semibold text-[#E6DFD3]">
                Describe the look you want <span className="font-normal text-[#7D766D]">(optional)</span>
              </label>
              <button
                type="button"
                onClick={dictation.toggle}
                className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold flex items-center gap-1.5 transition cursor-pointer ${
                  dictation.isListening
                    ? "bg-[#E5534B] text-white animate-pulse"
                    : "bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3]"
                }`}
              >
                {dictation.isListening ? (
                  <>
                    <MicOff className="w-3 h-3" /> Stop
                  </>
                ) : (
                  <>
                    <Mic className="w-3 h-3 text-[#F26430]" /> Speak instead
                  </>
                )}
              </button>
            </div>
            <textarea
              id="drop-creative-vibe"
              rows={2}
              maxLength={MAX_VIBE_CHARS}
              value={vibe}
              onChange={(e) => setVibe(e.target.value)}
              onBlur={() => void handleAutoSaveTextInputs()}
              placeholder="e.g. A rainy neon city at night, filmed like an old home movie"
              className="w-full px-3.5 py-2.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6] placeholder-[#7D766D] leading-relaxed resize-y focus:outline-none focus:border-[#F26430]"
            />
                <p className="text-[10px] text-[#7D766D]">
              Leave it blank and the AI picks a look that fits how your {isMix ? "mix" : "song"} sounds.
            </p>
            {dictation.error && <p className="text-[11px] text-[#F0A500]">{dictation.error}</p>}
          </div>

          {!isMix && videoStyle !== "visual" && (
            <BandLineupBuilder
              guidance={vibe}
              onChangeGuidance={(next) => {
                setVibe(next);
              }}
              onBlurLineup={(next) => {
                void handleAutoSaveTextInputs(undefined, next);
              }}
              disabled={busy}
              projectId={project?.id}
              canEdit={Boolean(project && !busy)}
              canGenerate={canGenerateLineupTurnaround}
              preplanTurnarounds={project?.preplan_turnarounds}
              onProjectUpdated={(updated) => onUpdated(updated)}
            />
          )}

          {/* Everything else stays out of the way until asked for */}
          <div className="rounded-xl border border-[#2E2B26] bg-[#12110F]">
            <button
              type="button"
              aria-expanded={showMore}
              onClick={() => setShowMore((prev) => !prev)}
              className="w-full px-3.5 py-2.5 flex items-center justify-between gap-2 text-xs font-semibold text-[#E6DFD3] hover:text-[#F4EFE6] cursor-pointer"
            >
              <span>
                More options{" "}
                <span className="font-normal text-[#7D766D]">
                  — lyrics, music description, things to avoid, reference images
                </span>
              </span>
              <ChevronDown className={`w-4 h-4 shrink-0 transition ${showMore ? "rotate-180" : ""}`} />
            </button>

            {showMore && (
              <div className="px-3.5 pb-4 pt-1 space-y-4 border-t border-[#2E2B26]">
                {/* Kind of project */}
                <div className="space-y-1.5 pt-3">
                  <span className="text-xs font-semibold text-[#E6DFD3]">What are you making?</span>
                  <div className="inline-flex items-center gap-1 rounded-full bg-[#1D1B18] border border-[#2E2B26] p-0.5 ml-2">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => setMode("standard")}
                      className={`px-3 py-0.5 rounded-full text-[11px] font-bold transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed ${
                        !isMix ? "bg-[#F26430] text-[#12110F] shadow-sm" : "text-[#A8A095] hover:text-[#F4EFE6]"
                      }`}
                    >
                      Music video for one song
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => setMode("mix")}
                      className={`px-3 py-0.5 rounded-full text-[11px] font-bold transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed ${
                        isMix ? "bg-[#1FB6A6] text-[#12110F] shadow-sm" : "text-[#A8A095] hover:text-[#F4EFE6]"
                      }`}
                    >
                      Video for a long mix
                    </button>
                  </div>
                  <p className="text-[10px] text-[#7D766D]">
                    A long mix is a DJ set or several songs played back to back. Each part gets its
                    own look.
                  </p>
                </div>

                {/* Music description */}
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <label htmlFor="drop-music-style" className="text-xs font-semibold text-[#E6DFD3]">
                      Describe the music <span className="font-normal text-[#7D766D]">(optional)</span>
                    </label>
                    <button
                      type="button"
                      onClick={styleDictation.toggle}
                      className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold flex items-center gap-1.5 transition cursor-pointer ${
                        styleDictation.isListening
                          ? "bg-[#E5534B] text-white animate-pulse"
                          : "bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3]"
                      }`}
                    >
                      {styleDictation.isListening ? (
                        <>
                          <MicOff className="w-3 h-3" /> Stop
                        </>
                      ) : (
                        <>
                          <Mic className="w-3 h-3 text-[#F26430]" /> Speak instead
                        </>
                      )}
                    </button>
                  </div>
                  <textarea
                    id="drop-music-style"
                    rows={2}
                    maxLength={MAX_MUSIC_STYLE_CHARS}
                    value={musicStyle}
                    onChange={(e) => setMusicStyle(e.target.value)}
                    onBlur={() => void handleAutoSaveTextInputs()}
                    placeholder="e.g. Dreamy synth-pop, slow and breathy female vocals, big chorus"
                    className="w-full px-3.5 py-2.5 rounded-xl bg-[#1D1B18] border border-[#2E2B26] text-xs text-[#F4EFE6] placeholder-[#7D766D] leading-relaxed resize-y focus:outline-none focus:border-[#F26430]"
                  />
                  <p className="text-[10px] text-[#7D766D]">
                    Genre, tempo, instruments, voice, mood. The AI works this out from the audio if
                    you leave it blank.
                    {musicStyle.length > MAX_MUSIC_STYLE_CHARS * 0.9
                      ? ` ${musicStyle.length}/${MAX_MUSIC_STYLE_CHARS} characters.`
                      : ""}
                  </p>
                  {styleDictation.error && (
                    <p className="text-[11px] text-[#F0A500]">{styleDictation.error}</p>
                  )}
                </div>

                <ExclusionsInput
                  variant="cinema"
                  value={exclusions}
                  onChange={(next) => {
                    setExclusions(next);
                    void handleAutoSaveTextInputs(next);
                  }}
                />

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div className="space-y-2">
                    <label htmlFor="drop-lyrics" className="text-xs font-semibold text-[#E6DFD3]">
                      Lyrics <span className="font-normal text-[#7D766D]">(found automatically; fix them here if needed)</span>
                    </label>
                    <textarea
                      id="drop-lyrics"
                      rows={6}
                      value={lyrics}
                      onChange={(e) => setLyrics(e.target.value)}
                      onBlur={() => void handleAutoSaveTextInputs()}
                      placeholder={LYRICS_PLACEHOLDER}
                      className="w-full p-2.5 rounded-xl bg-[#1D1B18] border border-[#2E2B26] text-xs font-mono text-[#F4EFE6] placeholder-[#6E685F] focus:outline-none focus:border-[#3B82F6]"
                    />
                    <div className="flex gap-2">
                      <input
                        type="text"
                        aria-label="Song idea"
                        value={ideaPrompt}
                        onChange={(e) => setIdeaPrompt(e.target.value)}
                        placeholder="No lyrics yet? Describe your idea in one line..."
                        className="flex-1 px-2.5 py-1.5 rounded-lg bg-[#1D1B18] border border-[#2E2B26] text-xs text-[#F4EFE6] placeholder-[#6E685F]"
                      />
                      <button
                        type="button"
                        disabled={busy || !ideaPrompt.trim()}
                        onClick={handleDraftIdea}
                        className="px-3 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#60A5FA] text-xs font-semibold inline-flex items-center gap-1 cursor-pointer disabled:opacity-40"
                      >
                        <Wand2 className="w-3.5 h-3.5" /> Write it for me
                      </button>
                    </div>
                  </div>

                  <div className="space-y-3 text-xs">
                    {!isMix && videoStyle === "lipsync" && (
                      <label className="block space-y-1">
                        <span className="text-[#E6DFD3] font-semibold">How much singing on camera</span>
                        <select
                          value={lipsyncShare}
                          onChange={(e) => {
                            userTouchedLipsyncShareRef.current = true;
                            lipsyncShareRef.current = e.target.value;
                            setLipsyncShare(e.target.value);
                          }}
                          className="w-full px-2.5 py-2 rounded-lg bg-[#1D1B18] border border-[#2E2B26] text-[#F4EFE6]"
                        >
                          <option value="0.35">Hybrid: about a third of shots (35% — recommended)</option>
                          <option value="0.45">Balanced (45%)</option>
                          <option value="0.7">Mostly the singer (70%)</option>
                          <option value="0.2">Mostly other shots (20%)</option>
                          <option value="unlimited">Every sung line</option>
                          {!SINGING_SHARE_PRESET_VALUES.has(lipsyncShare) &&
                            Number.isFinite(Number(lipsyncShare)) && (
                              <option value={lipsyncShare}>
                                Custom ({formatLipsyncSharePercent(lipsyncShare)}%)
                              </option>
                            )}
                        </select>
                      </label>
                    )}

                    {!isMix && (
                      <div className="space-y-1.5">
                        <label className="flex items-center gap-2 text-[#D8D1C6] cursor-pointer">
                          <input
                            type="checkbox"
                            checked={phraseDp}
                            onChange={(e) => {
                              userTouchedPhraseDpRef.current = true;
                              setPhraseDp(e.target.checked);
                            }}
                            className="rounded border-[#3A3630] bg-[#1D1B18] accent-[#F26430]"
                          />
                          <span>Cut between sung phrases</span>
                          <HelpTooltip {...PHRASE_SLICING_HELP} />
                        </label>
                        {videoStyle !== "visual" && (
                          <label
                            className="flex items-center gap-2 text-[#D8D1C6] cursor-pointer"
                            title="Sets planning.max_broll_share to 0 so non-singing beats stay performance shots with performers on screen instead of empty-room cutaways."
                          >
                            <input
                              type="checkbox"
                              data-testid="dropstart-performers-always-on-screen"
                              checked={performersAlwaysOnScreen}
                              disabled={busy}
                              onChange={(e) => {
                                const nextChecked = e.target.checked;
                                performersAlwaysOnScreenRef.current = nextChecked;
                                setPerformersAlwaysOnScreen(nextChecked);
                                void handleAutoSaveTextInputs(undefined, undefined, nextChecked);
                              }}
                              className="rounded border-[#3A3630] bg-[#1D1B18] accent-[#F26430] disabled:opacity-50"
                            />
                            <span>Performers always on screen (no empty cutaways)</span>
                          </label>
                        )}
                        {videoStyle === "lipsync" && (
                          <label className="flex items-center gap-2 text-[#D8D1C6] cursor-pointer">
                            <input
                              type="checkbox"
                              checked={preferVocalOnset}
                              onChange={(e) => {
                                userTouchedPreferVocalOnsetRef.current = true;
                                setPreferVocalOnset(e.target.checked);
                              }}
                              className="rounded border-[#3A3630] bg-[#1D1B18] accent-[#F26430]"
                            />
                            <span>Start singing shots as the voice comes in</span>
                            <HelpTooltip {...VOCAL_ONSET_HELP} />
                          </label>
                        )}
                      </div>
                    )}

                    <div className="space-y-2 pt-1 border-t border-[#2E2B26]">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-[#E6DFD3] flex items-center gap-1.5">
                          <ImagePlus className="w-3.5 h-3.5 text-[#2DD4BF]" />
                          Reference images ({styleRefs.length}/{maxStyleRefs})
                        </span>
                        <label
                          className={
                            busy
                              ? "text-[#7D766D] cursor-not-allowed font-semibold opacity-50"
                              : "text-[#F26430] hover:text-[#FF7847] cursor-pointer font-semibold"
                          }
                        >
                          + Add
                          <input
                            type="file"
                            accept="image/png,image/jpeg,image/webp"
                            multiple
                            disabled={busy}
                            className="hidden"
                            onChange={(e) => {
                              const selected = Array.from(e.target.files ?? []);
                              e.target.value = "";
                              void handleUploadStyleRefs(selected);
                            }}
                          />
                        </label>
                      </div>
                      <p className="text-[10px] text-[#7D766D]">
                        Pictures whose colors and style you'd like the video to follow.
                      </p>
                      {styleRefs.length > 0 && project && (
                        <MoodboardList project={project} compact onUpdated={onUpdated} onError={setError} />
                      )}
                    </div>
                  </div>
                </div>

                {hasSong && project && (
                  <AudioPolishPanel project={project} compact onUpdated={onUpdated} onError={setError} />
                )}
              </div>
            )}
          </div>
        </section>

        {/* Step 3: make the video */}
        <section aria-labelledby="start-step-3" className="space-y-3 pt-1 border-t border-[#2E2B26]">
          <h2 id="start-step-3" className="flex items-center gap-2.5 text-sm font-bold text-[#F4EFE6] pt-4">
            {stepBadge(3, false)}
            Make the video
          </h2>

          <PlanningProgress
            projectId={project?.id}
            active={busy}
            fallbackLabel={busyLabel ?? ""}
            showStages={pendingCta === "review"}
            hint={
              pendingCta === "review"
                ? "Usually 1–2 minutes for a full song."
                : undefined
            }
          />

          {ctaError && (
            <div role="alert" className="p-3 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
              {ctaError}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <button
              type="button"
              disabled={busy}
              aria-busy={pendingCta === "autopilot"}
              onClick={handleOneClickAutopilot}
              className={`p-4 rounded-xl text-left transition cursor-pointer disabled:opacity-50 space-y-1 ${
                hasSong
                  ? "bg-[#F26430] hover:bg-[#FF7847] text-[#141311] shadow-lg shadow-[#F26430]/25"
                  : "bg-[#F26430]/60 text-[#141311]"
              }`}
            >
              <span className="flex items-center gap-2 text-sm font-bold">
                {pendingCta === "autopilot" ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Zap className="w-4 h-4 fill-current" />
                )}
                {pendingCta === "autopilot" ? "Starting..." : "Make my video"}
                <span className="ml-auto text-[10px] font-semibold uppercase tracking-wider opacity-80">
                  Recommended
                </span>
              </span>
              <span className="block text-[11px] leading-relaxed opacity-90">
                The AI makes a quick preview of the whole video for you. Change any shot
                afterwards.
              </span>
            </button>
            <button
              type="button"
              disabled={busy}
              aria-busy={pendingCta === "review"}
              onClick={handleReviewStepByStep}
              className="p-4 rounded-xl text-left bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] transition cursor-pointer disabled:opacity-50 space-y-1"
            >
              <span className="flex items-center gap-2 text-sm font-semibold">
                {pendingCta === "review" ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <ListChecks className="w-4 h-4 text-[#60A5FA]" />
                )}
                {pendingCta === "review" ? "Planning your shots..." : "Go step by step"}
              </span>
              <span className="block text-[11px] leading-relaxed text-[#A8A095]">
                Check the shot plan, the storyboard pictures and each clip yourself before it's
                put together.
              </span>
            </button>
          </div>
          {!hasSong && (
            <p className="text-[11px] text-[#7D766D] text-center">
              Add {isMix ? "your mix" : "a song"} in step 1 to start.
            </p>
          )}
        </section>
      </div>

      {/* Earlier projects */}
      {projects.length > 0 && (
        <div className="space-y-2.5">
          <div className="flex items-center justify-between px-1">
            <h2 className="text-[11px] font-semibold uppercase tracking-wider text-[#A8A095]">
              Your projects ({projects.length})
            </h2>
            <div className="flex items-center gap-3">
              {projects.length > 6 && (
                <button
                  type="button"
                  onClick={() => setShowAllProjects((prev) => !prev)}
                  className="text-[11px] font-semibold text-[#60A5FA] hover:text-[#93C5FD] cursor-pointer transition"
                >
                  {showAllProjects ? "Show less" : `Show all (${projects.length})`}
                </button>
              )}
              <span className="text-[11px] text-[#7D766D]">Click one to pick up where you left off</span>
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
            {(showAllProjects ? projects : projects.slice(0, 6)).map((p) => {
              const isCurrent = p.id === project?.id;
              const isMixProj = p.mode === "mix";
              return (
                <div
                  key={p.id}
                  className={`group p-3 rounded-xl border border-l-[3px] flex items-center justify-between gap-2 transition ${
                    isMixProj ? "border-l-[#1FB6A6]" : "border-l-[#3B82F6]"
                  } ${
                    isCurrent
                      ? "bg-[#26231F] border-[#F26430]/70"
                      : "bg-[#1D1B18] border-[#2E2B26] hover:border-[#47423A]"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => onSelectProject(p.id)}
                    className="min-w-0 flex-1 text-left cursor-pointer"
                  >
                    <div className="text-xs font-semibold text-[#F4EFE6] truncate">{p.title}</div>
                    <div className="text-[11px] text-[#A8A095] truncate mt-0.5 flex items-center gap-1.5">
                      <span className={isMixProj ? "text-[#2DD4BF] font-medium" : "text-[#60A5FA] font-medium"}>
                        {isMixProj ? "Long mix" : "Music video"}
                      </span>
                      <span className="text-[#5C564D]">·</span>
                      <span>{stageLabel(p.stage)}</span>
                      {p.shot_count > 0 && (
                        <>
                          <span className="text-[#5C564D]">·</span>
                          <span>{p.shot_count} shots</span>
                        </>
                      )}
                    </div>
                  </button>
                  <button
                    type="button"
                    aria-label={`Delete ${p.title}`}
                    title="Delete project"
                    onClick={() => {
                      if (window.confirm(`Delete project "${p.title}"? This can't be undone.`)) {
                        void onDeleteProject(p.id);
                      }
                    }}
                    className="p-1.5 rounded-lg text-[#7D766D] hover:text-[#E5534B] hover:bg-[#E5534B]/12 opacity-70 group-hover:opacity-100 transition cursor-pointer shrink-0"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};
