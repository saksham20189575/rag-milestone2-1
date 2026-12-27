# Deployment Plan: Render (Mutual Fund FAQ Assistant)

> How to run the full online query app (FastAPI + FundFacts UI + local RAG indexes) on [Render](https://render.com).
>
> Complements [`architecture.md`](./architecture.md) and [`implementation-plan.md`](./implementation-plan.md). Daily Groww corpus refresh stays on **GitHub Actions** (Phase 5); Render hosts the always-on (or on-demand) query service.

---

## 1. Goal & Scope

| In scope on Render | Out of scope on Render (default) |
| --- | --- |
| FastAPI app (`src.api.main:app`) | Full offline ingest (`python -m src.ingestion.pipeline --refresh`) |
| Static UI at `/` | Writing new corpus files at runtime |
| Read-only use of shipped `data/index/`, `data/chunks/`, `data/processed/` | Persistent disk for indexes (not required if corpus is in git) |
| Groq LLM via env secrets | Local Ollama or other self-hosted LLMs |

**Success criteria:** public HTTPS URL serves the UI; `GET /api/health` returns `status: ok` with `index_ready: true`; factual `POST /api/chat` returns a grounded answer with citation + footer.

---

## 2. Why Render Fits

This project is a **single long-lived Python process** with:

- Local SQLite + ChromaDB + BM25 under `data/index/`
- Local BGE embeddings (`sentence-transformers` / PyTorch)
- Minimal static UI mounted by FastAPI

Render Web Services match that model (unlike Vercel serverless). The curated corpus is small (~1 MB under `data/index/` plus processed/chunks), so indexes can ship with each deploy instead of a network volume.

```mermaid
flowchart LR
  subgraph GHA["GitHub Actions (daily)"]
    Cron[Cron 10:30 IST] --> Ingest[Ingestion --refresh]
    Ingest --> Commit[Commit data/processed<br/>data/chunks data/index]
  end

  subgraph Render["Render Web Service (Docker)"]
    Build[Dockerfile: uv sync + BGE warmup] --> Start[uvicorn on $PORT]
    Start --> API[FastAPI + UI]
    API --> Index[(Shipped data/index)]
    API --> Groq[Groq API]
    API --> HF[Baked HF cache]
  end

  Commit -->|push / auto-deploy| Build
```

---

## 3. Prerequisites

1. **Git remote** — Render deploys from GitHub/GitLab. Push this repo (including tracked corpus dirs) to a remote Render can access.
2. **Tracked corpus** — Ensure `data/processed/`, `data/chunks/`, and `data/index/` are committed (see `.gitignore` notes and Phase 5 workflow). A clone without indexes will boot but `/api/health` stays `unready`.
3. **Groq API key** — Required for live chat (`GROQ_API_KEY`). Embeddings use local BGE; no embedding cloud key.
4. **Python 3.11–3.13** — Matches `pyproject.toml` (`requires-python = ">=3.11,<3.14"`). Prefer **3.12** to match the ingest workflow.
5. **Render account** — Paid plan with **≥1–2 GB RAM** strongly recommended (see §4).

---

## 4. Instance Sizing

| Resource | Recommendation | Why |
| --- | --- | --- |
| **RAM** | **1 GB minimum; 2 GB preferred** | PyTorch + `BAAI/bge-small-en-v1.5` + Chroma + FastAPI; 512 MB free tier often OOMs |
| **CPU** | 1 shared/vCPU is enough | Query volume is low; bottleneck is LLM + first embedding load |
| **Disk** | Instance disk is fine | Corpus ~1 MB; HF model cache ~tens–hundreds of MB after first download |
| **Persistent disk** | **Not required** (default) | Indexes come from git; chat does not mutate `data/index/` |
| **Region** | Closest to users (or India-adjacent if offered) | Lower latency to Groq + end users |
| **Plan type** | Starter+ / always-on preferred | Free tier spins down → cold start reloads BGE (slow first request) |

**Do not** run the full daily ingest on a 512 MB–1 GB web instance; keep ingest on GitHub Actions (already sized for torch + rebuild).

---

## 5. Deployment Approach (Recommended)

### 5.1 Service type

Create a **Web Service** (not Static Site, not Background Worker).

| Setting | Value |
| --- | --- |
| **Runtime** | **Docker** via [`Dockerfile`](../Dockerfile) (preferred; Blueprint in [`render.yaml`](../render.yaml)) |
| **Root directory** | Repository root |
| **Build / start** | Image `CMD` runs `uvicorn` on `$PORT` (native Python alternative: §5.2–5.3) |
| **Health check path** | `/api/health` (HTTP **503** when `index_ready` is false) |
| **Auto-deploy** | On for the default branch (so GHA corpus commits redeploy the app) |

### 5.2 Build command (native Python)

Install [uv](https://github.com/astral-sh/uv) and sync the lockfile:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh && export PATH="$HOME/.local/bin:$PATH" && uv python install 3.12 && uv sync --frozen
```

Notes:

- Prefer `uv sync --frozen` so deploys match `uv.lock`.
- First build downloads PyTorch and (on first model use) the BGE weights — allow a long build / first-boot window.
- Optional: set `HF_HOME=/opt/render/project/src/.cache/huggingface` (or another writable path under the service) so the model cache is predictable across restarts on the same instance filesystem.

### 5.3 Start command

Render injects `PORT`. Bind all interfaces:

```bash
uv run uvicorn src.api.main:app --host 0.0.0.0 --port $PORT
```

Do **not** use `--reload` in production.

### 5.4 Health check

- Path: `/api/health`
- Expect HTTP 200 with JSON roughly:

```json
{
  "status": "ok",
  "index_ready": true,
  "document_count": 5,
  "chunk_count": 35,
  "corpus_last_updated": "YYYY-MM-DD"
}
```

`GET /api/health` returns **HTTP 503** (with the same JSON body) when `index_ready` is false (`unready` or `degraded`), so Render’s probe fails closed until the corpus is present and aligned. When ready, expect HTTP 200 and `status: ok`.

---

## 6. Environment Variables

Configure in the Render dashboard (or `render.yaml` later). Do **not** commit `.env`.

### Required for chat

| Variable | Example / notes |
| --- | --- |
| `GROQ_API_KEY` | Secret; from Groq console |
| `LLM_PROVIDER` | `groq` (default) |
| `LLM_MODEL` | `openai/gpt-oss-120b` (or current project default) |

### Recommended defaults (match `.env.example`)

| Variable | Value |
| --- | --- |
| `EMBEDDING_PROVIDER` | `bge` |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` |
| `ALLOW_REFERENCE_GROWW` | `true` |
| `FOOTER_TIMEZONE` | `Asia/Kolkata` |
| `MANIFEST_PATH` | `data/sources.yaml` |
| `RAW_DATA_DIR` | `data/raw` |
| `PROCESSED_DATA_DIR` | `data/processed` |
| `CHUNKS_DATA_DIR` | `data/chunks` |
| `INDEX_DIR` | `data/index` |
| `RETRIEVAL_TOP_K` | `4` |
| `MAX_QUERY_LENGTH` | `500` |

### Optional ops

| Variable | Purpose |
| --- | --- |
| `HF_HOME` | Hugging Face cache directory for BGE |
| `LLM_BASE_URL` | Override only if not using default Groq OpenAI-compatible URL |
| `LLM_TIMEOUT_SECONDS` | Default `60`; keep below any Render request timeout expectations |
| Soft LLM budgets (`LLM_RPM_LIMIT`, etc.) | Match Groq free-tier if applicable |

Paths are relative to the service working directory (repo root after build). Keep them as above unless you deliberately relocate the corpus.

---

## 7. Corpus & Daily Refresh Strategy

### 7.1 Default: GitHub Actions owns ingest; Render serves

1. [`.github/workflows/daily-ingest.yml`](../.github/workflows/daily-ingest.yml) runs daily (**10:30 AM IST** / `0 5 * * *` UTC) or via `workflow_dispatch`.
2. Job refreshes Groww sources, rebuilds indexes, smoke-checks, and commits `data/processed`, `data/chunks`, `data/index` when hashes change.
3. Push to the connected branch triggers Render **auto-deploy**.
4. New instance boots with the updated corpus on disk — no runtime ingest on Render.

### 7.2 Pre-deploy checklist for the corpus

- [ ] `data/index/metadata.db`, `data/index/bm25.pkl`, and `data/index/chroma/` exist in the branch Render builds.
- [ ] Local/CI smoke: `uv run python scripts/smoke_ingest.py` passes.
- [ ] After deploy: `GET https://<service>/api/health` → `index_ready: true`.

### 7.3 Optional later: Render Cron Job

Only if you want ingest off GitHub: a **Cron Job** service with the same Docker/native image, command `uv run python -m src.ingestion.pipeline --refresh`, **≥2 GB RAM**, and a **persistent disk** mounted at `data/` (or sync artifacts elsewhere). This is **not** the recommended v1 path — more moving parts than GHA commit + redeploy.

---

## 8. Dockerfile (implemented)

Canonical image: [`Dockerfile`](../Dockerfile) with [`.dockerignore`](../.dockerignore).

| Step | What it does |
| --- | --- |
| Base | `ghcr.io/astral-sh/uv:python3.12-bookworm-slim` |
| Deps | `uv sync --frozen --no-dev --no-install-project` (lockfile-cached layer) |
| Copy | `src/`, `data/sources.yaml`, `data/processed/`, `data/chunks/`, `data/index/` |
| Warmup | Pre-downloads `BAAI/bge-small-en-v1.5` into `HF_HOME` |
| Start | `uvicorn src.api.main:app --host 0.0.0.0 --port ${PORT:-8000}` |

`PYTHONPATH=/app` keeps `src/web` assets resolving from the copied tree. Image excludes `.venv/`, `data/raw/`, tests, and docs.

Local build:

```bash
docker build -t mf-faq-assistant .
docker run --rm -p 8000:8000 -e GROQ_API_KEY=gsk_... mf-faq-assistant
```

---

## 9. `render.yaml` Blueprint (implemented)

Infra-as-code: [`render.yaml`](../render.yaml).

| Field | Value |
| --- | --- |
| `runtime` | `docker` |
| `plan` | `standard` (≈2 GB RAM; lower plans often OOM on torch/BGE) |
| `dockerfilePath` | `./Dockerfile` |
| `healthCheckPath` | `/api/health` |
| `autoDeploy` | `true` |
| `GROQ_API_KEY` | `sync: false` — set in the dashboard after Blueprint create |

Create via Render → **New** → **Blueprint** → select this repo. Downgrade `plan` only if you accept OOM risk; upgrade if metrics show memory pressure.

---

## 10. Step-by-Step Deploy Runbook

1. Push repo (with corpus) to GitHub/GitLab.
2. Render → **New → Blueprint** → connect the repo (applies [`render.yaml`](../render.yaml)), **or** New → Web Service with Docker runtime pointing at [`Dockerfile`](../Dockerfile).
3. Confirm health check `/api/health` and **standard** (2 GB) plan (or equivalent).
4. Set **`GROQ_API_KEY`** (and review other env vars from §6).
5. Deploy; watch build logs for `uv sync`, BGE warmup, and any OOM/kill signals.
6. Open `https://<service>/` — UI loads with disclaimer and example questions.
7. Verify:
   - `GET /api/health` → HTTP 200, `ok` / `index_ready: true`
   - `GET /api/config` → schemes + examples
   - `POST /api/chat` with an expense-ratio / exit-load example → short factual answer + one citation URL + `Last updated from sources: …`
8. Confirm auto-deploy: empty commit or wait for daily ingest push; service rebuilds cleanly.
9. Paste the public URL into `README.md` (“Public URL” under Deploy on Render) when stable.

---

## 11. Verification & Smoke Tests

| Check | How |
| --- | --- |
| Process up | Render metrics / logs show uvicorn listening on `$PORT` |
| Indexes loaded | `/api/health` → `chunk_count > 0`, `index_ready: true` |
| UI | Browser: welcome, 3 examples, persistent disclaimer |
| Factual path | Example Mid Cap expense ratio / Small Cap exit load |
| Guardrails | Advisory query → refusal; PII-like input → privacy refusal |
| Rate limit | Burst >20 chats/min from one IP → HTTP 429 |
| Corpus freshness | After GHA refresh + deploy, `corpus_last_updated` moves forward |

Local parity before pushing:

```bash
uv sync --frozen
uv run python scripts/smoke_ingest.py
uv run uvicorn src.api.main:app --host 0.0.0.0 --port 8000
# then hit /api/health and /api/chat
```

---

## 12. Operations & Troubleshooting

| Symptom | Likely cause | Mitigation |
| --- | --- | --- |
| Deploy killed / exit 137 | OOM during torch/BGE load | Upgrade RAM to 2 GB; stick to `bge-small` (not `bge-large`) |
| First chat very slow | Cold start downloading/loading BGE | Always-on plan; set `HF_HOME`; optional Docker bake of model |
| `index_ready: false` | Corpus not in deploy artifact | Commit `data/index` (+ processed/chunks); confirm build context includes them |
| Chat 503 | Synthesizer init failed (missing Groq key / bad config) | Check `GROQ_API_KEY`, `LLM_PROVIDER`; read Render logs for lifespan exception |
| Stale facts | Auto-deploy off or ingest commit failed | Fix GHA; enable auto-deploy on default branch |
| Groq 429 / empty answers | Provider rate limits | Align soft budgets; upgrade Groq tier; retry with backoff |
| Health OK but UI 404 | `src/web/index.html` missing from package | Ensure web assets are in the deployed tree |

Logging remains **anonymized** (request id, route, status, latency, scheme/response metadata) — do not add raw query logging on Render.

---

## 13. Security & Compliance Notes

- Store `GROQ_API_KEY` only in Render secrets; rotate if exposed.
- Public service: rely on existing PII gate, advisory/performance router, and chat rate limit (20 req / 60s / IP). Add Render WAF / IP allowlist only if the deployment must be private.
- No user accounts or conversation persistence by design — each chat is single-turn.
- Groww ToS: keep ingest at **once per day** via GHA; do not add aggressive Render cron fetching.

---

## 14. Implementation Checklist (Repo Follow-ups)

Ordered work to make Render deploys repeatable (docs-first; code optional):

| # | Task | Status |
| --- | --- | --- |
| 1 | Ensure git remote exists and corpus dirs are tracked on the deploy branch | Pending (ops) |
| 2 | Create Render service from Blueprint / Docker Web Service | Pending (ops) |
| 3 | Configure `GROQ_API_KEY` (and env from §6) in Render dashboard | Pending (ops) |
| 4 | Add `Dockerfile` + `.dockerignore` per §8 | **Done** |
| 5 | Add `render.yaml` Blueprint per §9 | **Done** |
| 6 | “Deploy on Render” section in `README.md` (public URL placeholder) | **Done** |
| 7 | `/api/health` returns 503 when indexes are not ready | **Done** |
| 8 | Confirm GHA daily ingest → push → Render auto-deploy end-to-end | Pending (ops) |

---

## 15. Summary

| Decision | Choice |
| --- | --- |
| Host for online app | **Render Web Service** |
| Host for daily ingest | **GitHub Actions** (existing workflow) |
| Indexes | **Shipped in git**; redeploy on corpus commit |
| Embeddings | **Local BGE small** on the web instance |
| LLM | **Groq** via `GROQ_API_KEY` |
| Minimum practical plan | **≥1–2 GB RAM**, prefer always-on |

This is the lowest-friction path to a public FundFacts URL without redesigning storage or moving off the local-first RAG architecture.
