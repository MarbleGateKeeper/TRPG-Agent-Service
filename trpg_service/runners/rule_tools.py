import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import BadZipFile, LargeZipFile, ZipFile

from trpg_service.artifact_packages.models import ArtifactPackageError, AudienceContext
from trpg_service.artifact_packages.reader import (
    ArtifactPackageReader,
    MemberReadResult,
)
from trpg_service.runners.rule_abi import RuleAbi, load_rule_abis_from_package


RULE_SUBPROCESS_CAPTURE_LIMIT = 32768
TRUNCATION_MARKER = "... [truncated]"
SUPPORTED_SCHEMA_TYPES = frozenset(
    {"object", "array", "string", "number", "integer", "boolean"}
)
SCHEMA_MAX_DEPTH = 32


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
    if _looks_like_artifact_package(bundle_path):
        return _resolve_from_artifact_package(bundle_path, request)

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
    except (OSError, KeyError, BadZipFile, LargeZipFile, json.JSONDecodeError) as exc:
        return _error_result(request.get("id"), "invalid-bundle", str(exc))


def _looks_like_artifact_package(path: Path) -> bool:
    if path.is_dir():
        return (path / "package.json").is_file() or (path / "artifact.json").is_file()
    try:
        with ZipFile(path, "r") as archive:
            names = archive.namelist()
            return "package.json" in names or "artifact.json" in names
    except (OSError, BadZipFile, LargeZipFile):
        return False


def _resolve_from_artifact_package(package_path: Path, request: dict) -> dict | None:
    request_id = request.get("id")
    package_id = request.get("package")
    try:
        abis = load_rule_abis_from_package(package_path)
    except ArtifactPackageError as exc:
        return _error_result(request_id, "rule_package_abi_invalid", exc.detail)

    abi = next((candidate for candidate in abis if candidate.package_id == package_id), None)
    if abi is None:
        return None

    reader = ArtifactPackageReader(package_path)
    audience = _rule_execution_audience()
    try:
        entry = reader.read_member(abi.entry_member_id, audience)
        request_schema = _schema_member_json(
            reader.read_member(abi.request_schema_member_id, audience)
        )
        result_schema = _schema_member_json(
            reader.read_member(abi.result_schema_member_id, audience)
        )
        support_members = [
            reader.read_member(member_id, audience)
            for member_id in abi.support_member_ids
        ]
    except ArtifactPackageError as exc:
        return _error_result(request_id, "rule_package_abi_invalid", exc.detail)

    try:
        request_errors = _json_schema_errors(request.get("request"), request_schema)
    except RecursionError:
        request_errors = ["schema recursion depth exceeded"]
    if request_errors:
        return _error_result(
            request_id,
            "rule_request_schema_invalid",
            "; ".join(request_errors),
        )

    result = _execute_v1_rule_engine(entry, support_members, abi, request)
    if result.get("status") != "ok":
        return result

    resolved = result.get("result")
    try:
        result_errors = _json_schema_errors(resolved, result_schema)
    except RecursionError:
        result_errors = ["schema recursion depth exceeded"]
    if result_errors:
        return _error_result(
            request_id,
            "rule_result_schema_invalid",
            "; ".join(result_errors),
        )
    return result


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


def _rule_execution_audience() -> AudienceContext:
    return AudienceContext(
        group_id="run",
        roles=frozenset({"group", "gm", "audit", "service"}),
    )


def _schema_member_json(result: MemberReadResult) -> dict:
    if isinstance(result.json, dict):
        return result.json
    raise ArtifactPackageError(
        reason="rule_package_abi_invalid",
        detail=f"schema member {result.member.id!r} must be a JSON object",
    )


def _execute_v1_rule_engine(
    entry: MemberReadResult,
    support_members: list[MemberReadResult],
    abi: RuleAbi,
    request: dict,
) -> dict:
    request_id = request.get("id")
    with tempfile.TemporaryDirectory(prefix="trpg-rule-v1-") as temp_dir:
        root = Path(temp_dir)
        try:
            for support_member in support_members:
                _write_artifact_member(root, support_member)
            entry_path = _write_artifact_member(root, entry)
        except ArtifactPackageError as exc:
            return _error_result(request_id, "rule_package_abi_invalid", exc.detail)
        payload = {
            "entry": str(entry_path),
            "package_root": str(root),
            "network": abi.network,
            "filesystem": abi.filesystem,
            "request": request.get("request"),
            "state": request.get("state") or {},
        }
        try:
            completed = _run_v1_rule_subprocess(
                [sys.executable, "-I", "-c", _RULE_RESOLVE_SCRIPT],
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                timeout_sec=abi.timeout_ms / 1000,
                cwd=root,
            )
        except OSError as exc:
            return _error_result(request_id, "rule_execution_error", str(exc))

        if completed["timed_out"]:
            return _error_result(
                request_id,
                "rule_execution_timeout",
                f"rule execution timed out after {abi.timeout_ms} ms",
            )
        stdout_text = completed["stdout"]
        stderr_text = completed["stderr"]

        if completed["returncode"] != 0:
            detail = stderr_text.strip() or stdout_text.strip()
            if not detail and completed["output_limit_exceeded"]:
                detail = f"rule output exceeded {RULE_SUBPROCESS_CAPTURE_LIMIT} bytes"
            return _error_result(request_id, "rule_execution_error", detail)
        try:
            parsed = json.loads(stdout_text)
        except json.JSONDecodeError as exc:
            return _error_result(request_id, "rule_execution_error", str(exc))
        if _is_protocol_error(parsed, "non_finite_result"):
            return _error_result(
                request_id,
                "rule_result_schema_invalid",
                "rule result contains non-finite number",
            )
        return {
            "requestId": request_id,
            "tool": "resolve_rule",
            "status": "ok",
            "package": request.get("package"),
            "result": parsed,
        }


