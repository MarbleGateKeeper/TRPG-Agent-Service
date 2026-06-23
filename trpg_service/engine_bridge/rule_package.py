from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import textwrap


class RulePackageVerificationBridge:
    def __init__(self, skill_source_root: str | Path):
        self.skill_source_root = Path(skill_source_root)

    def verify(self, bundle_dir: str | Path) -> dict:
        bundle_dir = Path(bundle_dir)
        verifier_script = self.skill_source_root / "engine" / "verify_bundle.py"
        completed = self._run_structured_verifier(verifier_script, bundle_dir)
        envelope = self._parse_envelope(completed)
        normalized = _normalize_report(envelope["report"])
        normalized["command"] = list(completed["command"])
        normalized["stdout"] = envelope["stdout"]
        normalized["stderr"] = envelope["stderr"]
        normalized["returncode"] = envelope["returncode"]
        return normalized

    def _run_structured_verifier(self, verifier_script: Path, bundle_dir: Path) -> dict:
        command = [sys.executable, str(verifier_script), str(bundle_dir)]
        helper_command = [
            sys.executable,
            "-c",
            _VERIFY_HELPER,
            str(verifier_script),
            str(bundle_dir),
        ]
        completed = subprocess.run(
            helper_command,
            cwd=str(self.skill_source_root),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
        return {
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
        }

    def _parse_envelope(self, completed: dict) -> dict:
        try:
            envelope = json.loads(completed["stdout"])
        except json.JSONDecodeError:
            return {
                "report": {
                    "ok": False,
                    "errors": ["source verifier subprocess returned invalid JSON"],
                    "examples": [],
                    "contentExamples": [],
                    "summary": "source verifier subprocess failed",
                },
                "stdout": completed["stdout"],
                "stderr": completed["stderr"],
                "returncode": completed["returncode"],
            }
        if not isinstance(envelope, dict):
            return {
                "report": {
                    "ok": False,
                    "errors": ["source verifier subprocess returned invalid envelope"],
                    "examples": [],
                    "contentExamples": [],
                    "summary": "source verifier subprocess failed",
                },
                "stdout": completed["stdout"],
                "stderr": completed["stderr"],
                "returncode": completed["returncode"],
            }
        return {
            "report": (
                envelope["report"]
                if isinstance(envelope.get("report"), dict)
                else _non_dict_report()
            ),
            "stdout": (
                envelope.get("stdout")
                if isinstance(envelope.get("stdout"), str)
                else ""
            ),
            "stderr": (
                envelope.get("stderr")
                if isinstance(envelope.get("stderr"), str)
                else ""
            ),
            "returncode": (
                envelope.get("returncode")
                if isinstance(envelope.get("returncode"), int)
                else completed["returncode"]
            ),
        }


def _normalize_report(value: dict) -> dict:
    report = json.loads(json.dumps(value, ensure_ascii=False, default=str))
    validation_errors = []
    ok = report.get("ok")
    if not isinstance(ok, bool):
        validation_errors.append("invalid_rule_package_verification_report.ok")
        ok = False
    errors = report.get("errors")
    if not isinstance(errors, list):
        validation_errors.append("invalid_rule_package_verification_report.errors")
        errors = []
    examples = report.get("examples")
    if not isinstance(examples, list):
        validation_errors.append("invalid_rule_package_verification_report.examples")
        examples = []
    content_examples = report.get("contentExamples")
    if not isinstance(content_examples, list):
        validation_errors.append(
            "invalid_rule_package_verification_report.contentExamples"
        )
        content_examples = []
    summary = report.get("summary")
    if not isinstance(summary, str):
        validation_errors.append("invalid_rule_package_verification_report.summary")
        summary = ""
    if validation_errors:
        ok = False
        errors = [
            *validation_errors,
            *[item for item in errors if isinstance(item, str)],
        ]
    return {
        "ok": ok,
        "errors": errors,
        "examples": examples,
        "contentExamples": content_examples,
        "summary": summary,
    }


def _non_dict_report() -> dict:
    return {
        "ok": False,
        "errors": ["source verifier returned a non-object report"],
        "examples": [],
        "contentExamples": [],
        "summary": "source verifier invalid report",
    }


_VERIFY_HELPER = textwrap.dedent(
    """
    import contextlib
    import importlib.util
    import io
    import json
    import sys
    from pathlib import Path

    verifier_script = Path(sys.argv[1])
    bundle_dir = Path(sys.argv[2])
    captured_stdout = io.StringIO()
    captured_stderr = io.StringIO()
    returncode = 0
    with contextlib.redirect_stdout(captured_stdout), contextlib.redirect_stderr(captured_stderr):
        try:
            spec = importlib.util.spec_from_file_location(
                "_trpg_rule_package_verify_subprocess",
                verifier_script,
            )
            if spec is None or spec.loader is None:
                report = {
                    "ok": False,
                    "errors": [f"could_not_load_rule_package_verifier: {verifier_script}"],
                    "examples": [],
                    "contentExamples": [],
                    "summary": "source verifier unavailable",
                }
                returncode = 1
            else:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                verify_bundle = getattr(module, "verify_bundle", None)
                if not callable(verify_bundle):
                    report = {
                        "ok": False,
                        "errors": ["source verifier missing verify_bundle()"],
                        "examples": [],
                        "contentExamples": [],
                        "summary": "source verifier unavailable",
                    }
                    returncode = 1
                else:
                    report = verify_bundle(bundle_dir)
                    if not isinstance(report, dict):
                        report = {
                            "ok": False,
                            "errors": ["source verifier returned a non-object report"],
                            "examples": [],
                            "contentExamples": [],
                            "summary": "source verifier invalid report",
                        }
                        returncode = 1
        except Exception as exc:
            report = {
                "ok": False,
                "errors": [f"source verifier failed: {exc!r}"],
                "examples": [],
                "contentExamples": [],
                "summary": "source verifier exception",
            }
            returncode = 1
    print(json.dumps(
        {
            "report": report,
            "stdout": captured_stdout.getvalue(),
            "stderr": captured_stderr.getvalue(),
            "returncode": returncode,
        },
        ensure_ascii=False,
        default=str,
    ))
    sys.exit(returncode)
    """
)
