import logging
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

import feedparser
from httpx import Client, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings, SourceConfig
from ai_news_bot.db.models import RawItem, SourceState
from ai_news_bot.fetchers.base import BaseFetcher, FetchResult, RawArticle
from ai_news_bot.fetchers.extractor import clean_html_to_text, extract_full_text, hash_url

logger = logging.getLogger(__name__)


class RSSFetcher(BaseFetcher):
    def __init__(self, settings: Settings, sessions: sessionmaker[Session]) -> None:
        self.settings = settings
        self.sessions = sessions

    def fetch(self, source: SourceConfig, state: SourceState | None) -> FetchResult:
        headers: dict[str, str] = {}
        if state is not None:
            if state.etag:
                headers["If-None-Match"] = state.etag
            if state.last_modified:
                headers["If-Modified-Since"] = state.last_modified

        with Client(
            proxy=self.settings.http_proxy or None,
            timeout=self.settings.http_timeout_seconds,
            headers={"User-Agent": self.settings.user_agent},
            follow_redirects=True,
        ) as client:
            response = client.get(str(source.url), headers=headers)
            etag = response.headers.get("ETag")
            last_modified = response.headers.get("Last-Modified")
            if response.status_code == 304:
                return FetchResult(
                    etag=etag or (state.etag if state is not None else None),
                    last_modified=last_modified or (state.last_modified if state is not None else None),
                    not_modified=True,
                )

            response.raise_for_status()
            result = FetchResult(etag=etag, last_modified=last_modified)
            candidates = _parse_feed(response, source.id)
            if not candidates:
                return result

            if len(candidates) > self.settings.max_items_per_feed:
                newest = sorted(
                    candidates.items(),
                    key=lambda pair: pair[1].published_at,
                    reverse=True,
                )[: self.settings.max_items_per_feed]
                candidates = dict(newest)

            query = select(RawItem.url_hash).where(RawItem.url_hash.in_(candidates))
            with self.sessions() as session:
                existing = set(session.scalars(query))

            min_length = self.settings.min_summary_length_for_fulltext
            for url_hash, article in candidates.items():
                if url_hash in existing:
                    continue
                if source.fetch_full_text and len(article.raw_summary) < min_length:
                    article.full_text = extract_full_text(article.url, client)
                result.articles.append(article)

        return result


def _parse_feed(response: Response, source_id: str) -> dict[str, RawArticle]:
    feed = feedparser.parse(response.content)
    parse_error = feed.get("bozo_exception")
    if not feed.version or (parse_error and not feed.entries):
        raise ValueError(f"Invalid RSS/Atom feed for {source_id}: {parse_error or 'unrecognized feed format'}")
    if parse_error:
        logger.warning("Feed %s was parsed with errors: %s", source_id, parse_error)

    articles: dict[str, RawArticle] = {}
    fetched_at = datetime.now(UTC)
    feed_url = str(response.url)
    for entry in feed.entries:
        article = _parse_article(entry, source_id, feed_url, fetched_at)
        if article is not None:
            articles.setdefault(hash_url(article.url), article)
    return articles


def _parse_article(
    entry: feedparser.FeedParserDict,
    source_id: str,
    feed_url: str,
    fetched_at: datetime,
) -> RawArticle | None:
    link = entry.get("link", "").strip()
    title = entry.get("title", "").strip()
    if not link or not title:
        return None

    try:
        url = urljoin(feed_url, link)
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        return None

    date_fields = entry.get("published_parsed") or entry.get("updated_parsed")
    published_at = datetime(*date_fields[:6], tzinfo=UTC) if date_fields else fetched_at
    content = entry.get("content") or []
    html = content[0].get("value") if content else ""
    html = html or entry.get("summary") or entry.get("description") or ""
    return RawArticle(
        source_id=source_id,
        url=url,
        title=title,
        author=entry.get("author"),
        published_at=published_at,
        raw_summary=clean_html_to_text(html),
    )
