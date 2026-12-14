from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.orm import sessionmaker

from ai_news_bot.api.routes import admin, public
from ai_news_bot.config import Settings
from ai_news_bot.db.database import create_db_engine, init_db
from ai_news_bot.pipeline.runner import PipelineRunner
from ai_news_bot.processor.llm_client import LLMConfigurationError, LLMRequestError
from ai_news_bot.scheduler import create_scheduler


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(config.database_url)
        scheduler = None
        try:
            init_db(engine)
            sessions = sessionmaker(engine)
            runner = PipelineRunner(config, sessions)
            app.state.sessions = sessions
            app.state.runner = runner
            if config.enable_scheduler:
                scheduler = create_scheduler(config, sessions, runner)
                scheduler.start()
            app.state.scheduler = scheduler
            yield
        finally:
            try:
                if scheduler is not None and scheduler.running:
                    await run_in_threadpool(scheduler.shutdown)
            finally:
                engine.dispose()

    app = FastAPI(title=config.site_title, lifespan=lifespan)
    app.state.settings = config

    origins = [origin.strip() for origin in config.cors_allow_origins.split(",") if origin.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET", "POST"],
        allow_headers=["X-API-Key", "Content-Type", "If-None-Match"],
        expose_headers=["ETag"],
    )
    app.include_router(public.router, prefix="/api/v1")
    app.include_router(admin.router, prefix="/api/v1")

    @app.exception_handler(LLMConfigurationError)
    async def llm_unconfigured(_: Request, exc: LLMConfigurationError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(LLMRequestError)
    async def llm_failed(_: Request, exc: LLMRequestError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=502)

    return app
