from __future__ import annotations

import asyncio
import hashlib
import json
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
from pathlib import Path
from threading import Barrier, Event, Lock
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.support.packages import write_v2_rule_package
from tests.support.phase_u8_run_parity import (
    AUTHOR_QQ,
    GROUP_ID,
    HOST_QQ,
    FixedClock,
    create_u8_app,
    group_event,
    install_provider,
    login,
    provision,
)
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.runners import run_turn as run_turn_module
from trpg_service.runners.run_context import load_run_state
from trpg_service.stage_sessions.build_bundle_writer import BundleWriter
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.runtime_context import NapCatBindingRuntimeContextResolver
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.storage.table_run_repository import get_run
from trpg_service.tables import rule_stack_artifacts as rule_stack_artifacts_module
from trpg_service.tables.rule_stack_artifacts import RuleStackArtifactMaterializer

RULE_PACKAGE_ID = "u8a-road-rule"
RULE_TRACE_CANARY = "U8A_SERVER_RULE_TRACE"
RULE_RESULT = 9
RULE_ENGINE_SOURCE = f"""\
def resolve(request, state):
    return {{
        "total": {RULE_RESULT},
        "edits": [
            {{
                "op": "set",
                "path": "party[0].sheet.resolve",
                "value": {RULE_RESULT},
            }}
        ],
        "trace": {{
            "ruleRef": "{RULE_PACKAGE_ID}.check",
            "trace": {{"serverAuthored": "{RULE_TRACE_CANARY}"}},
        }},
    }}

def run_examples():
    result = resolve({{"kind": "check"}}, {{}})
    return [
        {{
            "desc": "The road rule resolves to the authored total.",
            "passed": result["total"] == {RULE_RESULT},
        }}
    ]
"""
RULE_REQUEST_SCHEMA = {
    "type": "object",
    "required": ["kind"],
    "properties": {"kind": {"type": "string"}},
}
RULE_RESULT_SCHEMA = {
    "type": "object",
    "required": ["total", "edits", "trace"],
    "properties": {
        "total": {"type": "integer"},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string"},
                    "path": {"type": "string"},
                    "value": {"type": "integer"},
                },
            },
        },
        "trace": {
            "type": "object",
            "properties": {
                "ruleRef": {"type": "string"},
                "trace": {
                    "type": "object",
                    "properties": {"serverAuthored": {"type": "string"}},
                },
            },
        },
    },
}


@dataclass
class DeterministicRuleProvider:
    requests: list[ModelRequest] = field(default_factory=list)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if request.purpose == "card-assist":
            return _response({"fit": True, "issues": []})
        if request.purpose != "run":
            raise AssertionError(f"unexpected model request: {request.purpose}")
        tool_results = _tool_results(request)
        if not tool_results:
            return _response(
                {
                    "toolRequests": [
                        {
                            "id": "u8a-rule-request",
                            "tool": "resolve_rule",
                            "package": RULE_PACKAGE_ID,
                            "request": {"kind": "check"},
                            "state": {"forged": "MODEL_STATE_MUST_NOT_WIN"},
                        }
                    ]
                }
            )
        return _response(
            {
                "deliveries": [
                    {"audience": "public", "text": "The road rule answers."}
                ]
            }
        )


@dataclass
class RejectingRulePackageVerificationBridge:
    calls: list[Path] = field(default_factory=list)

    def verify(self, bundle_dir: str | Path) -> dict:
        self.calls.append(Path(bundle_dir))
        return {
            "ok": False,
            "errors": ["authored examples did not pass"],
            "examples": [],
            "contentExamples": [],
            "summary": "rule package source is invalid",
            "returncode": 0,
        }


@dataclass
class PassingRulePackageVerificationBridge:
    calls: list[Path] = field(default_factory=list)

    def verify(self, bundle_dir: str | Path) -> dict:
        self.calls.append(Path(bundle_dir))
        return {
            "ok": True,
            "errors": [],
            "examples": [{"desc": "fixture", "passed": True}],
            "contentExamples": [],
            "summary": "fixture passed",
            "returncode": 0,
        }


@dataclass
class TransientThenPassingRulePackageVerificationBridge:
    mode: str
    calls: list[Path] = field(default_factory=list)

    def verify(self, bundle_dir: str | Path) -> dict:
        self.calls.append(Path(bundle_dir))
        if len(self.calls) > 1:
            return PassingRulePackageVerificationBridge().verify(bundle_dir)
        if self.mode == "exception":
            raise TimeoutError("temporary verifier failure")
        if self.mode == "nonzero":
            return {
                "ok": False,
                "errors": ["source verifier timed out"],
                "examples": [],
                "contentExamples": [],
                "summary": "source verifier timed out",
                "returncode": -1,
            }
        return {
            "ok": "invalid",
            "errors": "invalid",
            "examples": None,
            "contentExamples": None,
            "summary": None,
            "returncode": 0,
        }


