// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  getBrowserNotificationPermission,
  notifyRenderFinished,
  requestBrowserNotificationPermission,
} from "../.test-dist/notifications.js";

test("notification helpers degrade gracefully when Notification API is absent", async () => {
  const prev = globalThis.Notification;
  try {
    delete globalThis.Notification;
    assert.equal(getBrowserNotificationPermission(), "unsupported");
    assert.equal(await requestBrowserNotificationPermission(), "unsupported");
    // Should not throw when Notification API is unavailable
    notifyRenderFinished("Neon Nights", "1080p", "completed");
  } finally {
    if (prev !== undefined) {
      globalThis.Notification = prev;
    }
  }
});

test("notifyRenderFinished fires browser Notification when granted", async () => {
  const prev = globalThis.Notification;
  const fired = [];
  class FakeNotification {
    static permission = "default";
    static async requestPermission() {
      FakeNotification.permission = "granted";
      return "granted";
    }
    constructor(title, options) {
      fired.push({ title, options });
      this.onclick = null;
    }
    close() {}
  }

  try {
    globalThis.Notification = FakeNotification;
    assert.equal(getBrowserNotificationPermission(), "default");
    assert.equal(await requestBrowserNotificationPermission(), "granted");

    notifyRenderFinished("Neon Nights", "1080p", "completed");
    assert.equal(fired.length, 1);
    assert.match(fired[0].title, /Neon Nights \(1080p\) is ready/);

    notifyRenderFinished("Neon Nights", "720p", "failed", "GPU OOM");
    assert.equal(fired.length, 2);
    assert.match(fired[1].title, /render failed/);
    assert.equal(fired[1].options.body, "GPU OOM");
  } finally {
    if (prev === undefined) {
      delete globalThis.Notification;
    } else {
      globalThis.Notification = prev;
    }
  }
});
