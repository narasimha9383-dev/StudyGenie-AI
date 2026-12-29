import { useCallback, useContext, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Bell, Menu, Search, Sparkles, UserCircle } from "lucide-react";
import api from "../../api/axios";
import { AuthContext } from "../../context/AuthContext";
import { showLocalNotification, subscribeForegroundMessages, syncExistingPushToken } from "../../firebase/messaging";

export default function Navbar({ sidebarOpen = false, onOpenSidebar = () => {} }) {
  const navigate = useNavigate();
  const { user } = useContext(AuthContext);
  const [unreadCount, setUnreadCount] = useState(0);
  const lastNotifIdRef = useRef("");

  const fetchUnread = useCallback(async () => {
    if (!user) return;
    try {
      const { data } = await api.get("/notifications/unread-count");
      setUnreadCount(Number(data.unreadCount || 0));
      const latest = data.latestUnread;
      if (latest && latest._id && latest._id !== lastNotifIdRef.current) {
        lastNotifIdRef.current = latest._id;
      }
    } catch {
      // Non-blocking badge fetch
    }
  }, [user]);

  useEffect(() => {
    fetchUnread();
    if (user) syncExistingPushToken();

    let unsub = () => {};
    let active = true;
    subscribeForegroundMessages((payload) => {
      if (!active) return;
      fetchUnread();
      const title = payload?.notification?.title || payload?.data?.title || "StudyGenie AI";
      const body = payload?.notification?.body || payload?.data?.body || "";
      const route = payload?.data?.route || "/notifications";
      const tag = payload?.data?.tag || (payload?.data?.notificationId ? `sg-${payload.data.notificationId}` : "");
      const image = payload?.notification?.image || payload?.data?.image || "";
      let actions = [];
      let actionRoutes = {};
      let vibrate = null;
      try {
        if (payload?.data?.actions) actions = JSON.parse(payload.data.actions);
      } catch {
        actions = [];
      }
      try {
        if (payload?.data?.actionRoutes) actionRoutes = JSON.parse(payload.data.actionRoutes);
      } catch {
        actionRoutes = {};
      }
      try {
        if (payload?.data?.vibrate) vibrate = JSON.parse(payload.data.vibrate);
      } catch {
        vibrate = null;
      }
      if (body) {
        showLocalNotification({ title, body, route, tag, image, actions, actionRoutes, vibrate });
      }
    }).then((fn) => {
      if (active) unsub = fn;
      else fn?.();
    });

    const timer = setInterval(fetchUnread, 60000);
    window.addEventListener("sg-notifications-updated", fetchUnread);
    return () => {
      active = false;
      unsub?.();
      clearInterval(timer);
      window.removeEventListener("sg-notifications-updated", fetchUnread);
    };
  }, [fetchUnread, user]);

  return (
    <header className="sticky top-0 z-30 border-b border-white/10 bg-[#0b0b0d]/80 backdrop-blur-xl">
      <div className="mx-auto flex max-w-7xl items-center gap-3 px-4 py-4 sm:px-6 lg:px-8">
        {!sidebarOpen && (
          <button
            type="button"
            onClick={onOpenSidebar}
            aria-expanded={sidebarOpen}
            aria-controls="app-navigation"
            aria-label="Open sidebar"
            className="grid h-10 w-10 shrink-0 place-items-center rounded-xl border border-[#39ff14]/35 bg-[#101713] text-[#65ff45] shadow-[0_0_16px_rgba(57,255,20,.14)] transition hover:border-[#39ff14] hover:bg-[#39ff14]/10"
          >
            <Menu size={20} strokeWidth={2.4} />
          </button>
        )}
        <label className="flex max-w-xl flex-1 items-center gap-3 rounded-xl border border-white/10 bg-white/[.035] px-4 py-2.5 text-zinc-400 transition focus-within:border-[#39ff14]/50">
          <Search size={17} />
          <input
            className="w-full border-0 bg-transparent p-0 text-sm text-white outline-none placeholder:text-zinc-500"
            placeholder="Search notes, PDFs, and study resources"
          />
        </label>
        <div className="ml-auto flex items-center gap-2">
          <button
            type="button"
            onClick={() => navigate("/notifications")}
            className="neon-focus relative grid h-10 w-10 place-items-center rounded-xl border border-white/10 bg-white/[.035] text-zinc-300 transition hover:border-[#39ff14]/40 hover:text-[#65ff45]"
            aria-label={`Notifications${unreadCount > 0 ? ` (${unreadCount} unread)` : ""}`}
          >
            <Bell size={18} />
            {unreadCount > 0 && (
              <span className="absolute -right-1 -top-1 grid min-w-[18px] place-items-center rounded-full bg-[#39ff14] px-1 text-[10px] font-bold leading-[18px] text-[#071006]">
                {unreadCount > 9 ? "9+" : unreadCount}
              </span>
            )}
          </button>
          <button
            type="button"
            onClick={() => navigate("/upload")}
            className="hidden items-center gap-2 rounded-xl bg-[#39ff14] px-3 py-2 text-xs font-bold text-[#071006] sm:flex"
          >
            <Sparkles size={15} />
            Quick add
          </button>
          <button
            type="button"
            onClick={() => navigate("/profile")}
            className="flex items-center gap-2 rounded-xl border border-white/10 bg-white/[.035] px-2.5 py-2 text-left"
          >
            <UserCircle className="text-[#65ff45]" size={22} />
            <span className="hidden sm:block">
              <b className="block text-sm leading-none text-white">{user?.name || "Profile"}</b>
              <small className="text-[10px] text-[#65ff45]">Study workspace</small>
            </span>
          </button>
        </div>
      </div>
    </header>
  );
}
