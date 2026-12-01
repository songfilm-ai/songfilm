// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Helpers for keeping a user's unsaved form edits when fresh server data arrives.
 *
 * A draft field is "untouched" when it still equals the server value it was seeded from; only
 * untouched fields adopt the new server value, so background refreshes (Co-Director replies,
 * approvals, sibling saves) never silently discard what the user is typing.
 */

export function sameValue(a: unknown, b: unknown): boolean {
  return Object.is(a, b) || JSON.stringify(a) === JSON.stringify(b);
}

export function mergeField<T>(local: T, previousServer: T, nextServer: T): T {
  return sameValue(local, previousServer) ? nextServer : local;
}

export function mergeRecord<T extends object>(
  local: T,
  previousServer: T,
  nextServer: T,
  editableFields: ReadonlyArray<keyof T>
): T {
  const merged: T = { ...nextServer };
  for (const field of editableFields) {
    merged[field] = mergeField(local[field], previousServer[field], nextServer[field]);
  }
  return merged;
}

/** Merge lists of records keyed by `id`; records new to the server list are taken as-is. */
export function mergeById<T extends { id: string }>(
  local: readonly T[],
  previousServer: readonly T[],
  nextServer: readonly T[],
  editableFields: ReadonlyArray<keyof T>
): T[] {
  const localById = new Map(local.map((item) => [item.id, item]));
  const previousById = new Map(previousServer.map((item) => [item.id, item]));
  return nextServer.map((next) => {
    const localItem = localById.get(next.id);
    const previousItem = previousById.get(next.id);
    return localItem && previousItem
      ? mergeRecord(localItem, previousItem, next, editableFields)
      : next;
  });
}
