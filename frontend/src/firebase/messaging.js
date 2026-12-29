import { getMessaging, getToken, isSupported as isMessagingSupported, onMessage } from "firebase/messaging";
import api from "../api/axios";
import { firebaseApp } from "./firebase";

const VAPID_KEY = (import.meta.env.VITE_FIREBASE_VAPID_KEY || "").trim();

export function detectPlatformInfo() {
  if (typeof navigator === "undefined") {
    return { platform: "web", deviceLabel: "Web Browser", userAgent: "", isIOS: false, isStandalone: false };
  }
  const ua = navigator.userAgent || "";
  const lower = ua.toLowerCase();
  const isIOS = /iphone|ipad|ipod/.test(lower);
  const isStandalone =
    (typeof window !== "undefined" && window.matchMedia?.("(display-mode: standalone)").matches) ||
    navigator.standalone === true;

  let platform = "web";
  let deviceLabel = "Web Browser";
  if (/android/.test(lower)) {
    platform = "android_chrome";
    deviceLabel = /chrome/.test(lower) ? "Android Chrome" : "Android Browser";
  } else if (isIOS) {
    platform = isStandalone ? "ios_pwa" : "ios_safari";
    deviceLabel = isStandalone ? "iPhone/iPad App (PWA)" : "iPhone/iPad Safari";
  } else if (/windows/.test(lower)) {
    platform = "desktop_windows";
    deviceLabel = "Windows Browser";
  } else if (/mac os|macintosh/.test(lower)) {
    platform = "desktop_mac";
    deviceLabel = "Mac Browser";
  } else if (/linux/.test(lower)) {
    platform = "desktop_linux";
    deviceLabel = "Linux Browser";
  }

  return { platform, deviceLabel, userAgent: ua.slice(0, 300), isIOS, isStandalone };
}

export async function getPushSupportInfo() {
  const info = detectPlatformInfo();
  const hasWindow = typeof window !== "undefined";
  const hasNotification = hasWindow && "Notification" in window;
  const hasSW = typeof navigator !== "undefined" && "serviceWorker" in navigator;
  const hasPushManager = hasWindow && "PushManager" in window;
  const messagingSupported = Boolean(firebaseApp && hasSW && hasPushManager && (await isMessagingSupported().catch(() => false)));
  const permission = hasNotification ? Notification.permission : "unsupported";
  const vapidConfigured = Boolean(VAPID_KEY) && !/^your[-_]/i.test(VAPID_KEY);
  const needsIOSInstall = info.isIOS && !info.isStandalone;

  return {
    ...info,
    permission,
    messagingSupported,
    vapidConfigured,
    needsIOSInstall,
  };
}

export function getLocalTimezone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Kolkata";
  } catch {
    return "Asia/Kolkata";
  }
}

async function getSwRegistration() {
  if (typeof navigator === "undefined" || !("serviceWorker" in navigator)) {
    throw new Error("Service workers are not supported in this browser.");
  }
  const existing = await navigator.serviceWorker.getRegistration("/firebase-messaging-sw.js");
  if (existing) return existing;
  return navigator.serviceWorker.register("/firebase-messaging-sw.js", { scope: "/" });
}

export async function registerPushToken({ requestPermission = true } = {}) {
  const support = await getPushSupportInfo();

  if (support.needsIOSInstall) {
    throw new Error(
      "On iPhone/iPad, tap Share → Add to Home Screen first, then open StudyGenie AI from your Home Screen to enable background push notifications."
    );
  }
  if (!support.messagingSupported) {
    throw new Error("Background push notifications are not supported in this browser. Try Android Chrome or desktop Chrome/Edge.");
  }
  if (!support.vapidConfigured) {
    throw new Error(
      "Web Push VAPID key is not set yet. Add VITE_FIREBASE_VAPID_KEY in Vercel Environment Variables (Firebase Console → Project Settings → Cloud Messaging → Web Push certificates) and redeploy."
    );
  }

  let permission = support.permission;
  if (requestPermission && permission !== "granted") {
    permission = await Notification.requestPermission();
  }
  if (permission !== "granted") {
    throw new Error("Notification permission was not granted. You can enable it anytime in your browser site settings.");
  }

  const registration = await getSwRegistration();
  const messaging = getMessaging(firebaseApp);
  const token = await getToken(messaging, {
    vapidKey: VAPID_KEY,
    serviceWorkerRegistration: registration,
  });

  if (!token) {
    throw new Error("Could not obtain an FCM push token for this device.");
  }

  const { data } = await api.post("/notifications/devices/register", {
    token,
    platform: support.platform,
    deviceLabel: support.deviceLabel,
    userAgent: support.userAgent,
    timezone: getLocalTimezone(),
  });

  return { token, device: data.device };
}

