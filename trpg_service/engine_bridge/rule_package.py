from __future__ import annotations

import json
import queue
import sys
import threading
from pathlib import Path

from trpg_service.engine.verify_bundle import verify_bundle

MAX_REPORT_ERRORS = 10
MAX_REPORT_ERROR_LENGTH = 300
MAX_REPORT_SUMMARY_LENGTH = 500
CAPTURE_LIMIT = 32768
TRUNCATION_MARKER = "... [truncated]"
_VENDORED_VERIFY_SCRIPT = Path(__file__).resolve().parents[1] / "engine" / "verify_bundle.py"
_VERIFIER_LOCK = threading.Lock()
_STREAM_ROUTER_LOCK = threading.Lock()
_STDOUT_CAPTURES: dict[int, _BoundedCapture] = {}
_STDERR_CAPTURES: dict[int, _BoundedCapture] = {}


class RulePackageVerificationBridge:
    def __init__(self, timeout_sec: float = 30.0):
        self.timeout_sec = timeout_sec

    def verify(self, bundle_dir: str | Path) -> dict:
        bundle_dir = Path(bundle_dir)
        command = [sys.executable, str(_VENDORED_VERIFY_SCRIPT), str(bundle_dir)]
        completed = self._run_structured_verifier(bundle_dir, command)
        normalized = _normalize_report(completed["report"])
        normalized["command"] = list(completed["command"])
        normalized["stdout"] = completed["stdout"]
        normalized["stderr"] = completed["stderr"]
        normalized["returncode"] = completed["returncode"]
        return normalized

    def _run_structured_verifier(
        self,
        bundle_dir: Path,
        command: list[str],
    ) -> dict:
        captured_stdout = _BoundedCapture(CAPTURE_LIMIT)
        captured_stderr = _BoundedCapture(CAPTURE_LIMIT)
        results: queue.Queue[dict] = queue.Queue(maxsize=1)
        verifier = verify_bundle
        worker = threading.Thread(
            target=_run_verifier,
            args=(
                results,
                verifier,
                bundle_dir,
                command,
                captured_stdout,
                captured_stderr,
            ),
            daemon=True,
            name="trpg-rule-package-verifier",
        )
        worker.start()
        try:
            return results.get(timeout=max(0.0, self.timeout_sec))
        except queue.Empty:
            timeout_text = f"{self.timeout_sec:g}"
            return {
                "command": command,
                "returncode": -1,
                "stdout": captured_stdout.getvalue(),
                "stderr": captured_stderr.getvalue(),
                "report": {
                    "ok": False,
                    "errors": [
                        f"source verifier timed out after {timeout_text} seconds"
                    ],
                    "examples": [],
                    "contentExamples": [],
                    "summary": "source verifier timed out",
                },
            }


class _BoundedCapture:
    def __init__(self, limit: int):
        self.limit = limit
        self.parts: list[str] = []
        self.size = 0
        self.truncated = False

    def write(self, value: str) -> int:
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

    def flush(self) -> None:
        return None

    def getvalue(self) -> str:
        value = "".join(self.parts)
        if self.truncated:
            return f"{value}{TRUNCATION_MARKER}"
        return value


class _ThreadRoutingStream:
    def __init__(self, base, captures: dict[int, _BoundedCapture]):
        self.base = base
        self.captures = captures

    def write(self, value: str) -> int:
        capture = self.captures.get(threading.get_ident())
        if capture is not None:
            return capture.write(value)
        return self.base.write(value)

    def flush(self) -> None:
        capture = self.captures.get(threading.get_ident())
        if capture is not None:
            capture.flush()
        else:
            self.base.flush()

    def __getattr__(self, name: str):
        return getattr(self.base, name)


def _run_verifier(
    results: queue.Queue[dict],
    verifier,
    bundle_dir: Path,
    command: list[str],
    captured_stdout: _BoundedCapture,
    captured_stderr: _BoundedCapture,
) -> None:
    with _VERIFIER_LOCK:
        returncode = 0
        thread_id = _register_thread_capture(captured_stdout, captured_stderr)
        try:
            try:
                report = verifier(bundle_dir)
                if not isinstance(report, dict):
                    report = _non_dict_report()
                    returncode = 1
            except BaseException as exc:
                report = {
                    "ok": False,
                    "errors": [f"source verifier failed: {exc!r}"],
                    "examples": [],
                    "contentExamples": [],
                    "summary": "source verifier exception",
                }
                returncode = 1
        finally:
            _unregister_thread_capture(thread_id)
        results.put(
            {
                "command": command,
                "returncode": returncode,
                "stdout": captured_stdout.getvalue(),
                "stderr": captured_stderr.getvalue(),
                "report": report,
            }
        )


def _register_thread_capture(
    captured_stdout: _BoundedCapture,
    captured_stderr: _BoundedCapture,
) -> int:
    thread_id = threading.get_ident()
    with _STREAM_ROUTER_LOCK:
        if not (
            isinstance(sys.stdout, _ThreadRoutingStream)
            and sys.stdout.captures is _STDOUT_CAPTURES
        ):
            sys.stdout = _ThreadRoutingStream(sys.stdout, _STDOUT_CAPTURES)
        if not (
            isinstance(sys.stderr, _ThreadRoutingStream)
            and sys.stderr.captures is _STDERR_CAPTURES
        ):
            sys.stderr = _ThreadRoutingStream(sys.stderr, _STDERR_CAPTURES)
        _STDOUT_CAPTURES[thread_id] = captured_stdout
        _STDERR_CAPTURES[thread_id] = captured_stderr
    return thread_id


def _unregister_thread_capture(thread_id: int) -> None:
    with _STREAM_ROUTER_LOCK:
        _STDOUT_CAPTURES.pop(thread_id, None)
        _STDERR_CAPTURES.pop(thread_id, None)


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
