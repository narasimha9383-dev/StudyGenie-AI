import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Bot,
  Brain,
  CalendarDays,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock3,
  Flame,
  GraduationCap,
  Layers3,
  Plus,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Target,
  Trash2,
  X,
} from "lucide-react";
import { Link } from "react-router-dom";
import api from "../api/axios";

const today = new Date();
const isoDate = (date) => date.toISOString().slice(0, 10);
const dateText = (date) =>
  new Date(`${date}T12:00:00`).toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });

const emptyForm = {
  title: "",
  subject: "General",
  date: isoDate(today),
  startTime: "09:00",
  duration: 45,
  priority: "medium",
};

const QUICK_PRESETS = [
  {
    label: "Fix weak topics",
    goal: "Focus on my weakest quiz topics and unlearned flashcards over 5 days",
    availableDays: 5,
    dailyStudyTime: 2,
    priority: "weak",
  },
  {
    label: "Exam in 7 days",
    goal: "Complete exam preparation covering all uploaded materials in 7 days, 2 hours per day",
    availableDays: 7,
    dailyStudyTime: 2,
    priority: "weak",
  },
  {
    label: "Weekend cram",
    goal: "Intensive 2-day weekend revision, 4 hours per day with quizzes and flashcards",
    availableDays: 2,
    dailyStudyTime: 4,
    priority: "weak",
  },
  {
    label: "Daily 1h habit",
    goal: "Calm 14-day study habit, 1 hour daily mixing notes, recall, and practice",
    availableDays: 14,
    dailyStudyTime: 1,
    priority: "balanced",
  },
];

const TYPE_META = {
  study: { label: "Study", Icon: BookOpen, route: "/library", action: "Open Library" },
  notes: { label: "Notes", Icon: Brain, route: "/notes", action: "Open Notes" },
  flashcards: { label: "Flashcards", Icon: Layers3, route: "/flashcards", action: "Review Cards" },
  quiz: { label: "Quiz", Icon: GraduationCap, route: "/quiz", action: "Take Quiz" },
  revision: { label: "Revision", Icon: RefreshCw, route: "/notes", action: "Revise Notes" },
  tutor: { label: "AI Tutor", Icon: Bot, route: "/chatbot", action: "Ask AI Tutor" },
};