def _response(payload: dict) -> ModelResponse:
    return ModelResponse(text=json.dumps(payload, ensure_ascii=False))


def _tool_results(request: ModelRequest) -> list[dict]:
    for message in reversed(request.messages):
        content = message.get("content")
        if not isinstance(content, str):
            continue
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            continue
        runtime_context = payload.get("runtimeContext") if isinstance(payload, dict) else None
        tool_results = (
            runtime_context.get("toolResults")
            if isinstance(runtime_context, dict)
            else None
        )
        if isinstance(tool_results, list):
            return tool_results
    return []


def _rule_metadata() -> dict:
    return {
        "meta": {"id": RULE_PACKAGE_ID, "version": "2.0", "title": "Road Rule"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
        "resolveRequestSchema": RULE_REQUEST_SCHEMA,
        "resolveResultSchema": RULE_RESULT_SCHEMA,
    }


def _rule_package_payload() -> dict:
    metadata = _rule_metadata()
    return {
        **metadata,
        "fileContents": {
            f"{RULE_PACKAGE_ID}.ruleengine.json": metadata,
            "engine.py": RULE_ENGINE_SOURCE,
            "rules.md": "# Road Rule\n\nThe road answers every check with nine.\n",
            "schemas/request.schema.json": RULE_REQUEST_SCHEMA,
            "schemas/result.schema.json": RULE_RESULT_SCHEMA,
        },
    }


def _publish_rule_version(
    app,
    author,
    series,
    source_class: str,
    tmp_path: Path,
    clock,
    source_mutator=None,
    rule_metadata=None,
    controlled_paths: tuple[str, ...] = (),
):
    if source_class == "imported":
        source = write_v2_rule_package(
            tmp_path / "source-rule",
            package_id=RULE_PACKAGE_ID,
            engine_source=RULE_ENGINE_SOURCE,
            manifest_content=rule_metadata or _rule_metadata(),
            controlled_paths=controlled_paths,
            request_schema=RULE_REQUEST_SCHEMA,
            result_schema=RULE_RESULT_SCHEMA,
        )
        if source_mutator is not None:
            source_mutator(source)
        imported = app.state.library_import_service.import_package(
            author.id,
            source,
            now=clock.advance(minutes=1),
        )
        version = app.state.library_service.publish_content_package_version(
            author.id,
            imported.entity.id,
            artifact_id=imported.artifact_id,
            migration_notes="U8a imported v2 migration notes",
            now=clock.advance(minutes=1),
        )
        assert version.version == 2
        assert version.artifact_id == imported.artifact_id
        return version

    package = app.state.library_service.create_content_package(
        author.id,
        name="Road Rule",
        kind="rule",
        overlay=False,
        series_id=series.id,
        now=clock.advance(minutes=1),
    )
    draft_id = "draft_u8a_workbench_rule"
    workspace = {
        "draftVersions": [
            {
                "id": draft_id,
                "draftType": "rule-package",
                "version": 1,
                "title": "Road Rule",
                "content": _rule_package_payload(),
                "entityId": package.id,
            }
        ],
        "buildWorkbench": {
            "platformTarget": {
                "productType": "rule-package",
                "entityId": package.id,
            }
        },
    }
    materialized = app.state.workbench_seal_materializer.materialize(
        owner_user_id=author.qq_user_id,
        product_type="rule-package",
        workspace=workspace,
        draft_id=draft_id,
        now=clock.advance(minutes=1),
    )
    assert materialized.status == "materialized"
    assert materialized.entity_id == package.id
    version = app.state.content_package_store.get_version(materialized.version_id)
    assert version is not None
    assert version.artifact_id is None
    return version


def _scenario_payload(content_mode: str, scenario_id: str, title: str) -> dict:
    payload = {
        "meta": {
            "scenarioId": scenario_id,
            "schemaVersion": "0.1",
            "source": "request",
            "contentMode": content_mode,
            "title": title,
            "intendedExperience": "Prove the pinned rule bridge.",
            "experienceProfile": {
                "anchor": "Follow the road rule.",
                "axes": [{"axis": "exploration", "role": "dominant"}],
            },
            "scope": {
                "targetScale": "one-shot",
                "primaryCurrency": "nodes",
                "contentBudget": {},
            },
        },
        "hardConstraints": ["Use the pinned road rule."],
        "playerSetup": {
            "briefSpoilerFree": "A road waits for one traveler.",
            "partySize": {
                "min": 1,
                "max": 1,
                "supportsSolo": True,
                "supportsMulti": False,
            },
            "castingOptions": [
                {
                    "id": "road-traveler",
                    "label": "Road Traveler",
                    "kind": "self-build",
                    "characterCreation": {
                        "hardRequirements": ["The traveler follows the road."],
                        "recommendedRequirements": [],
                    },
                }
            ],
        },
    }
    if content_mode == "freeform":
        payload["freeformContent"] = {"prompt": "Ask what waits beyond the hill."}
    else:
        payload.update(
            {
                "arc": {"throughline": "Reach the far milestone."},
                "defaultTimeline": [],
                "endingConditions": [],
            }
        )
    return payload


def _publish_scenario(app, author, series, rule_version, content_mode: str, clock):
    scenario = app.state.library_service.create_scenario(
        author.id,
        name=f"U8a {content_mode}",
        summary="A one-turn rule bridge integration scenario.",
        series_id=series.id,
        now=clock.advance(minutes=1),
    )
    version = app.state.library_service.publish_scenario_version(
        author.id,
        scenario.id,
        rule_stack=[rule_version.id],
        background_stack=[],
        min_players=1,
        max_players=1,
        artifact_id=None,
        migration_notes=None,
        now=clock.advance(minutes=1),
    )
    payload = _scenario_payload(content_mode, scenario.id, scenario.name)
    app.state.content_entry_service.persist_document(
        version.id,
        "scenario",
        payload,
        audience_by_key={key: ["group"] for key in payload},
    )
    app.state.library_service.set_publish_level(
        author.id,
        "scenario",
        scenario.id,
        "public",
        now=clock.advance(minutes=1),
    )
    return scenario, version


def _open_table(client, host_client, app, scenario, host, transport: str):
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_event(
                message_id=1,
                user_id=host.qq_user_id,
                text=f"/开桌 {scenario.share_code.lower()}",
            )
        )
        assert websocket.receive_json()["action"] == "send_group_msg"
        assert websocket.receive_json()["action"] == "send_private_msg"
    [qq_table] = app.state.play_table_store.list_by_group(GROUP_ID)
    if transport == "qq":
        return qq_table
    response = host_client.post(
        "/platform/api/tables/open",
        json={"groupId": GROUP_ID, "shareCode": scenario.share_code},
    )
    assert response.status_code == 200, response.text
    return app.state.play_table_store.get(response.json()["id"])


