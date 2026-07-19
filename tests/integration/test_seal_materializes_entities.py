import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.support.library_versions import publish_content_package_fixture
from tests.support.packages import write_v2_scenario_package
from trpg_service.build_workbench.readiness import _dependency_pin_readiness
from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import list_stage_session_events

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            trpg_db_url=f"sqlite:///{tmp_path / 'seal-rows.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000",
        )
    )
    app.state.platform_clock = lambda: NOW
    return app


def _provision(app, qq_user_id: str) -> str:
    result = app.state.account_service.provision(
        qq_user_id,
        now=NOW - timedelta(minutes=1),
    )
    assert result.initial_password is not None
    return result.initial_password


def _platform_client(app, qq_user_id: str) -> tuple[TestClient, str]:
    client = TestClient(app)
    password = _provision(app, qq_user_id)
    login = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert login.status_code == 200
    opened = client.post("/platform/api/author/workbench-sessions")
    assert opened.status_code == 200
    return client, opened.json()["stageSessionId"]


def _install_draft(app, stage_session_id: str, product_type: str, content: dict) -> str:
    draft_id = f"draft_{product_type.replace('-', '_')}"
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        workspace = deepcopy(record.workspace)
        workspace["draftVersions"] = [
            {
                "id": draft_id,
                "draftType": product_type,
                "version": 1,
                "title": f"{product_type} title",
                "content": content,
                "validation": {"ok": True},
            }
        ]
        workspace["buildWorkspace"] = {
            "draftArtifacts": {product_type: {"draftId": draft_id}}
        }
        record.workspace = workspace
    return draft_id


class FakeBundleTools:
    def _seal(self, product_type: str, request: dict, workspace: dict) -> dict:
        artifact_id = f"art_legacy_{product_type.replace('-', '_')}"
        draft_id = request.get("draftId") or workspace["draftVersions"][0]["id"]
        workspace.setdefault("buildWorkbench", {}).setdefault("session", {})[
            "sealedArtifacts"
        ] = {product_type: {"artifactId": artifact_id, "draftId": draft_id}}
        payload_key = {
            "scenario": "scenarioBundle",
            "background-package": "backgroundPackage",
            "rule-package": "rulePackage",
        }[product_type]
        return {
            "ok": True,
            payload_key: {"artifactId": artifact_id, "draftId": draft_id},
        }

    def seal_scenario_bundle(self, request, workspace):
        return self._seal("scenario", request, workspace)

    def seal_background_package(self, request, workspace):
        return self._seal("background-package", request, workspace)

    def seal_rule_package(self, request, workspace):
        return self._seal("rule-package", request, workspace)


def _patch_seal_dependencies(monkeypatch):
    monkeypatch.setattr(
        "trpg_service.api.build_workbench._workbench_readiness",
        lambda *args, **kwargs: {"ready": True, "blockers": [], "warnings": []},
    )
    monkeypatch.setattr(
        "trpg_service.api.build_workbench._ensure_preview_readiness",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "trpg_service.api.build_workbench._bundle_tools",
        lambda request: FakeBundleTools(),
    )

    async def no_notification(*args, **kwargs):
        return {"status": "skipped"}

    monkeypatch.setattr(
        "trpg_service.api.build_workbench._record_and_send_qq_notification",
        no_notification,
    )


def _entry_payload(bound):
    if bound.entry.payload_kind == "text":
        return bound.entry.payload_text
    return bound.entry.payload_json


