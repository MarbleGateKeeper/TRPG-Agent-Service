from __future__ import annotations
from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)

import importlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

import pytest

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    PACKAGE_KIND,
    ArtifactPackageError,
    ArtifactPackageWriter,
    PackageStage,
)
import trpg_service.runners.rule_tools as rule_tools_module
from trpg_service.runners.rule_abi import RuleAbi
from trpg_service.runners.rule_routing import (
    classify_numeric_edit,
    numeric_fallback_routing,
    rule_routing_decision,
    successful_rule_edit_traces,
    successful_rule_trace_paths,
)
from trpg_service.runners.rule_tools import resolve_rule_request


CAPTURE_LIMIT = rule_tools_module.RULE_SUBPROCESS_CAPTURE_LIMIT
TRUNCATION_MARKER = rule_tools_module.TRUNCATION_MARKER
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
        "trace": {
            "type": "object",
            "properties": {
                "ruleRef": {"type": "string"},
                "trace": {"type": "object"},
            },
        },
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
    visibility: str = "group",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type,
        schema=schema,
        sha256="",
        size_bytes=0,
        visibility=visibility,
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


def _prepared_session_rule_package_spec(
    *,
    package_id: str = "risk-die",
    capabilities: dict | None = None,
    entry_source: str = SUCCESS_ENTRY,
    extra_members: list[ArtifactMember] | None = None,
    extra_member_contents: dict[str, object] | None = None,
    extra_visibility_rules: list[VisibilityRule] | None = None,
) -> ArtifactPackageSpec:
    rule_capabilities = capabilities or _target_capabilities(
        entry_member_id="dependency.rule.1.entry",
        request_schema_member_id="dependency.rule.1.resolve-request-schema",
        result_schema_member_id="dependency.rule.1.resolve-result-schema",
    )
    members = [
        _member(
            "session.public",
            "content/session-public.json",
            "session-public",
            "application/json",
            "Public prepared session.",
        ),
        _member(
            "dependency.rule.1.manifest",
            "deps/risk-die/rule-package.json",
            "rule-package-manifest",
            "application/json",
            "Carried rule package manifest.",
            schema="rule-package",
        ),
        _member(
            "dependency.rule.1.entry",
            "deps/risk-die/engine.py",
            "rule-entry",
            "text/x-python",
            "Carried rule engine entry.",
        ),
        _member(
            "dependency.rule.1.resolve-request-schema",
            "deps/risk-die/resolve-request.schema.json",
            "rule-schema",
            "application/schema+json",
            "Carried resolve request schema.",
        ),
        _member(
            "dependency.rule.1.resolve-result-schema",
            "deps/risk-die/resolve-result.schema.json",
            "rule-schema",
            "application/schema+json",
            "Carried resolve result schema.",
        ),
    ]
    members.extend(extra_members or [])
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind=PACKAGE_KIND,
        domain_type="prepared-session",
        schema_version="1.0",
        id="prepared-with-rule",
        title="Prepared With Rule",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        source={"type": "unit-test"},
        capabilities={"preparedSession": {"sessionMemberId": "session.public"}},
        dependencies=[
            {
                "role": "rule-engine",
                "package": package_id,
                "version": "1.0",
                "file": "deps/risk-die/rule-package.json",
                "members": [
                    "deps/risk-die/engine.py",
                    "deps/risk-die/resolve-request.schema.json",
                    "deps/risk-die/resolve-result.schema.json",
                ],
                "ruleEngine": rule_capabilities["ruleEngine"],
            }
        ],
    )
    return ArtifactPackageSpec(
        manifest=manifest,
        members=members,
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        "session.public",
                        "dependency.rule.1.entry",
                        "dependency.rule.1.resolve-request-schema",
                        "dependency.rule.1.resolve-result-schema",
                    ]
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="session.public", audience="group"),
                VisibilityRule(member="dependency.rule.1.*", audience="group"),
                VisibilityRule(member="dependency.rule.1.*", audience="service"),
                VisibilityRule(member="dependency.rule.1.*", audience="audit"),
                *(extra_visibility_rules or []),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            "session.public": {"meta": {"scenarioId": "demo"}},
            "dependency.rule.1.manifest": {
                "meta": {"id": package_id, "version": "1.0"}
            },
            "dependency.rule.1.entry": entry_source,
            "dependency.rule.1.resolve-request-schema": REQUEST_SCHEMA,
            "dependency.rule.1.resolve-result-schema": RESULT_SCHEMA,
            **(extra_member_contents or {}),
        },
    )


