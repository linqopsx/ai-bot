import json
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from openai import APIConnectionError
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings
from ai_news_bot.db.database import create_db_engine, init_db
from ai_news_bot.db.models import AIArticle, DailyDigest, RawItem, SourceState
from ai_news_bot.fetchers import rss
from ai_news_bot.fetchers.extractor import hash_url
from ai_news_bot.pipeline import runner as runner_module
from ai_news_bot.pipeline.runner import PipelineRunner
from ai_news_bot.processor import digest as digest_module, llm_client
from ai_news_bot.processor.digest import generate_digest


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    sources = tmp_path / "sources.yaml"
    sources.write_text("""sources:
  - &feed
    id: broken
    name: Broken Feed
    type: rss
    url: https://example.test/broken.xml
    category: official
    region: global
    weight: 10
    enabled: true
    interval_minutes: 30
    fetch_full_text: false
  - <<: *feed
    id: sample
    name: Sample Feed
    url: https://example.test/feed.xml
    category: research
  - <<: *feed
    id: disabled
    enabled: false
    url: https://example.test/disabled.xml
""", encoding="utf-8")
    return Settings(
        _env_file=None,
        database_url=str(URL.create("sqlite", database=str(tmp_path / "data" / "test.db"))),
        sources_config_path=sources,
        llm_api_key="offline-test",
        llm_base_url="https://llm.example.test/v1",
        llm_model="test-model",
        llm_timeout_seconds=12,
        llm_max_retries=2,
        max_input_chars_for_llm=10,
        fetch_batch_limit_per_run=5,
        timezone="Asia/Shanghai",
    )


@pytest.fixture
def sessions(settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(settings.database_url)
    init_db(engine)
    yield sessionmaker(engine)
    engine.dispose()


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    sdk = MagicMock()
    sdk.return_value.__enter__.return_value = sdk
    monkeypatch.setattr(llm_client, "OpenAI", sdk)
    return sdk


def reply(text: str) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


def article_reply(priority: str = "P0", relevant: bool = True) -> SimpleNamespace:
    return reply(json.dumps({
        "is_ai_relevant": relevant,
        "priority": priority,
        "title_zh": "发布开放权重",
        "summary_one_liner": "团队公开发布模型权重。",
        "highlights": ["支持本地运行"],
        "commentary": "公开权重便于验证模型表现。",
        "tags": ["开放权重", "Agent"],
    }))


def raw_item(slug: str, published_at: datetime) -> RawItem:
    url = f"https://example.test/{slug}"
    return RawItem(
        source_id="sample",
        url=url,
        url_hash=hash_url(url),
        title=slug,
        raw_summary="summary contents",
        full_text="full text contents",
        published_at=published_at,
        fetched_at=published_at,
    )


def test_process_retries_and_records_individual_outcomes(
    settings: Settings, sessions: sessionmaker[Session], sdk: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 11, 27, 4, tzinfo=UTC)
    slugs = ["published", "p2", "irrelevant", "bad-json", "following", "older"]
    with sessions.begin() as session:
        session.add_all([raw_item(slug, now - timedelta(minutes=index)) for index, slug in enumerate(slugs)])

    network_error = APIConnectionError(request=httpx.Request("POST", "https://llm.example.test/v1"))
    sleep = MagicMock()
    monkeypatch.setattr(llm_client, "sleep", sleep)
    complete = sdk.chat.completions.create
    complete.side_effect = [
        network_error, reply("invalid JSON"), article_reply(),
        article_reply("P2"), article_reply("P1", relevant=False),
        reply("{}"), reply("{broken"), reply("{}"),
        article_reply("P1"),
    ]

    result = PipelineRunner(settings, sessions).run_process()

    assert asdict(result) == {"processed": 4, "skipped": 2, "failed": 1}
    assert complete.call_count == 9
    sleep.assert_called_once_with(1)
    sdk.assert_called_once_with(
        base_url="https://llm.example.test/v1", api_key="offline-test", timeout=12, max_retries=0,
    )
    first = complete.call_args_list[0].kwargs
    assert first["model"] == "test-model"
    assert first["response_format"] == {"type": "json_object"}
    assert json.loads(first["messages"][1]["content"]) == {
        "source_name": "Sample Feed",
        "category": "research",
        "region": "global",
        "title": "published",
        "url": "https://example.test/published",
        "published_at": "2026-11-27T04:00:00+00:00",
        "text": "full text ",
    }

    with sessions() as session:
        items = {item.title: item for item in session.scalars(select(RawItem))}
        articles = {article.raw_item_id: article for article in session.scalars(select(AIArticle))}
        assert [items[slug].status for slug in slugs] == [
            "processed", "skipped", "skipped", "failed", "processed", "pending",
        ]
        assert articles[items["published"].id].is_published is True
        assert articles[items["p2"].id].is_published is False
        assert articles[items["irrelevant"].id].is_published is False
        assert json.loads(articles[items["published"].id].tags_json) == ["开放权重", "Agent"]
        assert articles[items["published"].id].source_url == "https://example.test/published"
        assert items["bad-json"].id not in articles
        assert items["bad-json"].error_msg == "LLM failed after 3 attempt(s): ValidationError"


def test_fetch_process_and_source_recovery(
    settings: Settings, sessions: sessionmaker[Session], sdk: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed = """<rss version="2.0"><channel><title>Sample</title>
      <item><title>Release</title><link>https://example.test/release?utm_source=rss</link>
      <description>New model</description></item></channel></rss>"""
    seen: list[str] = []
    etag = '"v1"'

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/broken.xml" and seen.count("/broken.xml") <= 2:
            return httpx.Response(503)
        if request.headers.get("If-None-Match") == etag:
            return httpx.Response(304)
        return httpx.Response(200, text=feed, headers={"ETag": etag})

    def client(**kwargs: object) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handle))

    monkeypatch.setattr(rss, "Client", client)
    sdk.chat.completions.create.return_value = article_reply()
    runner = PipelineRunner(settings, sessions)

    first = runner.run_all()
    assert asdict(first.fetch) == {"sources_checked": 2, "fetched_new": 1, "not_modified": 0, "failed": 1}
    assert asdict(first.process) == {"processed": 1, "skipped": 0, "failed": 0}

    assert runner.run_fetch(["broken"]).failed == 1
    with sessions() as session:
        broken = session.get(SourceState, "broken")
        assert broken is not None and broken.consecutive_failures == 2
        assert broken.last_fetched_at is not None
        assert broken.last_success_at is None
        assert broken.last_error and "503" in broken.last_error

    last = runner.run_fetch()
    assert asdict(last) == {"sources_checked": 2, "fetched_new": 0, "not_modified": 1, "failed": 0}
    assert runner.run_fetch(due_only=True).sources_checked == 0
    assert "/disabled.xml" not in seen
    with sessions() as session:
        broken = session.get(SourceState, "broken")
        assert broken is not None and broken.last_success_at is not None
        assert broken.consecutive_failures == 0 and broken.last_error is None
        assert session.scalars(select(RawItem.url_hash)).all() == [hash_url("https://example.test/release")]


