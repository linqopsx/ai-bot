import argparse
import json
import os
import stat
from dataclasses import asdict
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from zoneinfo import ZoneInfoNotFoundError

from sqlalchemy.orm import sessionmaker

from ai_news_bot.config import Settings
from ai_news_bot.db.database import create_db_engine, init_db
from ai_news_bot.logging_config import configure_logging
from ai_news_bot.pipeline.runner import PipelineRunner
from ai_news_bot.processor.digest import generate_digest
from ai_news_bot.processor.llm_client import LLMRequestError
from ai_news_bot.processor.reset_radar import build_reset_radar_snapshot, monitored_radar_sources


def write_reset_radar(path: Path, snapshot: dict[str, Any]) -> bool:
    if path.exists():
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            previous = None
        if isinstance(previous, dict) and previous.get("content_hash") == snapshot["content_hash"]:
            return False

    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            json.dump(snapshot, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.chmod(temporary, mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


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
    commands.add_parser("run", help="Fetch, summarize and extract Codex reset signals")
    radar_command = commands.add_parser("reset-radar", help="Build the Codex reset radar snapshot")
    radar_command.add_argument("--extract", action="store_true", help="Classify unevaluated posts first")
    radar_command.add_argument("--reextract", action="store_true", help="Re-classify existing non-none signals with the latest prompt/model")
    radar_command.add_argument("--out", type=Path, help="Atomically export the snapshot if changed")
    digest_command = commands.add_parser("digest", help="Generate the daily digest")
    digest_command.add_argument("--date", type=parse_date, metavar="YYYY-MM-DD")
    commands.add_parser("serve", help="Start the FastAPI server")
    args = parser.parse_args(argv)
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
            elif args.command == "reset-radar":
                extraction = None
                if args.extract and args.reextract:
                    fresh = runner.run_reset_radar(reextract=False)
                    refreshed = runner.run_reset_radar(reextract=True)
                    extraction = type(fresh)(
                        processed=fresh.processed + refreshed.processed,
                        skipped=fresh.skipped + refreshed.skipped,
                        failed=fresh.failed + refreshed.failed,
                    )
                elif args.extract or args.reextract:
                    extraction = runner.run_reset_radar(reextract=args.reextract)
                with sessions() as db:
                    snapshot = build_reset_radar_snapshot(
                        db,
                        sources_monitored=monitored_radar_sources(
                            settings.sources_config_path, strict=False, enabled_only=True,
                        ),
                    )
                result = {key: snapshot[key] for key in ("status", "likelihood_score", "content_hash")}
                if extraction is not None:
                    result["extraction"] = asdict(extraction)
                if args.out is not None:
                    result["written"] = write_reset_radar(args.out, snapshot)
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
