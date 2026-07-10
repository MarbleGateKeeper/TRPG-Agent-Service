import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

_MAX_DIAGNOSTICS = 100
_DIAGNOSTIC_SEVERITIES = {"error", "warning"}


@dataclass
class StageJsonValidationBridge:
    validation_bridge: object
    work_dir: Path

    def validate_json_payload(self, payload: dict, schema: str) -> dict:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        draft_path = self.work_dir / f"stage-draft-{uuid4().hex}.json"
        draft_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        result = self.validation_bridge.validate(draft_path, schema=schema)
        diagnostics, parsed, fully_parsed = _parse_validation_output(result.stdout)
        execution = "completed" if result.ok or parsed else "failed"
        errors = [item for item in diagnostics if item["severity"] == "error"]
        warnings = [item for item in diagnostics if item["severity"] == "warning"]
        canonical = json.dumps(
            diagnostics,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        return {
            "schema": schema,
            "execution": execution,
            "passed": bool(execution == "completed" and result.ok and not errors),
            "errorCount": len(errors),
            "warningCount": len(warnings),
            "diagnostics": diagnostics[:_MAX_DIAGNOSTICS],
            "diagnosticsIncomplete": (
                len(diagnostics) > _MAX_DIAGNOSTICS
                or (not fully_parsed and not result.ok)
            ),
            "diagnosticDigest": sha256(canonical.encode("utf-8")).hexdigest(),
            "audit": {
                "returncode": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "command": list(result.command),
            },
        }


def _parse_validation_output(stdout: str) -> tuple[list[dict], bool, bool]:
    text = stdout.strip() if isinstance(stdout, str) else ""
    if not text:
        return [], False, True
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return _parse_text_validation_output(text)

    diagnostics: list[dict] = []
    parsed = False
    fully_parsed = True
    if isinstance(value, list):
        parsed = True
        normalized, complete = _normalize_diagnostic_items(value, "error")
        diagnostics.extend(normalized)
        fully_parsed = complete
    elif isinstance(value, dict):
        for key, severity in (("errors", "error"), ("warnings", "warning")):
            if key not in value:
                continue
            parsed = True
            raw_items = value[key]
            if not isinstance(raw_items, list):
                fully_parsed = False
                continue
            normalized, complete = _normalize_diagnostic_items(raw_items, severity)
            diagnostics.extend(normalized)
            fully_parsed = fully_parsed and complete
        if not parsed and _looks_like_diagnostic(value):
            parsed = True
            diagnostic = _normalize_diagnostic(value, "error")
            if diagnostic is None:
                fully_parsed = False
            else:
                diagnostics.append(diagnostic)

    diagnostics.sort(key=_diagnostic_sort_key)
    return diagnostics, parsed, fully_parsed


def _parse_text_validation_output(text: str) -> tuple[list[dict], bool, bool]:
    lines = text.splitlines()
    header = next((line.strip() for line in lines if line.strip()), "")
    count_match = re.search(r"不合\s+(\d+)\s+处", header)
    if "✗" not in header or count_match is None:
        return [], False, False

    diagnostics = []
    for line in lines[1:]:
        match = re.match(r"^\s*\[([^\]]+)\]\s+(.+?)\s*$", line)
        if match is None:
            continue
        raw_path, message = match.groups()
        path = raw_path.strip()
        diagnostics.append(
            {
                "severity": "error",
                "path": None if path in {"(根)", "根", "$"} else path.strip("/"),
                "message": message.strip(),
            }
        )
    diagnostics.sort(key=_diagnostic_sort_key)
    expected_count = int(count_match.group(1))
    return diagnostics, bool(diagnostics), len(diagnostics) == expected_count


def _normalize_diagnostic_items(
    values: list,
    default_severity: str,
) -> tuple[list[dict], bool]:
    normalized: list[dict] = []
    complete = True
    for value in values:
        diagnostic = _normalize_diagnostic(value, default_severity)
        if diagnostic is None:
            complete = False
            continue
        normalized.append(diagnostic)
    return normalized, complete


def _normalize_diagnostic(value, default_severity: str) -> dict | None:
    if isinstance(value, str):
        message = value.strip()
        if not message:
            return None
        return {
            "severity": default_severity,
            "path": None,
            "message": message,
        }
    if not isinstance(value, dict):
        return None

    message = _diagnostic_message(value)
    if message is None:
        return None
    raw_severity = value.get("severity")
    severity = (
        raw_severity.strip().casefold()
        if isinstance(raw_severity, str)
        else default_severity
    )
    if severity not in _DIAGNOSTIC_SEVERITIES:
        severity = default_severity
    return {
        "severity": severity,
        "path": _diagnostic_path(value),
        "message": message,
    }


def _diagnostic_message(value: dict) -> str | None:
    for key in ("message", "error", "reason", "detail"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _diagnostic_path(value: dict) -> str | None:
    raw_path = value.get("path")
    if raw_path is None:
        raw_path = value.get("instancePath")
    if raw_path is None:
        raw_path = value.get("jsonPath")
    if isinstance(raw_path, (list, tuple)):
        parts = [str(part).strip("/") for part in raw_path]
        path = "/".join(part for part in parts if part)
        return path or None
    if isinstance(raw_path, str):
        return raw_path.strip().strip("/") or None
    return None


def _looks_like_diagnostic(value: dict) -> bool:
    return any(key in value for key in ("message", "error", "reason", "detail"))


def _diagnostic_sort_key(item: dict) -> tuple:
    severity_order = 0 if item["severity"] == "error" else 1
    path = item.get("path")
    return (
        severity_order,
        path is None,
        path or "",
        item["message"],
    )
