import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from ai_news_bot.api.app import create_app
from ai_news_bot.config import Settings
from ai_news_bot.db.models import AIArticle, DailyDigest, RawItem, SourceState
from ai_news_bot.fetchers import rss
from ai_news_bot.fetchers.extractor import hash_url
from ai_news_bot.processor import llm_client

API = "/api/v1"
ADMIN_HEADERS = {"X-API-Key": "test-admin-secret"}
PUBLISHED_AT = datetime(2026, 11, 27, 4, tzinfo=UTC)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    source = {
        "id": "sample", "name": "Sample Feed", "type": "rss", "url": "https://example.test/feed.xml",
        "category": "official", "region": "global", "weight": 10, "fetch_full_text": False,
        "interval_minutes": 30, "enabled": True,
    }
    other = {
        **source, "id": "other", "name": "Other Feed", "url": "https://example.test/other.xml",
        "category": "research", "region": "cn", "enabled": False,
    }
    sources = tmp_path / "sources.yaml"
    sources.write_text(yaml.safe_dump({"sources": [source, other]}), encoding="utf-8")
    return Settings(
        _env_file=None,
        database_url=str(URL.create("sqlite", database=str(tmp_path / "test.db"))),
        sources_config_path=sources,
        enable_scheduler=False,
        fetch_interval_minutes=30,
        digest_cron_hour=21,
        digest_cron_minute=0,
        timezone="Asia/Shanghai",
        admin_api_key=ADMIN_HEADERS["X-API-Key"],
        llm_api_key="offline-test",
        llm_base_url="https://llm.example.test/v1",
        llm_max_retries=0,
        site_title="前沿 & 技术",
        site_link="https://blog.example.test/",
        cors_allow_origins="https://blog.example.test, http://localhost:3000",
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as client:
        yield client


def add_article(
    session: Session,
    slug: str,
    title: str,
    *,
    summary: str = "摘要",
    published_at: datetime = PUBLISHED_AT,
    priority: str = "P0",
    tags: tuple[str, ...] = (),
    source_id: str = "sample",
) -> int:
    url = f"https://example.test/{slug}?a=1&b=2"
    raw = RawItem(
        source_id=source_id, url=url, url_hash=hash_url(url), title=slug,
        published_at=published_at, fetched_at=published_at, status="processed",
    )
    session.add(raw)
    session.flush()
    article = AIArticle(
        raw_item_id=raw.id, source_id=source_id, source_url=url,
        source_name="Sample Feed" if source_id == "sample" else "Other Feed",
        category="official" if source_id == "sample" else "research",
        region="global" if source_id == "sample" else "cn",
        priority=priority, title_zh=title, summary_one_liner=summary,
        highlights_json=json.dumps(["公开权重 <示例>"]), commentary="可以复现 & 分析",
        tags_json=json.dumps(tags), is_published=priority != "P2",
        published_at=published_at, processed_at=published_at,
    )
    session.add(article)
    session.flush()
    return article.id


@pytest.fixture
def article_ids(client: TestClient) -> dict[str, int]:
    with client.app.state.sessions.begin() as session:
        return {
            "one": add_article(session, "one", "发布 Agent <模型>", summary="Latency dropped by 20%_beta",
                               tags=("Agent", "agent", "Straße", "多模态")),
            "two": add_article(session, "two", "Agentic 评测", summary="STRASSE benchmark", priority="P1",
                               tags=("Agentic", "RAG"), source_id="other"),
            "older": add_article(session, "older", "模型更新", published_at=PUBLISHED_AT - timedelta(days=1),
                                 tags=("agent", "OpenAI")),
            "hidden": add_article(session, "hidden", "隐藏条目", published_at=PUBLISHED_AT + timedelta(hours=1),
                                  tags=("hidden", "Agent"), priority="P2"),
        }


def test_articles_order_page_and_detail(client: TestClient, article_ids: dict[str, int]) -> None:
    response = client.get(f"{API}/articles", params={"page": 2, "page_size": 1})
    assert response.status_code == 200
    data = response.json()
    assert (data["total"], data["page"], data["page_size"]) == (3, 2, 1)
    article = data["items"][0]
    assert article["id"] == article_ids["one"]
    assert article["highlights"] == ["公开权重 <示例>"]
    assert article["tags"] == ["Agent", "agent", "Straße", "多模态"]
    assert article["published_at"] == "2026-11-27T04:00:00Z"
    assert client.get(f"{API}/articles/{article['id']}").json() == article
    assert client.get(f"{API}/articles/{article_ids['hidden']}").status_code == 404
    assert client.get(f"{API}/articles/999999").status_code == 404
    assert client.get(f"{API}/articles", params={"page": 10**20}).json()["items"] == []


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, ["two", "one", "older"]),
        ({"priority": "P0"}, ["one", "older"]),
        ({"priority": "P0, P1"}, ["two", "one", "older"]),
        ({"priority": "P2"}, []),
        ({"category": "research", "region": "cn"}, ["two"]),
        ({"tag": "AgEnT"}, ["one", "older"]),
        ({"tag": "STRASSE"}, ["one"]),
        ({"q": "straße"}, ["two"]),
        ({"q": "20%_Beta", "since": "2026-11-27T12:00:00+08:00"}, ["one"]),
        ({"since": "2026-11-27T12:00:01+08:00"}, []),
    ],
)
def test_article_filters(
    client: TestClient, article_ids: dict[str, int], params: dict[str, str], expected: list[str],
) -> None:
    response = client.get(f"{API}/articles", params=params)
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == len(expected)
    assert [row["id"] for row in data["items"]] == [article_ids[key] for key in expected]


