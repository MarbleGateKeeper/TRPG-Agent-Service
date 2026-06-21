from fastapi import FastAPI

from trpg_service.api import artifacts, napcat, runs


def create_app() -> FastAPI:
    app = FastAPI(title="TRPG Service", version="0.1.0")
    app.include_router(artifacts.router)
    app.include_router(runs.router)
    app.include_router(napcat.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
