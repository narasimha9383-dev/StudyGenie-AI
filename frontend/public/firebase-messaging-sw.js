/* eslint-disable no-undef */
/* StudyGenie-AI Firebase Cloud Messaging Background Service Worker */

importScripts("https://www.gstatic.com/firebasejs/12.17.0/firebase-app-compat.js");
importScripts("https://www.gstatic.com/firebasejs/12.17.0/firebase-messaging-compat.js");

firebase.initializeApp({
  apiKey: "AIzaSyAqMKK5sn3GvN2kswUpxowAtlaNKHt02H0",
  authDomain: "studygenie-ai-d11b0.firebaseapp.com",
  projectId: "studygenie-ai-d11b0",
  storageBucket: "studygenie-ai-d11b0.firebasestorage.app",
  messagingSenderId: "383256405075",
  appId: "1:383256405075:web:f9a101f2e13b8ccf6ed2a6",
});

const messaging = firebase.messaging();

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

function safeParseJson(raw, fallback) {
  if (!raw) return fallback;
  if (typeof raw !== "string") return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

// Fires when a real push notification arrives while the website is closed,
// minimized, or the user is watching YouTube / using Instagram / other apps.
messaging.onBackgroundMessage((payload) => {
  // When FCM includes a webpush.notification payload, the browser displays it automatically.
  if (payload?.notification?.title || payload?.notification?.body) {
    return undefined;
  }
  const data = payload?.data || {};
  const title = data.title || "Hey buddy! Study time! 📚";
  const body = data.body || "Come back to StudyGenie AI and focus on your future!";
  const route = data.route || "/notifications";
  const tag = data.tag || `studygenie-${Date.now()}`;
  const image = data.image || "";
  const parsedActions = safeParseJson(data.actions, []);
  const actions = Array.isArray(parsedActions)
    ? parsedActions
        .slice(0, 2)
        .filter((a) => a && a.action && a.title)
        .map((a) => ({ action: String(a.action), title: String(a.title) }))
    : [];
  const actionRoutes = safeParseJson(data.actionRoutes, {});
  const parsedVibrate = safeParseJson(data.vibrate, [200, 100, 200, 100, 300]);
  const vibrate = Array.isArray(parsedVibrate) && parsedVibrate.length ? parsedVibrate : [200, 100, 200, 100, 300];

  const options = {
    body,
    icon: "/icon-192x192.png",
    badge: "/favicon-96x96.png",
    tag,
    renotify: true,
    requireInteraction: false,
    vibrate,
    data: {
      route,
      clickUrl: data.clickUrl || route,
      actionRoutes,
      notificationId: data.notificationId || "",
      category: data.category || "focus_reminder",
    },
  };
  if (image) {
    options.image = image;
  }
  if (actions.length) {
    options.actions = actions;
  }

  return self.registration.showNotification(title, options);
});

// Handles tapping the notification body or quick-action buttons on Android/Desktop/iOS PWA
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const data = event.notification?.data || {};
  const actionRoutes = safeParseJson(data.actionRoutes, {});
  const clickedAction = event.action || "";
  const targetRoute =
    (clickedAction && actionRoutes && actionRoutes[clickedAction]) ||
    data.route ||
    "/notifications";
  const targetUrl = new URL(targetRoute, self.location.origin).href;

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if (client.url.startsWith(self.location.origin) && "focus" in client) {
          client.navigate(targetUrl).catch(() => {});
          return client.focus();
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl);
      }
      return undefined;
    })
  );
});
