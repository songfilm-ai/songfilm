// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Plain-language guidance for each production step: where you are, what this step is for, what
 * to do now, and what comes next. Shown above every step so a first-time user never has to guess.
 */

export type GuideStep = "inputs" | "prompts" | "cast" | "stills" | "videos" | "assemble";

export interface GuideContext {
  /** Long-form mix project (chapters and loops instead of a single song's shots). */
  isMix: boolean;
  /** The Characters & Places step is shown (music video projects that feature people). */
  showCast: boolean;
  /** Long mixes built from still pictures only: the Loops step stays (the header shows it) but has nothing to make. */
  stillsOnly?: boolean;
}

export interface StepGuideInfo {
  /** 1-based position among the steps this project uses. */
  number: number;
  total: number;
  title: string;
  /** What this step is for, in one sentence. */
  what: string;
  /** What to do on this screen. */
  todo: string;
  /** Title of the following step, or null on the last one. */
  next: string | null;
}

interface StepCopy {
  title: string;
  what: string;
  todo: string;
}

/** Header and guide labels for each step, kept in one place so they always match. */
export function stepTitle(step: GuideStep, ctx: GuideContext): string {
  return copyFor(step, ctx).title;
}

function copyFor(step: GuideStep, ctx: GuideContext): StepCopy {
  if (ctx.isMix) {
    switch (step) {
      case "inputs":
        return {
          title: "Your Mix",
          what: "The long mix and its track list.",
          todo: "Add your mix and choose how it should look.",
        };
      case "prompts":
        return {
          title: "Chapter Looks",
          what: "The AI gave each part of your mix its own visual world.",
          todo: "Read each chapter and change any that don't fit, then approve to continue.",
        };
      case "stills":
        return {
          title: "Key Pictures",
          what: "One picture for each part of the mix.",
          todo: "Approve the pictures you like and ask for new ones where needed.",
        };
      case "videos":
        return ctx.stillsOnly
          ? {
              title: "Loops",
              what: "This mix uses your pictures directly. They move gently in time with the music, so no clips are needed.",
              todo: "Nothing to make here. Click Finish at the top to make your video.",
            }
          : {
              title: "Loops",
              what: "Each picture becomes a short looping clip.",
              todo: "Watch each loop. Approve the good ones and redo the rest.",
            };
      case "assemble":
        return {
          title: "Finish",
          what: "Your loops are joined with the mix, with the on-screen overlay.",
          todo: "Make a quick preview to check it, then export the full video.",
        };
      default:
        break;
    }
  }
  switch (step) {
    case "inputs":
      return {
        title: "Your Song",
        what: "The song the video is made for.",
        todo: "Add your song and choose a look.",
      };
    case "prompts":
      return {
        title: "Shot Plan",
        what: "The AI listened to your song and split it into shots, with a description of each.",
        todo: "Read through the shots and edit any that don't fit. When you're happy, click Approve Shot Plan.",
      };
    case "cast":
      return {
        title: "Characters & Places",
        what: "How your singer, characters and places look, so they stay the same in every shot.",
        todo: "Generate options and lock the ones you like, or click Continue to Storyboard to let the AI decide.",
      };
    case "stills":
      return {
        title: "Storyboard",
        what: "One picture for every shot, before anything is turned into video.",
        todo: "Click Make all pictures, then approve the ones you like and redo the rest. Once all are approved, continue.",
      };
    case "videos":
      return {
        title: "Video Clips",
        what: "Each approved picture becomes a short moving clip.",
        todo: "Click Make all clips, then watch each one. Approve the good ones and redo the rest.",
      };
    case "assemble":
    default:
      return {
        title: "Finish",
        what: "Your clips are cut together with your song.",
        todo: "Make a preview and watch the whole video. When you're happy, click Make the final video and download it.",
      };
  }
}

/**
 * The steps a project goes through, in order. Must match the step tabs in Header.tsx so
 * "Step N of M" agrees with the numbered tabs.
 */
export function guideSteps(ctx: GuideContext): GuideStep[] {
  const steps: GuideStep[] = ["inputs", "prompts"];
  if (ctx.showCast && !ctx.isMix) steps.push("cast");
  steps.push("stills", "videos", "assemble");
  return steps;
}

export function stepGuide(step: GuideStep, ctx: GuideContext): StepGuideInfo {
  const steps = guideSteps(ctx);
  // A step this project skips (for example Characters on a mood-visuals video) still gets copy;
  // it is placed where it would sit so the numbering never goes backwards.
  let idx = steps.indexOf(step);
  if (idx < 0) idx = step === "cast" ? steps.indexOf("stills") : steps.length - 1;
  const copy = copyFor(step, ctx);
  // A stills-only mix goes straight from its pictures to Finish (App.tsx skips the Loops step).
  const nextStep =
    ctx.stillsOnly && step === "stills" ? "assemble" : steps[idx + 1];
  return {
    number: idx + 1,
    total: steps.length,
    title: copy.title,
    what: copy.what,
    todo: copy.todo,
    next: nextStep ? copyFor(nextStep, ctx).title : null,
  };
}

/** Plain-language name for a project's saved stage, for project lists. */
export function stageLabel(stage: string): string {
  switch (stage) {
    case "inputs":
      return "Getting started";
    case "prompts_review":
      return "Shot plan ready";
    case "stills_review":
      return "Storyboard";
    case "video_prompts_review":
    case "videos_review":
      return "Video clips";
    case "assembled":
      return "Finished";
    default:
      return stage.replace(/_/g, " ");
  }
}
