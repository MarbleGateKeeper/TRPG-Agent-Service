from fastapi import FastAPI

from trpg_service.api import artifacts, napcat, runs
from trpg_service.ai.providers.factory import create_model_provider
from trpg_service.config import Settings
from trpg_service.floor.runtime import FloorRuntime


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="TRPG Service", version="0.1.0")
    app.state.settings = settings
    app.state.floor_runtime = FloorRuntime(provider=create_model_provider(settings))
    app.include_router(artifacts.router)
    app.include_router(runs.router)
    app.include_router(napcat.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
