import { getApp, getApps, initializeApp } from "firebase/app";
import { getAnalytics, isSupported as isAnalyticsSupported } from "firebase/analytics";
import { getAuth } from "firebase/auth";

const defaultConfig = {
  apiKey: "AIzaSyDDehAdsiPNlDiR_3-JrXvT1kn0g7rskww",
  authDomain: "characterverse-be0dc.firebaseapp.com",
  projectId: "characterverse-be0dc",
  storageBucket: "characterverse-be0dc.firebasestorage.app",
  messagingSenderId: "695728126637",
  appId: "1:695728126637:web:4d0129cfd87ccff309e424",
  measurementId: "G-57NRS1J9EW",
};

// Prefer VITE_FIREBASE_* environment variables when provided, falling back to
// the public Firebase Web SDK configuration for this project.
const isConfiguredValue = (value) =>
  Boolean(value) && !/^your[-_]/i.test(value) && !/^your[-_a-z]*firebase/i.test(value);

const pick = (envValue, fallback) => (isConfiguredValue(envValue) ? envValue : fallback);

const config = {
  apiKey: pick(import.meta.env.VITE_FIREBASE_API_KEY, defaultConfig.apiKey),
  authDomain: pick(import.meta.env.VITE_FIREBASE_AUTH_DOMAIN, defaultConfig.authDomain),
  projectId: pick(import.meta.env.VITE_FIREBASE_PROJECT_ID, defaultConfig.projectId),
  storageBucket: pick(import.meta.env.VITE_FIREBASE_STORAGE_BUCKET, defaultConfig.storageBucket),
  messagingSenderId: pick(import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID, defaultConfig.messagingSenderId),
  appId: pick(import.meta.env.VITE_FIREBASE_APP_ID, defaultConfig.appId),
  measurementId: pick(import.meta.env.VITE_FIREBASE_MEASUREMENT_ID, defaultConfig.measurementId),
};

export const firebaseConfigured = [config.apiKey, config.authDomain, config.projectId, config.appId].every(isConfiguredValue);
export const firebaseApp = firebaseConfigured ? (getApps().length ? getApp() : initializeApp(config)) : null;
export const firebaseAuth = firebaseApp ? getAuth(firebaseApp) : null;

export let firebaseAnalytics = null;
if (firebaseApp && config.measurementId && typeof window !== "undefined") {
  isAnalyticsSupported()
    .then((supported) => {
      if (supported) firebaseAnalytics = getAnalytics(firebaseApp);
    })
    .catch(() => {});
}