def _capture_player_safe_supply(app, qq_user_id: str, scenario):
    account = app.state.account_store.get_by_qq_user_id(qq_user_id)
    group_id = f"safe-supply-{qq_user_id}"
    app.state.group_whitelist_store.add(group_id)
    table = app.state.table_service.open_table(
        account.id,
        group_id,
        scenario.share_code,
        now=NOW,
    )
    card = app.state.card_service.create_card(
        account.id,
        series_id=scenario.series_id,
        name="Supply Probe",
        sheet={"name": "Supply Probe"},
        rule_version_ref=None,
        now=NOW,
    )
    seat = app.state.card_service.assign_card(account.id, table.id, card.id, now=NOW)
    provider = app.state.model_provider.inner
    provider.requests.clear()
    provider.responses_by_purpose["card-assist"] = "Ask one concise question."

    asyncio.run(
        app.state.card_assist_service.send(
            account.id,
            table.id,
            "Help with this character.",
            now=NOW,
        )
    )
    assist_request = provider.requests[-1]
    provider.responses_by_purpose["card-assist"] = json.dumps(
        {"fit": True, "issues": []}
    )
    fitness = app.state.card_assist_service.check_fitness(seat)
    fitness_request = provider.requests[-1]

    assert fitness.fit is True
    return (
        table,
        assist_request.messages[0]["content"],
        fitness_request.messages[1]["content"],
    )


@pytest.mark.parametrize(
    ("product_type", "content", "expected_document"),
    [
        (
            "scenario",
            {
                "meta": {"title": "雾港来信"},
                "truth": {
                    "text": "钟声来自海底。",
                    "revealOnSettlement": True,
                },
            },
            "scenario",
        ),
        (
            "background-package",
            {"meta": {"title": "旧城"}, "facts": [{"text": "城门会记忆来客。"}]},
            "background",
        ),
        (
            "rule-package",
            {
                "meta": {"title": "灯火规则"},
                "engineSource": "def resolve(request):\n    return request\n",
                "rulesText": "# 灯火规则",
            },
            "engine.py",
        ),
    ],
)
def test_seal_keeps_legacy_artifact_and_materializes_row_native_version(
    tmp_path,
    monkeypatch,
    product_type,
    content,
    expected_document,
):
    app = _app(tmp_path)
    client, stage_session_id = _platform_client(app, f"74{len(product_type):03d}")
    draft_id = _install_draft(app, stage_session_id, product_type, content)
    _patch_seal_dependencies(monkeypatch)

    response = client.post(
        "/build-workbench/api/seal",
        json={"productType": product_type, "draftId": draft_id},
    )

    assert response.status_code == 200
    payload_key = {
        "scenario": "scenarioBundle",
        "background-package": "backgroundPackage",
        "rule-package": "rulePackage",
    }[product_type]
    assert response.json()[payload_key]["artifactId"].startswith("art_legacy_")
    account = app.state.account_store.get_by_qq_user_id(f"74{len(product_type):03d}")
    works = app.state.library_service.list_works(account.id)
    if product_type == "scenario":
        entity = works.scenarios[0]
        version = app.state.scenario_store.latest_version(entity.id)
    else:
        entity = works.content_packages[0]
        version = app.state.content_package_store.latest_version(entity.id)
    assert version.artifact_id is None
    assert expected_document in app.state.content_entry_store.documents_for_version(version.id)
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        stored_draft = record.workspace["draftVersions"][0]
        assert stored_draft["entityId"] == entity.id
        assert stored_draft["entityVersionId"] == version.id
    if product_type == "scenario":
        assert version.rule_stack == []
        assert version.background_stack == []
        truth = next(
            item
            for item in app.state.content_entry_store.entries_for_version(version.id)
            if item.binding.document_key == "truth"
        )
        assert truth.binding.audience == ["reveal-on-settlement"]


