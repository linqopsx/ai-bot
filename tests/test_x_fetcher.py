from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings, SourceConfig
from ai_news_bot.db.database import create_db_engine, init_db
from ai_news_bot.db.models import RawItem
from ai_news_bot.fetchers import x as x_module
from ai_news_bot.fetchers.extractor import hash_url


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(str(URL.create("sqlite", database=str(tmp_path / "news.db"))))
    init_db(engine)
    yield sessionmaker(engine)
    engine.dispose()


@pytest.fixture
def x_source() -> SourceConfig:
    return SourceConfig(
        id="x-tibo",
        name="X · Tibo (@thsottiaux)",
        type="x",
        handle="@thsottiaux",
        category="community",
        region="global",
        weight=9,
        fetch_full_text=True,
        include_replies=False,
        include_retweets=False,
        interval_minutes=30,
        enabled=True,
    )


def mock_http(
    monkeypatch: pytest.MonkeyPatch, handle: Callable[[httpx.Request], httpx.Response],
) -> Mock:
    def build_client(**kwargs: Any) -> httpx.Client:
        kwargs.pop("proxy", None)
        return httpx.Client(transport=httpx.MockTransport(handle), **kwargs)

    factory = Mock(side_effect=build_client)
    monkeypatch.setattr(x_module, "Client", factory)
    return factory


def test_source_config_strips_at_and_requires_handle() -> None:
    src = SourceConfig(
        id="x-tibo",
        name="Tibo",
        type="x",
        handle="@thsottiaux",
        category="community",
        region="global",
        weight=9,
        interval_minutes=30,
        enabled=True,
    )
    assert src.handle == "thsottiaux"

    with pytest.raises(ValidationError):
        SourceConfig(
            id="x-bad",
            name="Bad",
            type="x",
            category="community",
            region="global",
            weight=5,
            interval_minutes=30,
            enabled=True,
        )


def test_x_fetcher_filters_deduplicates_and_enriches_external_link(
    monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session], x_source: SourceConfig,
) -> None:
    stored_url = "https://x.com/thsottiaux/status/1001"
    with sessions.begin() as session:
        session.add(RawItem(
            source_id="x-tibo",
            url=stored_url,
            url_hash=hash_url(stored_url),
            title="Stored",
            published_at=datetime.now(UTC),
            fetched_at=datetime.now(UTC),
        ))

    payload = {
        "status": "success",
        "data": {
            "tweets": [
                {
                    "id": "1001",
                    "url": "https://x.com/thsottiaux/status/1001",
                    "text": "Already stored tweet",
                    "createdAt": "Thu Nov 26 10:00:00 +0000 2026",
                    "isReply": False,
                    "isRetweet": False,
                    "author": {"userName": "thsottiaux", "name": "Tibo"},
                    "entities": {"urls": [{"expanded_url": "https://example.test/should-not-fetch"}]},
                },
                {
                    "id": "1002",
                    "url": "https://x.com/thsottiaux/status/1002",
                    "text": "Just a quick reply",
                    "createdAt": "Thu Nov 26 11:00:00 +0000 2026",
                    "isReply": True,
                    "isRetweet": False,
                },
                {
                    "id": "1003",
                    "url": "https://x.com/thsottiaux/status/1003",
                    "text": "RT @OpenAI: something",
                    "createdAt": "Thu Nov 26 11:30:00 +0000 2026",
                    "isReply": False,
                    "isRetweet": True,
                },
                {
                    "id": "1004",
                    "url": "https://x.com/thsottiaux/status/1004",
                    "text": "We shipped a major Codex update today! Read the full post:",
                    "createdAt": "Thu Nov 26 12:00:00 +0000 2026",
                    "isReply": False,
                    "isRetweet": False,
                    "author": {"userName": "thsottiaux", "name": "Tibo"},
                    "quoted_tweet": {
                        "text": "Codex now supports parallel sandboxes.",
                        "author": {"userName": "OpenAI"},
                    },
                    "entities": {
                        "urls": [
                            {"expanded_url": "https://x.com/OpenAI/status/999"},
                            {"expanded_url": "https://blog.example.test/codex-update"},
                        ]
                    },
                },
            ]
        },
    }
    article_body = (
        "Codex introduces faster multi-agent execution and improved tool calling across repositories. "
        "Developers can now run isolated sandboxes in parallel with full test verification."
    )
    requested: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/twitter/user/last_tweets":
            assert request.headers["X-API-Key"] == "test-x-key"
            assert request.url.params["userName"] == "thsottiaux"
            assert request.url.params["includeReplies"] == "false"
            return httpx.Response(200, json=payload)
        if request.url.host == "blog.example.test":
            return httpx.Response(200, text=f"<html><body><article><p>{article_body}</p></article></body></html>")
        pytest.fail(f"Unexpected request: {request.url}")

    mock_http(monkeypatch, handle)
    settings = Settings(
        _env_file=None,
        x_api_provider="twitterapi",
        x_api_base_url="https://api.twitterapi.io",
        x_api_key="test-x-key",
    )
    result = x_module.XFetcher(settings, sessions).fetch(x_source, None)

    assert len(result.articles) == 1
    article = result.articles[0]
    assert article.url == "https://x.com/thsottiaux/status/1004"
    assert article.author == "Tibo (@thsottiaux)"
    assert article.published_at == datetime(2026, 11, 26, 12, tzinfo=UTC)
    assert "[Quoted Tweet] @OpenAI: Codex now supports parallel sandboxes." in article.raw_summary
    assert article.full_text is not None
    assert "[Attached Link: https://blog.example.test/codex-update]" in article.full_text
    assert article_body in article.full_text
    assert requested == [
        "https://api.twitterapi.io/twitter/user/last_tweets?userName=thsottiaux&includeReplies=false",
        "https://blog.example.test/codex-update",
    ]


