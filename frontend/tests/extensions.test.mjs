// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  configureApiClient,
  getApiClientConfig,
  mergeRequestHeaders,
  normalizeBaseUrl,
  resetApiClientConfig,
  resolveApiUrl,
  resolveProjectFileUrl,
} from "../.test-dist/apiConfig.js";
import {
  DEFAULT_STUDIO_FEATURES,
  resolveStudioFeatures,
} from "../.test-dist/studioFeatures.js";

test("configureApiClient overrides baseUrl and resetApiClientConfig restores defaults", () => {
  resetApiClientConfig();
  assert.equal(resolveApiUrl("/api/projects", "https://default.test/"), "https://default.test/api/projects");

  configureApiClient({ baseUrl: "https://enterprise.test///" });
  assert.equal(
    resolveApiUrl("/api/projects", "https://default.test"),
    "https://enterprise.test/api/projects"
  );

  resetApiClientConfig();
  assert.deepEqual(getApiClientConfig(), {});
  assert.equal(resolveApiUrl("/api/projects", ""), "/api/projects");
});

test("resolveProjectFileUrl uses default route or custom signed URL builder", () => {
  resetApiClientConfig();
  assert.equal(
    resolveProjectFileUrl("proj_1", "/assets/stills/s001.png", "", "v1"),
    "/api/projects/proj_1/files/assets/stills/s001.png?v=v1"
  );

  configureApiClient({
    buildFileUrl: (projectId, relativePath, cacheBust) =>
      `https://r2.example.test/${projectId}/${relativePath.replace(/^\/+/, "")}?sig=abc${cacheBust ? `&v=${cacheBust}` : ""}`,
  });
  assert.equal(
    resolveProjectFileUrl("proj_1", "output/cut.mp4", "https://ignored.test", "42"),
    "https://r2.example.test/proj_1/output/cut.mp4?sig=abc&v=42"
  );
  resetApiClientConfig();
});

test("resolveProjectFileUrl encodes special characters and strips path traversal segments", () => {
  resetApiClientConfig();
  assert.equal(
    resolveProjectFileUrl("proj_1", "inputs/my song #1?v=2&x=100%.wav", "", "cb"),
    "/api/projects/proj_1/files/inputs/my%20song%20%231%3Fv%3D2%26x%3D100%25.wav?v=cb"
  );
  assert.equal(
    resolveProjectFileUrl("proj_1", "../../settings/../assets/stills/./s001.png", ""),
    "/api/projects/proj_1/files/settings/assets/stills/s001.png"
  );
  assert.equal(
    resolveProjectFileUrl("proj_1", "assets\\..\\..\\secret.txt", ""),
    "/api/projects/proj_1/files/assets/secret.txt"
  );
});

test("mergeRequestHeaders injects auth headers, respects caller overrides, and skips JSON Content-Type for FormData", () => {
  const jsonHeaders = mergeRequestHeaders(
    { "X-Custom": "call", "X-Tenant-Id": "override" },
    { Authorization: "Bearer tok", "X-Tenant-Id": "default" },
    { hasBody: true, isFormData: false }
  );
  assert.equal(jsonHeaders.get("Authorization"), "Bearer tok");
  assert.equal(jsonHeaders.get("X-Tenant-Id"), "override");
  assert.equal(jsonHeaders.get("X-Custom"), "call");
  assert.equal(jsonHeaders.get("Content-Type"), "application/json");

  const formHeaders = mergeRequestHeaders(
    undefined,
    { Authorization: "Bearer tok" },
    { hasBody: true, isFormData: true }
  );
  assert.equal(formHeaders.get("Authorization"), "Bearer tok");
  assert.equal(formHeaders.get("Content-Type"), null);
});

test("resolveStudioFeatures keeps OSS defaults and clamps defaultDemoMode when allowDemoMode is false", () => {
  assert.deepEqual(resolveStudioFeatures(), DEFAULT_STUDIO_FEATURES);

  assert.deepEqual(
    resolveStudioFeatures({
      showEngineSettings: false,
      allowDemoMode: false,
      defaultDemoMode: true,
    }),
    {
      showEngineSettings: false,
      allowDemoMode: false,
      defaultDemoMode: false,
    }
  );

  assert.deepEqual(resolveStudioFeatures({ defaultDemoMode: false }), {
    showEngineSettings: true,
    allowDemoMode: true,
    defaultDemoMode: false,
  });
});

test("normalizeBaseUrl strips trailing slashes in linear time on adversarial inputs", () => {
  assert.equal(normalizeBaseUrl("https://api.example.test///"), "https://api.example.test");
  assert.equal(normalizeBaseUrl("///"), "");
  assert.equal(normalizeBaseUrl(""), "");

  const input = `${"/".repeat(50_000)}x`;
  const start = performance.now();
  assert.equal(normalizeBaseUrl(input), input);
  assert.equal(normalizeBaseUrl(`https://api.example.test${"/".repeat(50_000)}`), "https://api.example.test");
  assert.ok(performance.now() - start < 50);
});
