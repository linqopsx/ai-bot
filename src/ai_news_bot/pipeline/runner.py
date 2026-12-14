import logging
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings, SourceConfig, load_sources
from ai_news_bot.db.models import AIArticle, CodexResetSignal, RawItem, SourceState
from ai_news_bot.fetchers.base import BaseFetcher
from ai_news_bot.fetchers.extractor import hash_url
from ai_news_bot.fetchers.rss import RSSFetcher
from ai_news_bot.fetchers.x import XFetcher
from ai_news_bot.processor.llm_client import LLMConfigurationError, LLMRequestError, open_llm
from ai_news_bot.processor.reset_radar import PREFILTER_MISS, RADAR_SOURCES, extract_reset_fields, matches_prefilter
from ai_news_bot.processor.summarizer import summarize_article

logger = logging.getLogger(__name__)


@dataclass
class FetchSummary:
    sources_checked: int = 0
    fetched_new: int = 0
    not_modified: int = 0
    failed: int = 0


@dataclass
class ProcessSummary:
    processed: int = 0
    skipped: int = 0
    failed: int = 0


@dataclass
class RunSummary:
    fetch: FetchSummary
    process: ProcessSummary


class PipelineRunner:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session]) -> None:
        self.settings = settings
        self.sessions = sessions
        self.fetchers: dict[str, BaseFetcher] = {
            "rss": RSSFetcher(settings, sessions),
            "x": XFetcher(settings, sessions),
        }

    def run_fetch(self, source_ids: list[str] | None = None, *, due_only: bool = False) -> FetchSummary:
        summary = FetchSummary()
        started_at = datetime.now(UTC)
        poll_minute = started_at.replace(second=0, microsecond=0)
        for source in load_sources(self.settings.sources_config_path):
            if not source.enabled or (source_ids is not None and source.id not in source_ids):
                continue
            with self.sessions() as session:
                state = session.get(SourceState, source.id)
            if due_only and state is not None and state.last_fetched_at is not None:
                last_poll = state.last_fetched_at.replace(tzinfo=UTC, second=0, microsecond=0)
                if poll_minute - last_poll < timedelta(minutes=source.interval_minutes):
                    continue
            summary.sources_checked += 1
            try:
                added, not_modified = self._fetch_source(source, state, started_at)
            except Exception as exc:
                summary.failed += 1
                error = f"{type(exc).__name__}: {exc}"
                logger.warning("Fetch failed for %s: %s", source.id, error)
                values = {"last_fetched_at": started_at, "last_error": error}
                statement = insert(SourceState).values(source_id=source.id, consecutive_failures=1, **values)
                with self.sessions.begin() as session:
                    session.execute(statement.on_conflict_do_update(
                        index_elements=[SourceState.source_id],
                        set_={**values, "consecutive_failures": SourceState.consecutive_failures + 1},
                    ))
                continue
            summary.fetched_new += added
            summary.not_modified += int(not_modified)
        return summary

    def _fetch_source(
        self, source: SourceConfig, state: SourceState | None, started_at: datetime,
    ) -> tuple[int, bool]:
        result = self.fetchers[source.type].fetch(source, state)
        fetched_at = datetime.now(UTC)
        added = 0
        with self.sessions.begin() as session:
            for article in result.articles:
                statement = insert(RawItem).values(
                    **article.model_dump(),
                    url_hash=hash_url(article.url),
                    fetched_at=fetched_at,
                )
                inserted = session.execute(statement.on_conflict_do_nothing(index_elements=[RawItem.url_hash]))
                added += inserted.rowcount

            values = {
                "etag": result.etag,
                "last_modified": result.last_modified,
                "last_fetched_at": started_at,
                "last_success_at": fetched_at,
                "consecutive_failures": 0,
                "last_error": None,
            }
            statement = insert(SourceState).values(source_id=source.id, **values)
            session.execute(statement.on_conflict_do_update(index_elements=[SourceState.source_id], set_=values))
        return added, result.not_modified

    def run_process(self, limit: int | None = None) -> ProcessSummary:
        batch_limit = self.settings.fetch_batch_limit_per_run if limit is None else limit
        sources = {source.id: source for source in load_sources(self.settings.sources_config_path)}
        radar_only = [source.id for source in sources.values() if source.radar_only]
        query = (
            select(RawItem).where(RawItem.status == "pending", RawItem.source_id.not_in(radar_only))
            .order_by(RawItem.published_at.desc(), RawItem.id.desc())
            .limit(batch_limit)
        )
        with self.sessions() as session:
            items = list(session.scalars(query))
        summary = ProcessSummary()
        if not items:
            return summary

        with open_llm(self.settings) as llm:
            for item in items:
                source = sources.get(item.source_id)
                article: AIArticle | None = None
                error: str | None = None
                if source is None:
                    error = f"Source {item.source_id} is missing from sources configuration"
                else:
                    try:
                        article = summarize_article(item, source, llm, self.settings.max_input_chars_for_llm)
                    except LLMRequestError as exc:
                        error = str(exc)

                if article is None:
                    status = "failed"
                    logger.warning("Processing failed for raw item %s from %s: %s", item.id, item.source_id, error)
                else:
                    status = "processed" if article.is_published else "skipped"

                with self.sessions.begin() as session:
                    # Another run may finish this item while the LLM request is in flight.
                    updated = session.execute(
                        update(RawItem).where(RawItem.id == item.id, RawItem.status == "pending")
                        .values(status=status, error_msg=error)
                    )
                    if not updated.rowcount:
                        continue
                    if article is not None:
                        session.add(article)

                summary.failed += int(status == "failed")
                summary.processed += int(article is not None)
                summary.skipped += int(status == "skipped")
        return summary

    def run_reset_radar(self) -> ProcessSummary:
        evaluated = select(CodexResetSignal.id).where(CodexResetSignal.raw_item_id == RawItem.id).exists()
        query = (
            select(RawItem).where(RawItem.source_id.in_(RADAR_SOURCES), ~evaluated)
            .order_by(RawItem.published_at.desc(), RawItem.id.desc())
        )
        with self.sessions() as session:
            items = list(session.scalars(query))
        summary = ProcessSummary()
        if not items:
            return summary

        sources = {source.id: source for source in load_sources(self.settings.sources_config_path)}
        with ExitStack() as stack:
            llm = None
            for item in items:
                source = sources.get(item.source_id)
                # Use the author's text, not content from unrelated external links.
                body = item.raw_summary or item.full_text or ""
                text = f"{item.title}\n{body}".strip()
                classifier = "prefilter"
                fields = PREFILTER_MISS
                if matches_prefilter(item.source_id, text):
                    try:
                        if llm is None:
                            llm = stack.enter_context(open_llm(self.settings))
                        fields = extract_reset_fields(item, text[:self.settings.max_input_chars_for_llm], llm)
                        classifier = "llm"
                    except (LLMConfigurationError, LLMRequestError) as exc:
                        # Leave no verdict so a later run can retry. Shared sources own their blog status.
                        logger.warning("Radar failed for raw item %s from %s: %s", item.id, item.source_id, exc)
                        if source and source.radar_only:
                            with self.sessions.begin() as session:
                                session.execute(
                                    update(RawItem).where(RawItem.id == item.id, ~evaluated)
                                    .values(status="failed", error_msg=str(exc))
                                )
                        summary.failed += 1
                        continue

                statement = insert(CodexResetSignal).values(
                    raw_item_id=item.id, source_id=item.source_id, source_name=source.name if source else item.source_id,
                    source_url=item.url, published_at=item.published_at, created_at=datetime.now(UTC),
                    classifier=classifier, excerpt=(body or item.title)[:400], **fields.model_dump(),
                )
                skipped = fields.event_type == "none"
                with self.sessions.begin() as session:
                    inserted = session.execute(
                        statement.on_conflict_do_nothing(index_elements=[CodexResetSignal.raw_item_id])
                    )
                    if not inserted.rowcount:
                        continue
                    if source and source.radar_only:
                        session.execute(
                            update(RawItem).where(RawItem.id == item.id)
                            .values(status="skipped" if skipped else "processed", error_msg=None)
                        )
                summary.processed += 1
                summary.skipped += int(skipped)
        return summary

    def run_all(self, source_ids: list[str] | None = None, *, due_only: bool = False) -> RunSummary:
        fetch = self.run_fetch(source_ids, due_only=due_only)
        try:
            process = self.run_process()
        except LLMConfigurationError as exc:
            logger.warning("Article processing deferred: %s", exc)
            process = ProcessSummary()
        self.run_reset_radar()
        return RunSummary(fetch=fetch, process=process)
