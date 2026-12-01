// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure review-queue ordering helpers for opening-hook priority (Doc 1 Idea 6).
 * Kept free of `../types` imports so `tsconfig.test.json` compiles it standalone.
 */

export interface OpeningShotLike {
  is_opening?: boolean;
  start?: number;
  index?: number;
}

export function isOpeningShot(shot: OpeningShotLike, openingSeconds = 8.0): boolean {
  if (typeof shot.is_opening === "boolean") {
    return shot.is_opening;
  }
  if (
    typeof openingSeconds !== "number" ||
    !Number.isFinite(openingSeconds) ||
    openingSeconds <= 0
  ) {
    return false;
  }
  return (
    typeof shot.start === "number" && Number.isFinite(shot.start) && shot.start < openingSeconds
  );
}

export function orderShotsForReview<T extends OpeningShotLike>(
  shots: readonly T[],
  openingSeconds = 8.0
): T[] {
  const opening: T[] = [];
  const rest: T[] = [];
  for (const shot of shots) {
    if (isOpeningShot(shot, openingSeconds)) {
      opening.push(shot);
    } else {
      rest.push(shot);
    }
  }
  return [...opening, ...rest];
}
