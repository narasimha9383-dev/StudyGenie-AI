# StudyGenie‑AI

A **RAG‑first, LLM‑assisted adaptive study assistant.** You upload your study material (text, PDF, or image), and the system answers questions using *your* documents as the primary source of truth — falling back to the language model only when your material doesn't cover the question, and always telling you which mode it used.

- **Retrieval‑first:** every question is embedded and matched against your uploaded material in a vector database before the LLM is involved.
- **Adaptive answering:** depending on how well your material covers the question, the answer comes from one of three modes (see [How it works](#how-it-works)).
- **Private by design:** one user can never retrieve another user's documents (fail‑closed isolation).
- **Runs locally with Qwen:** uses `Qwen/Qwen3.5-0.8B` via pure-Python `transformers` by default — no external `llama.cpp` binary, Ollama daemon, or paid cloud LLM required.

---

## Quick start

> **You start three things — DB -> Flask backend -> frontend.** The Python Flask backend runs the AI/RAG pipeline and local `Qwen/Qwen3.5-0.8B` model directly in-process.

| # | Component | How to start | Port |
|---|-----------|--------------|------|
| 1 | **DB** — MongoDB *(start first)* | Runs as a Windows service; `net start MongoDB` if stopped | 27017 |
| 2 | **Backend** — Python Flask + In-process AI/RAG + Qwen | `cd backend` -> `.venv\Scripts\python.exe app.py` | 5000 |
| 3 | **Frontend** — React/Vite | `cd frontend` -> `npm run dev` | 5173 |

Use two terminals, then open **http://localhost:5173**:

```powershell
# Terminal 1 — Flask backend + AI layer + Qwen
cd C:\java\studygenie-ai\studygenie-ai\backend
.venv\Scripts\python.exe app.py

# Terminal 2 — frontend
cd C:\java\studygenie-ai\studygenie-ai\frontend
npm run dev
```

**Mental model:**

```
You start:            MongoDB  ->  Flask Backend (python app.py)  ->  Frontend (npm run dev)
Backend integrates:   Flask REST API  +  In-process Python RAG  +  Qwen/Qwen3.5-0.8B (transformers)
```

> ⏳ On first run, `transformers` downloads `Qwen/Qwen3.5-0.8B` (`~1.65 GB`) into `HF_HOME` (e.g. `D:\hf_cache`) once.

---

## Tech stack

| Layer | Technology |
|-------|-----------|
| Frontend | React 19 + Vite, Tailwind CSS, Firebase auth |
| Backend | Python Flask REST API (in-process AI & PDF rendering via ReportLab) |
| Database | MongoDB (PyMongo) |
| AI layer | In-process Python 3.12 (`ai/` package) |
| Vector store | ChromaDB (embedded, persistent) |
| Embeddings | `sentence-transformers` — all-MiniLM-L6-v2 (384-dim) |
| LLM | `Qwen/Qwen3.5-0.8B` via Python `transformers` (or optional OpenAI-compatible HTTP endpoint) |

### Ports

| Service | URL |
|---------|-----|
| Frontend (Vite) | http://localhost:5173 |
| Backend (Flask API) | http://localhost:5000 |
| MongoDB | mongodb://localhost:27017 |

---

## Prerequisites

- **Python** 3.10+ (3.12 recommended) for the Flask backend, AI layer, and local Qwen inference
- **Node.js** 18+ (for the React/Vite frontend only)
- **MongoDB** running locally on port 27017 — **required**; the backend refuses to start without it

---

## One-time setup

> Skip any step whose dependencies are already installed.

**1. Flask Backend + AI layer** (creates a virtual environment inside `backend/`):
```powershell
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

**2. Frontend (Node):**
```powershell
cd frontend
npm install
```

**3. Environment files** — copy each example and fill in your own values:
```powershell
copy backend\.env.example backend\.env
copy frontend\.env.example frontend\.env
```
See [Configuration](#configuration) below for what each key does.

**4. MongoDB** — install and start it (e.g. run the MongoDB service, or `mongod`). Confirm it is listening on `27017`.

---

## Running the app

You need **two terminals**. The Flask backend loads the Python AI/RAG pipeline and local Qwen model directly in-process.

**Terminal 1 — Flask backend + AI layer:**
```powershell
cd backend
.venv\Scripts\python.exe app.py
```

**Terminal 2 — frontend:**
```powershell
cd frontend
npm run dev
```

Then open **http://localhost:5173** (Vite opens it automatically).

### What a healthy startup looks like

The backend terminal prints:
```
MongoDB connected.
Flask server running on port 5000
```

Press **Ctrl+C** in the backend terminal to stop.

---

## Configuration

Secrets live in `.env` files that are **not** committed. Templates are provided as `.env.example`.

### `backend/.env`

| Key | Purpose |
|-----|---------|
| `PORT` | Backend port (default 5000) |
| `MONGO_URI` | MongoDB connection string |
| `JWT_SECRET` | Secret for signing auth tokens — use a long random value |
| `LLM_PROVIDER` | `qwen` (default) |
| `LOCAL_LLM_ENABLED` | `true` to use local Qwen in-process |
| `LOCAL_LLM_BASE_URL` | Leave empty for in-process `transformers` Qwen (or set an OpenAI-compatible Qwen `/v1` endpoint) |
| `LOCAL_LLM_MODEL` | Model name (default `Qwen/Qwen3.5-0.8B`) |
| `HF_HOME` | Hugging Face cache directory (e.g. `D:\hf_cache`) |
| `CHROMA_PERSIST_DIRECTORY` | **Absolute** path to the vector store (avoids empty cwd‑relative stores) |
| `CHROMA_COLLECTION_NAME` | Chroma collection name |
| `VECTOR_TOP_K` | How many chunks to retrieve per query |
| `VECTOR_SCORE_THRESHOLD` / `RAG_RELEVANCE_THRESHOLD` | Minimum similarity for a chunk to count as relevant |
| `RAG_MAX_CONTEXT_CHUNKS` | Cap on chunks sent to the LLM |
| `RAG_MAX_CONTEXT_CHARS` | Character budget for the assembled context |
| `RAG_MIN_RELEVANT_CHUNKS` | Minimum relevant chunks required to treat coverage as sufficient |
| `AI_LOG_LEVEL` | Python AI log verbosity (`DEBUG`/`INFO`/`WARNING`/`ERROR`) |

### `frontend/.env`

| Key | Purpose |
|-----|---------|
| `VITE_API_URL` | Backend API base (default `http://localhost:5000/api`) |
| `VITE_FIREBASE_*` | Firebase web config for Google sign‑in |

---

## How it works

Every question flows through a retrieval‑first, adaptive pipeline:

```
User input (text / PDF / image)
   → extract & normalize the QUESTION        (question files are never indexed)
   → embed the query
   → retrieve from ChromaDB (scoped to THIS user + document)
   → hybrid search + rerank
   → classify how well your material covers the question
        │
        ├─ sufficient → RAG_ONLY  (mode "rag")          → answer grounded in your material
        ├─ partial    → RAG + LLM (mode "rag_enriched")  → your material + model reasoning
        └─ none       → LLM_ONLY  (mode "llm")           → model answer + explicit disclosure
   → LLM (with grounding rules in the system prompt)
   → final answer + sources
```

- **SOURCE vs QUERY:** uploaded *study material* is indexed into the vector store; a *question* supplied as a PDF or image is only read for its text and is **never** indexed.
- **Isolation:** if a request has no authenticated user, retrieval is skipped entirely (fail‑closed) rather than searching everyone's data.
- **Grounding:** the LLM is instructed to treat your retrieved material as the primary source of truth and to disclose when it answers from general knowledge.

---

## Project structure

```
studygenie-ai/
├─ backend/                 Python Flask API + In-process AI/RAG + Qwen
│  ├─ app.py                Flask application entrypoint (port 5000)
│  ├─ core/                 Config, PyMongo DB, JWT auth, error handling
│  ├─ routes/               Flask blueprints (auth, pdf, chat, notes, quiz, flashcards, planner)
│  ├─ services/             PDF ingestion, RAG bridge, materials, ReportLab PDF rendering
│  ├─ ai/                   Python AI layer (RAGService, LLMService Qwen, ChromaDB)
│  ├─ tests/                Python Flask & AI unit/integration tests
│  ├─ requirements.txt      Python dependencies
│  └─ .env.example          Backend config template
├─ frontend/                React + Vite app (port 5173)
│  └─ .env.example          Frontend config template
└─ vector_db/               Persistent ChromaDB store
```

---

## Testing

From `backend/`:

```powershell
# All backend + Flask + AI tests
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

From the repository root:

```powershell
# Deterministic PDF layout smoke test
.\backend\.venv\Scripts\python.exe -m unittest tests.test_pdf_layout -v
```

---

## Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| Backend exits with *"MongoDB is unavailable"* | MongoDB isn't running. Start it and confirm port 27017 is listening. |
| `Qwen endpoint is not reachable` | Ensure Ollama is running (`ollama list`) and `ollama pull qwen3.5:4b` has been pulled. |
| AI answers say the provider is unavailable | Check `LOCAL_LLM_MODEL` or `LOCAL_LLM_BASE_URL` in `backend/.env`. |
| Frontend can't reach the API / CORS error | Check `VITE_API_URL` in `frontend/.env` and verify Flask is listening on port 5000. |
| Chroma returns no results | Confirm `CHROMA_PERSIST_DIRECTORY` points to the populated `vector_db/chroma` store. |

---

## Security

- **Never commit `.env` files.** Only the `.env.example` templates belong in version control.
- The AI layer logs only counts and scores — never your question text or document contents — and never returns internal stack traces to the frontend.
