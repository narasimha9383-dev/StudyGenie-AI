import { useEffect, useState } from "react";
import { BrainCircuit, ChevronRight, Plus, RefreshCw, Sparkles, Trophy } from "lucide-react";
import api from "../api/axios";

const COUNT_OPTIONS = [5, 10, 15, 20];
const DIFFICULTY_OPTIONS = ["Mixed", "Easy", "Medium", "Hard"];

export default function Quiz() {
  const [pdfs, setPdfs] = useState([]);
  const [selected, setSelected] = useState("");
  const [count, setCount] = useState(10);
  const [difficulty, setDifficulty] = useState("Mixed");
  const [quiz, setQuiz] = useState(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [answers, setAnswers] = useState({});
  const [submitted, setSubmitted] = useState(false);
  const [attempt, setAttempt] = useState(null);
  const [index, setIndex] = useState(0);

  useEffect(() => {
    api
      .get("/pdf")
      .then(({ data }) => {
        setPdfs(data);
        const ready = data.find((p) => p.status === "completed") || data[0];
        if (ready) setSelected(ready._id);
      })
      .catch((requestError) => setError(requestError.response?.data?.message || "Could not load study material."));
  }, []);

  useEffect(() => {
    if (!selected) {
      setQuiz(null);
      return;
    }
    setSubmitted(false);
    setAttempt(null);
    setAnswers({});
    setIndex(0);
    setNotice("");
    api
      .get(`/quiz/pdf/${selected}`)
      .then(({ data }) => setQuiz(data.quiz || null))
      .catch(() => setQuiz(null));
  }, [selected]);

  const generate = async ({ append = false, regenerate = false } = {}) => {
    if (!selected) return;
    setWorking(true);
    setError("");
    setNotice("");
    setSubmitted(false);
    setAttempt(null);
    try {
      const { data } = await api.post("/quiz/generate", {
        pdfId: selected,
        numberOfQuestions: count,
        difficulty,
        append,
        regenerate,
      });
      const updated = data.quiz;
      setQuiz(updated);
      const total = updated?.questions?.length || 0;
      const added = Number(data.addedCount ?? total);
      const sourceLabel = data.generator === "ai" ? "AI" : "source-extracted";
      if (append) {
        setNotice(
          added > 0
            ? `Added ${added} new ${sourceLabel} questions (${total} total).`
            : data.message || "No additional unique questions found in this material."
        );
      } else {
        setAnswers({});
        setIndex(0);
        setNotice(`Created ${total} ${sourceLabel} ${difficulty.toLowerCase()} questions.`);
      }
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not generate quiz.");
    } finally {
      setWorking(false);
    }
  };

  const questions = quiz?.questions || [];
  const question = questions[index];

  const submit = async () => {
    if (!quiz) return;
    setWorking(true);
    setError("");
    try {
      const { data } = await api.post(`/quiz/submit/${quiz._id}`, {
        answers: questions.map((_, questionIndex) => answers[questionIndex] || ""),
      });
      setAttempt(data.attempt);
      setSubmitted(true);
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not save quiz attempt.");
    } finally {
      setWorking(false);
    }
  };

  const score =
    attempt?.score ??
    questions.reduce((total, item, itemIndex) => total + (answers[itemIndex] === item.answer ? 1 : 0), 0);

  return (
    <section className="mx-auto max-w-5xl space-y-5 pb-10">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[.22em] text-[#65ff45]">AI Practice Studio</p>
          <h1 className="mt-2 flex items-center gap-2 text-3xl font-bold text-white">
            <BrainCircuit className="text-[#65ff45]" /> Quiz Generator
          </h1>
          <p className="mt-2 text-sm text-zinc-400">
            Choose your question count &amp; difficulty — every question comes with 4 plausible options and an explanation.
          </p>
        </div>
        {quiz && questions.length > 0 && (
          <div className="neon-card rounded-xl px-4 py-3 text-sm text-zinc-300">
            Question <b className="text-[#65ff45]">{index + 1}</b> of {questions.length}
          </div>
        )}
      </header>

      {error && (
        <p role="alert" className="rounded-xl border border-red-400/30 bg-red-500/10 p-4 text-sm text-red-200">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="rounded-xl border border-[#39ff14]/30 bg-[#39ff14]/10 px-4 py-3 text-xs text-[#b8ffad]">
          {notice}
        </p>
      )}

      <article className="neon-card flex flex-col gap-3 rounded-[18px] p-4">
        <div className="flex flex-col gap-3 sm:flex-row">
          <select
            value={selected}
            onChange={(event) => setSelected(event.target.value)}
            className="min-w-0 flex-1 rounded-xl border border-white/10 bg-white/[.04] px-4 py-3 text-sm text-white"
          >
            <option value="">Choose processed material</option>
            {pdfs.map((pdf) => (
              <option key={pdf._id} value={pdf._id} disabled={pdf.status !== "completed"}>
                {pdf.title} — {pdf.status}
              </option>
            ))}
          </select>

          <select
            value={count}
            onChange={(e) => setCount(Number(e.target.value))}
            aria-label="Number of questions"
            className="rounded-xl border border-white/10 bg-white/[.04] px-3 py-3 text-sm text-white"
          >
            {COUNT_OPTIONS.map((n) => (
              <option key={n} value={n}>
                {n} questions
              </option>
            ))}
          </select>

          <select
            value={difficulty}
            onChange={(e) => setDifficulty(e.target.value)}
            aria-label="Difficulty"
            className="rounded-xl border border-white/10 bg-white/[.04] px-3 py-3 text-sm text-white"
          >
            {DIFFICULTY_OPTIONS.map((lvl) => (
              <option key={lvl} value={lvl}>
                {lvl}
              </option>
            ))}
          </select>
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => generate({ regenerate: true })}
            disabled={!selected || working}
            className="inline-flex items-center justify-center gap-2 rounded-xl bg-[#39ff14] px-5 py-2.5 text-sm font-bold text-[#071006] transition hover:brightness-110 disabled:bg-zinc-700 disabled:text-zinc-500"
          >
            {working ? <RefreshCw size={16} className="animate-spin" /> : <Sparkles size={17} />}
            {working ? "Generating…" : questions.length ? `New ${count}-Q Quiz` : `Create ${count}-Q Quiz`}
          </button>

          {questions.length > 0 && (
            <button
              type="button"
              onClick={() => generate({ append: true })}
              disabled={!selected || working}
              className="inline-flex items-center justify-center gap-2 rounded-xl border border-[#39ff14]/40 bg-[#39ff14]/10 px-4 py-2.5 text-sm font-semibold text-[#b8ffad] transition hover:bg-[#39ff14]/20 disabled:opacity-50"
            >
              <Plus size={16} /> Add More (+{count})
            </button>
          )}
        </div>
      </article>

      {question && (
        <div className="grid gap-5 lg:grid-cols-[1fr_230px]">
          <article className="neon-card rounded-[18px] p-6 sm:p-8">
            <div className="h-1.5 overflow-hidden rounded-full bg-white/10">
              <div
                className="h-full rounded-full bg-[#39ff14] transition-all"
                style={{ width: `${((index + 1) / questions.length) * 100}%` }}
              />
            </div>

            <div className="mt-7 flex items-center justify-between gap-2">
              <p className="text-xs font-semibold uppercase tracking-[.2em] text-[#65ff45]">Question {index + 1}</p>
              {question.difficulty && (
                <span className="rounded-full border border-white/15 bg-white/[.04] px-2.5 py-0.5 text-[11px] text-zinc-300">
                  {question.difficulty}
                </span>
              )}
            </div>

            <h2 className="mt-4 text-xl font-semibold leading-8 text-white sm:text-2xl">{question.question}</h2>

            <div className="mt-7 grid gap-3">
              {question.options.map((option, optionIndex) => {
                const chosen = answers[index] === option;
                const correct = submitted && option === question.answer;
                const wrong = submitted && chosen && option !== question.answer;
                return (
                  <button
                    type="button"
                    key={`${index}-${option}`}
                    disabled={submitted}
                    onClick={() => setAnswers((state) => ({ ...state, [index]: option }))}
                    className={`flex items-center gap-4 rounded-xl border p-4 text-left text-sm transition ${
                      correct
                        ? "border-[#39ff14] bg-[#39ff14]/15 text-[#b8ffad]"
                        : wrong
                          ? "border-red-400/60 bg-red-500/10 text-red-200"
                          : chosen
                            ? "border-[#39ff14]/60 bg-white/[.06] text-white"
                            : "border-white/10 bg-white/[.02] text-zinc-300 hover:border-white/25"
                    }`}
                  >
                    <span className="grid h-7 w-7 shrink-0 place-items-center rounded-lg border border-current text-xs">
                      {String.fromCharCode(65 + optionIndex)}
                    </span>
                    <span>{option}</span>
                  </button>
                );
              })}
            </div>

            {submitted && question.explanation && (
              <div className="mt-6 rounded-xl border border-[#39ff14]/25 bg-[#39ff14]/[.06] p-4 text-sm leading-6 text-zinc-200">
                <b className="text-[#65ff45]">Explanation: </b>
                {question.explanation}
              </div>
            )}

            <div className="mt-8 flex justify-between gap-3">
              <button
                type="button"
                onClick={() => setIndex((value) => Math.max(0, value - 1))}
                disabled={index === 0}
                className="rounded-xl border border-white/10 px-4 py-2 text-sm text-zinc-300 disabled:opacity-30"
              >
                Previous
              </button>
              {index < questions.length - 1 ? (
                <button
                  type="button"
                  onClick={() => setIndex((value) => value + 1)}
                  className="inline-flex items-center gap-2 rounded-xl bg-[#39ff14] px-4 py-2 text-sm font-bold text-[#071006]"
                >
                  Next <ChevronRight size={16} />
                </button>
              ) : (
                <button
                  type="button"
                  onClick={submit}
                  disabled={working || submitted}
                  className="rounded-xl bg-[#39ff14] px-4 py-2 text-sm font-bold text-[#071006] disabled:opacity-50"
                >
                  {working ? "Saving…" : submitted ? "Submitted" : "Check answers"}
                </button>
              )}
            </div>
          </article>

          <aside className="neon-card rounded-[18px] p-5">
            <Trophy className="text-[#65ff45]" />
            <h3 className="mt-4 font-semibold text-white">Quiz progress</h3>
            <p className="mt-2 text-sm leading-6 text-zinc-400">
              Submitted attempts are saved to your account and count toward Community ranking.
            </p>
            {submitted && (
              <div className="mt-6 rounded-xl bg-[#39ff14]/10 p-4">
                <p className="text-sm text-zinc-400">Your score</p>
                <p className="mt-1 text-3xl font-bold text-[#65ff45]">
                  {score}/{questions.length}
                </p>
                <p className="mt-2 text-xs text-zinc-400">
                  {attempt?.accuracy ?? Math.round((score / (questions.length || 1)) * 100)}% correct
                </p>
              </div>
            )}
          </aside>
        </div>
      )}
    </section>
  );
}
