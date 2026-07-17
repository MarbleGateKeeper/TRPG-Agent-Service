import json
from pathlib import Path

from trpg_service.config import Settings
from trpg_service.diagnostics import (
    build_diagnostics_report,
    build_napcat_runtime_diagnostics,
    build_stage_session_diagnostics,
)
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.inbound_queue import InboundQueueStore
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_or_create_stage_session,
    update_stage_session_workspace,
    upsert_group_stage_route,
    upsert_private_stage_route,
)


class FakeNapCatDispatcher:
    connected = True


class FakeNapCatBroker:
    pending_count = 2


class FakeNapCatScheduler:
    busy_count = 1


def test_napcat_runtime_diagnostics_counts_status_without_raw_text(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'diag-runtime.db'}")
    create_tables(engine)
    store = InboundQueueStore(engine)
    store.enqueue_event(
        platform="napcat",
        scope="group",
        group_id="100",
        user_id="200",
        message_id="diag_1",
        text="NeverLeak",
        raw={"raw_message": "NeverLeak"},
        attachments=[],
        route_stage="build-world",
        route_text="NeverLeak",
    )

    result = build_napcat_runtime_diagnostics(
        engine,
        dispatcher=FakeNapCatDispatcher(),
        broker=FakeNapCatBroker(),
        scheduler=FakeNapCatScheduler(),
    )

    assert result["connected"] is True
    assert result["broker"] == {"pending": 2}
    assert result["scheduler"] == {"busyConversations": 1}
    assert result["queue"]["pending"] == 1
    assert result["jobs"] == {}
    assert result["outbox"] == {}
    assert "NeverLeak" not in str(result)


def test_diagnostics_report_marks_local_napcat_without_token_as_warning(tmp_path):
    settings = Settings(
        trpg_skill_source=Path(r"D:\Workspace\TRPG Discussion"),
        trpg_artifact_root=tmp_path / "artifacts",
        trpg_db_url="sqlite:///data/trpg-service.db",
        model_provider="openai-compatible",
        openai_api_key="sk-test",
        openai_model="gpt-test",
        web_search_provider="bridge",
        web_search_endpoint_url="",
        napcat_access_token="",
    )

    report = build_diagnostics_report(settings)

    assert report["ok"] is True
    assert report["checks"]["model"]["status"] == "ok"
    assert report["checks"]["model"]["responseCacheEnabled"] is True
    assert report["checks"]["napcat"]["status"] == "warning"
    assert report["checks"]["napcat"]["message"] == (
        "NAPCAT_ACCESS_TOKEN is required; when unset, NapCat websocket "
        "connections are rejected."
    )
    assert report["checks"]["adminApi"] == {
        "status": "warning",
        "adminTokenConfigured": False,
        "message": (
            "ADMIN_API_TOKEN is unset; artifact write endpoints are disabled "
            "until an administrator token is configured."
        ),
        "nextAction": "Set ADMIN_API_TOKEN before using artifact import or upload endpoints.",
    }
    assert report["checks"]["webSearch"]["status"] == "warning"
    assert report["checks"]["webSearch"]["message"] == (
        "WEB_SEARCH_PROVIDER=bridge but WEB_SEARCH_ENDPOINT_URL is unset; "
        "model-directed search_web calls will return a disabled result."
    )
    assert report["checks"]["webSearch"]["nextAction"] == (
        "Set WEB_SEARCH_PROVIDER=openai-responses to use OpenAI Responses hosted "
        "web search with OPENAI_API_KEY/OPENAI_MODEL, set WEB_SEARCH_OPENAI_API_KEY "
        "and WEB_SEARCH_OPENAI_MODEL for an independent search backend, or set "
        "WEB_SEARCH_ENDPOINT_URL for a custom bridge."
    )
    assert report["checks"]["storage"] == {
        "status": "ok",
        "dbConfigured": True,
        "dbBackend": "sqlite",
        "artifactRootConfigured": True,
        "artifactRootName": "artifacts",
        "artifactRootExists": False,
        "message": "Storage paths are configured.",
    }
    assert "sk-test" not in str(report)
    assert "D:\\Workspace\\TRPG Service Workspace\\data\\artifacts" not in str(
        report["checks"]["storage"]
    )
    assert "sqlite:///data/trpg-service.db" not in str(report["checks"]["storage"])
    assert "D:\\Workspace\\TRPG Discussion" not in json.dumps(
        report,
        ensure_ascii=False,
    )
    assert "path" not in report["checks"]["skillSource"]
    assert report["checks"]["skillSource"]["configured"] is True


