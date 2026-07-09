import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from tests.support.packages import (
    write_v2_prepared_session_package,
    write_v2_rule_package,
    write_v2_scenario_package,
)
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageReader,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    AudienceContext,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.stage_sessions.conversation_tools import StageConversationTools
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.service import (
    InMemoryStageSessionService as _InMemoryStageSessionService,
)
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools
from trpg_service.storage.artifact_repository import add_artifact
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord, StageSessionRecord
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_or_create_stage_session,
    list_stage_session_events,
    update_stage_session_workspace,
)


class QueueProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.responses.pop(0))


def InMemoryStageSessionService(*args, **kwargs):
    kwargs.setdefault("debug_snapshots", True)
    return _InMemoryStageSessionService(*args, **kwargs)


def _prompt_section(request, heading: str) -> dict:
    for message in request.messages:
        content = message.get("content")
        if not isinstance(content, str):
            continue
        if content.startswith(f"{heading}\n"):
            return json.loads(content.split("\n", 1)[1])
    raise AssertionError(f"request did not include {heading}")


def _workspace_for_artifact_import() -> dict:
    return {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}


def _register_package_artifact(engine, artifact_id: str, package_path: Path) -> str:
    payload = package_path.read_bytes()
    with session_scope(engine) as session:
        add_artifact(
            session,
            ArtifactRecord(
                id=artifact_id,
                kind="artifact-package",
                project_id=None,
                path=str(package_path),
                sha256=hashlib.sha256(payload).hexdigest(),
                size_bytes=len(payload),
                validation_status="valid",
                validation_report=None,
                source={
                    "type": "build-world-stage",
                    "groupId": "100",
                    "ownerUserId": "200",
                },
            ),
        )
    return artifact_id


def _write_v2_background_package(root: Path) -> tuple[Path, dict]:
    content = {
        "meta": {"id": "bg.snow-frontier", "title": "Snow Frontier"},
        "canon": {"places": ["North Gate"], "factions": ["Glass Cartographers"]},
    }
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="background-package",
            schema_version="1.0",
            id="bg.snow-frontier",
            title="Snow Frontier",
            stage=PackageStage(produced_by="build", handoff_to="none"),
            primary_member_id="background.main",
            created_at=datetime(2026, 7, 3, tzinfo=UTC),
            source={"type": "test-builder"},
            capabilities={"backgroundPackage": {"mainMemberId": "background.main"}},
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id="background.main",
                path="content/background-package.json",
                role="background-package",
                media_type="application/json",
                schema="background-package",
                sha256="",
                size_bytes=0,
                summary="Background package.",
                audiences=(MemberAudience("group"),),
            )
        ],
        read_profiles={
            "prepare": ReadProfile(
                read=(ReadPlanEntry(ref="background.main", inline="summary"),)
            )
        },
        provenance={"producingStage": "build"},
        member_contents={"background.main": content},
    )
    package = ArtifactPackageWriter(root).write(
        spec,
        file_name="bg.snow-frontier.artifact-package.zip",
    )
    return package.path, content


def _write_v2_campaign_package(root: Path) -> tuple[Path, dict]:
    content = {
        "meta": {"campaignId": "camp_snow", "schemaVersion": "0.1"},
        "worldState": {"basePins": ["bg.snow"], "overlay": {"clock": "winter"}},
        "party": [{"id": "pc_1", "name": "灰羽", "stats": {}}],
        "scenarioLog": [
            {"scenarioId": "scn_1", "status": "played", "recap": "首局收官。"}
        ],
        "standingConfig": {"safety": {"stopSignal": "暂停"}},
        "promotionLog": [
            {
                "promoted": "ext_old",
                "intoPackage": "pkg.old",
                "versionBump": "0.1",
                "packageKind": "background-package",
                "when": "2026-07-01T00:00:00+00:00",
                "by": "100",
            }
        ],
    }
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="campaign",
            schema_version="0.1",
            id="camp.snow-frontier",
            title="Snow Frontier Campaign",
            stage=PackageStage(produced_by="run", handoff_to="build"),
            primary_member_id="campaign.main",
            created_at=datetime(2026, 7, 3, tzinfo=UTC),
            source={"type": "run-world-stage", "groupId": "100"},
            capabilities={"campaign": {"campaignMemberId": "campaign.main"}},
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id="campaign.main",
                path="content/campaign.json",
                role="campaign",
                media_type="application/json",
                schema="campaign",
                sha256="",
                size_bytes=0,
                summary="Campaign state.",
                audiences=(MemberAudience("group"),),
            ),
            ArtifactMember(
                id="provenance.run",
                path="content/provenance-run.json",
                role="provenance",
                media_type="application/json",
                schema=None,
                sha256="",
                size_bytes=0,
                summary="Run provenance.",
                audiences=(MemberAudience("group"),),
            ),
            ArtifactMember(
                id="validation.campaign",
                path="audit/validation-campaign.json",
                role="validation-report",
                media_type="application/json",
                schema=None,
                sha256="",
                size_bytes=0,
                summary="Campaign validation.",
                audiences=(MemberAudience("group"),),
            ),
        ],
        read_profiles={
            "build": ReadProfile(
                read=(ReadPlanEntry(ref="campaign.main", inline="full"),)
            )
        },
        provenance={"producingStage": "run"},
        member_contents={
            "campaign.main": content,
            "provenance.run": {"producingStage": "run"},
            "validation.campaign": {"status": "valid", "checks": []},
        },
    )
    package = ArtifactPackageWriter(root).write(
        spec,
        file_name="camp.snow-frontier.artifact-package.zip",
    )
    return package.path, content


