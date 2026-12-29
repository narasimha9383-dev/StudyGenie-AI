import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Bell,
  BellRing,
  Check,
  CheckCheck,
  Clock3,
  FileCheck2,
  Flame,
  Globe,
  RefreshCw,
  Smartphone,
  Sparkles,
  Trash2,
} from "lucide-react";
import { Link } from "react-router-dom";
import api from "../api/axios";
import {
  getLocalTimezone,
  getPushSupportInfo,
  registerPushToken,
} from "../firebase/messaging";

const FILTERS = [
  ["all", "All"],
  ["unread", "Unread"],
  ["material_ready", "Materials"],
  ["focus_reminder", "Focus Reminders"],
];

const DEFAULT_SLOTS = [
  { code: "06", label: "6:00 AM", description: "Morning motivation", category: "morning" },
  { code: "12", label: "12:00 PM", description: "Afternoon motivation", category: "afternoon" },
  { code: "15", label: "3:00 PM", description: "Afternoon productivity", category: "productivity" },
  { code: "18", label: "6:00 PM", description: "Evening study & revision", category: "evening" },
];

const DEFAULT_TEMPLATES = [
  { key: "morning", label: "Morning 6 AM", badgeLabel: "6:00 AM · Morning Study Plan", banner: "/push-banner-morning.png", accent: "#39ff14" },
  { key: "afternoon", label: "Afternoon 12 PM", badgeLabel: "12:00 PM · Midday Study Check-In", banner: "/push-banner-afternoon.png", accent: "#00e5ff" },
  { key: "productivity", label: "Sprint 3 PM", badgeLabel: "3:00 PM · Afternoon Flashcards", banner: "/push-banner-productivity.png", accent: "#ffb300" },
  { key: "evening", label: "Evening 6 PM", badgeLabel: "6:00 PM · Evening Revision", banner: "/push-banner-evening.png", accent: "#a855f7" },
  { key: "material_ready", label: "Material Ready", badgeLabel: "Material Ready", banner: "/push-banner-material.png", accent: "#39ff14" },
];

const formatCountdown = (scheduledAtIso, fallbackMinutes = 0, nowMs = Date.now()) => {
  let mins = Number(fallbackMinutes || 0);
  if (scheduledAtIso) {
    const targetMs = new Date(scheduledAtIso).getTime();
    if (!Number.isNaN(targetMs)) {
      mins = Math.max(0, Math.round((targetMs - nowMs) / 60000));
    }
  }
  if (mins <= 1) return "in < 1m";
  const hrs = Math.floor(mins / 60);
  const rem = mins % 60;
  if (hrs <= 0) return `in ${rem}m`;
  if (rem === 0) return `in ${hrs}h`;
  return `in ${hrs}h ${rem}m`;
};

const formatTimeAgo = (iso) => {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - then) / 1000));
  if (diffSec < 60) return "Just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
};

const statusBadge = (status) => {
  switch (status) {
    case "sent":
      return { text: "Push sent", cls: "border-[#39ff14]/35 bg-[#39ff14]/10 text-[#65ff45]" };
    case "partial":
      return { text: "Partially delivered", cls: "border-amber-400/35 bg-amber-400/10 text-amber-200" };
    case "failed":
      return { text: "Push failed", cls: "border-red-400/35 bg-red-500/10 text-red-200" };
    case "unconfigured":
      return { text: "In-app (server push key unset)", cls: "border-amber-400/25 bg-amber-400/10 text-amber-200" };
    case "no_devices":
      return { text: "In-app (no device registered)", cls: "border-white/10 bg-white/[.04] text-zinc-400" };
    default:
      return { text: "In-app", cls: "border-white/10 bg-white/[.04] text-zinc-400" };
  }
};

const emitRefresh = () => window.dispatchEvent(new Event("sg-notifications-updated"));