def _current_run_state(app, run_id: str) -> dict:
    with session_scope(app.state.engine) as session:
        run = get_run(session, run_id)
        assert run is not None
        artifact_id = run.current_run_artifact_id
    resolved = DatabaseArtifactPathResolver(
        app.state.engine,
        app.state.settings.trpg_artifact_root,
    ).resolve(artifact_id)
    assert resolved is not None
    return load_run_state(resolved.path)


def _prepare_solo_table(host_client, table, rule_version):
    card = host_client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Road Guide",
            "sheet": {"name": "Road Guide", "resolve": 4},
            "ruleVersionRef": rule_version.id,
        },
    )
    assert card.status_code == 201, card.text
    ready = host_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    )
    assert ready.status_code == 200, ready.text


def _ready_rule_case(
    *,
    app,
    client,
    host_client,
    author,
    host,
    source_class: str,
    tmp_path: Path,
    clock,
    source_mutator=None,
    rule_metadata=None,
    controlled_paths: tuple[str, ...] = (),
):
    series = app.state.library_service.create_series(
        author.id,
        name=f"U8a {source_class} integrity chronicle",
        now=clock.advance(minutes=1),
    )
    app.state.library_service.create_canon_node(
        author.id,
        series.id,
        parent_id=None,
        title="U8a integrity mainline",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=clock.advance(minutes=1),
    )
    rule_version = _publish_rule_version(
        app,
        author,
        series,
        source_class,
        tmp_path,
        clock,
        source_mutator=source_mutator,
        rule_metadata=rule_metadata,
        controlled_paths=controlled_paths,
    )
    scenario, scenario_version = _publish_scenario(
        app,
        author,
        series,
        rule_version,
        "freeform",
        clock,
    )
    table = _open_table(client, host_client, app, scenario, host, "qq")
    _prepare_solo_table(host_client, table, rule_version)
    return rule_version, scenario_version, table


