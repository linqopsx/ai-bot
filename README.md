# AI News Bot

<p align="left">
  <a href="https://github.com/linqopsx/ai-bot/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/linqopsx/ai-bot/actions/workflows/ci.yml/badge.svg" /></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square&logo=fastapi&logoColor=white" />
  <a href="./LICENSE"><img alt="License MIT" src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" /></a>
</p>

<p align="left">
  <strong>English</strong> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a>
</p>

An automated **AI news aggregation, LLM summarization, and daily digest service** — incrementally ingesting RSS/Atom feeds and curated X accounts into SQLite, classifying & summarizing high-signal AI updates (`P0`/`P1`), and exposing curated articles and daily digests via **FastAPI** and an aggregated **RSS feed**.

---

## Pipeline Architecture

```mermaid
flowchart LR
  Sources["RSS / Atom Feeds\n& Curated X Accounts\n(config/sources.yaml)"] --> Fetcher["Incremental Fetchers\nDedup + Selective Full-Text Extraction"]
  Fetcher --> DB[("SQLite\nSQLAlchemy 2.0")]
  DB --> LLM["LLM Summarizer\nJSON Mode · Priority (P0/P1/P2) Filter"]
  LLM --> DB
  DB --> Digest["Daily Digest Builder\nTimezone-Aware Aggregation"]
  DB & Digest --> API["FastAPI Service\n/api/v1/* · /api/v1/feed.xml"]
  Scheduler["APScheduler\nPer-Source Intervals & Daily Cron"] --> Fetcher
  Scheduler --> Digest
```

---

## Quick Start

Requires **Python 3.11+**.

```bash
git clone https://github.com/linqopsx/ai-bot.git
cd ai-bot
python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e ".[test]"
cp .env.example .env
python -m ai_news_bot.cli init-db
pytest -v
```

### Run the Pipeline via CLI

Configure `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` (any OpenAI-compatible Chat Completions endpoint supporting JSON mode) in `.env`, then run:

```bash
ai-news-bot fetch                        # Fetch incremental updates from configured sources
ai-news-bot process                      # Run LLM classification & summarization
ai-news-bot run                          # Fetch + summarize + extract Codex reset radar signals
ai-news-bot reset-radar --out radar.json # Export Codex Reset Radar static snapshot (idempotent)
ai-news-bot digest                       # Build today's daily digest (last 24h)
ai-news-bot digest --date 2026-11-27     # Build/update digest for a specific date
ai-news-bot serve                        # Launch FastAPI server (default :8000)
```

Interactive OpenAPI docs are available at `http://localhost:8000/docs`.

---

## API Overview

### Public Endpoints

| Endpoint | Description |
| :--- | :--- |
| `GET /api/v1/articles` | Paginated published articles (`priority`, `category`, `region`, `tag`, `q`, `since`) |
| `GET /api/v1/articles/{id}` | Detailed article summary & metadata |
| `GET /api/v1/digests/latest` | Latest daily digest with associated articles |
| `GET /api/v1/digests` | Paginated digest archive |
| `GET /api/v1/meta/filters` | Available tags, source counts, and filter facets |
| `GET /api/v1/codex/reset-radar` | Codex Reset Radar signal feed & historical cadence forecast (ETag / `304`) |
| `GET /api/v1/feed.xml` | Aggregated RSS feed of the latest 30 published articles |

### Admin Endpoints (`X-API-Key` Header)

- `POST /api/v1/admin/run-pipeline` — Trigger selective or full fetch/process runs
- `POST /api/v1/admin/generate-digest` — Generate or regenerate a digest for a target date
- `GET /api/v1/admin/sources-health` — Inspect per-source last run status, successes, and failures

### Sample Response (`GET /api/v1/digests/latest`)

```json
{
  "date": "2026-12-14",
  "summary": "Key releases across coding agent tooling, open-weight inference, and developer workflows.",
  "article_count": 6,
  "articles": [
    {
      "id": 142,
      "priority": "P0",
      "category": "model-release",
      "title": "OpenAI expands Codex for Open Source maintainer support",
      "tags": ["codex", "open-source", "agents"],
      "source_id": "openai-blog"
    }
  ]
}
```

---

## Project Layout & Docs

```text
ai-bot/
├── config/sources.yaml          # Curated AI blogs, media RSS, and X sources
├── src/ai_news_bot/
│   ├── fetchers/                # RSS, X, and full-text extraction (Trafilatura)
│   ├── processor/               # LLM client, P0/P1/P2 classifier & digest builder
│   ├── db/                      # SQLAlchemy models & SQLite persistence
│   ├── api/                     # FastAPI public & admin routers + schemas
│   ├── pipeline/                # End-to-end runner & stats aggregation
│   ├── cli.py                   # CLI entrypoint
│   └── scheduler.py             # APScheduler periodic job runner
├── tests/                       # Unit & API tests (pytest)
└── docs/                        # API spec, architecture spec & deployment guide
```

- [Blog API Integration Spec](./docs/BLOG_API_SPEC.md)
- [Deployment Guide](./docs/DEPLOY_BLOG_GUIDE.md)
- [System Specification](./docs/SPEC.md)

---

## License

Licensed under the [MIT License](./LICENSE).
