from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifact_packages.models import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    PackageDependency,
)


DEFAULT_RULE_TIMEOUT_MS = 5000
MAX_RULE_TIMEOUT_MS = 30000
DEFAULT_RULE_NETWORK = "deny"
DEFAULT_RULE_FILESYSTEM = "package-readonly"
ENTRY_MEDIA_TYPES = frozenset({"text/x-python"})
SCHEMA_MEDIA_TYPES = frozenset({"application/schema+json", "application/json"})
SUPPORT_ROLES = frozenset(
    {"rule-entry", "rule-doc", "rule-schema", "rule-package-manifest"}
)


@dataclass(frozen=True)
class RuleAbi:
    package_id: str
    version: str | None
    entry_member_id: str
    timeout_ms: int
    request_schema_member_id: str
    result_schema_member_id: str
    network: str = DEFAULT_RULE_NETWORK
    filesystem: str = DEFAULT_RULE_FILESYSTEM
    support_member_ids: tuple[str, ...] = ()
    controlled_paths: tuple[str, ...] = ()
    examples_digest: str | None = None


def load_rule_abis_from_package(path: str | Path) -> list[RuleAbi]:
    return RuleAbiLoader().load(path)


def load_rule_abis_from_reader(reader: ArtifactPackageReader) -> list[RuleAbi]:
    return RuleAbiLoader().load_reader(reader)


class RuleAbiLoader:
    def load(self, path: str | Path) -> list[RuleAbi]:
        reader = ArtifactPackageReader(path)
        return self.load_reader(reader)

    def load_reader(self, reader: ArtifactPackageReader) -> list[RuleAbi]:
        try:
            manifest = reader.validate_metadata()
            members = reader.all_members()
        except ArtifactPackageError as exc:
            raise _invalid("artifact package metadata is invalid", cause=exc) from exc

        if manifest.domain_type != "rule-package":
            if manifest.domain_type == "prepared-session":
                return self._prepared_session_rule_abis(manifest, members)
            return []

        try:
            return [
                self._rule_package_abi(
                    package_id=manifest.id,
                    version=manifest.schema_version,
                    rule_engine=_required_rule_engine(manifest.capabilities),
                    members=members,
                )
            ]
        except ArtifactPackageError:
            raise
        except (TypeError, ValueError) as exc:
            raise _invalid("rule package ABI metadata is invalid", cause=exc) from exc

    def _prepared_session_rule_abis(
        self,
        manifest: ArtifactManifest,
        members: tuple[ArtifactMember, ...],
    ) -> list[RuleAbi]:
        abis: list[RuleAbi] = []
        try:
            for raw_dependency in manifest.dependencies:
                dependency = _dependency_mapping(raw_dependency)
                if dependency is None:
                    continue
                if dependency.get("role") != "rule-engine":
                    continue
                rule_engine = _dependency_rule_engine(dependency)
                if rule_engine is None:
                    continue
                package_id = _required_string(dependency, "package")
                version = _optional_string(dependency.get("version"), "version")
                abis.append(
                    self._rule_package_abi(
                        package_id=package_id,
                        version=version,
                        rule_engine=rule_engine,
                        members=members,
                        dependency=dependency,
                    )
                )
            return abis
        except ArtifactPackageError:
            raise
        except (TypeError, ValueError) as exc:
            raise _invalid(
                "prepared-session rule package ABI metadata is invalid",
                cause=exc,
            ) from exc

    def _rule_package_abi(
        self,
        *,
        package_id: str,
        version: str | None,
        rule_engine: dict[str, Any],
        members: tuple[ArtifactMember, ...],
        dependency: dict[str, Any] | None = None,
    ) -> RuleAbi:
        runtime = _dict_value(rule_engine, "runtime")
        if runtime is None:
            raise _invalid("ruleEngine.runtime is required")
        language = runtime.get("language")
        if language is not None and language != "python":
            raise _invalid("ruleEngine.runtime.language must be python")
        entry_member_id = _required_string(runtime, "entryMemberId")
        timeout_ms = _timeout_ms(runtime.get("timeoutMs", DEFAULT_RULE_TIMEOUT_MS))
        network = _runtime_policy(
            runtime.get("network", DEFAULT_RULE_NETWORK),
            "ruleEngine.runtime.network",
            DEFAULT_RULE_NETWORK,
        )
        filesystem = _runtime_policy(
            runtime.get("filesystem", DEFAULT_RULE_FILESYSTEM),
            "ruleEngine.runtime.filesystem",
            DEFAULT_RULE_FILESYSTEM,
        )
        support_member_ids = _combined_support_member_ids(rule_engine, runtime)
        request_schema_member_id, result_schema_member_id = _resolve_schema_member_ids(
            rule_engine
        )

        referenced_member_ids = (
            entry_member_id,
            request_schema_member_id,
            result_schema_member_id,
            *support_member_ids,
        )
        members_by_id = {member.id: member for member in members}
        dependency_member_ids = (
            _prepared_dependency_member_ids(dependency, members)
            if dependency is not None
            else None
        )
        for member_id in referenced_member_ids:
            if member_id not in members_by_id:
                raise _invalid(f"ruleEngine references unknown member id {member_id!r}")
            if dependency_member_ids is not None and member_id not in dependency_member_ids:
                raise _invalid(
                    f"ruleEngine member id {member_id!r} is outside rule dependency"
                )

        _validate_member_purpose(members_by_id[entry_member_id], "entry")
        _validate_member_purpose(members_by_id[request_schema_member_id], "schema")
        _validate_member_purpose(members_by_id[result_schema_member_id], "schema")
        for support_member_id in support_member_ids:
            _validate_member_purpose(members_by_id[support_member_id], "support")

        return RuleAbi(
            package_id=package_id,
            version=version,
            entry_member_id=entry_member_id,
            timeout_ms=timeout_ms,
            request_schema_member_id=request_schema_member_id,
            result_schema_member_id=result_schema_member_id,
            network=network,
            filesystem=filesystem,
            support_member_ids=support_member_ids,
            controlled_paths=_string_tuple(
                rule_engine.get("controlledPaths", ()),
                "controlledPaths",
            ),
            examples_digest=_optional_string(
                rule_engine.get("examplesDigest"),
                "examplesDigest",
            ),
        )


