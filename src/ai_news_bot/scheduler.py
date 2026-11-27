from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings
from ai_news_bot.pipeline.runner import PipelineRunner
from ai_news_bot.processor.digest import generate_digest


def create_scheduler(
    settings: Settings, sessions: sessionmaker[Session], runner: PipelineRunner,
) -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone=ZoneInfo(settings.timezone))
    scheduler.add_job(
        runner.run_all,
        trigger="interval",
        id="fetch",
        minutes=settings.fetch_interval_minutes,
        kwargs={"due_only": True},
    )
    scheduler.add_job(
        generate_digest,
        trigger="cron",
        id="digest",
        hour=settings.digest_cron_hour,
        minute=settings.digest_cron_minute,
        args=[settings, sessions],
    )
    return scheduler
