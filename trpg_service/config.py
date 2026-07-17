from dataclasses import dataclass
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"


@dataclass(frozen=True)
class OpenAIWebSearchConfig:
    base_url: str
    api_key: str
    model: str
    timeout_sec: float
    uses_dedicated_config: bool


@dataclass(frozen=True)
class MemoryEmbeddingConfig:
    provider: str
    base_url: str
    api_key: str
    model: str
    dimensions: int
    timeout_sec: float


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    trpg_artifact_root: Path = Field(
        default=Path(r"C:\Projects\TRPG-Service\data\artifacts")
    )
    trpg_db_url: str = "sqlite:///data/trpg-service.db"

    model_provider: str = "fake"
    fake_run_response: str = "〔公开〕The room answers.\n〔私·s1〕You feel watched."
    fake_build_response: str = ""

    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    openai_model: str = ""
    openai_timeout_sec: float = 180.0
    run_openai_base_url: str = ""
    run_openai_api_key: str = ""
    run_openai_model: str = ""
    run_openai_timeout_sec: float | None = None
    model_response_cache_enabled: bool = True
    model_context_window_tokens: int = 0
    build_model_context_window_tokens: int = 0
    build_model_request_token_cap: int = 0
    build_model_max_output_tokens: int = 4000

    memory_embedding_provider: str = "disabled"
    memory_embedding_base_url: str = ""
    memory_embedding_api_key: str = ""
    memory_embedding_model: str = ""
    memory_embedding_dimensions: int = 1536
    memory_embedding_timeout_sec: float = 30.0

    web_search_provider: str = "bridge"
    web_search_endpoint_url: str = ""
    web_search_api_key: str = ""
    web_search_openai_base_url: str = ""
    web_search_openai_api_key: str = ""
    web_search_openai_model: str = ""
    web_search_openai_timeout_sec: float | None = None

    napcat_access_token: str = ""
    admin_api_token: str = ""
    public_base_url: str = "http://localhost:8000"
    qq_pacing_quiet_window_sec: float = 0.0
    qq_pacing_model_enabled: bool = False
    qq_pacing_model_min_confidence: float = 0.65


def resolve_web_search_openai_config(settings: Settings) -> OpenAIWebSearchConfig:
    uses_dedicated = any(
        [
            settings.web_search_openai_base_url,
            settings.web_search_openai_api_key,
            settings.web_search_openai_model,
            settings.web_search_openai_timeout_sec is not None,
        ]
    )
    if uses_dedicated:
        return OpenAIWebSearchConfig(
            base_url=settings.web_search_openai_base_url or DEFAULT_OPENAI_BASE_URL,
            api_key=settings.web_search_openai_api_key,
            model=settings.web_search_openai_model,
            timeout_sec=settings.web_search_openai_timeout_sec
            if settings.web_search_openai_timeout_sec is not None
            else settings.openai_timeout_sec,
            uses_dedicated_config=True,
        )
    return OpenAIWebSearchConfig(
        base_url=settings.openai_base_url or DEFAULT_OPENAI_BASE_URL,
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        timeout_sec=settings.openai_timeout_sec,
        uses_dedicated_config=False,
    )


def resolve_memory_embedding_config(
    settings: Settings,
) -> MemoryEmbeddingConfig | None:
    provider = settings.memory_embedding_provider.strip().casefold()
    dimensions = settings.memory_embedding_dimensions
    timeout_sec = settings.memory_embedding_timeout_sec
    if (
        provider not in {"fake", "openai-compatible"}
        or isinstance(dimensions, bool)
        or not isinstance(dimensions, int)
        or dimensions <= 0
        or dimensions > 65_536
        or isinstance(timeout_sec, bool)
        or not isinstance(timeout_sec, (int, float))
        or timeout_sec <= 0
    ):
        return None
    if provider == "fake":
        return MemoryEmbeddingConfig(
            provider=provider,
            base_url="",
            api_key="",
            model=settings.memory_embedding_model.strip() or "fake-hash-projection-v1",
            dimensions=dimensions,
            timeout_sec=float(timeout_sec),
        )
    base_url = (
        settings.memory_embedding_base_url.strip()
        or settings.openai_base_url.strip()
        or DEFAULT_OPENAI_BASE_URL
    )
    api_key = (
        settings.memory_embedding_api_key.strip()
        or settings.openai_api_key.strip()
    )
    model = settings.memory_embedding_model.strip()
    if not api_key or not model:
        return None
    return MemoryEmbeddingConfig(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=model,
        dimensions=dimensions,
        timeout_sec=float(timeout_sec),
    )