def _write_artifact_member(root: Path, result: MemberReadResult) -> Path:
    target = root / PurePosixPath(result.member.path)
    root_resolved = root.resolve()
    target_resolved = target.resolve()
    try:
        target_resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ArtifactPackageError(
            reason="rule_package_abi_invalid",
            detail=f"member path escapes temp root: {result.member.id!r}",
        ) from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(result.bytes)
    return target


def _run_v1_rule_subprocess(
    command: list[str],
    input_payload: bytes,
    *,
    timeout_sec: float,
    cwd: Path,
) -> dict[str, Any]:
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=_rule_subprocess_env(),
    )
    captured = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}
    lock = threading.Lock()
    output_limit_exceeded = threading.Event()
    total_captured = 0

    def read_stream(name: str, stream) -> None:
        nonlocal total_captured
        while True:
            chunk = stream.read(4096)
            if not chunk:
                return
            with lock:
                remaining = RULE_SUBPROCESS_CAPTURE_LIMIT - total_captured
                if remaining > 0:
                    captured[name].extend(chunk[:remaining])
                    total_captured += min(len(chunk), remaining)
                if len(chunk) > remaining:
                    truncated[name] = True
                    output_limit_exceeded.set()

    stdout_thread = threading.Thread(
        target=read_stream,
        args=("stdout", process.stdout),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=read_stream,
        args=("stderr", process.stderr),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    stdin_thread = threading.Thread(
        target=_write_process_stdin,
        args=(process.stdin, input_payload),
        daemon=True,
    )
    stdin_thread.start()

    timed_out = False
    deadline = time.monotonic() + timeout_sec
    while process.poll() is None:
        if output_limit_exceeded.is_set():
            _kill_process(process)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _kill_process(process)
            break
        time.sleep(0.01)

    stdout_thread.join(timeout=1)
    stderr_thread.join(timeout=1)
    stdin_thread.join(timeout=0.01)

    return {
        "returncode": process.returncode,
        "stdout": _decode_process_output(captured["stdout"], truncated["stdout"]),
        "stderr": _decode_process_output(captured["stderr"], truncated["stderr"]),
        "timed_out": timed_out,
        "output_limit_exceeded": output_limit_exceeded.is_set(),
    }


def _write_process_stdin(stdin, input_payload: bytes) -> None:
    try:
        if stdin is not None:
            stdin.write(input_payload)
            stdin.close()
    except (BrokenPipeError, OSError):
        pass


def _kill_process(process: subprocess.Popen) -> None:
    try:
        process.kill()
    finally:
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass


def _decode_process_output(payload: bytes | bytearray, truncated: bool = False) -> str:
    text = bytes(payload).decode("utf-8", errors="replace")
    if truncated:
        text += TRUNCATION_MARKER
    return text


def _rule_subprocess_env() -> dict[str, str]:
    env = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    for key in ("SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP"):
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


def _json_schema_errors(value: Any, schema: dict) -> list[str]:
    schema_errors = _schema_definition_errors(schema, "$", require_object=True)
    if schema_errors:
        return schema_errors
    value_errors = _json_value_errors(value, "$")
    if value_errors:
        return value_errors
    return _validate_schema_value(value, schema, "$")


def _is_protocol_error(value: Any, code: str) -> bool:
    return (
        isinstance(value, dict)
        and value.get("__trpg_rule_protocol_error__") == code
    )


def _json_value_errors(value: Any, path: str, *, depth: int = 0) -> list[str]:
    if depth > SCHEMA_MAX_DEPTH:
        return [f"{path} exceeds maximum value depth {SCHEMA_MAX_DEPTH}"]
    if isinstance(value, float) and not math.isfinite(value):
        return [f"{path} must be finite"]
    if isinstance(value, dict):
        errors: list[str] = []
        for key, child in value.items():
            child_path = f"{path}.{key}" if isinstance(key, str) else f"{path}.<key>"
            errors.extend(_json_value_errors(child, child_path, depth=depth + 1))
        return errors
    if isinstance(value, list):
        errors = []
        for index, child in enumerate(value):
            errors.extend(_json_value_errors(child, f"{path}[{index}]", depth=depth + 1))
        return errors
    return []


def _schema_definition_errors(
    schema: Any,
    path: str,
    *,
    depth: int = 0,
    require_object: bool = False,
) -> list[str]:
    if not isinstance(schema, dict):
        return [f"{path} schema must be an object"]
    if depth > SCHEMA_MAX_DEPTH:
        return [f"{path} schema exceeds maximum depth {SCHEMA_MAX_DEPTH}"]

    errors: list[str] = []
    expected_type = schema.get("type")
    if not isinstance(expected_type, str):
        errors.append(f"{path}.type must be a supported string")
    elif expected_type not in SUPPORTED_SCHEMA_TYPES:
        errors.append(f"{path}.type is unsupported: {expected_type}")
    elif require_object and expected_type != "object":
        errors.append(f"{path}.type must be object")

    if "required" in schema:
        if expected_type != "object":
            errors.append(f"{path}.required is only supported for object schemas")
        required = schema["required"]
        if not isinstance(required, list) or not all(
            isinstance(item, str) for item in required
        ):
            errors.append(f"{path}.required must be a list of strings")

    if "properties" in schema:
        if expected_type != "object":
            errors.append(f"{path}.properties is only supported for object schemas")
        properties = schema["properties"]
        if not isinstance(properties, dict):
            errors.append(f"{path}.properties must be an object")
        else:
            for key, property_schema in properties.items():
                if not isinstance(key, str):
                    errors.append(f"{path}.properties keys must be strings")
                    continue
                errors.extend(
                    _schema_definition_errors(
                        property_schema,
                        f"{path}.{key}",
                        depth=depth + 1,
                    )
                )

    if "items" in schema:
        if schema.get("type") != "array":
            errors.append(f"{path}.items is only supported for array schemas")
        items = schema["items"]
        if not isinstance(items, dict):
            errors.append(f"{path}.items must be an object schema")
        else:
            if items.get("type") == "array":
                errors.append(f"{path}.items must not be an array schema")
            errors.extend(
                _schema_definition_errors(items, f"{path}[]", depth=depth + 1)
            )

    return errors


def _validate_schema_value(
    value: Any,
    schema: dict,
    path: str,
    *,
    depth: int = 0,
) -> list[str]:
    if depth > SCHEMA_MAX_DEPTH:
        return [f"{path} exceeds maximum schema depth {SCHEMA_MAX_DEPTH}"]
    errors: list[str] = []
    expected_type = schema.get("type")
    if isinstance(expected_type, str) and not _matches_json_type(value, expected_type):
        return [f"{path} must be {expected_type}"]

    if isinstance(value, dict):
        required = schema.get("required") or []
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    errors.append(f"{path}.{key} is required")
        properties = schema.get("properties")
        declared_properties: set[str] = set()
        if isinstance(properties, dict):
            declared_properties = set(properties)
            for key, property_schema in properties.items():
                if key not in value:
                    continue
                if not isinstance(property_schema, dict):
                    errors.append(f"{path}.{key} schema must be an object")
                    continue
                errors.extend(
                    _validate_schema_value(
                        value[key],
                        property_schema,
                        f"{path}.{key}",
                        depth=depth + 1,
                    )
                )
        for key, child in value.items():
            if key not in declared_properties and isinstance(child, (dict, list)):
                errors.append(f"{path}.{key} is not declared for structured value")
    if isinstance(value, list):
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            for index, item in enumerate(value):
                errors.extend(
                    _validate_schema_value(
                        item,
                        items_schema,
                        f"{path}[{index}]",
                        depth=depth + 1,
                    )
                )
    return errors


def _matches_json_type(value: Any, expected_type: str) -> bool:
    if expected_type == "object":
        return isinstance(value, dict)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "boolean":
        return isinstance(value, bool)
    return True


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
            input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            timeout=5,
            check=False,
        )
        if completed.returncode != 0:
            detail = (
                _decode_process_output(completed.stderr).strip()
                or _decode_process_output(completed.stdout).strip()
            )
            return _error_result(request_id, "execution-error", detail)
        try:
            parsed = json.loads(_decode_process_output(completed.stdout))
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
import builtins
import io
import importlib.util
import json
import math
import os
import pathlib
import socket
import subprocess
import sys

payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
entry = pathlib.Path(payload["entry"])
sys.dont_write_bytecode = True


def _within(child, root):
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


def _path_arg(value):
    if isinstance(value, int) or value is None:
        return None
    try:
        return pathlib.Path(value).resolve(strict=False)
    except (OSError, TypeError, ValueError):
        return None


def _write_requested(mode, flags):
    if isinstance(mode, str) and any(marker in mode for marker in ("w", "a", "x", "+")):
        return True
    if isinstance(flags, int):
        write_flags = (
            getattr(os, "O_WRONLY", 0)
            | getattr(os, "O_RDWR", 0)
            | getattr(os, "O_CREAT", 0)
            | getattr(os, "O_APPEND", 0)
            | getattr(os, "O_TRUNC", 0)
        )
        return bool(flags & write_flags)
    return False


def _install_v1_policy_guard(package_root, network_policy, filesystem_policy):
    package_root = pathlib.Path(package_root).resolve(strict=False)
    allowed_roots = [package_root]
    denied_import_roots = {
        "_ctypes",
        "cffi",
        "ctypes",
        "multiprocessing",
        "socket",
        "ssl",
    }
    for candidate in (sys.prefix, sys.base_prefix, sys.exec_prefix):
        if candidate:
            allowed_roots.append(pathlib.Path(candidate).resolve(strict=False))

    def guard_file_access(path_value, mode="r", flags=0):
        path = _path_arg(path_value)
        if path is None:
            return
        if filesystem_policy == "package-readonly" and _write_requested(mode, flags):
            raise PermissionError("rule runtime policy denies filesystem writes")
        if filesystem_policy == "package-readonly" and not any(
            _within(path, root) for root in allowed_roots
        ):
            raise PermissionError("rule runtime policy denies host file access")

    original_open = builtins.open
    original_io_open = io.open
    original_import = builtins.__import__

    def guarded_open(file, *args, **kwargs):
        mode = kwargs.get("mode", args[0] if args else "r")
        guard_file_access(file, mode, 0)
        return original_open(file, *args, **kwargs)

    def guarded_io_open(file, *args, **kwargs):
        mode = kwargs.get("mode", args[0] if args else "r")
        guard_file_access(file, mode, 0)
        return original_io_open(file, *args, **kwargs)

    builtins.open = guarded_open
    io.open = guarded_io_open

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        module_root = str(name).split(".", 1)[0]
        if module_root in denied_import_roots:
            raise ImportError(
                f"rule runtime policy denies native/escape module import: {module_root}"
            )
        return original_import(name, globals, locals, fromlist, level)

    builtins.__import__ = guarded_import

    def deny_network(*_args, **_kwargs):
        raise RuntimeError("rule runtime policy denies network access")

    def deny_process(*_args, **_kwargs):
        raise RuntimeError("rule runtime policy denies process spawning")

    if network_policy == "deny":
        socket.socket = deny_network
        socket.create_connection = deny_network

    subprocess.Popen = deny_process
    subprocess.run = deny_process
    subprocess.call = deny_process
    subprocess.check_call = deny_process
    subprocess.check_output = deny_process
    os.system = deny_process
    for name in (
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "posix_spawn",
        "posix_spawnp",
        "startfile",
    ):
        if hasattr(os, name):
            setattr(os, name, deny_process)

    def audit(event, args):
        if event == "import":
            module_name = args[0] if args else None
            module_root = str(module_name).split(".", 1)[0]
            if module_root in denied_import_roots:
                raise RuntimeError(
                    "rule runtime policy denies native/escape module import"
                )
        if network_policy == "deny" and event.startswith("socket."):
            raise RuntimeError("rule runtime policy denies network access")
        if event.startswith("subprocess."):
            raise RuntimeError("rule runtime policy denies process spawning")
        if (
            event in {"os.system", "os.posix_spawn", "os.startfile"}
            or event.startswith("os.spawn")
            or event.startswith("os.exec")
        ):
            raise RuntimeError("rule runtime policy denies process spawning")
        if event in {"open", "open_code"}:
            path_value = args[0] if args else None
            mode = args[1] if len(args) > 1 else "r"
            flags = args[2] if len(args) > 2 else 0
            guard_file_access(path_value, mode, flags)

    sys.addaudithook(audit)


def _has_non_finite_number(value):
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_has_non_finite_number(child) for child in value.values())
    if isinstance(value, list):
        return any(_has_non_finite_number(child) for child in value)
    return False


if "package_root" in payload:
    _install_v1_policy_guard(
        payload["package_root"],
        payload.get("network", "deny"),
        payload.get("filesystem", "package-readonly"),
    )

sys.path.insert(0, str(entry.parent))
spec = importlib.util.spec_from_file_location("trpg_rule_engine", entry)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
result = module.resolve(payload["request"], payload["state"])
if _has_non_finite_number(result):
    result = {"__trpg_rule_protocol_error__": "non_finite_result"}
sys.stdout.buffer.write(
    json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
)
sys.stdout.buffer.write(b"\n")
"""
