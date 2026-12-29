import { useEffect, useState } from "react";
import { Layers3, Plus, RefreshCw, RotateCcw, Sparkles, Trash2 } from "lucide-react";
import api from "../api/axios";

const COUNT_OPTIONS = [5, 10, 15, 20];

const difficultyBadge = (difficulty) => {
  switch (difficulty) {
    case "Easy":
      return "border-emerald-400/30 bg-emerald-400/10 text-emerald-300";
    case "Hard":
      return "border-purple-400/30 bg-purple-400/10 text-purple-300";
    default:
      return "border-amber-400/30 bg-amber-400/10 text-amber-200";
  }
};

export default function Flashcards() {
  const [pdfs, setPdfs] = useState([]);
  const [selected, setSelected] = useState("");
  const [count, setCount] = useState(10);
  const [cards, setCards] = useState([]);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [flipped, setFlipped] = useState({});

  useEffect(() => {
    api
      .get("/pdf")
      .then(({ data }) => {
        setPdfs(data);
        const ready = data.find((p) => p.status === "completed") || data[0];
        if (ready) setSelected(ready._id);
      })
      .catch((e) => setError(e.response?.data?.message || "Could not load materials."))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    if (!selected) {
      setCards([]);
      return;
    }
    setNotice("");
    setFlipped({});
    api
      .get(`/flashcards/${selected}`)
      .then(({ data }) => setCards(data.flashcards || []))
      .catch((e) => setError(e.response?.data?.message || "Could not load flashcards."));
  }, [selected]);

  const generate = async ({ append = false, regenerate = false } = {}) => {
    if (!selected) return;
    setWorking(true);
    setError("");
    setNotice("");
    try {
      const { data } = await api.post("/flashcards/generate", {
        pdfId: selected,
        count,
        append,
        regenerate,
      });
      const updatedDeck = data.flashcards || [];
      setCards(updatedDeck);
      const added = Number(data.addedCount ?? updatedDeck.length);
      const sourceLabel = data.generator === "ai" ? "AI" : "source-extracted";
      if (append) {
        setNotice(
          added > 0
            ? `Added ${added} new ${sourceLabel} flashcards (${updatedDeck.length} total).`
            : data.message || "No additional unique concepts found in this material."
        );
      } else {
        setFlipped({});
        setNotice(`Generated ${updatedDeck.length} ${sourceLabel} flashcards.`);
      }
    } catch (e) {
      setError(e.response?.data?.message || "Could not generate flashcards.");
    } finally {
      setWorking(false);
    }
  };

  const updateCard = async (card) => {
    try {
      const { data } = await api.put(`/flashcards/${card._id}`, { isLearned: !card.isLearned });
      setCards((all) => all.map((item) => (item._id === card._id ? data.flashcard : item)));
    } catch (e) {
      setError(e.response?.data?.message || "Could not update card.");
    }
  };

  const removeCard = async (cardId) => {
    try {
      await api.delete(`/flashcards/${cardId}`);
      setCards((all) => all.filter((item) => item._id !== cardId));
    } catch (e) {
      setError(e.response?.data?.message || "Could not delete card.");
    }
  };

  const mastered = cards.filter((card) => card.isLearned).length;

  return (
    <section className="mx-auto max-w-7xl space-y-5 pb-10">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[.22em] text-[#65ff45]">AI Active Recall</p>
          <h1 className="mt-2 flex items-center gap-2 text-3xl font-bold text-white">
            <Layers3 className="text-[#65ff45]" /> Flashcards
          </h1>
          <p className="mt-2 text-sm text-zinc-400">
            Generate exam-ready conceptual flashcards and tap <b className="text-zinc-200">Generate More</b> anytime to expand your deck without repeats.
          </p>
        </div>
        <div className="neon-card rounded-xl px-4 py-3 text-sm text-zinc-300">
          <b className="text-[#65ff45]">
            {mastered}/{cards.length}
          </b>{" "}
          cards mastered
        </div>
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

      <article className="neon-card flex flex-col gap-3 rounded-[18px] p-4 lg:flex-row lg:items-center">
        <select
          value={selected}
          onChange={(e) => setSelected(e.target.value)}
          disabled={loading}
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
          aria-label="Number of flashcards"
          className="rounded-xl border border-white/10 bg-white/[.04] px-3 py-3 text-sm text-white"
        >
          {COUNT_OPTIONS.map((n) => (
            <option key={n} value={n}>
              {n} cards
            </option>
          ))}
        </select>

        <div className="flex flex-wrap gap-2">
          {cards.length > 0 ? (
            <>
              <button
                type="button"
                onClick={() => generate({ append: true })}
                disabled={!selected || working}
                className="inline-flex flex-1 items-center justify-center gap-2 rounded-xl bg-[#39ff14] px-5 py-3 text-sm font-bold text-[#071006] transition hover:brightness-110 disabled:bg-zinc-700 disabled:text-zinc-500 sm:flex-none"
              >
                {working ? <RefreshCw size={16} className="animate-spin" /> : <Plus size={17} />}
                {working ? "Generating…" : `Generate More (+${count})`}
              </button>
              <button
                type="button"
                onClick={() => generate({ regenerate: true })}
                disabled={!selected || working}
                className="inline-flex items-center justify-center gap-2 rounded-xl border border-white/15 px-4 py-3 text-sm font-medium text-zinc-200 transition hover:border-[#39ff14]/45 hover:text-[#65ff45] disabled:opacity-50"
              >
                <Sparkles size={16} /> Fresh deck
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={() => generate({ regenerate: true })}
              disabled={!selected || working}
              className="inline-flex flex-1 items-center justify-center gap-2 rounded-xl bg-[#39ff14] px-5 py-3 text-sm font-bold text-[#071006] transition hover:brightness-110 disabled:bg-zinc-700 disabled:text-zinc-500 sm:flex-none"
            >
              {working ? <RefreshCw size={16} className="animate-spin" /> : <Sparkles size={17} />}
              {working ? "Generating…" : `Generate ${count} cards`}
            </button>
          )}
        </div>
      </article>

      {!loading && selected && !cards.length ? (
        <div className="neon-card rounded-[18px] p-10 text-center text-zinc-400">
          No cards in this deck yet. Pick a card count and tap <b className="text-[#65ff45]">Generate</b> to build an AI flashcard deck.
        </div>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {cards.map((card, index) => (
            <article
              key={card._id}
              className="neon-card group flex min-h-[240px] flex-col rounded-[18px] p-5 transition duration-300 hover:-translate-y-1 hover:border-[#39ff14]/35"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="rounded-full bg-[#39ff14]/10 px-2.5 py-1 text-xs font-medium text-[#65ff45]">
                  {card.isLearned ? "Mastered" : `Card ${index + 1}`}
                </span>
                <div className="flex items-center gap-2">
                  <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${difficultyBadge(card.difficulty)}`}>
                    {card.difficulty || "Medium"}
                  </span>
                  <button
                    type="button"
                    onClick={() => removeCard(card._id)}
                    aria-label="Delete flashcard"
                    className="rounded-lg p-1 text-zinc-600 transition hover:bg-red-500/10 hover:text-red-300"
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              </div>

              <p className="mt-6 text-xs uppercase tracking-[.16em] text-zinc-500">
                {flipped[card._id] ? "Answer" : "Question"}
              </p>
              <h2 className="mt-2.5 flex-1 text-base font-semibold leading-6 text-white">
                {flipped[card._id] ? card.answer : card.question}
              </h2>

              <div className="mt-6 flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => setFlipped((state) => ({ ...state, [card._id]: !state[card._id] }))}
                  className="inline-flex items-center gap-2 rounded-lg border border-white/10 px-3 py-2 text-xs font-medium text-zinc-200 transition hover:border-[#39ff14]/40 hover:text-[#65ff45]"
                >
                  <RotateCcw size={14} /> Flip
                </button>
                <button
                  type="button"
                  onClick={() => updateCard(card)}
                  className="rounded-lg bg-white/[.06] px-3 py-2 text-xs font-medium text-zinc-200 transition hover:text-[#65ff45]"
                >
                  {card.isLearned ? "Review again" : "Mark learned"}
                </button>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
