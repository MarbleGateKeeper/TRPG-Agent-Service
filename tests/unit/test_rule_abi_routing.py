from __future__ import annotations

import importlib
import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

import pytest

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    PACKAGE_KIND,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
import trpg_service.runners.rule_tools as rule_tools_module
from trpg_service.runners.rule_tools import resolve_rule_request


CAPTURE_LIMIT = 32768
TRUNCATION_MARKER = "... [truncated]"
REQUEST_SCHEMA = {
    "type": "object",
    "required": ["kind", "bonus"],
    "properties": {
        "kind": {"type": "string"},
        "bonus": {"type": "integer"},
    },
}
RESULT_SCHEMA = {
    "type": "object",
    "required": ["total", "edits", "trace"],
    "properties": {
        "total": {"type": "integer"},
        "edits": {"type": "array"},
        "trace": {"type": "object"},
    },
}
SUCCESS_ENTRY = """
def resolve(request, state):
    bonus = request.get("bonus", 0)
    return {
        "edits": [
            {
                "op": "set",
                "path": "party.0.stats.hp",
                "value": 10 + bonus,
            }
        ],
        "trace": {
            "ruleRef": "risk-die.check",
            "trace": {
                "bonus": bonus,
                "partySize": len(state.get("party", [])),
            },
        },
        "total": 5 + bonus,
    }
"""


def _rule_abi_module():
    try:
        return importlib.import_module("trpg_service.runners.rule_abi")
    except ModuleNotFoundError as exc:
        if exc.name == "trpg_service.runners.rule_abi":
            pytest.fail(f"rule ABI module is not implemented: {exc}")
        raise


def _member(
    member_id: str,
    path: str,
    role: str,
    media_type: str,
    summary: str,
    *,
    schema: str | None = None,
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type,
        schema=schema,
        sha256="",
        size_bytes=0,
        visibility="group",
        summary=summary,
        read_priority="read-first",
    )


def _target_capabilities(
    *,
    entry_member_id: str = "rule.entry",
    request_schema_member_id: str = "rule.resolve-request-schema",
    result_schema_member_id: str = "rule.resolve-result-schema",
    timeout_ms: int = 5000,
    controlled_paths: list[str] | None = None,
    examples_digest: str | None = "sha256:examples",
    support_member_ids: list[str] | None = None,
    top_level_support_member_ids: list[str] | None = None,
) -> dict:
    rule_engine = {
        "runtime": {
            "language": "python",
            "entryMemberId": entry_member_id,
            "timeoutMs": timeout_ms,
            "network": "deny",
            "filesystem": "package-readonly",
        },
        "exports": {
            "resolve": {
                "requestSchemaMemberId": request_schema_member_id,
                "resultSchemaMemberId": result_schema_member_id,
            }
        },
        "controlledPaths": controlled_paths or ["party.*.stats.hp"],
    }
    if support_member_ids is not None:
        rule_engine["runtime"]["supportMemberIds"] = support_member_ids
    if top_level_support_member_ids is not None:
        rule_engine["supportMemberIds"] = top_level_support_member_ids
    if examples_digest is not None:
        rule_engine["examplesDigest"] = examples_digest
    return {"ruleEngine": rule_engine}


def _legacy_schema_capabilities() -> dict:
    return {
        "ruleEngine": {
            "runtime": {
                "entryMemberId": "rule.entry",
                "manifestMemberId": "rule.manifest",
                "docMemberId": "rule.doc",
            },
            "schemas": {
                "resolveRequestMemberId": "rule.resolve-request-schema",
                "resolveResultMemberId": "rule.resolve-result-schema",
            },
        }
    }


