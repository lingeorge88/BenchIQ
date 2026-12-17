# 🧪 BenchIQ

**A multimodal, voice-enabled agentic RAG assistant that helps medical lab professionals find the right procedure, figure or answer across their analyzer manuals and test-kit inserts, instead of digging through paper binders and keyword search.**

![BenchIQ screenshot](AppScreenshot.png)

> ⚠️ **Disclaimer.** BenchIQ is a course project and a reference aid only. It is not a medical device and must not be used to make diagnostic, clinical or patient-reporting decisions. Always verify answers against your lab's current, controlled SOPs and the manufacturer's instructions.

---

## Contents

1. [🦉 What it is](#1--what-it-is)
2. [🐘 Why we built it](#2--why-we-built-it)
3. [🦫 System architecture](#3--system-architecture)
4. [🧰 Dependencies](#4--dependencies)
5. [📋 Prerequisites](#5--prerequisites)
6. [⚙️ Installation](#6-️-installation)
7. [▶️ Execution commands](#7-️-execution-commands)
8. [📊 Evaluation](#8--evaluation)
9. [🗂️ Repository layout](#9-️-repository-layout)
10. [🐎 Original project plan](#10--original-project-plan)

---

## 1. 🦉 What it is

**BenchIQ** lets a lab scientist ask a question by text or by voice and get a grounded, cited answer from the lab's own documents. When a diagram helps (a screen, a reagent layout, how to read a test window), the relevant **figure from the manual** is returned with the answer.

- **Multimodal ingestion.** Text is chunked and embedded. Figures are extracted from the PDFs and captioned by a vision-language model, then indexed by both their caption and their pixels.
- **Agentic retrieval.** A tool-calling agent decides each turn whether to search the manuals, search figures, search the web or ask a clarifying question. It can search more than once, and it says so when the documents don't cover the question.
- **Voice mode.** Speak the question and hear the answer read back, for hands-busy bench work.
- **A usable app.** Streaming answers, page-level citations, inline figures, multi-session chat history and per-session rate limits.

The knowledge base holds five public documents: Beckman Coulter AU5800 (AU5812), AU680 and UniCel DxI 800 instructions for use, the Sure-Vue Mono test insert and the Alere hCG test insert. In total that is 1,491 text chunks and 633 figures.

## 2. 🐘 Why we built it

Medical labs run many assays on many analyzers and test kits, and each one is governed by a dense manual or SOP. Finding one answer today is slow:

- **Paper binders.** Many labs still keep SOPs and manuals on paper. You have to find the binder, then flip to the page.
- **Keyword-only search.** Document-control systems match literal keywords, not meaning, so you must remember the manual's exact wording.
- **Near-identical files.** Shared document stores hold thousands of files with near-duplicate names.
- **Figures are invisible.** Text search can't find the diagram you need.

BenchIQ lets you ask in plain language, follow up, and get the exact passage and figure, cited, across all documents at once. The same approach carries over to any field that runs on SOPs and manuals: nursing, manufacturing QA, field service, compliance.

## 3. 🦫 System architecture

```mermaid
flowchart LR
    subgraph Offline["Offline ingestion (scripts/)"]
        PDF[PDF manuals & inserts] --> TXT["Text: PyPDF → 1,500-char chunks<br/>→ gemini-embedding-001 (2048-d)"]
        PDF --> FIG["Figures: PyMuPDF extract → Gemini caption<br/>→ caption + multimodal (1408-d) embeddings"]
    end
    TXT --> FS[(Firestore<br/>vector search)]
    FIG --> FS
    TXT --> BM[BM25 cache]

    U[🔬 Lab scientist] -->|text / voice| UI[React chat UI]
    UI -->|SSE| API[FastAPI on Cloud Run]
    API --> AG["Google ADK agent<br/>Gemini 3.5 Flash-Lite"]
    AG -->|search_knowledge_base| KB["Dense + BM25 → Vertex semantic ranker"]
    AG -->|search_figures| FR["Caption + image vectors fused with RRF"]
    AG -->|web_search| TV[Tavily]
    AG -->|ask_clarification| UI
    KB --> FS
    KB --> BM
    FR --> FS
    API --> SES[(Firestore sessions<br/>& rate limits)]
```

| Layer | What we used |
|---|---|
| Agent | Google ADK `LlmAgent` on **Gemini 3.5 Flash-Lite** (thinking MEDIUM) with 4 tools |
| Text retrieval | gemini-embedding-001 (2048-d) in **Firestore vector search** (cosine, top 20) + in-memory **BM25**, merged and reranked by the **Vertex AI semantic ranker** (top 5) |
| Figure retrieval | Caption embedding + **multimodalembedding@001** image embedding, fused with **Reciprocal Rank Fusion** (k = 60) |
| Voice | Speech-to-text via Gemini; text-to-speech via **Cloud Text-to-Speech** (Chirp 3 HD) |
| Backend | **FastAPI** with server-sent events; Firestore-backed ADK sessions and rate limits |
| Frontend | **React 19** + MUI, served by the same container |
| Hosting | **Cloud Run** (scales to zero), secrets in **Secret Manager** |

## 4. 🧰 Dependencies

**Backend (Python 3.12)**: [`backend/requirements.txt`](backend/requirements.txt)

| Package | Purpose |
|---|---|
| `google-adk` 2.8.0 | Agent framework (tool calling, sessions, streaming) |
| `google-genai` | Gemini models and gemini-embedding-001 |
| `google-cloud-aiplatform` 2.12.0 | Vertex multimodal embeddings (figure image search) |
| `google-cloud-firestore` | Vector store, chat sessions, rate limits |
| `google-cloud-discoveryengine` | Vertex AI semantic ranker (reranking) |
| `google-cloud-texttospeech` | Voice answers |
| `google-cloud-secret-manager` | API keys in production |
| `fastapi` 0.141.1, `uvicorn[standard]` | Web server and SSE streaming |
| `langchain-community` 0.3.26, `langchain-core`, `pypdf` 5.6.1 | PDF loading and text chunking |
| `rank-bm25` | Keyword (BM25) retrieval |
| `tavily-python` | Web search tool |
| `python-dotenv` | Loads `.env` locally |

**Offline tooling only**: [`backend/requirements-dev.txt`](backend/requirements-dev.txt) adds `pymupdf` 2.2 (figure extraction), `pillow` 13.0.0 (image resizing) and `pytest`. These are not installed in the Cloud Run image.

**Frontend (Node 22)**: [`frontend/package.json`](frontend/package.json): `react` 19, `react-dom`, `react-markdown`, `@mui/material` 7, `@mui/icons-material`, `react-scripts` 5.

## 5. 📋 Prerequisites

- **Python 3.12** and **Node.js 22** (with npm)
- **Google Cloud SDK** (`gcloud`), logged in with Application Default Credentials
- A **Google Cloud project** with billing enabled and a **Firestore database in Native mode** (the `(default)` database)
- A **Tavily API key** (free tier, 1,000 credits per month) for the web-search tool. This is optional; without it, web search is disabled.
- **Docker** is optional, and only needed if you want to build the container image yourself.

## 6. ⚙️ Installation

### 6.1 Clone and install

```bash
git clone <this-repo-url> CS6180 && cd CS6180

# Backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements-dev.txt     # runtime deps + PyMuPDF, Pillow, pytest

# Frontend
cd frontend && npm install && cd ..
```

### 6.2 Google Cloud setup

```bash
gcloud auth login
gcloud auth application-default login
gcloud config set project <PROJECT_ID>

gcloud services enable aiplatform.googleapis.com firestore.googleapis.com \
  discoveryengine.googleapis.com texttospeech.googleapis.com \
  secretmanager.googleapis.com run.googleapis.com cloudbuild.googleapis.com

# Firestore (Native mode), if the project doesn't have one yet
gcloud firestore databases create --location=us-west1

# Vector indexes: one for text chunks, two for figures (caption + image)
gcloud firestore indexes composite create --collection-group=medical_chunks --query-scope=COLLECTION \
  --field-config='field-path=embedding,vector-config={"dimension":"2048","flat":"{}"}'
gcloud firestore indexes composite create --collection-group=medical_figures --query-scope=COLLECTION \
  --field-config='field-path=caption_embedding,vector-config={"dimension":"2048","flat":"{}"}'
gcloud firestore indexes composite create --collection-group=medical_figures --query-scope=COLLECTION \
  --field-config='field-path=image_embedding,vector-config={"dimension":"1408","flat":"{}"}'
```

### 6.3 Environment variables

Create `.env` in the repo root (it is git-ignored):

```bash
GOOGLE_CLOUD_PROJECT=<PROJECT_ID>
GOOGLE_CLOUD_LOCATION=global          # Gemini models are served from the global endpoint
GOOGLE_GENAI_USE_VERTEXAI=True
EMBEDDING_LOCATION=us-west1
TAVILY_API_KEY=<optional>
```

Other settings have defaults in [`backend/app/config.py`](backend/app/config.py) and can be overridden in the same way:

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Default agent model |
| `THINKING_LEVEL` | `MEDIUM` | Gemini thinking level |
| `DAILY_REQUEST_LIMIT` | `5` | Questions per chat session per 24 h |
| `GLOBAL_DAILY_REQUEST_LIMIT` | `300` | Questions for the whole app per 24 h |
| `ALLOWED_ORIGINS` | `http://localhost:3000,http://localhost:8080` | CORS origins |
| `ENVIRONMENT` | `development` | Set to `production` on Cloud Run, which reads secrets from Secret Manager |

### 6.4 Build the knowledge base (one time)

The source PDFs are in [`data/`](data). Run both scripts from `backend/`:

```bash
cd backend
python -m scripts.ingest              # text: chunks + embeddings -> Firestore, writes bm25_cache.pkl
python -m scripts.ingest_figures      # figures: extract, caption, embed -> Firestore + static/figures/
cd ..
```

- **Warning:** `scripts.ingest` with no flags **clears** the `medical_chunks` collection first. Use `--append --file <name>.pdf` to add one PDF.
- `scripts.ingest_figures --source <name>.pdf --limit 5 --dry-run` previews captions without writing anything.
- A full figure ingestion of the five documents cost about $0.45 in captioning calls.

## 7. ▶️ Execution commands

### Run locally (two terminals)

```bash
# Terminal 1: backend API on :8080
source .venv/bin/activate
cd backend && uvicorn app.main:app --reload --port 8080
```

```bash
# Terminal 2: React dev server on :3000, pointed at the backend
cd frontend && REACT_APP_API_URL=http://localhost:8080 npm start
```

Open <http://localhost:3000>.

**Single server instead:** run `cd frontend && npm run build`, then start only the backend and open <http://localhost:8080>. The backend serves `frontend/build`.

### Tests

```bash
cd backend && python -m pytest -q
cd frontend && CI=true npm test
```

### Deploy to Cloud Run

The app runs as the Cloud Run service **`benchiq`** in **`us-west1`** (project `medical-lab-chatbot`). Images are built locally with Docker and pushed to the Artifact Registry repository `us-west1-docker.pkg.dev/medical-lab-chatbot/benchiq`, tagged `app:v1`, `app:v2` and so on.

`backend/static/figures/` and `backend/bm25_cache.pkl` are produced by ingestion and are git-ignored, so run section 6.4 before building. The image copies both from your working tree, along with `frontend/build/`.

**Every release** (bump the tag each time):

```bash
TAG=v5
IMAGE=us-west1-docker.pkg.dev/medical-lab-chatbot/benchiq/app:$TAG

(cd frontend && npm run build)
docker build --platform linux/amd64 -t $IMAGE .     # Cloud Run needs amd64 (Apple Silicon builds arm64 by default)
docker push $IMAGE
gcloud run deploy benchiq --image $IMAGE --region us-west1
```

Deploying with only `--image` keeps every other setting of the service. If the push is refused, run `gcloud auth configure-docker us-west1-docker.pkg.dev` once.

**First deploy only** (creates the repository and sets the full configuration):

```bash
gcloud artifacts repositories create benchiq --repository-format=docker --location=us-west1

gcloud run deploy benchiq --image $IMAGE --region us-west1 --allow-unauthenticated \
  --service-account medical-chat-runner@medical-lab-chatbot.iam.gserviceaccount.com \
  --cpu 1 --memory 1Gi --timeout 150 --max-instances 3 --cpu-boost \
  --set-env-vars ENVIRONMENT=production,GOOGLE_CLOUD_PROJECT=medical-lab-chatbot,GOOGLE_CLOUD_LOCATION=global,GOOGLE_GENAI_USE_VERTEXAI=True,EMBEDDING_LOCATION=us-west1,GEMINI_MODEL=gemini-3.5-flash-lite,THINKING_LEVEL=MEDIUM \
  --set-secrets TAVILY_API_KEY=tavily-api-key:latest
```

- **Settings:** `--max-instances 3` caps spend, `--timeout 150` covers the 120 s generation timeout, and `--cpu-boost` speeds up container start.
- **Service account:** `medical-chat-runner` has the Vertex AI User, Cloud Datastore User, Discovery Engine Viewer (for the ranker), Secret Manager Secret Accessor and Logs Writer roles. The `tavily-api-key` secret must exist in Secret Manager.
- **Check a release:** `curl https://benchiq-iddh5pfxza-uw.a.run.app/warmup` should return `{"status":"warm"}`.
- **Cold starts:** the service scales to zero, so the first visit after an idle period starts a new instance. The page loads straight away, and the figure-search model warms up in the background while you type.
- **Demo day:** add `--min-instances=1` to the deploy, then afterwards run `gcloud run services update benchiq --region us-west1 --min-instances=0`, because an always-on instance is billed while idle.

## 8. 📊 Evaluation

A hand-scored, 39-question golden set made up of 26 text, 9 figure and 4 out-of-scope questions. There is no LLM judge. Results and method are in [`reports/eval/`](reports/eval/README.md).

| Metric | Result |
|---|---|
| Correctness / faithfulness (1–5, hand-scored) | 4.82 / 4.97 |
| Right figure shown | 89% |
| Out-of-scope questions declined | 3 / 3 |
| Latency p50 / p95 | 8.5 s / 19.9 s |
| Cost | ≈ $0.007 per question |

Reproduce:

```bash
cd backend
python -m eval.run_eval --run <name>    # retrieval + figure ablations, agent answers
python -m eval.score --run <name>       # score every answer by hand -> summary.md
```

## 9. 🗂️ Repository layout

```
backend/
  app/
    agent/         ADK agent, tools, system instructions
    api/           /chat/stream (SSE), /models, /quota, /stt, /tts, /health, /warmup
    retrieval/     text (dense + BM25 + reranker) and figure (caption + image, RRF) retrievers
    sessions/      Firestore-backed ADK session service
    rate_limit/    layered per-session / per-IP / global limits
  scripts/         ingest.py (text), ingest_figures.py (figures)
  eval/            golden set, harness, hand scoring, reports
  tests/           pytest suite
frontend/          React chat UI (text, voice, inline figures)
data/              source PDFs
docs/              design notes
reports/           progress report, evaluation results
Dockerfile         Cloud Run image (backend + built frontend)
```

## 10. 🐎 Original project plan

<details>
<summary>Milestones as planned at the start of the term</summary>

| Milestone | Target | Scope |
|---|---|---|
| **M0 — Project setup & scaffolding** | **Week 5** | Repo + CI skeleton; backend (FastAPI + SSE) and frontend (React) scaffolds wired end-to-end; LLM + embedding provider integration; a hello-world build deployed to Cloud Run; corpus collection begun. |
| **M1 — Agentic retrieval core** | **Weeks 6–7** | Tool-calling agent stood up (plan → retrieve → answer); vector store + text ingestion so the agent answers from a few documents with citations; basic chat UI talking to the agent end-to-end. |
| **M2 — Multimodal ingestion + retrieval** | **Week 8** | Ingestion extended to figures/diagrams (figure↔text linking, captioning); hybrid retrieval returning cited answers with inline diagrams; full initial corpus ingested. |
| **M3 — Voice + app polish + eval harness** | **Week 11** | Voice mode (STT in, TTS out); polished chat UI (streaming, citations, inline figures, source scoping); golden set authored and eval harness running with first results. |
| **M4 — Scaling eval + polish** | **Week 14** | Document-scaling and hybrid-vs-dense experiments; light multimodal eval; UI polish and visible abstention; final report, demo, docs. |

</details>

See [LICENSE](LICENSE).