def _required_rule_engine(capabilities: dict[str, Any]) -> dict[str, Any]:
    rule_engine = _dict_value(capabilities, "ruleEngine")
    if rule_engine is None:
        raise _invalid("rule package does not declare ruleEngine capabilities")
    return rule_engine


def _dependency_rule_engine(dependency: dict[str, Any]) -> dict[str, Any] | None:
    direct = _dict_value(dependency, "ruleEngine")
    if direct is not None:
        return direct
    capabilities = _dict_value(dependency, "capabilities")
    if capabilities is not None:
        return _dict_value(capabilities, "ruleEngine")
    abi = _dict_value(dependency, "abi")
    if abi is not None:
        return _dict_value(abi, "ruleEngine")
    return None


def _dependency_mapping(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, PackageDependency):
        return value.to_json_dict()
    return None


def _resolve_schema_member_ids(rule_engine: dict[str, Any]) -> tuple[str, str]:
    exports = _dict_value(rule_engine, "exports")
    resolve_export = _dict_value(exports, "resolve") if exports is not None else None
    if resolve_export is not None:
        return (
            _required_string(resolve_export, "requestSchemaMemberId"),
            _required_string(resolve_export, "resultSchemaMemberId"),
        )

    schemas = _dict_value(rule_engine, "schemas")
    if schemas is not None:
        return (
            _required_string(schemas, "resolveRequestMemberId"),
            _required_string(schemas, "resolveResultMemberId"),
        )

    raise _invalid("ruleEngine must declare resolve schema member ids")


def _combined_support_member_ids(
    rule_engine: dict[str, Any],
    runtime: dict[str, Any],
) -> tuple[str, ...]:
    support_ids = [
        *_string_tuple(
            runtime.get("supportMemberIds", ()),
            "ruleEngine.runtime.supportMemberIds",
        ),
        *_string_tuple(
            rule_engine.get("supportMemberIds", ()),
            "ruleEngine.supportMemberIds",
        ),
    ]
    return tuple(dict.fromkeys(support_ids))


