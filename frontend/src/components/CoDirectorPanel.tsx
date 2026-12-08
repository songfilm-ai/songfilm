// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import {
  Bot,
  Send,
  Sparkles,
  X,
  Mic,
  MicOff,
  CheckCircle2,
  RotateCcw,
  Trash2,
  Wand2,
  AlertTriangle,
  BookOpen,
  Paintbrush,
  MapPin,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import { useSpeechDictation } from "../hooks/useSpeechDictation";
import {
  getActiveAttempt,
  type ChatMessage,
  type ProjectDetail,
  type Shot,
  type SuggestedShotFix,
} from "../types";
import { SimpleMarkdown } from "./SimpleMarkdown";
import { friendlyName, shotLabel } from "../lib/friendlyLabels";
import { appendVisualBibleRule, hasVisualBibleRule } from "../lib/visualBibleRules";
import { buildShotInspectionKey, resolveInspectMedia } from "../lib/coDirectorMedia";

interface CoDirectorPanelProps {
  project: ProjectDetail;
  focusedShotId: string | null;
  onSelectShot: (shotId: string | null) => void;
  onClose: () => void;
  onProjectUpdated: (project: ProjectDetail) => void;
  /** Compact embedded mode inside the CinemaReviewDesk inspector tab (avoids redundant media previews). */
  embedded?: boolean;
}

const QUICK_PROMPTS: ReadonlyArray<{ label: string; prompt: string }> = [
  {
    label: "Audit AI tells",
    prompt: "Audit this clip for AI tells (teeth, eyelines, skin, hands, shadows)",
  },
  {
    label: "What's wrong with this shot?",
    prompt: "Describe how this shot looks right now and diagnose any visual or QC issues.",
  },
  {
    label: "Tighter close-up",
    prompt:
      "I don't like this scene — describe how it looks and fix it with a tighter close-up and warmer rim lighting.",
  },
  {
    label: "Fix the lip-sync",
    prompt:
      "Fix lip-sync drift on this clip: keep the singer facing the camera with an unobstructed mouth.",
  },
  {
    label: "Make it a duet",
    prompt:
      "Stage this shot as a duet two-shot with the lead singer in foreground focus and duet partner in mid-ground.",
  },
  {
    label: "Smooth camera",
    prompt: "Smooth out the camera motion into one continuous slow push-in with no flicker.",
  },
];