def _register_campaign_artifact(
    engine,
    artifact_id: str,
    package_path: Path,
    *,
    group_id: str = "100",
) -> str:
    payload = package_path.read_bytes()
    manifest = ArtifactPackageReader(package_path).manifest().to_json_dict()
    with session_scope(engine) as session:
        add_artifact(
            session,
            ArtifactRecord(
                id=artifact_id,
                kind="artifact-package",
                project_id=None,
                path=str(package_path),
                sha256=hashlib.sha256(payload).hexdigest(),
                size_bytes=len(payload),
                validation_status="valid",
                validation_report={"status": "valid", "checks": []},
                package_format_version=manifest["artifactFormatVersion"],
                package_kind=manifest["packageKind"],
                domain_type=manifest["domainType"],
                stage_produced_by=manifest["stage"]["producedBy"],
                stage_handoff_to=manifest["stage"]["handoffTo"],
                primary_member_id=manifest["primaryMemberId"],
                manifest=manifest,
                group_id=group_id,
                owner_user_id="200",
                source={
                    "type": "run-world-stage",
                    "groupId": group_id,
                    "campaignId": "camp_snow",
                },
            ),
        )
    return artifact_id


def test_import_bundle_as_draft_scenario_roundtrip(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'import-scenario.db'}")
    create_tables(engine)
    package_path = write_v2_scenario_package(tmp_path / "packages")
    artifact_id = _register_package_artifact(engine, "art_import_scenario", package_path)
    tools = StageWorkspaceTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = _workspace_for_artifact_import()

    result = tools.import_bundle_as_draft({"artifactId": artifact_id}, workspace)

    assert result["ok"] is True
    latest = workspace["draftVersions"][-1]
    assert result["draftId"] == latest["id"]
    assert result["version"] == 1
    assert latest["draftType"] == "scenario"
    assert latest["title"] == "Test Scenario"
    assert latest["content"]["meta"]["scenarioId"] == "scenario.test"
    assert {entry["key"] for entry in result["sections"]} >= {
        "meta",
        "scenes",
        "playerSetup",
    }


def test_import_bundle_as_draft_background_package_roundtrip(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'import-background.db'}")
    create_tables(engine)
    package_path, content = _write_v2_background_package(tmp_path / "packages")
    artifact_id = _register_package_artifact(engine, "art_import_background", package_path)
    tools = StageWorkspaceTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = _workspace_for_artifact_import()

    result = tools.import_bundle_as_draft({"artifactId": artifact_id}, workspace)

    assert result["ok"] is True
    latest = workspace["draftVersions"][-1]
    assert latest["draftType"] == "background-package"
    assert latest["title"] == "Snow Frontier"
    assert latest["content"] == content
    assert {entry["key"] for entry in result["sections"]} >= {"meta", "canon"}


def test_import_bundle_as_draft_rule_package_roundtrip(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'import-rule.db'}")
    create_tables(engine)
    package_path = write_v2_rule_package(
        tmp_path / "packages",
        package_id="risk-die",
        controlled_paths=("content/moves.json",),
    )
    artifact_id = _register_package_artifact(engine, "art_import_rule", package_path)
    tools = StageWorkspaceTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = _workspace_for_artifact_import()

    result = tools.import_bundle_as_draft({"artifactId": artifact_id}, workspace)

    assert result["ok"] is True
    latest = workspace["draftVersions"][-1]
    package = latest["content"]
    assert latest["draftType"] == "rule-package"
    assert latest["title"] == "risk-die"
    assert package["manifest"]["id"] == "risk-die"
    assert "content/engine.py" in package["files"]
    assert "content/rules.md" in package["files"]
    assert "content/moves.json" in package["fileContents"]
    assert package["fileContents"]["content/engine.py"].startswith("def resolve")
    assert package["fileContents"]["content/moves.json"] == (
        "controlled content for content/moves.json"
    )


def test_import_bundle_as_draft_errors(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'import-errors.db'}")
    create_tables(engine)
    tools = StageWorkspaceTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = _workspace_for_artifact_import()

    missing = tools.import_bundle_as_draft({"artifactId": "art_missing"}, workspace)

    assert missing["reason"] == "artifact_not_found"
    assert "hint" in missing

    package_path = write_v2_prepared_session_package(tmp_path / "packages")
    artifact_id = _register_package_artifact(engine, "art_import_prepared", package_path)
    unsupported = tools.import_bundle_as_draft({"artifactId": artifact_id}, workspace)

    assert unsupported["reason"] == "unsupported_domain_type"
    assert "hint" in unsupported


