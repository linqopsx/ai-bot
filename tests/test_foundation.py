from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect
from sqlalchemy.engine import URL

from ai_news_bot.config import Settings, load_sources
from ai_news_bot.db.database import create_db_engine, init_db


def test_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("API_PORT", raising=False)
    Path(".env").write_text("API_PORT=9010\n", encoding="utf-8")
    assert Settings().api_port == 9010
    monkeypatch.setenv("API_PORT", "9020")
    assert Settings().api_port == 9020
    monkeypatch.setenv("API_PORT", "65536")
    with pytest.raises(ValidationError):
        Settings()


def test_sources() -> None:
    path = Path(__file__).resolve().parents[1] / "config/sources.yaml"
    sources = load_sources(path)
    ids = {s.id for s in sources}
    assert {"openai-blog", "google-ai-blog", "deepmind-blog", "huggingface-blog"}.issubset(ids)
    assert {"deepseek-official", "qwen-official", "bytedance-seed", "zhipu-ai", "kimi-moonshot", "tencent-hunyuan"}.issubset(ids)


def test_database(tmp_path: Path) -> None:
    path = tmp_path / "data/news.db"
    engine = create_db_engine(str(URL.create("sqlite", database=str(path))))
    init_db(engine)
    init_db(engine)
    assert set(inspect(engine).get_table_names()) == {
        "sources_state", "raw_items", "ai_articles", "daily_digests", "codex_reset_signals", "codex_reset_failures",
    }
    engine.dispose()
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "wal"
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
    assert inspect(engine).get_foreign_keys("ai_articles")[0]["referred_table"] == "raw_items"
    assert inspect(engine).get_foreign_keys("codex_reset_signals")[0]["referred_table"] == "raw_items"
    engine.dispose()
