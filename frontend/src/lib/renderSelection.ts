// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pick-and-choose rendering for the Storyboard and Video Clips steps.
 *
 * mvdirector only renders shots whose asset is still pending (and, for clips, whose still has
 * passed). Ticked shots that are already done are reported as skipped rather than silently
 * dropped; re-rendering one is what Redo is for.
 */

export type RenderPhase = "stills" | "videos";
export type AssetStatusLike = "pending" | "passed" | "exhausted";

export interface SelectableShot {
  id: string;
  type: string;
  section?: string | null;
  stillStatus: AssetStatusLike;
  videoStatus: AssetStatusLike;
}

export type SelectionPreset = "pending" | "lipsync" | "broll" | "all";

/** True when the runner would render this shot in ``phase``. */
export function isRenderable(shot: SelectableShot, phase: RenderPhase): boolean {
  if (phase === "stills") return shot.stillStatus === "pending";
  return shot.videoStatus === "pending" && shot.stillStatus === "passed";
}

export function presetIds(
  shots: readonly SelectableShot[],
  preset: SelectionPreset,
  phase: RenderPhase
): string[] {
  return shots
    .filter((s) => {
      switch (preset) {
        case "pending":
          return isRenderable(s, phase);
        case "lipsync":
          return s.type === "lipsync";
        case "broll":
          return s.type === "broll";
        default:
          return true;
      }
    })
    .map((s) => s.id);
}

/** Song sections in order of first appearance ("Verse 1", "Chorus", ...). */
export function sectionNames(shots: readonly SelectableShot[]): string[] {
  const seen: string[] = [];
  for (const s of shots) {
    const name = (s.section || "").trim();
    if (name && !seen.includes(name)) seen.push(name);
  }
  return seen;
}

export function sectionIds(shots: readonly SelectableShot[], section: string): string[] {
  return shots.filter((s) => (s.section || "").trim() === section).map((s) => s.id);
}

/** Split a selection into what will render now and how many are already done. */
export function planRender(
  shots: readonly SelectableShot[],
  selected: ReadonlySet<string>,
  phase: RenderPhase
): { toRender: string[]; skipped: number } {
  const toRender: string[] = [];
  let skipped = 0;
  for (const s of shots) {
    if (!selected.has(s.id)) continue;
    if (isRenderable(s, phase)) toRender.push(s.id);
    else skipped += 1;
  }
  return { toRender, skipped };
}
