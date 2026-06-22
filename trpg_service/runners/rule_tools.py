import json
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


def resolve_rule_request(prepared_bundle_paths: list, request: dict) -> dict:
    request_id = request.get("id")
    package_id = request.get("package")
    if not isinstance(package_id, str) or not package_id.strip():
        return _error_result(request_id, "invalid-request", "resolve_rule requires package")

    for bundle_path in prepared_bundle_paths:
        result = _resolve_from_bundle(Path(bundle_path), request)
        if result is not None:
            return result
    return _error_result(request_id, "not-found", f"rule package not found: {package_id}")


def _resolve_from_bundle(bundle_path: Path, request: dict) -> dict | None:
    try:
        with ZipFile(bundle_path, "r") as archive:
            manifest = _read_json_member(archive, "manifest.json")
            dependency = _find_rule_dependency(manifest, request["package"])
            if dependency is None:
                return None
            package_file = _safe_member_path(dependency.get("file"))
            if package_file is None:
                return _error_result(request.get("id"), "invalid-package", "unsafe package file")
            rule_manifest = _read_json_member(archive, package_file)
            if not isinstance(rule_manifest, dict):
                return _error_result(request.get("id"), "invalid-package", "invalid rule manifest")
            entry = _resolve_sibling_member(package_file, rule_manifest.get("entry"))
            if entry is None:
                return _error_result(request.get("id"), "invalid-package", "unsafe rule entry")
            members = _declared_members(dependency, package_file, rule_manifest, entry)
            return _execute_rule_engine(archive, members, entry, request)
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        return _error_result(request.get("id"), "invalid-bundle", str(exc))


def _find_rule_dependency(manifest: dict, package_id: str) -> dict | None:
    dependencies = manifest.get("vendoredDependencies")
    if not isinstance(dependencies, list):
        return None
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            continue
        if dependency.get("role") == "rule-engine" and dependency.get("package") == package_id:
            return dependency
    return None


def _declared_members(
    dependency: dict,
    package_file: str,
    rule_manifest: dict,
    entry: str,
) -> list[str]:
    members = [package_file, entry]
    for value in dependency.get("members") or []:
        safe_member = _safe_member_path(value)
        if safe_member is not None:
            members.append(safe_member)
    for key in ("modules", "data", "content"):
        values = rule_manifest.get(key)
        if isinstance(values, list):
            for value in values:
                sibling = _resolve_sibling_member(package_file, value)
                if sibling is not None:
                    members.append(sibling)
    for key in ("rulesDoc", "vocab", "contentSchema"):
        sibling = _resolve_sibling_member(package_file, rule_manifest.get(key))
        if sibling is not None:
            members.append(sibling)
    return list(dict.fromkeys(members))


def _execute_rule_engine(
    archive: ZipFile,
    members: list[str],
    entry_member: str,
    request: dict,
) -> dict:
    request_id = request.get("id")
    with tempfile.TemporaryDirectory(prefix="trpg-rule-") as temp_dir:
        root = Path(temp_dir)
        try:
            for member in members:
                _extract_member(archive, member, root)
        except KeyError as exc:
            return _error_result(request_id, "invalid-package", f"missing member: {exc}")

        entry_path = root / PurePosixPath(entry_member)
        payload = {
            "entry": str(entry_path),
            "request": request.get("request"),
            "state": request.get("state") or {},
        }
        completed = subprocess.run(
            [sys.executable, "-I", "-c", _RULE_RESOLVE_SCRIPT],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
        if completed.returncode != 0:
            detail = completed.stderr.strip() or completed.stdout.strip()
            return _error_result(request_id, "execution-error", detail)
        try:
            parsed = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            return _error_result(request_id, "execution-error", str(exc))
        return {
            "requestId": request_id,
            "tool": "resolve_rule",
            "status": "ok",
            "package": request.get("package"),
            "result": parsed,
        }


def _extract_member(archive: ZipFile, member: str, root: Path) -> None:
    target = root / PurePosixPath(member)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(archive.read(member))


def _read_json_member(archive: ZipFile, member: str) -> dict:
    return json.loads(archive.read(member).decode("utf-8"))


def _safe_member_path(value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().replace("\\", "/")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    path = PurePosixPath(normalized)
    if path.is_absolute():
        return None
    return path.as_posix()


def _resolve_sibling_member(base_member: str, sibling_member) -> str | None:
    safe_sibling = _safe_member_path(sibling_member)
    if safe_sibling is None:
        return None
    base_parent = PurePosixPath(base_member).parent
    if str(base_parent) == ".":
        return safe_sibling
    return _safe_member_path((base_parent / safe_sibling).as_posix())


def _error_result(request_id, status: str, message: str) -> dict:
    return {
        "requestId": request_id,
        "tool": "resolve_rule",
        "status": status,
        "error": message,
    }


_RULE_RESOLVE_SCRIPT = r"""
import importlib.util
import json
import pathlib
import sys

payload = json.loads(sys.stdin.read())
entry = pathlib.Path(payload["entry"])
sys.path.insert(0, str(entry.parent))
spec = importlib.util.spec_from_file_location("trpg_rule_engine", entry)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
result = module.resolve(payload["request"], payload["state"])
print(json.dumps(result, ensure_ascii=False))
"""
