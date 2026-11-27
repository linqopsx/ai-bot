import json
import logging
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings
from ai_news_bot.db.models import AIArticle, DailyDigest
from ai_news_bot.processor.llm_client import open_llm

logger = logging.getLogger(__name__)
DIGEST_PROMPT = """你是 AI 新闻编辑。根据用户提供的已发布报道，按主题汇总要点。
输出 200 到 400 字的简体中文 Markdown 综述，保留常用 AI 英文术语与模型名称。
优先覆盖 P0 事件，只使用报道中提供的事实。"""


def generate_digest(
    settings: Settings, sessions: sessionmaker[Session], target_date: date | None = None,
) -> DailyDigest | None:
    timezone = ZoneInfo(settings.timezone)
    if target_date is None:
        local_now = datetime.now(timezone)
        target_date = local_now.date()
        end = local_now.astimezone(UTC)
        start = end - timedelta(hours=24)
    else:
        start = datetime.combine(target_date, time.min, tzinfo=timezone).astimezone(UTC)
        end = datetime.combine(target_date + timedelta(days=1), time.min, tzinfo=timezone).astimezone(UTC)
    day = target_date.isoformat()

    query = (
        select(AIArticle.id, AIArticle.priority, AIArticle.title_zh, AIArticle.summary_one_liner)
        .where(AIArticle.is_published.is_(True), AIArticle.published_at >= start, AIArticle.published_at < end)
        .order_by(AIArticle.published_at.desc(), AIArticle.id.desc())
    )
    with sessions() as session:
        articles = session.execute(query).all()
    if not articles:
        logger.info("No published articles for digest %s", day)
        return None

    lines = [f"[{priority}] {title} - {summary}" for _, priority, title, summary in articles]
    with open_llm(settings) as llm:
        overview = llm.complete(DIGEST_PROMPT, "\n".join(lines), str)

    values = {
        "title": f"{day} AI 前沿日报",
        "overview_md": overview,
        "article_ids_json": json.dumps([row.id for row in articles]),
        "created_at": datetime.now(UTC),
    }
    statement = insert(DailyDigest).values(digest_date=day, **values)
    statement = statement.on_conflict_do_update(index_elements=[DailyDigest.digest_date], set_=values)
    with sessions.begin() as session:
        session.execute(statement)
        digest = session.scalars(select(DailyDigest).where(DailyDigest.digest_date == day)).one()
        session.expunge(digest)
    return digest
