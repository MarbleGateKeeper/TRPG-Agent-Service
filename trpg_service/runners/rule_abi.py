from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifact_packages.models import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
)


DEFAULT_RULE_TIMEOUT_MS = 5000
MAX_RULE_TIMEOUT_MS = 30000


@dataclass(frozen=True)
class RuleAbi:
    package_id: str
    version: str | None
    entry_member_id: str
    timeout_ms: int
    request_schema_member_id: str
    result_schema_member_id: str
    support_member_ids: tuple[str, ...] = ()
    controlled_paths: tuple[str, ...] = ()
    examples_digest: str | None = None


def load_rule_abis_from_package(path: str | Path) -> list[RuleAbi]:
    return RuleAbiLoader().load(path)


class RuleAbiLoader:
    def load(self, path: str | Path) -> list[RuleAbi]:
        reader = ArtifactPackageReader(path)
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
            for dependency in manifest.dependencies:
                if not isinstance(dependency, dict):
                    continue
                if dependency.get("role") != "rule-engine":
                    continue
                rule_engine = _dependency_rule_engine(dependency)
                if rule_engine is None:
                    continue
                package_id = _required_string(dependency, "package")
                version = _optional_string(dependency.get("version"))
                abis.append(
                    self._rule_package_abi(
                        package_id=package_id,
                        version=version,
                        rule_engine=rule_engine,
                        members=members,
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
    ) -> RuleAbi:
        runtime = _dict_value(rule_engine, "runtime")
        if runtime is None:
            raise _invalid("ruleEngine.runtime is required")
        language = runtime.get("language")
        if language is not None and language != "python":
            raise _invalid("ruleEngine.runtime.language must be python")
        entry_member_id = _required_string(runtime, "entryMemberId")
        timeout_ms = _timeout_ms(runtime.get("timeoutMs", DEFAULT_RULE_TIMEOUT_MS))
        support_member_ids = _combined_support_member_ids(rule_engine, runtime)
        request_schema_member_id, result_schema_member_id = _resolve_schema_member_ids(
            rule_engine
        )

        member_ids = {member.id for member in members}
        for member_id in (
            entry_member_id,
            request_schema_member_id,
            result_schema_member_id,
            *support_member_ids,
        ):
            if member_id not in member_ids:
                raise _invalid(f"ruleEngine references unknown member id {member_id!r}")

        return RuleAbi(
            package_id=package_id,
            version=version,
            entry_member_id=entry_member_id,
            timeout_ms=timeout_ms,
            request_schema_member_id=request_schema_member_id,
            result_schema_member_id=result_schema_member_id,
            support_member_ids=support_member_ids,
            controlled_paths=_string_tuple(
                rule_engine.get("controlledPaths", ()),
                "controlledPaths",
            ),
            examples_digest=_optional_string(rule_engine.get("examplesDigest")),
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


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _invalid("examplesDigest must be a non-empty string when present")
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