def test_record_camp_promotion_appends_log_and_writes_new_campaign_package(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'promote-camp.db'}")
    create_tables(engine)
    package_path, original_camp = _write_v2_campaign_package(tmp_path / "packages")
    artifact_id = _register_campaign_artifact(engine, "art_camp_promote", package_path)
    tools = StageWorkspaceTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = _workspace_for_artifact_import()

    result = tools.record_camp_promotion(
        {
            "campArtifactId": artifact_id,
            "entries": [
                {
                    "promoted": "ext_blade",
                    "intoPackage": "pkg.rules",
                    "versionBump": "0.2",
                    "packageKind": "rule-engine",
                }
            ],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["sourceArtifactId"] == artifact_id
    assert result["promotionLogCount"] == 2
    with session_scope(engine) as session:
        record = session.get(ArtifactRecord, result["artifactId"])
        promoted_path = Path(record.path)
        if not promoted_path.is_absolute():
            promoted_path = tmp_path / "artifacts" / promoted_path
        record_snapshot = {
            "domainType": record.domain_type,
            "stageProducedBy": record.stage_produced_by,
            "stageHandoffTo": record.stage_handoff_to,
            "source": record.source,
            "path": record.path,
        }
    assert record_snapshot["domainType"] == "campaign"
    assert record_snapshot["stageProducedBy"] == "build"
    assert record_snapshot["stageHandoffTo"] == "build"
    assert record_snapshot["source"]["type"] == "build-world-stage"
    assert record_snapshot["source"]["groupId"] == "100"
    assert record_snapshot["source"]["sourceArtifactId"] == artifact_id

    reader = ArtifactPackageReader(promoted_path)
    camp = reader.read_member(
        "campaign.main",
        AudienceContext(group_id="100", user_id="200", roles=frozenset({"group"})),
    ).json
    assert camp["meta"] == original_camp["meta"]
    assert camp["worldState"] == original_camp["worldState"]
    assert camp["promotionLog"][0] == original_camp["promotionLog"][0]
    promoted = camp["promotionLog"][1]
    assert {
        key: promoted[key]
        for key in ("promoted", "intoPackage", "versionBump", "packageKind", "by")
    } == {
        "promoted": "ext_blade",
        "intoPackage": "pkg.rules",
        "versionBump": "0.2",
        "packageKind": "rule-engine",
        "by": "200",
    }
    assert promoted["when"].endswith("+00:00")


def test_record_camp_promotion_rejects_invalid_entry_and_invisible_camp(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'promote-camp-errors.db'}")
    create_tables(engine)
    package_path, _original_camp = _write_v2_campaign_package(tmp_path / "packages")
    artifact_id = _register_campaign_artifact(engine, "art_camp_promote", package_path)
    other_artifact_id = _register_campaign_artifact(
        engine,
        "art_camp_other",
        package_path,
        group_id="999",
    )
    tools = StageWorkspaceTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = _workspace_for_artifact_import()

    invalid = tools.record_camp_promotion(
        {
            "campArtifactId": artifact_id,
            "entries": [
                {
                    "promoted": "ext_blade",
                    "versionBump": "0.2",
                    "packageKind": "rule-engine",
                }
            ],
        },
        workspace,
    )
    invisible = tools.record_camp_promotion(
        {
            "campArtifactId": other_artifact_id,
            "entries": [
                {
                    "promoted": "ext_blade",
                    "intoPackage": "pkg.rules",
                    "versionBump": "0.2",
                    "packageKind": "rule-engine",
                }
            ],
        },
        workspace,
    )

    assert invalid["ok"] is False
    assert invalid["reason"] == "invalid_promotion_entry"
    assert "hint" in invalid
    assert invisible == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": other_artifact_id,
    }


async def test_stage_workspace_tools_persist_summary_draft_and_material_index():
    provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": "Authors want a dragon-only world with lineage politics.",
                            "sourceEventIds": ["sev_1"],
                        },
                        {
                            "id": "draft_1",
                            "tool": "save_draft_version",
                            "draftType": "scenario",
                            "title": "Lineage Senate opening draft",
                            "content": {"premise": "dragon clans govern through memory rites"},
                            "sourceEventIds": ["sev_1"],
                        },
                        {
                            "id": "material_1",
                            "tool": "register_authoring_material",
                            "material": {
                                "id": "mat_1",
                                "kind": "external-text",
                                "title": "User-provided dragon court notes",
                                "summary": "Court etiquette and clan vows.",
                            },
                        },
                    ]
                }
            ),
            "I have kept the world notes, draft, and material index in view.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Create a dragon-only political fantasy world.",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    assert result.public_replies == [
        "I have kept the world notes, draft, and material index in view."
    ]
    assert service.workspace["summaries"] == [
        {
            "summary": "Authors want a dragon-only world with lineage politics.",
            "sourceEventIds": ["sev_1"],
        }
    ]
    assert service.workspace["draftVersions"][0]["version"] == 1
    assert service.workspace["draftVersions"][0]["draftType"] == "scenario"
    assert service.workspace["draftVersions"][0]["content"] == {
        "premise": "dragon clans govern through memory rites"
    }
    assert service.workspace["materialIndex"] == [
        {
            "id": "mat_1",
            "kind": "external-text",
            "title": "User-provided dragon court notes",
            "summary": "Court etiquette and clan vows.",
        }
    ]


async def test_persisted_stage_workspace_is_injected_into_followup_model_prompt(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-workspace.db'}")
    create_tables(engine)
    first_provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": "The table is preparing a self-built character.",
                        }
                    ]
                }
            ),
            "Noted.",
        ]
    )
    first_service = InMemoryStageSessionService(
        provider=first_provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )
    await first_service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="I want to build my own character.",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    second_provider = QueueProvider(["I still remember the preparation direction."])
    second_service = InMemoryStageSessionService(
        provider=second_provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )
    await second_service.handle_inbound(
        StageInbound(
            stage="prepare-world",
            scope="group",
            text="Continue from where we stopped.",
            group_id="100",
            user_id="200",
            message_id="m2",
            raw={},
        )
    )

    first_prompt = "\n".join(
        message["content"] for message in second_provider.requests[0].messages
    )
    assert "STAGE_WORKSPACE" in first_prompt
    assert "The table is preparing a self-built character." in first_prompt

    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        assert stage_session.workspace["summaries"][0]["summary"] == (
            "The table is preparing a self-built character."
        )


