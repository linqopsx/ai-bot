# AI Frontier News Bot (RSS + Blog API) — Technical Specification

> **Purpose**: This document is the single source of truth for implementing a Python-based AI frontier information collection bot. Phase 1 focuses on **RSS ingestion + full-text extraction + LLM filtering/summarization + SQLite storage + FastAPI HTTP API** for blog display, while keeping the fetcher layer pluggable for future sources (X/Twitter, Web Diff, GitHub/Hugging Face).

---

## 1. Goals & Scope

### In Scope (Phase 1)
1. **RSS/Atom Ingestion**: Poll configured AI frontier RSS sources with conditional HTTP requests (`ETag` / `Last-Modified`), proxy support, URL normalization, and SHA256 deduplication.
2. **Full-Text Fallback**: When RSS summaries are too short, fetch the original webpage and extract clean article text via `trafilatura` (gracefully falling back to RSS content on failure).
3. **LLM Processing Pipeline**: Filter AI relevance, classify priority (`P0` / `P1` / `P2`), translate/summarize into structured Chinese JSON (keeping technical terms in English), and persist results.
4. **Daily Digest**: Aggregate the last 24 hours of published (`P0` + `P1`) articles into a daily Markdown overview.
5. **Blog Display API**: Expose read-only FastAPI endpoints (with CORS) for blog frontends, plus an aggregated Chinese RSS output (`/api/v1/feed.xml`), and API-key-protected admin endpoints.
6. **Scheduling & CLI**: Support both embedded `APScheduler` (toggleable via env) and standalone CLI commands.

### Out of Scope (Future Phases)
- Direct X/Twitter scraping, Web DOM Diff monitoring, GitHub/HF API fetchers (architecture must keep `BaseFetcher` extensible for these).
- Vector database / RAG Q&A.
- Frontend blog UI implementation.

---

## 2. Tech Stack

- **Python**: `>=3.11`
- **Web Framework**: `fastapi`, `uvicorn[standard]`
- **Database**: `SQLite` + `SQLAlchemy>=2.0` (sync SQLite engine is sufficient; WAL mode enabled for concurrent read/write)
- **HTTP & Parsing**: `httpx` (with proxy support), `feedparser`, `trafilatura`, `beautifulsoup4`
- **LLM Client**: `openai>=1.0` (OpenAI-compatible API, configurable `base_url`, `api_key`, `model`)
- **Config & Validation**: `pydantic>=2.0`, `pydantic-settings>=2.0`, `PyYAML`
- **Scheduler**: `APScheduler>=3.10`
- **CLI**: `typer` or `argparse` (prefer `typer` or stdlib `argparse`)
- **Testing**: `pytest`, `pytest-asyncio` (if async), `respx` or `unittest.mock`, FastAPI `TestClient`

---

## 3. Repository Structure

```text
ai-news-bot/
├── .env.example
├── pyproject.toml
├── README.md
├── config/
│   └── sources.yaml
├── data/                        # Created automatically at runtime (gitignored)
│   └── news.db
├── src/
│   └── ai_news_bot/
│       ├── __init__.py
│       ├── config.py            # Settings (.env) + YAML source loader
│       ├── logging_config.py    # Structured logging setup
│       ├── db/
│       │   ├── __init__.py
│       │   ├── database.py      # Engine, SessionLocal, init_db(), WAL pragma
│       │   └── models.py        # SQLAlchemy ORM models
│       ├── fetchers/
│       │   ├── __init__.py
│       │   ├── base.py          # BaseFetcher ABC + RawArticle pydantic model
│       │   ├── extractor.py     # URL normalization, SHA256 hash, trafilatura extraction
│       │   └── rss.py           # RSSFetcher implementation
│       ├── processor/
│       │   ├── __init__.py
│       │   ├── llm_client.py    # OpenAI-compatible client wrapper with retry
│       │   ├── summarizer.py    # Article filtering, priority scoring, structured summary
│       │   └── digest.py        # Daily digest Markdown generator
│       ├── pipeline/
│       │   ├── __init__.py
│       │   └── runner.py        # Orchestrates fetch -> store -> process -> digest
│       ├── scheduler.py         # APScheduler job registration
│       ├── api/
│       │   ├── __init__.py
│       │   ├── app.py           # FastAPI app factory, CORS, lifespan
│       │   ├── deps.py          # DB session dependency, X-API-Key verification
│       │   ├── schemas.py       # API response Pydantic schemas
│       │   └── routes/
│       │       ├── __init__.py
│       │       ├── public.py    # /api/v1/articles, /digests, /meta/filters, /feed.xml
│       │       └── admin.py     # /api/v1/admin/*
│       └── cli.py               # CLI entrypoints: fetch, process, run, digest, serve
└── tests/
    ├── conftest.py
    ├── test_extractor.py
    ├── test_rss_fetcher.py
    ├── test_processor.py
    └── test_api.py
```

