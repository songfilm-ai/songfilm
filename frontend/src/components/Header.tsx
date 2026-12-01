// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import {
  AudioWaveform,
  Bot,
  Check,
  CheckCircle2,
  Clapperboard,
  FileText,
  Film,
  History,
  Image as ImageIcon,
  Menu,
  Music,
  Pencil,
  Plus,
  Settings,
  Sliders,
  Users,
  Video,
  Wand2,
  X,
} from "lucide-react";
import { stepTitle } from "../lib/stepGuide";
import type { ProjectDetail, ProjectStage } from "../types";
import type { MixWizardStep } from "./mix/AudioMixStudio";

export type StudioWorkspace = "video" | "mix";

export type StudioStep = "inputs" | "prompts" | "cast" | "stills" | "videos" | "assemble";

interface HeaderProps {
  workspace: StudioWorkspace;
  onSelectWorkspace: (workspace: StudioWorkspace) => void;
  mixStep: MixWizardStep;
  onSelectMixStep: (step: MixWizardStep) => void;
  onOpenMixHistory: () => void;
  project: ProjectDetail | null;
  activeStep: StudioStep;
  onSelectStep: (step: StudioStep) => void;
  onNewProject?: () => void;
  onRenameProject?: (title: string) => Promise<void>;
  onOpenSettings?: () => void;
  coDirectorOpen: boolean;
  onToggleCoDirector: () => void;
  onToggleMobileSidebar: () => void;
  brandName?: string;
  brandSubtitle?: string;
  showEngineSettings?: boolean;
  rightSlot?: React.ReactNode;
}

const STAGE_ORDER: Record<ProjectStage, number> = {
  inputs: 0,
  prompts_review: 1,
  stills_review: 2,
  video_prompts_review: 3,
  videos_review: 3,
  assembled: 4,
};