async def test_stage_workspace_prompt_injects_indexes_without_large_draft_bodies(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-workspace-index.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        stage_session.workspace = {
            "summaries": [{"summary": "Keep lineage politics in focus."}],
            "materialIndex": [
                {
                    "id": "mat_full_lore",
                    "kind": "external-text",
                    "title": "Long lore packet",
                    "summary": "A lore packet about rites.",
                    "status": "read",
                    "lastRead": {
                        "requestId": "read_lore",
                        "status": "readable",
                        "kind": "url",
                        "truncated": False,
                    },
                    "text": "NEVER_PROMPT_MATERIAL_BODY",
                }
            ],
            "draftVersions": [
                {
                    "id": "draft_full_scenario",
                    "draftType": "scenario",
                    "version": 7,
                    "title": "Current scenario",
                    "content": {"body": "NEVER_PROMPT_DRAFT_BODY"},
                    "validation": {"ok": True},
                    "sourceEventIds": ["sev_1"],
                }
            ],
            "buildWorkspace": {
                "draftArtifacts": {
                    "scenario": {
                        "draftId": "draft_full_scenario",
                        "version": 7,
                    }
                },
                "sourceScenario": {
                    "artifactId": "art_source_keep",
                    "path": r"C:\Projects\TRPG-Service\private\source.zip",
                },
                "sealedScenarioBundle": {
                    "artifactId": "art_prompt_hidden",
                    "path": r"C:\Projects\TRPG-Service\private\sealed.zip",
                },
                "confirmationLedger": {
                    "productType": "scenario",
                    "milestones": {
                        "scope_budget": {
                            "kind": "scope_budget",
                            "status": "confirmed",
                            "summary": "Author accepted a tight scope.",
                            "sourceEventIds": ["sev_scope"],
                            "rawTranscript": "NEVER_PROMPT_LEDGER_RAW",
                        }
                    },
                    "requiredConfirmations": [
                        {
                            "kind": "difficulty-presets",
                            "status": "confirmed",
                            "summary": "Author accepted normal difficulty.",
                            "sourceEventIds": ["sev_diff"],
                        }
                    ],
                    "clearanceItems": [
                        {
                            "id": "fact_gate_name",
                            "kind": "pending-review-fact",
                            "status": "resolved",
                            "summary": "Gate name confirmed.",
                            "sourceEventIds": ["sev_clear"],
                        }
                    ],
                },
                "confirmationLedgers": {
                    "rule-package": {
                        "productType": "rule-package",
                        "milestones": {},
                        "requiredConfirmations": [
                            {
                                "kind": "rule-package-input-scope",
                                "status": "confirmed",
                                "summary": "Author accepted the rule package scope.",
                                "sourceEventIds": ["sev_rule_scope"],
                                "rawTranscript": "NEVER_PROMPT_RULE_LEDGER_RAW",
                            }
                        ],
                        "clearanceItems": [],
                    }
                },
            },
            "prepareWorkspace": {
                "confirmationLedger": {
                    "productType": "prepare-session",
                    "table": {
                        "summary": "Table confirmed characters, safety, and difficulty.",
                        "sourceEventIds": ["sev_table"],
                        "rawTranscript": "NEVER_PROMPT_PREPARE_LEDGER_RAW",
                    }
                }
            },
            "workspaceIndex": {
                "decisions": [
                    {
                        "id": "dec_dragon_senate",
                        "stage": "build-world",
                        "title": "Dragon senate tone",
                        "status": "confirmed",
                        "summary": "Keep the politics formal and memory-driven.",
                        "details": "NEVER_PROMPT_INDEX_DETAILS",
                        "sourceEventIds": ["sev_1"],
                    }
                ],
                "pendingFacts": [
                    {
                        "id": "fact_moon_oath",
                        "stage": "build-world",
                        "title": "Moon-oath origin",
                        "status": "needs-research",
                        "summary": "Research whether the oath should be religious.",
                        "details": {"body": "NEVER_PROMPT_PENDING_FACT_DETAILS"},
                    }
                ],
                "openThreads": [
                    {
                        "id": "thread_finale",
                        "stage": "build-world",
                        "title": "Finale pressure",
                        "status": "open",
                        "summary": "Choose a non-combat ending pressure.",
                    }
                ],
                "reviewItems": [
                    {
                        "id": "review_safety",
                        "stage": "prepare-world",
                        "title": "Safety terms",
                        "status": "pending",
                        "summary": "Confirm lines and veils before sealing.",
                    }
                ],
            },
        }

    provider = QueueProvider(["Continuing from indexed context."])
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Continue without loading everything.",
            group_id="100",
            user_id="200",
            message_id="m2",
            raw={},
        )
    )

    prompt = "\n".join(message["content"] for message in provider.requests[0].messages)
    assert "STAGE_WORKSPACE" in prompt
    assert "Keep lineage politics in focus." in prompt
    assert "draft_full_scenario" in prompt
    assert "Long lore packet" in prompt
    assert "lastRead" in prompt
    assert "read_lore" in prompt
    assert "art_source_keep" in prompt
    assert "Dragon senate tone" in prompt
    assert "confirmationLedger" in prompt
    assert "confirmationLedgers" in prompt
    assert "scope_budget" in prompt
    assert "difficulty-presets" in prompt
    assert "rule-package-input-scope" in prompt
    assert "fact_gate_name" in prompt
    assert "Table confirmed characters, safety, and difficulty." in prompt
    assert "fact_moon_oath" in prompt
    assert "Finale pressure" in prompt
    assert "Safety terms" in prompt
    assert r"C:\Projects\TRPG-Service\private\source.zip" not in prompt
    assert r"C:\Projects\TRPG-Service\private\sealed.zip" not in prompt
    assert "NEVER_PROMPT_DRAFT_BODY" not in prompt
    assert "NEVER_PROMPT_MATERIAL_BODY" not in prompt
    assert "NEVER_PROMPT_INDEX_DETAILS" not in prompt
    assert "NEVER_PROMPT_PENDING_FACT_DETAILS" not in prompt
    assert "NEVER_PROMPT_LEDGER_RAW" not in prompt
    assert "NEVER_PROMPT_RULE_LEDGER_RAW" not in prompt
    assert "NEVER_PROMPT_PREPARE_LEDGER_RAW" not in prompt
    assert "art_prompt_hidden" not in prompt