---

## 4. Configuration

### 4.1 Environment Variables (`.env.example`)

```dotenv
# Database
DATABASE_URL=sqlite:///./data/news.db

# Sources config file
SOURCES_CONFIG_PATH=./config/sources.yaml

# LLM (OpenAI-compatible: OpenAI / DeepSeek / Qwen / Gemini / OpenRouter)
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=your-api-key-here
LLM_MODEL=gpt-4o-mini
LLM_TIMEOUT_SECONDS=60
LLM_MAX_RETRIES=2

# HTTP / Proxy (optional, useful for global RSS feeds)
HTTP_PROXY=
HTTP_TIMEOUT_SECONDS=15
USER_AGENT=AINewsBot/1.0 (+https://yourblog.example.com)

# Pipeline
MIN_SUMMARY_LENGTH_FOR_FULLTEXT=300
MAX_INPUT_CHARS_FOR_LLM=12000
FETCH_BATCH_LIMIT_PER_RUN=50

# Scheduler
ENABLE_SCHEDULER=true
FETCH_INTERVAL_MINUTES=30
DIGEST_CRON_HOUR=21
DIGEST_CRON_MINUTE=0
TIMEZONE=Asia/Shanghai

# API Server
API_HOST=0.0.0.0
API_PORT=8000
CORS_ALLOW_ORIGINS=http://localhost:3000,https://yourblog.example.com
ADMIN_API_KEY=change-me-to-a-strong-secret
SITE_TITLE=AI Frontier News
SITE_LINK=https://yourblog.example.com
```

### 4.2 Source Configuration (`config/sources.yaml`)

```yaml
sources:
  - id: openai-blog
    name: OpenAI Blog
    type: rss
    url: https://openai.com/news/rss.xml
    category: official          # official | research | media | community
    region: global              # global | cn
    weight: 10                  # 1-10
    fetch_full_text: true
    interval_minutes: 30
    enabled: true

  - id: google-ai-blog
    name: Google AI Blog
    type: rss
    url: https://blog.google/technology/ai/rss/
    category: official
    region: global
    weight: 10
    fetch_full_text: true
    interval_minutes: 30
    enabled: true

  - id: deepmind-blog
    name: Google DeepMind
    type: rss
    url: https://deepmind.google/blog/rss.xml
    category: official
    region: global
    weight: 10
    fetch_full_text: true
    interval_minutes: 30
    enabled: true

  - id: huggingface-blog
    name: Hugging Face Blog
    type: rss
    url: https://huggingface.co/blog/feed.xml
    category: community
    region: global
    weight: 8
    fetch_full_text: true
    interval_minutes: 60
    enabled: true
```

---

## 5. Database Schema (SQLite + SQLAlchemy 2.0)

Enable SQLite WAL mode (`PRAGMA journal_mode=WAL;`) and foreign keys (`PRAGMA foreign_keys=ON;`) on connection.

### 5.1 `sources_state`
Tracks runtime polling metadata per source.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `source_id` | `String(100)` | Primary Key |
| `etag` | `String(255)` | Nullable |
| `last_modified` | `String(255)` | Nullable |
| `last_fetched_at` | `DateTime(timezone=True)` | Nullable |
| `last_success_at` | `DateTime(timezone=True)` | Nullable |
| `consecutive_failures` | `Integer` | Default `0`, Not Null |
| `last_error` | `Text` | Nullable |