export default function Notifications() {
  const [items, setItems] = useState([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [devices, setDevices] = useState([]);
  const [pushConfigured, setPushConfigured] = useState(true);
  const [firebaseProjectId, setFirebaseProjectId] = useState("");
  const [schedule, setSchedule] = useState(DEFAULT_SLOTS);
  const [templates, setTemplates] = useState(DEFAULT_TEMPLATES);
  const [testTemplate, setTestTemplate] = useState("evening");
  const [nextReminder, setNextReminder] = useState(null);
  const [clockNow, setClockNow] = useState(() => Date.now());
  const [timezones, setTimezones] = useState(["Asia/Kolkata", "UTC"]);
  const [sloganCount, setSloganCount] = useState(128);
  const [prefs, setPrefs] = useState({
    dailyReminders: true,
    materialReady: true,
    pushStyle: "clean",
    timezone: "Asia/Kolkata",
    slots: { "06": true, "12": true, "15": true, "18": true },
  });
  const [support, setSupport] = useState({
    permission: "default",
    messagingSupported: true,
    vapidConfigured: true,
    needsIOSInstall: false,
  });
  const [filter, setFilter] = useState("all");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [enablingPush, setEnablingPush] = useState(false);
  const [testCooldown, setTestCooldown] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = {};
      if (filter === "unread") params.unread = "true";
      if (filter === "material_ready" || filter === "focus_reminder") params.type = filter;
      const [{ data }, sup] = await Promise.all([
        api.get("/notifications", { params }),
        getPushSupportInfo(),
      ]);
      setItems(data.notifications || []);
      setUnreadCount(Number(data.unreadCount || 0));
      setDevices(data.devices || []);
      if (typeof data.pushConfigured === "boolean") setPushConfigured(data.pushConfigured);
      setFirebaseProjectId(String(data.firebaseProjectId || ""));
      if (Array.isArray(data.schedule) && data.schedule.length) setSchedule(data.schedule);
      if (Array.isArray(data.templates) && data.templates.length) setTemplates(data.templates);
      setNextReminder(data.nextReminder || null);
      if (Array.isArray(data.availableTimezones) && data.availableTimezones.length) {
        const detected = getLocalTimezone();
        const merged = Array.from(new Set([data.preferences?.timezone || "Asia/Kolkata", detected, ...data.availableTimezones]));
        setTimezones(merged);
      }
      if (data.sloganCount) setSloganCount(Number(data.sloganCount));
      if (data.preferences) {
        setPrefs({
          dailyReminders: data.preferences.dailyReminders !== false,
          materialReady: data.preferences.materialReady !== false,
          pushStyle: data.preferences.pushStyle === "rich" ? "rich" : "clean",
          timezone: data.preferences.timezone || "Asia/Kolkata",
          slots: {
            "06": true,
            "12": true,
            "15": true,
            "18": true,
            ...(data.preferences.slots || {}),
          },
        });
      }
      setSupport(sup);
      emitRefresh();
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Unable to load notifications.");
    } finally {
      setLoading(false);
    }
  }, [filter]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    const id = setInterval(() => setClockNow(Date.now()), 60000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    if (testCooldown <= 0) return undefined;
    const id = setTimeout(() => setTestCooldown((c) => Math.max(0, c - 1)), 1000);
    return () => clearTimeout(id);
  }, [testCooldown]);

  const enablePush = async () => {
    setEnablingPush(true);
    setError("");
    setNotice("");
    try {
      const { device } = await registerPushToken({ requestPermission: true });
      setDevices((prev) => {
        const filtered = prev.filter((item) => item.id !== device.id);
        return [device, ...filtered];
      });
      const sup = await getPushSupportInfo();
      setSupport(sup);
      setNotice(`Background push enabled on ${device.deviceLabel}! You'll get reminders even when StudyGenie is closed.`);
    } catch (pushError) {
      setError(pushError.response?.data?.message || pushError.message || "Could not enable push notifications.");
    } finally {
      setEnablingPush(false);
    }
  };

  const removeDevice = async (deviceId) => {
    try {
      await api.delete(`/notifications/devices/${deviceId}`);
      setDevices((prev) => prev.filter((item) => item.id !== deviceId));
      setNotice("Device removed from push notifications.");
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not remove device.");
    }
  };

  const savePrefs = async (nextPartial) => {
    const previous = prefs;
    const optimistic = {
      ...prefs,
      ...nextPartial,
      slots: nextPartial.slots ? { ...prefs.slots, ...nextPartial.slots } : prefs.slots,
    };
    setPrefs(optimistic);
    setError("");
    try {
      const { data } = await api.put("/notifications/preferences", nextPartial);
      if (data.preferences) setPrefs(data.preferences);
      setNotice("Notification preferences saved.");
      // Refresh server-calculated next reminder countdown for updated timezone/slots.
      api.get("/notifications/status").then((res) => {
        if ("nextReminder" in (res.data || {})) setNextReminder(res.data.nextReminder || null);
      }).catch(() => {});
    } catch (requestError) {
      setPrefs(previous);
      setError(requestError.response?.data?.message || "Could not save preferences.");
    }
  };

  const markRead = async (notif) => {
    if (notif.isRead) return;
    try {
      await api.put(`/notifications/${notif._id}/read`);
      setItems((prev) => prev.map((item) => (item._id === notif._id ? { ...item, isRead: true } : item)));
      setUnreadCount((c) => Math.max(0, c - 1));
      emitRefresh();
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not update notification.");
    }
  };

  const markAllRead = async () => {
    setBusy(true);
    try {
      await api.put("/notifications/read-all");
      setItems((prev) => prev.map((item) => ({ ...item, isRead: true })));
      setUnreadCount(0);
      setNotice("All notifications marked as read.");
      emitRefresh();
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not mark notifications read.");
    } finally {
      setBusy(false);
    }
  };

  const remove = async (notif) => {
    try {
      await api.delete(`/notifications/${notif._id}`);
      setItems((prev) => prev.filter((item) => item._id !== notif._id));
      if (!notif.isRead) setUnreadCount((c) => Math.max(0, c - 1));
      emitRefresh();
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not delete notification.");
    }
  };

  const sendTest = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const { data } = await api.post("/notifications/test-push", { category: testTemplate });
      const notif = data.notification;
      if (notif) {
        setItems((prev) => [notif, ...prev]);
        setUnreadCount((c) => c + 1);
        emitRefresh();
        const status = notif.deliveryStatus;
        const lastErr = notif.pushStats?.lastError || "";
        if (status === "sent" || status === "partial") {
          setTestCooldown(15);
          setNotice(
            prefs.pushStyle === "clean"
              ? "Clean alert sent via Firebase! (StudyGenie AI + short status text in your phone shade, full banner inside the app.)"
              : "Rich banner push sent via Firebase! Check your notification shade."
          );
        } else if (status === "no_devices") {
          setNotice("Saved in-app! Tap 'Enable Background Push' above to receive it on your phone even when closed.");
        } else if (status === "unconfigured") {
          setError("Server FCM is not configured yet. Add FIREBASE_SERVICE_ACCOUNT_JSON (from studygenie-ai-d11b0) in Vercel Environment Variables and redeploy.");
        } else {
          setError(`Push delivery failed: ${lastErr || "Unknown FCM error"}. Check that FIREBASE_SERVICE_ACCOUNT_JSON is from studygenie-ai-d11b0 and refresh this device.`);
        }
      }
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not send test push notification.");
    } finally {
      setBusy(false);
    }
  };

  const unreadLabel = useMemo(() => (unreadCount > 0 ? `${unreadCount} unread` : "All caught up"), [unreadCount]);
  const activeTemplate = useMemo(
    () => templates.find((t) => t.key === testTemplate) || templates[0] || DEFAULT_TEMPLATES[3],
    [templates, testTemplate]
  );

  return (
    <section className="mx-auto max-w-4xl space-y-6 pb-10">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[.22em] text-[#65ff45]">Real-Time Background Push</p>
          <h1 className="mt-2 flex items-center gap-3 text-3xl font-bold text-white">
            <Bell className="text-[#65ff45]" /> NOTIFICATIONS
          </h1>
          <p className="mt-1.5 text-sm text-zinc-400">
            Get real mobile alerts like WhatsApp &amp; YouTube even when the site is closed — plus {sloganCount}+ rotating study buddy slogans.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full border border-[#39ff14]/30 bg-[#39ff14]/10 px-3 py-1.5 text-xs font-semibold text-[#65ff45]">
            {unreadLabel}
          </span>
          {unreadCount > 0 && (
            <button
              type="button"
              disabled={busy}
              onClick={markAllRead}
              className="inline-flex items-center gap-1.5 rounded-xl border border-white/15 px-3 py-2 text-xs font-medium text-zinc-200 transition hover:border-[#39ff14]/40 hover:text-[#65ff45] disabled:opacity-50"
            >
              <CheckCheck size={14} /> Mark all read
            </button>
          )}
        </div>
      </header>

      {error && (
        <div role="alert" className="flex items-center justify-between gap-3 rounded-xl border border-red-400/30 bg-red-500/10 p-4 text-sm text-red-200">
          <span>{error}</span>
          <button type="button" onClick={load} className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-red-300/30 px-3 py-1.5 text-xs">
            <RefreshCw size={13} /> Retry
          </button>
        </div>
      )}
      {notice && (
        <p role="status" className="rounded-xl border border-[#39ff14]/30 bg-[#39ff14]/10 px-4 py-3 text-xs leading-5 text-[#b8ffad]">
          {notice}
        </p>
      )}

      {/* Real Device Push Activation Card */}
      <section className="rounded-2xl border border-[#39ff14]/35 bg-[radial-gradient(circle_at_95%_0%,rgba(57,255,20,.14),transparent_42%),#0d1110] p-5 sm:p-6">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2 text-[#65ff45]">
              <BellRing size={18} />
              <h2 className="text-sm font-semibold uppercase tracking-[.16em]">Phone &amp; Desktop Push Alerts</h2>
              {nextReminder && (
                <span className="inline-flex items-center gap-1 rounded-full border border-[#39ff14]/35 bg-[#39ff14]/10 px-2.5 py-0.5 text-[10px] font-semibold tracking-normal text-[#b8ffad]">
                  <Clock3 size={11} className="text-[#65ff45]" />
                  Next: {nextReminder.label}{nextReminder.isTomorrow ? " (Tomorrow)" : ""} · {formatCountdown(nextReminder.scheduledAt, nextReminder.inMinutes, clockNow)}
                </span>
              )}
            </div>
            <p className="mt-2 max-w-xl text-xs leading-5 text-zinc-300">
              Rich banner push alerts with quick-action buttons at <b>6 AM, 12 PM, 3 PM &amp; 6 PM</b> ({prefs.timezone}) plus instant alerts when your PDFs, notes, quizzes, or flashcards finish — even while you watch YouTube or close Chrome.
            </p>
          </div>
          <div className="flex shrink-0 flex-wrap gap-2">
            <button
              type="button"
              disabled={enablingPush}
              onClick={enablePush}
              className="inline-flex items-center gap-2 rounded-xl bg-[#39ff14] px-4 py-2.5 text-xs font-bold text-[#071006] transition hover:brightness-110 disabled:opacity-60"
            >
              {enablingPush ? <RefreshCw size={14} className="animate-spin" /> : <BellRing size={14} />}
              {support.permission === "granted" && devices.length > 0 ? "Refresh This Device" : "Enable Background Push"}
            </button>
            <button
              type="button"
              disabled={busy || testCooldown > 0}
              onClick={sendTest}
              className="inline-flex items-center gap-2 rounded-xl border border-[#39ff14]/40 bg-[#39ff14]/10 px-3.5 py-2.5 text-xs font-semibold text-[#b8ffad] transition hover:bg-[#39ff14]/20 disabled:opacity-50"
            >
              <Sparkles size={14} className="text-[#65ff45]" />
              {testCooldown > 0 ? `Wait ${testCooldown}s` : "Send Test Push"}
            </button>
          </div>
        </div>

        {/* Rich Template Selector & Preview */}
        <div className="mt-4 rounded-xl border border-white/10 bg-black/35 p-3">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex flex-wrap gap-1.5">
              {templates.map((tpl) => {
                const selected = tpl.key === testTemplate;
                return (
                  <button
                    key={tpl.key}
                    type="button"
                    onClick={() => setTestTemplate(tpl.key)}
                    className={`rounded-lg border px-2.5 py-1.5 text-[11px] font-medium transition ${
                      selected
                        ? "border-[#39ff14]/60 bg-[#39ff14]/15 text-[#b8ffad]"
                        : "border-white/10 bg-white/[.03] text-zinc-400 hover:border-white/25 hover:text-zinc-200"
                    }`}
                  >
                    {tpl.label}
                  </button>
                );
              })}
            </div>
            <span className="text-[10px] text-zinc-500">Pick a template, then tap <b className="text-zinc-300">Send Test Push</b></span>
          </div>
          {activeTemplate?.banner && (
            <div className="mt-3 overflow-hidden rounded-xl border border-white/10 bg-[#090d0c]">
              <img
                src={activeTemplate.banner}
                alt={`${activeTemplate.label} notification banner preview`}
                className="h-28 w-full object-cover sm:h-36"
              />
            </div>
          )}
        </div>

        {/* Helpful setup guidance when needed */}
        {support.permission === "denied" && (
          <p className="mt-3 flex items-start gap-2 rounded-xl border border-red-400/35 bg-red-500/10 p-3 text-xs leading-5 text-red-100">
            <AlertTriangle size={15} className="mt-0.5 shrink-0 text-red-300" />
            <span>
              <b>Chrome blocked notifications for this site.</b> Tap the icon next to the address bar → <b>Permissions</b> → <b>Notifications</b> → <b>Allow</b>, then tap <b>Enable Background Push</b> again. (Also check <b>Chrome → Settings → Safety Check</b>.)
            </span>
          </p>
        )}
        {support.needsIOSInstall && (
          <p className="mt-3 flex items-start gap-2 rounded-xl border border-sky-400/25 bg-sky-400/10 p-3 text-xs text-sky-100">
            <Smartphone size={15} className="mt-0.5 shrink-0" />
            <span>
              <b>iPhone / iPad step:</b> Tap <b>Share</b> → <b>Add to Home Screen</b>, open StudyGenie AI from your Home Screen icon, then tap <b>Enable Background Push</b>.
            </span>
          </p>
        )}
        {(!pushConfigured || !support.vapidConfigured || (firebaseProjectId && firebaseProjectId !== "studygenie-ai-d11b0")) && (
          <div className="mt-3 flex items-start gap-2 rounded-xl border border-amber-400/25 bg-amber-400/10 p-3 text-xs leading-5 text-amber-100">
            <AlertTriangle size={15} className="mt-0.5 shrink-0 text-amber-300" />
            <span>
              {!support.vapidConfigured && "Add VITE_FIREBASE_VAPID_KEY in Vercel Environment Variables (Firebase → Project Settings → Cloud Messaging → Web Push certificates). "}
              {!pushConfigured && "Add FIREBASE_SERVICE_ACCOUNT_JSON (from studygenie-ai-d11b0) in Vercel Environment Variables and redeploy. "}
              {firebaseProjectId && firebaseProjectId !== "studygenie-ai-d11b0" && `Firebase project mismatch: backend uses "${firebaseProjectId}" instead of "studygenie-ai-d11b0". Replace FIREBASE_SERVICE_ACCOUNT_JSON with the key from studygenie-ai-d11b0 and redeploy.`}
            </span>
          </div>
        )}

        {/* Live Push Readiness Strip */}
        <div className="mt-4 flex flex-wrap gap-2 text-[11px]">
          <span className={`rounded-full border px-2.5 py-1 ${support.permission === "granted" ? "border-[#39ff14]/35 bg-[#39ff14]/10 text-[#65ff45]" : "border-white/10 bg-black/30 text-zinc-400"}`}>
            Browser: {support.permission}
          </span>
          <span className={`rounded-full border px-2.5 py-1 ${devices.length > 0 ? "border-[#39ff14]/35 bg-[#39ff14]/10 text-[#65ff45]" : "border-amber-400/30 bg-amber-400/10 text-amber-200"}`}>
            Devices: {devices.length}
          </span>
          <span className={`rounded-full border px-2.5 py-1 ${support.vapidConfigured ? "border-[#39ff14]/35 bg-[#39ff14]/10 text-[#65ff45]" : "border-red-400/35 bg-red-500/10 text-red-200"}`}>
            VAPID: {support.vapidConfigured ? "OK" : "Missing"}
          </span>
          <span className={`rounded-full border px-2.5 py-1 ${pushConfigured && (!firebaseProjectId || firebaseProjectId === "studygenie-ai-d11b0") ? "border-[#39ff14]/35 bg-[#39ff14]/10 text-[#65ff45]" : "border-red-400/35 bg-red-500/10 text-red-200"}`}>
            Server FCM: {pushConfigured ? (firebaseProjectId || "OK") : "Not set"}
          </span>
        </div>

        {/* Registered Devices */}
        {devices.length > 0 && (
          <div className="mt-4 border-t border-white/10 pt-4">
            <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
              Registered Devices ({devices.length})
            </p>
            <div className="grid gap-2 sm:grid-cols-2">
              {devices.map((device) => (
                <div key={device.id} className="flex items-center justify-between gap-2 rounded-xl border border-white/10 bg-black/30 px-3 py-2.5 text-xs">
                  <div className="flex min-w-0 items-center gap-2.5">
                    <Smartphone size={15} className="shrink-0 text-[#65ff45]" />
                    <div className="min-w-0">
                      <p className="truncate font-medium text-white">{device.deviceLabel}</p>
                      <p className="truncate text-[10px] text-zinc-500">
                        {device.timezone} · {device.tokenPreview}
                      </p>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => removeDevice(device.id)}
                    aria-label={`Remove ${device.deviceLabel}`}
                    className="rounded-lg p-1.5 text-zinc-500 transition hover:bg-red-500/10 hover:text-red-300"
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
      </section>

      {/* Daily Schedule & Preferences */}
      <section className="rounded-2xl border border-white/10 bg-[#0d1110] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-[#65ff45]">
            <Clock3 size={18} />
            <h2 className="text-sm font-semibold uppercase tracking-[.16em]">Daily Reminder Times</h2>
          </div>
          <label className="inline-flex items-center gap-2 text-xs text-zinc-300">
            <Globe size={14} className="text-[#65ff45]" />
            <select
              value={prefs.timezone}
              onChange={(e) => savePrefs({ timezone: e.target.value })}
              aria-label="Notification timezone"
              className="rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 text-xs text-white outline-none focus:border-[#39ff14]/50"
            >
              {timezones.map((tz) => (
                <option key={tz} value={tz}>
                  {tz}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <label className="flex cursor-pointer items-center justify-between gap-3 rounded-xl border border-white/10 bg-black/30 p-3.5">
            <div>
              <p className="text-sm font-medium text-white">Daily Study Reminders</p>
              <p className="text-xs text-zinc-400">Master toggle for all 4 daily slots</p>
            </div>
            <input
              type="checkbox"
              checked={prefs.dailyReminders}
              onChange={() => savePrefs({ dailyReminders: !prefs.dailyReminders })}
              className="h-4 w-4 accent-[#39ff14]"
            />
          </label>
          <label className="flex cursor-pointer items-center justify-between gap-3 rounded-xl border border-white/10 bg-black/30 p-3.5">
            <div>
              <p className="text-sm font-medium text-white">Material Prepared Alerts</p>
              <p className="text-xs text-zinc-400">PDFs, Notes, Q&amp;A, Quizzes &amp; Flashcards</p>
            </div>
            <input
              type="checkbox"
              checked={prefs.materialReady}
              onChange={() => savePrefs({ materialReady: !prefs.materialReady })}
              className="h-4 w-4 accent-[#39ff14]"
            />
          </label>
        </div>

        {/* Phone Shade Delivery Style (Clean by default to avoid Chrome spam warnings) */}
        <div className="rounded-xl border border-white/10 bg-black/25 p-3.5">
          <p className="text-xs font-semibold text-white">Phone Notification Style</p>
          <p className="mt-0.5 text-[11px] text-zinc-400">
            Rich banners &amp; action buttons always appear inside the app. Choose how alerts appear in your phone notification shade:
          </p>
          <div className="mt-2.5 grid gap-2 sm:grid-cols-2">
            {[
              [
                "clean",
                "Clean & Spam-Safe (Recommended)",
                "Calendar/WhatsApp style: StudyGenie AI + calm factual status. No promo banners or buttons in the shade.",
              ],
              [
                "rich",
                "Rich Banner in Shade",
                "Shows hero banner + 2 quick-action buttons directly in the shade (best on custom domains).",
              ],
            ].map(([mode, title, desc]) => {
              const active = prefs.pushStyle === mode;
              return (
                <button
                  key={mode}
                  type="button"
                  onClick={() => savePrefs({ pushStyle: mode })}
                  className={`rounded-xl border p-3 text-left transition ${
                    active
                      ? "border-[#39ff14]/55 bg-[#39ff14]/10 text-white"
                      : "border-white/10 bg-black/30 text-zinc-400 hover:border-white/25"
                  }`}
                >
                  <p className={`text-xs font-semibold ${active ? "text-[#b8ffad]" : "text-zinc-200"}`}>{title}</p>
                  <p className="mt-1 text-[11px] leading-4 text-zinc-400">{desc}</p>
                </button>
              );
            })}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          {schedule.map((slot) => {
            const enabled = prefs.dailyReminders && prefs.slots?.[slot.code] !== false;
            return (
              <button
                key={slot.code}
                type="button"
                disabled={!prefs.dailyReminders}
                onClick={() => savePrefs({ slots: { [slot.code]: !(prefs.slots?.[slot.code] !== false) } })}
                className={`rounded-xl border p-3 text-left transition disabled:opacity-40 ${
                  enabled
                    ? "border-[#39ff14]/45 bg-[#39ff14]/10 text-white"
                    : "border-white/10 bg-black/25 text-zinc-500"
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className={`text-sm font-bold ${enabled ? "text-[#65ff45]" : "text-zinc-400"}`}>{slot.label}</span>
                  <span className={`h-2.5 w-2.5 rounded-full ${enabled ? "bg-[#39ff14]" : "bg-zinc-700"}`} />
                </div>
                <p className="mt-1 text-[11px] leading-4 text-zinc-400">{slot.description}</p>
              </button>
            );
          })}
        </div>
      </section>

      {/* Filter Pills */}
      <div className="flex flex-wrap items-center gap-2">
        {FILTERS.map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setFilter(key)}
            className={`rounded-full border px-3.5 py-1.5 text-xs font-medium transition ${
              filter === key
                ? "border-[#39ff14] bg-[#39ff14] font-semibold text-[#071006]"
                : "border-white/10 bg-white/[.03] text-zinc-300 hover:border-white/25"
            }`}
          >
            {label}
          </button>
        ))}
        <button
          type="button"
          onClick={load}
          aria-label="Refresh notifications"
          className="ml-auto grid h-8 w-8 place-items-center rounded-lg border border-white/10 text-zinc-400 hover:text-[#65ff45]"
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
        </button>
      </div>

      {/* History List */}
      {loading ? (
        <div className="space-y-3">
          {[0, 1, 2].map((n) => (
            <div key={n} className="h-24 animate-pulse rounded-2xl border border-white/10 bg-white/[.04]" />
          ))}
        </div>
      ) : items.length ? (
        <div className="space-y-4">
          {items.map((notif) => {
            const isMaterial = notif.type === "material_ready";
            const Icon = isMaterial ? FileCheck2 : Flame;
            const badge = statusBadge(notif.deliveryStatus);
            const accent = notif.accent || (isMaterial ? "#38bdf8" : "#39ff14");
            const actions = Array.isArray(notif.actions) ? notif.actions.slice(0, 2) : [];
            return (
              <article
                key={notif._id}
                onClick={() => markRead(notif)}
                className={`overflow-hidden rounded-2xl border transition ${
                  notif.isRead
                    ? "border-white/10 bg-[#0d1110]"
                    : "border-[#39ff14]/45 bg-[#39ff14]/[.06] shadow-[0_0_24px_rgba(57,255,20,.08)]"
                }`}
              >
                {notif.image && (
                  <div className="relative h-32 w-full overflow-hidden border-b border-white/10 bg-black sm:h-40">
                    <img
                      src={notif.image}
                      alt={notif.badgeLabel || notif.title}
                      loading="lazy"
                      className="h-full w-full object-cover"
                    />
                    <div className="absolute inset-0 bg-gradient-to-t from-[#0d1110]/90 via-transparent to-transparent" />
                    <div className="absolute bottom-2.5 left-3 right-3 flex items-center justify-between gap-2">
                      {notif.badgeLabel && (
                        <span
                          className="rounded-full border px-2.5 py-0.5 text-[10px] font-semibold backdrop-blur-md"
                          style={{
                            borderColor: `${accent}66`,
                            backgroundColor: "rgba(9, 13, 12, 0.78)",
                            color: accent,
                          }}
                        >
                          {notif.badgeLabel}
                        </span>
                      )}
                      <span className="rounded-full bg-black/70 px-2 py-0.5 text-[10px] text-zinc-300 backdrop-blur-md">
                        {formatTimeAgo(notif.createdAt)}
                      </span>
                    </div>
                  </div>
                )}

                <div className="p-4">
                  <div className="flex items-start gap-3">
                    <span
                      className="mt-0.5 grid h-10 w-10 shrink-0 place-items-center rounded-xl border"
                      style={{
                        borderColor: `${accent}55`,
                        backgroundColor: `${accent}18`,
                        color: accent,
                      }}
                    >
                      <Icon size={18} />
                    </span>

                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-sm font-semibold text-white">{notif.title}</h3>
                        {!notif.isRead && <span className="h-2 w-2 rounded-full bg-[#39ff14]" aria-label="Unread" />}
                        {!notif.image && (
                          <span className="ml-auto text-[11px] text-zinc-500">{formatTimeAgo(notif.createdAt)}</span>
                        )}
                      </div>
                      <p className="mt-1 text-xs leading-5 text-zinc-300">{notif.message}</p>
                      {notif.pushStats?.lastError && (
                        <p className="mt-1.5 rounded-lg border border-red-400/20 bg-red-500/10 px-2.5 py-1 text-[11px] text-red-200">
                          {notif.pushStats.lastError}
                        </p>
                      )}

                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${badge.cls}`}>
                          {badge.text}
                        </span>
                        {actions.length > 0 ? (
                          actions.map((act, idx) => (
                            <Link
                              key={`${notif._id}-${act.action}-${idx}`}
                              to={act.route || notif.route || "/planner"}
                              onClick={(e) => {
                                e.stopPropagation();
                                markRead(notif);
                              }}
                              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                                idx === 0
                                  ? "bg-[#39ff14] text-[#071006] hover:brightness-110"
                                  : "border border-white/15 bg-white/[.03] text-zinc-200 hover:border-[#39ff14]/45 hover:text-[#65ff45]"
                              }`}
                            >
                              {act.title} <ArrowRight size={12} />
                            </Link>
                          ))
                        ) : (
                          notif.route && (
                            <Link
                              to={notif.route}
                              onClick={(e) => {
                                e.stopPropagation();
                                markRead(notif);
                              }}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-white/15 px-3 py-1 text-xs font-medium text-zinc-200 transition hover:border-[#39ff14]/45 hover:text-[#65ff45]"
                            >
                              Open <ArrowRight size={12} />
                            </Link>
                          )
                        )}
                        {!notif.isRead && (
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              markRead(notif);
                            }}
                            className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs text-zinc-400 hover:text-[#65ff45]"
                          >
                            <Check size={12} /> Mark read
                          </button>
                        )}
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        remove(notif);
                      }}
                      aria-label="Delete notification"
                      className="rounded-lg p-1.5 text-zinc-600 transition hover:bg-red-500/10 hover:text-red-300"
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      ) : (
        <div className="rounded-2xl border border-dashed border-white/15 bg-[#0d1110] p-10 text-center">
          <Bell className="mx-auto text-[#65ff45]" size={32} />
          <h2 className="mt-4 text-lg font-semibold text-white">No notifications here yet</h2>
          <p className="mx-auto mt-2 max-w-md text-xs leading-5 text-zinc-400">
            Tap <b className="text-[#65ff45]">Enable Background Push</b> above, then hit <b className="text-zinc-200">Send Test Push</b> to see a real notification arrive on your device.
          </p>
        </div>
      )}
    </section>
  );
}
