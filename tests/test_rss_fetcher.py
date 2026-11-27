from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings, SourceConfig
from ai_news_bot.db.database import create_db_engine, init_db
from ai_news_bot.db.models import RawItem, SourceState
from ai_news_bot.fetchers import rss
from ai_news_bot.fetchers.extractor import hash_url

LAST_MODIFIED = "Fri, 27 Nov 2026 04:00:00 GMT"


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(str(URL.create("sqlite", database=str(tmp_path / "news.db"))))
    init_db(engine)
    yield sessionmaker(engine)
    engine.dispose()


@pytest.fixture
def source() -> SourceConfig:
    return SourceConfig(
        id="sample",
        name="Sample RSS",
        type="rss",
        url="https://example.test/feed.xml",
        category="research",
        region="global",
        weight=5,
        fetch_full_text=True,
        interval_minutes=30,
        enabled=True,
    )


def mock_http(
    monkeypatch: pytest.MonkeyPatch, handle: Callable[[httpx.Request], httpx.Response],
) -> Mock:
    def build_client(**kwargs: Any) -> httpx.Client:
        kwargs.pop("proxy")
        return httpx.Client(transport=httpx.MockTransport(handle), **kwargs)

    factory = Mock(side_effect=build_client)
    monkeypatch.setattr(rss, "Client", factory)
    return factory


def test_fetch_deduplicates_before_requesting_short_articles(
    monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session], source: SourceConfig,
) -> None:
    stored_url = "https://example.test/stored"
    with sessions.begin() as session:
        session.add(RawItem(
            source_id="another-source",
            url=stored_url,
            url_hash=hash_url(stored_url),
            title="Stored",
            published_at=datetime.now(UTC),
            fetched_at=datetime.now(UTC),
        ))

    feed = """<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
      <title>Sample</title><link>https://example.test/</link><description>Test feed</description>
      <item><title>Stored</title><link>https://example.test/stored/?utm_source=rss</link></item>
      <item><title>Short</title><link>https://example.test/short?ref=rss</link>
        <description><![CDATA[<p class="long-class-name-ignored-for-length">Short <b>RSS</b></p>]]></description>
        <dc:creator>Ada</dc:creator><pubDate>Fri, 27 Nov 2026 12:00:00 +0800</pubDate>
      </item>
      <item><title>Duplicate</title><link>https://example.test/short/#duplicate</link></item>
      <item><title>Unavailable</title><link>https://example.test/unavailable</link>
        <description>RSS fallback</description></item>
      <item><title>Long</title><link>https://example.test/long</link>
        <description>Exactly twenty chars</description></item>
      <item><title>Invalid link</title><link>ftp://example.test/invalid</link></item>
    </channel></rss>"""
    article_text = ("This article describes a technique for measuring inference latency. "
                    "Researchers ran the evaluations on the same hardware for each result.")
    requested: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/feed.xml":
            return httpx.Response(200, text=feed, headers={"ETag": '"feed-v1"', "Last-Modified": LAST_MODIFIED})
        if request.url.path == "/short":
            return httpx.Response(200, text=f"<html><body><article><p>{article_text}</p></article></body></html>")
        if request.url.path == "/unavailable":
            raise httpx.ReadTimeout("page timed out", request=request)
        pytest.fail(f"Unexpected request: {request.url}")

    mock_http(monkeypatch, handle)
    settings = Settings(_env_file=None, min_summary_length_for_fulltext=20)
    before_fetch = datetime.now(UTC)
    result = rss.RSSFetcher(settings, sessions).fetch(source, None)

    assert requested == [
        "https://example.test/feed.xml", "https://example.test/short?ref=rss", "https://example.test/unavailable",
    ]
    assert result.etag == '"feed-v1"'
    assert result.last_modified == LAST_MODIFIED
    assert result.not_modified is False
    assert [article.title for article in result.articles] == ["Short", "Unavailable", "Long"]
    short, unavailable, long = result.articles
    assert short.source_id == source.id
    assert short.author == "Ada"
    assert short.published_at == datetime(2026, 11, 27, 4, tzinfo=UTC)
    assert short.raw_summary == "Short RSS"
    assert short.full_text is not None and article_text in short.full_text
    assert unavailable.raw_summary == "RSS fallback"
    assert unavailable.full_text is None
    assert before_fetch <= unavailable.published_at <= datetime.now(UTC)
    assert len(long.raw_summary) == 20
    assert long.full_text is None