def test_scheduled_fetch_checks_intervals_at_minute_precision(
    settings: Settings, sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch,
) -> None:
    tick = datetime(2026, 11, 27, 4, 30, tzinfo=UTC)
    with sessions.begin() as session:
        session.add(SourceState(
            source_id="sample", last_fetched_at=tick - timedelta(minutes=29, seconds=55), etag='"saved"',
        ))

    current_time = tick - timedelta(seconds=1)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return current_time.astimezone(tz)

    def client(**kwargs: object) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(304)))

    monkeypatch.setattr(runner_module, "datetime", FixedDatetime)
    monkeypatch.setattr(rss, "Client", client)
    runner = PipelineRunner(settings, sessions)
    assert runner.run_fetch(["sample"], due_only=True).sources_checked == 0

    current_time = tick
    assert runner.run_fetch(["sample"], due_only=True).not_modified == 1


def test_digest_filters_by_local_date_and_updates_existing_row(
    settings: Settings, sessions: sessionmaker[Session], sdk: MagicMock,
) -> None:
    start = datetime(2026, 11, 26, 16, tzinfo=UTC)
    dates = [
        start - timedelta(seconds=1), start, start + timedelta(hours=8), start + timedelta(days=1),
    ]
    with sessions.begin() as session:
        session.add_all([raw_item(f"item-{index}", published) for index, published in enumerate(dates)])
    sdk.chat.completions.create.side_effect = [
        article_reply(), article_reply("P2"), article_reply(), article_reply(), reply("## 初次综述"), reply("## 更新综述"),
    ]
    PipelineRunner(settings, sessions).run_process()
    target = date(2026, 11, 27)

    first = generate_digest(settings, sessions, target)
    second = generate_digest(settings, sessions, target)

    assert first is not None and second is not None
    assert first.id == second.id and second.digest_date == "2026-11-27"
    assert first.overview_md == "## 初次综述"
    assert second.overview_md == "## 更新综述"
    with sessions() as session:
        assert session.scalars(select(DailyDigest)).one().overview_md == "## 更新综述"
        in_range = session.scalars(select(AIArticle).where(AIArticle.source_url == "https://example.test/item-1")).one()
        assert json.loads(second.article_ids_json) == [in_range.id]
    args = sdk.chat.completions.create.call_args.kwargs
    assert args["messages"][1]["content"] == "[P0] 发布开放权重 - 团队公开发布模型权重。"
    assert "response_format" not in args
    assert generate_digest(settings, sessions, date(2026, 11, 25)) is None
    assert sdk.chat.completions.create.call_count == 6


def test_default_digest_covers_last_24_hours(
    settings: Settings, sessions: sessionmaker[Session], sdk: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 11, 27, 13, tzinfo=UTC)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return now.astimezone(tz)

    monkeypatch.setattr(digest_module, "datetime", FixedDatetime)
    with sessions.begin() as session:
        session.add_all([
            raw_item("yesterday-in-range", now - timedelta(hours=23)),
            raw_item("yesterday-out-of-range", now - timedelta(hours=25)),
            raw_item("today-in-range", now - timedelta(hours=1)),
        ])
    sdk.chat.completions.create.side_effect = [article_reply(), article_reply(), article_reply(), reply("## 综述")]
    PipelineRunner(settings, sessions).run_process()

    digest = generate_digest(settings, sessions)

    assert digest is not None and digest.digest_date == "2026-11-27"
    with sessions() as session:
        ids = session.scalars(
            select(AIArticle.id)
            .where(AIArticle.source_url.in_([
                "https://example.test/today-in-range",
                "https://example.test/yesterday-in-range",
            ]))
            .order_by(AIArticle.published_at.desc())
        ).all()
    assert json.loads(digest.article_ids_json) == ids
