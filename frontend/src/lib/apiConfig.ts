// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Runtime configuration hooks for the SongFilm API client.
 *
 * Open-source SongFilm calls same-origin (or VITE_API_BASE_URL) endpoints with no auth headers.
 * An enterprise wrapper package can call ``configureApiClient()`` once at app boot to inject
 * bearer tokens, tenant headers, cookie credentials, signed media URL builders, or 401/402
 * error handlers without modifying SongFilm source files.
 */

export interface ApiErrorContext {
  path: string;
  method: string;
  status: number;
}

export interface ApiClientConfig {
  /** Override the API origin (trailing slashes stripped). */
  baseUrl?: string;
  /** Fetch credentials mode (e.g. "include" for cross-origin session cookies). */
  credentials?: RequestCredentials;
  /** Dynamic headers merged into every request (e.g. Authorization, X-Tenant-Id). */
  getHeaders?: () => HeadersInit | Promise<HeadersInit>;
  /** Invoked whenever an API request returns a non-2xx response, before ApiError is thrown. */
  onError?: (error: { message: string; status: number }, context: ApiErrorContext) => void;
  /** Custom media URL builder (e.g. signed CDN/R2 URLs or token-authenticated media routes). */
  buildFileUrl?: (projectId: string, relativePath: string, cacheBust?: string) => string;
  /** Custom fetch implementation (useful for tracing wrappers or tests). */
  fetchImpl?: typeof fetch;
}

let activeConfig: ApiClientConfig = {};

export function configureApiClient(config: Partial<ApiClientConfig>): void {
  activeConfig = { ...activeConfig, ...config };
}

export function resetApiClientConfig(): void {
  activeConfig = {};
}

export function getApiClientConfig(): Readonly<ApiClientConfig> {
  return activeConfig;
}

export function normalizeBaseUrl(raw: string): string {
  let end = raw.length;
  while (end > 0 && raw.charCodeAt(end - 1) === 47 /* "/" */) {
    end -= 1;
  }
  return end === raw.length ? raw : raw.slice(0, end);
}

export function resolveApiUrl(path: string, defaultBaseUrl: string): string {
  const base =
    activeConfig.baseUrl !== undefined
      ? normalizeBaseUrl(activeConfig.baseUrl)
      : normalizeBaseUrl(defaultBaseUrl);
  return `${base}${path}`;
}

export function resolveProjectFileUrl(
  projectId: string,
  relativePath: string,
  defaultBaseUrl: string,
  cacheBust?: string
): string {
  if (activeConfig.buildFileUrl) {
    return activeConfig.buildFileUrl(projectId, relativePath, cacheBust);
  }
  const clean = relativePath
    .replace(/\\/g, "/")
    .split("/")
    .filter((seg) => seg.length > 0 && seg !== "." && seg !== "..")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
  const base = resolveApiUrl(
    `/api/projects/${encodeURIComponent(projectId)}/files/${clean}`,
    defaultBaseUrl
  );
  if (!cacheBust) {
    return base;
  }
  const query = new URLSearchParams({ v: cacheBust });
  return `${base}?${query.toString()}`;
}

export function mergeRequestHeaders(
  initHeaders: HeadersInit | undefined,
  extraHeaders: HeadersInit | undefined,
  options: { hasBody: boolean; isFormData: boolean }
): Headers {
  // Apply provider/auth defaults first, then explicit per-call headers so callers win on collision.
  const headers = new Headers(extraHeaders);
  if (initHeaders) {
    new Headers(initHeaders).forEach((value, key) => {
      headers.set(key, value);
    });
  }
  if (options.hasBody && !options.isFormData && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return headers;
}
