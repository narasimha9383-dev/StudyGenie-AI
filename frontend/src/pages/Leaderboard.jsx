import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  BookOpen,
  Bot,
  Brain,
  CalendarCheck,
  Clock3,
  FileText,
  GraduationCap,
  Layers3,
  Minus,
  RefreshCw,
  Sparkles,
  Trophy,
  Users,
} from "lucide-react";
import { Link } from "react-router-dom";
import { fetchLeaderboard } from "../services/leaderboardService";

const periods = [
  ["overall", "All Time"],
  ["monthly", "30 Days"],
  ["weekly", "7 Days"],
];

const display = (value, suffix = "") =>
  value === null || value === undefined ? "—" : `${value}${suffix}`;

function Initials({ name, avatar, size = "md" }) {
  const dims = size === "lg" ? "h-14 w-14 text-base" : "h-10 w-10 text-xs";
  if (avatar) {
    return <img src={avatar} alt="" className={`${dims} shrink-0 rounded-full border border-white/10 object-cover`} />;
  }
  const initials = String(name || "Student")
    .trim()
    .split(/\s+/)
    .map((part) => part[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
  return (
    <span className={`grid ${dims} shrink-0 place-items-center rounded-full border border-[#39ff14]/25 bg-[#39ff14]/15 font-bold text-[#65ff45]`}>
      {initials || "S"}
    </span>
  );
}

function LoadingState() {
  return (
    <div className="space-y-5" role="status" aria-label="Loading community">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {[1, 2, 3, 4].map((item) => (
          <div key={item} className="h-24 animate-pulse rounded-2xl border border-white/10 bg-white/[.04]" />
        ))}
      </div>
      <div className="grid gap-4 md:grid-cols-3">
        {[1, 2, 3].map((item) => (
          <div key={item} className="h-44 animate-pulse rounded-2xl border border-white/10 bg-white/[.04]" />
        ))}
      </div>
      <div className="h-72 animate-pulse rounded-2xl border border-white/10 bg-white/[.04]" />
    </div>
  );
}

function Movement({ value }) {
  if (value === null || value === undefined || value === 0) {
    return (
      <span className="inline-flex items-center gap-1 text-xs text-zinc-400">
        <Minus size={14} /> Steady rank
      </span>
    );
  }
  const up = value > 0;
  return (
    <span className={`inline-flex items-center gap-1 text-xs font-medium ${up ? "text-[#65ff45]" : "text-red-300"}`}>
      {up ? <ArrowUp size={14} /> : <ArrowDown size={14} />}
      {Math.abs(value)} {Math.abs(value) === 1 ? "spot" : "spots"}
    </span>
  );
}

export default function Leaderboard() {
  const [period, setPeriod] = useState("overall");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    setLoading(true);
    setError("");
    fetchLeaderboard({ period, subject: "all" })
      .then(setData)
      .catch((requestError) =>
        setError(requestError.response?.data?.message || "Unable to load community rankings. Please try again.")
      )
      .finally(() => setLoading(false));
  }, [period]);

  useEffect(() => {
    load();
  }, [load]);

  const rankings = useMemo(() => data?.rankings || [], [data]);
  const rankedOnly = useMemo(() => rankings.filter((student) => student.points > 0), [rankings]);
  const topThree = useMemo(() => rankedOnly.slice(0, 3), [rankedOnly]);
  const currentUser = data?.currentUser;
  const summary = data?.summary || {};
  const pts = data?.pointsGuide || {};

  const periodLabel = periods.find(([key]) => key === period)?.[1] || "All Time";

  return (
    <section className="mx-auto max-w-6xl space-y-6 pb-10">
      {/* Header */}
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[.22em] text-[#65ff45]">Community &amp; Leaderboard</p>
          <h1 className="mt-2 flex items-center gap-3 text-3xl font-bold text-white">
            <Trophy className="text-[#65ff45]" /> COMMUNITY
          </h1>
          <p className="mt-1.5 text-sm text-zinc-400">
            Active learners, shared study progress, and live rankings across StudyGenie AI.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex rounded-xl border border-white/10 bg-white/[.03] p-1" aria-label="Leaderboard period">
            {periods.map(([key, label]) => (
              <button
                type="button"
                key={key}
                onClick={() => setPeriod(key)}
                className={`rounded-lg px-3 py-2 text-xs font-medium transition ${
                  period === key ? "bg-[#39ff14] font-semibold text-[#071006]" : "text-zinc-400 hover:text-white"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={load}
            aria-label="Refresh community"
            className="grid h-9 w-9 place-items-center rounded-xl border border-white/10 bg-white/[.03] text-zinc-300 transition hover:border-[#39ff14]/40 hover:text-[#65ff45]"
          >
            <RefreshCw size={15} className={loading ? "animate-spin" : ""} />
          </button>
        </div>
      </header>

      {loading && <LoadingState />}

      {!loading && error && (
        <div role="alert" className="rounded-2xl border border-red-400/30 bg-red-500/10 p-8 text-center">
          <h2 className="text-lg font-semibold text-red-200">Unable to load community</h2>
          <p className="mt-2 text-sm text-red-200/80">{error}</p>
          <button
            type="button"
            onClick={load}
            className="mt-5 inline-flex items-center gap-2 rounded-xl border border-red-300/40 px-4 py-2 text-sm text-red-100 hover:bg-red-500/10"
          >
            <RefreshCw size={15} /> Retry
          </button>
        </div>
      )}

      {!loading && !error && data && (
        <>
          {/* Community Summary Strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <div className="rounded-2xl border border-white/10 bg-[#0d1110] p-4">
              <p className="flex items-center gap-2 text-xs text-zinc-400">
                <Users size={14} className="text-[#65ff45]" /> Total learners
              </p>
              <p className="mt-2 text-2xl font-bold text-white">{summary.totalMembers ?? 0}</p>
              <p className="mt-0.5 text-[11px] text-zinc-500">
                {summary.activeLearners ?? 0} active ({periodLabel.toLowerCase()})
              </p>
            </div>
            <div className="rounded-2xl border border-white/10 bg-[#0d1110] p-4">
              <p className="flex items-center gap-2 text-xs text-zinc-400">
                <FileText size={14} className="text-[#65ff45]" /> PDFs processed
              </p>
              <p className="mt-2 text-2xl font-bold text-white">{summary.totalPdfs ?? 0}</p>
              <p className="mt-0.5 text-[11px] text-zinc-500">{summary.totalNotes ?? 0} notes created</p>
            </div>
            <div className="rounded-2xl border border-white/10 bg-[#0d1110] p-4">
              <p className="flex items-center gap-2 text-xs text-zinc-400">
                <GraduationCap size={14} className="text-[#65ff45]" /> Quizzes done
              </p>
              <p className="mt-2 text-2xl font-bold text-white">{summary.totalQuizzes ?? 0}</p>
              <p className="mt-0.5 text-[11px] text-zinc-500">{periodLabel}</p>
            </div>
            <div className="rounded-2xl border border-white/10 bg-[#0d1110] p-4">
              <p className="flex items-center gap-2 text-xs text-zinc-400">
                <Clock3 size={14} className="text-[#65ff45]" /> Study hours
              </p>
              <p className="mt-2 text-2xl font-bold text-white">{summary.totalStudyHours ?? 0}h</p>
              <p className="mt-0.5 text-[11px] text-zinc-500">Completed sessions</p>
            </div>
          </div>

          {/* Your Position Highlight */}
          <section
            aria-labelledby="your-position"
            className="rounded-2xl border border-[#39ff14]/30 bg-[radial-gradient(circle_at_95%_0%,rgba(57,255,20,.12),transparent_42%),#0d1110] p-5 sm:p-6"
          >
            <div className="flex flex-col gap-5 md:flex-row md:items-center md:justify-between">
              <div className="flex items-center gap-4">
                <Initials name={currentUser?.name || "You"} avatar={currentUser?.avatar} size="lg" />
                <div>
                  <p id="your-position" className="text-[11px] font-semibold uppercase tracking-[.2em] text-[#65ff45]">
                    Your position · {periodLabel}
                  </p>
                  <div className="mt-1 flex flex-wrap items-baseline gap-3">
                    <span className="text-3xl font-bold text-white">
                      {currentUser?.rank ? `#${currentUser.rank}` : "Unranked"}
                    </span>
                    <span className="text-sm font-semibold text-[#65ff45]">
                      {(currentUser?.points ?? 0).toLocaleString()} pts
                    </span>
                  </div>
                  <div className="mt-1">
                    {currentUser?.rank ? (
                      <Movement value={currentUser?.movement} />
                    ) : (
                      <span className="text-xs text-zinc-400">Upload a PDF, take a quiz, or finish a task to rank.</span>
                    )}
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                <div className="rounded-xl border border-white/10 bg-black/30 px-3.5 py-2.5">
                  <p className="text-[11px] text-zinc-500">PDFs</p>
                  <p className="mt-0.5 font-semibold text-white">{currentUser?.pdfsUploaded ?? 0}</p>
                </div>
                <div className="rounded-xl border border-white/10 bg-black/30 px-3.5 py-2.5">
                  <p className="text-[11px] text-zinc-500">Notes</p>
                  <p className="mt-0.5 font-semibold text-white">{currentUser?.notesGenerated ?? 0}</p>
                </div>
                <div className="rounded-xl border border-white/10 bg-black/30 px-3.5 py-2.5">
                  <p className="text-[11px] text-zinc-500">Quizzes</p>
                  <p className="mt-0.5 font-semibold text-white">{currentUser?.quizzesCompleted ?? 0}</p>
                </div>
                <div className="rounded-xl border border-white/10 bg-black/30 px-3.5 py-2.5">
                  <p className="text-[11px] text-zinc-500">Accuracy</p>
                  <p className="mt-0.5 font-semibold text-white">{display(currentUser?.accuracy, "%")}</p>
                </div>
              </div>
            </div>
          </section>

          {/* How Points Work */}
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-white/10 bg-white/[.02] px-4 py-3 text-xs text-zinc-300">
            <span className="mr-1 font-semibold text-[#65ff45]">How points work:</span>
            <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-black/30 px-2.5 py-1">
              <GraduationCap size={12} className="text-[#65ff45]" /> Quiz +{pts.quizAttempt ?? 10}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-black/30 px-2.5 py-1">
              <BookOpen size={12} className="text-[#65ff45]" /> PDF +{pts.pdfUpload ?? 8}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-black/30 px-2.5 py-1">
              <Brain size={12} className="text-[#65ff45]" /> Notes +{pts.notesGenerated ?? 6}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-black/30 px-2.5 py-1">
              <Layers3 size={12} className="text-[#65ff45]" /> Card +{pts.learnedCard ?? 5}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-black/30 px-2.5 py-1">
              <CalendarCheck size={12} className="text-[#65ff45]" /> Task +{pts.plannerTask ?? 5}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-black/30 px-2.5 py-1">
              <Bot size={12} className="text-[#65ff45]" /> Tutor +{pts.chatSession ?? 3}
            </span>
          </div>

          {/* Empty state only when there are truly no users/activity in this window */}
          {!rankings.length && (
            <div className="rounded-2xl border border-white/10 bg-[#0d1110] p-10 text-center">
              <Trophy className="mx-auto text-[#65ff45]" size={34} />
              <h2 className="mt-4 text-xl font-semibold text-white">No activity in {periodLabel.toLowerCase()} yet</h2>
              <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-zinc-400">
                Switch to <button type="button" onClick={() => setPeriod("overall")} className="font-semibold text-[#65ff45] underline">All Time</button> or complete a study activity to climb the board.
              </p>
              <Link
                to="/upload"
                className="mt-6 inline-flex items-center gap-2 rounded-xl bg-[#39ff14] px-5 py-3 text-sm font-bold text-[#071006]"
              >
                <Sparkles size={16} /> Start Studying
              </Link>
            </div>
          )}

          {/* Top 3 Podium */}
          {topThree.length > 0 && (
            <section aria-labelledby="top-performers">
              <div className="mb-3 flex items-center justify-between">
                <h2 id="top-performers" className="text-lg font-semibold text-white">Top performers</h2>
                <span className="text-xs text-zinc-500">{periodLabel}</span>
              </div>
              <div className="grid gap-3 sm:grid-cols-3">
                {topThree.map((student, index) => (
                  <article
                    key={student.userId}
                    className={`rounded-2xl border p-5 text-center transition ${
                      index === 0
                        ? "border-[#39ff14]/50 bg-[#39ff14]/[.08] shadow-[0_0_24px_rgba(57,255,20,.1)]"
                        : "border-white/10 bg-[#0d1110]"
                    }`}
                  >
                    <p className="text-xs font-semibold uppercase tracking-widest text-zinc-400">
                      <span className="mr-1.5">{["🥇", "🥈", "🥉"][index]}</span> Rank {student.rank}
                    </p>
                    <div className="mt-3 flex justify-center">
                      <Initials name={student.name} avatar={student.avatar} size="lg" />
                    </div>
                    <h3 className="mt-3 truncate text-base font-semibold text-white">{student.name}</h3>
                    {(student.course || student.college) && (
                      <p className="mt-0.5 truncate text-[11px] text-zinc-400">
                        {[student.course, student.college].filter(Boolean).join(" · ")}
                      </p>
                    )}
                    <p className="mt-2 text-lg font-bold text-[#65ff45]">{student.points.toLocaleString()} pts</p>
                    <p className="mt-1 text-[11px] text-zinc-400">
                      {student.pdfsUploaded} PDFs · {student.quizzesCompleted} quizzes · {display(student.accuracy, "%")} acc
                    </p>
                  </article>
                ))}
              </div>
            </section>
          )}

          {/* Rankings: Cards on mobile, crisp table on desktop */}
          {rankings.length > 0 && (
            <section aria-labelledby="ranking-table" className="overflow-hidden rounded-2xl border border-white/10 bg-[#0d1110]">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[.07] px-5 py-4">
                <h2 id="ranking-table" className="text-lg font-semibold text-white">
                  {period === "overall" ? "All Community Learners" : `Active Learners (${periodLabel})`}
                </h2>
                <span className="text-xs text-zinc-500">{rankings.length} learner{rankings.length === 1 ? "" : "s"}</span>
              </div>

              {/* Mobile Card View (no sideways scrolling!) */}
              <div className="divide-y divide-white/[.06] md:hidden">
                {rankings.map((student) => {
                  const isMe = currentUser?.userId === student.userId;
                  return (
                    <article
                      key={student.userId}
                      className={`p-4 ${isMe ? "bg-[#39ff14]/[.06]" : ""}`}
                    >
                      <div className="flex items-center gap-3">
                        <span className={`w-7 shrink-0 text-sm font-bold ${student.rank ? "text-[#65ff45]" : "text-zinc-500"}`}>
                          {student.rank ? `#${student.rank}` : "—"}
                        </span>
                        <Initials name={student.name} avatar={student.avatar} />
                        <div className="min-w-0 flex-1">
                          <p className="truncate text-sm font-semibold text-white">
                            {student.name}
                            {isMe && <span className="ml-1.5 rounded bg-[#39ff14]/20 px-1.5 py-0.5 text-[10px] font-bold text-[#65ff45]">YOU</span>}
                          </p>
                          {(student.course || student.college) && (
                            <p className="truncate text-[11px] text-zinc-500">
                              {[student.course, student.college].filter(Boolean).join(" · ")}
                            </p>
                          )}
                        </div>
                        <div className="text-right">
                          <p className="text-sm font-bold text-[#65ff45]">{student.points.toLocaleString()}</p>
                          <p className="text-[10px] text-zinc-500">pts</p>
                        </div>
                      </div>
                      <div className="mt-3 grid grid-cols-4 gap-2 text-center text-[11px]">
                        <div className="rounded-lg bg-white/[.03] py-1.5">
                          <span className="block font-semibold text-zinc-200">{student.pdfsUploaded}</span>
                          <span className="text-zinc-500">PDFs</span>
                        </div>
                        <div className="rounded-lg bg-white/[.03] py-1.5">
                          <span className="block font-semibold text-zinc-200">{student.notesGenerated}</span>
                          <span className="text-zinc-500">Notes</span>
                        </div>
                        <div className="rounded-lg bg-white/[.03] py-1.5">
                          <span className="block font-semibold text-zinc-200">{student.quizzesCompleted}</span>
                          <span className="text-zinc-500">Quizzes</span>
                        </div>
                        <div className="rounded-lg bg-white/[.03] py-1.5">
                          <span className="block font-semibold text-zinc-200">{display(student.accuracy, "%")}</span>
                          <span className="text-zinc-500">Acc</span>
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>

              {/* Desktop Table View */}
              <div className="hidden overflow-x-auto md:block">
                <table className="w-full text-left text-sm">
                  <thead className="bg-white/[.025] text-xs uppercase tracking-wider text-zinc-500">
                    <tr>
                      <th className="px-5 py-3">Rank</th>
                      <th className="px-5 py-3">Learner</th>
                      <th className="px-4 py-3 text-center">PDFs</th>
                      <th className="px-4 py-3 text-center">Notes</th>
                      <th className="px-4 py-3 text-center">Quizzes</th>
                      <th className="px-4 py-3 text-center">Hours</th>
                      <th className="px-4 py-3 text-center">Accuracy</th>
                      <th className="px-5 py-3 text-right">Points</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rankings.map((student) => {
                      const isMe = currentUser?.userId === student.userId;
                      return (
                        <tr
                          key={student.userId}
                          className={`border-t border-white/[.06] transition hover:bg-white/[.03] ${
                            isMe ? "bg-[#39ff14]/[.05]" : ""
                          }`}
                        >
                          <td className={`px-5 py-3.5 font-bold ${student.rank ? "text-[#65ff45]" : "text-zinc-500"}`}>
                            {student.rank ? `#${student.rank}` : "—"}
                          </td>
                          <td className="px-5 py-3.5">
                            <div className="flex items-center gap-3">
                              <Initials name={student.name} avatar={student.avatar} />
                              <div className="min-w-0">
                                <p className="font-medium text-white">
                                  {student.name}
                                  {isMe && (
                                    <span className="ml-2 rounded bg-[#39ff14]/20 px-1.5 py-0.5 text-[10px] font-bold text-[#65ff45]">
                                      YOU
                                    </span>
                                  )}
                                </p>
                                {(student.course || student.college) && (
                                  <p className="text-xs text-zinc-500">
                                    {[student.course, student.college].filter(Boolean).join(" · ")}
                                  </p>
                                )}
                              </div>
                            </div>
                          </td>
                          <td className="px-4 py-3.5 text-center text-zinc-300">{student.pdfsUploaded}</td>
                          <td className="px-4 py-3.5 text-center text-zinc-300">{student.notesGenerated}</td>
                          <td className="px-4 py-3.5 text-center text-zinc-300">{student.quizzesCompleted}</td>
                          <td className="px-4 py-3.5 text-center text-zinc-300">{student.studyHours}h</td>
                          <td className="px-4 py-3.5 text-center text-zinc-300">{display(student.accuracy, "%")}</td>
                          <td className="px-5 py-3.5 text-right font-bold text-[#65ff45]">
                            {student.points.toLocaleString()}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </>
      )}
    </section>
  );
}
