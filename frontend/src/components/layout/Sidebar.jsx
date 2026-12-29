import { useContext } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { BarChart3, BookOpen, Bot, Brain, CalendarDays, FileUp, GraduationCap, Layers3, Mail, Settings, Trophy, UserRound, X } from "lucide-react";
import { AuthContext } from "../../context/AuthContext";

const navItems = [
  ["Dashboard", "/dashboard", BarChart3],
  ["My Library", "/library", BookOpen],
  ["Upload PDF", "/upload", FileUp],
  ["AI Tutor", "/chatbot", Bot],
  ["Notes History", "/notes", Brain],
  ["Flashcards", "/flashcards", Layers3],
  ["Quiz Generator", "/quiz", GraduationCap],
  ["Study Planner", "/planner", CalendarDays],
  ["Analytics", "/analytics", BarChart3],
  ["Community", "/leaderboard", Trophy],
  ["Profile", "/profile", UserRound],
  ["Settings", "/settings", Settings],
];

export default function Sidebar({ open = false, onClose = () => {} }) {
  const navigate = useNavigate();
  const location = useLocation();
  const { logout, user } = useContext(AuthContext);
  const items = user?.role === "admin" ? [...navItems, ["Email Providers", "/admin/email", Mail]] : navItems;
  const go = (to) => {
    navigate(to);
    onClose();
  };

  return (
    <>
      <aside
        id="app-navigation"
        aria-hidden={!open}
        className={`fixed inset-y-0 left-0 z-50 flex w-[min(272px,85vw)] flex-col border-r border-white/10 bg-[#0c1010]/95 px-4 py-5 shadow-2xl backdrop-blur-xl transition-transform duration-300 ${
          open ? "translate-x-0" : "pointer-events-none -translate-x-full"
        }`}
      >
        <div className="flex items-center justify-between gap-2">
          <button type="button" onClick={() => go("/dashboard")} className="flex items-center gap-3 text-left">
            <img
              src="/logo.png"
              alt="StudyGenie AI logo"
              className="h-11 w-11 rounded-2xl border border-[#39ff14]/35 object-cover shadow-[0_0_20px_rgba(57,255,20,.25)]"
            />
            <span>
              <strong className="block text-base tracking-tight text-white">
                StudyGenie <i className="not-italic text-[#65ff45]">AI</i>
              </strong>
              <small className="text-[10px] text-[#65ff45]">Your AI Study Companion</small>
            </span>
          </button>
          <button
            type="button"
            onClick={onClose}
            className="grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-white/10 bg-white/[.04] text-zinc-300 transition hover:border-[#39ff14]/50 hover:text-[#65ff45]"
            aria-label="Close sidebar"
          >
            <X size={18} />
          </button>
        </div>

        <nav className="mt-8 flex-1 space-y-1 overflow-y-auto">
          {items.map(([label, to, Icon]) => {
            const active = location.pathname === to;
            return (
              <button
                type="button"
                key={`${label}-${to}`}
                onClick={() => go(to)}
                className={`flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm font-medium transition ${
                  active
                    ? "bg-[#39ff14] text-[#071006] shadow-[0_0_24px_rgba(57,255,20,.2)]"
                    : "text-zinc-300 hover:bg-white/5 hover:text-[#65ff45]"
                }`}
              >
                <Icon size={18} />
                <span>{label}</span>
              </button>
            );
          })}
        </nav>

        <div className="neon-card rounded-2xl p-4">
          <p className="text-xs font-semibold text-[#65ff45]">{user?.name || "Study workspace"}</p>
          <p className="mt-1 text-xs leading-5 text-zinc-400">Create focused study resources from your private materials.</p>
          <button
            type="button"
            onClick={() => go("/upload")}
            className="mt-3 w-full rounded-lg bg-[#39ff14] px-3 py-2 text-xs font-bold text-[#071006]"
          >
            Upload material
          </button>
        </div>

        <button
          type="button"
          onClick={() => {
            onClose();
            logout();
            navigate("/login");
          }}
          className="mt-3 rounded-xl px-3 py-2 text-left text-sm text-zinc-400 transition hover:bg-white/5 hover:text-white"
        >
          Sign out
        </button>
      </aside>

      {open && (
        <button
          type="button"
          aria-label="Close sidebar overlay"
          onClick={onClose}
          className="fixed inset-0 z-40 bg-black/60 backdrop-blur-[1px]"
        />
      )}
    </>
  );
}
