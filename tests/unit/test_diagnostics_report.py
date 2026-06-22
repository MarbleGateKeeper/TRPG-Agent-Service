from pathlib import Path

from trpg_service.config import Settings
from trpg_service.diagnostics import build_diagnostics_report


def test_diagnostics_report_marks_local_napcat_without_token_as_warning():
    settings = Settings(
        trpg_skill_source=Path(r"D:\Workspace\TRPG Discussion"),
        trpg_artifact_root=Path(r"C:\Projects\TRPG-Service\data\artifacts"),
        trpg_db_url="sqlite:///data/trpg-service.db",
        model_provider="openai-compatible",
        openai_api_key="sk-test",
        openai_model="gpt-test",
        web_search_provider="bridge",
        web_search_endpoint_url="",
        napcat_access_token="",
    )

    report = build_diagnostics_report(settings)

    assert report["ok"] is True
    assert report["checks"]["model"]["status"] == "ok"
    assert report["checks"]["model"]["responseCacheEnabled"] is True
    assert report["checks"]["napcat"]["status"] == "warning"
    assert report["checks"]["napcat"]["message"] == (
        "NAPCAT_ACCESS_TOKEN is unset; acceptable for short local 127.0.0.1 smoke "
        "tests, not for long-running or non-local use."
    )
    assert report["checks"]["webSearch"]["status"] == "warning"
    assert report["checks"]["webSearch"]["message"] == (
        "WEB_SEARCH_PROVIDER=bridge but WEB_SEARCH_ENDPOINT_URL is unset; "
        "model-directed search_web calls will return a disabled result."
    )
    assert report["checks"]["webSearch"]["nextAction"] == (
        "Set WEB_SEARCH_PROVIDER=openai-responses to use OpenAI Responses hosted "
        "web search with OPENAI_API_KEY/OPENAI_MODEL, set WEB_SEARCH_OPENAI_API_KEY "
        "and WEB_SEARCH_OPENAI_MODEL for an independent search backend, or set "
        "WEB_SEARCH_ENDPOINT_URL for a custom bridge."
    )
    assert "sk-test" not in str(report)


def test_diagnostics_report_accepts_openai_responses_search_with_openai_credentials():
    settings = Settings(
        model_provider="openai-compatible",
        openai_api_key="sk-test",
        openai_model="gpt-test",
        web_search_provider="openai-responses",
    )

    report = build_diagnostics_report(settings)

    assert report["ok"] is True
    assert report["checks"]["webSearch"] == {
        "status": "ok",
        "provider": "openai-responses",
        "enabled": True,
        "usesDedicatedOpenAIConfig": False,
        "message": (
            "OpenAI Responses hosted web search can use the configured "
            "OPENAI_API_KEY and OPENAI_MODEL."
        ),
    }


def test_diagnostics_report_prefers_dedicated_openai_search_credentials():
    settings = Settings(
        model_provider="openai-compatible",
        openai_api_key="sk-main",
        openai_model="roleplay-model",
        web_search_provider="openai-responses",
        web_search_openai_api_key="sk-search",
        web_search_openai_model="gpt-search",
    )

    report = build_diagnostics_report(settings)

    assert report["ok"] is True
    assert report["checks"]["webSearch"] == {
        "status": "ok",
        "provider": "openai-responses",
        "enabled": True,
        "usesDedicatedOpenAIConfig": True,
        "message": (
            "OpenAI Responses hosted web search can use the configured "
            "WEB_SEARCH_OPENAI_API_KEY and WEB_SEARCH_OPENAI_MODEL."
        ),
    }
    assert "sk-main" not in str(report)
    assert "sk-search" not in str(report)


def test_diagnostics_report_fails_openai_provider_without_model_or_key():
    settings = Settings(
        model_provider="openai-compatible",
        openai_api_key="",
        openai_model="",
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["ok"] is False
    assert report["checks"]["model"]["status"] == "error"
    assert report["checks"]["model"]["missing"] == ["OPENAI_API_KEY", "OPENAI_MODEL"]


def test_diagnostics_report_exposes_disabled_model_response_cache():
    settings = Settings(
        model_provider="fake",
        model_response_cache_enabled=False,
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["checks"]["model"]["responseCacheEnabled"] is False