def test_sealed_scenario_materializes_resolved_dependency_version_stacks(
    tmp_path,
    monkeypatch,
):
    app = _app(tmp_path)
    qq_user_id = "74014"
    client, stage_session_id = _platform_client(app, qq_user_id)
    account = app.state.account_store.get_by_qq_user_id(qq_user_id)
    rule = app.state.library_service.create_content_package(
        account.id,
        name="Lantern Rules",
        kind="rule",
        overlay=False,
        series_id=None,
        now=NOW,
    )
    background = app.state.library_service.create_content_package(
        account.id,
        name="Snow Frontier",
        kind="background",
        overlay=False,
        series_id=None,
        now=NOW,
    )
    rule_version = publish_content_package_fixture(app, rule.id, now=NOW)
    background_version = publish_content_package_fixture(app, background.id, now=NOW)
    draft_id = _install_draft(
        app,
        stage_session_id,
        "scenario",
        {
            "meta": {
                "title": "Pinned Crossing",
                "rulePackages": [{"package": "pkg.lantern", "version": "0.4.0"}],
                "backgroundPackages": [
                    {"package": "pkg.snow-frontier", "version": "1.2.0"}
                ],
            }
        },
    )
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        workspace = deepcopy(record.workspace)
        workspace["draftVersions"].extend(
            [
                {
                    "id": "draft_rule_pin",
                    "draftType": "rule-package",
                    "version": 1,
                    "content": {"meta": {"id": "pkg.lantern", "version": "0.4.0"}},
                    "entityVersionId": rule_version.id,
                },
                {
                    "id": "draft_background_pin",
                    "draftType": "background-package",
                    "version": 1,
                    "content": {
                        "meta": {"id": "pkg.snow-frontier", "version": "1.2.0"}
                    },
                    "entityVersionId": background_version.id,
                },
            ]
        )
        workspace.setdefault("buildWorkbench", {})["artifacts"] = [
            {
                "artifactId": "art_rule_pin",
                "kind": "artifact-package",
                "productType": "rule-package",
                "package": "pkg.lantern",
                "version": "0.4.0",
                "draftId": "draft_rule_pin",
            },
            {
                "artifactId": "art_background_pin",
                "kind": "artifact-package",
                "productType": "background-package",
                "package": "pkg.snow-frontier",
                "version": "1.2.0",
                "draftId": "draft_background_pin",
            },
        ]
        record.workspace = workspace

    _patch_seal_dependencies(monkeypatch)

    def readiness_with_dependency_versions(workspace, product_type, **kwargs):
        dependency_state = _dependency_pin_readiness(
            workspace,
            product_type,
            engine=kwargs.get("engine"),
            artifact_root=kwargs.get("artifact_root"),
        )
        return {
            "ready": not dependency_state["blockers"],
            "blockers": dependency_state["blockers"],
            "warnings": [],
            "resolvedDependencies": dependency_state["resolvedDependencies"],
        }

    monkeypatch.setattr(
        "trpg_service.api.build_workbench._workbench_readiness",
        readiness_with_dependency_versions,
    )

    sealed = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": draft_id},
    )

    assert sealed.status_code == 200
    assert sealed.json()["rowNative"]["status"] == "materialized"
    [scenario] = app.state.library_service.list_works(account.id).scenarios
    scenario_version = app.state.scenario_store.latest_version(scenario.id)
    assert scenario_version.rule_stack == [rule_version.id]
    assert scenario_version.background_stack == [background_version.id]


