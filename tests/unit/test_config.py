from pathlib import Path

from trpg_service.config import Settings


def test_settings_accept_explicit_paths(tmp_path):
    source = tmp_path / "source"
    artifacts = tmp_path / "artifacts"
    settings = Settings(
        trpg_skill_source=source,
        trpg_artifact_root=artifacts,
        trpg_db_url="sqlite:///example.db",
        openai_base_url="https://example.test/v1",
        openai_api_key="key",
        openai_model="model",
        openai_timeout_sec=42.5,
    )

    assert settings.trpg_skill_source == source
    assert settings.trpg_artifact_root == artifacts
    assert settings.openai_model == "model"
    assert settings.openai_timeout_sec == 42.5


def test_settings_accept_web_search_configuration():
    settings = Settings(
        web_search_provider="openai-responses",
        web_search_endpoint_url="https://search.example.test/query",
        web_search_api_key="secret",
    )

    assert settings.web_search_provider == "openai-responses"
    assert settings.web_search_endpoint_url == "https://search.example.test/query"
    assert settings.web_search_api_key == "secret"


def test_settings_normalize_windows_strings():
    settings = Settings(
        trpg_skill_source=r"D:\Workspace\TRPG Discussion",
        trpg_artifact_root=r"C:\Projects\TRPG-Service\data\artifacts",
    )

    assert isinstance(settings.trpg_skill_source, Path)
    assert isinstance(settings.trpg_artifact_root, Path)