def _rule_package_spec(
    *,
    package_id: str = "risk-die",
    capabilities: dict | None = None,
    entry_source: str = SUCCESS_ENTRY,
    request_schema: dict | None = None,
    result_schema: dict | None = None,
    support_contents: dict[str, tuple[str, str]] | None = None,
) -> ArtifactPackageSpec:
    members = [
        _member(
            "rule.manifest",
            "content/rule-package.json",
            "rule-package-manifest",
            "application/json",
            "Rule package manifest.",
            schema="rule-package",
        ),
        _member(
            "rule.entry",
            "content/engine.py",
            "rule-entry",
            "text/x-python",
            "Rule engine entry.",
        ),
        _member(
            "rule.resolve-request-schema",
            "schemas/resolve-request.schema.json",
            "rule-schema",
            "application/schema+json",
            "Resolve request schema.",
        ),
        _member(
            "rule.resolve-result-schema",
            "schemas/resolve-result.schema.json",
            "rule-schema",
            "application/schema+json",
            "Resolve result schema.",
        ),
    ]
    support_contents = support_contents or {}
    for support_id, (support_path, _support_source) in support_contents.items():
        members.append(
            _member(
                support_id,
                support_path,
                "rule-entry",
                "text/x-python",
                f"Rule support member {support_id}.",
            )
        )
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind=PACKAGE_KIND,
        domain_type="rule-package",
        schema_version="1.0",
        id=package_id,
        title="Risk Die",
        stage=PackageStage(produced_by="build", handoff_to="none"),
        primary_member_id="rule.entry",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        source={"type": "unit-test"},
        capabilities=capabilities or _target_capabilities(),
        dependencies=[],
    )
    return ArtifactPackageSpec(
        manifest=manifest,
        members=members,
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        "rule.entry",
                        "rule.resolve-request-schema",
                        "rule.resolve-result-schema",
                    ]
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="rule.*", audience="group"),
                VisibilityRule(member="rule.*", audience="service"),
                VisibilityRule(member="rule.*", audience="audit"),
            ],
        ),
        provenance={"producingStage": "build"},
        member_contents={
            "rule.manifest": {"meta": {"id": package_id, "version": "1.0"}},
            "rule.entry": entry_source,
            "rule.resolve-request-schema": request_schema or REQUEST_SCHEMA,
            "rule.resolve-result-schema": result_schema or RESULT_SCHEMA,
            **{
                support_id: support_source
                for support_id, (_support_path, support_source) in support_contents.items()
            },
        },
    )


def _write_rule_package(
    root: Path,
    *,
    package_id: str = "risk-die",
    capabilities: dict | None = None,
    entry_source: str = SUCCESS_ENTRY,
    request_schema: dict | None = None,
    result_schema: dict | None = None,
    support_contents: dict[str, tuple[str, str]] | None = None,
) -> Path:
    spec = _rule_package_spec(
        package_id=package_id,
        capabilities=capabilities,
        entry_source=entry_source,
        request_schema=request_schema,
        result_schema=result_schema,
        support_contents=support_contents,
    )
    return ArtifactPackageWriter(root).write(
        spec,
        file_name=f"{package_id}.artifact-package.zip",
    ).path


def _load_single_abi(package_path: Path):
    abis = _rule_abi_module().load_rule_abis_from_package(package_path)
    assert len(abis) == 1
    return abis[0]


def _resolve_request(package_id: str = "risk-die") -> dict:
    return {
        "id": "req1",
        "package": package_id,
        "request": {"kind": "check", "bonus": 2},
        "state": {"party": [{"id": "pc1"}]},
    }


def _with_tampered_member_path(
    source_path: Path,
    target_path: Path,
    *,
    member_id: str,
    path: str,
) -> Path:
    with ZipFile(source_path, "r") as source, ZipFile(target_path, "w") as target:
        members_doc = json.loads(source.read("members.json").decode("utf-8"))
        for member in members_doc["members"]:
            if member["id"] == member_id:
                member["path"] = path
        for name in source.namelist():
            if name == "members.json":
                target.writestr(name, json.dumps(members_doc))
            else:
                target.writestr(name, source.read(name))
    return target_path