def test_sealed_scenario_derives_group_player_safe_supply_for_card_assist(
    tmp_path,
    monkeypatch,
):
    app = _app(tmp_path)
    qq_user_id = "74011"
    client, stage_session_id = _platform_client(app, qq_user_id)
    draft_id = _install_draft(
        app,
        stage_session_id,
        "scenario",
        {
            "meta": {"scenarioId": "scenario.safe-seal", "title": "Safe Seal"},
            "playerSetup": {
                "briefSpoilerFree": "SEALED_LOBBY_GROUP_CANARY",
                "hardConstraints": ["SEALED_PLAYER_SETUP_GROUP_CANARY"],
            },
            "privatePlot": "SEALED_SCENARIO_MAIN_GROUP_CANARY",
            "truth": {
                "text": "SEALED_REVEAL_CANARY",
                "revealOnSettlement": True,
            },
        },
    )
    _patch_seal_dependencies(monkeypatch)

    sealed = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": draft_id},
    )

    assert sealed.status_code == 200
    assert sealed.json()["rowNative"]["status"] == "materialized"
    account = app.state.account_store.get_by_qq_user_id(qq_user_id)
    [scenario] = app.state.library_service.list_works(account.id).scenarios
    version = app.state.scenario_store.latest_version(scenario.id)
    assert app.state.content_entry_store.documents_for_version(version.id) == [
        "lobby",
        "player-setup",
        "scenario",
    ]
    _, assist_context, fitness_content = _capture_player_safe_supply(
        app,
        qq_user_id,
        scenario,
    )

    for canary in (
        "SEALED_LOBBY_GROUP_CANARY",
        "SEALED_PLAYER_SETUP_GROUP_CANARY",
    ):
        assert canary in assist_context
        assert canary in fitness_content
    for canary in (
        "SEALED_SCENARIO_MAIN_GROUP_CANARY",
        "SEALED_REVEAL_CANARY",
    ):
        assert canary not in assist_context
        assert canary not in fitness_content
    lobby_entries = [
        bound
        for bound in app.state.content_entry_store.entries_for_version(version.id)
        if bound.binding.document == "lobby"
        and "SEALED_LOBBY_GROUP_CANARY"
        in json.dumps(_entry_payload(bound), ensure_ascii=False)
    ]
    assert len(lobby_entries) == 1
    assert lobby_entries[0].binding.audience == ["group"]


def test_freeform_seal_materializes_brief_only_player_safe_supply_and_self_build(
    tmp_path,
    monkeypatch,
):
    app = _app(tmp_path)
    qq_user_id = "74021"
    client, stage_session_id = _platform_client(app, qq_user_id)
    brief = "FREEFORM_BRIEF_ONLY_GROUP_CANARY"
    draft_id = _install_draft(
        app,
        stage_session_id,
        "scenario",
        {
            "meta": {
                "scenarioId": "scenario.freeform-safe-seal",
                "title": "Freeform Safe Seal",
                "contentMode": "freeform",
            },
            "hardConstraints": ["Respect declared table boundaries."],
            "playerSetup": {"briefSpoilerFree": brief},
            "freeformContent": {"prose": "Follow the table's questions."},
        },
    )
    _patch_seal_dependencies(monkeypatch)

    sealed = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": draft_id},
    )

    assert sealed.status_code == 200
    assert sealed.json()["rowNative"]["status"] == "materialized"
    account = app.state.account_store.get_by_qq_user_id(qq_user_id)
    [scenario] = app.state.library_service.list_works(account.id).scenarios
    version = app.state.scenario_store.latest_version(scenario.id)
    assert app.state.content_entry_store.documents_for_version(version.id) == [
        "lobby",
        "player-setup",
        "scenario",
    ]
    lobby = app.state.content_entry_service.reassemble(version.id, "lobby")
    player_setup = app.state.content_entry_service.reassemble(
        version.id,
        "player-setup",
    )
    assert lobby["contentMode"] == "freeform"
    assert lobby["briefSpoilerFree"] == brief
    assert lobby["castingOptions"] == []
    assert player_setup == {"playerSetup": {"briefSpoilerFree": brief}}
    safe_bindings = {
        (
            bound.binding.document,
            tuple(bound.binding.audience),
        )
        for bound in app.state.content_entry_store.entries_for_version(version.id)
        if bound.binding.document in {"lobby", "player-setup"}
    }
    assert ("lobby", ("group",)) in safe_bindings
    assert ("player-setup", ("group",)) in safe_bindings
    _, assist_context, fitness_content = _capture_player_safe_supply(
        app,
        qq_user_id,
        scenario,
    )
    assert brief in assist_context
    assert brief in fitness_content


