import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from httpx import Client
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings, SourceConfig
from ai_news_bot.db.models import RawItem, SourceState
from ai_news_bot.fetchers.base import BaseFetcher, FetchResult, RawArticle
from ai_news_bot.fetchers.extractor import extract_full_text, hash_url

logger = logging.getLogger(__name__)
INTERNAL_X_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "t.co", "pic.twitter.com"}


class XFetcher(BaseFetcher):
    """Fetch recent posts from an X (Twitter) account via TikHub or TwitterAPI.io."""

    def __init__(self, settings: Settings, sessions: sessionmaker[Session]) -> None:
        self.settings = settings
        self.sessions = sessions

    def fetch(self, source: SourceConfig, state: SourceState | None) -> FetchResult:
        del state
        key = self.settings.x_api_key.get_secret_value().strip() if self.settings.x_api_key else ""
        if not key or key == "your-x-api-key-here":
            raise ValueError("Set X_API_KEY in .env or the environment to fetch X sources")
        if not source.handle:
            raise ValueError(f"X source {source.id} is missing handle")

        base_url = str(self.settings.x_api_base_url).rstrip("/")
        if self.settings.x_api_provider == "tikhub":
            method = "fetch_user_tweet_replies" if source.include_replies else "fetch_user_post_tweet"
            endpoint = f"{base_url}/api/v1/twitter/web/{method}"
            params: dict[str, str] = {"screen_name": source.handle}
            headers = {
                "Authorization": f"Bearer {key}",
                "User-Agent": self.settings.user_agent,
            }
        else:
            endpoint = f"{base_url}/twitter/user/last_tweets"
            params = {
                "userName": source.handle,
                "includeReplies": str(source.include_replies).lower(),
            }
            headers = {
                "X-API-Key": key,
                "User-Agent": self.settings.user_agent,
            }

        with Client(
            proxy=self.settings.http_proxy or None,
            timeout=self.settings.http_timeout_seconds,
            headers=headers,
            follow_redirects=True,
        ) as client:
            response = client.get(endpoint, params=params)
            response.raise_for_status()
            payload = response.json()
            raw_tweets = _extract_tweets_list(payload, self.settings.x_api_provider, source.handle)

            candidates: dict[str, tuple[RawArticle, list[str]]] = {}
            fetched_at = datetime.now(UTC)

            for tweet in raw_tweets:
                if not isinstance(tweet, dict):
                    continue
                parsed = _parse_tweet(tweet, source, fetched_at)
                if parsed is None:
                    continue
                article, external_urls = parsed
                candidates.setdefault(hash_url(article.url), (article, external_urls))

            if not candidates:
                return FetchResult()

            if len(candidates) > self.settings.max_items_per_feed:
                newest = sorted(
                    candidates.items(),
                    key=lambda pair: pair[1][0].published_at,
                    reverse=True,
                )[: self.settings.max_items_per_feed]
                candidates = dict(newest)

            query = select(RawItem.url_hash).where(RawItem.url_hash.in_(candidates))
            with self.sessions() as session:
                existing = set(session.scalars(query))

            result = FetchResult()
            for url_hash, (article, external_urls) in candidates.items():
                if url_hash in existing:
                    continue
                if source.fetch_full_text and external_urls:
                    enriched = _enrich_with_external_link(article.raw_summary, external_urls, client)
                    if enriched:
                        article.full_text = enriched
                result.articles.append(article)

        return result


def _extract_tweets_list(payload: dict[str, Any], provider: str, handle: str) -> list[Any]:
    if provider == "tikhub":
        code = payload.get("code")
        if code is not None and code != 200:
            msg = payload.get("message") or payload.get("message_zh") or f"code {code}"
            raise ValueError(f"TikHub X API error for @{handle}: {msg}")
        data = payload.get("data")
        if isinstance(data, dict):
            timeline = data.get("timeline")
            if isinstance(timeline, list):
                return timeline
        return []

    if payload.get("status") == "error":
        raise ValueError(f"X API error for @{handle}: {payload.get('msg') or 'unknown error'}")
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("tweets"), list):
        return data["tweets"]
    tweets = payload.get("tweets")
    return tweets if isinstance(tweets, list) else []


