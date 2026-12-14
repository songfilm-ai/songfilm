// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { formatAppVersion, getAppVersion } from "../.test-dist/appVersion.js";

test("formatAppVersion prefixes plain SemVer strings with v", () => {
  assert.equal(formatAppVersion("1.3.0"), "v1.3.0");
  assert.equal(formatAppVersion("1.0.0-beta"), "v1.0.0-beta");
  assert.equal(formatAppVersion("  2.4.1-rc.1  "), "v2.4.1-rc.1");
});

test("formatAppVersion normalizes existing leading v prefixes without duplicating", () => {
  assert.equal(formatAppVersion("v1.3.0"), "v1.3.0");
  assert.equal(formatAppVersion("V1.3.0"), "v1.3.0");
  assert.equal(formatAppVersion("vv1.3.0"), "v1.3.0");
});

test("formatAppVersion returns empty string for blank or prefix-only values", () => {
  assert.equal(formatAppVersion(""), "");
  assert.equal(formatAppVersion("   "), "");
  assert.equal(formatAppVersion("v"), "");
  assert.equal(formatAppVersion(null), "");
  assert.equal(formatAppVersion(undefined), "");
});

test("getAppVersion falls back to empty string safely outside Vite bundle", () => {
  assert.equal(getAppVersion(), "");
});

test("package.json exposes a valid non-empty version for Vite define", () => {
  const pkg = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf-8"));
  assert.match(formatAppVersion(pkg.version), /^v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/);
});
