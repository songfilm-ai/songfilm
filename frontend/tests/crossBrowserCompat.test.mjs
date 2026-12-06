// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  getBrowserNotificationPermission,
  requestBrowserNotificationPermission,
} from "../.test-dist/notifications.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, "..");

function walkTsxFiles(dir) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkTsxFiles(full));
    } else if (entry.name.endsWith(".tsx")) {
      results.push(full);
    }
  }
  return results;
}

test("requestBrowserNotificationPermission supports Promise-based, callback-based, rejecting, and unsupported Notification APIs", async () => {
  const original = globalThis.Notification;
  try {
    delete globalThis.Notification;
    assert.equal(await requestBrowserNotificationPermission(), "unsupported");

    globalThis.Notification = {
      permission: "granted",
      requestPermission() {
        throw new Error("should not be called when already granted");
      },
    };
    assert.equal(await requestBrowserNotificationPermission(), "granted");

    globalThis.Notification = {
      permission: "default",
      requestPermission() {
        return Promise.resolve("granted");
      },
    };
    assert.equal(await requestBrowserNotificationPermission(), "granted");

    globalThis.Notification = {
      permission: "default",
      requestPermission(cb) {
        cb("denied");
      },
    };
    assert.equal(await requestBrowserNotificationPermission(), "denied");

    globalThis.Notification = {
      permission: "default",
      requestPermission() {
        return Promise.reject(new Error("permission prompt suppressed"));
      },
    };
    assert.equal(await requestBrowserNotificationPermission(), "default");

    // Legacy WebKit zero-arg callback falls back to Notification.permission
    globalThis.Notification = {
      permission: "default",
      requestPermission(cb) {
        globalThis.Notification.permission = "granted";
        cb(undefined);
      },
    };
    assert.equal(await requestBrowserNotificationPermission(), "granted");

    // Synchronous throw inside requestPermission falls back safely without rejecting
    globalThis.Notification = {
      permission: "default",
      requestPermission() {
        throw new Error("user gesture required");
      },
    };
    assert.equal(await requestBrowserNotificationPermission(), "default");

    // Restricted iframe / privacy mode where accessing Notification.permission throws SecurityError
    globalThis.Notification = {
      get permission() {
        throw new Error("SecurityError");
      },
      requestPermission() {
        return Promise.resolve("denied");
      },
    };
    assert.equal(getBrowserNotificationPermission(), "unsupported");
    assert.equal(await requestBrowserNotificationPermission(), "unsupported");
  } finally {
    if (original === undefined) {
      delete globalThis.Notification;
    } else {
      globalThis.Notification = original;
    }
  }
});

test("StageAssemble never blocks startFinalRender on Notification.requestPermission()", () => {
  const src = fs.readFileSync(
    path.join(frontendRoot, "src/components/StageAssemble.tsx"),
    "utf8"
  );
  const startFnIdx = src.indexOf("const handleStartFinalRender");
  assert.notEqual(startFnIdx, -1, "handleStartFinalRender should exist");
  const startFnEnd = src.indexOf("const handleEnableNotifications", startFnIdx);
  const fnBody = src.slice(startFnIdx, startFnEnd);
  assert.equal(
    /await\s+requestBrowserNotificationPermission\s*\(/.test(fnBody),
    false,
    "handleStartFinalRender must not await requestBrowserNotificationPermission()"
  );
});

test("index.css defines dark color-scheme and Firefox standard scrollbar styling", () => {
  const css = fs.readFileSync(path.join(frontendRoot, "src/index.css"), "utf8");
  assert.match(css, /color-scheme:\s*dark;/);
  assert.match(css, /scrollbar-width:\s*thin;/);
  assert.match(css, /scrollbar-color:\s*#3a3630\s+#12110f;/);
});

test("all inline <video> elements include playsInline for Safari / WebKit", () => {
  const missing = [];
  for (const file of walkTsxFiles(path.join(frontendRoot, "src"))) {
    const content = fs.readFileSync(file, "utf8");
    const videoTagRe = /<video\b[\s\S]*?(?:\/>|>)/g;
    let match;
    while ((match = videoTagRe.exec(content)) !== null) {
      if (!/\bplaysInline\b/.test(match[0])) {
        missing.push(path.relative(frontendRoot, file));
      }
    }
  }
  assert.deepEqual(missing, [], `Missing playsInline on <video> in: ${missing.join(", ")}`);
});