function Status({ status }) {
  const styles =
    status === "completed"
      ? "bg-[#39ff14]/15 text-[#65ff45]"
      : status === "in_progress"
        ? "bg-sky-400/15 text-sky-200"
        : status === "missed" || status === "skipped"
          ? "bg-red-400/15 text-red-200"
          : "bg-amber-300/10 text-amber-100";
  return (
    <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium capitalize ${styles}`}>
      {String(status || "not_started").replaceAll("_", " ")}
    </span>
  );
}

function Task({ task, onStatus, onDelete, onStart }) {
  const meta = TYPE_META[task.type] || TYPE_META.study;
  const TypeIcon = meta.Icon;
  const primaryResource = Array.isArray(task.resources) ? task.resources[0] : null;
  const actionRoute = primaryResource?.route || meta.route;

  return (
    <article className="rounded-2xl border border-white/10 bg-[#0d1110] p-4 transition hover:border-[#39ff14]/35">
      <div className="flex items-start gap-3">
        <button
          type="button"
          onClick={() => onStatus(task, task.status === "completed" ? "not_started" : "completed")}
          className={`mt-1 grid h-5 w-5 shrink-0 place-items-center rounded-md border transition ${
            task.status === "completed"
              ? "border-[#39ff14] bg-[#39ff14] text-[#071006]"
              : "border-white/20 text-transparent hover:border-[#39ff14]"
          }`}
          aria-label={task.status === "completed" ? "Mark task incomplete" : "Mark task complete"}
        >
          <Check size={14} />
        </button>

        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1 rounded-md border border-[#39ff14]/25 bg-[#39ff14]/10 px-2 py-0.5 text-[11px] font-semibold text-[#65ff45]">
              <TypeIcon size={12} /> {meta.label}
            </span>
            <h3 className={`font-medium ${task.status === "completed" ? "text-zinc-500 line-through" : "text-white"}`}>
              {task.title}
            </h3>
            <Status status={task.status} />
            {task.aiGenerated && (
              <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-white/[.04] px-2 py-0.5 text-[10px] text-zinc-400">
                <Sparkles size={10} className="text-[#65ff45]" /> AI
              </span>
            )}
          </div>

          <p className="mt-1.5 text-xs text-zinc-400">
            {task.subject}
            {task.topic && task.topic.toLowerCase() !== String(task.subject || "").toLowerCase() ? ` · ${task.topic}` : ""}
          </p>

          {task.description && <p className="mt-1.5 text-xs leading-5 text-zinc-400">{task.description}</p>}

          {task.reason && (
            <p className="mt-2 inline-flex items-center gap-1.5 rounded-lg border border-amber-400/20 bg-amber-400/[.06] px-2.5 py-1 text-[11px] text-amber-200/90">
              <Sparkles size={11} className="shrink-0 text-[#65ff45]" />
              <span>{task.reason}</span>
            </p>
          )}

          <div className="mt-3 flex flex-wrap items-center gap-3 text-xs text-zinc-500">
            <span className="inline-flex items-center gap-1">
              <Clock3 size={13} /> {task.startTime} · {task.duration} min
            </span>
            <span className={task.priority === "high" ? "font-medium text-red-300" : task.priority === "low" ? "text-zinc-500" : "text-zinc-400"}>
              {task.priority} priority
            </span>
            {primaryResource?.title && (
              <span className="truncate text-zinc-400">Source: {primaryResource.title}</span>
            )}
          </div>
        </div>

        <button
          type="button"
          onClick={() => onDelete(task)}
          className="rounded-lg p-1.5 text-zinc-600 transition hover:bg-red-500/10 hover:text-red-300"
          aria-label={`Delete ${task.title}`}
        >
          <Trash2 size={15} />
        </button>
      </div>

      {task.status !== "completed" && (
        <div className="mt-4 flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => onStart(task)}
            className="rounded-lg bg-[#39ff14]/15 px-3 py-2 text-xs font-semibold text-[#65ff45] transition hover:bg-[#39ff14]/25"
          >
            Start focus timer
          </button>
          <Link
            to={actionRoute}
            className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-2 text-xs font-medium text-zinc-200 transition hover:border-[#39ff14]/40 hover:text-[#65ff45]"
          >
            {meta.action} <ArrowRight size={13} />
          </Link>
        </div>
      )}
    </article>
  );
}

function TaskModal({ onClose, onSave, initial = emptyForm }) {
  const [form, setForm] = useState(initial);
  const update = (key, value) => setForm((current) => ({ ...current, [key]: value }));
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/75 p-4 backdrop-blur-sm">
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onSave(form);
        }}
        className="w-full max-w-lg rounded-2xl border border-white/10 bg-[#0d1110] p-6"
      >
        <div className="flex items-start justify-between">
          <div>
            <h2 className="text-xl font-semibold text-white">Add custom task</h2>
            <p className="mt-1 text-sm text-zinc-500">Optional — AI handles scheduling automatically above.</p>
          </div>
          <button type="button" onClick={onClose} className="text-zinc-400" aria-label="Close">
            <X size={19} />
          </button>
        </div>
        <div className="mt-5 grid gap-4 sm:grid-cols-2">
          <label className="sm:col-span-2">
            <span className="text-xs text-zinc-500">Task title</span>
            <input
              required
              value={form.title}
              onChange={(event) => update("title", event.target.value)}
              placeholder="Revise normalization examples"
              className="mt-2 w-full rounded-xl border border-white/10 bg-white/[.04] p-3 text-sm text-white outline-none focus:border-[#39ff14]/50"
            />
          </label>
          <label>
            <span className="text-xs text-zinc-500">Subject</span>
            <input
              value={form.subject}
              onChange={(event) => update("subject", event.target.value)}
              className="mt-2 w-full rounded-xl border border-white/10 bg-white/[.04] p-3 text-sm text-white outline-none"
            />
          </label>
          <label>
            <span className="text-xs text-zinc-500">Date</span>
            <input
              type="date"
              value={form.date}
              onChange={(event) => update("date", event.target.value)}
              className="mt-2 w-full rounded-xl border border-white/10 bg-white/[.04] p-3 text-sm text-white outline-none"
            />
          </label>
          <label>
            <span className="text-xs text-zinc-500">Start time</span>
            <input
              type="time"
              value={form.startTime}
              onChange={(event) => update("startTime", event.target.value)}
              className="mt-2 w-full rounded-xl border border-white/10 bg-white/[.04] p-3 text-sm text-white outline-none"
            />
          </label>
          <label>
            <span className="text-xs text-zinc-500">Duration (minutes)</span>
            <input
              type="number"
              min="5"
              max="720"
              value={form.duration}
              onChange={(event) => update("duration", event.target.value)}
              className="mt-2 w-full rounded-xl border border-white/10 bg-white/[.04] p-3 text-sm text-white outline-none"
            />
          </label>
          <label className="sm:col-span-2">
            <span className="text-xs text-zinc-500">Priority</span>
            <select
              value={form.priority}
              onChange={(event) => update("priority", event.target.value)}
              className="mt-2 w-full rounded-xl border border-white/10 bg-[#101311] p-3 text-sm text-white outline-none"
            >
              <option value="low">Low</option>
              <option value="medium">Medium</option>
              <option value="high">High</option>
            </select>
          </label>
        </div>
        <button className="mt-6 w-full rounded-xl bg-[#39ff14] px-4 py-3 text-sm font-bold text-[#071006]">
          Save task
        </button>
      </form>
    </div>
  );
}

export default function Planner() {
  const [tasks, setTasks] = useState([]);
  const [analytics, setAnalytics] = useState(null);
  const [context, setContext] = useState(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState("");
  const [strategyNote, setStrategyNote] = useState("");
  const [generatedBy, setGeneratedBy] = useState("");
  const [view, setView] = useState("week");
  const [date, setDate] = useState(isoDate(today));
  const [taskModal, setTaskModal] = useState(false);
  const [timer, setTimer] = useState(null);

  // Zero-friction AI prompt + optional collapsed settings
  const [goalPrompt, setGoalPrompt] = useState("");
  const [showOptions, setShowOptions] = useState(false);
  const [availableDays, setAvailableDays] = useState(7);
  const [dailyStudyTime, setDailyStudyTime] = useState(2);
  const [preferredTime, setPreferredTime] = useState("balanced");
  const [priority, setPriority] = useState("weak");
  const [selectedPdfIds, setSelectedPdfIds] = useState([]);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [taskRes, analyticsRes, ctxRes] = await Promise.all([
        api.get("/planner"),
        api.get("/planner/analytics"),
        api.get("/planner/context"),
      ]);
      setTasks(taskRes.data.tasks || []);
      setAnalytics(analyticsRes.data.analytics || null);
      setContext(ctxRes.data || null);
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Unable to load your study plan.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!timer) return undefined;
    const interval = setInterval(
      () => setTimer((current) => (current && current.remaining > 0 ? { ...current, remaining: current.remaining - 1 } : null)),
      1000
    );
    return () => clearInterval(interval);
  }, [timer]);

  const visibleTasks = useMemo(() => {
    if (view === "day") return tasks.filter((task) => String(task.date || "").slice(0, 10) === date);
    const endDate = new Date(`${date}T00:00:00Z`);
    endDate.setUTCDate(endDate.getUTCDate() + (view === "week" ? 7 : 30));
    const endIso = endDate.toISOString().slice(0, 10);
    return tasks.filter((task) => {
      const taskDay = String(task.date || "").slice(0, 10);
      return taskDay >= date && taskDay < endIso;
    });
  }, [date, tasks, view]);

  const todayTasks = tasks.filter((task) => String(task.date).slice(0, 10) === isoDate(today));
  const completedToday = todayTasks.filter((task) => task.status === "completed").length;
  const nextTask = todayTasks.find((task) => task.status !== "completed") || tasks.find((task) => task.status !== "completed");

  const runAiGenerate = async (overrides = {}) => {
    setGenerating(true);
    setError("");
    try {
      const payload = {
        goal: overrides.goal ?? goalPrompt,
        availableDays: Number(overrides.availableDays ?? availableDays),
        dailyStudyTime: Number(overrides.dailyStudyTime ?? dailyStudyTime),
        preferredTime: overrides.preferredTime ?? preferredTime,
        priority: overrides.priority ?? priority,
        startDate: isoDate(today),
        ...(selectedPdfIds.length ? { pdfIds: selectedPdfIds } : {}),
      };
      const { data } = await api.post("/planner/generate", payload);
      setStrategyNote(data.strategySummary || data.note || "");
      setGeneratedBy(data.generatedBy || "");
      setDate(isoDate(today));
      setView("week");
      await load();
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not generate your AI study plan.");
    } finally {
      setGenerating(false);
    }
  };

  const applyPreset = (preset) => {
    setGoalPrompt(preset.goal);
    setAvailableDays(preset.availableDays);
    setDailyStudyTime(preset.dailyStudyTime);
    setPriority(preset.priority);
    runAiGenerate(preset);
  };

  const togglePdf = (id) => {
    setSelectedPdfIds((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));
  };

  const saveTask = async (form) => {
    try {
      const { data } = await api.post("/planner/tasks", form);
      setTasks((items) => [...items, data.task]);
      setTaskModal(false);
      await load();
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not create task.");
    }
  };

  const status = async (task, nextStatus) => {
    try {
      const { data } = await api.put(`/planner/tasks/${task._id}`, {
        status: nextStatus,
        actualDuration: nextStatus === "completed" ? task.duration : undefined,
      });
      setTasks((items) => items.map((item) => (item._id === task._id ? data.task : item)));
      const analyticsRes = await api.get("/planner/analytics");
      setAnalytics(analyticsRes.data.analytics || null);
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not update task.");
    }
  };

  const remove = async (task) => {
    if (!window.confirm("Delete this planner task?")) return;
    try {
      await api.delete(`/planner/tasks/${task._id}`);
      setTasks((items) => items.filter((item) => item._id !== task._id));
      const analyticsRes = await api.get("/planner/analytics");
      setAnalytics(analyticsRes.data.analytics || null);
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not delete task.");
    }
  };

  const start = (task) => setTimer({ task, remaining: Number(task.duration || 45) * 60 });
  const minutes = timer
    ? `${String(Math.floor(timer.remaining / 60)).padStart(2, "0")}:${String(timer.remaining % 60).padStart(2, "0")}`
    : "";

  const ctxSummary = context?.summary || {};
  const ctxMaterials = context?.materials || [];

  return (
    <section className="mx-auto max-w-7xl space-y-6 pb-10">
      <header className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[.22em] text-[#65ff45]">Zero-Manual AI Coach</p>
          <h1 className="mt-2 flex items-center gap-3 text-3xl font-bold text-white">
            <CalendarDays className="text-[#65ff45]" /> AI STUDY PLANNER
          </h1>
          <p className="mt-2 text-sm text-zinc-400">
            Automatically built from your uploaded PDFs, quiz scores, and flashcards — no manual planning needed.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setTaskModal(true)}
          className="inline-flex items-center justify-center gap-2 self-start rounded-xl border border-white/10 px-4 py-2.5 text-sm font-medium text-zinc-300 transition hover:border-[#39ff14]/40 hover:text-[#65ff45] lg:self-auto"
        >
          <Plus size={16} /> Add custom task
        </button>
      </header>

      {error && (
        <div role="alert" className="flex items-center justify-between gap-3 rounded-xl border border-red-400/30 bg-red-500/10 p-4 text-sm text-red-200">
          <span>{error}</span>
          <button type="button" onClick={load} className="inline-flex items-center gap-2 rounded-lg border border-red-300/30 px-3 py-2 text-xs">
            <RefreshCw size={14} /> Retry
          </button>
        </div>
      )}

      {/* 1-Click Automatic AI Plan Builder */}
      <section className="rounded-2xl border border-[#39ff14]/30 bg-[radial-gradient(circle_at_95%_0%,rgba(57,255,20,.14),transparent_40%),#0d1110] p-5 sm:p-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-[#65ff45]">
            <Sparkles size={18} />
            <h2 className="text-sm font-semibold uppercase tracking-[.18em]">Auto-Build Your Plan</h2>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px]">
            <span className="rounded-full border border-white/10 bg-white/[.04] px-2.5 py-1 text-zinc-300">
              {ctxSummary.totalPdfs ?? 0} PDFs detected
            </span>
            <span className={`rounded-full border px-2.5 py-1 ${(ctxSummary.weakCount || 0) > 0 ? "border-amber-400/35 bg-amber-400/10 text-amber-200" : "border-white/10 bg-white/[.04] text-zinc-400"}`}>
              {ctxSummary.weakCount ?? 0} weak topics
            </span>
            <span className="rounded-full border border-white/10 bg-white/[.04] px-2.5 py-1 text-zinc-300">
              {ctxSummary.unlearnedFlashcards ?? 0} flashcards due
            </span>
            <span className="rounded-full border border-white/10 bg-white/[.04] px-2.5 py-1 text-zinc-300">
              Quiz avg: {ctxSummary.averageQuizAccuracy != null ? `${ctxSummary.averageQuizAccuracy}%` : "—"}
            </span>
          </div>
        </div>

        <form
          onSubmit={(event) => {
            event.preventDefault();
            runAiGenerate();
          }}
          className="mt-4 flex flex-col gap-3 sm:flex-row"
        >
          <input
            type="text"
            value={goalPrompt}
            onChange={(event) => setGoalPrompt(event.target.value)}
            placeholder="Optional: tell AI your goal (e.g. 'Prepare for exams in 5 days, 3 hours evening') — or just click Auto-Build"
            className="flex-1 rounded-xl border border-white/15 bg-black/40 px-4 py-3 text-sm text-white placeholder:text-zinc-500 outline-none transition focus:border-[#39ff14]/60"
          />
          <button
            type="submit"
            disabled={generating}
            className="inline-flex shrink-0 items-center justify-center gap-2 rounded-xl bg-[#39ff14] px-5 py-3 text-sm font-bold text-[#071006] transition hover:brightness-110 disabled:opacity-60"
          >
            {generating ? (
              <>
                <RefreshCw size={16} className="animate-spin" /> AI Building…
              </>
            ) : (
              <>
                <Sparkles size={16} /> Auto-Build My Plan
              </>
            )}
          </button>
        </form>

        {/* Quick 1-tap Presets */}
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <span className="text-[11px] text-zinc-500">One-tap plans:</span>
          {QUICK_PRESETS.map((preset) => (
            <button
              key={preset.label}
              type="button"
              disabled={generating}
              onClick={() => applyPreset(preset)}
              className="rounded-full border border-white/10 bg-white/[.03] px-3 py-1.5 text-xs text-zinc-300 transition hover:border-[#39ff14]/45 hover:bg-[#39ff14]/10 hover:text-[#65ff45] disabled:opacity-50"
            >
              {preset.label}
            </button>
          ))}
          <button
            type="button"
            onClick={() => setShowOptions((v) => !v)}
            className="ml-auto inline-flex items-center gap-1.5 text-xs text-zinc-400 transition hover:text-[#65ff45]"
          >
            <SlidersHorizontal size={13} /> Optional tweaks {showOptions ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
          </button>
        </div>

        {/* Collapsible Optional Settings */}
        {showOptions && (
          <div className="mt-4 space-y-4 rounded-xl border border-white/10 bg-black/30 p-4">
            <div className="grid gap-3 sm:grid-cols-4">
              <label className="text-xs text-zinc-400">
                Days
                <input
                  type="number"
                  min="1"
                  max="90"
                  value={availableDays}
                  onChange={(e) => setAvailableDays(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-white/10 bg-[#0d1110] px-3 py-2 text-sm text-white outline-none"
                />
              </label>
              <label className="text-xs text-zinc-400">
                Hours / day
                <input
                  type="number"
                  min="0.25"
                  max="16"
                  step="0.25"
                  value={dailyStudyTime}
                  onChange={(e) => setDailyStudyTime(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-white/10 bg-[#0d1110] px-3 py-2 text-sm text-white outline-none"
                />
              </label>
              <label className="text-xs text-zinc-400">
                Preferred time
                <select
                  value={preferredTime}
                  onChange={(e) => setPreferredTime(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-white/10 bg-[#0d1110] px-3 py-2 text-sm text-white outline-none"
                >
                  <option value="balanced">Balanced (9 AM+)</option>
                  <option value="morning">Morning (7 AM+)</option>
                  <option value="afternoon">Afternoon (1 PM+)</option>
                  <option value="evening">Evening (6 PM+)</option>
                  <option value="night">Night (8 PM+)</option>
                </select>
              </label>
              <label className="text-xs text-zinc-400">
                Focus mode
                <select
                  value={priority}
                  onChange={(e) => setPriority(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-white/10 bg-[#0d1110] px-3 py-2 text-sm text-white outline-none"
                >
                  <option value="weak">Weak topics first (Recommended)</option>
                  <option value="balanced">Balanced rotation</option>
                </select>
              </label>
            </div>

            {ctxMaterials.length > 0 && (
              <div>
                <p className="mb-2 text-xs text-zinc-400">
                  Focus specific PDFs <span className="text-zinc-500">(leave all unchecked to include every PDF automatically)</span>
                </p>
                <div className="flex flex-wrap gap-2">
                  {ctxMaterials.map((mat) => {
                    const checked = selectedPdfIds.includes(mat.id);
                    return (
                      <button
                        key={mat.id}
                        type="button"
                        onClick={() => togglePdf(mat.id)}
                        className={`rounded-lg border px-3 py-1.5 text-xs transition ${
                          checked
                            ? "border-[#39ff14]/50 bg-[#39ff14]/15 text-[#65ff45]"
                            : "border-white/10 bg-white/[.03] text-zinc-300 hover:border-white/25"
                        }`}
                      >
                        {mat.title}
                        {mat.latestQuizAccuracy != null ? ` · ${mat.latestQuizAccuracy}%` : ""}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}

        {ctxMaterials.length === 0 && !loading && (
          <p className="mt-3 flex items-center gap-2 text-xs text-amber-200/90">
            <AlertTriangle size={14} className="shrink-0" />
            <span>
              Upload your PDFs in <Link to="/upload" className="font-semibold text-[#65ff45] underline">Upload PDF</Link> so AI can auto-extract real chapters and personalize every session.
            </span>
          </p>
        )}

        {strategyNote && (
          <div className="mt-4 rounded-xl border border-[#39ff14]/25 bg-[#39ff14]/[.06] px-4 py-3 text-xs leading-5 text-zinc-200">
            <span className="mr-2 font-semibold uppercase tracking-[.12em] text-[#65ff45]">
              {generatedBy === "ai-gateway" ? "AI Strategy" : "Adaptive Strategy"}:
            </span>
            {strategyNote}
          </div>
        )}
      </section>

      {/* Study Now + Progress */}
      <div className="grid gap-6 xl:grid-cols-[1.15fr_.85fr]">
        <section className="rounded-2xl border border-[#39ff14]/20 bg-[#0d1110] p-6">
          <div className="flex items-center gap-2 text-[#65ff45]">
            <Sparkles size={17} />
            <p className="text-xs font-semibold uppercase tracking-[.2em]">Next up</p>
          </div>
          <h2 className="mt-3 text-2xl font-semibold text-white">
            {nextTask ? nextTask.title : "Ready to generate your AI plan?"}
          </h2>
          <p className="mt-2 text-sm text-zinc-400">
            {nextTask
              ? `${nextTask.subject} · ${nextTask.duration} min · ${nextTask.priority} priority`
              : "Click Auto-Build My Plan above and StudyGenie AI will schedule your next sessions automatically."}
          </p>
          {nextTask?.reason && (
            <p className="mt-2 text-xs text-amber-200/90">{nextTask.reason}</p>
          )}
          <div className="mt-5 flex flex-wrap gap-2">
            {nextTask ? (
              <>
                <button
                  type="button"
                  onClick={() => start(nextTask)}
                  className="inline-flex items-center gap-2 rounded-xl bg-[#39ff14] px-4 py-2.5 text-sm font-bold text-[#071006]"
                >
                  Start Focus Session <ArrowRight size={16} />
                </button>
                <Link
                  to={nextTask.resources?.[0]?.route || TYPE_META[nextTask.type]?.route || "/library"}
                  className="inline-flex items-center gap-2 rounded-xl border border-white/15 px-4 py-2.5 text-sm font-medium text-zinc-200 hover:border-[#39ff14]/40 hover:text-[#65ff45]"
                >
                  {TYPE_META[nextTask.type]?.action || "Open Material"}
                </Link>
              </>
            ) : (
              <button
                type="button"
                disabled={generating}
                onClick={() => runAiGenerate()}
                className="rounded-xl bg-[#39ff14] px-4 py-2.5 text-sm font-bold text-[#071006]"
              >
                Auto-Build My Plan
              </button>
            )}
          </div>
        </section>

        <section className="rounded-2xl border border-white/10 bg-[#0d1110] p-6">
          <p className="text-xs font-semibold uppercase tracking-[.2em] text-[#65ff45]">Today&apos;s progress</p>
          <div className="mt-4 flex items-end justify-between">
            <div>
              <p className="text-4xl font-bold text-white">
                {completedToday}
                <span className="text-xl text-zinc-500">/{todayTasks.length}</span>
              </p>
              <p className="mt-1 text-sm text-zinc-400">tasks completed today</p>
            </div>
            <div className="text-right">
              <p className="text-2xl font-semibold text-[#65ff45]">{analytics?.completionRate || 0}%</p>
              <p className="text-xs text-zinc-500">overall completion</p>
            </div>
          </div>
          <div className="mt-5 h-2 overflow-hidden rounded-full bg-white/10">
            <div
              className="h-full rounded-full bg-[#39ff14] transition-all duration-700"
              style={{ width: `${todayTasks.length ? (completedToday / todayTasks.length) * 100 : 0}%` }}
            />
          </div>
          <div className="mt-4 grid grid-cols-3 gap-2 text-xs text-zinc-400">
            <span className="inline-flex items-center gap-1">
              <Clock3 size={13} /> {analytics?.plannedHours || 0}h planned
            </span>
            <span className="inline-flex items-center gap-1">
              <Target size={13} /> {analytics?.actualHours || 0}h done
            </span>
            <span className="inline-flex items-center gap-1">
              <Flame size={13} className="text-[#65ff45]" /> {analytics?.streak ?? 0}d streak
            </span>
          </div>
        </section>
      </div>

      {/* Schedule List */}
      <section className="rounded-2xl border border-white/10 bg-[#0d1110] p-5">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                const next = new Date(`${date}T12:00:00`);
                next.setDate(next.getDate() - (view === "month" ? 30 : view === "week" ? 7 : 1));
                setDate(isoDate(next));
              }}
              className="rounded-lg border border-white/10 p-2 text-zinc-400 hover:text-white"
              aria-label="Previous period"
            >
              <ChevronLeft size={17} />
            </button>
            <button
              type="button"
              onClick={() => setDate(isoDate(today))}
              className="rounded-lg border border-white/10 px-3 py-2 text-xs text-zinc-300"
            >
              Today
            </button>
            <button
              type="button"
              onClick={() => {
                const next = new Date(`${date}T12:00:00`);
                next.setDate(next.getDate() + (view === "month" ? 30 : view === "week" ? 7 : 1));
                setDate(isoDate(next));
              }}
              className="rounded-lg border border-white/10 p-2 text-zinc-400 hover:text-white"
              aria-label="Next period"
            >
              <ChevronRight size={17} />
            </button>
            <span className="text-sm text-zinc-400">{dateText(date)}</span>
          </div>

          <div className="flex rounded-xl border border-white/10 p-1">
            {["day", "week", "month"].map((item) => (
              <button
                type="button"
                key={item}
                onClick={() => setView(item)}
                className={`rounded-lg px-3 py-2 text-xs capitalize ${
                  view === item ? "bg-[#39ff14] font-semibold text-[#071006]" : "text-zinc-400"
                }`}
              >
                {item}
              </button>
            ))}
          </div>
        </div>

        {loading || generating ? (
          <div className="mt-5 grid gap-3">
            {[0, 1, 2].map((n) => (
              <div key={n} className="h-24 animate-pulse rounded-xl bg-white/[.04]" />
            ))}
          </div>
        ) : visibleTasks.length ? (
          <div className="mt-5 grid gap-3">
            {visibleTasks.map((task) => (
              <Task key={task._id} task={task} onStatus={status} onDelete={remove} onStart={start} />
            ))}
          </div>
        ) : (
          <div className="mt-5 rounded-xl border border-dashed border-white/10 p-8 text-center text-sm text-zinc-500">
            No tasks scheduled here yet. Click <b className="text-[#65ff45]">Auto-Build My Plan</b> above and AI will create your full schedule automatically.
          </div>
        )}
      </section>

      {/* Live Adaptive Analytics */}
      <div className="grid gap-6 lg:grid-cols-2">
        <section className="rounded-2xl border border-white/10 bg-[#0d1110] p-6">
          <div className="flex items-center gap-2 text-[#65ff45]">
            <Target size={19} />
            <p className="text-xs font-semibold uppercase tracking-[.2em]">Live Learning Analytics</p>
          </div>
          <div className="mt-5 grid grid-cols-2 gap-4 sm:grid-cols-4">
            <div>
              <p className="text-2xl font-semibold text-white">{analytics?.averageQuizAccuracy != null ? `${analytics.averageQuizAccuracy}%` : "—"}</p>
              <p className="text-xs text-zinc-500">Quiz accuracy</p>
            </div>
            <div>
              <p className="text-2xl font-semibold text-amber-200">{analytics?.weakTopicsCount ?? 0}</p>
              <p className="text-xs text-zinc-500">Weak topics</p>
            </div>
            <div>
              <p className="text-2xl font-semibold text-white">{analytics?.unlearnedFlashcards ?? 0}</p>
              <p className="text-xs text-zinc-500">Cards due</p>
            </div>
            <div>
              <p className="text-2xl font-semibold text-[#65ff45]">{analytics?.streak ?? 0}d</p>
              <p className="text-xs text-zinc-500">Study streak</p>
            </div>
          </div>
        </section>

        <section className="rounded-2xl border border-[#39ff14]/20 bg-[#39ff14]/[.04] p-6">
          <div className="flex items-center gap-2 text-[#65ff45]">
            <Flame size={19} />
            <p className="text-xs font-semibold uppercase tracking-[.2em]">Adaptive Re-Planning</p>
          </div>
          <h2 className="mt-3 text-lg font-semibold text-white">Your plan evolves with your scores</h2>
          <p className="mt-2 text-sm leading-6 text-zinc-400">
            Completed sessions are always preserved. Take a quiz or upload a new PDF, then tap <b className="text-zinc-200">Auto-Build My Plan</b> to automatically re-prioritize weak topics.
          </p>
          <Link to="/quiz" className="mt-4 inline-flex items-center gap-2 text-sm font-medium text-[#65ff45] hover:underline">
            Take a quiz to calibrate your plan <ArrowRight size={15} />
          </Link>
        </section>
      </div>

      {timer && (
        <div className="fixed bottom-5 right-5 z-40 w-[min(360px,calc(100vw-2rem))] rounded-2xl border border-[#39ff14]/40 bg-[#101713] p-5 shadow-[0_0_35px_rgba(57,255,20,.18)]">
          <div className="flex items-start justify-between">
            <div>
              <p className="text-xs font-semibold uppercase tracking-[.2em] text-[#65ff45]">Focus session</p>
              <h2 className="mt-2 font-semibold text-white">{timer.task.title}</h2>
            </div>
            <button type="button" onClick={() => setTimer(null)} className="text-zinc-500" aria-label="Close timer">
              <X size={17} />
            </button>
          </div>
          <p className="mt-5 text-center text-4xl font-bold text-[#65ff45]">{minutes}</p>
          <button
            type="button"
            onClick={async () => {
              await status(timer.task, "completed");
              setTimer(null);
            }}
            className="mt-5 w-full rounded-xl bg-[#39ff14] px-4 py-3 text-sm font-bold text-[#071006]"
          >
            Finish Session
          </button>
        </div>
      )}

      {taskModal && <TaskModal onClose={() => setTaskModal(false)} onSave={saveTask} />}
    </section>
  );
}
