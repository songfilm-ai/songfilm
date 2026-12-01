// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Outfit (wardrobe state) bookkeeping for the Blueprint's shot list.
 *
 * Outfits are ordered as they appear in the song and only move forward. The planner often keeps
 * every shot in the first outfit, which silently leaves later outfits (e.g. "scorched_dress")
 * unused, so the Blueprint shows usage and offers a one-step "switch from this shot onward".
 */

export interface OutfitShot {
  id: string;
  type: string;
  wardrobe?: string | null;
}

export interface OutfitUsage {
  id: string;
  shotCount: number;
  /** First shot wearing this outfit, or null when no shot does. */
  firstShotId: string | null;
}

/** True when a shot puts the character on screen, so it has an outfit. */
export function showsCharacter(shot: OutfitShot): boolean {
  return shot.type !== "broll";
}

export function outfitUsage(shots: readonly OutfitShot[], outfitIds: readonly string[]): OutfitUsage[] {
  return outfitIds.map((id) => {
    const wearing = shots.filter((s) => showsCharacter(s) && s.wardrobe === id);
    return { id, shotCount: wearing.length, firstShotId: wearing[0]?.id ?? null };
  });
}

/**
 * Put ``outfitId`` on every character shot from ``fromShotId`` onward that is still in an
 * earlier outfit (or has none). Shots already in a later outfit keep it, so the order holds.
 * Returns a new array; shots before ``fromShotId`` and b-roll are unchanged.
 */
export function applyOutfitFrom<T extends OutfitShot>(
  shots: readonly T[],
  fromShotId: string,
  outfitId: string,
  outfitIds: readonly string[]
): T[] {
  const start = shots.findIndex((s) => s.id === fromShotId);
  const target = outfitIds.indexOf(outfitId);
  if (start < 0 || target < 0) return [...shots];
  return shots.map((shot, idx) => {
    if (idx < start || !showsCharacter(shot)) return shot;
    const current = shot.wardrobe ? outfitIds.indexOf(shot.wardrobe) : -1;
    return current < target ? { ...shot, wardrobe: outfitId } : shot;
  });
}