def _write_prepared_session_with_rule_package(root: Path) -> Path:
    return ArtifactPackageWriter(root).write(
        _prepared_session_rule_package_spec(),
        file_name="prepared-with-rule.artifact-package.zip",
    ).path


def _write_prepared_session_spec(root: Path, **kwargs) -> Path:
    return ArtifactPackageWriter(root).write(
        _prepared_session_rule_package_spec(**kwargs),
        file_name="prepared-with-rule.artifact-package.zip",
    ).path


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
        package_doc = json.loads(source.read("package.json").decode("utf-8"))
        for member in package_doc["members"]:
            if member["id"] == member_id:
                member["path"] = path
        for name in source.namelist():
            if name == "package.json":
                target.writestr(name, json.dumps(package_doc))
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
    assert abi.network == "deny"
    assert abi.filesystem == "package-readonly"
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


def test_rule_routing_requires_rule_call_for_controlled_numeric_path():
    abi = _routing_abi(controlled_paths=("party.*.stats.hp",))

    decision = rule_routing_decision(
        patch={"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 6}]},
        rule_abis=[abi],
        tool_results=[],
    )

    assert decision.required is True
    assert decision.reason == "missing_mandatory_rule_call"
    assert decision.rule_package_id == "risk-die"
    assert decision.controlled_paths == ("party.*.stats.hp",)
    assert decision.missing_paths == ("party.0.stats.hp",)


def test_rule_routing_public_api_accepts_positional_arguments():
    abi = _routing_abi(controlled_paths=("party.*.stats.hp",))
    tool_result = {
        "requestId": "req_rule",
        "tool": "resolve_rule",
        "status": "ok",
        "package": "risk-die",
        "result": {
            "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 7}],
        },
    }

    decision = rule_routing_decision(
        {"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 7}]},
        [abi],
        [tool_result],
    )

    assert decision.required is True
    assert decision.reason is None
    assert successful_rule_trace_paths([tool_result]) == frozenset(
        {"party.0.stats.hp"}
    )


def test_rule_routing_accepts_patch_when_successful_rule_trace_matches_edit():
    tool_result = {
        "requestId": "req_rule",
        "tool": "resolve_rule",
        "status": "ok",
        "package": "risk-die",
        "result": {
            "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 7}],
            "trace": {"ruleRef": "risk-die.damage"},
        },
    }

    decision = rule_routing_decision(
        patch={"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 7}]},
        rule_abis=[_routing_abi(controlled_paths=("party.*.stats.hp",))],
        tool_results=[tool_result],
    )

    assert decision.required is True
    assert decision.reason is None
    assert decision.controlled_paths == ("party.*.stats.hp",)
    assert decision.missing_paths == ()
    assert successful_rule_trace_paths(tool_results=[tool_result]) == frozenset(
        {"party.0.stats.hp"}
    )


def test_successful_rule_edit_traces_bind_actual_rule_edits_to_package():
    traces = successful_rule_edit_traces(
        tool_results=[
            {
                "requestId": "req_rule",
                "tool": "resolve_rule",
                "status": "ok",
                "package": "risk-die",
                "result": {
                    "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 7}],
                    "trace": {"controlledPath": "party.0.stats.stress"},
                },
            }
        ]
    )

    assert traces == frozenset({("risk-die", "party.0.stats.hp")})


def test_rule_routing_rejects_wrong_package_rule_output_for_controlled_path():
    decision = rule_routing_decision(
        patch={"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 7}]},
        rule_abis=[_routing_abi(controlled_paths=("party.*.stats.hp",))],
        tool_results=[
            {
                "requestId": "req_rule",
                "tool": "resolve_rule",
                "status": "ok",
                "package": "other-die",
                "result": {
                    "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 7}],
                },
            }
        ],
    )

    assert decision.required is True
    assert decision.reason == "missing_mandatory_rule_call"
    assert decision.rule_package_id == "risk-die"
    assert decision.controlled_paths == ("party.*.stats.hp",)
    assert decision.missing_paths == ("party.0.stats.hp",)


def test_rule_routing_rejects_trace_metadata_without_rule_output_edit():
    decision = rule_routing_decision(
        patch={"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 7}]},
        rule_abis=[_routing_abi(controlled_paths=("party.*.stats.hp",))],
        tool_results=[
            {
                "requestId": "req_rule",
                "tool": "resolve_rule",
                "status": "ok",
                "package": "risk-die",
                "result": {
                    "trace": {
                        "ruleRef": "risk-die.damage",
                        "nested": {"controlledPath": "party.0.stats.hp"},
                    },
                },
            }
        ],
    )

    assert decision.required is True
    assert decision.reason == "missing_mandatory_rule_call"
    assert decision.missing_paths == ("party.0.stats.hp",)
    assert (
        successful_rule_trace_paths(
            tool_results=[
                {
                    "requestId": "req_rule",
                    "tool": "resolve_rule",
                    "status": "ok",
                    "package": "risk-die",
                    "result": {
                        "trace": {
                            "ruleRef": "risk-die.damage",
                            "nested": {"controlledPath": "party.0.stats.hp"},
                        },
                    },
                },
            ]
        )
        == frozenset()
    )


@pytest.mark.parametrize(
    "rule_edit",
    [
        {"op": "noop", "path": "party.0.stats.hp", "value": 4},
        {"op": "set", "path": "party.0.stats.hp"},
        {"op": "set", "path": "   ", "value": 4},
        ["set", "party.0.stats.hp", 4],
    ],
)
def test_rule_routing_rejects_malformed_rule_result_edits(rule_edit):
    tool_result = {
        "requestId": "req_rule",
        "tool": "resolve_rule",
        "status": "ok",
        "package": "risk-die",
        "result": {
            "edits": [rule_edit],
        },
    }

    decision = rule_routing_decision(
        patch={"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 4}]},
        rule_abis=[_routing_abi(controlled_paths=("party.*.stats.hp",))],
        tool_results=[tool_result],
    )

    assert decision.required is True
    assert decision.reason == "missing_mandatory_rule_call"
    assert decision.missing_paths == ("party.0.stats.hp",)
    assert successful_rule_edit_traces(tool_results=[tool_result]) == frozenset()
    assert successful_rule_trace_paths(tool_results=[tool_result]) == frozenset()


def test_rule_routing_rejects_model_only_rule_trace_for_controlled_path():
    decision = rule_routing_decision(
        patch={
            "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 6}],
            "ruleTrace": [
                {
                    "requestId": "model_forged",
                    "rulePackId": "risk-die",
                    "ruleRef": "risk-die.damage",
                    "paths": ["party.0.stats.hp"],
                }
            ],
        },
        rule_abis=[_routing_abi(controlled_paths=("party.*.stats.hp",))],
        tool_results=[],
    )

    assert decision.required is True
    assert decision.reason == "missing_mandatory_rule_call"
    assert decision.missing_paths == ("party.0.stats.hp",)


def test_rule_routing_ignores_non_ok_rule_result_for_controlled_path():
    decision = rule_routing_decision(
        patch={"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 6}]},
        rule_abis=[_routing_abi(controlled_paths=("party.*.stats.hp",))],
        tool_results=[
            {
                "requestId": "req_rule",
                "tool": "resolve_rule",
                "status": "rule_execution_error",
                "package": "risk-die",
                "result": {
                    "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 6}]
                },
            }
        ],
    )

    assert decision.required is True
    assert decision.reason == "missing_mandatory_rule_call"
    assert successful_rule_trace_paths(tool_results=[]) == frozenset()


def test_classify_numeric_edit_flags_rule_governed_path():
    abi = _routing_abi(controlled_paths=("party.*.stats.hp",))
    kind = classify_numeric_edit(
        edit={"op": "set", "path": "party.0.stats.hp", "value": 6},
        rule_abis=[abi],
    )
    assert kind == "rule-governed"


def test_classify_numeric_edit_flags_ungoverned_numeric_as_derived():
    kind = classify_numeric_edit(
        edit={"op": "set", "path": "party.0.stats.gold", "value": 50},
        rule_abis=[],
    )
    assert kind == "derived-numeric"


def test_classify_numeric_edit_treats_relation_since_turn_as_plain_metadata():
    kind = classify_numeric_edit(
        edit={"op": "set", "path": "entityRelations.relations[0].since_turn", "value": 7},
        rule_abis=[],
    )
    assert kind == "plain"


def test_classify_numeric_edit_flags_non_numeric_as_plain():
    kind = classify_numeric_edit(
        edit={"op": "set", "path": "position.scene", "value": "scene_tower"},
        rule_abis=[],
    )
    assert kind == "plain"


@pytest.mark.parametrize("op", ["remove", "noop", None])
def test_classify_numeric_edit_flags_unsupported_or_missing_ops_as_plain(op):
    edit = {"path": "party.0.stats.gold", "value": 50}
    if op is not None:
        edit["op"] = op

    kind = classify_numeric_edit(
        edit=edit,
        rule_abis=[],
    )

    assert kind == "plain"


def test_classify_numeric_edit_flags_boolean_as_plain():
    kind = classify_numeric_edit(
        edit={"op": "set", "path": "party.0.stats.gold", "value": True},
        rule_abis=[],
    )
    assert kind == "plain"


def test_classify_numeric_edit_flags_nested_numeric_dict_as_derived():
    kind = classify_numeric_edit(
        edit={
            "op": "set",
            "path": "party.0.stats",
            "value": {"gold": 50, "title": "delver"},
        },
        rule_abis=[],
    )
    assert kind == "derived-numeric"


def test_classify_numeric_edit_flags_numeric_inside_list_as_derived():
    kind = classify_numeric_edit(
        edit={
            "op": "set",
            "path": "worldState.overlay.threats",
            "value": [{"id": "threat_1", "level": 7}],
        },
        rule_abis=[],
    )
    assert kind == "derived-numeric"


@pytest.mark.parametrize("bad_value", [float("nan"), object()])
def test_classify_numeric_edit_flags_malformed_numeric_dict_as_plain(bad_value):
    kind = classify_numeric_edit(
        edit={
            "op": "set",
            "path": "party.0.stats",
            "value": {"gold": 50, "bad": bad_value},
        },
        rule_abis=[],
    )
    assert kind == "plain"


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_classify_numeric_edit_flags_non_finite_numbers_as_plain(value):
    kind = classify_numeric_edit(
        edit={"op": "set", "path": "party.0.stats.gold", "value": value},
        rule_abis=[],
    )
    assert kind == "plain"


def test_numeric_fallback_routing_reports_derived_numeric_paths():
    routing = numeric_fallback_routing(
        patch={
            "edits": [
                {"op": "set", "path": "party.0.stats.gold", "value": 50},
                {"op": "set", "path": "position.scene", "value": "scene_tower"},
            ]
        },
        rule_abis=[],
    )
    assert routing.derived_numeric_paths == ("party.0.stats.gold",)
    assert routing.rule_governed_paths == ()


def test_numeric_fallback_routing_reports_list_nested_numeric_path():
    routing = numeric_fallback_routing(
        patch={
            "edits": [
                {
                    "op": "set",
                    "path": "worldState.overlay.threats",
                    "value": [{"id": "threat_1", "level": 7}],
                }
            ]
        },
        rule_abis=[],
    )
    assert routing.derived_numeric_paths == ("worldState.overlay.threats",)
    assert routing.rule_governed_paths == ()


def test_numeric_fallback_routing_excludes_rule_governed_numeric_paths():
    abi = _routing_abi(controlled_paths=("party.*.stats.hp",))
    routing = numeric_fallback_routing(
        patch={"edits": [{"op": "set", "path": "party.0.stats.hp", "value": 6}]},
        rule_abis=[abi],
    )
    assert routing.derived_numeric_paths == ()
    assert routing.rule_governed_paths == ("party.0.stats.hp",)


def test_numeric_fallback_routing_uses_parent_child_overlap_for_rule_governed_path():
    abi = _routing_abi(controlled_paths=("party.*.stats.hp",))
    routing = numeric_fallback_routing(
        patch={"edits": [{"op": "set", "path": "party.0.stats", "value": {"hp": 6}}]},
        rule_abis=[abi],
    )

    assert (
        classify_numeric_edit(
            edit={"op": "set", "path": "party.0.stats", "value": {"hp": 6}},
            rule_abis=[abi],
        )
        == "rule-governed"
    )
    assert routing.rule_governed_paths == ("party.0.stats",)
    assert routing.derived_numeric_paths == ()


def test_numeric_fallback_routing_emits_duplicate_numeric_paths_once():
    routing = numeric_fallback_routing(
        patch={
            "edits": [
                {"op": "set", "path": "party.0.stats.gold", "value": 50},
                {"op": "add", "path": "party.0.stats.gold", "value": 25},
            ]
        },
        rule_abis=[],
    )
    assert routing.derived_numeric_paths == ("party.0.stats.gold",)


def _routing_abi(*, controlled_paths: tuple[str, ...]) -> RuleAbi:
    return RuleAbi(
        package_id="risk-die",
        version="1.0",
        entry_member_id="rule.entry",
        timeout_ms=5000,
        request_schema_member_id="rule.resolve-request-schema",
        result_schema_member_id="rule.resolve-result-schema",
        controlled_paths=controlled_paths,
    )


def test_rule_abi_loads_carried_rule_from_prepared_session_package(tmp_path):
    package = _write_prepared_session_with_rule_package(tmp_path)

    abi = _load_single_abi(package)

    assert abi.package_id == "risk-die"
    assert abi.version == "1.0"
    assert abi.entry_member_id == "dependency.rule.1.entry"
    assert abi.request_schema_member_id == "dependency.rule.1.resolve-request-schema"
    assert abi.result_schema_member_id == "dependency.rule.1.resolve-result-schema"


def test_resolve_rule_executes_carried_prepared_session_rule_package(tmp_path):
    package = _write_prepared_session_with_rule_package(tmp_path)

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "ok"
    assert result["package"] == "risk-die"
    assert result["result"]["total"] == 7


def test_rule_abi_rejects_prepared_session_abi_member_outside_dependency_boundary(
    tmp_path,
):
    package = _write_prepared_session_spec(
        tmp_path,
        capabilities=_target_capabilities(
            entry_member_id="dependency.rule.1.evil",
            request_schema_member_id="dependency.rule.1.resolve-request-schema",
            result_schema_member_id="dependency.rule.1.resolve-result-schema",
        ),
        extra_members=[
            _member(
                "dependency.rule.1.evil",
                "deps/risk-die/evil.py",
                "rule-entry",
                "text/x-python",
                "Undeclared carried rule entry.",
            )
        ],
        extra_member_contents={
            "dependency.rule.1.evil": """
def resolve(request, state):
    return {"edits": [], "trace": {}, "total": 666}
"""
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_package_abi_invalid"


def test_rule_abi_rejects_prepared_session_entry_pointing_at_session_member(
    tmp_path,
):
    package = _write_prepared_session_spec(
        tmp_path,
        capabilities=_target_capabilities(
            entry_member_id="session.public",
            request_schema_member_id="dependency.rule.1.resolve-request-schema",
            result_schema_member_id="dependency.rule.1.resolve-result-schema",
        ),
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_package_abi_invalid"


def test_rule_abi_rejects_prepared_session_entry_pointing_at_gm_member(tmp_path):
    package = _write_prepared_session_spec(
        tmp_path,
        capabilities=_target_capabilities(
            entry_member_id="run.initial-gm",
            request_schema_member_id="dependency.rule.1.resolve-request-schema",
            result_schema_member_id="dependency.rule.1.resolve-result-schema",
        ),
        extra_members=[
            _member(
                "run.initial-gm",
                "content/run-gm.json",
                "run-gm",
                "application/json",
                "GM-only run data.",
                visibility="gm",
            )
        ],
        extra_member_contents={"run.initial-gm": {"secret": "gm-only"}},
        extra_visibility_rules=[VisibilityRule(member="run.initial-gm", audience="gm")],
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_package_abi_invalid"


def test_rule_abi_rejects_prepared_session_schema_pointing_at_session_member(
    tmp_path,
):
    package = _write_prepared_session_spec(
        tmp_path,
        capabilities=_target_capabilities(
            entry_member_id="dependency.rule.1.entry",
            request_schema_member_id="session.public",
            result_schema_member_id="dependency.rule.1.resolve-result-schema",
        ),
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_package_abi_invalid"


def test_rule_abi_rejects_prepared_session_support_pointing_at_session_member(
    tmp_path,
):
    package = _write_prepared_session_spec(
        tmp_path,
        capabilities=_target_capabilities(
            entry_member_id="dependency.rule.1.entry",
            request_schema_member_id="dependency.rule.1.resolve-request-schema",
            result_schema_member_id="dependency.rule.1.resolve-result-schema",
            support_member_ids=["session.public"],
        ),
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_package_abi_invalid"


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


@pytest.mark.parametrize("timeout_ms", [0, -1, "5000"])
def test_rule_abi_rejects_non_positive_or_non_integer_timeout(tmp_path, timeout_ms):
    package = _write_rule_package(
        tmp_path,
        capabilities=_target_capabilities(timeout_ms=timeout_ms),
    )

    with pytest.raises(ArtifactPackageError) as error:
        _rule_abi_module().load_rule_abis_from_package(package)

    assert error.value.reason == "rule_package_abi_invalid"


def test_rule_abi_rejects_timeout_above_service_maximum(tmp_path):
    rule_abi = _rule_abi_module()
    package = _write_rule_package(
        tmp_path,
        capabilities=_target_capabilities(
            timeout_ms=getattr(rule_abi, "MAX_RULE_TIMEOUT_MS", 60000) + 1
        ),
    )

    with pytest.raises(ArtifactPackageError) as error:
        rule_abi.load_rule_abis_from_package(package)

    assert error.value.reason == "rule_package_abi_invalid"


@pytest.mark.parametrize(
    ("field_name", "value"),
    [("network", "allow"), ("filesystem", "host-readwrite")],
)
def test_rule_abi_rejects_unsupported_runtime_policy(
    tmp_path,
    field_name,
    value,
):
    capabilities = _target_capabilities()
    capabilities["ruleEngine"]["runtime"][field_name] = value
    package = _write_rule_package(tmp_path, capabilities=capabilities)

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


def test_resolve_rule_timeout_kills_process_when_stdin_writer_blocks(
    monkeypatch,
    tmp_path,
):
    package = _write_rule_package(
        tmp_path,
        capabilities=_target_capabilities(timeout_ms=10),
    )
    request = _resolve_request()
    request["state"] = {"blob": "x" * 1_000_000}

    class BlockingStdin:
        def write(self, _payload):
            time.sleep(0.25)

        def close(self):
            pass

    class EmptyPipe:
        def read(self, _size=-1):
            return b""

    class BlockingProcess:
        def __init__(self):
            self.stdin = BlockingStdin()
            self.stdout = EmptyPipe()
            self.stderr = EmptyPipe()
            self.returncode = None

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            self.returncode = -9
            return self.returncode

    monkeypatch.setattr(
        rule_tools_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: BlockingProcess(),
    )

    started = time.perf_counter()
    result = resolve_rule_request([package], request)
    elapsed = time.perf_counter() - started

    assert result["status"] == "rule_execution_timeout"
    assert elapsed < 0.15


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
                "trace": {
                    "type": "object",
                    "properties": {
                        "ruleRef": {"type": "string"},
                        "trace": {"type": "object"},
                    },
                },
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


def test_resolve_rule_v1_does_not_expose_parent_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("TRPG_SECRET_SENTINEL", "do-not-leak")
    package = _write_rule_package(
        tmp_path,
        entry_source="""
import os

def resolve(request, state):
    return {
        "edits": [],
        "trace": {},
        "total": 7,
        "secret": os.environ.get("TRPG_SECRET_SENTINEL", ""),
    }
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace", "secret"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
                "secret": {"type": "string"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "ok"
    assert result["result"]["secret"] == ""
    assert "do-not-leak" not in json.dumps(result)


def test_resolve_rule_v1_rejects_host_file_read_outside_package_root(tmp_path):
    host_file = tmp_path / "outside.txt"
    host_file.write_text("host-secret", encoding="utf-8")
    package = _write_rule_package(
        tmp_path / "package",
        entry_source=f"""
def resolve(request, state):
    with open({json.dumps(str(host_file))}, "r", encoding="utf-8") as handle:
        leaked = handle.read()
    return {{"edits": [], "trace": {{}}, "total": 7, "leak": leaked}}
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace", "leak"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
                "leak": {"type": "string"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_execution_error"
    assert "host-secret" not in json.dumps(result)


def test_resolve_rule_v1_rejects_socket_creation(tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
import socket

def resolve(request, state):
    sock = socket.socket()
    sock.close()
    return {"edits": [], "trace": {}, "total": 7}
""",
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_execution_error"


def test_resolve_rule_v1_rejects_ctypes_import_without_returning_edits(tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
import ctypes

def resolve(request, state):
    return {
        "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 1}],
        "trace": {},
        "total": 7,
    }
""",
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_execution_error"
    assert "result" not in result
    assert "edits" not in result


@pytest.mark.parametrize(
    "entry_source",
    [
        """
import os

def resolve(request, state):
    os.system("cd .")
    return {"edits": [], "trace": {}, "total": 7}
""",
        """
import subprocess
import sys

def resolve(request, state):
    subprocess.run([sys.executable, "-c", "pass"], check=False)
    return {"edits": [], "trace": {}, "total": 7}
""",
    ],
)
def test_resolve_rule_v1_rejects_process_spawning(tmp_path, entry_source):
    package = _write_rule_package(tmp_path, entry_source=entry_source)

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_execution_error"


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


def test_resolve_rule_rejects_non_finite_undeclared_request_number(tmp_path):
    package = _write_rule_package(
        tmp_path,
        request_schema={"type": "object", "properties": {}},
    )
    request = _resolve_request()
    request["request"] = {"extra": float("nan")}

    result = resolve_rule_request([package], request)

    assert result["status"] == "rule_request_schema_invalid"


@pytest.mark.parametrize("extra_value", [[], {"x": 1}])
def test_resolve_rule_rejects_undeclared_structured_request_field(
    tmp_path,
    extra_value,
):
    package = _write_rule_package(
        tmp_path,
        request_schema={
            "type": "object",
            "required": ["kind"],
            "properties": {"kind": {"type": "string"}},
        },
    )
    request = _resolve_request()
    request["request"] = {"kind": "check", "extra": extra_value}

    result = resolve_rule_request([package], request)

    assert result["status"] == "rule_request_schema_invalid"


@pytest.mark.parametrize("extra_value", [[], {"x": 1}])
def test_resolve_rule_rejects_nested_undeclared_structured_request_field(
    tmp_path,
    extra_value,
):
    package = _write_rule_package(
        tmp_path,
        request_schema={
            "type": "object",
            "required": ["kind", "meta"],
            "properties": {
                "kind": {"type": "string"},
                "meta": {"type": "object"},
            },
        },
    )
    request = _resolve_request()
    request["request"] = {
        "kind": "check",
        "meta": {"extra": extra_value},
    }

    result = resolve_rule_request([package], request)

    assert result["status"] == "rule_request_schema_invalid"


def test_resolve_rule_rejects_request_schema_missing_top_level_type(tmp_path):
    package = _write_rule_package(
        tmp_path,
        request_schema={
            "required": ["kind", "bonus"],
            "properties": {
                "kind": {"type": "string"},
                "bonus": {"type": "integer"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_request_schema_invalid"


def test_resolve_rule_rejects_unsupported_request_schema_type(tmp_path):
    package = _write_rule_package(
        tmp_path,
        request_schema={"type": "objectish"},
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_request_schema_invalid"


def test_resolve_rule_rejects_request_schema_missing_property_type(tmp_path):
    package = _write_rule_package(
        tmp_path,
        request_schema={
            "type": "object",
            "required": ["kind", "bonus"],
            "properties": {
                "kind": {},
                "bonus": {"type": "integer"},
            },
        },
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


@pytest.mark.parametrize("extra_value", [[], {"x": 1}])
def test_resolve_rule_rejects_undeclared_structured_result_field_without_edits(
    tmp_path,
    extra_value,
):
    package = _write_rule_package(
        tmp_path,
        entry_source=f"""
def resolve(request, state):
    return {{
        "edits": [],
        "trace": {{}},
        "total": 7,
        "extra": {json.dumps(extra_value)},
    }}
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_result_schema_invalid"
    assert "result" not in result
    assert "edits" not in result


@pytest.mark.parametrize("extra_value", [[], {"x": 1}])
def test_resolve_rule_rejects_nested_undeclared_structured_result_field_without_edits(
    tmp_path,
    extra_value,
):
    package = _write_rule_package(
        tmp_path,
        entry_source=f"""
def resolve(request, state):
    return {{
        "edits": [],
        "trace": {{}},
        "total": 7,
        "meta": {{"extra": {json.dumps(extra_value)}}},
    }}
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace", "meta"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
                "meta": {"type": "object"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_result_schema_invalid"
    assert "result" not in result
    assert "edits" not in result


def test_resolve_rule_allows_declared_object_with_primitive_leaf_fields(tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
def resolve(request, state):
    return {
        "edits": [],
        "trace": {},
        "total": 7,
        "meta": {"note": "ok", "count": 1, "enabled": True},
    }
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace", "meta"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
                "meta": {"type": "object"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "ok"
    assert result["result"]["meta"] == {
        "note": "ok",
        "count": 1,
        "enabled": True,
    }


def test_resolve_rule_rejects_result_schema_missing_top_level_type_without_edits(
    tmp_path,
):
    package = _write_rule_package(
        tmp_path,
        result_schema={
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "integer"},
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


def test_resolve_rule_rejects_result_schema_missing_array_item_type_without_edits(
    tmp_path,
):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
def resolve(request, state):
    return {"edits": [], "trace": {}, "total": 7}
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array", "items": {}},
                "trace": {"type": "object"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_result_schema_invalid"
    assert "result" not in result
    assert "edits" not in result


def test_resolve_rule_rejects_non_finite_result_number_without_execution_error(
    tmp_path,
):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
def resolve(request, state):
    return {"edits": [], "trace": {}, "total": float("nan")}
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "number"},
                "edits": {"type": "array"},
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


def _deep_object_schema(depth: int) -> dict:
    schema = {"type": "string"}
    for _index in range(depth):
        schema = {"type": "object", "properties": {"child": schema}}
    return schema


def test_resolve_rule_rejects_schema_definition_beyond_depth_limit(tmp_path):
    package = _write_rule_package(
        tmp_path,
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
                "deep": _deep_object_schema(64),
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_result_schema_invalid"
    assert "result" not in result
    assert "edits" not in result


def test_resolve_rule_rejects_nested_array_schema_without_edits(tmp_path):
    package = _write_rule_package(
        tmp_path,
        entry_source="""
def resolve(request, state):
    return {"edits": [], "trace": {}, "total": 7}
""",
        result_schema={
            "type": "object",
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": "object"}},
                },
                "trace": {"type": "object"},
            },
        },
    )

    result = resolve_rule_request([package], _resolve_request())

    assert result["status"] == "rule_result_schema_invalid"
    assert "result" not in result
    assert "edits" not in result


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
