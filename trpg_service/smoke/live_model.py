import argparse
import asyncio
import json
from typing import Any

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.ai.providers.factory import create_model_provider
from trpg_service.config import Settings


SMOKE_PURPOSE = "diagnostics-live-smoke"
LIVE_PROVIDER_NAMES = {"openai-compatible", "openai", "deepseek", "packyapi"}


async def run_live_model_smoke(
    settings: Settings | None = None,
    provider: ModelProvider | None = None,
) -> dict[str, Any]:
    settings = settings or Settings()
    provider = provider or create_model_provider(settings)
    model = settings.openai_model
    base_url = settings.openai_base_url
    report = {
        "ok": False,
        "provider": settings.model_provider,
        "baseUrl": base_url,
        "model": model,
        "purpose": SMOKE_PURPOSE,
        "responseTextLength": 0,
        "errorType": None,
    }
    if settings.model_provider.strip().casefold() not in LIVE_PROVIDER_NAMES:
        report["errorType"] = "UnsupportedProvider"
        return report
    try:
        response = await provider.complete(
            ModelRequest(
                purpose=SMOKE_PURPOSE,
                messages=[
                    {
                        "role": "system",
                        "content": "You are a connectivity smoke test.",
                    },
                    {
                        "role": "user",
                        "content": "Reply with exactly: pong",
                    },
                ],
                temperature=0,
            )
        )
    except Exception as exc:
        report["errorType"] = type(exc).__name__
        return report
    report["ok"] = True
    report["responseTextLength"] = len(response.text)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Explicitly call the configured live model provider once."
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Required: confirms that a live model/API call should be made.",
    )
    parser.add_argument("--pretty", action="store_true", help="Print indented JSON.")
    args = parser.parse_args()
    if not args.yes:
        report = {
            "ok": False,
            "skipped": True,
            "reason": "pass --yes to make one live model/API call",
        }
        print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
        return 2
    report = asyncio.run(run_live_model_smoke())
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