async def test_update_workspace_index_persists_and_replaces_model_led_indexes():
    provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "index_1",
                            "tool": "update_workspace_index",
                            "decisions": [
                                {
                                    "id": "dec_tone",
                                    "stage": "build-world",
                                    "title": "Tone",
                                    "status": "confirmed",
                                    "summary": "Use formal court intrigue.",
                                    "sourceEventIds": ["m1"],
                                }
                            ],
                            "pendingFacts": [
                                {
                                    "id": "fact_calendar",
                                    "stage": "build-world",
                                    "title": "Calendar",
                                    "status": "needs-research",
                                    "summary": "Research lunar calendar options.",
                                }
                            ],
                            "openThreads": [
                                {
                                    "id": "thread_player_hook",
                                    "stage": "prepare-world",
                                    "title": "Player hook",
                                    "status": "open",
                                    "summary": "Ask whether self-builds can add factions.",
                                }
                            ],
                            "reviewItems": [
                                {
                                    "id": "review_bundle",
                                    "stage": "build-world",
                                    "title": "Bundle readiness",
                                    "status": "pending",
                                    "summary": "Check local canon before sealing.",
                                }
                            ],
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "index_2",
                            "tool": "update_workspace_index",
                            "decisions": [
                                {
                                    "id": "dec_tone",
                                    "stage": "build-world",
                                    "title": "Tone",
                                    "status": "revised",
                                    "summary": "Use formal intrigue with warmer player-facing entry.",
                                    "sourceEventIds": ["m2"],
                                }
                            ],
                        }
                    ]
                }
            ),
            "The long-session index is updated.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Keep the core decisions organized while we iterate.",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    index = service.workspace["workspaceIndex"]
    assert result.public_replies == ["The long-session index is updated."]
    assert index["decisions"] == [
        {
            "id": "dec_tone",
            "stage": "build-world",
            "title": "Tone",
            "status": "revised",
            "summary": "Use formal intrigue with warmer player-facing entry.",
            "sourceEventIds": ["m2"],
        }
    ]
    assert index["pendingFacts"][0]["id"] == "fact_calendar"
    assert index["openThreads"][0]["id"] == "thread_player_hook"
    assert index["reviewItems"][0]["id"] == "review_bundle"
    tool_results = _prompt_section(provider.requests[1], "STAGE_TOOL_RESULTS")
    assert tool_results[0]["payload"]["workspaceIndex"]["decisions"][0]["id"] == "dec_tone"


async def test_workspace_mutation_tool_results_are_prompt_sanitized():
    copied_content = "COPIED_CONTENT_" + ("x" * 4000)
    unsafe_summary = (
        "Safe summary about dragon court. C:/secret/file.txt "
        "owner token is bw_secret private/notes.md " + copied_content
    )
    unsafe_note = (
        "Safe note about factions. token=bw_secret private/notes.md "
        + copied_content
    )
    unsafe_index_summary = (
        "Safe index summary. C:/secret/file.txt owner token is bw_secret "
        "private/notes.md " + copied_content
    )
    provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": unsafe_summary,
                            "sourceEventIds": ["m1"],
                        },
                        {
                            "id": "note_1",
                            "tool": "record_workspace_note",
                            "note": unsafe_note,
                            "sourceEventIds": ["m1"],
                        },
                        {
                            "id": "index_1",
                            "tool": "update_workspace_index",
                            "decisions": [
                                {
                                    "id": "dec_safe",
                                    "stage": "build-world",
                                    "title": "Safe decision",
                                    "status": "open",
                                    "summary": unsafe_index_summary,
                                    "sourceEventIds": ["m1"],
                                }
                            ],
                        },
                    ]
                }
            ),
            "Workspace memory is updated.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Preserve this memory.",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    tool_result_prompt = next(
        message["content"]
        for message in provider.requests[1].messages
        if message["content"].startswith("STAGE_TOOL_RESULTS\n")
    )

    assert "update_workspace_summary" in tool_result_prompt
    assert "record_workspace_note" in tool_result_prompt
    assert "update_workspace_index" in tool_result_prompt
    assert "Safe summary about dragon court." in tool_result_prompt
    assert "Safe note about factions." in tool_result_prompt
    assert "Safe index summary." in tool_result_prompt
    assert "Safe decision" in tool_result_prompt
    assert "C:/secret/file.txt" not in tool_result_prompt
    assert "token=bw_secret" not in tool_result_prompt
    assert "owner token is bw_secret" not in tool_result_prompt
    assert "bw_secret" not in tool_result_prompt
    assert "private/notes.md" not in tool_result_prompt
    assert copied_content not in tool_result_prompt


async def test_read_draft_version_tool_returns_full_draft_on_demand():
    provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "read_1",
                            "tool": "read_draft_version",
                            "draftId": "draft_full_scenario",
                        }
                    ]
                }
            ),
            "I can revise the loaded draft now.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )
    service.workspace = {
        "draftVersions": [
            {
                "id": "draft_full_scenario",
                "draftType": "scenario",
                "version": 3,
                "title": "Full scenario",
                "content": {"body": "FULL_DRAFT_BODY_ON_DEMAND"},
                "validation": {"ok": True},
            }
        ]
    }

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Load the current draft before revising.",
            group_id="100",
            user_id="200",
            message_id="m3",
            raw={},
        )
    )

    tool_result_prompt = provider.requests[1].messages[-1]["content"]
    assert "STAGE_TOOL_RESULTS" in tool_result_prompt
    assert "FULL_DRAFT_BODY_ON_DEMAND" in tool_result_prompt


def test_reused_draft_id_reads_latest_version():
    tools = StageWorkspaceTools()
    workspace = {}

    tools.save_draft_version(
        {
            "draftId": "draft_reused",
            "draftType": "scenario",
            "content": {"body": "v1"},
        },
        workspace,
    )
    tools.save_draft_version(
        {
            "draftId": "draft_reused",
            "draftType": "scenario",
            "content": {"body": "v2"},
        },
        workspace,
    )

    result = tools.read_draft_version({"draftId": "draft_reused"}, workspace)

    assert result["ok"] is True
    assert result["draft"]["version"] == 2
    assert result["draft"]["content"] == {"body": "v2"}


def test_read_draft_version_reports_pruned_content():
    tools = StageWorkspaceTools()
    workspace = {
        "draftVersions": [
            {"id": "draft_1", "draftType": "scenario", "version": 1}
        ]
    }
    result = tools.read_draft_version({"draftId": "draft_1"}, workspace)
    assert result["ok"] is False
    assert result["reason"] == "draft_content_pruned"
    assert "latest" in result["hint"]


def _seeded_workspace() -> dict:
    workspace = {}
    StageWorkspaceTools().save_draft_version(
        {
            "draftId": "draft_1",
            "draftType": "scenario",
            "title": "纽约之战",
            "content": {
                "premise": "旧的开场",
                "scenes": [{"title": "码头"}, {"title": "大厦"}],
            },
        },
        workspace,
    )
    return workspace