def test_v2_group_lobby_import_supplies_card_assist_without_group_scenario(
    tmp_path,
):
    app = _app(tmp_path)
    qq_user_id = "74012"
    password = _provision(app, qq_user_id)
    client = TestClient(app)
    login = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert login.status_code == 200
    source = write_v2_scenario_package(
        tmp_path / "v2-player-safe",
        scenario={
            "meta": {
                "scenarioId": "V2_LOBBY_GROUP_CANARY",
                "title": "Imported Safe Supply",
            },
            "playerSetup": {
                "hardConstraints": ["V2_PLAYER_SETUP_GROUP_CANARY"],
            },
            "privatePlot": "V2_SCENARIO_MAIN_GROUP_CANARY",
        },
    )

    imported = client.post(
        "/platform/api/author/import",
        files={"file": (source.name, source.read_bytes(), "application/zip")},
    )

    assert imported.status_code == 201
    scenario = app.state.scenario_store.get(imported.json()["entity"]["id"])
    version = app.state.scenario_store.latest_version(scenario.id)
    _, assist_context, fitness_content = _capture_player_safe_supply(
        app,
        qq_user_id,
        scenario,
    )
    for canary in (
        "V2_LOBBY_GROUP_CANARY",
        "V2_PLAYER_SETUP_GROUP_CANARY",
    ):
        assert canary in assist_context
        assert canary in fitness_content
    assert "V2_SCENARIO_MAIN_GROUP_CANARY" not in assist_context
    assert "V2_SCENARIO_MAIN_GROUP_CANARY" not in fitness_content
    lobby_entries = [
        bound
        for bound in app.state.content_entry_store.entries_for_version(version.id)
        if bound.binding.document == "lobby"
        and "V2_LOBBY_GROUP_CANARY"
        in json.dumps(_entry_payload(bound), ensure_ascii=False)
    ]
    assert len(lobby_entries) == 1
    assert lobby_entries[0].binding.audience == ["group"]


def test_seal_without_player_safe_sections_persists_no_empty_derived_documents(
    tmp_path,
    monkeypatch,
):
    app = _app(tmp_path)
    qq_user_id = "74013"
    client, stage_session_id = _platform_client(app, qq_user_id)
    draft_id = _install_draft(
        app,
        stage_session_id,
        "scenario",
        {
            "meta": {"scenarioId": "scenario.no-safe", "title": "No Safe Supply"},
            "privatePlot": "ONLY_GROUP_SCENARIO_CANARY",
        },
    )
    _patch_seal_dependencies(monkeypatch)

    sealed = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": draft_id},
    )

    assert sealed.status_code == 200
    assert sealed.json()["rowNative"]["status"] == "materialized"
    account = app.state.account_store.get_by_qq_user_id(qq_user_id)
    [scenario] = app.state.library_service.list_works(account.id).scenarios
    version = app.state.scenario_store.latest_version(scenario.id)
    assert app.state.content_entry_store.documents_for_version(version.id) == ["scenario"]
    assert app.state.card_assist_service._public_content(version.id) == ""
    assert app.state.card_assist_service._fitness_content(version.id) == ""


def test_repeated_seal_reuses_entity_and_appends_version(tmp_path, monkeypatch):
    app = _app(tmp_path)
    client, stage_session_id = _platform_client(app, "75001")
    draft_id = _install_draft(
        app,
        stage_session_id,
        "scenario",
        {"meta": {"title": "复用实体"}, "chapter": {"text": "第一版"}},
    )
    _patch_seal_dependencies(monkeypatch)
    first = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": draft_id},
    )
    assert first.status_code == 200
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        workspace = deepcopy(record.workspace)
        record.status = "active"
        workspace["buildWorkbench"]["session"]["status"] = "active"
        workspace["buildWorkbench"]["session"]["sealedArtifactIds"] = []
        workspace["draftVersions"][0]["content"]["chapter"]["text"] = "第二版"
        record.workspace = workspace

    second = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": draft_id},
    )

    assert second.status_code == 200
    account = app.state.account_store.get_by_qq_user_id("75001")
    works = app.state.library_service.list_works(account.id)
    assert len(works.scenarios) == 1
    versions = app.state.scenario_store.versions_for(works.scenarios[0].id)
    assert [version.version for version in versions] == [1, 2]


