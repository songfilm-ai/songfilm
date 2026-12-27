// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useState } from "react";
import {
  Scissors,
  Sparkles,
  Download,
  Trash2,
  Loader2,
  AlertTriangle,
  Eye,
  Film,
  Smartphone,
  Monitor,
  CheckCircle2,
  Calendar,
  Repeat,
  Copy,
  Check,
  Layers,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import { resolveClipLyrics } from "../lib/shotLyrics";
import type {
  ProjectDetail,
  ShortsAspectRatio,
  ShortsCategory,
  ShortsPlan,
  ShortsReframeMode,
  ShortsState,
} from "../types";

interface ShortsGeneratorPanelProps {
  project: ProjectDetail;
}

function formatTs(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

const CATEGORY_BADGE_STYLES: Record<ShortsCategory, string> = {
  drop: "bg-[#F26430]/15 border-[#F26430]/40 text-[#FFB394]",
  peak_drop: "bg-[#F26430]/15 border-[#F26430]/40 text-[#FFB394]",
  vocal_hook: "bg-[#2DD4BF]/15 border-[#2DD4BF]/40 text-[#8EECE1]",
  seamless_loop: "bg-[#2DD4BF]/15 border-[#2DD4BF]/40 text-[#8EECE1]",
  visual_breakdown: "bg-[#F0A500]/15 border-[#F0A500]/40 text-[#F8C85C]",
  bridge: "bg-[#3B82F6]/15 border-[#60A5FA]/40 text-[#93C5FD]",
  switch_up: "bg-[#F0A500]/15 border-[#F0A500]/40 text-[#F8C85C]",
  emotional_lyric: "bg-[#E5534B]/15 border-[#E5534B]/40 text-[#F6A6A1]",
  seamless_transition: "bg-[#2DD4BF]/15 border-[#2DD4BF]/40 text-[#8EECE1]",
  beat_matched_handoff: "bg-[#2DD4BF]/15 border-[#2DD4BF]/40 text-[#8EECE1]",
  tracklist_reveal: "bg-[#3B82F6]/15 border-[#60A5FA]/40 text-[#93C5FD]",
  vibe_anchor: "bg-[#3B82F6]/15 border-[#60A5FA]/40 text-[#93C5FD]",
  hidden_gem: "bg-[#F26430]/15 border-[#F26430]/40 text-[#FFB394]",
  mini_medley: "bg-[#F0A500]/15 border-[#F0A500]/40 text-[#F8C85C]",
  mood_shift: "bg-[#F0A500]/15 border-[#F0A500]/40 text-[#F8C85C]",
  opening_anchor: "bg-[#3B82F6]/15 border-[#60A5FA]/40 text-[#93C5FD]",
  closing_anchor: "bg-[#3B82F6]/15 border-[#60A5FA]/40 text-[#93C5FD]",
  highlight: "bg-[#26231F] border-[#3A3630] text-[#E6DFD3]",
};

export const ShortsGeneratorPanel: React.FC<ShortsGeneratorPanelProps> = ({ project }) => {
  const [state, setState] = useState<ShortsState | null>(null);
  const [plan, setPlan] = useState<ShortsPlan | null>(null);
  const [loading, setLoading] = useState(false);
  const [planning, setPlanning] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);
  const [copiedHookId, setCopiedHookId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [aspectRatio, setAspectRatio] = useState<ShortsAspectRatio>("9:16");
  const [reframeMode, setReframeMode] = useState<ShortsReframeMode>("crop");
  const [clipCount, setClipCount] = useState<number | "auto">("auto");

  const sourceFingerprint = `${project.id}:${project.assembled_video_path ?? ""}:${project.assembled_video_version ?? ""}:${project.final_render?.status ?? ""}:${project.final_render?.output_path ?? ""}`;

  useEffect(() => {
    let canceled = false;
    setLoading(true);
    setError(null);
    setPlan(null);
    api
      .getShorts(project.id)
      .then((res) => {
        if (canceled) return;
        setState(res);
        if (res.reframe_mode) {
          setReframeMode(res.reframe_mode);
        } else if (res.profile?.default_reframe) {
          setReframeMode(res.profile.default_reframe);
        }
        if (res.aspect_ratio) {
          setAspectRatio(res.aspect_ratio);
        }
      })
      .catch((err) => {
        if (canceled) return;
        setError(err instanceof Error ? err.message : "Failed to load shorts status");
      })
      .finally(() => {
        if (!canceled) setLoading(false);
      });
    return () => {
      canceled = true;
    };
  }, [sourceFingerprint, project.id]);

  const handlePlan = async () => {
    setError(null);
    setPlanning(true);
    try {
      const res = await api.planShorts(project.id, {
        clip_count: clipCount === "auto" ? undefined : clipCount,
      });
      setPlan(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to plan shorts");
    } finally {
      setPlanning(false);
    }
  };

  const handleGenerate = async () => {
    setError(null);
    setGenerating(true);
    try {
      const res = await api.generateShorts(project.id, {
        clip_count: clipCount === "auto" ? undefined : clipCount,
        aspect_ratio: aspectRatio,
        reframe_mode: reframeMode,
        clips: plan
          ? plan.clips.map((c) => ({
              start: c.start,
              end: c.end,
              title: c.title,
              category: c.category,
              reason: c.reason,
              section: c.section,
              chapter_ids: c.chapter_ids,
              lyric_excerpt: c.lyric_excerpt,
              hook_text: c.hook_text,
              bar_count: c.bar_count,
              is_loop: c.is_loop,
              rollout_day: c.rollout_day,
              segments: c.segments,
            }))
          : undefined,
      });
      setState(res);
      setPlan(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate shorts");
    } finally {
      setGenerating(false);
    }
  };

  const handleDeleteClip = async (shortId: string) => {
    setError(null);
    setDeletingId(shortId);
    try {
      const res = await api.deleteShort(project.id, shortId);
      setState(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete short");
    } finally {
      setDeletingId(null);
    }
  };

  const handleClearAll = async () => {
    setError(null);
    setClearing(true);
    try {
      const res = await api.clearShorts(project.id);
      setState(res);
      setPlan(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to clear shorts");
    } finally {
      setClearing(false);
    }
  };

  const handleCopyHook = async (clipId: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedHookId(clipId);
      window.setTimeout(() => {
        setCopiedHookId((prev) => (prev === clipId ? null : prev));
      }, 1500);
    } catch {
      // Clipboard API may be unavailable in non-secure contexts
    }
  };

  const profile = state?.profile ?? null;
  const available = Boolean(state?.available);
  const renderedClips = state?.clips ?? [];
  const countChoices = profile
    ? Array.from(
        { length: profile.scale_max_clips - profile.min_clips + 1 },
        (_, i) => profile.min_clips + i
      )
    : [3, 4, 5, 6, 8, 10, 12];

  return (
    <div className="bg-[#1D1B18] border border-[#2E2B26] border-l-[3px] border-l-[#1FB6A6] rounded-2xl p-6 space-y-5">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-start justify-between gap-4">
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-[#2DD4BF]">
              Bonus · Short clips for social media
            </span>
            {profile && (
              <span className="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/40 text-[#6CE5D7]">
                {profile.label} · {profile.min_clips}–{profile.max_clips} core clips ·{" "}
                {Math.round(profile.min_seconds)}–{Math.round(profile.max_seconds)}s
              </span>
            )}
            {state?.source_kind && (
              <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-[#26231F] border border-[#3A3630] text-[#D8D1C6]">
                Source: {state.source_kind === "final_master" ? "Final Master" : "Draft Preview"}
              </span>
            )}
          </div>
          <h3 className="text-lg font-bold text-[#F4EFE6] flex items-center gap-2">
            <Scissors className="w-5 h-5 text-[#2DD4BF]" />
            Make short clips for TikTok, Reels and Shorts
          </h3>
          <p className="text-xs text-[#A8A095] max-w-2xl">
            {profile
              ? profile.strategy_summary
              : "The AI picks the catchiest moments of your video and cuts them into ready-to-post clips, upright (9:16) or wide (16:9)."}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <button
            type="button"
            disabled={!available || planning || generating || loading}
            onClick={() => void handlePlan()}
            className="px-3.5 py-2.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
          >
            {planning ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Eye className="w-4 h-4 text-[#2DD4BF]" />
            )}
            {planning ? "Picking moments…" : "See which moments"}
          </button>

          <button
            type="button"
            disabled={!available || generating || planning || loading}
            onClick={() => void handleGenerate()}
            className="px-5 py-2.5 rounded-xl bg-[#1FB6A6] hover:bg-[#25CCBA] text-[#141311] text-xs font-bold shadow-lg shadow-[#1FB6A6]/20 flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
          >
            {generating ? (
              <>
                <Loader2 className="w-4 h-4 animate-spin" />
                Rendering Shorts…
              </>
            ) : (
              <>
                <Sparkles className="w-4 h-4" />
                {renderedClips.length > 0 ? "Make short clips again" : "Make short clips"}
              </>
            )}
          </button>
        </div>
      </div>

      {/* Controls */}
      {available ? (
        <div className="flex flex-wrap items-center gap-4 p-3.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-xs">
          {/* Clip count */}
          <div className="flex items-center gap-2">
            <span className="text-[#A8A095] font-semibold">Clips:</span>
            <select
              aria-label="Number of short clips"
              value={clipCount}
              disabled={generating || planning}
              onChange={(e) => {
                const v = e.target.value;
                setClipCount(v === "auto" ? "auto" : Number(v));
                setPlan(null);
              }}
              className="px-2.5 py-1.5 rounded-lg bg-[#1D1B18] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold focus:outline-none focus:border-[#1FB6A6]"
            >
              <option value="auto">
                Auto ({profile ? `${profile.default_clips} core clips` : "recommended"})
              </option>
              {countChoices.map((n) => (
                <option key={n} value={n}>
                  {n} clips{profile && n > profile.max_clips ? " (scale-up)" : ""}
                </option>
              ))}
            </select>
          </div>

          {/* Aspect ratio */}
          <div className="flex items-center gap-2">
            <span className="text-[#A8A095] font-semibold">Format:</span>
            <div className="inline-flex rounded-lg bg-[#1D1B18] border border-[#2E2B26] p-0.5">
              <button
                type="button"
                disabled={generating}
                onClick={() => setAspectRatio("9:16")}
                className={`px-2.5 py-1 rounded-md text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer ${
                  aspectRatio === "9:16"
                    ? "bg-[#1FB6A6] text-[#141311]"
                    : "text-[#A8A095] hover:text-[#F4EFE6]"
                }`}
              >
                <Smartphone className="w-3.5 h-3.5" /> 9:16 Vertical
              </button>
              <button
                type="button"
                disabled={generating}
                onClick={() => setAspectRatio("16:9")}
                className={`px-2.5 py-1 rounded-md text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer ${
                  aspectRatio === "16:9"
                    ? "bg-[#1FB6A6] text-[#141311]"
                    : "text-[#A8A095] hover:text-[#F4EFE6]"
                }`}
              >
                <Monitor className="w-3.5 h-3.5" /> 16:9 Original
              </button>
            </div>
          </div>

          {/* 9:16 Reframe mode */}
          {aspectRatio === "9:16" && (
            <div className="flex items-center gap-2">
              <span className="text-[#A8A095] font-semibold">Framing:</span>
              <div className="inline-flex rounded-lg bg-[#1D1B18] border border-[#2E2B26] p-0.5">
                <button
                  type="button"
                  disabled={generating}
                  onClick={() => setReframeMode("crop")}
                  className={`px-2.5 py-1 rounded-md text-xs font-semibold transition cursor-pointer ${
                    reframeMode === "crop"
                      ? "bg-[#2E2B26] text-[#F4EFE6]"
                      : "text-[#A8A095] hover:text-[#F4EFE6]"
                  }`}
                >
                  Center Crop
                </button>
                <button
                  type="button"
                  disabled={generating}
                  onClick={() => setReframeMode("blur_pad")}
                  className={`px-2.5 py-1 rounded-md text-xs font-semibold transition cursor-pointer ${
                    reframeMode === "blur_pad"
                      ? "bg-[#2E2B26] text-[#F4EFE6]"
                      : "text-[#A8A095] hover:text-[#F4EFE6]"
                  }`}
                >
                  Full Frame + Blur
                </button>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="rounded-xl bg-[#12110F] border border-dashed border-[#38342E] p-5 flex items-center gap-3 text-xs text-[#A8A095]">
          <Film className="w-5 h-5 text-[#7D766D] shrink-0" />
          <span>
            Make the preview or the final video above first, then you can cut short clips from it.
          </span>
        </div>
      )}

      {error && (
        <div className="rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 p-3.5 flex items-start gap-2.5 text-xs text-[#F6A6A1]">
          <AlertTriangle className="w-4 h-4 text-[#E5534B] shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {/* Planned Cut Preview (dry-run before rendering) */}
      {plan && plan.clips.length > 0 && (
        <div className="rounded-xl bg-[#12110F] border border-[#1FB6A6]/35 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-[#6CE5D7] flex items-center gap-2">
              <Eye className="w-4 h-4" />
              Proposed Cut Plan ({plan.clips.length} clips · {plan.profile.label})
            </div>
            <span className="text-[11px] text-[#A8A095]">
              Click &ldquo;Make short clips&rdquo; above to cut these moments into clips.
            </span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {plan.clips.map((clip) => {
              const clipLyrics = resolveClipLyrics(clip, project.analysis);
              return (
              <div
                key={clip.id}
                className="p-3 rounded-xl bg-[#1D1B18] border border-[#2E2B26] space-y-1.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full border ${CATEGORY_BADGE_STYLES[clip.category]}`}
                    >
                      {clip.category_label}
                    </span>
                    {clip.rollout_day && (
                      <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-[#26231F] text-[#D8D1C6] flex items-center gap-1">
                        <Calendar className="w-2.5 h-2.5 text-[#2DD4BF]" /> Day {clip.rollout_day}
                      </span>
                    )}
                    {clip.is_loop && (
                      <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-[#2DD4BF]/15 text-[#2DD4BF] flex items-center gap-1">
                        <Repeat className="w-2.5 h-2.5" /> Loop
                      </span>
                    )}
                  </div>
                  <span className="font-mono text-[11px] text-[#D8D1C6]">
                    {clip.segments && clip.segments.length >= 2
                      ? `${clip.segments.length} cuts · ${Math.round(clip.duration)}s`
                      : `${formatTs(clip.start)} – ${formatTs(clip.end)} (${Math.round(clip.duration)}s)`}
                    {clip.bar_count ? ` · ${clip.bar_count} bars` : ""}
                  </span>
                </div>
                <div className="text-xs font-bold text-[#F4EFE6]">{clip.title}</div>
                {clipLyrics && (
                  <div className="text-[11px] italic text-[#93C5FD] bg-[#3B82F6]/12 border border-[#3B82F6]/30 rounded-lg px-2 py-1 line-clamp-2">
                    &ldquo;{clipLyrics}&rdquo;
                  </div>
                )}
                <div className="text-[11px] text-[#A8A095]">{clip.reason}</div>
                {clip.hook_text && (
                  <div className="text-[11px] text-[#6CE5D7] font-mono truncate">
                    Hook: {clip.hook_text}
                  </div>
                )}
              </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Rendered Shorts Gallery */}
      {renderedClips.length > 0 && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-[#F4EFE6] flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4 text-[#2DD4BF]" />
              <span>
                {renderedClips.length} Generated Short{renderedClips.length === 1 ? "" : "s"} (
                {state?.aspect_ratio ?? "9:16"})
              </span>
            </div>
            <button
              type="button"
              disabled={clearing || generating}
              onClick={() => void handleClearAll()}
              className="px-3 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#A8A095] hover:text-[#F6A6A1] text-[11px] font-semibold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
            >
              <Trash2 className="w-3.5 h-3.5" />
              {clearing ? "Clearing…" : "Clear All Shorts"}
            </button>
          </div>

          <div
            className={`grid gap-4 ${
              state?.aspect_ratio === "16:9"
                ? "grid-cols-1 sm:grid-cols-2 lg:grid-cols-3"
                : "grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4"
            }`}
          >
            {renderedClips.map((clip) => {
              const videoUrl = projectFileUrl(project.id, clip.video_path, clip.created_at);
              const posterUrl = clip.thumbnail_path
                ? projectFileUrl(project.id, clip.thumbnail_path, clip.created_at)
                : undefined;
              const safeTitle = `${project.title}_${clip.id}_${clip.category}`.replace(/\s+/g, "_");
              const isMedley = Boolean(clip.segments && clip.segments.length >= 2);
              const clipLyrics = resolveClipLyrics(clip, project.analysis);
              return (
                <div
                  key={clip.id}
                  className="rounded-2xl bg-[#12110F] border border-[#2E2B26] overflow-hidden flex flex-col"
                >
                  <div
                    className={`bg-[#0D0C0A] relative ${
                      clip.aspect_ratio === "9:16" ? "aspect-[9/16] max-h-[380px]" : "aspect-video"
                    }`}
                  >
                    <video
                      controls
                      playsInline
                      loop={Boolean(clip.is_loop)}
                      preload="metadata"
                      poster={posterUrl}
                      src={videoUrl}
                      className="w-full h-full object-contain"
                    />
                  </div>

                  <div className="p-3.5 flex-1 flex flex-col justify-between gap-3">
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center justify-between gap-1.5">
                        <span
                          className={`text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full border ${CATEGORY_BADGE_STYLES[clip.category]}`}
                        >
                          {clip.category_label}
                        </span>
                        <div className="flex items-center gap-1.5">
                          {clip.rollout_day && (
                            <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-[#26231F] text-[#D8D1C6]">
                              Day {clip.rollout_day}
                            </span>
                          )}
                          {clip.is_loop && (
                            <span
                              title="Beat-grid seamless loop"
                              className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-[#2DD4BF]/15 text-[#2DD4BF] flex items-center gap-0.5"
                            >
                              <Repeat className="w-2.5 h-2.5" /> Loop
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="font-mono text-[11px] text-[#A8A095] flex items-center gap-1.5">
                        {isMedley ? (
                          <>
                            <Layers className="w-3 h-3 text-[#F0A500]" />
                            <span>
                              {clip.segments?.length} supercut segments · {Math.round(clip.duration)}
                              s
                            </span>
                          </>
                        ) : (
                          <span>
                            {formatTs(clip.start)}–{formatTs(clip.end)} ·{" "}
                            {Math.round(clip.duration)}s
                            {clip.bar_count ? ` (${clip.bar_count} bars)` : ""}
                          </span>
                        )}
                      </div>

                      <div className="text-xs font-bold text-[#F4EFE6] line-clamp-2">
                        {clip.title}
                      </div>
                      {clipLyrics && (
                        <div className="text-[11px] italic text-[#93C5FD] bg-[#3B82F6]/12 border border-[#3B82F6]/30 rounded-lg px-2 py-1 line-clamp-2">
                          &ldquo;{clipLyrics}&rdquo;
                        </div>
                      )}
                      <div className="text-[11px] text-[#A8A095] line-clamp-2">{clip.reason}</div>

                      {clip.hook_text && (
                        <div className="flex items-center justify-between gap-1.5 px-2 py-1 rounded-lg bg-[#1D1B18] border border-[#2E2B26]">
                          <span className="text-[10px] font-mono text-[#6CE5D7] truncate">
                            {clip.hook_text}
                          </span>
                          <button
                            type="button"
                            title="Copy suggested on-screen hook text"
                            onClick={() => void handleCopyHook(clip.id, clip.hook_text ?? "")}
                            className="text-[#A8A095] hover:text-[#F4EFE6] shrink-0 cursor-pointer"
                          >
                            {copiedHookId === clip.id ? (
                              <Check className="w-3 h-3 text-[#2DD4BF]" />
                            ) : (
                              <Copy className="w-3 h-3" />
                            )}
                          </button>
                        </div>
                      )}
                    </div>

                    <div className="flex items-center justify-between gap-2 pt-2 border-t border-[#2E2B26]">
                      <a
                        href={videoUrl}
                        download={`${safeTitle}.mp4`}
                        className="flex-1 px-3 py-1.5 rounded-lg bg-[#1FB6A6]/18 hover:bg-[#1FB6A6]/28 border border-[#1FB6A6]/40 text-[#6CE5D7] text-[11px] font-bold flex items-center justify-center gap-1.5 transition"
                      >
                        <Download className="w-3.5 h-3.5" /> Download MP4
                      </a>
                      <button
                        type="button"
                        aria-label={`Delete ${clip.title}`}
                        disabled={deletingId === clip.id}
                        onClick={() => void handleDeleteClip(clip.id)}
                        className="p-1.5 rounded-lg bg-[#26231F] hover:bg-[#E5534B]/20 border border-[#3A3630] hover:border-[#E5534B]/40 text-[#A8A095] hover:text-[#F6A6A1] transition cursor-pointer disabled:opacity-50"
                      >
                        {deletingId === clip.id ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Trash2 className="w-3.5 h-3.5" />
                        )}
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Rollout & YouTube Studio Best-Practices Footer */}
      {available && profile && (
        <div className="rounded-xl bg-[#12110F] border border-[#2E2B26] px-4 py-3 text-[11px] text-[#A8A095] flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Calendar className="w-3.5 h-3.5 text-[#2DD4BF] shrink-0" />
            <span>
              <strong className="text-[#E6DFD3]">Rollout pacing:</strong> {profile.rollout_pacing}.
              All clips are phrase-aligned and capped under 60s for Content ID safety.
            </span>
          </div>
          <span className="text-[#8E877D]">
            Tip: Link every Short to your full video via YouTube Studio&apos;s{" "}
            <strong className="text-[#D8D1C6]">Related Video</strong> field.
          </span>
        </div>
      )}
    </div>
  );
};
