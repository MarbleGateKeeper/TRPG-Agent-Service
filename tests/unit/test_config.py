from pathlib import Path

from trpg_service.config import (
    Settings,
    resolve_memory_embedding_config,
    resolve_web_search_openai_config,
)


def test_settings_accept_explicit_paths(tmp_path):
    artifacts = tmp_path / "artifacts"
    settings = Settings(
        trpg_artifact_root=artifacts,
        trpg_db_url="sqlite:///example.db",
        openai_base_url="https://example.test/v1",
        openai_api_key="key",
        openai_model="model",
        openai_timeout_sec=42.5,
    )

    assert settings.trpg_artifact_root == artifacts
    assert settings.openai_model == "model"
    assert settings.openai_timeout_sec == 42.5


def test_settings_do_not_expose_build_or_prepare_model_overrides():
    settings = Settings(_env_file=None)

    assert not hasattr(settings, "build_openai_base_url")
    assert not hasattr(settings, "build_openai_api_key")
    assert not hasattr(settings, "build_openai_model")
    assert not hasattr(settings, "build_openai_timeout_sec")
    assert not hasattr(settings, "prepare_openai_base_url")
    assert not hasattr(settings, "prepare_openai_api_key")
    assert not hasattr(settings, "prepare_openai_model")
    assert not hasattr(settings, "prepare_openai_timeout_sec")


def test_settings_default_pacing_is_conservative_and_model_arbiter_disabled():
    settings = Settings(_env_file=None)

    assert settings.qq_pacing_quiet_window_sec == 0.0
    assert settings.qq_pacing_model_enabled is False
    assert settings.qq_pacing_model_min_confidence == 0.65


def test_settings_default_build_model_capacity_is_conservative():
    settings = Settings(_env_file=None)

    assert settings.build_model_context_window_tokens == 0
    assert settings.build_model_request_token_cap == 0
    assert settings.build_model_max_output_tokens == 4000


def test_settings_accept_explicit_build_model_capacity():
    settings = Settings(
        _env_file=None,
        build_model_context_window_tokens=353_400,
        build_model_request_token_cap=300_000,
        build_model_max_output_tokens=12_000,
    )

    assert settings.build_model_context_window_tokens == 353_400
    assert settings.build_model_request_token_cap == 300_000
    assert settings.build_model_max_output_tokens == 12_000


def test_settings_accept_web_search_configuration():
    settings = Settings(
        web_search_provider="openai-responses",
        web_search_endpoint_url="https://search.example.test/query",
        web_search_api_key="secret",
    )

    assert settings.web_search_provider == "openai-responses"
    assert settings.web_search_endpoint_url == "https://search.example.test/query"
    assert settings.web_search_api_key == "secret"


def test_settings_resolve_dedicated_openai_search_configuration():
    settings = Settings(
        openai_base_url="https://packy.example.test/v1",
        openai_api_key="main-key",
        openai_model="roleplay-model",
        web_search_openai_base_url="https://api.openai.test/v1",
        web_search_openai_api_key="search-key",
        web_search_openai_model="gpt-search",
    )

    search_config = resolve_web_search_openai_config(settings)

    assert search_config.base_url == "https://api.openai.test/v1"
    assert search_config.api_key == "search-key"
    assert search_config.model == "gpt-search"
    assert search_config.uses_dedicated_config is True


def test_settings_fall_back_to_default_openai_config_for_search():
    settings = Settings(
        openai_base_url="https://packy.example.test/v1",
        openai_api_key="main-key",
        openai_model="roleplay-model",
    )

    search_config = resolve_web_search_openai_config(settings)

    assert search_config.base_url == "https://packy.example.test/v1"
    assert search_config.api_key == "main-key"
    assert search_config.model == "roleplay-model"
    assert search_config.uses_dedicated_config is False


def test_settings_normalize_windows_strings():
    settings = Settings(
        trpg_artifact_root=r"C:\Projects\TRPG-Service\data\artifacts",
    )

    assert isinstance(settings.trpg_artifact_root, Path)


def test_memory_embeddings_are_disabled_by_default():
    settings = Settings(_env_file=None)

    assert settings.memory_embedding_provider == "disabled"
    assert resolve_memory_embedding_config(settings) is None


def test_memory_embeddings_use_dedicated_model_with_gateway_fallback():
    settings = Settings(
        _env_file=None,
        openai_base_url="https://gateway.example.test/v1",
        openai_api_key="gateway-key",
        memory_embedding_provider="openai-compatible",
        memory_embedding_model="embed-model",
        memory_embedding_dimensions=12,
        memory_embedding_timeout_sec=9.5,
    )

    config = resolve_memory_embedding_config(settings)

    assert config is not None
    assert config.provider == "openai-compatible"
    assert config.base_url == "https://gateway.example.test/v1"
    assert config.api_key == "gateway-key"
    assert config.model == "embed-model"
    assert config.dimensions == 12
    assert config.timeout_sec == 9.5


def test_incomplete_or_invalid_memory_embedding_config_degrades_to_disabled():
    assert (
        resolve_memory_embedding_config(
            Settings(
                _env_file=None,
                memory_embedding_provider="openai-compatible",
                memory_embedding_model="",
                memory_embedding_dimensions=12,
            )
        )
        is None
    )
    assert (
        resolve_memory_embedding_config(
            Settings(
                _env_file=None,
                memory_embedding_provider="fake",
                memory_embedding_dimensions=65_537,
            )
        )
        is None
    )
    assert (
        resolve_memory_embedding_config(
            Settings(
                _env_file=None,
                memory_embedding_provider="fake",
                memory_embedding_dimensions=0,
            )
        )
        is None
    )