def _assert_rule_start_rejected(
    *,
    app,
    host_client,
    table,
    scenario_version,
) -> None:
    started = host_client.post(f"/platform/api/tables/{table.id}/start")

    assert started.status_code == 400, started.text
    assert started.json() == {"detail": "rule_stack_preflight_failed"}
    assert app.state.play_table_store.get(table.id).status == "ready"
    assert app.state.play_table_run_store.get_for_play_table(table.id) is None
    validation = app.state.scenario_run_validation_store.get(scenario_version.id)
    assert validation is not None and validation.passed is True
    [audit] = app.state.play_table_audit_store.list_for_table(table.id)
    assert audit.kind == "table_run_validation_failed"
    assert audit.payload == {
        "reason": "rule_stack_preflight_failed",
        "scenarioVersionId": scenario_version.id,
    }


def test_process_local_row_materialization_serializes_final_install(tmp_path, monkeypatch):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    author, _ = provision(app, AUTHOR_QQ, clock)
    series = app.state.library_service.create_series(
        author.id,
        name="U8a concurrent materialization chronicle",
        now=clock.advance(minutes=1),
    )
    rule_version = _publish_rule_version(
        app,
        author,
        series,
        "row-native",
        tmp_path,
        clock,
    )
    materializer = app.state.table_run_service.rule_artifacts
    counter_lock = Lock()
    caller_barrier = Barrier(2)
    second_writer_entered = Event()
    calls = {"writer": 0, "verifier": 0, "install": 0}
    production_writer = BundleWriter.write_rule_package_bundle
    production_verify = app.state.rule_package_verification_bridge.verify
    production_add_artifact = rule_stack_artifacts_module.add_artifact

    def observed_writer(writer, **kwargs):
        with counter_lock:
            calls["writer"] += 1
            call_number = calls["writer"]
            if call_number == 2:
                second_writer_entered.set()
        if call_number == 1:
            second_writer_entered.wait(timeout=1)
        return production_writer(writer, **kwargs)

    def observed_verify(bundle_dir):
        with counter_lock:
            calls["verifier"] += 1
        return production_verify(bundle_dir)

    def observed_add_artifact(session, artifact):
        with counter_lock:
            calls["install"] += 1
        return production_add_artifact(session, artifact)

    monkeypatch.setattr(BundleWriter, "write_rule_package_bundle", observed_writer)
    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        observed_verify,
    )
    monkeypatch.setattr(
        rule_stack_artifacts_module,
        "add_artifact",
        observed_add_artifact,
    )

    def materialize():
        caller_barrier.wait(timeout=5)
        return materializer.materialize_version(rule_version.id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(materialize) for _ in range(2)]
        artifact_ids = [future.result(timeout=20) for future in futures]

    assert artifact_ids[0] == artifact_ids[1]
    assert calls == {"writer": 1, "verifier": 1, "install": 1}
    with session_scope(app.state.engine) as session:
        artifact = session.get(ArtifactRecord, artifact_ids[0])
        assert artifact is not None
        path = app.state.settings.trpg_artifact_root / artifact.path
        assert artifact.size_bytes == path.stat().st_size
        assert artifact.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("violation", ["duplicate", "undeclared"])
def test_imported_zip_entry_violation_fails_before_source_bridge(
    tmp_path,
    monkeypatch,
    violation,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())
    source_bridge = PassingRulePackageVerificationBridge()
    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        source_bridge.verify,
    )

    def mutate_source(path: Path) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with ZipFile(path, "a", compression=ZIP_DEFLATED) as archive:
                if violation == "duplicate":
                    archive.writestr(
                        "content/engine.py",
                        archive.read("content/engine.py"),
                    )
                else:
                    archive.writestr("undeclared.txt", b"not declared")

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        _, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="imported",
            tmp_path=tmp_path,
            clock=clock,
            source_mutator=mutate_source,
        )

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )
        assert source_bridge.calls == []


def test_imported_directory_entry_flood_fails_before_source_bridge(
    tmp_path,
    monkeypatch,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())
    source_bridge = PassingRulePackageVerificationBridge()
    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        source_bridge.verify,
    )

    def mutate_source(path: Path) -> None:
        with ZipFile(path, "a", compression=ZIP_DEFLATED) as archive:
            for index in range(
                rule_stack_artifacts_module.MAX_RULE_VERIFICATION_MEMBER_COUNT + 1
            ):
                archive.writestr(f"directory-{index}/", b"")

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        _, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="imported",
            tmp_path=tmp_path,
            clock=clock,
            source_mutator=mutate_source,
        )

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )
        assert source_bridge.calls == []


