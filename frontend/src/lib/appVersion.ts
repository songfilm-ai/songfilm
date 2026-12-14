// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

declare const __APP_VERSION__: string | undefined;

/**
 * Format a raw SemVer string (for example "1.3.0" or "1.0.0-beta") for UI display ("v1.3.0").
 * Returns an empty string when no version is available.
 */
export function formatAppVersion(raw: string | null | undefined): string {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return "";
  const stripped = trimmed.replace(/^v+/i, "");
  return stripped ? `v${stripped}` : "";
}

/** Return the build-time SongFilm UI version label (for example "v1.3.0"), or "" if unavailable. */
export function getAppVersion(): string {
  const raw = typeof __APP_VERSION__ === "string" ? __APP_VERSION__ : "";
  return formatAppVersion(raw);
}
