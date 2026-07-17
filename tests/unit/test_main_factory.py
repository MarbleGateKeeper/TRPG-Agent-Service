import importlib

from trpg_service.config import Settings


def test_importing_main_has_no_module_level_app():
    module = importlib.import_module("trpg_service.main")
    assert not hasattr(module, "app"), (
        "trpg_service.main must not build an app at import time; "
        "use `uvicorn trpg_service.main:create_app --factory`"
    )


def test_create_app_wires_operator_build_model_profile(tmp_path):
    from trpg_service.main import create_app

    app = create_app(
        Settings(
            _env_file=None,
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_db_url=f"sqlite:///{tmp_path / 'main-profile.db'}",
            model_provider="fake",
            model_response_cache_enabled=False,
            build_model_context_window_tokens=353_400,
            build_model_request_token_cap=300_000,
            build_model_max_output_tokens=12_000,
        )
    )

    profile = app.state.stage_session_service.build_model_profile
    assert profile["providerId"] == "fake"
    assert profile["modelId"] == "fake"
    assert profile["source"] == "operator-configured"
    assert profile["contextWindowTokens"] == 353_400
    assert profile["requestTokenCap"] == 300_000
    assert profile["maxOutputTokens"] == 12_000
    from trpg_service.tables.card_validation import CardMechanicsValidator

    assert isinstance(app.state.card_service.validator, CardMechanicsValidator)
    assert app.state.play_table_audit_store.engine is app.state.engine
    assert app.state.run_memory_recall_service.engine is app.state.engine
    assert app.state.memory_embedding_pipeline is None
    assert (
        app.state.floor_runtime.memory_recaller.__self__
        is app.state.run_memory_recall_service
    )


def test_create_app_wires_configured_embeddings_to_existing_consumers(tmp_path):
    from trpg_service.main import create_app

    app = create_app(
        Settings(
            _env_file=None,
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_db_url=f"sqlite:///{tmp_path / 'main-embeddings.db'}",
            model_provider="fake",
            memory_embedding_provider="fake",
            memory_embedding_dimensions=4,
        )
    )

    pipeline = app.state.memory_embedding_pipeline
    author_handler = app.state.stage_session_service.tool_handlers[
        "recall_author_memory"
    ]

    assert pipeline is not None
    assert app.state.run_memory_recall_service.embedding_pipeline is pipeline
    assert author_handler.__self__.embedding_pipeline is pipeline


def test_provider_context_window_traverses_wrappers_and_uses_explicit_value():
    from trpg_service.main import _provider_context_window

    provider = type(
        "MetricsWrapper",
        (),
        {
            "inner": type(
                "CacheWrapper",
                (),
                {
                    "inner": type(
                        "ExplicitProvider",
                        (),
                        {"context_window_tokens": 1_000_000},
                    )()
                },
            )()
        },
    )()

    assert _provider_context_window(provider) == 1_000_000


def test_provider_context_window_does_not_guess_from_model_name():
    from trpg_service.main import _provider_context_window

    provider = type(
        "AliasProvider",
        (),
        {"model": "gpt-5.6-sol"},
    )()

    assert _provider_context_window(provider) is None