def test_conditional_request_skips_304(
    monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session], source: SourceConfig,
) -> None:
    settings = Settings(
        _env_file=None, user_agent="offline-test-agent", http_timeout_seconds=7,
        http_proxy="http://proxy.example.test:8080",
    )
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(304, headers={"ETag": '"current"'})

    factory = mock_http(monkeypatch, handle)
    parse = Mock(side_effect=AssertionError("304 must skip parsing"))
    monkeypatch.setattr(rss.feedparser, "parse", parse)
    state = SourceState(source_id=source.id, etag='"previous"', last_modified=LAST_MODIFIED)

    result = rss.RSSFetcher(settings, sessions).fetch(source, state)

    factory.assert_called_once_with(
        proxy=settings.http_proxy,
        timeout=7,
        headers={"User-Agent": "offline-test-agent"},
        follow_redirects=True,
    )
    parse.assert_not_called()
    request, = seen
    assert request.headers["If-None-Match"] == '"previous"'
    assert request.headers["If-Modified-Since"] == LAST_MODIFIED
    assert request.headers["User-Agent"] == "offline-test-agent"
    assert result.articles == []
    assert result.not_modified is True
    assert result.etag == '"current"'
    assert result.last_modified == LAST_MODIFIED


def test_atom_content_and_relative_link_with_full_text_disabled(
    monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session], source: SourceConfig,
) -> None:
    feed = """<feed xmlns="http://www.w3.org/2005/Atom">
      <title>Sample Atom</title><entry><id>urn:test:1</id><title>Atom title</title>
      <link href="posts/one" /><updated>2026-11-27T12:00:00+08:00</updated>
      <summary>Lower priority summary</summary><content type="html">&lt;p&gt;Body&lt;/p&gt;</content>
      </entry></feed>"""

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/feed.xml"
        return httpx.Response(200, text=feed)

    mock_http(monkeypatch, handle)
    source.fetch_full_text = False
    state = SourceState(source_id=source.id, etag='"old"', last_modified=LAST_MODIFIED)
    result = rss.RSSFetcher(Settings(_env_file=None), sessions).fetch(source, state)

    article, = result.articles
    assert article.url == "https://example.test/posts/one"
    assert article.raw_summary == "Body"
    assert article.full_text is None
    assert article.published_at == datetime(2026, 11, 27, 4, tzinfo=UTC)
    assert result.etag is None and result.last_modified is None


def test_invalid_feed_is_reported_to_the_caller(
    monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session], source: SourceConfig,
) -> None:
    mock_http(monkeypatch, lambda _: httpx.Response(200, text="<html><body>Error</body></html>"))
    with pytest.raises(ValueError, match="Invalid RSS/Atom feed for sample"):
        rss.RSSFetcher(Settings(_env_file=None), sessions).fetch(source, None)


def test_fetch_limits_candidates_to_newest_max_items_per_feed(
    monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session], source: SourceConfig,
) -> None:
    feed = """<rss version="2.0"><channel><title>Sample</title>
      <item><title>Oldest</title><link>https://example.test/oldest</link>
        <description>short</description><pubDate>Mon, 23 Nov 2026 12:00:00 GMT</pubDate></item>
      <item><title>Newest</title><link>https://example.test/newest</link>
        <description>short</description><pubDate>Thu, 26 Nov 2026 12:00:00 GMT</pubDate></item>
      <item><title>Middle</title><link>https://example.test/middle</link>
        <description>short</description><pubDate>Wed, 25 Nov 2026 12:00:00 GMT</pubDate></item>
      <item><title>Older</title><link>https://example.test/older</link>
        <description>short</description><pubDate>Tue, 24 Nov 2026 12:00:00 GMT</pubDate></item>
    </channel></rss>"""
    requested: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/feed.xml":
            return httpx.Response(200, text=feed)
        return httpx.Response(200, text="<html><body><article><p>Extracted body text.</p></article></body></html>")

    mock_http(monkeypatch, handle)
    settings = Settings(_env_file=None, max_items_per_feed=2, min_summary_length_for_fulltext=50)
    result = rss.RSSFetcher(settings, sessions).fetch(source, None)

    assert [article.title for article in result.articles] == ["Newest", "Middle"]
    assert requested == ["/feed.xml", "/newest", "/middle"]