export const Header: React.FC<HeaderProps> = ({
  workspace,
  onSelectWorkspace,
  mixStep,
  onSelectMixStep,
  onOpenMixHistory,
  project,
  activeStep,
  onSelectStep,
  onNewProject,
  onRenameProject,
  onOpenSettings,
  coDirectorOpen,
  onToggleCoDirector,
  onToggleMobileSidebar,
  brandName = "SongFilm",
  brandSubtitle = "AI Music Video Studio",
  showEngineSettings = true,
  rightSlot,
}) => {
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState(project?.title ?? "");
  const [renaming, setRenaming] = useState(false);
  const titleInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    setEditingTitle(false);
    setTitleDraft(project?.title ?? "");
  }, [project?.id, project?.title]);

  useEffect(() => {
    if (editingTitle) {
      titleInputRef.current?.focus();
      titleInputRef.current?.select();
    }
  }, [editingTitle]);

  const commitTitle = async () => {
    if (!project || !onRenameProject || renaming) return;
    const trimmed = titleDraft.trim();
    if (!trimmed || trimmed === project.title) {
      setTitleDraft(project.title);
      setEditingTitle(false);
      return;
    }
    setRenaming(true);
    try {
      await onRenameProject(trimmed);
      setEditingTitle(false);
    } catch {
      setTitleDraft(project.title);
      setEditingTitle(false);
    } finally {
      setRenaming(false);
    }
  };

  const currentRank = project ? STAGE_ORDER[project.stage] : 0;
  const isMix = (project?.manifest?.mode || project?.mode) === "mix";
  const showCastStep = Boolean(project && !isMix && project.video_style !== "visual");

  const guideCtx = {
    isMix,
    showCast: showCastStep,
    stillsOnly: Boolean(isMix && project?.mix_config?.visual_source === "stills"),
  };
  const rawSteps: Array<{
    id: StudioStep;
    label: string;
    rank: number;
    icon: React.ReactNode;
  }> = [
    {
      id: "inputs",
      label: stepTitle("inputs", guideCtx),
      rank: 0,
      icon: <Music className="w-3.5 h-3.5" />,
    },
    {
      id: "prompts",
      label: stepTitle("prompts", guideCtx),
      rank: 1,
      icon: <FileText className="w-3.5 h-3.5" />,
    },
    ...(showCastStep
      ? [
          {
            id: "cast" as StudioStep,
            label: stepTitle("cast", guideCtx),
            rank: 2,
            icon: <Users className="w-3.5 h-3.5" />,
          },
        ]
      : []),
    {
      id: "stills",
      label: stepTitle("stills", guideCtx),
      rank: 2,
      icon: <ImageIcon className="w-3.5 h-3.5" />,
    },
    {
      id: "videos",
      label: stepTitle("videos", guideCtx),
      rank: 3,
      icon: <Video className="w-3.5 h-3.5" />,
    },
    {
      id: "assemble",
      label: stepTitle("assemble", guideCtx),
      rank: 4,
      icon: <Film className="w-3.5 h-3.5" />,
    },
  ];
  const steps = rawSteps.map((s, idx) => ({ ...s, label: `${idx + 1}. ${s.label}` }));

  const usesStillsOnly = Boolean(isMix && project?.mix_config?.visual_source === "stills");
  const hasShots = Boolean(project?.manifest && project.manifest.shots.length > 0);
  const allStillsApproved = Boolean(
    project &&
      hasShots &&
      project.manifest!.shots.every((s) => project.still_approvals[s.id] === "approved")
  );
  const allVideosApproved = Boolean(
    project &&
      allStillsApproved &&
      (usesStillsOnly ||
        project.manifest!.shots.every((s) => project.video_approvals[s.id] === "approved"))
  );

  const stepStates = steps.map((step) => {
    const isActive = activeStep === step.id;
    const isCompleted =
      currentRank > step.rank || (step.id === "videos" && allVideosApproved);
    const isUnlocked = Boolean(
      project &&
        (step.rank <= currentRank ||
          (step.id === "prompts" && Boolean(project.manifest)) ||
          (step.id === "cast" && project.prompts_approved) ||
          (step.id === "stills" && project.prompts_approved) ||
          (step.id === "videos" && allStillsApproved) ||
          // Rough Cut works from stills (see maxUnlockedStep in App.tsx; keep the two in sync).
          (step.id === "assemble" && (allVideosApproved || allStillsApproved)))
    );
    return { ...step, isActive, isCompleted, isUnlocked };
  });

  const mixSteps: Array<{
    id: MixWizardStep;
    label: string;
    icon: React.ReactNode;
  }> = [
    { id: 1, label: "1. Tracks", icon: <Music className="w-3.5 h-3.5" /> },
    { id: 2, label: "2. Profile", icon: <Sliders className="w-3.5 h-3.5" /> },
    { id: 3, label: "3. Plan & Review", icon: <Wand2 className="w-3.5 h-3.5" /> },
    { id: 4, label: "4. Master Mix", icon: <AudioWaveform className="w-3.5 h-3.5" /> },
  ];

  return (
    <header className="bg-[#171613]/95 border-b border-[#2E2B26] sticky top-0 z-30 backdrop-blur shrink-0">
      <div className="min-h-14 sm:min-h-16 px-3 sm:px-6 py-1.5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 sm:gap-3 min-w-0">
          {workspace === "video" && (
            <button
              type="button"
              onClick={onToggleMobileSidebar}
              aria-label="Toggle projects menu"
              className="md:hidden p-1.5 rounded-lg text-[#A8A095] hover:bg-[#26231F] hover:text-[#F4EFE6] transition cursor-pointer shrink-0"
            >
              <Menu className="w-5 h-5" />
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              if (workspace === "video") {
                onNewProject?.();
              }
            }}
            className="flex items-center gap-2.5 min-w-0 shrink-0 text-left cursor-pointer group"
          >
            <div className="w-8 h-8 sm:w-9 sm:h-9 rounded-xl bg-[#F26430] group-hover:bg-[#FF7847] flex items-center justify-center shadow-md shadow-[#F26430]/20 transition shrink-0">
              {workspace === "mix" ? (
                <AudioWaveform className="w-4 h-4 sm:w-5 sm:h-5 text-[#12110F]" />
              ) : (
                <svg
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                  className="w-5 h-5 text-[#12110F]"
                  fill="none"
                >
                  <rect
                    x="2.5"
                    y="4"
                    width="19"
                    height="16"
                    rx="2.5"
                    stroke="currentColor"
                    strokeWidth="1.8"
                  />
                  <rect x="5" y="6.2" width="2" height="1.6" rx="0.4" fill="currentColor" />
                  <rect x="11" y="6.2" width="2" height="1.6" rx="0.4" fill="currentColor" />
                  <rect x="17" y="6.2" width="2" height="1.6" rx="0.4" fill="currentColor" />
                  <rect x="5" y="16.2" width="2" height="1.6" rx="0.4" fill="currentColor" />
                  <rect x="11" y="16.2" width="2" height="1.6" rx="0.4" fill="currentColor" />
                  <rect x="17" y="16.2" width="2" height="1.6" rx="0.4" fill="currentColor" />
                  <rect x="7" y="11" width="1.6" height="2" rx="0.8" fill="currentColor" />
                  <rect x="9.8" y="9.2" width="1.6" height="5.6" rx="0.8" fill="currentColor" />
                  <rect x="12.6" y="10" width="1.6" height="4" rx="0.8" fill="currentColor" />
                  <rect x="15.4" y="11" width="1.6" height="2" rx="0.8" fill="currentColor" />
                </svg>
              )}
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-1.5 sm:gap-2 min-w-0">
                <span className="font-bold text-sm text-[#F4EFE6] tracking-tight whitespace-nowrap shrink-0">
                  {brandName}
                </span>
              </div>
              <p className="text-[11px] text-[#A8A095] hidden sm:block whitespace-nowrap">
                {workspace === "mix" ? "Blend songs into one mix" : brandSubtitle}
              </p>
            </div>
          </button>

          {workspace === "video" && project && (
            <div className="hidden md:flex items-center gap-1.5 min-w-0">
              <span className="text-[#5C564D] shrink-0">/</span>
              {editingTitle && onRenameProject ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void commitTitle();
                  }}
                  className="flex items-center gap-1 min-w-0"
                >
                  <input
                    ref={titleInputRef}
                    type="text"
                    aria-label="Project title"
                    maxLength={120}
                    disabled={renaming}
                    value={titleDraft}
                    onChange={(e) => setTitleDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") {
                        setTitleDraft(project.title);
                        setEditingTitle(false);
                      }
                    }}
                    className="w-40 xl:w-48 px-2 py-0.5 rounded-md bg-[#12110F] border border-[#F26430] text-xs font-medium text-[#F4EFE6] focus:outline-none"
                  />
                  <button
                    type="submit"
                    disabled={renaming || !titleDraft.trim()}
                    aria-label="Save project title"
                    className="p-1 rounded text-[#2DD4BF] hover:bg-[#26231F] cursor-pointer disabled:opacity-40"
                  >
                    <Check className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    disabled={renaming}
                    aria-label="Cancel rename"
                    onClick={() => {
                      setTitleDraft(project.title);
                      setEditingTitle(false);
                    }}
                    className="p-1 rounded text-[#A8A095] hover:bg-[#26231F] cursor-pointer"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </form>
              ) : onRenameProject ? (
                <button
                  type="button"
                  onClick={() => {
                    setTitleDraft(project.title);
                    setEditingTitle(true);
                  }}
                  title="Rename project"
                  className="inline-flex items-center gap-1.5 px-1.5 py-0.5 rounded-md text-xs sm:text-sm font-medium text-[#E6DFD3] hover:bg-[#26231F] hover:text-[#F4EFE6] transition cursor-pointer group min-w-0"
                >
                  <span className="truncate max-w-[140px] xl:max-w-[180px]">{project.title}</span>
                  <Pencil className="w-3 h-3 text-[#7D766D] group-hover:text-[#F0A500] shrink-0" />
                </button>
              ) : (
                <span className="text-xs sm:text-sm font-medium text-[#E6DFD3] truncate max-w-[140px] xl:max-w-[180px]">
                  {project.title}
                </span>
              )}
            </div>
          )}

          {/* Top-level studio mode switcher */}
          <div
            role="tablist"
            aria-label="Studio workspace"
            className="flex items-center gap-1 bg-[#12110F] p-1 rounded-xl border border-[#2E2B26] ml-1 shrink-0"
          >
            <button
              type="button"
              role="tab"
              aria-selected={workspace === "video"}
              title="Make a music video for a song"
              onClick={() => onSelectWorkspace("video")}
              className={`px-2.5 py-1 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer ${
                workspace === "video"
                  ? "bg-[#F26430] text-[#141311] font-bold shadow-sm"
                  : "text-[#A8A095] hover:text-[#F4EFE6]"
              }`}
            >
              <Clapperboard className="w-3.5 h-3.5 shrink-0" />
              <span className="hidden sm:inline">Music Video</span>
              <span className="sm:hidden">Video</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={workspace === "mix"}
              title="Blend several songs into one long, seamless mix (audio only)"
              onClick={() => onSelectWorkspace("mix")}
              className={`px-2.5 py-1 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer ${
                workspace === "mix"
                  ? "bg-[#1FB6A6] text-[#141311] font-bold shadow-sm"
                  : "text-[#A8A095] hover:text-[#F4EFE6]"
              }`}
            >
              <AudioWaveform className="w-3.5 h-3.5 shrink-0" />
              <span className="hidden sm:inline">Audio Mix</span>
              <span className="sm:hidden">Mix</span>
            </button>
          </div>
        </div>

        {workspace === "video" && project && (
          <nav
            aria-label="Production stages"
            className="hidden 2xl:flex items-center gap-1 bg-[#12110F] p-1 rounded-xl border border-[#2E2B26] shrink-0"
          >
            {stepStates.map((step) => (
              <button
                key={step.id}
                type="button"
                disabled={!step.isUnlocked}
                title={step.isUnlocked ? undefined : "Finish the steps before this one to unlock it"}
                onClick={() => onSelectStep(step.id)}
                className={`px-2.5 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 whitespace-nowrap shrink-0 transition cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
                  step.isActive
                    ? "bg-[#F26430] text-[#141311] font-bold shadow-sm"
                    : step.isCompleted
                      ? "text-[#2DD4BF] hover:bg-[#1D1B18]"
                      : "text-[#A8A095] hover:text-[#F4EFE6] hover:bg-[#1D1B18]"
                }`}
              >
                {step.isCompleted && !step.isActive ? (
                  <CheckCircle2 className="w-3.5 h-3.5 text-[#2DD4BF] shrink-0" />
                ) : (
                  step.icon
                )}
                <span>{step.label}</span>
              </button>
            ))}
          </nav>
        )}

        {workspace === "mix" && (
          <nav
            aria-label="Audio mix steps"
            className="hidden xl:flex items-center gap-1 bg-[#12110F] p-1 rounded-xl border border-[#2E2B26] shrink-0"
          >
            {mixSteps.map((step) => {
              const isActive = mixStep === step.id;
              const isCompleted = mixStep > step.id;
              const isUnlocked = step.id <= mixStep;
              return (
                <button
                  key={step.id}
                  type="button"
                  disabled={!isUnlocked}
                  onClick={() => onSelectMixStep(step.id)}
                  className={`px-3 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 whitespace-nowrap shrink-0 transition cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
                    isActive
                      ? "bg-[#1FB6A6] text-[#141311] font-bold shadow-sm"
                      : isCompleted
                        ? "text-[#2DD4BF] hover:bg-[#1D1B18]"
                        : "text-[#A8A095] hover:text-[#F4EFE6] hover:bg-[#1D1B18]"
                  }`}
                >
                  {isCompleted ? (
                    <CheckCircle2 className="w-3.5 h-3.5 text-[#2DD4BF] shrink-0" />
                  ) : (
                    step.icon
                  )}
                  <span>{step.label}</span>
                </button>
              );
            })}
          </nav>
        )}

        <div className="flex items-center gap-1.5 sm:gap-2.5 shrink-0">
          {workspace === "mix" && (
            <button
              type="button"
              onClick={onOpenMixHistory}
              className="px-2.5 sm:px-3 py-1.5 rounded-lg text-xs font-semibold border border-[#3A3630] bg-[#26231F] hover:bg-[#332F29] text-[#E6DFD3] flex items-center gap-1.5 cursor-pointer transition"
            >
              <History className="w-3.5 h-3.5 text-[#1FB6A6] shrink-0" />
              <span className="hidden sm:inline">Mix History</span>
              <span className="sm:hidden">History</span>
            </button>
          )}

          {workspace === "video" && project && onNewProject && (
            <button
              type="button"
              onClick={onNewProject}
              title="Start a new video"
              className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] flex items-center gap-1 transition cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5 text-[#F26430]" />
              <span className="hidden sm:inline">New video</span>
            </button>
          )}

          {workspace === "video" && project && (
            <button
              type="button"
              onClick={onToggleCoDirector}
              title="Chat with the AI director: ask questions or request changes in plain words"
              className={`px-2.5 sm:px-3 py-1.5 rounded-lg text-xs font-bold border flex items-center gap-1.5 transition cursor-pointer ${
                coDirectorOpen
                  ? "bg-[#F26430] border-[#FF7847] text-[#12110F] shadow-sm"
                  : "bg-[#26231F] border-[#3A3630] text-[#F4EFE6] hover:bg-[#332F29] hover:border-[#F26430]/50"
              }`}
            >
              <Bot className={`w-3.5 h-3.5 shrink-0 ${coDirectorOpen ? "text-[#12110F]" : "text-[#F26430]"}`} />
              <span className="hidden sm:inline">Ask the AI</span>
              <span className="sm:hidden">AI</span>
            </button>
          )}

          {showEngineSettings && onOpenSettings && (
            <button
              type="button"
              onClick={onOpenSettings}
              title="Settings: connect a video generator, AI keys and advanced options"
              className="px-2.5 sm:px-3 py-1.5 rounded-lg text-xs font-medium bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] flex items-center gap-1.5 transition cursor-pointer"
            >
              <Settings className="w-3.5 h-3.5 shrink-0 text-[#A8A095]" />
              <span className="hidden sm:inline">Settings</span>
            </button>
          )}
          {rightSlot}
        </div>
      </div>

      {workspace === "video" && project && (
        <nav
          aria-label="Production stages"
          className="2xl:hidden flex items-center md:justify-center gap-1.5 overflow-x-auto px-3 py-1.5 border-t border-[#2E2B26] bg-[#12110F]/95"
        >
          {stepStates.map((step) => (
            <button
              key={step.id}
              type="button"
              disabled={!step.isUnlocked}
              title={step.isUnlocked ? undefined : "Finish the steps before this one to unlock it"}
              onClick={() => onSelectStep(step.id)}
              className={`px-2.5 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 whitespace-nowrap shrink-0 transition cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
                step.isActive
                  ? "bg-[#F26430] text-[#141311] font-bold shadow-sm"
                  : step.isCompleted
                    ? "text-[#2DD4BF] bg-[#1D1B18]"
                    : "text-[#A8A095] bg-[#1D1B18]/70"
              }`}
            >
              {step.isCompleted && !step.isActive ? (
                <CheckCircle2 className="w-3.5 h-3.5 text-[#2DD4BF] shrink-0" />
              ) : (
                step.icon
              )}
              <span>{step.label}</span>
            </button>
          ))}
        </nav>
      )}

      {workspace === "mix" && (
        <nav
          aria-label="Audio mix steps"
          className="xl:hidden flex items-center md:justify-center gap-1.5 overflow-x-auto px-3 py-1.5 border-t border-[#2E2B26] bg-[#12110F]/95"
        >
          {mixSteps.map((step) => {
            const isActive = mixStep === step.id;
            const isCompleted = mixStep > step.id;
            const isUnlocked = step.id <= mixStep;
            return (
              <button
                key={step.id}
                type="button"
                disabled={!isUnlocked}
                onClick={() => onSelectMixStep(step.id)}
                className={`px-2.5 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 whitespace-nowrap shrink-0 transition cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
                  isActive
                    ? "bg-[#1FB6A6] text-[#141311] font-bold shadow-sm"
                    : isCompleted
                      ? "text-[#2DD4BF] bg-[#1D1B18]"
                      : "text-[#A8A095] bg-[#1D1B18]/70"
                }`}
              >
                {isCompleted ? (
                  <CheckCircle2 className="w-3.5 h-3.5 text-[#2DD4BF] shrink-0" />
                ) : (
                  step.icon
                )}
                <span>{step.label}</span>
              </button>
            );
          })}
        </nav>
      )}
    </header>
  );
};
