from fastapi import FastAPI

from trpg_service.api import artifacts, napcat, outbox, runs, tables
from trpg_service.ai.providers.factory import create_model_provider
from trpg_service.config import Settings
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.outbox import SqliteOutbox


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="TRPG Service", version="0.1.0")
    app.state.settings = settings
    app.state.engine = create_sqlite_engine(settings.trpg_db_url)
    create_tables(app.state.engine)
    app.state.floor_runtime = FloorRuntime(
        provider=create_model_provider(settings),
        outbox=SqliteOutbox(app.state.engine),
    )
    app.include_router(artifacts.router)
    app.include_router(tables.router)
    app.include_router(runs.router)
    app.include_router(outbox.router)
    app.include_router(napcat.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