@pytest.mark.parametrize(
    ("bound_name", "bound_value"),
    [
        ("MAX_RULE_VERIFICATION_MEMBER_COUNT", 1),
        ("MAX_RULE_VERIFICATION_TOTAL_BYTES", 1),
    ],
)
def test_imported_verification_extraction_bound_fails_before_source_bridge(
    tmp_path,
    monkeypatch,
    bound_name,
    bound_value,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())
    source_bridge = PassingRulePackageVerificationBridge()
    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        source_bridge.verify,
    )
    monkeypatch.setattr(
        rule_stack_artifacts_module,
        bound_name,
        bound_value,
    )

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        _, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="imported",
            tmp_path=tmp_path,
            clock=clock,
        )
        zip_reads = []
        production_zip_read = ZipFile.read

        def observe_zip_read(archive, name, *args, **kwargs):
            zip_reads.append(name.filename if hasattr(name, "filename") else name)
            return production_zip_read(archive, name, *args, **kwargs)

        monkeypatch.setattr(ZipFile, "read", observe_zip_read)

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )
        assert source_bridge.calls == []
        assert [name for name in zip_reads if name != "package.json"] == []


@pytest.mark.parametrize("transient_mode", ["exception", "nonzero", "malformed"])
def test_imported_transient_source_verification_retries_without_negative_poison(
    tmp_path,
    monkeypatch,
    transient_mode,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())
    source_bridge = TransientThenPassingRulePackageVerificationBridge(transient_mode)
    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        source_bridge.verify,
    )

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        rule_version, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="imported",
            tmp_path=tmp_path,
            clock=clock,
        )

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )
        with session_scope(app.state.engine) as session:
            artifact = session.get(ArtifactRecord, rule_version.artifact_id)
            assert artifact is not None
            assert artifact.validation_status == "skipped"
            assert artifact.validation_report is None
            assert "rulePackageVerification" not in artifact.source
            assert "rulePackageVerificationSha256" not in artifact.source

        retried = host_client.post(f"/platform/api/tables/{table.id}/start")

        assert retried.status_code == 200, retried.text
        assert retried.json()["status"] == "active"
        assert len(source_bridge.calls) == 2
        with session_scope(app.state.engine) as session:
            artifact = session.get(ArtifactRecord, rule_version.artifact_id)
            assert artifact is not None
            assert artifact.validation_status == "valid"
            assert artifact.source["rulePackageVerification"]["ok"] is True


def test_real_source_verification_rejects_missing_semantic_module(tmp_path):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())
    rule_metadata = {**_rule_metadata(), "modules": ["missing.py"]}

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        _, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="imported",
            tmp_path=tmp_path,
            clock=clock,
            rule_metadata=rule_metadata,
        )

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )


def test_windows_case_alias_rejected_before_source_bridge(tmp_path, monkeypatch):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())
    source_bridge = PassingRulePackageVerificationBridge()
    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        source_bridge.verify,
    )
    alias_path = "Content/Engine.py"
    rule_metadata = {**_rule_metadata(), "modules": [alias_path]}

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        rule_version, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="imported",
            tmp_path=tmp_path,
            clock=clock,
            rule_metadata=rule_metadata,
            controlled_paths=(alias_path,),
        )
        resolved = DatabaseArtifactPathResolver(
            app.state.engine,
            app.state.settings.trpg_artifact_root,
        ).resolve(rule_version.artifact_id)
        assert resolved is not None
        with ZipFile(resolved.path, "r") as archive:
            assert archive.read("content/engine.py") != archive.read(alias_path)

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )
        assert source_bridge.calls == []


@pytest.mark.parametrize(
    "reserved_path",
    ["COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³", "CONIN$", "CONOUT$"],
)
def test_windows_extended_reserved_name_rejected_before_source_bridge(
    tmp_path,
    monkeypatch,
    reserved_path,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())
    source_bridge = PassingRulePackageVerificationBridge()
    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        source_bridge.verify,
    )
    rule_metadata = {**_rule_metadata(), "modules": [reserved_path]}

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        _, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="imported",
            tmp_path=tmp_path,
            clock=clock,
            rule_metadata=rule_metadata,
            controlled_paths=(reserved_path,),
        )

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )
        assert source_bridge.calls == []


def test_tampered_imported_rule_archive_rolls_back_ready(tmp_path):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        rule_version, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="imported",
            tmp_path=tmp_path,
            clock=clock,
        )
        resolved = DatabaseArtifactPathResolver(
            app.state.engine,
            app.state.settings.trpg_artifact_root,
        ).resolve(rule_version.artifact_id)
        assert resolved is not None
        resolved.path.write_bytes(resolved.path.read_bytes() + b"replaced-after-import")

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )


