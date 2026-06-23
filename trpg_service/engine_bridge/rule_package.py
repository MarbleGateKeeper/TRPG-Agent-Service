from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from uuid import uuid4

from trpg_service.engine_bridge.subprocesses import run_python_script


class RulePackageVerificationBridge:
    def __init__(self, skill_source_root: str | Path):
        self.skill_source_root = Path(skill_source_root)

    def verify(self, bundle_dir: str | Path) -> dict:
        bundle_dir = Path(bundle_dir)
        verifier_script = self.skill_source_root / "engine" / "verify_bundle.py"
        completed = run_python_script(verifier_script, [str(bundle_dir)])
        report = self._verify_in_process(verifier_script, bundle_dir)
        normalized = _json_dict(report)
        normalized.setdefault("ok", False)
        normalized.setdefault("errors", [])
        normalized.setdefault("examples", [])
        normalized.setdefault("contentExamples", [])
        normalized.setdefault("summary", "")
        normalized["command"] = list(completed.command)
        normalized["stdout"] = completed.stdout
        normalized["stderr"] = completed.stderr
        normalized["returncode"] = completed.returncode
        return normalized

    def _verify_in_process(self, verifier_script: Path, bundle_dir: Path) -> dict:
        module_name = f"_trpg_rule_package_verify_{uuid4().hex}"
        spec = importlib.util.spec_from_file_location(module_name, verifier_script)
        if spec is None or spec.loader is None:
            return {
                "ok": False,
                "errors": [f"could_not_load_rule_package_verifier: {verifier_script}"],
                "examples": [],
                "contentExamples": [],
                "summary": "source verifier unavailable",
            }
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
            verify_bundle = getattr(module, "verify_bundle", None)
            if not callable(verify_bundle):
                return {
                    "ok": False,
                    "errors": ["source verifier missing verify_bundle()"],
                    "examples": [],
                    "contentExamples": [],
                    "summary": "source verifier unavailable",
                }
            report = verify_bundle(bundle_dir)
        except Exception as exc:
            return {
                "ok": False,
                "errors": [f"source verifier failed: {exc!r}"],
                "examples": [],
                "contentExamples": [],
                "summary": "source verifier exception",
            }
        return report if isinstance(report, dict) else {
            "ok": False,
            "errors": ["source verifier returned a non-object report"],
            "examples": [],
            "contentExamples": [],
            "summary": "source verifier invalid report",
        }


def _json_dict(value: dict) -> dict:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))