def test_qq_only_owner_skips_entities_and_records_audit_event(tmp_path, monkeypatch):
    app = _app(tmp_path)
    entry = BuildWorkbenchSessionService(app.state.engine).ensure_workbench(
        group_id="100",
        owner_user_id="qq-without-platform-account",
        command_text="",
        now=NOW,
    )
    _install_draft(
        app,
        entry.stage_session_id,
        "scenario",
        {"meta": {"title": "QQ 旧入口"}},
    )
    client = TestClient(app)
    client.cookies.set("build_workbench_owner_token", entry.owner_token.token)
    _patch_seal_dependencies(monkeypatch)

    response = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario"},
    )

    assert response.status_code == 200
    assert app.state.scenario_store.list_all() == []
    with session_scope(app.state.engine) as session:
        audit = [
            dict(event.payload)
            for event in list_stage_session_events(session, entry.stage_session_id)
            if event.kind == "workbench-audit"
            and event.payload.get("event") == "row-native-materialization-skipped"
        ]
    assert len(audit) == 1
    assert audit[0]["reason"] == "platform_account_not_found"


def test_seal_does_not_bypass_revoked_creator_capability(tmp_path, monkeypatch):
    app = _app(tmp_path)
    client, stage_session_id = _platform_client(app, "76001")
    _install_draft(
        app,
        stage_session_id,
        "scenario",
        {"meta": {"title": "已收权作者"}},
    )
    account = app.state.account_store.get_by_qq_user_id("76001")
    app.state.account_store.set_flags(account.id, can_create=False, now=NOW)
    _patch_seal_dependencies(monkeypatch)
    readiness_calls = 0
    bundle_tools_calls = 0

    def counted_readiness(*args, **kwargs):
        nonlocal readiness_calls
        readiness_calls += 1
        return {"ready": True, "blockers": [], "warnings": []}

    def counted_bundle_tools(request):
        nonlocal bundle_tools_calls
        bundle_tools_calls += 1
        return FakeBundleTools()

    monkeypatch.setattr(
        "trpg_service.api.build_workbench._workbench_readiness",
        counted_readiness,
    )
    monkeypatch.setattr(
        "trpg_service.api.build_workbench._bundle_tools",
        counted_bundle_tools,
    )
    safe_client = TestClient(app, raise_server_exceptions=False)
    safe_client.cookies.update(client.cookies)

    response = safe_client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "creator_capability_required"}
    assert readiness_calls == 0
    assert bundle_tools_calls == 0
    assert app.state.scenario_store.list_all() == []


def test_materialization_failure_degrades_to_failed_status_without_breaking_seal(
    tmp_path,
    monkeypatch,
):
    app = _app(tmp_path)
    client, stage_session_id = _platform_client(app, "75001")
    draft_id = _install_draft(
        app,
        stage_session_id,
        "scenario",
        {"meta": {"title": "断链之城"}},
    )
    _patch_seal_dependencies(monkeypatch)

    class ExplodingMaterializer:
        def materialize(self, **kwargs):
            raise RuntimeError("boom")

    app.state.workbench_seal_materializer = ExplodingMaterializer()

    response = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": draft_id},
    )

    # 旧 seal 已成功提交,行式物化失败必须降级为 failed 而不是打断 seal,
    # 否则会话停在可重试态、每次重试都产一份孤儿 artifact。
    assert response.status_code == 200
    body = response.json()
    assert body["rowNative"] == {
        "status": "failed",
        "entityId": None,
        "versionId": None,
        "reason": "materialization_error",
    }
    assert body["scenarioBundle"]["artifactId"].startswith("art_legacy_")
    session_payload = client.get("/build-workbench/api/session").json()
    assert session_payload["session"]["status"] == "sealed"
    assert app.state.scenario_store.list_all() == []
