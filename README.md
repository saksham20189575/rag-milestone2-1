# Mutual Fund FAQ Assistant (Facts-Only Q&A)

**Facts-only. No investment advice.**

Local RAG assistant for factual questions about five HDFC Mutual Fund schemes, grounded on curated Groww scheme pages with code-enforced compliance guardrails.

## Daily Groww refresh (GitHub Actions)

Phase 5 keeps the Groww-backed corpus fresh without manual ingestion.

| Item | Value |
| --- | --- |
| Workflow | [`.github/workflows/daily-ingest.yml`](.github/workflows/daily-ingest.yml) |
| Schedule | **Every day at 10:30 AM IST** (`cron: "0 5 * * *"` UTC) |
| Manual run | Actions → **Daily Groww Ingest** → **Run workflow** (`workflow_dispatch`) |
| Command | `uv run python -m src.ingestion.pipeline --refresh` |
| Smoke check | `uv run python scripts/smoke_ingest.py` |

### What the job does

1. Installs Python deps with `uv sync --frozen` (no `GROQ_API_KEY` required — embeddings are local BGE).
2. Re-fetches every active Groww URL in `data/sources.yaml` and runs the **full** offline pipeline: fetch → parse → processed store → chunk → embed → SQLite + ChromaDB + BM25 (rebuild-then-swap).
3. Fails if any source errors or the post-run smoke check finds a missing Groww `source_id` / required topic (`expense_ratio`, `exit_load`, `min_sip`, `riskometer`, `benchmark`) or a zero-chunk index.
4. Commits updates under `data/processed/`, `data/chunks/`, and `data/index/` when content hashes change. Unchanged refreshes succeed without creating an empty commit.
5. Leaves `data/raw/` untracked (ephemeral fetch cache only).

### Disable or change the schedule

- **Disable cron:** in the workflow file, comment out / remove the `schedule:` block (keep `workflow_dispatch` for manual refreshes), or disable the workflow in the GitHub Actions UI.
- **Change time:** GitHub cron is UTC. For a different IST time, convert with `IST = UTC + 5:30` (example: 10:30 AM IST → `0 5 * * *`).

### Rate-limit / ToS note

The job runs **once per day**, fetches Groww sequentially, and uses the polite User-Agent already configured in `src/ingestion/fetcher.py`. Do not tighten the cron to more frequent intervals without reviewing Groww access expectations.

### Local equivalent

```bash
uv sync --frozen
uv run python -m src.ingestion.pipeline --refresh
uv run python scripts/smoke_ingest.py
```

## Quick start (app)

```bash
cp .env.example .env   # set GROQ_API_KEY for chat; ingestion does not need it
uv sync --frozen
uv run uvicorn src.api.main:app --reload
```

Open `http://localhost:8000`. See [`docs/architecture.md`](docs/architecture.md) and [`docs/implementation-plan.md`](docs/implementation-plan.md) for the full system design.

## Deploy on Render

Full runbook: [`docs/deployment-plan.md`](docs/deployment-plan.md).

| Item | Value |
| --- | --- |
| Blueprint | [`render.yaml`](render.yaml) (Docker Web Service, **standard** plan ≥2 GB RAM) |
| Image | [`Dockerfile`](Dockerfile) — ships `data/index` + pre-downloads BGE-small |
| Health check | `GET /api/health` (HTTP **503** until indexes are ready) |
| Secret | Set `GROQ_API_KEY` in the Render dashboard after Blueprint create |
| Corpus refresh | GitHub Actions daily ingest commits indexes → Render **auto-deploy** |

### Blueprint deploy

1. Push this repo (including `data/processed/`, `data/chunks/`, `data/index/`) to GitHub/GitLab.
2. Render → **New** → **Blueprint** → select the repo (uses `render.yaml`).
3. When prompted, set **`GROQ_API_KEY`**.
4. After deploy: open the service URL; confirm `GET /api/health` returns `status: ok` and `index_ready: true`.

### Local Docker parity

```bash
docker build -t mf-faq-assistant .
docker run --rm -p 8000:8000 -e GROQ_API_KEY=gsk_... mf-faq-assistant
```

Public URL: add here once the Render service is live.
