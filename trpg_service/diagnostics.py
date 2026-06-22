import argparse
import json
from typing import Any

from trpg_service.config import Settings, resolve_web_search_openai_config


OPENAI_COMPATIBLE_PROVIDERS = {
    "openai-compatible",
    "openai",
    "deepseek",
    "packyapi",
}


def build_diagnostics_report(settings: Settings) -> dict[str, Any]:
    checks = {
        "model": _model_check(settings),
        "webSearch": _web_search_check(settings),
        "napcat": _napcat_check(settings),
        "storage": _storage_check(settings),
        "skillSource": _skill_source_check(settings),
    }
    return {
        "ok": all(check["status"] != "error" for check in checks.values()),
        "checks": checks,
    }


def _model_check(settings: Settings) -> dict[str, Any]:
    provider = settings.model_provider.strip().casefold()
    if provider == "fake":
        return {
            "status": "warning",
            "provider": settings.model_provider,
            "responseCacheEnabled": settings.model_response_cache_enabled,
            "message": "MODEL_PROVIDER=fake is suitable for local plumbing tests only.",
        }
    if provider not in OPENAI_COMPATIBLE_PROVIDERS:
        return {
            "status": "error",
            "provider": settings.model_provider,
            "responseCacheEnabled": settings.model_response_cache_enabled,
            "message": "Unsupported MODEL_PROVIDER for the current service build.",
        }
    missing = []
    if not settings.openai_api_key:
        missing.append("OPENAI_API_KEY")
    if not settings.openai_model:
        missing.append("OPENAI_MODEL")
    if missing:
        return {
            "status": "error",
            "provider": settings.model_provider,
            "responseCacheEnabled": settings.model_response_cache_enabled,
            "missing": missing,
            "message": "OpenAI-compatible provider requires configured model credentials.",
        }
    return {
        "status": "ok",
        "provider": settings.model_provider,
        "responseCacheEnabled": settings.model_response_cache_enabled,
        "baseUrl": settings.openai_base_url,
        "model": settings.openai_model,
        "phaseOverrides": _phase_override_summary(settings),
        "message": "OpenAI-compatible model configuration is present.",
    }


def _phase_override_summary(settings: Settings) -> dict[str, dict[str, Any]]:
    return {
        phase: {
            "enabled": any(
                [
                    getattr(settings, f"{phase}_openai_base_url"),
                    getattr(settings, f"{phase}_openai_api_key"),
                    getattr(settings, f"{phase}_openai_model"),
                    getattr(settings, f"{phase}_openai_timeout_sec") is not None,
                ]
            ),
            "model": getattr(settings, f"{phase}_openai_model") or settings.openai_model,
            "baseUrl": getattr(settings, f"{phase}_openai_base_url")
            or settings.openai_base_url,
            "apiKeyConfigured": bool(
                getattr(settings, f"{phase}_openai_api_key")
                or settings.openai_api_key
            ),
        }
        for phase in ("run", "build", "prepare")
    }


def _web_search_check(settings: Settings) -> dict[str, Any]:
    provider = settings.web_search_provider.strip().casefold()
    if provider == "openai-responses":
        search_config = resolve_web_search_openai_config(settings)
        missing = []
        key_name = (
            "WEB_SEARCH_OPENAI_API_KEY"
            if search_config.uses_dedicated_config
            else "OPENAI_API_KEY"
        )
        model_name = (
            "WEB_SEARCH_OPENAI_MODEL"
            if search_config.uses_dedicated_config
            else "OPENAI_MODEL"
        )
        if not search_config.api_key:
            missing.append(key_name)
        if not search_config.model:
            missing.append(model_name)
        if missing:
            return {
                "status": "error",
                "provider": settings.web_search_provider,
                "enabled": False,
                "missing": missing,
                "usesDedicatedOpenAIConfig": search_config.uses_dedicated_config,
                "message": (
                    "WEB_SEARCH_PROVIDER=openai-responses requires configured "
                    "OpenAI Responses web-search credentials."
                ),
            }
        credential_message = (
            "WEB_SEARCH_OPENAI_API_KEY and WEB_SEARCH_OPENAI_MODEL"
            if search_config.uses_dedicated_config
            else "OPENAI_API_KEY and OPENAI_MODEL"
        )
        return {
            "status": "ok",
            "provider": settings.web_search_provider,
            "enabled": True,
            "usesDedicatedOpenAIConfig": search_config.uses_dedicated_config,
            "message": (
                "OpenAI Responses hosted web search can use the configured "
                f"{credential_message}."
            ),
        }
    if provider == "bridge":
        if settings.web_search_endpoint_url:
            return {
                "status": "ok",
                "provider": settings.web_search_provider,
                "enabled": True,
                "endpointConfigured": True,
                "apiKeyConfigured": bool(settings.web_search_api_key),
                "message": "Bridge web search endpoint is configured.",
            }
        return {
            "status": "warning",
            "provider": settings.web_search_provider,
            "enabled": False,
            "message": (
                "WEB_SEARCH_PROVIDER=bridge but WEB_SEARCH_ENDPOINT_URL is unset; "
                "model-directed search_web calls will return a disabled result."
            ),
            "nextAction": (
                "Set WEB_SEARCH_PROVIDER=openai-responses to use OpenAI Responses hosted "
                "web search with OPENAI_API_KEY/OPENAI_MODEL, set WEB_SEARCH_OPENAI_API_KEY "
                "and WEB_SEARCH_OPENAI_MODEL for an independent search backend, or set "
                "WEB_SEARCH_ENDPOINT_URL for a custom bridge."
            ),
        }
    return {
        "status": "error",
        "provider": settings.web_search_provider,
        "enabled": False,
        "message": "Unsupported WEB_SEARCH_PROVIDER.",
    }


def _napcat_check(settings: Settings) -> dict[str, Any]:
    if settings.napcat_access_token:
        return {
            "status": "ok",
            "accessTokenConfigured": True,
            "message": "NAPCAT_ACCESS_TOKEN is configured.",
        }
    return {
        "status": "warning",
        "accessTokenConfigured": False,
        "message": (
            "NAPCAT_ACCESS_TOKEN is unset; acceptable for short local 127.0.0.1 smoke "
            "tests, not for long-running or non-local use."
        ),
    }


def _storage_check(settings: Settings) -> dict[str, Any]:
    return {
        "status": "ok",
        "dbUrl": settings.trpg_db_url,
        "artifactRoot": str(settings.trpg_artifact_root),
        "artifactRootExists": settings.trpg_artifact_root.exists(),
        "message": "Storage paths are configured.",
    }


def _skill_source_check(settings: Settings) -> dict[str, Any]:
    exists = settings.trpg_skill_source.exists()
    return {
        "status": "ok" if exists else "error",
        "path": str(settings.trpg_skill_source),
        "exists": exists,
        "message": (
            "Original Skill source path is readable."
            if exists
            else "Original Skill source path does not exist."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run offline Obsidian Gate diagnostics.")
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Print indented JSON instead of compact JSON.",
    )
    args = parser.parse_args()
    report = build_diagnostics_report(Settings())
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
