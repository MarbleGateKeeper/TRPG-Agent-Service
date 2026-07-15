import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from trpg_service.artifact_packages import ArtifactPackageError, ArtifactPackageReader
from trpg_service.content_validation import ContentRegistryError
from trpg_service.content_validation import build_registry as _build_registry
from trpg_service.content_validation import declaration_for_type as _declaration_for_type
from trpg_service.content_validation import registry_documents as _registry_documents
from trpg_service.content_validation import resolve_sibling_path as _resolve_sibling_member
from trpg_service.content_validation import validate_declared_item as _validate_declared_item
from trpg_service.prompt_safety import contains_unsafe_prompt_string
from trpg_service.stage_sessions.prepare_state import (
    contains_instruction_like_string as _contains_instruction_like_string,
)


@dataclass(frozen=True)
class ContentExtensionValidationResult:
    ok: bool
    errors: list[dict]
    results: list[dict] = field(default_factory=list)


def validate_content_extensions(
    bundle_path: str | Path,
    extensions: list[dict],
    *,
    stage: str,
    state: dict | None = None,
) -> ContentExtensionValidationResult:
    errors: list[dict] = []
    results: list[dict] = []
    valid_extensions = [extension for extension in extensions if isinstance(extension, dict)]
    if not valid_extensions:
        return ContentExtensionValidationResult(ok=True, errors=[])

    try:
        with ZipFile(bundle_path, "r") as archive:
            names = set(archive.namelist())
            if "package.json" in names:
                dependencies = _artifact_package_rule_dependencies(bundle_path)
                lightweight_declared = (
                    not dependencies
                    and _artifact_package_declares_runtime_extensible(
                        bundle_path,
                        archive,
                    )
                )
            else:
                manifest = _read_json_member(archive, "manifest.json")
                dependencies = [
                    dependency
                    for dependency in manifest.get("vendoredDependencies") or []
                    if isinstance(dependency, dict) and dependency.get("role") == "rule-engine"
                ]
                lightweight_declared = False
            for index, extension in enumerate(valid_extensions):
                if lightweight_declared:
                    lightweight_errors = _validate_lightweight_extension(
                        extension,
                        index,
                        stage,
                    )
                    errors.extend(lightweight_errors)
                    if not lightweight_errors:
                        results.append(
                            {
                                "index": index,
                                "id": extension.get("id"),
                                "type": extension.get("type"),
                                "mode": "lightweight",
                            }
                        )
                    continue
                errors.extend(
                    _validate_extension(
                        archive=archive,
                        dependencies=dependencies,
                        extension=extension,
                        index=index,
                        stage=stage,
                        state=state or {},
                    )
                )
    except (
        OSError,
        KeyError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ArtifactPackageError,
    ) as exc:
        errors.append(
            {
                "id": None,
                "type": None,
                "message": f"could not read scenario bundle rule package data: {exc}",
            }
        )

    return ContentExtensionValidationResult(ok=not errors, errors=errors, results=results)


def _artifact_package_rule_dependencies(bundle_path: str | Path) -> list[dict]:
    # v2 package compatibility for the legacy content-extension validator. The
    # validator still executes against zip member paths; v2 discovers those paths
    # through dependency.memberPrefix and member roles. Removed in Phase 2c/2b
    # migration when content-extension validation is fully capability-addressed.
    reader = ArtifactPackageReader(bundle_path)
    manifest = reader.manifest()
    members = reader.all_members()
    dependencies = []
    for dependency in manifest.dependencies:
        if getattr(dependency, "role", None) != "rule-engine":
            continue
        prefix = getattr(dependency, "member_prefix", None)
        if not isinstance(prefix, str) or not prefix:
            continue
        dependency_members = [
            member
            for member in members
            if member.id == prefix or member.id.startswith(f"{prefix}.")
        ]
        package_member = next(
            (member for member in dependency_members if member.role == "rule-package-manifest"),
            None,
        )
        if package_member is None:
            package_member = next(
                (member for member in dependency_members if member.path.endswith(".json")),
                None,
            )
        if package_member is None:
            continue
        dependencies.append(
            {
                "role": dependency.role,
                "package": dependency.package_id,
                "packageId": dependency.package_id,
                "version": dependency.version,
                "file": package_member.path,
                "members": [member.path for member in dependency_members],
            }
        )
    return dependencies


def _artifact_package_declares_runtime_extensible(
    bundle_path: str | Path,
    archive: ZipFile,
) -> bool:
    reader = ArtifactPackageReader(bundle_path)
    for role in ("scenario-player-setup", "scenario-lobby"):
        for member in reader.all_members():
            if member.role != role:
                continue
            try:
                payload = _read_json_member(archive, member.path)
            except (KeyError, json.JSONDecodeError):
                continue
            if _character_creation_runtime_extensible(payload):
                return True
    return False