def test_diagnostics_report_marks_configured_admin_token_as_ok(tmp_path):
    settings = Settings(
        trpg_db_url=f"sqlite:///{tmp_path / 'diag-admin.db'}",
        model_provider="fake",
        web_search_provider="bridge",
        admin_api_token="secret-admin",
    )

    report = build_diagnostics_report(settings)

    assert report["checks"]["adminApi"] == {
        "status": "ok",
        "adminTokenConfigured": True,
        "message": "ADMIN_API_TOKEN is configured for artifact write endpoints.",
    }
    assert "secret-admin" not in str(report)


def test_diagnostics_report_accepts_openai_responses_search_with_openai_credentials():
    settings = Settings(
        model_provider="openai-compatible",
        openai_api_key="sk-test",
        openai_model="gpt-test",
        web_search_provider="openai-responses",
    )

    report = build_diagnostics_report(settings)

    assert report["ok"] is True
    assert report["checks"]["webSearch"] == {
        "status": "ok",
        "provider": "openai-responses",
        "enabled": True,
        "usesDedicatedOpenAIConfig": False,
        "message": (
            "OpenAI Responses hosted web search can use the configured "
            "OPENAI_API_KEY and OPENAI_MODEL."
        ),
    }


def test_diagnostics_report_prefers_dedicated_openai_search_credentials():
    settings = Settings(
        model_provider="openai-compatible",
        openai_api_key="sk-main",
        openai_model="roleplay-model",
        web_search_provider="openai-responses",
        web_search_openai_api_key="sk-search",
        web_search_openai_model="gpt-search",
    )

    report = build_diagnostics_report(settings)

    assert report["ok"] is True
    assert report["checks"]["webSearch"] == {
        "status": "ok",
        "provider": "openai-responses",
        "enabled": True,
        "usesDedicatedOpenAIConfig": True,
        "message": (
            "OpenAI Responses hosted web search can use the configured "
            "WEB_SEARCH_OPENAI_API_KEY and WEB_SEARCH_OPENAI_MODEL."
        ),
    }
    assert "sk-main" not in str(report)
    assert "sk-search" not in str(report)