### 5.2 `raw_items`
Stores raw ingested entries before/after LLM processing.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `Integer` | Primary Key, Autoincrement |
| `source_id` | `String(100)` | Index, Not Null |
| `url_hash` | `String(64)` | Unique Index, Not Null (SHA256 of normalized URL) |
| `url` | `Text` | Not Null |
| `title` | `Text` | Not Null |
| `author` | `String(255)` | Nullable |
| `published_at` | `DateTime(timezone=True)` | Index, Not Null (UTC; fallback to `fetched_at` if missing) |
| `raw_summary` | `Text` | Default `""` |
| `full_text` | `Text` | Nullable |
| `status` | `String(20)` | Index, Default `"pending"` (`pending` / `processed` / `skipped` / `failed`) |
| `error_msg` | `Text` | Nullable |
| `fetched_at` | `DateTime(timezone=True)` | Not Null (UTC) |

### 5.3 `ai_articles`
Processed, structured articles served to the blog API.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `Integer` | Primary Key, Autoincrement |
| `raw_item_id` | `Integer` | Foreign Key `raw_items.id`, Unique, Not Null |
| `source_id` | `String(100)` | Index, Not Null |
| `source_name` | `String(255)` | Not Null |
| `source_url` | `Text` | Not Null |
| `category` | `String(50)` | Index, Not Null |
| `region` | `String(20)` | Index, Not Null |
| `priority` | `String(10)` | Index, Not Null (`P0` / `P1` / `P2`) |
| `title_zh` | `Text` | Not Null |
| `summary_one_liner` | `Text` | Not Null |
| `highlights_json` | `Text` | Not Null (JSON list of strings) |
| `commentary` | `Text` | Not Null |
| `tags_json` | `Text` | Not Null (JSON list of strings) |
| `is_published` | `Boolean` | Index, Not Null (`True` for `P0`/`P1`, `False` for `P2`) |
| `published_at` | `DateTime(timezone=True)` | Index, Not Null (UTC) |
| `processed_at` | `DateTime(timezone=True)` | Not Null (UTC) |

### 5.4 `daily_digests`
Daily aggregated summaries.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `Integer` | Primary Key, Autoincrement |
| `digest_date` | `String(10)` | Unique Index, Not Null (`YYYY-MM-DD` in configured timezone) |
| `title` | `Text` | Not Null |
| `overview_md` | `Text` | Not Null |
| `article_ids_json` | `Text` | Not Null (JSON list of integer `ai_articles.id`) |
| `created_at` | `DateTime(timezone=True)` | Not Null (UTC) |

---

## 6. Module Specifications

### 6.1 Fetcher Abstraction (`fetchers/base.py`)
Define:
- `RawArticle` (Pydantic model): `source_id`, `url`, `title`, `author`, `published_at`, `raw_summary`, `full_text`
- `FetchResult` (Pydantic model): `articles: list[RawArticle]`, `etag: str | None`, `last_modified: str | None`, `not_modified: bool = False`
- `BaseFetcher(ABC)`:
  - `fetch(source: SourceConfig, state: SourceState | None) -> FetchResult`

### 6.2 URL Normalization & Content Extraction (`fetchers/extractor.py`)
1. `normalize_url(url: str) -> str`:
   - Strip whitespace, lowercase scheme & hostname, remove fragment (`#...`), remove tracking query parameters (`utm_*`, `ref`, `source`, `fbclid`, `gclid`, `spm`), sort remaining query params, strip trailing slash on non-root paths.
2. `hash_url(url: str) -> str`:
   - `hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()`
3. `clean_html_to_text(html: str) -> str`:
   - Strip HTML tags cleanly with BeautifulSoup to measure plain-text length.
4. `extract_full_text(url: str, client: httpx.Client) -> str | None`:
   - Fetch URL with timeout and `USER_AGENT`, extract main text via `trafilatura.extract(html, include_comments=False, include_tables=True)`.
   - On any network/parse error, log a warning and return `None` (never crash the pipeline).