def _character_creation_runtime_extensible(payload: dict) -> bool:
    character_creation = payload.get("characterCreation")
    return isinstance(character_creation, dict) and bool(
        character_creation.get("runtimeExtensible")
    )


def _validate_lightweight_extension(
    extension: dict,
    index: int,
    stage: str,
) -> list[dict]:
    errors: list[dict] = []
    extension_type = extension.get("type")
    extension_id = extension.get("id")
    extension_def = extension.get("def")
    extension_stage = extension.get("stage")
    if not isinstance(extension_type, str) or not extension_type.strip():
        return [_error(extension, index, "content extension is missing type")]
    if not isinstance(extension_id, str) or not extension_id.strip():
        return [_error(extension, index, "content extension is missing id")]
    if not isinstance(extension_def, dict):
        return [_error(extension, index, "content extension def must be an object")]
    if _unsafe_lightweight_string(extension_type):
        errors.append(_error(extension, index, "content extension type is unsafe"))
    if _unsafe_lightweight_string(extension_id):
        errors.append(_error(extension, index, "content extension id is unsafe"))
    if extension_stage is not None:
        if not isinstance(extension_stage, str) or extension_stage not in {"prepare", "run"}:
            errors.append(
                _error(extension, index, "content extension stage must be prepare or run")
            )
        elif extension_stage != stage:
            errors.append(
                _error(
                    extension,
                    index,
                    f"content extension stage {extension_stage!r} does not match {stage!r}",
                )
            )
    if _has_unsafe_lightweight_value(extension_def):
        errors.append(_error(extension, index, "content extension def contains unsafe text"))
    return errors


def _validate_extension(
    *,
    archive: ZipFile,
    dependencies: list[dict],
    extension: dict,
    index: int,
    stage: str,
    state: dict,
) -> list[dict]:
    errors: list[dict] = []
    extension_type = extension.get("type")
    extension_id = extension.get("id")
    extension_def = extension.get("def")
    extension_stage = extension.get("stage")
    if not isinstance(extension_type, str) or not extension_type.strip():
        return [_error(extension, index, "content extension is missing type")]
    if not isinstance(extension_id, str) or not extension_id.strip():
        return [_error(extension, index, "content extension is missing id")]
    if not isinstance(extension_def, dict):
        return [_error(extension, index, "content extension def must be an object")]
    if isinstance(extension_stage, str) and extension_stage != stage:
        errors.append(
            _error(
                extension,
                index,
                f"content extension stage {extension_stage!r} does not match {stage!r}",
            )
        )

    dependency = _find_rule_dependency(dependencies, extension.get("rulePackage"))
    if dependency is None:
        requested = extension.get("rulePackage") or "the only declared rule package"
        errors.append(_error(extension, index, f"rule package not found for {requested}"))
        return errors

    package_file = _safe_member_path(dependency.get("file"))
    if package_file is None:
        return [_error(extension, index, "rule package manifest path is unsafe")]
    try:
        rule_manifest = _read_json_member(archive, package_file)
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [_error(extension, index, f"could not read rule package manifest: {exc}")]
    if not isinstance(rule_manifest, dict):
        return [_error(extension, index, "rule package manifest must be an object")]

    try:
        registry_documents = _registry_documents(package_file, rule_manifest)
    except ContentRegistryError as exc:
        return [_error(extension, index, _registry_error_message(exc.reason))]
    try:
        content_schema = _read_json_member(archive, registry_documents.content_schema)
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [_error(extension, index, f"could not read contentSchema: {exc}")]
    vocab = None
    if registry_documents.vocab is not None:
        try:
            vocab = _read_json_member(archive, registry_documents.vocab)
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return [_error(extension, index, f"could not read vocab: {exc}")]
    try:
        registry = (
            _build_registry(content_schema)
            if registry_documents.vocab is None
            else _build_registry(content_schema, vocab)
        )
        type_def = _declaration_for_type(registry, extension_type)
    except ContentRegistryError as exc:
        return [_error(extension, index, _registry_error_message(exc.reason))]
    if type_def is None:
        return [
            _error(
                extension,
                index,
                f"content type {extension_type!r} is not declared in contentSchema",
            )
        ]
    runtime_extensible = type_def.get("runtimeExtensible")
    if not _runtime_extensible_allows_stage(runtime_extensible, stage):
        errors.append(
            _error(
                extension,
                index,
                f"content type {extension_type!r} is not runtimeExtensible for {stage}",
            )
        )

    try:
        declaration_errors = _validate_declared_item(
            extension_def,
            type_def,
            registry.vocab,
        )
    except ContentRegistryError as exc:
        return [_error(extension, index, _registry_error_message(exc.reason))]
    errors.extend(_error(extension, index, message) for message in declaration_errors)

    entry = _resolve_sibling_member(package_file, rule_manifest.get("entry"))
    if entry is None:
        errors.append(_error(extension, index, "rule package has no safe entry module"))
        return errors

    package_errors = _execute_package_content_validation(
        archive=archive,
        dependency=dependency,
        package_file=package_file,
        rule_manifest=rule_manifest,
        entry=entry,
        extension=extension,
        create_gate=_create_gate(runtime_extensible),
        state=state,
    )
    errors.extend(_error(extension, index, message) for message in package_errors)
    return errors


