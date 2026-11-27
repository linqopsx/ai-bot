from collections.abc import Iterator
from hmac import compare_digest
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Security
from fastapi.security import APIKeyHeader
from sqlalchemy.orm import Session, sessionmaker

from ai_news_bot.config import Settings
from ai_news_bot.pipeline.runner import PipelineRunner


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_sessions(request: Request) -> sessionmaker[Session]:
    return request.app.state.sessions


def get_runner(request: Request) -> PipelineRunner:
    return request.app.state.runner


SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionsDep = Annotated[sessionmaker[Session], Depends(get_sessions)]
RunnerDep = Annotated[PipelineRunner, Depends(get_runner)]


def get_db(sessions: SessionsDep) -> Iterator[Session]:
    with sessions() as session:
        yield session


DbDep = Annotated[Session, Depends(get_db)]


def require_admin_key(
    settings: SettingsDep,
    provided: Annotated[str | None, Security(APIKeyHeader(name="X-API-Key", auto_error=False))],
) -> None:
    configured = settings.admin_api_key
    expected = configured.get_secret_value() if configured is not None else ""
    if (
        not expected
        or expected == "change-me-to-a-strong-secret"
        or not provided
        or not compare_digest(provided.encode(), expected.encode())
    ):
        raise HTTPException(status_code=401, detail="Unauthorized")
