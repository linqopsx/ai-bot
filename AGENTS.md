# AGENTS.md — Instructions for Codex

## Source of Truth
- Read `SPEC.md` completely before making architectural or schema decisions.
- Follow `CODEX_PROMPTS.md` when working by milestones (M1–M4).

## Engineering Rules
- **Python**: Target Python 3.11+, use type annotations everywhere, Pydantic v2 for schemas/settings, SQLAlchemy 2.0 style (`Mapped`, `mapped_column`, `select()`).
- **Resilience**: Never let a single failing RSS feed, webpage fetch, or LLM call crash the whole pipeline batch. Log errors with context and persist failure state (`sources_state` / `raw_items.status = "failed"`).
- **Security**: Never hardcode API keys or commit `.env` or `data/*.db`. Admin endpoints must require `X-API-Key`.
- **Extensibility**: Keep `fetchers/base.py` (`BaseFetcher`) clean so future fetchers (`x`, `web_diff`, `github`) can be added without modifying pipeline or API logic.
- **Offline Tests**: All unit and API tests in `tests/` must run completely offline (mock `httpx` and `openai` clients) and use an isolated temporary SQLite database.

## Verification
Before finishing any task or milestone, run:
```bash
pytest -v
```
All tests must pass with zero warnings/errors from our own code.
