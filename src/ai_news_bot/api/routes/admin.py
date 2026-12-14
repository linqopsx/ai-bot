from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from ai_news_bot.api.deps import DbDep, RunnerDep, SessionsDep, SettingsDep, require_admin_key
from ai_news_bot.api.schemas import (
    DateInput,
    Digest,
    GenerateDigestInput,
    RunPipelineInput,
    RunPipelineOutput,
    SourceHealth,
)
from ai_news_bot.config import load_sources
from ai_news_bot.db.models import SourceState
from ai_news_bot.processor.digest import generate_digest

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin_key)])


@router.post("/run-pipeline")
def run_pipeline(
    runner: RunnerDep,
    body: RunPipelineInput | None = None,
    source_ids: Annotated[list[str] | None, Query()] = None,
) -> RunPipelineOutput:
    if body is not None and body.source_ids is not None:
        source_ids = body.source_ids
    result = runner.run_all(source_ids)
    return RunPipelineOutput(
        fetched_new=result.fetch.fetched_new,
        processed=result.process.processed,
        failed=result.fetch.failed + result.process.failed + result.radar.failed,
    )


@router.post("/generate-digest")
def run_digest(
    settings: SettingsDep,
    sessions: SessionsDep,
    body: GenerateDigestInput | None = None,
    query_date: Annotated[DateInput | None, Query(alias="date")] = None,
) -> Digest | None:
    requested_date = body.date if body is not None and body.date is not None else query_date
    try:
        target_date = date.fromisoformat(requested_date) if requested_date is not None else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="date must be a valid calendar date in YYYY-MM-DD form") from exc
    digest = generate_digest(settings, sessions, target_date)
    return Digest.model_validate(digest) if digest is not None else None


@router.get("/sources-health")
def sources_health(db: DbDep, settings: SettingsDep) -> list[SourceHealth]:
    states = {state.source_id: state for state in db.scalars(select(SourceState))}
    health = []
    for source in load_sources(settings.sources_config_path):
        state = states.get(source.id)
        fields = source.model_dump()
        if state is not None:
            fields.update(
                last_fetched_at=state.last_fetched_at,
                last_success_at=state.last_success_at,
                consecutive_failures=state.consecutive_failures,
                last_error=state.last_error,
            )
        health.append(SourceHealth.model_validate(fields))
    return health