def test_rule_abi_loads_from_artifact_package_capabilities(tmp_path):
    package = _write_rule_package(
        tmp_path / "target",
        capabilities=_target_capabilities(
            timeout_ms=1234,
            support_member_ids=["rule.support.helper"],
        ),
        support_contents={
            "rule.support.helper": ("content/helper.py", "HELPER_BONUS = 40\n")
        },
    )

    abi = _load_single_abi(package)

    assert abi.package_id == "risk-die"
    assert abi.entry_member_id == "rule.entry"
    assert abi.timeout_ms == 1234
    assert abi.request_schema_member_id == "rule.resolve-request-schema"
    assert abi.result_schema_member_id == "rule.resolve-result-schema"
    assert abi.support_member_ids == ("rule.support.helper",)
    assert abi.controlled_paths == ("party.*.stats.hp",)
    assert abi.examples_digest == "sha256:examples"

    legacy_shape_package = _write_rule_package(
        tmp_path / "legacy",
        capabilities=_legacy_schema_capabilities(),
    )

    legacy_abi = _load_single_abi(legacy_shape_package)

    assert legacy_abi.timeout_ms == 5000
    assert legacy_abi.request_schema_member_id == "rule.resolve-request-schema"
    assert legacy_abi.result_schema_member_id == "rule.resolve-result-schema"


def test_rule_abi_rejects_missing_export_schema_member(tmp_path):
    package = _write_rule_package(
        tmp_path,
        capabilities=_target_capabilities(
            result_schema_member_id="rule.missing-result-schema"
        ),
    )

    with pytest.raises(ArtifactPackageError) as error:
        _rule_abi_module().load_rule_abis_from_package(package)

    assert error.value.reason == "rule_package_abi_invalid"


def test_rule_abi_rejects_missing_support_member(tmp_path):
    package = _write_rule_package(
        tmp_path,
        capabilities=_target_capabilities(
            support_member_ids=["rule.support.missing"]
        ),
    )

    with pytest.raises(ArtifactPackageError) as error:
        _rule_abi_module().load_rule_abis_from_package(package)

    assert error.value.reason == "rule_package_abi_invalid"


def test_rule_abi_rejects_unsafe_entry_member_path(tmp_path):
    safe_package = _write_rule_package(tmp_path / "safe")
    unsafe_package = _with_tampered_member_path(
        safe_package,
        tmp_path / "unsafe.artifact-package.zip",
        member_id="rule.entry",
        path="../engine.py",
    )

    with pytest.raises(ArtifactPackageError) as error:
        _rule_abi_module().load_rule_abis_from_package(unsafe_package)

    assert error.value.reason == "rule_package_abi_invalid"


def test_resolve_rule_executes_v1_rule_package_entry(tmp_path):
    package = _write_rule_package(tmp_path)

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "ok"
    assert result["requestId"] == "req1"
    assert result["package"] == "risk-die"
    assert result["result"]["total"] == 7
    assert result["result"]["edits"] == [
        {"op": "set", "path": "party.0.stats.hp", "value": 12}
    ]
    assert result["result"]["trace"] == {
        "ruleRef": "risk-die.check",
        "trace": {"bonus": 2, "partySize": 1},
    }


def test_resolve_rule_bounds_v1_execution_error_output(tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
import sys

def resolve(request, state):
    print("O" * 70000)
    sys.stderr.write("E" * 70000)
    raise RuntimeError("boom")
""",
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_execution_error"
    assert len(result["error"]) <= CAPTURE_LIMIT + len(TRUNCATION_MARKER)
    assert TRUNCATION_MARKER in result["error"]


def test_resolve_rule_v1_uses_live_bounded_output_capture(monkeypatch, tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
import sys

def resolve(request, state):
    sys.stderr.write("E" * 70000)
    raise RuntimeError("boom")
""",
    )

    def fail_if_run_is_used(*_args, **_kwargs):
        pytest.fail("v1 rule execution must not use subprocess.run capture")

    monkeypatch.setattr(rule_tools_module.subprocess, "run", fail_if_run_is_used)

    result = rule_tools_module.resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_execution_error"
    assert len(result["error"]) <= CAPTURE_LIMIT + len(TRUNCATION_MARKER)
    assert TRUNCATION_MARKER in result["error"]


def test_resolve_rule_round_trips_non_ascii_via_utf8_protocol(tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
def resolve(request, state):
    return {
        "edits": [],
        "trace": {"ruleRef": "risk-die.unicode", "trace": {"kind": request["kind"]}},
        "total": request["bonus"],
        "echo": request["kind"],
    }
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace", "echo"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
                "echo": {"type": "string"},
            },
        },
    )
    request = _resolve_request()
    request["request"] = {"kind": "测试", "bonus": 2}

    result = resolve_rule_request([package], request)

    assert result["status"] == "ok"
    assert result["result"]["echo"] == "测试"
    assert result["result"]["trace"]["trace"]["kind"] == "测试"