def test_invalid_query_params(client: TestClient) -> None:
    assert client.get(f"{API}/articles", params={"page": 0}).status_code == 422
    assert client.get(f"{API}/articles", params={"since": "bad date"}).status_code == 422
    assert client.get(f"{API}/digests", params={"page_size": 51}).status_code == 422


def test_digests_support_paging_and_embed_published_articles(client: TestClient, article_ids: dict[str, int]) -> None:
    assert client.get(f"{API}/digests/latest").status_code == 404
    with client.app.state.sessions.begin() as session:
        session.add_all([
            DailyDigest(digest_date="2026-11-26", title="旧日报", overview_md="# 旧", article_ids_json="[]",
                        created_at=PUBLISHED_AT),
            DailyDigest(
                digest_date="2026-11-27", title="新日报", overview_md="# 新", created_at=PUBLISHED_AT,
                article_ids_json=json.dumps([article_ids["one"], 999999, article_ids["two"], article_ids["hidden"]]),
            ),
        ])
    latest = client.get(f"{API}/digests/latest")
    assert latest.status_code == 200
    assert latest.json()["digest_date"] == "2026-11-27"
    assert latest.json()["overview_md"] == "# 新"
    assert latest.json()["created_at"] == "2026-11-27T04:00:00Z"
    assert [article["id"] for article in latest.json()["articles"]] == [article_ids["one"], article_ids["two"]]
    listing = client.get(f"{API}/digests", params={"page": 2, "page_size": 1}).json()
    assert listing["total"] == 2
    assert [row["digest_date"] for row in listing["items"]] == ["2026-11-26"]


def test_filter_metadata_counts_only_public_articles(client: TestClient, article_ids: dict[str, int]) -> None:
    response = client.get(f"{API}/meta/filters")
    assert response.status_code == 200
    data = response.json()
    labels = {item["name"].casefold(): item["count"] for item in data["tags"]}
    assert labels == {"agent": 2, "agentic": 1, "openai": 1, "rag": 1, "strasse": 1, "多模态": 1}
    assert data["sources"] == [{"id": "sample", "name": "Sample Feed", "count": 2},
                               {"id": "other", "name": "Other Feed", "count": 1}]
    assert data["categories"] == ["official", "research", "media", "community"]
    assert data["regions"] == ["global", "cn"]
    assert data["priorities"] == ["P0", "P1"]


def test_feed_limits_and_encodes_rss_items(client: TestClient, article_ids: dict[str, int]) -> None:
    with client.app.state.sessions.begin() as session:
        for index in range(32):
            add_article(session, f"archive-{index}", f"Archive {index}",
                        published_at=PUBLISHED_AT - timedelta(days=index + 2))
    response = client.get(f"{API}/feed.xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/rss+xml; charset=utf-8"
    root = ET.fromstring(response.content)
    assert root.tag == "rss" and root.attrib["version"] == "2.0"
    assert root.findtext("channel/title") == "前沿 & 技术"
    assert root.findtext("channel/link") == "https://blog.example.test/"
    items = root.findall("channel/item")
    assert len(items) == 30
    assert [item.findtext("title") for item in items[:3]] == ["Agentic 评测", "发布 Agent <模型>", "模型更新"]
    assert items[1].findtext("link") == "https://example.test/one?a=1&b=2"
    assert parsedate_to_datetime(items[1].findtext("pubDate")) == PUBLISHED_AT
    assert items[1].findtext("description") == (
        "<p>Latency dropped by 20%_beta</p><ul><li>公开权重 &lt;示例&gt;</li></ul><p>可以复现 &amp; 分析</p>"
    )


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/run-pipeline"), ("POST", "/generate-digest"), ("GET", "/sources-health"),
])
def test_admin_requires_key(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, f"{API}/admin{path}").status_code == 401
    assert client.request(method, f"{API}/admin{path}", headers={"X-API-Key": "incorrect"}).status_code == 401


@pytest.mark.parametrize("key", [None, "change-me-to-a-strong-secret"])
def test_admin_without_configured_secret_is_disabled(settings: Settings, key: str | None) -> None:
    config = Settings(**{**settings.model_dump(), "admin_api_key": key})
    with TestClient(create_app(config)) as client:
        response = client.get(f"{API}/admin/sources-health", headers={"X-API-Key": "change-me-to-a-strong-secret"})
        assert response.status_code == 401