def _workspace_with_scope_milestone() -> dict:
    workspace = _seeded_workspace()
    workspace["buildWorkspace"] = {
        "confirmationLedgers": {
            "scenario": {
                "productType": "scenario",
                "milestones": {
                    "scope-budget": {
                        "kind": "scope-budget",
                        "status": "confirmed",
                        "summary": "规模已确认",
                        "sourceEventIds": ["sev_scope"],
                        "appliesToDraftId": "draft_1",
                    }
                },
                "requiredConfirmations": [],
            }
        }
    }
    return workspace


def test_save_draft_section_replaces_top_level_section():
    tools = StageWorkspaceTools()
    workspace = _seeded_workspace()
    result = tools.save_draft_section(
        {"draftId": "draft_1", "sectionPath": "premise", "value": "新的开场"},
        workspace,
    )
    assert result["ok"] is True
    assert result["version"] == 2
    assert result["sectionPath"] == "premise"
    latest = workspace["draftVersions"][-1]
    assert latest["content"]["premise"] == "新的开场"
    assert latest["content"]["scenes"] == [{"title": "码头"}, {"title": "大厦"}]
    assert latest["title"] == "纽约之战"


def test_save_draft_section_warns_when_later_section_crosses_open_gate():
    tools = StageWorkspaceTools()
    workspace = _workspace_with_scope_milestone()

    result = tools.save_draft_section(
        {"draftId": "draft_1", "sectionPath": "beats", "value": [{"id": "beat_1"}]},
        workspace,
    )

    assert result["ok"] is True
    assert result["warnings"][0]["warning"] == "gate_crossing"
    assert result["warnings"][0]["milestone"] == "skeleton"


def test_save_draft_section_edits_nested_list_path_and_appends():
    tools = StageWorkspaceTools()
    workspace = _seeded_workspace()
    assert tools.save_draft_section(
        {"draftId": "draft_1", "sectionPath": "scenes.1.title", "value": "斯塔克大厦"},
        workspace,
    )["ok"] is True
    assert tools.save_draft_section(
        {"draftId": "draft_1", "sectionPath": "scenes.2", "value": {"title": "中央车站"}},
        workspace,
    )["ok"] is True
    latest = workspace["draftVersions"][-1]
    assert [s["title"] for s in latest["content"]["scenes"]] == ["码头", "斯塔克大厦", "中央车站"]


def test_save_draft_section_null_value_deletes_path():
    tools = StageWorkspaceTools()
    workspace = _seeded_workspace()
    result = tools.save_draft_section(
        {"draftId": "draft_1", "sectionPath": "scenes.0", "value": None},
        workspace,
    )
    assert result["ok"] is True
    assert [s["title"] for s in workspace["draftVersions"][-1]["content"]["scenes"]] == ["大厦"]


def test_save_draft_section_errors_carry_usage_hint():
    tools = StageWorkspaceTools()
    workspace = _seeded_workspace()
    missing = tools.save_draft_section({"sectionPath": "premise", "value": "x"}, workspace)
    assert missing["reason"] == "missing_draft_id"
    assert "sectionPath" in missing["hint"]
    bad_path = tools.save_draft_section(
        {"draftId": "draft_1", "sectionPath": "scenes.9.title", "value": "x"},
        workspace,
    )
    assert bad_path["reason"] == "invalid_section_path"
    assert tools.save_draft_section(
        {"draftId": "missing", "sectionPath": "premise", "value": "x"}, workspace
    )["reason"] == "draft_not_found"


def test_read_draft_section_returns_directory_without_path():
    tools = StageWorkspaceTools()
    workspace = _seeded_workspace()
    result = tools.read_draft_section({"draftId": "draft_1"}, workspace)
    assert result["ok"] is True
    directory = {entry["key"]: entry for entry in result["directory"]}
    assert directory["premise"]["type"] == "str"
    assert directory["scenes"]["type"] == "list"
    assert directory["scenes"]["length"] == 2
    assert all("chars" in entry for entry in result["directory"])
    assert "content" not in result


def test_read_draft_section_returns_subtree_for_path():
    tools = StageWorkspaceTools()
    workspace = _seeded_workspace()
    result = tools.read_draft_section(
        {"draftId": "draft_1", "sectionPath": "scenes.1"}, workspace
    )
    assert result["ok"] is True
    assert result["value"] == {"title": "大厦"}


def test_read_draft_section_errors():
    tools = StageWorkspaceTools()
    workspace = _seeded_workspace()
    assert tools.read_draft_section({}, workspace)["reason"] == "missing_draft_id"
    bad = tools.read_draft_section(
        {"draftId": "draft_1", "sectionPath": "no.such"}, workspace
    )
    assert bad["reason"] == "invalid_section_path"
    assert "directory" in bad["hint"] or "sectionPath" in bad["hint"]
    pruned_ws = {"draftVersions": [{"id": "draft_1", "draftType": "scenario", "version": 1}]}
    assert (
        tools.read_draft_section({"draftId": "draft_1"}, pruned_ws)["reason"]
        == "draft_content_pruned"
    )


async def test_persisted_recent_events_are_injected_into_followup_model_prompt(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-events.db'}")
    create_tables(engine)
    first_provider = QueueProvider(["I will keep the old request in view."])
    first_service = InMemoryStageSessionService(
        provider=first_provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )
    await first_service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Keep the old temple beneath the dragon senate.",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    second_provider = QueueProvider(["Continuing."])
    second_service = InMemoryStageSessionService(
        provider=second_provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )
    await second_service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Continue that thread.",
            group_id="100",
            user_id="200",
            message_id="m2",
            raw={},
        )
    )

    first_prompt = "\n".join(
        message["content"] for message in second_provider.requests[0].messages
    )
    assert "STAGE_RECENT_EVENTS" in first_prompt
    assert "Keep the old temple beneath the dragon senate." in first_prompt
    assert "Continue that thread." in first_prompt