def test_rule_resolve_script_declares_utf8_binary_protocol():
    script = rule_tools_module._RULE_RESOLVE_SCRIPT

    assert 'sys.stdin.buffer.read().decode("utf-8")' in script
    assert "sys.stdout.buffer.write" in script
    assert '.encode("utf-8")' in script


def test_resolve_rule_rejects_request_payload_schema_failure(tmp_path):
    package = _write_rule_package(tmp_path)
    request = _resolve_request()
    request["request"] = {"kind": "check", "bonus": "two"}

    result = resolve_rule_request([package], request)

    assert result["status"] == "rule_request_schema_invalid"


def test_resolve_rule_rejects_unsupported_request_schema_type(tmp_path):
    package = _write_rule_package(
        tmp_path,
        request_schema={"type": "objectish"},
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_request_schema_invalid"


def test_resolve_rule_rejects_malformed_request_schema_required(tmp_path):
    package = _write_rule_package(
        tmp_path,
        request_schema={
            "type": "object",
            "required": "kind",
            "properties": {"kind": {"type": "string"}},
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_request_schema_invalid"


def test_resolve_rule_rejects_malformed_result_schema_property_type_without_edits(
    tmp_path,
):
    package = _write_rule_package(
        tmp_path,
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "int64"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_result_schema_invalid"
    assert "result" not in result
    assert "edits" not in result


def test_resolve_rule_rejects_malformed_result_schema_items_without_edits(
    tmp_path,
):
    package = _write_rule_package(
        tmp_path,
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {
                    "type": "array",
                    "items": {"type": "objectish"},
                },
                "trace": {"type": "object"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_result_schema_invalid"
    assert "result" not in result
    assert "edits" not in result


def test_resolve_rule_rejects_request_schema_items_on_non_array(tmp_path):
    package = _write_rule_package(
        tmp_path,
        request_schema={
            "type": "object",
            "required": ["kind", "bonus"],
            "properties": {
                "kind": {"type": "string", "items": {"type": "string"}},
                "bonus": {"type": "integer"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_request_schema_invalid"


def test_resolve_rule_executes_with_declared_support_member(tmp_path):
    package = _write_rule_package(
        tmp_path,
        capabilities=_target_capabilities(
            support_member_ids=["rule.support.helper"]
        ),
        entry_source="""
from helper import helper_total

def resolve(request, state):
    return {
        "edits": [],
        "trace": {"ruleRef": "risk-die.helper", "trace": {"bonus": request.get("bonus")}},
        "total": helper_total(request.get("bonus", 0)),
    }
""",
        support_contents={
            "rule.support.helper": (
                "content/helper.py",
                "def helper_total(bonus):\n    return 40 + bonus\n",
            )
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "ok"
    assert result["result"]["total"] == 42


def test_resolve_rule_does_not_extract_undeclared_support_members(tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
from helper import helper_total

def resolve(request, state):
    return {"edits": [], "trace": {}, "total": helper_total(request.get("bonus", 0))}
""",
        support_contents={
            "rule.support.helper": (
                "content/helper.py",
                "def helper_total(bonus):\n    return 40 + bonus\n",
            )
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_execution_error"


def test_resolve_rule_rejects_result_schema_failure_without_edits(tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
def resolve(request, state):
    return {
        "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 12}],
        "trace": {"ruleRef": "risk-die.check", "trace": {"bonus": request.get("bonus")}},
        "total": "seven",
    }
""",
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_result_schema_invalid"
    assert "result" not in result
    assert "edits" not in result


def test_resolve_rule_timeout_fails_closed(tmp_path):
    package = _write_rule_package(
        tmp_path,
        capabilities=_target_capabilities(timeout_ms=100),
        entry_source="""
import time

def resolve(request, state):
    time.sleep(2)
    return {"edits": [], "trace": {}, "total": 7}
""",
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_execution_timeout"