@pytest.mark.parametrize("mutation", ["source-version", "version-scoped-path"])
def test_row_native_cache_binding_mismatch_rolls_back_ready(tmp_path, mutation):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        rule_version, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="row-native",
            tmp_path=tmp_path,
            clock=clock,
        )
        artifact_id = app.state.table_run_service.rule_artifacts.materialize_version(
            rule_version.id
        )
        with session_scope(app.state.engine) as session:
            artifact = session.get(ArtifactRecord, artifact_id)
            assert artifact is not None
            if mutation == "source-version":
                artifact.source = {
                    "type": "row-native-rule-version",
                    "contentPackageVersionId": "ver_other",
                }
            else:
                source_path = (
                    app.state.settings.trpg_artifact_root / artifact.path
                ).resolve()
                replacement = (
                    app.state.settings.trpg_artifact_root
                    / "rule-package"
                    / "ver_other"
                    / source_path.name
                )
                replacement.parent.mkdir(parents=True, exist_ok=True)
                replacement.write_bytes(source_path.read_bytes())
                artifact.path = replacement.relative_to(
                    app.state.settings.trpg_artifact_root
                ).as_posix()

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )


def test_rejected_row_native_source_verification_rolls_back_ready(
    tmp_path,
    monkeypatch,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    install_provider(app, DeterministicRuleProvider())
    rejecting_bridge = RejectingRulePackageVerificationBridge()
    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        rejecting_bridge.verify,
    )

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        _, scenario_version, table = _ready_rule_case(
            app=app,
            client=client,
            host_client=host_client,
            author=author,
            host=host,
            source_class="row-native",
            tmp_path=tmp_path,
            clock=clock,
        )

        _assert_rule_start_rejected(
            app=app,
            host_client=host_client,
            table=table,
            scenario_version=scenario_version,
        )
        assert len(rejecting_bridge.calls) == 1
        with session_scope(app.state.engine) as session:
            assert session.scalar(
                select(ArtifactRecord).where(
                    ArtifactRecord.domain_type == "rule-package"
                )
            ) is None


