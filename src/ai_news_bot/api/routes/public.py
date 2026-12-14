import json
from collections.abc import Sequence
from email.utils import format_datetime
from html import escape
from typing import Annotated, Any, TypeVar
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Header, HTTPException, Query, Response
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from ai_news_bot.api.deps import DbDep, SettingsDep
from ai_news_bot.api.schemas import (
    Article,
    ArticleFilters,
    Digest,
    DigestDetail,
    FilterMetadata,
    Page,
    Pagination,
    ResetRadarSnapshot,
    SourceCount,
    TagCount,
)
from ai_news_bot.db.models import AIArticle, DailyDigest
from ai_news_bot.processor.reset_radar import build_reset_radar_snapshot, monitored_radar_sources

router = APIRouter(tags=["public"])
T = TypeVar("T")
ARTICLE_ORDER = (AIArticle.published_at.desc(), AIArticle.id.desc())
XML_ILLEGAL_CHARACTERS = str.maketrans("", "", "".join(chr(i) for i in range(32) if i not in (9, 10, 13)) + "\ufffe\uffff")


def _page_items(db: Session, query: Select[tuple[T]], pagination: Pagination) -> tuple[int, Sequence[T]]:
    count = select(func.count()).select_from(query.order_by(None).subquery())
    total = db.execute(count).scalar_one()
    offset = (pagination.page - 1) * pagination.page_size
    rows = db.scalars(query.offset(offset).limit(pagination.page_size)).all() if offset < total else []
    return total, rows


@router.get("/codex/reset-radar", response_model=ResetRadarSnapshot, responses={304: {"description": "Not Modified"}})
def reset_radar(
    db: DbDep, settings: SettingsDep, response: Response, if_none_match: Annotated[str | None, Header()] = None,
) -> dict[str, Any] | Response:
    snapshot = build_reset_radar_snapshot(
        db,
        sources_monitored=monitored_radar_sources(
            settings.sources_config_path, strict=False, enabled_only=True,
        ),
    )
    tag = f'"{snapshot["content_hash"][:20]}"'
    etag = f"W/{tag}"
    if if_none_match and any(
        token.strip() in ("*", tag, etag) for token in if_none_match.split(",")
    ):
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return snapshot


@router.get("/articles")
def list_articles(db: DbDep, filters: Annotated[ArticleFilters, Query()]) -> Page[Article]:
    query = select(AIArticle).where(AIArticle.is_published.is_(True)).order_by(*ARTICLE_ORDER)
    if filters.priority is not None:
        priorities = [part.strip().upper() for part in filters.priority.split(",") if part.strip()]
        query = query.where(AIArticle.priority.in_(priorities))
    if filters.category is not None:
        query = query.where(AIArticle.category == filters.category)
    if filters.region is not None:
        query = query.where(AIArticle.region == filters.region)
    if filters.tag is not None:
        tags = func.json_each(AIArticle.tags_json).table_valued("value")
        matching_tag = select(1).select_from(tags).where(func.casefold(tags.c.value) == filters.tag.casefold())
        query = query.where(matching_tag.exists())
    if filters.q is not None:
        keyword = filters.q.casefold()
        query = query.where(or_(
            func.instr(func.casefold(AIArticle.title_zh), keyword) > 0,
            func.instr(func.casefold(AIArticle.summary_one_liner), keyword) > 0,
        ))
    if filters.since is not None:
        query = query.where(AIArticle.published_at >= filters.since)
    total, rows = _page_items(db, query, filters)
    return Page[Article](
        total=total,
        page=filters.page,
        page_size=filters.page_size,
        items=[Article.model_validate(row) for row in rows],
    )


@router.get("/articles/{article_id}")
def get_article(article_id: int, db: DbDep) -> Article:
    query = select(AIArticle).where(AIArticle.id == article_id, AIArticle.is_published.is_(True))
    article = db.scalar(query)
    if article is None:
        raise HTTPException(status_code=404, detail="Article not found")
    return Article.model_validate(article)


@router.get("/digests/latest")
def latest_digest(db: DbDep) -> DigestDetail:
    row = db.scalar(select(DailyDigest).order_by(DailyDigest.digest_date.desc()).limit(1))
    if row is None:
        raise HTTPException(status_code=404, detail="Digest not found")
    digest = DigestDetail.model_validate(row)
    query = select(AIArticle).where(AIArticle.is_published.is_(True), AIArticle.id.in_(digest.article_ids))
    articles = {article.id: Article.model_validate(article) for article in db.scalars(query)}
    digest.articles = [articles[article_id] for article_id in digest.article_ids if article_id in articles]
    return digest


@router.get("/digests")
def list_digests(db: DbDep, pagination: Annotated[Pagination, Query()]) -> Page[Digest]:
    total, rows = _page_items(db, select(DailyDigest).order_by(DailyDigest.digest_date.desc()), pagination)
    return Page[Digest](
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
        items=[Digest.model_validate(row) for row in rows],
    )


@router.get("/meta/filters")
def filter_metadata(db: DbDep) -> FilterMetadata:
    tags: dict[str, TagCount] = {}
    sources: dict[str, SourceCount] = {}
    query = (
        select(AIArticle.source_id, AIArticle.source_name, AIArticle.tags_json)
        .where(AIArticle.is_published.is_(True)).order_by(*ARTICLE_ORDER)
    )
    for source_id, source_name, tags_json in db.execute(query):
        if source_id not in sources:
            sources[source_id] = SourceCount(id=source_id, name=source_name, count=0)
        sources[source_id].count += 1
        labels = {tag.casefold(): tag for tag in json.loads(tags_json)}
        for key, label in labels.items():
            if key not in tags:
                tags[key] = TagCount(name=label, count=0)
            tags[key].count += 1
    return FilterMetadata(
        tags=sorted(tags.values(), key=lambda tag: (-tag.count, tag.name.casefold())),
        sources=sorted(sources.values(), key=lambda source: (-source.count, source.id)),
        categories=["official", "research", "media", "community"],
        regions=["global", "cn"],
        priorities=["P0", "P1"],
    )


@router.get("/feed.xml", response_class=Response, responses={200: {"content": {"application/rss+xml": {}}}})
def rss_feed(db: DbDep, settings: SettingsDep) -> Response:
    query = select(AIArticle).where(AIArticle.is_published.is_(True)).order_by(*ARTICLE_ORDER).limit(30)
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = settings.site_title
    ET.SubElement(channel, "link").text = str(settings.site_link)
    ET.SubElement(channel, "description").text = "AI 前沿资讯"
    ET.SubElement(channel, "language").text = "zh-CN"
    for row in db.scalars(query):
        article = Article.model_validate(row)
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = article.title_zh
        ET.SubElement(item, "link").text = article.source_url
        ET.SubElement(item, "guid", isPermaLink="true").text = article.source_url
        ET.SubElement(item, "pubDate").text = format_datetime(article.published_at, usegmt=True)
        sections = [f"<p>{escape(article.summary_one_liner)}</p>"]
        if article.highlights:
            bullets = "".join(f"<li>{escape(point)}</li>" for point in article.highlights)
            sections.append(f"<ul>{bullets}</ul>")
        if article.commentary:
            sections.append(f"<p>{escape(article.commentary)}</p>")
        ET.SubElement(item, "description").text = "".join(sections)
    xml = ET.tostring(rss, encoding="unicode", xml_declaration=True).translate(XML_ILLEGAL_CHARACTERS)
    return Response(xml, media_type="application/rss+xml; charset=utf-8")
