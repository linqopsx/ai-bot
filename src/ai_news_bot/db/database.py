import sqlite3
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.pool import ConnectionPoolEntry
from sqlalchemy.orm import sessionmaker

from ai_news_bot.config import Settings
from ai_news_bot.db.models import Base


def create_db_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        raise ValueError("DATABASE_URL must use SQLite")
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def configure_connection(connection: sqlite3.Connection, _: ConnectionPoolEntry) -> None:
        connection.execute("PRAGMA journal_mode=WAL").close()
        connection.execute("PRAGMA foreign_keys=ON").close()

    return engine


engine = create_db_engine(Settings().database_url)
SessionLocal = sessionmaker(engine)


def init_db(bind: Engine = engine) -> None:
    path = bind.url.database
    if path and path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind)