def test_rule_stack_preflight_failure_rolls_back_ready_without_negative_cache(
    tmp_path,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    provider = DeterministicRuleProvider()
    install_provider(app, provider)

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        series = app.state.library_service.create_series(
            author.id,
            name="U8a Invalid Rule Chronicle",
            now=clock.advance(minutes=1),
        )
        app.state.library_service.create_canon_node(
            author.id,
            series.id,
            parent_id=None,
            title="U8a Invalid Mainline",
            anchored_stack=[],
            accumulated_overlays=[],
            openable=True,
            now=clock.advance(minutes=1),
        )
        package = app.state.library_service.create_content_package(
            author.id,
            name="Incomplete Road Rule",
            kind="rule",
            overlay=False,
            series_id=series.id,
            now=clock.advance(minutes=1),
        )
        rule_version = app.state.library_service.publish_content_package_version(
            author.id,
            package.id,
            artifact_id=None,
            migration_notes=None,
            now=clock.advance(minutes=1),
        )
        app.state.content_entry_service.persist_document(
            rule_version.id,
            "rule-package",
            {
                "meta": {"id": "incomplete-road-rule", "title": "Incomplete"},
                "entry": "engine.py",
                "rulesDoc": "rules.md",
            },
            audience_by_key={
                "meta": ["owner"],
                "entry": ["owner"],
                "rulesDoc": ["owner"],
            },
        )
        scenario, scenario_version = _publish_scenario(
            app,
            author,
            series,
            rule_version,
            "freeform",
            clock,
        )
        table = _open_table(client, host_client, app, scenario, host, "qq")
        _prepare_solo_table(host_client, table, rule_version)

        started = host_client.post(f"/platform/api/tables/{table.id}/start")

        assert started.status_code == 400, started.text
        assert started.json() == {"detail": "rule_stack_preflight_failed"}
        assert app.state.play_table_store.get(table.id).status == "ready"
        assert app.state.play_table_run_store.get_for_play_table(table.id) is None
        validation = app.state.scenario_run_validation_store.get(scenario_version.id)
        assert validation is not None and validation.passed is True
        [audit] = app.state.play_table_audit_store.list_for_table(table.id)
        assert audit.kind == "table_run_validation_failed"
        assert audit.payload == {
            "reason": "rule_stack_preflight_failed",
            "scenarioVersionId": scenario_version.id,
        }
        serialized = json.dumps(audit.payload, ensure_ascii=False)
        assert "incomplete-road-rule" not in serialized
        assert str(tmp_path) not in serialized


@pytest.mark.parametrize(
    ("content_mode", "source_class", "transport"),
    [
        ("freeform", "imported", "qq"),
        ("freeform", "row-native", "web"),
        ("authored-scenario", "imported", "web"),
        ("authored-scenario", "row-native", "qq"),
    ],
)
def test_pinned_rule_stack_reaches_real_rule_bridge(
    tmp_path,
    monkeypatch,
    content_mode,
    source_class,
    transport,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    provider = DeterministicRuleProvider()
    install_provider(app, provider)
    source_verification_calls = []
    production_source_verify = app.state.rule_package_verification_bridge.verify

    def observe_source_verification(bundle_dir):
        bundle_dir = Path(bundle_dir)
        source_verification_calls.append(bundle_dir)
        assert len(list(bundle_dir.glob("*.ruleengine.json"))) == 1
        return production_source_verify(bundle_dir)

    monkeypatch.setattr(
        app.state.rule_package_verification_bridge,
        "verify",
        observe_source_verification,
    )

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        series = app.state.library_service.create_series(
            author.id,
            name="U8a Rule Chronicle",
            now=clock.advance(minutes=1),
        )
        app.state.library_service.create_canon_node(
            author.id,
            series.id,
            parent_id=None,
            title="U8a Mainline",
            anchored_stack=[],
            accumulated_overlays=[],
            openable=True,
            now=clock.advance(minutes=1),
        )
        rule_version = _publish_rule_version(
            app,
            author,
            series,
            source_class,
            tmp_path,
            clock,
        )
        scenario, scenario_version = _publish_scenario(
            app,
            author,
            series,
            rule_version,
            content_mode,
            clock,
        )
        table = _open_table(client, host_client, app, scenario, host, transport)
        preparation = host_client.get(f"/platform/api/tables/{table.id}/preparation")
        assert preparation.status_code == 200, preparation.text
        assert preparation.json()["table"]["scenarioVersionId"] == scenario_version.id
        assert preparation.json()["table"]["ruleStack"] == [rule_version.id]

        _prepare_solo_table(host_client, table, rule_version)
        started = host_client.post(f"/platform/api/tables/{table.id}/start")
        assert started.status_code == 200, started.text
        assert started.json()["status"] == "active"

        link = app.state.play_table_run_store.get_for_play_table(table.id)
        assert link is not None
        with session_scope(app.state.engine) as session:
            rule_artifacts = list(
                session.scalars(
                    select(ArtifactRecord).where(
                        ArtifactRecord.domain_type == "rule-package"
                    )
                )
            )
            assert len(rule_artifacts) == 1
            rule_artifact = rule_artifacts[0]
            rule_artifact_id = rule_artifact.id
            rule_artifact_path = rule_artifact.path
            rule_artifact_sha256 = rule_artifact.sha256
            rule_artifact_source = dict(rule_artifact.source)
            rule_validation_status = rule_artifact.validation_status
            rule_validation_report = dict(rule_artifact.validation_report)
        cached_rule_artifact = DatabaseArtifactPathResolver(
            app.state.engine,
            app.state.settings.trpg_artifact_root,
        ).resolve(rule_artifact_id)
        assert cached_rule_artifact is not None
        cached_path = cached_rule_artifact.path
        cached_bytes = cached_path.read_bytes()
        cached_sha256 = hashlib.sha256(cached_bytes).hexdigest()
        assert rule_artifact_sha256 == cached_sha256
        assert rule_validation_status == "valid"
        assert rule_validation_report == {
            "status": "valid",
            "checks": [
                {
                    "name": "rule-package-source-verification",
                    "status": "passed",
                }
            ],
            "verifiedSha256": cached_sha256,
            "rulePackageVerification": rule_artifact_source[
                "rulePackageVerification"
            ],
        }
        assert rule_artifact_source["rulePackageVerification"]["ok"] is True
        assert (
            rule_artifact_source["rulePackageVerificationSha256"] == cached_sha256
        )
        if source_class == "row-native":

            def reject_rewrite(*_args, **_kwargs):
                raise AssertionError("cached row-native rule package was rewritten")

            monkeypatch.setattr(
                BundleWriter,
                "write_rule_package_bundle",
                reject_rewrite,
            )
        restarted_materializer = RuleStackArtifactMaterializer(
            engine=app.state.engine,
            artifact_root=app.state.settings.trpg_artifact_root,
            content=app.state.content_entry_service,
            rule_package_verification_bridge=(
                app.state.rule_package_verification_bridge
            ),
        )
        materialized_again = restarted_materializer.materialize_scenario_version(
            scenario_version.id
        )
        assert materialized_again == (rule_artifact_id,)
        assert len(source_verification_calls) == 1
        resolved_again = DatabaseArtifactPathResolver(
            app.state.engine,
            app.state.settings.trpg_artifact_root,
        ).resolve(rule_artifact_id)
        assert resolved_again is not None
        assert resolved_again.path == cached_path
        cached_bytes_after_restart = resolved_again.path.read_bytes()
        assert cached_bytes_after_restart == cached_bytes
        assert hashlib.sha256(cached_bytes_after_restart).hexdigest() == cached_sha256
        with session_scope(app.state.engine) as session:
            assert len(
                list(
                    session.scalars(
                        select(ArtifactRecord).where(
                            ArtifactRecord.domain_type == "rule-package"
                        )
                    )
                )
            ) == 1
        assert app.state.content_package_store.get_version(rule_version.id).artifact_id == (
            rule_version.artifact_id
        )
        if source_class == "imported":
            assert rule_artifact_id == rule_version.artifact_id
        else:
            assert rule_version.id in rule_artifact_path
            assert rule_artifact_source["type"] == "row-native-rule-version"
            assert (
                rule_artifact_source["contentPackageVersionId"] == rule_version.id
            )

        group_context = NapCatBindingRuntimeContextResolver(app.state.engine)(
            NormalizedNapCatEvent(
                kind="message",
                scope="group",
                user_id=host.qq_user_id,
                group_id=GROUP_ID,
                message_id="u8a-context-group",
                text="Inspect context.",
                raw={},
            )
        )
        private_context = SeatBindingStore(app.state.engine).context_for_user(
            host.qq_user_id
        )
        assert group_context is not None
        assert private_context is not None
        assert group_context.input_artifact_ids[0] == rule_artifact_id
        assert private_context.input_artifact_ids[0] == rule_artifact_id
        assert group_context.input_artifact_ids == private_context.input_artifact_ids

        abi_observations = []
        resolution_observations = []
        production_load_rule_abis = run_turn_module._load_rule_abis
        production_resolve_rule = run_turn_module.resolve_rule_request

        def observe_rule_abis(prepared_paths, **kwargs):
            abis = production_load_rule_abis(prepared_paths, **kwargs)
            abi_observations.append(
                {
                    "preparedPaths": [str(path) for path in prepared_paths],
                    "packageIds": [abi.package_id for abi in abis],
                }
            )
            return abis

        def observe_resolution(prepared_paths, request):
            result = production_resolve_rule(prepared_paths, request)
            resolution_observations.append(
                {
                    "preparedPaths": [str(path) for path in prepared_paths],
                    "status": result.get("status"),
                    "detail": result.get("error"),
                    "requestState": request.get("state"),
                }
            )
            return result

        monkeypatch.setattr(run_turn_module, "_load_rule_abis", observe_rule_abis)
        monkeypatch.setattr(run_turn_module, "resolve_rule_request", observe_resolution)
        actions = asyncio.run(
            app.state.floor_runtime.process_run_events(
                [
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="group",
                        user_id=host.qq_user_id,
                        group_id=GROUP_ID,
                        message_id="u8a-rule-input",
                        text="Check the road ahead.",
                        raw={},
                    ),
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="group",
                        user_id=host.qq_user_id,
                        group_id=GROUP_ID,
                        message_id="u8a-rule-go",
                        text="/go",
                        raw={},
                    ),
                ]
            )
        )

        assert any(
            action.get("params", {}).get("message") == "The road rule answers."
            for action in actions
        )
        assert abi_observations, {"abiObservations": abi_observations}
        observation_evidence = {
            "abiObservations": abi_observations,
            "resolutionObservations": resolution_observations,
        }
        assert abi_observations[-1]["packageIds"] == [RULE_PACKAGE_ID], (
            observation_evidence
        )
        assert resolution_observations
        assert resolution_observations[0]["status"] != "not-found"
        assert resolution_observations[0]["status"] == "ok", observation_evidence
        request_state = resolution_observations[0]["requestState"]
        assert request_state["worldState"]["basePins"] == [
            scenario_version.id,
            rule_version.id,
        ]
        assert request_state["party"][0]["sheet"]["resolve"] == 4
        assert "forged" not in request_state
        [rule_result] = [
            result
            for request in provider.requests
            for result in _tool_results(request)
            if result.get("tool") == "resolve_rule"
        ]
        assert rule_result["status"] == "ok"
        assert rule_result["result"]["total"] == RULE_RESULT
        run_state = _current_run_state(app, link.run_id)
        assert run_state["party"][0]["sheet"]["resolve"] == RULE_RESULT
        assert RULE_TRACE_CANARY in json.dumps(
            run_state["ruleTraceLog"],
            ensure_ascii=False,
        )

        if source_class == "imported":
            with session_scope(app.state.engine) as session:
                artifact = session.get(ArtifactRecord, rule_version.artifact_id)
                assert artifact is not None
            imported = DatabaseArtifactPathResolver(
                app.state.engine,
                app.state.settings.trpg_artifact_root,
            ).resolve(rule_version.artifact_id)
            assert imported is not None
            assert abi_observations[-1]["preparedPaths"] == [str(imported.path)]
