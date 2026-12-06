// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/** Standalone browser notifications and gentle Web Audio completion chime. */

export type NotificationPermissionState = "granted" | "denied" | "default" | "unsupported";

interface BrowserNotificationInstance {
  onclick: (() => void) | null;
  close(): void;
}

interface BrowserNotificationCtor {
  permission: "granted" | "denied" | "default";
  requestPermission(
    callback?: (permission: "granted" | "denied" | "default") => void
  ): Promise<"granted" | "denied" | "default"> | void;
  new (title: string, options?: { body?: string; tag?: string }): BrowserNotificationInstance;
}

interface MinimalAudioContext {
  currentTime: number;
  destination: unknown;
  createOscillator(): {
    type: string;
    frequency: { setValueAtTime(value: number, time: number): void };
    connect(dest: unknown): void;
    start(time: number): void;
    stop(time: number): void;
  };
  createGain(): {
    gain: {
      setValueAtTime(value: number, time: number): void;
      exponentialRampToValueAtTime(value: number, time: number): void;
    };
    connect(dest: unknown): void;
  };
  close(): Promise<void>;
}

interface BrowserHost {
  Notification?: BrowserNotificationCtor;
  AudioContext?: new () => MinimalAudioContext;
  webkitAudioContext?: new () => MinimalAudioContext;
  focus?: () => void;
  setTimeout?: (fn: () => void, ms: number) => unknown;
}

function getHost(): BrowserHost {
  return globalThis as unknown as BrowserHost;
}

function normalizePermission(
  perm: unknown,
  fallback: NotificationPermissionState
): NotificationPermissionState {
  return perm === "granted" || perm === "denied" || perm === "default" ? perm : fallback;
}

function readNotificationCtor(): BrowserNotificationCtor | null {
  try {
    return getHost().Notification ?? null;
  } catch {
    return null;
  }
}

export function getBrowserNotificationPermission(): NotificationPermissionState {
  const notif = readNotificationCtor();
  if (!notif) {
    return "unsupported";
  }
  try {
    return normalizePermission(notif.permission, "unsupported");
  } catch {
    return "unsupported";
  }
}

export async function requestBrowserNotificationPermission(): Promise<NotificationPermissionState> {
  const notif = readNotificationCtor();
  if (!notif) {
    return "unsupported";
  }
  let current: NotificationPermissionState;
  try {
    current = normalizePermission(notif.permission, "unsupported");
  } catch {
    return "unsupported";
  }
  if (current !== "default") {
    return current;
  }
  const safePermission = (): NotificationPermissionState => {
    try {
      return normalizePermission(notif.permission, current);
    } catch {
      return current;
    }
  };
  try {
    return await new Promise<NotificationPermissionState>((resolve) => {
      let settled = false;
      const done = (perm?: unknown) => {
        if (settled) return;
        settled = true;
        resolve(normalizePermission(perm, safePermission()));
      };
      const maybePromise = notif.requestPermission((perm) => done(perm));
      if (maybePromise && typeof maybePromise.then === "function") {
        maybePromise.then(
          (perm) => done(perm),
          () => done(safePermission())
        );
      }
    });
  } catch {
    return safePermission();
  }
}

export function playCompletionChime(success: boolean): void {
  const host = getHost();
  const AudioCtx = host.AudioContext || host.webkitAudioContext;
  if (!AudioCtx) return;

  try {
    const ctx = new AudioCtx();
    const notes = success ? [523.25, 659.25, 783.99] : [330.0, 261.63];
    const now = ctx.currentTime;
    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + idx * 0.14);
      gain.gain.setValueAtTime(0.001, now + idx * 0.14);
      gain.gain.exponentialRampToValueAtTime(0.12, now + idx * 0.14 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.14 + 0.32);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.14);
      osc.stop(now + idx * 0.14 + 0.35);
    });
    host.setTimeout?.(() => {
      ctx.close().catch(() => {});
    }, 1000);
  } catch {
    // Ignore autoplay or Web Audio restrictions.
  }
}

export function notifyRenderFinished(
  projectTitle: string,
  resolution: string,
  status: "completed" | "failed",
  error?: string | null
): void {
  playCompletionChime(status === "completed");

  const host = getHost();
  const Notif = host.Notification;
  if (!Notif || Notif.permission !== "granted") {
    return;
  }

  const title =
    status === "completed"
      ? `${projectTitle} (${resolution}) is ready`
      : `${projectTitle} (${resolution}) render failed`;
  const body =
    status === "completed"
      ? "Your offline high-resolution music video finished rendering in SongFilm."
      : error || "Open SongFilm to inspect the error and retry.";

  try {
    const notification = new Notif(title, {
      body,
      tag: `songfilm-render-${projectTitle}`,
    });
    notification.onclick = () => {
      host.focus?.();
      notification.close();
    };
  } catch {
    // Some browsers disallow Notification constructor in certain contexts.
  }
}
