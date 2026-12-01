// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Merge server-returned lyrics with unsaved local draft lyrics.
 *
 * Prevents background audio/stem ingestion responses (which return empty
 * `lyrics_text` when no lyrics file was uploaded) from wiping lyrics the user
 * already typed or pasted.
 */
export function mergeIncomingLyrics(
  localLyrics: string | null | undefined,
  serverLyrics: string | null | undefined,
  options?: { overwriteNonEmpty?: boolean }
): string {
  const local = localLyrics ?? "";
  const incoming = serverLyrics ?? "";
  if (options?.overwriteNonEmpty) {
    return incoming;
  }
  return local.trim() ? local : incoming;
}
