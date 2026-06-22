from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    trpg_skill_source: Path = Field(default=Path(r"D:\Workspace\TRPG Discussion"))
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
    build_openai_base_url: str = ""
    build_openai_api_key: str = ""
    build_openai_model: str = ""
    build_openai_timeout_sec: float | None = None
    prepare_openai_base_url: str = ""
    prepare_openai_api_key: str = ""
    prepare_openai_model: str = ""
    prepare_openai_timeout_sec: float | None = None

    web_search_provider: str = "bridge"
    web_search_endpoint_url: str = ""
    web_search_api_key: str = ""

    napcat_access_token: str = ""
