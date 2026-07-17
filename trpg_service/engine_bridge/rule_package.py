from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

MAX_REPORT_ERRORS = 10
MAX_REPORT_ERROR_LENGTH = 300
MAX_REPORT_SUMMARY_LENGTH = 500
_VENDORED_SERVICE_ROOT = Path(__file__).resolve().parents[1]


class RulePackageVerificationBridge:
    def __init__(
        self,
        skill_source_root: str | Path | None = None,
        timeout_sec: float = 30.0,
    ):
        self.skill_source_root = Path(
            skill_source_root if skill_source_root is not None else _VENDORED_SERVICE_ROOT
        )
        self.timeout_sec = timeout_sec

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
        try:
            completed = subprocess.run(
                helper_command,
                cwd=str(self.skill_source_root),
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                check=False,
                timeout=self.timeout_sec,
            )
        except subprocess.TimeoutExpired as exc:
            timeout_text = f"{self.timeout_sec:g}"
            return {
                "command": command,
                "returncode": -1,
                "stdout": _timeout_output(exc.stdout),
                "stderr": _timeout_output(exc.stderr),
                "timed_out": True,
                "timeout_error": (
                    f"source verifier timed out after {timeout_text} seconds"
                ),
            }
        return _completed_payload(
            command,
            completed.returncode,
            completed.stdout,
            completed.stderr,
        )

    def _parse_envelope(self, completed: dict) -> dict:
        if completed.get("timed_out") is True:
            return {
                "report": {
                    "ok": False,
                    "errors": [
                        completed.get("timeout_error") or "source verifier timed out"
                    ],
                    "examples": [],
                    "contentExamples": [],
                    "summary": "source verifier timed out",
                },
                "stdout": completed["stdout"],
                "stderr": completed["stderr"],
                "returncode": completed["returncode"],
            }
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
    else:
        errors = _compact_errors(errors)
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
    else:
        summary = _truncate_report_text(summary, MAX_REPORT_SUMMARY_LENGTH)
    if validation_errors:
        ok = False
        errors = _compact_errors([*validation_errors, *errors])
    return {
        "ok": ok,
        "errors": errors,
        "examples": examples,
        "contentExamples": content_examples,
        "summary": summary,
    }


def _completed_payload(
    command: list[str],
    returncode: int,
    stdout: str,
    stderr: str,
) -> dict:
    return {
        "command": command,
        "returncode": returncode,
        "stdout": stdout,
        "stderr": stderr,
    }


def _timeout_output(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _compact_errors(errors: list) -> list[str]:
    return [
        _truncate_report_text(_error_text(error), MAX_REPORT_ERROR_LENGTH)
        for error in errors[:MAX_REPORT_ERRORS]
    ]


def _error_text(error) -> str:
    if isinstance(error, str):
        return error
    return json.dumps(error, ensure_ascii=False, default=str, sort_keys=True)


def _truncate_report_text(value: str, max_length: int) -> str:
    if len(value) <= max_length:
        return value
    return f"{value[: max_length - 3]}..."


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
    import json
    import sys
    from pathlib import Path

    sys.dont_write_bytecode = True

    CAPTURE_LIMIT = 32768
    TRUNCATION_MARKER = "... [truncated]"

    class BoundedCapture:
        def __init__(self, limit):
            self.limit = limit
            self.parts = []
            self.size = 0
            self.truncated = False

        def write(self, value):
            if not isinstance(value, str):
                value = str(value)
            remaining = self.limit - self.size
            if remaining > 0:
                chunk = value[:remaining]
                self.parts.append(chunk)
                self.size += len(chunk)
            if len(value) > remaining:
                self.truncated = True
            return len(value)

        def flush(self):
            return None

        def getvalue(self):
            value = "".join(self.parts)
            if self.truncated:
                return f"{value}{TRUNCATION_MARKER}"
            return value

    verifier_script = Path(sys.argv[1])
    bundle_dir = Path(sys.argv[2])
    captured_stdout = BoundedCapture(CAPTURE_LIMIT)
    captured_stderr = BoundedCapture(CAPTURE_LIMIT)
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