async def test_recent_event_prompt_uses_bounded_window(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-event-window.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        for index in range(5):
            append_stage_session_event(
                session,
                stage_session.id,
                "inbound",
                {"text": f"historical note {index}", "messageId": f"old_{index}"},
            )
    provider = QueueProvider(["Continuing with a bounded window."])
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
        recent_event_limit=3,
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="latest note",
            group_id="100",
            user_id="200",
            message_id="latest",
            raw={},
        )
    )

    first_prompt = "\n".join(message["content"] for message in provider.requests[0].messages)
    assert "historical note 0" not in first_prompt
    assert "historical note 1" not in first_prompt
    assert "historical note 3" in first_prompt
    assert "historical note 4" in first_prompt
    assert "latest note" in first_prompt


async def test_recent_event_prompt_uses_sanitized_event_views(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-event-sanitize.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "model-response",
            {
                "stage": "build-world",
                "text": "RECENT_MODEL_TEXT",
            },
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "tool-result",
            {
                "stage": "build-world",
                "tool": "read_draft_version",
                "requestId": "read_1",
                "status": "ok",
                "payload": {"draft": {"content": "NEVER_PROMPT_TOOL_PAYLOAD"}},
            },
        )
    provider = QueueProvider(["Continuing with sanitized recent events."])
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="latest note",
            group_id="100",
            user_id="200",
            message_id="latest",
            raw={},
        )
    )

    first_prompt = "\n".join(message["content"] for message in provider.requests[0].messages)
    assert "STAGE_RECENT_EVENTS" in first_prompt
    assert "model-response" in first_prompt
    assert "read_draft_version" in first_prompt
    assert "RECENT_MODEL_TEXT" in first_prompt
    assert "NEVER_PROMPT_TOOL_PAYLOAD" not in first_prompt
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = [
            event.payload
            for event in list_stage_session_events(session, stage_session.id)
        ]
    assert any(event.get("text") == "RECENT_MODEL_TEXT" for event in events)


async def test_stage_session_ai_can_search_then_read_material_by_registered_id():
    search_calls = []
    fetched_urls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request.get("id"),
            "tool": "search_web",
            "status": "readable",
            "query": request["query"],
            "results": [
                {
                    "url": "https://example.test/dragon-courts",
                    "title": "Dragon Courts",
                    "snippet": "Lineage courts use oath tablets.",
                }
            ],
        }

    class FakeFetcher:
        def fetch(self, url: str, *, offset=0, limit=None) -> dict:
            fetched_urls.append(url)
            return {
                "url": url,
                "status": "readable",
                "title": "Dragon Courts",
                "text": "Full dragon-court research body.",
                "truncated": False,
            }

    provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "search_1",
                            "tool": "search_web",
                            "query": "dragon court rituals",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "read_1",
                            "tool": "read_material",
                            "materialId": "__FIRST_SEARCH_RESULT__",
                        }
                    ]
                }
            ),
            "I read the research and can keep designing.",
        ]
    )
    tools = StageMaterialTools(
        engine=None,
        url_material_fetcher=FakeFetcher(),
        web_searcher=search_web,
    )
    service = InMemoryStageSessionService(
        provider=provider,
        tool_handlers=tools.tool_handlers(),
    )

    async def complete_with_material_id(request):
        if len(provider.requests) == 1:
            material_id = service.workspace["materialIndex"][0]["id"]
            provider.responses[0] = provider.responses[0].replace(
                "__FIRST_SEARCH_RESULT__",
                material_id,
            )
        return await QueueProvider.complete(provider, request)

    provider.complete = complete_with_material_id

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Research dragon-court rituals before drafting.",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )

    assert result.public_replies == ["I read the research and can keep designing."]
    assert search_calls[0]["query"] == "dragon court rituals"
    assert fetched_urls == ["https://example.test/dragon-courts"]
    assert service.workspace["materialIndex"][0]["status"] == "read"
    assert service.workspace["materialIndex"][0]["lastRead"] == {
        "requestId": "read_1",
        "status": "readable",
        "kind": "url",
        "truncated": False,
    }
    assert "Full dragon-court research body." not in str(
        service.workspace["materialIndex"]
    )
    assert "Full dragon-court research body." in provider.requests[2].messages[-1]["content"]


async def test_stage_session_prompt_reports_summary_pressure_without_summarizing(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'summary-pressure.db'}")
    create_tables(engine)
    provider = QueueProvider(["noted"] * 3)
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        summary_recommended_threshold=2,
        summary_required_threshold=3,
    )

    for index in range(3):
        await service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="group",
                text=f"Authoring detail {index}",
                group_id="100",
                user_id="200",
                message_id=f"m{index}",
                raw={},
            )
        )

    health = _prompt_section(provider.requests[-1], "STAGE_CONVERSATION_HEALTH")

    assert health == {
        "totalInboundEvents": 3,
        "unsummarizedInboundEvents": 3,
        "recentUncoveredInboundIds": ["m0", "m1", "m2"],
        "summaryCount": 0,
        "draftVersionCount": 0,
        "materialCount": 0,
        "summaryRecommended": True,
        "summaryRequired": True,
    }


async def test_summary_required_blocks_final_delivery_until_summary_tool_runs(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'summary-required-gate.db'}")
    create_tables(engine)
    provider = QueueProvider(
        [
            "I will continue without preserving the older design notes.",
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": "The dragon senate design note is now covered.",
                            "sourceEventIds": ["m0"],
                        }
                    ]
                }
            ),
            "Now that the notes are preserved, I can continue.",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
        summary_recommended_threshold=1,
        summary_required_threshold=1,
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Keep the dragon senate design note.",
            group_id="100",
            user_id="200",
            message_id="m0",
            raw={},
        )
    )

    guard_prompt = provider.requests[1].messages[-1]["content"]
    final_health = _prompt_section(provider.requests[2], "STAGE_CONVERSATION_HEALTH")

    assert result.public_replies == [
        "Now that the notes are preserved, I can continue."
    ]
    assert "I will continue without preserving" not in result.public_replies
    assert "conversation_memory_guard" in guard_prompt
    assert "summary_required" in guard_prompt
    assert "update_workspace_summary" in guard_prompt
    assert final_health["summaryRequired"] is False
    assert service.workspace["summaries"] == [
        {
            "summary": "The dragon senate design note is now covered.",
            "sourceEventIds": ["m0"],
        }
    ]