def test_diagnostics_report_fails_openai_provider_without_model_or_key():
    settings = Settings(
        model_provider="openai-compatible",
        openai_api_key="",
        openai_model="",
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["ok"] is False
    assert report["checks"]["model"]["status"] == "error"
    assert report["checks"]["model"]["missing"] == ["OPENAI_API_KEY", "OPENAI_MODEL"]


def test_diagnostics_report_exposes_disabled_model_response_cache():
    settings = Settings(
        model_provider="fake",
        model_response_cache_enabled=False,
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["checks"]["model"]["responseCacheEnabled"] is False


def test_build_diagnostics_report_includes_redacted_operations_section(tmp_path):
    settings = Settings(
        trpg_db_url=f"sqlite:///{tmp_path / 'diag.db'}",
        model_provider="fake",
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert "operations" in report
    assert set(report["operations"]) >= {"build", "run", "sessions"}
    assert "prepare" not in report["operations"]
    assert str(tmp_path) not in json.dumps(report["operations"], ensure_ascii=False)


def test_build_diagnostics_report_includes_playability_operations_summary(tmp_path):
    db_path = tmp_path / "diag-playability.db"
    engine = create_sqlite_engine(f"sqlite:///{db_path}")
    create_tables(engine)
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_diag_playability",
                stage="build-world",
                scope="group",
                group_id="NeverLeakGroup",
                user_id="NeverLeakUser",
                status="active",
                workspace={
                    "draftVersions": [
                        {
                            "id": "draft_diag_playability",
                            "draftType": "scenario",
                            "version": 1,
                            "content": {
                                "privateDraft": "NeverLeak full draft content",
                                "localPath": "F:\\secret\\draft.md",
                                "apiKey": "sk-never-leak-api-key",
                            },
                        }
                    ],
                    "buildWorkbench": {
                        "session": {"productType": "scenario"},
                        "privateNotes": "NeverLeak playability notes",
                        "playability": {
                            "contracts": [],
                            "playUnitGraphs": [],
                            "generationContracts": [],
                            "semanticGateReports": [],
                        },
                    },
                },
            )
        )
    settings = Settings(
        trpg_db_url=f"sqlite:///{db_path}",
        model_provider="fake",
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["operations"]["build"]["playability"] == {
        "missingContracts": 1,
        "missingGraphs": 1,
        "staleReports": 0,
        "blockingIssues": 0,
        "importantWarnings": 0,
        "notApplicable": 0,
        "generationContractMissing": 0,
        "aiReadPlanOmissions": 0,
        "affectedUnits": 0,
        "topObligations": [],
    }
    serialized = json.dumps(report["operations"], ensure_ascii=False)
    for sentinel in (
        "NeverLeak",
        "F:\\secret",
        "sk-never-leak-api-key",
        "full draft content",
    ):
        assert sentinel not in serialized


def test_stage_session_diagnostics_include_build_workbench_status_summary(tmp_path):
    db_path = tmp_path / "diagnostics-build-workbench.db"
    engine = create_sqlite_engine(f"sqlite:///{db_path}")
    create_tables(engine)
    with session_scope(engine) as session:
        for status in ("active", "sealed", "expired", "archived"):
            session.add(
                StageSessionRecord(
                    id=f"stg_build_{status}",
                    stage="build-world",
                    scope="group",
                    group_id=f"group_{status}",
                    user_id="owner",
                    status=status,
                    workspace={},
                )
            )
        session.add(
            StageSessionRecord(
                id="stg_prepare_active",
                stage="prepare-world",
                scope="group",
                group_id="group_prepare",
                user_id=None,
                status="active",
                workspace={},
            )
        )

    report = build_stage_session_diagnostics(engine)

    assert report["buildWorkbench"] == {
        "active": 1,
        "sealed": 1,
        "expired": 1,
        "archived": 1,
    }


def test_diagnostics_report_includes_stage_session_counts_without_content(tmp_path):
    db_path = tmp_path / "diagnostics.db"
    engine = create_sqlite_engine(f"sqlite:///{db_path}")
    create_tables(engine)
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        update_stage_session_workspace(
            session,
            stage_session,
            {
                "summaries": [{"summary": "NeverLeak prepare summary"}],
                "notes": [{"note": "NeverLeak note"}],
                "_runtimeContext": {"groupId": "100"},
                "prepareWorkspace": {
                    "sealedPreparedBundle": {"artifactId": "art_NeverLeak"}
                },
            },
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "inbound",
            {"text": "NeverLeak player text"},
        )
        stage_session_id = stage_session.id
    settings = Settings(
        trpg_db_url=f"sqlite:///{db_path}",
        model_provider="fake",
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["stageSessions"] == {
        "total": 1,
        "truncated": False,
        "active": 1,
        "byStage": {"prepare-world": 1},
        "buildWorkbench": {
            "active": 0,
            "sealed": 0,
            "expired": 0,
            "archived": 0,
        },
        "events": {"total": 1, "byKind": {"inbound": 1}},
        "routes": {
            "groupActive": 0,
            "privateActive": 0,
            "byStage": {},
        },
        "workspace": {
            "withSummaries": 1,
            "withDraftVersions": 0,
            "withMaterials": 0,
            "withNotes": 1,
            "withSealedArtifacts": 1,
            "withRuntimeContext": 1,
            "summaryPressure": {
                "withRecommendedSummary": 0,
                "withRequiredSummary": 0,
                "maxUnsummarizedInboundEvents": 1,
            },
        },
        "sessions": [
            {
                "id": stage_session_id,
                "stage": "prepare-world",
                "scope": "group",
                "status": "active",
                "eventCount": 1,
                "workspace": {
                    "hasSummaries": True,
                    "draftVersionCount": 0,
                    "materialCount": 0,
                    "noteCount": 1,
                    "hasSealedArtifacts": True,
                    "hasRuntimeContext": True,
                    "stageWorkspaces": ["prepareWorkspace"],
                    "summaryPressure": {
                        "totalInboundEvents": 1,
                        "unsummarizedInboundEvents": 1,
                        "summaryRecommended": False,
                        "summaryRequired": False,
                    },
                },
            }
        ],
    }
    assert "NeverLeak" not in str(report)


def test_diagnostics_report_includes_summary_pressure_without_event_ids(tmp_path):
    db_path = tmp_path / "diagnostics-summary-pressure.db"
    engine = create_sqlite_engine(f"sqlite:///{db_path}")
    create_tables(engine)
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="NeverLeakGroup",
            user_id=None,
        )
        update_stage_session_workspace(
            session,
            stage_session,
            {
                "summaries": [
                    {
                        "summary": "NeverLeak covered authoring notes",
                        "sourceEventIds": ["NeverLeakMessage0"],
                    }
                ]
            },
        )
        for index in range(11):
            append_stage_session_event(
                session,
                stage_session.id,
                "inbound",
                {
                    "messageId": f"NeverLeakMessage{index}",
                    "text": f"NeverLeak authoring detail {index}",
                },
            )
        stage_session_id = stage_session.id
    settings = Settings(
        trpg_db_url=f"sqlite:///{db_path}",
        model_provider="fake",
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["stageSessions"]["workspace"]["summaryPressure"] == {
        "withRecommendedSummary": 1,
        "withRequiredSummary": 1,
        "maxUnsummarizedInboundEvents": 10,
    }
    assert report["stageSessions"]["buildWorkbench"] == {
        "active": 1,
        "sealed": 0,
        "expired": 0,
        "archived": 0,
    }
    assert report["stageSessions"]["sessions"] == [
        {
            "id": stage_session_id,
            "stage": "build-world",
            "scope": "group",
            "status": "active",
            "eventCount": 11,
            "workspace": {
                "hasSummaries": True,
                "draftVersionCount": 0,
                "materialCount": 0,
                "noteCount": 0,
                "hasSealedArtifacts": False,
                "hasRuntimeContext": False,
                "stageWorkspaces": [],
                "summaryPressure": {
                    "totalInboundEvents": 11,
                    "unsummarizedInboundEvents": 10,
                    "summaryRecommended": True,
                    "summaryRequired": True,
                },
            },
        }
    ]
    assert "NeverLeak" not in str(report)


def test_diagnostics_report_includes_stage_route_counts_without_qq_ids(tmp_path):
    db_path = tmp_path / "diagnostics-routes.db"
    engine = create_sqlite_engine(f"sqlite:///{db_path}")
    create_tables(engine)
    with session_scope(engine) as session:
        upsert_group_stage_route(session, "NeverLeakGroup", "prepare-world")
        upsert_private_stage_route(
            session,
            "NeverLeakUser",
            "NeverLeakGroup",
            "prepare-world",
        )
    settings = Settings(
        trpg_db_url=f"sqlite:///{db_path}",
        model_provider="fake",
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["stageSessions"]["routes"] == {
        "groupActive": 1,
        "privateActive": 1,
        "byStage": {"prepare-world": 2},
    }
    assert "NeverLeak" not in str(report)


def test_diagnostics_report_handles_uninitialized_stage_session_tables(tmp_path):
    settings = Settings(
        trpg_db_url=f"sqlite:///{tmp_path / 'fresh.db'}",
        model_provider="fake",
        web_search_provider="bridge",
    )

    report = build_diagnostics_report(settings)

    assert report["stageSessions"] == {
        "total": 0,
        "truncated": False,
        "active": 0,
        "byStage": {},
        "buildWorkbench": {
            "active": 0,
            "sealed": 0,
            "expired": 0,
            "archived": 0,
        },
        "events": {"total": 0, "byKind": {}},
        "routes": {
            "groupActive": 0,
            "privateActive": 0,
            "byStage": {},
        },
        "workspace": {
            "withSummaries": 0,
            "withDraftVersions": 0,
            "withMaterials": 0,
            "withNotes": 0,
            "withSealedArtifacts": 0,
            "withRuntimeContext": 0,
            "summaryPressure": {
                "withRecommendedSummary": 0,
                "withRequiredSummary": 0,
                "maxUnsummarizedInboundEvents": 0,
            },
        },
        "sessions": [],
    }