### 6.3 RSS Fetcher (`fetchers/rss.py`)
1. Send `GET` via `httpx.Client` (respecting `HTTP_PROXY`, `HTTP_TIMEOUT_SECONDS`, `USER_AGENT`).
2. Attach `If-None-Match` and `If-Modified-Since` if present in `sources_state`.
3. If HTTP `304`, return `FetchResult(articles=[], not_modified=True, ...)`.
4. Parse response bytes with `feedparser.parse()`.
5. For each entry:
   - Extract `link`, `title`, `author`, `published_parsed` / `updated_parsed` (convert to UTC `datetime`, fallback to current UTC time).
   - Extract content from `entry.content[0].value` or `entry.summary` or `entry.description`.
   - Clean HTML to plain text. If `source.fetch_full_text` is `True` and plain text length < `MIN_SUMMARY_LENGTH_FOR_FULLTEXT`, call `extract_full_text(link, client)`.
6. Note: Deduplication check against `raw_items.url_hash` should happen **before** calling `extract_full_text` (or pass existing hashes into fetcher / do full-text fetch only for new URLs in `runner.py`) to avoid wasting HTTP requests on already-stored articles.

### 6.4 LLM Summarizer (`processor/summarizer.py`)
- Input to LLM: `source_name`, `category`, `region`, `title`, `url`, `published_at`, and article text (`full_text or raw_summary`, truncated to `MAX_INPUT_CHARS_FOR_LLM`).
- Output Pydantic Schema (`LLMArticleOutput`):
  ```python
  class LLMArticleOutput(BaseModel):
      is_ai_relevant: bool
      priority: Literal["P0", "P1", "P2"]
      title_zh: str = Field(..., max_length=120)
      summary_one_liner: str = Field(..., max_length=150)
      highlights: list[str] = Field(default_factory=list, max_length=5)
      commentary: str = Field(..., max_length=500)
      tags: list[str] = Field(default_factory=list, max_length=6)
  ```
- Prompt Rules:
  - Output **strict JSON only** matching the schema above (`response_format={"type": "json_object"}`).
  - Language: Simplified Chinese, but preserve standard AI English terms (`MoE`, `RLHF`, `RAG`, `Agent`, `Context Window`, `API`, model names).
  - Priority rubric:
    - `P0`: Major model release, breakthrough capability, open-weight release, landmark paper, major API pricing/feature change.
    - `P1`: Incremental product update, benchmark analysis, deep engineering post, notable leadership statement.
    - `P2`: Pure marketing, event promotion, hiring, fluff, or non-AI news.
  - Publishing rule: `is_published = output.is_ai_relevant and output.priority in ("P0", "P1")`.
- On JSON/validation error: retry up to `LLM_MAX_RETRIES`. If still failing, mark `raw_items.status = "failed"` and record `error_msg`, continuing to the next item.

### 6.5 Daily Digest (`processor/digest.py`)
- Query `ai_articles` where `is_published == True` and `published_at` is within the target date (or last 24h) in configured `TIMEZONE`.
- If no articles exist for that date, skip creating a digest and log info.
- Prompt LLM with the list of `[priority] title_zh - summary_one_liner` to generate a concise 200–400 character Chinese Markdown overview (`overview_md`) grouping key themes.
- Upsert into `daily_digests` by `digest_date`.

### 6.6 Pipeline Runner (`pipeline/runner.py`)
- `run_fetch(source_ids: list[str] | None = None) -> FetchSummary`:
  - Iterates enabled sources, catches per-source exceptions so one broken RSS feed never blocks others, updates `sources_state` (`consecutive_failures`, `last_error`, `etag`, `last_modified`), inserts new `raw_items`.
- `run_process(limit: int = FETCH_BATCH_LIMIT_PER_RUN) -> ProcessSummary`:
  - Fetches `raw_items` with `status == "pending"` ordered by `published_at DESC`, runs LLM summarizer, writes `ai_articles`, updates `raw_items.status`.
- `run_all()`: executes `run_fetch()` then `run_process()`.

---

## 7. FastAPI HTTP API Contract

Prefix: `/api/v1`. Configure `CORSMiddleware` from `CORS_ALLOW_ORIGINS`.

### 7.1 Public Read-Only Endpoints (for Blog Frontend)