export async function syncExistingPushToken() {
  if (typeof window === "undefined" || !("Notification" in window)) return null;
  if (Notification.permission !== "granted") return null;
  if (!VAPID_KEY || /^your[-_]/i.test(VAPID_KEY)) return null;
  try {
    return await registerPushToken({ requestPermission: false });
  } catch {
    return null;
  }
}

const recentlyShownTags = new Map();

function markTagShown(tag) {
  if (!tag) return true;
  const now = Date.now();
  for (const [k, ts] of recentlyShownTags.entries()) {
    if (now - ts > 60000) recentlyShownTags.delete(k);
  }
  const prev = recentlyShownTags.get(tag);
  if (prev && now - prev < 60000) {
    return false;
  }
  recentlyShownTags.set(tag, now);
  return true;
}

export async function showLocalNotification({
  title,
  body,
  route = "/notifications",
  tag = "",
  image = "",
  actions = [],
  vibrate = null,
  actionRoutes = null,
}) {
  if (typeof window === "undefined" || !("Notification" in window)) return false;
  if (Notification.permission !== "granted") return false;

  const finalTag = tag || `sg-fg-${Date.now()}`;
  if (!markTagShown(finalTag)) {
    return false;
  }

  const cleanActions = Array.isArray(actions)
    ? actions
        .slice(0, 2)
        .filter((a) => a && a.action && a.title)
        .map((a) => ({ action: String(a.action), title: String(a.title) }))
    : [];

  const resolvedActionRoutes =
    actionRoutes && typeof actionRoutes === "object"
      ? actionRoutes
      : Array.isArray(actions)
        ? Object.fromEntries(
            actions
              .slice(0, 2)
              .filter((a) => a && a.action && a.route)
              .map((a) => [String(a.action), String(a.route)])
          )
        : {};

  const opts = {
    body: body || "",
    icon: "/icon-192x192.png",
    badge: "/favicon-96x96.png",
    tag: finalTag,
    renotify: false,
    vibrate: Array.isArray(vibrate) && vibrate.length ? vibrate : [120, 60, 120],
    data: { route, actionRoutes: resolvedActionRoutes },
  };
  if (image) {
    opts.image = image;
  }
  if (cleanActions.length) {
    opts.actions = cleanActions;
  }

  try {
    if ("serviceWorker" in navigator) {
      const reg =
        (await navigator.serviceWorker.getRegistration("/firebase-messaging-sw.js")) ||
        (await navigator.serviceWorker.ready);
      if (reg && typeof reg.showNotification === "function") {
        await reg.showNotification(title || "StudyGenie AI", opts);
        return true;
      }
    }
  } catch {
    // Fall through to standard Notification constructor on desktop browsers.
  }

  try {
    // Desktop-only fallback (Android Chrome forbids `new Notification()` and `actions`).
    const { actions: _unusedActions, ...desktopOpts } = opts;
    new Notification(title || "StudyGenie AI", desktopOpts);
    return true;
  } catch {
    return false;
  }
}

export async function subscribeForegroundMessages(onPayload) {
  if (!firebaseApp || typeof window === "undefined") return () => {};
  const supported = await isMessagingSupported().catch(() => false);
  if (!supported) return () => {};
  try {
    const messaging = getMessaging(firebaseApp);
    return onMessage(messaging, (payload) => {
      onPayload?.(payload);
    });
  } catch {
    return () => {};
  }
}
