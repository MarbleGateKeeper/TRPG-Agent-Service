from fastapi.testclient import TestClient

import trpg_service.main as main_module
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.config import Settings


class ClosableProvider:
    def __init__(self):
        self.closed = False

    async def complete(self, _request: ModelRequest) -> ModelResponse:
        return ModelResponse(text="ok")

    async def aclose(self) -> None:
        self.closed = True


class ClosableEmbeddingPipeline:
    def __init__(self):
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


def test_lifespan_closes_model_provider(tmp_path, monkeypatch):
    provider = ClosableProvider()
    embeddings = ClosableEmbeddingPipeline()
    monkeypatch.setattr(main_module, "create_model_provider", lambda _settings: provider)
    monkeypatch.setattr(
        main_module,
        "create_memory_embedding_pipeline",
        lambda *_args, **_kwargs: embeddings,
    )
    app = main_module.create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'lifespan.db'}",
            model_provider="fake",
            web_search_provider="bridge",
        )
    )

    with TestClient(app):
        pass

    assert provider.closed is True
    assert embeddings.closed is True