export const CoDirectorPanel: React.FC<CoDirectorPanelProps> = ({
  project,
  focusedShotId,
  onSelectShot,
  onClose,
  onProjectUpdated,
  embedded = false,
}) => {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [autoApply, setAutoApply] = useState(false);
  const [attachFrames, setAttachFrames] = useState(false);
  const [inspectedMediaKeys, setInspectedMediaKeys] = useState<Record<string, boolean>>({});
  const [sending, setSending] = useState(false);
  const [applyingMsgId, setApplyingMsgId] = useState<string | null>(null);
  const [appliedFixIds, setAppliedFixIds] = useState<Record<string, boolean>>({});
  const [repairingMsgId, setRepairingMsgId] = useState<string | null>(null);
  const [repairedFixIds, setRepairedFixIds] = useState<Record<string, boolean>>({});
  const [savingRuleMsgId, setSavingRuleMsgId] = useState<string | null>(null);
  const [savedRuleMsgIds, setSavedRuleMsgIds] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const activeProjectIdRef = useRef<string>(project.id);
  activeProjectIdRef.current = project.id;

  const existingBibleRules = project.manifest?.visual_bible.rules || [];

  const shots: Shot[] = project.manifest?.shots || [];
  const activeShotId =
    focusedShotId && shots.some((s) => s.id === focusedShotId)
      ? focusedShotId
      : shots.length > 0
        ? shots[0].id
        : null;
  const activeShot = shots.find((s) => s.id === activeShotId) || null;

  const stillAttempt = activeShot ? getActiveAttempt(activeShot.still) : null;
  const videoAttempt = activeShot ? getActiveAttempt(activeShot.video) : null;
  const currentInspectionKey = buildShotInspectionKey(
    activeShotId,
    stillAttempt?.number,
    videoAttempt?.number
  );

  useEffect(() => {
    setInspectedMediaKeys({});
    setSending(false);
    setApplyingMsgId(null);
    setRepairingMsgId(null);
    setSavingRuleMsgId(null);
    setError(null);
    let canceled = false;
    api
      .listAssistantMessages(project.id)
      .then((msgs) => {
        if (!canceled) setMessages(msgs);
      })
      .catch((err: unknown) => {
        if (!canceled) {
          setError(err instanceof Error ? err.message : "Could not load Co-Director chat history");
        }
      });
    return () => {
      canceled = true;
    };
  }, [project.id]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, sending]);

  const dictation = useSpeechDictation((transcript) => {
    setInput((prev) => (prev ? `${prev} ${transcript}` : transcript));
  });

  const handleSend = async (textOverride?: string) => {
    const promptText = (textOverride ?? input).trim();
    if (!promptText || sending) return;
    setError(null);
    if (!textOverride) {
      setInput("");
    }

    const optimisticUserMsg: ChatMessage = {
      id: `temp_${Date.now()}`,
      role: "user",
      content: promptText,
      shot_id: activeShotId,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUserMsg]);
    setSending(true);

    const targetProjectId = project.id;
    const shouldInspectMedia = resolveInspectMedia({
      attachFrames,
      message: promptText,
      inspectionKey: currentInspectionKey,
      inspectedKeys: inspectedMediaKeys,
    });

    try {
      const res = await api.chatWithAssistant(targetProjectId, {
        message: promptText,
        shot_id: activeShotId,
        inspect_media: shouldInspectMedia,
        auto_apply: autoApply,
      });
      if (activeProjectIdRef.current !== targetProjectId) return;
      if (shouldInspectMedia && currentInspectionKey && res.on_topic) {
        setInspectedMediaKeys((prev) => ({ ...prev, [currentInspectionKey]: true }));
      }
      const refreshed = await api.listAssistantMessages(targetProjectId);
      if (activeProjectIdRef.current !== targetProjectId) return;
      setMessages(refreshed);
      if (res.applied && res.message.id) {
        setAppliedFixIds((prev) => ({ ...prev, [res.message.id]: true }));
      }
      onProjectUpdated(res.project);
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setMessages((prev) => prev.filter((m) => m.id !== optimisticUserMsg.id));
        if (!textOverride) {
          setInput(promptText);
        }
        setError(err instanceof Error ? err.message : "Failed to contact AI Co-Director");
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setSending(false);
      }
    }
  };

  const handleApplyFix = async (
    msgId: string,
    fix: SuggestedShotFix,
    regenerateTarget?: "still" | "video" | "prompt_only"
  ) => {
    const targetProjectId = project.id;
    setError(null);
    setApplyingMsgId(msgId);
    try {
      const targetAsset = regenerateTarget || "prompt_only";
      const updated = await api.applyAssistantFix(targetProjectId, {
        shot_id: fix.shot_id,
        still_prompt: fix.still_prompt,
        motion_prompt: fix.motion_prompt,
        framing: fix.framing,
        shot_type: fix.shot_type,
        setting: fix.setting,
        target_asset: targetAsset,
        regenerate_now: targetAsset === "still" || targetAsset === "video",
        rationale: fix.rationale,
      });
      if (activeProjectIdRef.current !== targetProjectId) return;
      setAppliedFixIds((prev) => ({ ...prev, [msgId]: true }));
      onProjectUpdated(updated);
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setError(err instanceof Error ? err.message : "Failed to apply prompt fix");
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setApplyingMsgId(null);
      }
    }
  };

  const handleRepairStill = async (msgId: string, fix: SuggestedShotFix) => {
    const instruction = fix.repair_instruction?.trim();
    if (!instruction) return;
    const targetProjectId = project.id;
    setError(null);
    setRepairingMsgId(msgId);
    try {
      const updated = await api.repairStill(targetProjectId, fix.shot_id, { instruction });
      if (activeProjectIdRef.current !== targetProjectId) return;
      setRepairedFixIds((prev) => ({ ...prev, [msgId]: true }));
      onProjectUpdated(updated);
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setError(err instanceof Error ? err.message : "Failed to edit frame in place");
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setRepairingMsgId(null);
      }
    }
  };

  const handleSaveBibleRule = async (msgId: string, rule: string) => {
    setError(null);
    const { rules, reason } = appendVisualBibleRule(existingBibleRules, rule);
    if (reason === "duplicate") {
      setSavedRuleMsgIds((prev) => ({ ...prev, [msgId]: true }));
      return;
    }
    if (reason === "limit_reached") {
      setError(
        "Visual Bible already has the maximum of 50 rules. Remove an existing rule before saving another."
      );
      return;
    }
    if (reason !== "added") {
      setError("Suggested Visual Bible rule is empty or invalid.");
      return;
    }
    const targetProjectId = project.id;
    setSavingRuleMsgId(msgId);
    try {
      const updated = await api.updateBible(targetProjectId, { rules });
      if (activeProjectIdRef.current !== targetProjectId) return;
      setSavedRuleMsgIds((prev) => ({ ...prev, [msgId]: true }));
      onProjectUpdated(updated);
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setError(err instanceof Error ? err.message : "Failed to save Visual Bible rule");
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setSavingRuleMsgId(null);
      }
    }
  };

  const handleClearHistory = async () => {
    const targetProjectId = project.id;
    setError(null);
    try {
      await api.clearAssistantMessages(targetProjectId);
      if (activeProjectIdRef.current !== targetProjectId) return;
      setMessages([]);
      setInspectedMediaKeys({});
      setAppliedFixIds({});
      setRepairedFixIds({});
      setSavedRuleMsgIds({});
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setError(err instanceof Error ? err.message : "Could not clear chat history");
      }
    }
  };

  return (
    <aside
      className={
        embedded
          ? "w-full h-full min-h-0 bg-[#171613] flex flex-col overflow-hidden"
          : "fixed inset-0 z-40 w-full min-h-0 bg-[#171613] border-l border-[#2E2B26] flex flex-col shadow-2xl lg:static lg:z-20 lg:w-[400px] lg:h-full lg:shrink-0"
      }
    >
      {/* Top Bar */}
      <div
        className={`${
          embedded ? "px-3 py-2" : "p-4"
        } border-b border-[#2E2B26] flex items-center justify-between bg-[#12110F]/80 shrink-0`}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <div
            className={`${
              embedded ? "w-6 h-6 rounded-lg" : "w-8 h-8 rounded-xl"
            } bg-[#F26430] flex items-center justify-center shadow-sm shadow-[#F26430]/20 shrink-0`}
          >
            <Bot className={embedded ? "w-3.5 h-3.5 text-[#12110F]" : "w-4 h-4 text-[#12110F]"} />
          </div>
          <div className="min-w-0">
            <div className="text-xs font-bold text-[#F4EFE6] flex items-center gap-1.5">
              Ask the AI
              {!embedded && (
                <span className="text-[10px] px-1.5 py-0.5 rounded bg-[#F26430]/15 text-[#FFB394] border border-[#F26430]/35">
                  Fixes shots
                </span>
              )}
            </div>
            {!embedded && (
              <p className="text-[10px] text-[#A8A095]">
                Looks at your pictures &amp; clips and suggests fixes
              </p>
            )}
          </div>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          {messages.length > 0 && (
            <button
              type="button"
              onClick={handleClearHistory}
              title="Clear conversation"
              className="p-1.5 rounded-lg text-[#948C82] hover:text-[#E5534B] hover:bg-[#26231F] transition cursor-pointer"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            title="Close Co-Director"
            className="p-1.5 rounded-lg text-[#A8A095] hover:text-[#F4EFE6] hover:bg-[#26231F] transition cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* Shot Selector & Live Visual Monitor */}
      {shots.length > 0 && (
        <div
          className={`${
            embedded ? "px-3 py-2" : "p-3.5"
          } border-b border-[#2E2B26] bg-[#12110F]/50 space-y-2 shrink-0`}
        >
          <div className="flex items-center justify-between gap-2">
            <label className="text-[11px] font-semibold text-[#D8D1C6] shrink-0">
              Shot:
            </label>
            <select
              value={activeShotId || ""}
              onChange={(e) => onSelectShot(e.target.value || null)}
              className="flex-1 min-w-0 px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6] font-medium focus:outline-none focus:border-[#F26430]"
            >
              {shots.map((s) => (
                <option key={s.id} value={s.id}>
                  {shotLabel(s.id)} ({s.start.toFixed(1)}s–{s.end.toFixed(1)}s) · {friendlyName(s.type)} ·{" "}
                  {friendlyName(s.framing)}
                </option>
              ))}
            </select>
          </div>

          {/* Mini Monitor showing the focused shot's Still and/or Video Clip (skipped when embedded beside the main cinema viewer) */}
          {!embedded && activeShot && (stillAttempt?.path || videoAttempt?.path) && (
            <div className="grid grid-cols-2 gap-2">
              {stillAttempt?.path && (
                <div className="bg-[#0D0C0A] border border-[#2E2B26] rounded-lg overflow-hidden">
                  <div className="px-2 py-0.5 text-[9px] font-semibold text-[#A8A095] bg-[#171613] flex justify-between">
                    <span>Still #{stillAttempt.number}</span>
                    {stillAttempt.qc && (
                      <span className={stillAttempt.qc.passed ? "text-[#2DD4BF]" : "text-[#F6A6A1]"}>
                        QC {(stillAttempt.qc.score * 100).toFixed(0)}%
                      </span>
                    )}
                  </div>
                  <img
                    src={projectFileUrl(
                      project.id,
                      stillAttempt.path,
                      `${stillAttempt.number}_${project.updated_at}`
                    )}
                    alt={`Still ${activeShot.id}`}
                    className="w-full h-16 object-cover"
                  />
                </div>
              )}

              {videoAttempt?.path && (
                <div className="bg-[#0D0C0A] border border-[#2E2B26] rounded-lg overflow-hidden">
                  <div className="px-2 py-0.5 text-[9px] font-semibold text-[#A8A095] bg-[#171613] flex justify-between">
                    <span>Video Clip #{videoAttempt.number}</span>
                    {videoAttempt.qc && (
                      <span className={videoAttempt.qc.passed ? "text-[#2DD4BF]" : "text-[#F6A6A1]"}>
                        QC {(videoAttempt.qc.score * 100).toFixed(0)}%
                      </span>
                    )}
                  </div>
                  <video
                    controls
                    playsInline
                    preload="none"
                    poster={
                      stillAttempt?.path
                        ? projectFileUrl(
                            project.id,
                            stillAttempt.path,
                            `${stillAttempt.number}_${project.updated_at}`
                          )
                        : undefined
                    }
                    src={projectFileUrl(
                      project.id,
                      videoAttempt.path,
                      `${videoAttempt.number}_${project.updated_at}`
                    )}
                    className="w-full h-16 object-cover"
                  />
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Quick Prompt Suggestions */}
      <div
        className={`${
          embedded ? "px-3 py-1.5" : "px-3.5 py-2"
        } border-b border-[#2E2B26] bg-[#12110F]/40 flex flex-wrap items-center gap-1.5 shrink-0`}
      >
        {QUICK_PROMPTS.map((item) => (
          <button
            key={item.label}
            type="button"
            disabled={sending}
            title={item.prompt}
            onClick={() => handleSend(item.prompt)}
            className="px-2.5 py-1 rounded-full bg-[#1D1B18] hover:bg-[#26231F] border border-[#2E2B26] hover:border-[#F26430]/50 text-[10px] text-[#D8D1C6] hover:text-[#F4EFE6] whitespace-nowrap transition cursor-pointer"
          >
            {item.label}
          </button>
        ))}
      </div>

      {/* Chat Messages Thread */}
      <div
        className={`flex-1 min-h-0 ${
          embedded ? "p-3.5 space-y-3" : "p-4 space-y-4"
        } overflow-y-auto`}
      >
        {messages.length === 0 ? (
          <div className="bg-[#12110F] border border-[#2E2B26] rounded-2xl p-5 text-center space-y-2.5 my-4">
            <Sparkles className="w-7 h-7 text-[#F26430] mx-auto" />
            <h4 className="text-xs font-bold text-[#F4EFE6]">
              Ask the AI about any shot
            </h4>
            <p className="text-[11px] text-[#A8A095] leading-relaxed">
              Tell me what looks off in a picture or clip, in your own words. I&apos;ll look at it
              and suggest a fix to its description that you can apply with one click.
            </p>
            <div className="text-[10px] text-[#948C82] flex items-center justify-center gap-1 pt-1">
              <AlertTriangle className="w-3 h-3 text-[#F0A500]" />
              Only helps with making this music video
            </div>
          </div>
        ) : (
          messages.map((msg) => {
            const isUser = msg.role === "user";
            const fix = msg.suggested_fix;
            const isApplied = Boolean(appliedFixIds[msg.id]);
            const isApplying = applyingMsgId === msg.id;
            const isRepairing = repairingMsgId === msg.id;
            const isRepaired = Boolean(repairedFixIds[msg.id]);
            const isSavingRule = savingRuleMsgId === msg.id;
            const isRuleSaved = Boolean(
              savedRuleMsgIds[msg.id] ||
                (fix?.suggested_bible_rule &&
                  hasVisualBibleRule(existingBibleRules, fix.suggested_bible_rule))
            );
            const targetShot = fix ? shots.find((s) => s.id === fix.shot_id) || null : null;
            const canRepairStill = Boolean(
              fix?.repair_instruction &&
                project.prompts_approved &&
                (targetShot?.still?.attempts?.length ?? 0) > 0
            );
            const isBusy = isApplying || isRepairing;

            return (
              <div
                key={msg.id}
                className={`flex flex-col ${isUser ? "items-end" : "items-start"}`}
              >
                <div
                  className={`max-w-[92%] rounded-2xl px-3.5 py-2.5 text-xs leading-relaxed ${
                    isUser
                      ? "bg-[#F26430] text-[#12110F] font-medium"
                      : "bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
                  }`}
                >
                  {msg.shot_id && (
                    <div className="mb-1">
                      <span
                        className={`text-[10px] font-mono px-1.5 py-0.5 rounded ${
                          isUser
                            ? "bg-[#12110F]/15 text-[#12110F] font-semibold"
                            : "bg-[#26231F] text-[#60A5FA]"
                        }`}
                      >
                        Shot {msg.shot_id}
                      </span>
                    </div>
                  )}
                  {isUser ? (
                    <div className="whitespace-pre-wrap">{msg.content}</div>
                  ) : (
                    <SimpleMarkdown content={msg.content} />
                  )}
                </div>

                {/* Interactive Suggested Prompt Fix Card */}
                {fix && (
                  <div className="mt-2 w-[94%] bg-[#1D1B18] border border-[#F26430]/40 rounded-2xl p-3.5 space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[11px] font-bold text-[#FFB394] flex items-center gap-1.5">
                        <Wand2 className="w-3.5 h-3.5 text-[#F26430]" />
                        Proposed Prompt Fix for Shot{" "}
                        <code className="font-mono text-[#F4EFE6]">{fix.shot_id}</code>
                      </span>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {fix.framing && (
                          <span className="text-[10px] px-2 py-0.5 rounded bg-[#12110F] text-[#D8D1C6] border border-[#2E2B26]">
                            {fix.shot_type || "shot"} · {fix.framing}
                          </span>
                        )}
                        {fix.setting && (
                          <span className="text-[10px] px-2 py-0.5 rounded bg-[#12110F] text-[#D8D1C6] border border-[#2E2B26] inline-flex items-center gap-1">
                            <MapPin className="w-2.5 h-2.5 text-[#F26430]" />
                            {fix.setting}
                          </span>
                        )}
                      </div>
                    </div>

                    {fix.rationale && (
                      <p className="text-[11px] text-[#D8D1C6] leading-relaxed bg-[#12110F]/60 border border-[#2E2B26] rounded-lg px-2.5 py-1.5">
                        {fix.rationale}
                      </p>
                    )}

                    {fix.still_prompt && (
                      <div className="space-y-0.5">
                        <div className="text-[10px] font-semibold text-[#A8A095]">
                          Updated Still Prompt:
                        </div>
                        <div className="p-2 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[11px] text-[#E6DFD3] font-mono">
                          {fix.still_prompt}
                        </div>
                      </div>
                    )}

                    {fix.motion_prompt && (
                      <div className="space-y-0.5">
                        <div className="text-[10px] font-semibold text-[#A8A095]">
                          Updated Video Motion Prompt:
                        </div>
                        <div className="p-2 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[11px] text-[#E6DFD3] font-mono">
                          {fix.motion_prompt}
                        </div>
                      </div>
                    )}

                    {fix.repair_instruction && (
                      <div className="space-y-0.5">
                        <div className="text-[10px] font-semibold text-[#A8A095]">
                          In-Place Still Edit Instruction:
                        </div>
                        <div className="p-2 rounded-lg bg-[#12110F] border border-[#60A5FA]/30 text-[11px] text-[#D8E9FF]">
                          {fix.repair_instruction}
                        </div>
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => handleApplyFix(msg.id, fix, "prompt_only")}
                        className={`px-3 py-1.5 rounded-xl text-[11px] font-bold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50 ${
                          isApplied
                            ? "bg-[#2DD4BF]/15 border border-[#2DD4BF]/40 text-[#2DD4BF]"
                            : "bg-[#F26430] hover:bg-[#FF7847] text-[#12110F] shadow-sm"
                        }`}
                      >
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        {isApplied ? "Prompt Updated" : "Apply Prompt Fix"}
                      </button>

                      {canRepairStill && (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleRepairStill(msg.id, fix)}
                          className={`px-3 py-1.5 rounded-xl text-[11px] font-semibold flex items-center gap-1 transition cursor-pointer disabled:opacity-50 ${
                            isRepaired
                              ? "bg-[#2DD4BF]/15 border border-[#2DD4BF]/40 text-[#2DD4BF]"
                              : "bg-[#60A5FA]/15 hover:bg-[#60A5FA]/25 border border-[#60A5FA]/40 text-[#93C5FD]"
                          }`}
                        >
                          <Paintbrush className="w-3 h-3" />
                          {isRepairing
                            ? "Editing..."
                            : isRepaired
                              ? "Frame Edited"
                              : "Edit Frame (In-Place)"}
                        </button>
                      )}

                      {project.prompts_approved && (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleApplyFix(msg.id, fix, "still")}
                          className="px-3 py-1.5 rounded-xl bg-[#F0A500]/15 hover:bg-[#F0A500]/25 border border-[#F0A500]/40 text-[#F8C85C] text-[11px] font-semibold flex items-center gap-1 transition cursor-pointer disabled:opacity-50"
                        >
                          <RotateCcw className="w-3 h-3" />
                          {isApplying ? "Working..." : "Apply & Redo Still"}
                        </button>
                      )}

                      {project.video_prompts_approved && (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleApplyFix(msg.id, fix, "video")}
                          className="px-3 py-1.5 rounded-xl bg-[#2DD4BF]/15 hover:bg-[#2DD4BF]/25 border border-[#2DD4BF]/40 text-[#8EECE1] text-[11px] font-semibold flex items-center gap-1 transition cursor-pointer disabled:opacity-50"
                        >
                          <RotateCcw className="w-3 h-3" />
                          {isApplying ? "Working..." : "Apply & Redo Video"}
                        </button>
                      )}
                    </div>

                    {fix.suggested_bible_rule && project.manifest && (
                      <div className="pt-2 border-t border-[#2E2B26] flex flex-col gap-2">
                        <div className="flex items-start justify-between gap-2 bg-[#12110F] border border-[#2E2B26] rounded-xl p-2.5">
                          <div className="min-w-0 space-y-0.5">
                            <div className="text-[10px] font-semibold text-[#FFB394] flex items-center gap-1">
                              <BookOpen className="w-3 h-3 text-[#F26430] shrink-0" />
                              Suggested Visual Bible Rule
                            </div>
                            <p className="text-[11px] text-[#E6DFD3] leading-snug">
                              {fix.suggested_bible_rule}
                            </p>
                          </div>
                          <button
                            type="button"
                            disabled={isSavingRule || isRuleSaved}
                            onClick={() =>
                              handleSaveBibleRule(msg.id, fix.suggested_bible_rule || "")
                            }
                            className={`shrink-0 px-2.5 py-1.5 rounded-lg text-[10px] font-semibold flex items-center gap-1 transition cursor-pointer disabled:cursor-default ${
                              isRuleSaved
                                ? "bg-[#2DD4BF]/15 border border-[#2DD4BF]/40 text-[#2DD4BF]"
                                : "bg-[#26231F] hover:bg-[#332F29] border border-[#F26430]/40 text-[#FFB394]"
                            }`}
                          >
                            <CheckCircle2 className="w-3 h-3" />
                            {isSavingRule
                              ? "Saving..."
                              : isRuleSaved
                                ? "Saved to Visual Bible"
                                : "Save to Visual Bible Rules"}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })
        )}

        {sending && (
          <div className="text-xs text-[#A8A095] italic flex items-center gap-2">
            <Sparkles className="w-3.5 h-3.5 text-[#F26430] animate-spin" />
            Looking at the shot and working out a fix...
          </div>
        )}
        <div ref={bottomRef} />
      </div>

      {error && (
        <div className="mx-4 mb-2 p-2.5 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-[11px]">
          {error}
        </div>
      )}

      {/* Chat Input Footer */}
      <div
        className={`${
          embedded ? "p-3" : "p-3.5"
        } border-t border-[#2E2B26] bg-[#12110F]/80 space-y-2 shrink-0`}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <label className="flex items-center gap-1.5 text-[11px] text-[#A8A095] cursor-pointer">
              <input
                type="checkbox"
                checked={attachFrames}
                onChange={(e) => setAttachFrames(e.target.checked)}
                className="rounded border-[#3A3630] bg-[#171613] accent-[#F26430]"
              />
              Attach frames
            </label>
            <label className="flex items-center gap-1.5 text-[11px] text-[#A8A095] cursor-pointer">
              <input
                type="checkbox"
                checked={autoApply}
                onChange={(e) => setAutoApply(e.target.checked)}
                className="rounded border-[#3A3630] bg-[#171613] accent-[#F26430]"
              />
              Apply suggested fixes automatically
            </label>
          </div>

          <button
            type="button"
            onClick={dictation.toggle}
            className={`px-2 py-0.5 rounded-md text-[10px] font-medium flex items-center gap-1 transition cursor-pointer ${
              dictation.isListening
                ? "bg-[#E5534B] text-[#F4EFE6] animate-pulse"
                : "bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3]"
            }`}
          >
            {dictation.isListening ? (
              <>
                <MicOff className="w-2.5 h-2.5" /> Stop Mic
              </>
            ) : (
              <>
                <Mic className="w-2.5 h-2.5 text-[#F26430]" /> Speak
              </>
            )}
          </button>
        </div>

        {dictation.error && (
          <p className="text-[11px] text-[#F8C85C]">{dictation.error}</p>
        )}

        <form
          onSubmit={(e) => {
            e.preventDefault();
            handleSend();
          }}
          className="flex items-end gap-2"
        >
          <textarea
            rows={2}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                handleSend();
              }
            }}
            placeholder={
              activeShotId
                ? `Ask about ${shotLabel(activeShotId)} (e.g. "The lighting is too dark, make it warmer")`
                : "Ask about any shot in your video..."
            }
            className="flex-1 px-3 py-2 bg-[#171613] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] placeholder-[#948C82] focus:outline-none focus:border-[#F26430] resize-none"
          />
          <button
            type="submit"
            aria-label="Send message"
            disabled={sending || !input.trim()}
            className="p-2.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#12110F] shadow-sm cursor-pointer disabled:opacity-40 transition"
          >
            <Send className="w-4 h-4" />
          </button>
        </form>
      </div>
    </aside>
  );
};