def _parse_tweet(
    tweet: dict[str, Any], source: SourceConfig, fetched_at: datetime,
) -> tuple[RawArticle, list[str]] | None:
    text = str(tweet.get("text") or "").strip()
    tweet_id = str(tweet.get("tweet_id") or tweet.get("id") or "").strip()
    if not tweet_id or not text:
        return None

    conversation = tweet.get("conversation_id") or tweet.get("conversationId")
    is_reply = bool(
        tweet.get("isReply") or tweet.get("in_reply_to_status_id_str")
        or tweet.get("in_reply_to_status_id") or tweet.get("in_reply_to_screen_name")
        or (conversation and str(conversation) != tweet_id)
    )
    is_retweet = bool(
        tweet.get("isRetweet")
        or tweet.get("retweeted_tweet")
        or tweet.get("retweeted")
        or text.startswith("RT @")
    )
    if not source.include_replies and is_reply:
        return None
    # A mixed timeline must not claim a normal post's globally unique URL before the blog feed.
    if source.radar_only and source.include_replies and not is_reply:
        return None
    if not source.include_retweets and is_retweet:
        return None

    author_info = tweet.get("author") or tweet.get("user_info") or {}
    if not isinstance(author_info, dict):
        author_info = {}
    url = str(tweet.get("url") or "").strip()
    url_handle = ""
    if url:
        parts_url = [seg for seg in urlsplit(url).path.split("/") if seg]
        if len(parts_url) >= 3 and parts_url[1].lower() == "status" and parts_url[0].lower() != "i":
            url_handle = parts_url[0].lstrip("@")
    explicit_handle = str(
        author_info.get("screen_name") or author_info.get("userName") or url_handle or ""
    ).strip().lstrip("@")
    if (source.include_replies or source.radar_only) and source.handle and explicit_handle and explicit_handle.casefold() != source.handle.casefold():
        return None
    handle = explicit_handle or str(source.handle or "").strip().lstrip("@")
    author_name = str(author_info.get("name") or "").strip()
    author = f"{author_name} (@{handle})" if author_name and handle else (f"@{handle}" if handle else None)

    if not url:
        url = f"https://x.com/{handle}/status/{tweet_id}"

    published_at = _parse_twitter_time(tweet.get("created_at") or tweet.get("createdAt"), fetched_at)

    parts = [text]
    quoted = tweet.get("quoted_tweet") or tweet.get("quotedTweet") or tweet.get("quoted")
    if isinstance(quoted, dict):
        q_text = str(quoted.get("text") or "").strip()
        q_author_obj = quoted.get("author") or quoted.get("user_info") or {}
        q_author = str(
            (q_author_obj.get("screen_name") or q_author_obj.get("userName") or "")
            if isinstance(q_author_obj, dict) else ""
        ).strip()
        if q_text:
            prefix = f"@{q_author}: " if q_author else ""
            parts.append(f"\n[Quoted Tweet] {prefix}{q_text}")

    first_line = next((line.strip() for line in text.splitlines() if line.strip()), text)
    if len(first_line) > 100:
        first_line = first_line[:97].rstrip() + "..."
    title = f"@{handle}: {first_line}" if handle else first_line

    external_urls = _extract_external_urls(tweet)
    return (
        RawArticle(
            source_id=source.id,
            url=url,
            title=title,
            author=author,
            published_at=published_at,
            raw_summary="\n".join(parts),
        ),
        external_urls,
    )


def _parse_twitter_time(value: Any, fallback: datetime) -> datetime:
    if not isinstance(value, str) or not value.strip():
        return fallback
    raw = value.strip()
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        except ValueError:
            continue
    return fallback


def _extract_external_urls(tweet: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    entities = tweet.get("entities")
    if not isinstance(entities, dict):
        return urls
    for item in entities.get("urls") or []:
        if not isinstance(item, dict):
            continue
        candidate = str(item.get("expanded_url") or item.get("unwound_url") or item.get("url") or "").strip()
        if not candidate:
            continue
        parts = urlsplit(candidate)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            continue
        if parts.hostname.lower() in INTERNAL_X_HOSTS:
            continue
        if candidate not in urls:
            urls.append(candidate)
    return urls


def _enrich_with_external_link(summary: str, external_urls: list[str], client: Client) -> str | None:
    for ext_url in external_urls[:1]:
        extracted = extract_full_text(ext_url, client)
        if extracted:
            return f"{summary}\n\n[Attached Link: {ext_url}]\n{extracted}"
    return None