def _find_rule_dependency(
    dependencies: list[dict],
    requested_package,
) -> dict | None:
    if isinstance(requested_package, str) and requested_package.strip():
        for dependency in dependencies:
            if dependency.get("package") == requested_package.strip():
                return dependency
        return None
    return dependencies[0] if len(dependencies) == 1 else None


def _runtime_extensible_allows_stage(runtime_extensible, stage: str) -> bool:
    if not isinstance(runtime_extensible, dict):
        return False
    declared_stage = runtime_extensible.get("stage")
    if isinstance(declared_stage, str):
        return declared_stage == stage
    if isinstance(declared_stage, list):
        return stage in declared_stage
    return False


def _create_gate(runtime_extensible) -> str | None:
    if not isinstance(runtime_extensible, dict):
        return None
    gate = runtime_extensible.get("createGate")
    if gate in (None, "fictional"):
        return None
    return gate if isinstance(gate, str) and gate.strip() else None


def _execute_package_content_validation(
    *,
    archive: ZipFile,
    dependency: dict,
    package_file: str,
    rule_manifest: dict,
    entry: str,
    extension: dict,
    create_gate: str | None,
    state: dict,
) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="trpg-content-") as temp_dir:
        root = Path(temp_dir)
        members = _declared_members(dependency, package_file, rule_manifest, entry)
        try:
            for member in members:
                _extract_member(archive, member, root)
        except KeyError as exc:
            return [f"missing rule package member: {exc}"]
        entry_path = root / PurePosixPath(entry)
        payload = {
            "entry": str(entry_path),
            "contentType": extension.get("type"),
            "definition": extension.get("def"),
            "state": state,
            "createGate": create_gate,
        }
        completed = subprocess.run(
            [sys.executable, "-I", "-c", _PACKAGE_CONTENT_VALIDATION_SCRIPT],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
        if completed.returncode != 0:
            detail = completed.stderr.strip() or completed.stdout.strip()
            return [f"package content validation failed: {detail}"]
        try:
            parsed = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            return [f"package content validation returned invalid JSON: {exc}"]
        errors = parsed.get("errors") if isinstance(parsed, dict) else None
        if not isinstance(errors, list):
            return ["package content validation returned invalid error list"]
        return [str(error) for error in errors if str(error).strip()]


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


def _error(extension: dict, index: int, message: str) -> dict:
    return {
        "index": index,
        "id": extension.get("id"),
        "type": extension.get("type"),
        "rulePackage": extension.get("rulePackage"),
        "message": message,
    }


def _registry_error_message(reason: str) -> str:
    messages = {
        "rule_manifest_invalid": "rule package manifest must be an object",
        "content_schema_path_invalid": "rule package has no safe contentSchema",
        "content_schema_missing": "rule package contentSchema is missing",
        "content_schema_invalid": "rule package contentSchema is invalid",
        "vocab_path_invalid": "rule package has no safe vocab",
        "vocab_invalid": "rule package vocab is invalid",
        "content_type_declaration_invalid": "content type declaration is invalid",
    }
    return messages.get(reason, f"rule package registry is invalid: {reason}")


def _has_unsafe_lightweight_value(value) -> bool:
    if isinstance(value, str):
        return _unsafe_lightweight_string(value)
    if isinstance(value, dict):
        return any(_has_unsafe_lightweight_value(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_unsafe_lightweight_value(item) for item in value)
    return False


def _unsafe_lightweight_string(value: str) -> bool:
    return contains_unsafe_prompt_string(value) or _contains_instruction_like_string(value)


_PACKAGE_CONTENT_VALIDATION_SCRIPT = r"""
import importlib.util
import json
import pathlib
import sys

payload = json.loads(sys.stdin.read())
entry = pathlib.Path(payload["entry"])
sys.path.insert(0, str(entry.parent))
spec = importlib.util.spec_from_file_location("trpg_rule_engine_content", entry)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
errors = []
validate_content = getattr(module, "validate_content", None)
if not callable(validate_content):
    errors.append("rule package does not expose validate_content")
else:
    for item in validate_content(payload["contentType"], payload["definition"]) or []:
        errors.append(str(item))
gate_name = payload.get("createGate")
if gate_name:
    gate = getattr(module, gate_name, None)
    if not callable(gate):
        errors.append(f"createGate {gate_name!r} is not callable")
    else:
        for item in gate(payload["definition"], payload.get("state") or {}) or []:
            errors.append(str(item))
print(json.dumps({"errors": errors}, ensure_ascii=False))
"""