def test_admin_pipeline_and_digest_through_mocked_services(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed = """<rss version="2.0"><channel><title>Sample</title>
      <item><title>Release</title><link>https://example.test/release</link>
      <pubDate>Fri, 27 Nov 2026 04:00:00 GMT</pubDate><description>New model</description></item>
    </channel></rss>"""
    requested: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text=feed)

    def mock_rss_client(**kwargs: object) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handle))

    mock_sdk = MagicMock()
    sdk = mock_sdk.return_value.__enter__.return_value
    summarized = json.dumps({
        "is_ai_relevant": True, "priority": "P0", "title_zh": "发布模型",
        "summary_one_liner": "模型发布。", "commentary": "支持本地评估。",
    })
    sdk.chat.completions.create.side_effect = [
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
        for text in (summarized, "## 今日综述", "## 更新综述")
    ]
    monkeypatch.setattr(rss, "Client", mock_rss_client)
    monkeypatch.setattr(llm_client, "OpenAI", mock_sdk)

    before = client.get(f"{API}/admin/sources-health", headers=ADMIN_HEADERS)
    assert before.status_code == 200 and len(before.json()) == 2
    assert before.json()[0]["last_fetched_at"] is None

    result = client.post(f"{API}/admin/run-pipeline", params={"source_ids": "sample"}, headers=ADMIN_HEADERS)
    assert result.status_code == 200
    assert result.json() == {"fetched_new": 1, "processed": 1, "failed": 0}
    result = client.post(f"{API}/admin/run-pipeline", json={"source_ids": []}, headers=ADMIN_HEADERS)
    assert result.json() == {"fetched_new": 0, "processed": 0, "failed": 0}
    assert requested == ["https://example.test/feed.xml"]

    response = client.post(f"{API}/admin/generate-digest", params={"date": "2026-11-27"}, headers=ADMIN_HEADERS)
    assert response.status_code == 200
    assert response.json()["overview_md"] == "## 今日综述"
    update = client.post(f"{API}/admin/generate-digest", json={"date": "2026-11-27"}, headers=ADMIN_HEADERS)
    assert update.status_code == 200
    assert update.json()["id"] == response.json()["id"]
    assert update.json()["overview_md"] == "## 更新综述"
    assert client.get(f"{API}/digests/latest").json()["articles"][0]["title_zh"] == "发布模型"

    with client.app.state.sessions.begin() as session:
        session.add(SourceState(source_id="other", consecutive_failures=2, last_fetched_at=PUBLISHED_AT,
                                last_error="HTTP 503"))
    health = client.get(f"{API}/admin/sources-health", headers=ADMIN_HEADERS).json()
    assert health[0]["last_success_at"].endswith("Z")
    assert health[1]["enabled"] is False
    assert health[1]["last_fetched_at"] == "2026-11-27T04:00:00Z"
    assert health[1]["consecutive_failures"] == 2 and health[1]["last_error"] == "HTTP 503"


def test_admin_digest_empty_and_invalid_date(client: TestClient) -> None:
    assert client.post(f"{API}/admin/generate-digest", headers=ADMIN_HEADERS).json() is None
    for value in ("20261127", "2026-02-30"):
        response = client.post(f"{API}/admin/generate-digest", params={"date": value}, headers=ADMIN_HEADERS)
        assert response.status_code == 422


def test_cors_uses_configured_origins(client: TestClient) -> None:
    allowed = client.get(f"{API}/articles", headers={"Origin": "https://blog.example.test"})
    assert allowed.headers["access-control-allow-origin"] == "https://blog.example.test"
    blocked = client.get(f"{API}/articles", headers={"Origin": "https://unlisted.example.test"})
    assert "access-control-allow-origin" not in blocked.headers
    preflight = client.options(f"{API}/admin/run-pipeline", headers={
        "Origin": "http://localhost:3000",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "X-API-Key,Content-Type",
    })
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_scheduler_lifecycle(settings: Settings, client: TestClient) -> None:
    assert client.app.state.scheduler is None
    later_hour = (datetime.now(ZoneInfo(settings.timezone)).hour + 2) % 24
    config = settings.model_copy(update={"enable_scheduler": True, "digest_cron_hour": later_hour})
    app = create_app(config)
    with TestClient(app):
        scheduler = app.state.scheduler
        assert scheduler.running
        fetch_job = scheduler.get_job("fetch")
        assert fetch_job.kwargs == {"due_only": True}
        assert fetch_job.trigger.interval == timedelta(minutes=settings.fetch_interval_minutes)
        digest_job = scheduler.get_job("digest")
        assert digest_job.next_run_time.hour == later_hour
        assert digest_job.next_run_time.minute == settings.digest_cron_minute
        assert str(digest_job.trigger.timezone) == settings.timezone
    assert not scheduler.running
