import argparse
import json
from dataclasses import asdict
from datetime import date
from importlib.util import find_spec
from zoneinfo import ZoneInfoNotFoundError

from sqlalchemy.orm import sessionmaker

from ai_news_bot.config import Settings
from ai_news_bot.db.database import create_db_engine, init_db
from ai_news_bot.logging_config import configure_logging
from ai_news_bot.pipeline.runner import PipelineRunner
from ai_news_bot.processor.digest import generate_digest
from ai_news_bot.processor.llm_client import LLMRequestError


def parse_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Use YYYY-MM-DD") from None
    if parsed.isoformat() != value:
        raise argparse.ArgumentTypeError("Use YYYY-MM-DD")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai-news-bot")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="Create SQLite tables")
    commands.add_parser("fetch", help="Fetch configured feeds")
    commands.add_parser("process", help="Summarize pending articles")
    commands.add_parser("run", help="Fetch and then summarize")
    digest_command = commands.add_parser("digest", help="Generate the daily digest")
    digest_command.add_argument("--date", type=parse_date, metavar="YYYY-MM-DD")
    commands.add_parser("serve", help="Start the FastAPI server")
    args = parser.parse_args(argv)
    if args.command == "serve" and find_spec("ai_news_bot.api.app") is None:
        parser.error("serve requires the FastAPI app from milestone M4")

    configure_logging()
    try:
        settings = Settings()
        if args.command == "serve":
            import uvicorn

            uvicorn.run("ai_news_bot.api.app:create_app", factory=True, host=settings.api_host, port=settings.api_port)
            return 0

        engine = create_db_engine(settings.database_url)
        try:
            init_db(engine)
            sessions = sessionmaker(engine)
            runner = PipelineRunner(settings, sessions)
            if args.command == "init-db":
                result = {"initialized": True}
            elif args.command == "fetch":
                result = asdict(runner.run_fetch())
            elif args.command == "process":
                result = asdict(runner.run_process())
            elif args.command == "run":
                result = asdict(runner.run_all())
            else:
                digest = generate_digest(settings, sessions, args.date)
                result = None if digest is None else {
                    "id": digest.id,
                    "digest_date": digest.digest_date,
                    "title": digest.title,
                    "overview_md": digest.overview_md,
                }
            print(json.dumps(result, ensure_ascii=False))
        finally:
            engine.dispose()
    except (ValueError, OSError, ZoneInfoNotFoundError, LLMRequestError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