1. **`GET /api/v1/articles`**
   - Query params:
     - `page: int = 1` (`>=1`)
     - `page_size: int = 20` (`1..50`)
     - `priority: str | None` (comma-separated, e.g. `P0` or `P0,P1`)
     - `category: str | None`
     - `region: str | None`
     - `tag: str | None` (case-insensitive match against `tags_json`)
     - `q: str | None` (case-insensitive substring match on `title_zh` or `summary_one_liner`)
     - `since: datetime | None` (ISO 8601)
   - Only returns rows where `is_published == True`, ordered by `published_at DESC, id DESC`.
   - Response:
     ```json
     {
       "total": 42,
       "page": 1,
       "page_size": 20,
       "items": [
         {
           "id": 1,
           "title_zh": "...",
           "summary_one_liner": "...",
           "highlights": ["...", "..."],
           "commentary": "...",
           "priority": "P0",
           "tags": ["OpenAI", "多模态"],
           "category": "official",
           "region": "global",
           "source_name": "OpenAI Blog",
           "source_url": "https://...",
           "published_at": "2026-11-27T04:00:00Z"
         }
       ]
     }
     ```

2. **`GET /api/v1/articles/{article_id}`**
   - Returns single published article; `404` if not found or not published.

3. **`GET /api/v1/digests/latest`**
   - Returns the most recent `daily_digests` entry along with its embedded `articles` list; `404` if none exist yet.

4. **`GET /api/v1/digests`**
   - Paginated list of daily digests (`page`, `page_size`), ordered by `digest_date DESC`.

5. **`GET /api/v1/meta/filters`**
   - Returns aggregated filter metadata for blog UI dropdowns/chips:
     ```json
     {
       "tags": [{"name": "OpenAI", "count": 12}],
       "sources": [{"id": "openai-blog", "name": "OpenAI Blog", "count": 8}],
       "categories": ["official", "research", "media", "community"],
       "regions": ["global", "cn"],
       "priorities": ["P0", "P1"]
     }
     ```

6. **`GET /api/v1/feed.xml`**
   - Returns `application/rss+xml; charset=utf-8` containing the latest 30 published `ai_articles` (`title_zh`, `source_url`, formatted summary + highlights + commentary, `published_at`).

### 7.2 Admin Endpoints (Header: `X-API-Key: <ADMIN_API_KEY>`)
Return `401 Unauthorized` if header is missing or invalid.

1. **`POST /api/v1/admin/run-pipeline`**
   - Optional query/body: `source_ids: list[str] | None`. Runs fetch + process and returns counts (`fetched_new`, `processed`, `failed`).
2. **`POST /api/v1/admin/generate-digest`**
   - Optional query/body: `date: str | None` (`YYYY-MM-DD`). Generates/updates digest and returns the digest object.
3. **`GET /api/v1/admin/sources-health`**
   - Returns all configured sources merged with `sources_state` (`last_fetched_at`, `last_success_at`, `consecutive_failures`, `last_error`).

---

## 8. CLI Commands (`src/ai_news_bot/cli.py`)

Expose via `python -m ai_news_bot.cli <command>` (and `pyproject.toml` script `ai-news-bot`):
- `init-db`: Create tables if not exist.
- `fetch`: Run RSS ingestion once.
- `process`: Process pending `raw_items` with LLM.
- `run`: Run `fetch` + `process`.
- `digest [--date YYYY-MM-DD]`: Generate daily digest.
- `serve`: Start FastAPI server with uvicorn (and APScheduler if `ENABLE_SCHEDULER=true`).

---

## 9. Testing & Acceptance Criteria

All tests must run offline without real network calls or real LLM API calls (mock `httpx` and `openai` client):
1. **`test_extractor.py`**: URL normalization strips `utm_*`/fragments, produces identical SHA256 for equivalent URLs.
2. **`test_rss_fetcher.py`**: Parses sample RSS XML, handles `304 Not Modified`, triggers `extract_full_text` only when summary is short, degrades gracefully when full-text fetch fails.
3. **`test_processor.py`**: Validates `LLMArticleOutput` parsing, sets `is_published=False` for `P2` or `is_ai_relevant=False`, retries on malformed JSON, marks `failed` after max retries.
4. **`test_api.py`**: Tests `/api/v1/articles` filtering (`priority`, `tag`, `q`, pagination), `/api/v1/digests/latest`, `/api/v1/meta/filters`, `/api/v1/feed.xml` valid XML, and `/api/v1/admin/*` `401` vs valid `X-API-Key`.
5. `pytest` passes 100% cleanly.
