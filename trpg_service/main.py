from fastapi import FastAPI

from trpg_service.api import artifacts, jobs, napcat, napcat_bindings, outbox, runs, tables
from trpg_service.ai.providers.factory import create_model_provider
from trpg_service.config import Settings
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.group_job_manager import DatabaseGroupJobManager
from trpg_service.storage.group_run_starter import DatabaseGroupRunStarter
from trpg_service.storage.outbox import SqliteOutbox
from trpg_service.storage.runtime_context import NapCatBindingRuntimeContextResolver
from trpg_service.storage.seat_bindings import SeatBindingStore


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="TRPG Service", version="0.1.0")
    app.state.settings = settings
    app.state.engine = create_sqlite_engine(settings.trpg_db_url)
    create_tables(app.state.engine)
    app.state.floor_runtime = FloorRuntime(
        provider=create_model_provider(settings),
        outbox=SqliteOutbox(app.state.engine),
        context_resolver=NapCatBindingRuntimeContextResolver(app.state.engine),
        artifact_path_resolver=DatabaseArtifactPathResolver(app.state.engine),
        group_run_starter=DatabaseGroupRunStarter(app.state.engine),
        group_job_manager=DatabaseGroupJobManager(app.state.engine, settings.trpg_artifact_root),
        seat_binding_store=SeatBindingStore(app.state.engine),
    )
    app.include_router(artifacts.router)
    app.include_router(jobs.router)
    app.include_router(tables.router)
    app.include_router(runs.router)
    app.include_router(outbox.router)
    app.include_router(napcat_bindings.router)
    app.include_router(napcat.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