def _prepared_dependency_member_ids(
    dependency: dict[str, Any],
    members: tuple[ArtifactMember, ...],
) -> frozenset[str]:
    owned: set[str] = set()
    members_by_path = {_normalized_member_path(member.path): member.id for member in members}

    dependency_file = dependency.get("file")
    if isinstance(dependency_file, str):
        member_id = members_by_path.get(_normalized_member_path(dependency_file))
        if member_id is not None:
            owned.add(member_id)

    dependency_members = dependency.get("members", ())
    if isinstance(dependency_members, list):
        for item in dependency_members:
            if not isinstance(item, str):
                continue
            member_id = members_by_path.get(_normalized_member_path(item))
            if member_id is not None:
                owned.add(member_id)

    if not owned:
        member_prefix = dependency.get("memberPrefix")
        if isinstance(member_prefix, str) and member_prefix.strip():
            prefix = member_prefix.strip()
            owned.update(
                member.id
                for member in members
                if member.id == prefix or member.id.startswith(f"{prefix}.")
            )

    return frozenset(owned)


def _normalized_member_path(path: str) -> str:
    return path.strip().replace("\\", "/")


def _validate_member_purpose(member: ArtifactMember, purpose: str) -> None:
    if purpose == "entry":
        if member.role != "rule-entry" or member.media_type not in ENTRY_MEDIA_TYPES:
            raise _invalid(
                f"rule entry member {member.id!r} must be a text/x-python rule-entry"
            )
        return

    if purpose == "schema":
        if member.role != "rule-schema" or member.media_type not in SCHEMA_MEDIA_TYPES:
            raise _invalid(
                f"rule schema member {member.id!r} must be a JSON rule-schema"
            )
        return

    if purpose == "support":
        if member.role not in SUPPORT_ROLES:
            raise _invalid(
                f"rule support member {member.id!r} has unsupported role {member.role!r}"
            )
        if member.role == "rule-entry" and member.media_type not in ENTRY_MEDIA_TYPES:
            raise _invalid(
                f"rule support member {member.id!r} must be text/x-python"
            )
        if member.role == "rule-doc" and not member.media_type.startswith("text/"):
            raise _invalid(f"rule support doc {member.id!r} must be text media")
        if member.role == "rule-schema" and member.media_type not in SCHEMA_MEDIA_TYPES:
            raise _invalid(f"rule support schema {member.id!r} must be JSON media")
        if member.role == "rule-package-manifest" and member.media_type != "application/json":
            raise _invalid(
                f"rule support manifest {member.id!r} must be application/json"
            )
        return

    raise AssertionError(f"unknown rule member purpose: {purpose}")


def _runtime_policy(value: Any, field_name: str, expected: str) -> str:
    if value != expected:
        raise _invalid(f"{field_name} must be {expected!r}")
    return expected


def _dict_value(source: dict[str, Any] | None, key: str) -> dict[str, Any] | None:
    if not isinstance(source, dict):
        return None
    value = source.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _invalid(f"{key} must be an object")
    return value


def _required_string(source: dict[str, Any], key: str) -> str:
    value = source.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{key} must be a non-empty string")
    return value.strip()


def _optional_string(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{field_name} must be a non-empty string when present")
    return value.strip()


def _string_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise _invalid(f"{field_name} must be a list of strings")
    paths = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise _invalid(f"{field_name} must be a list of non-empty strings")
        paths.append(item.strip())
    return tuple(paths)


def _timeout_ms(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid("ruleEngine.runtime.timeoutMs must be an integer")
    if value <= 0:
        raise _invalid("ruleEngine.runtime.timeoutMs must be positive")
    if value > MAX_RULE_TIMEOUT_MS:
        raise _invalid(
            f"ruleEngine.runtime.timeoutMs must be <= {MAX_RULE_TIMEOUT_MS}"
        )
    return value


def _invalid(detail: str, *, cause: Exception | None = None) -> ArtifactPackageError:
    metadata = {}
    if isinstance(cause, ArtifactPackageError):
        metadata["causeReason"] = cause.reason
    return ArtifactPackageError(
        reason="rule_package_abi_invalid",
        detail=detail,
        metadata=metadata,
    )