async def test_workspace_summary_source_ids_reduce_summary_pressure(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'summary-coverage.db'}")
    create_tables(engine)
    provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": "The first two authoring details are covered.",
                            "sourceEventIds": ["m0", "m1"],
                        }
                    ]
                }
            ),
            "summary saved",
            "noted",
            "noted",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
        summary_recommended_threshold=2,
        summary_required_threshold=3,
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Authoring detail 0",
            group_id="100",
            user_id="200",
            message_id="m0",
            raw={},
        )
    )
    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Authoring detail 1",
            group_id="100",
            user_id="200",
            message_id="m1",
            raw={},
        )
    )
    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Authoring detail 2",
            group_id="100",
            user_id="200",
            message_id="m2",
            raw={},
        )
    )

    health = _prompt_section(provider.requests[-1], "STAGE_CONVERSATION_HEALTH")

    assert health == {
        "totalInboundEvents": 3,
        "unsummarizedInboundEvents": 1,
        "recentUncoveredInboundIds": ["m2"],
        "summaryCount": 1,
        "draftVersionCount": 0,
        "materialCount": 0,
        "summaryRecommended": False,
        "summaryRequired": False,
    }


async def test_tool_round_summary_update_refreshes_conversation_health(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'summary-refresh.db'}")
    create_tables(engine)
    provider = QueueProvider(
        [
            "noted",
            "noted",
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": "All three authoring details are covered.",
                            "sourceEventIds": ["m0", "m1", "m2"],
                        }
                    ]
                }
            ),
            "summary saved",
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers=StageWorkspaceTools().tool_handlers(),
        summary_recommended_threshold=2,
        summary_required_threshold=3,
    )

    for index in range(3):
        await service.handle_inbound(
            StageInbound(
                stage="build-world",
                scope="group",
                text=f"Authoring detail {index}",
                group_id="100",
                user_id="200",
                message_id=f"m{index}",
                raw={},
            )
        )

    health = _prompt_section(provider.requests[-1], "STAGE_CONVERSATION_HEALTH")

    assert health == {
        "totalInboundEvents": 3,
        "unsummarizedInboundEvents": 0,
        "recentUncoveredInboundIds": [],
        "summaryCount": 1,
        "draftVersionCount": 0,
        "materialCount": 0,
        "summaryRecommended": False,
        "summaryRequired": False,
    }


async def test_stage_ai_can_read_unsummarized_inbound_events_for_recovery(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'conversation-log.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        update_stage_session_workspace(
            session,
            stage_session,
            {
                "summaries": [
                    {
                        "summary": "The first authoring detail is already covered.",
                        "sourceEventIds": ["old_0"],
                    }
                ]
            },
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "inbound",
            {
                "messageId": "old_0",
                "userId": "200",
                "text": "NeverPrompt covered detail",
            },
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "inbound",
            {
                "messageId": "old_1",
                "userId": "201",
                "text": "Keep the lost city under the dragon senate.",
            },
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "inbound",
            {
                "messageId": "old_2",
                "userId": "202",
                "text": "Make the star chart a faction treaty.",
            },
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "inbound",
            {
                "messageId": "old_3",
                "userId": "203",
                "text": (
                    "see [image:https://secret.example/file.png?token=hidden-token] "
                    + ("dragon oath " * 400)
                    + "NeverPrompt tool tail"
                ),
            },
        )
        other_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="999",
            user_id=None,
        )
        append_stage_session_event(
            session,
            other_session.id,
            "inbound",
            {
                "messageId": "other_1",
                "userId": "299",
                "text": "NeverLeak other group text",
            },
        )
    provider = QueueProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "events_1",
                            "tool": "read_conversation_events",
                            "coverage": "unsummarized",
                            "limit": 10,
                        }
                    ]
                }
            ),
            "I recovered the older authoring notes before summarizing.",
        ]
    )
    handlers = StageWorkspaceTools().tool_handlers()
    handlers.update(StageConversationTools(engine).tool_handlers())
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers=handlers,
        recent_event_limit=1,
    )

    await service.handle_inbound(
        StageInbound(
            stage="build-world",
            scope="group",
            text="Now recover anything that fell out of the short prompt.",
            group_id="100",
            user_id="200",
            message_id="current",
            raw={},
        )
    )

    tool_result_prompt = provider.requests[1].messages[-1]["content"]

    assert "STAGE_TOOL_RESULTS" in tool_result_prompt
    assert "Keep the lost city under the dragon senate." in tool_result_prompt
    assert "Make the star chart a faction treaty." in tool_result_prompt
    assert "Now recover anything that fell out of the short prompt." in tool_result_prompt
    assert "[image]" in tool_result_prompt
    assert "https://secret.example/file.png" not in tool_result_prompt
    assert "hidden-token" not in tool_result_prompt
    assert "NeverPrompt tool tail" not in tool_result_prompt
    assert "[truncated]" in tool_result_prompt
    assert "NeverPrompt covered detail" not in tool_result_prompt
    assert "NeverLeak other group text" not in tool_result_prompt


def test_read_conversation_events_does_not_create_missing_session(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'missing-session.db'}")
    create_tables(engine)
    workspace = {
        "_runtimeContext": {
            "stage": "build-world",
            "scope": "group",
            "groupId": "404",
            "userId": "200",
        }
    }

    result = StageConversationTools(engine).read_conversation_events(
        {"tool": "read_conversation_events"},
        workspace,
    )

    assert result == {"ok": False, "reason": "stage_session_not_found"}
    with session_scope(engine) as session:
        records = list(session.scalars(select(StageSessionRecord)))
    assert records == []
