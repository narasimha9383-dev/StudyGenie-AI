import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  Bell,
  BellRing,
  Check,
  CheckCheck,
  Clock3,
  FileCheck2,
  Flame,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { Link } from "react-router-dom";
import api from "../api/axios";

const FILTERS = [
  ["all", "All"],
  ["unread", "Unread"],
  ["material_ready", "Materials"],
  ["focus_reminder", "Focus Reminders"],
];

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

const emitRefresh = () => window.dispatchEvent(new Event("sg-notifications-updated"));

export default function Notifications() {
  const [items, setItems] = useState([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [prefs, setPrefs] = useState({ dailyReminders: true, materialReady: true });
  const [filter, setFilter] = useState("all");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [browserPerm, setBrowserPerm] = useState(
    typeof window !== "undefined" && "Notification" in window ? Notification.permission : "unsupported"
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = {};
      if (filter === "unread") params.unread = "true";
      if (filter === "material_ready" || filter === "focus_reminder") params.type = filter;
      const { data } = await api.get("/notifications", { params });
      setItems(data.notifications || []);
      setUnreadCount(Number(data.unreadCount || 0));
      if (data.preferences) setPrefs(data.preferences);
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

  const markRead = async (notif) => {
    if (notif.isRead) return;
    try {
      await api.put(`/notifications/${notif._id}/read`);
      setItems((prev) =>
        prev.map((item) => (item._id === notif._id ? { ...item, isRead: true } : item))
      );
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

  const togglePref = async (key) => {
    const next = { ...prefs, [key]: !prefs[key] };
    setPrefs(next);
    try {
      const { data } = await api.put("/notifications/preferences", { [key]: next[key] });
      if (data.preferences) setPrefs(data.preferences);
      setNotice("Notification preferences saved.");
    } catch (requestError) {
      setPrefs(prefs);
      setError(requestError.response?.data?.message || "Could not save preferences.");
    }
  };

  const enableBrowserAlerts = async () => {
    if (typeof window === "undefined" || !("Notification" in window)) return;
    try {
      const permission = await Notification.requestPermission();
      setBrowserPerm(permission);
      if (permission === "granted") {
        new Notification("StudyGenie AI", {
          body: "Alerts enabled! You'll get material-ready and focus reminders (6 AM, 12 AM, 6 PM IST).",
          icon: "/icon-192x192.png",
        });
      }
    } catch {
      setBrowserPerm("denied");
    }
  };

  const sendTest = async () => {
    setBusy(true);
    setNotice("");
    try {
      const { data } = await api.post("/notifications/test-reminder");
      if (data.notification) {
        setItems((prev) => [data.notification, ...prev]);
        setUnreadCount((c) => c + 1);
        emitRefresh();
        if (browserPerm === "granted" && "Notification" in window) {
          new Notification(data.notification.title, {
            body: data.notification.message,
            icon: "/icon-192x192.png",
          });
        }
      }
      setNotice("Test Focus on Study reminder created!");
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not send test reminder.");
    } finally {
      setBusy(false);
    }
  };

  const unreadLabel = useMemo(() => (unreadCount > 0 ? `${unreadCount} unread` : "All caught up"), [unreadCount]);

  return (
    <section className="mx-auto max-w-4xl space-y-6 pb-10">
      {/* Header */}
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[.22em] text-[#65ff45]">Alerts &amp; Focus Schedule</p>
          <h1 className="mt-2 flex items-center gap-3 text-3xl font-bold text-white">
            <Bell className="text-[#65ff45]" /> NOTIFICATIONS
          </h1>
          <p className="mt-1.5 text-sm text-zinc-400">
            Instant alerts when your study materials are prepared, plus daily focus reminders at 6:00 AM, 12:00 AM, and 6:00 PM IST.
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
          <button type="button" onClick={load} className="inline-flex items-center gap-1.5 rounded-lg border border-red-300/30 px-3 py-1.5 text-xs">
            <RefreshCw size={13} /> Retry
          </button>
        </div>
      )}
      {notice && (
        <p role="status" className="rounded-xl border border-[#39ff14]/30 bg-[#39ff14]/10 px-4 py-3 text-xs text-[#b8ffad]">
          {notice}
        </p>
      )}

      {/* Daily Focus Reminder Schedule Card */}
      <section className="rounded-2xl border border-[#39ff14]/25 bg-[radial-gradient(circle_at_95%_0%,rgba(57,255,20,.12),transparent_42%),#0d1110] p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-[#65ff45]">
            <Clock3 size={18} />
            <h2 className="text-sm font-semibold uppercase tracking-[.16em]">Daily Focus Schedule (IST)</h2>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px] font-semibold">
            {["6:00 AM", "12:00 AM", "6:00 PM"].map((slot) => (
              <span
                key={slot}
                className={`rounded-full border px-2.5 py-1 ${
                  prefs.dailyReminders
                    ? "border-[#39ff14]/40 bg-[#39ff14]/10 text-[#65ff45]"
                    : "border-white/10 bg-white/[.03] text-zinc-500"
                }`}
              >
                {slot}
              </span>
            ))}
          </div>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          <label className="flex cursor-pointer items-center justify-between gap-3 rounded-xl border border-white/10 bg-black/30 p-3.5">
            <div>
              <p className="text-sm font-medium text-white">Daily Focus Reminders</p>
              <p className="text-xs text-zinc-400">6:00 AM, 12:00 AM &amp; 6:00 PM IST</p>
            </div>
            <input
              type="checkbox"
              checked={Boolean(prefs.dailyReminders)}
              onChange={() => togglePref("dailyReminders")}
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
              checked={Boolean(prefs.materialReady)}
              onChange={() => togglePref("materialReady")}
              className="h-4 w-4 accent-[#39ff14]"
            />
          </label>
        </div>

        <div className="mt-4 flex flex-wrap gap-2">
          {browserPerm !== "unsupported" && browserPerm !== "granted" && (
            <button
              type="button"
              onClick={enableBrowserAlerts}
              className="inline-flex items-center gap-2 rounded-xl bg-[#39ff14] px-4 py-2 text-xs font-bold text-[#071006]"
            >
              <BellRing size={14} /> Enable Phone / Browser Alerts
            </button>
          )}
          {browserPerm === "granted" && (
            <span className="inline-flex items-center gap-1.5 rounded-xl border border-[#39ff14]/30 bg-[#39ff14]/10 px-3 py-2 text-xs font-medium text-[#65ff45]">
              <Check size={14} /> Browser alerts enabled
            </span>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={sendTest}
            className="inline-flex items-center gap-2 rounded-xl border border-white/15 px-3.5 py-2 text-xs font-medium text-zinc-200 transition hover:border-[#39ff14]/45 hover:text-[#65ff45] disabled:opacity-50"
          >
            <Flame size={14} className="text-[#65ff45]" /> Send test reminder
          </button>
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

      {/* Notification List */}
      {loading ? (
        <div className="space-y-3">
          {[0, 1, 2].map((n) => (
            <div key={n} className="h-24 animate-pulse rounded-2xl border border-white/10 bg-white/[.04]" />
          ))}
        </div>
      ) : items.length ? (
        <div className="space-y-3">
          {items.map((notif) => {
            const isMaterial = notif.type === "material_ready";
            const Icon = isMaterial ? FileCheck2 : Flame;
            return (
              <article
                key={notif._id}
                onClick={() => markRead(notif)}
                className={`rounded-2xl border p-4 transition ${
                  notif.isRead
                    ? "border-white/10 bg-[#0d1110]"
                    : "border-[#39ff14]/40 bg-[#39ff14]/[.06] shadow-[0_0_20px_rgba(57,255,20,.06)]"
                }`}
              >
                <div className="flex items-start gap-3">
                  <span
                    className={`mt-0.5 grid h-10 w-10 shrink-0 place-items-center rounded-xl border ${
                      isMaterial
                        ? "border-sky-400/30 bg-sky-400/10 text-sky-300"
                        : "border-[#39ff14]/35 bg-[#39ff14]/10 text-[#65ff45]"
                    }`}
                  >
                    <Icon size={18} />
                  </span>

                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-sm font-semibold text-white">{notif.title}</h3>
                      {!notif.isRead && <span className="h-2 w-2 rounded-full bg-[#39ff14]" aria-label="Unread" />}
                      <span className="ml-auto text-[11px] text-zinc-500">{formatTimeAgo(notif.createdAt)}</span>
                    </div>
                    <p className="mt-1 text-xs leading-5 text-zinc-300">{notif.message}</p>

                    <div className="mt-3 flex flex-wrap items-center gap-2">
                      {notif.route && (
                        <Link
                          to={notif.route}
                          onClick={(e) => {
                            e.stopPropagation();
                            markRead(notif);
                          }}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-white/15 px-3 py-1.5 text-xs font-medium text-zinc-200 transition hover:border-[#39ff14]/45 hover:text-[#65ff45]"
                        >
                          Open <ArrowRight size={12} />
                        </Link>
                      )}
                      {!notif.isRead && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            markRead(notif);
                          }}
                          className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs text-zinc-400 hover:text-[#65ff45]"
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
              </article>
            );
          })}
        </div>
      ) : (
        <div className="rounded-2xl border border-dashed border-white/15 bg-[#0d1110] p-10 text-center">
          <Bell className="mx-auto text-[#65ff45]" size={32} />
          <h2 className="mt-4 text-lg font-semibold text-white">No notifications here yet</h2>
          <p className="mx-auto mt-2 max-w-md text-xs leading-5 text-zinc-400">
            Upload a PDF or generate Notes/Quiz to get a material-ready alert, or tap <b className="text-zinc-200">Send test reminder</b> above.
          </p>
        </div>
      )}
    </section>
  );
}