def test_x_fetcher_requires_api_key_and_handles_api_error(
    monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session], x_source: SourceConfig,
) -> None:
    with pytest.raises(ValueError, match="X_API_KEY"):
        x_module.XFetcher(Settings(_env_file=None), sessions).fetch(x_source, None)

    mock_http(monkeypatch, lambda _: httpx.Response(200, json={"status": "error", "msg": "user not found"}))
    with pytest.raises(ValueError, match="user not found"):
        x_module.XFetcher(
            Settings(_env_file=None, x_api_provider="twitterapi", x_api_key="test-x-key"), sessions,
        ).fetch(x_source, None)


def test_x_fetcher_tikhub_provider_parses_timeline_and_filters_retweets(
    monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session], x_source: SourceConfig,
) -> None:
    payload = {
        "code": 200,
        "data": {
            "timeline": [
                {
                    "tweet_id": "2125853628250599730",
                    "created_at": "Thu Nov 26 07:26:16 +0000 2026",
                    "text": "Banked reset is online",
                    "author": {"name": "Tibo", "screen_name": "thsottiaux"},
                    "entities": [],
                },
                {
                    "tweet_id": "2125853628250599731",
                    "created_at": "Thu Nov 26 07:00:00 +0000 2026",
                    "text": "RT @OpenAI: Some retweet",
                    "author": {"name": "Tibo", "screen_name": "thsottiaux"},
                    "entities": [],
                },
            ]
        },
    }

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/twitter/web/fetch_user_post_tweet"
        assert request.url.params["screen_name"] == "thsottiaux"
        assert request.headers["Authorization"] == "Bearer tikhub-secret"
        return httpx.Response(200, json=payload)

    mock_http(monkeypatch, handle)
    settings = Settings(_env_file=None, x_api_provider="tikhub", x_api_key="tikhub-secret")
    result = x_module.XFetcher(settings, sessions).fetch(x_source, None)

    assert len(result.articles) == 1
    article = result.articles[0]
    assert article.url == "https://x.com/thsottiaux/status/2125853628250599730"
    assert article.title == "@thsottiaux: Banked reset is online"
    assert article.author == "Tibo (@thsottiaux)"
    assert article.published_at == datetime(2026, 11, 26, 7, 26, 16, tzinfo=UTC)
