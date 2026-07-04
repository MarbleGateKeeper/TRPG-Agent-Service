from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from pathlib import Path
from datetime import datetime, timezone

import pytest

from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.floor.delivery_plan import create_delivery_plan
from trpg_service.runners.run_turn import RunTurnRunner


class FakeBridgeResult:
    ok = True
    stdout = "ok"
    stderr = ""
    returncode = 0


class FakeBundleBridge:
    def verify(self, bundle_path: Path):
        return FakeBridgeResult()


class FakeValidationBridge:
    def validate(self, artifact_path: Path, schema=None):
        return FakeBridgeResult()


def package_member(member_id: str, role: str, path: str) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility="group",
        summary=member_id,
        read_priority="read-first",
    )


def write_prepared_session_package(path: Path) -> Path:
    session_doc = {
        "meta": {"scenarioId": "demo", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_1", "name": "Lin", "stats": {}, "seatId": "s1"}],
        "seats": [{"seatId": "s1", "pcId": "pc_1"}],
        "safety": {"stopSignal": "pause"},
    }
    scenario = {"meta": {"scenarioId": "demo", "schemaVersion": "0.1"}}
    run_state = {
        "meta": {"campaignId": "camp_demo", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": session_doc["playerCharacters"],
        "sessionLog": [],
    }
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="prepared.demo",
        title="Demo Prepared Session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"type": "prepare-world-stage", "groupId": "100", "sessionId": "demo"},
        capabilities={},
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            package_member("session.public", "session-public", "content/session-public.json"),
            package_member("scenario.carried", "scenario", "content/scenario.json"),
            package_member("run.initial-public", "run-public", "runtime/initial-public.json"),
            package_member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            package_member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation-prepared-session.json",
            ),
        ],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        "session.public",
                        "scenario.carried",
                        "run.initial-public",
                        "run.initial-gm",
                        "validation.prepared-session",
                    ],
                    "readOnDemand": [],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="session.public", audience="group"),
                VisibilityRule(member="scenario.carried", audience="group"),
                VisibilityRule(member="run.initial-public", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="gm"),
                VisibilityRule(member="validation.prepared-session", audience="group"),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            "session.public": session_doc,
            "scenario.carried": scenario,
            "run.initial-public": run_state,
            "run.initial-gm": run_state,
            "validation.prepared-session": {"ok": True},
        },
    )
    written = ArtifactPackageWriter(path.parent).write(spec, file_name=path.name)
    return written.path


@pytest.mark.asyncio
async def test_run_turn_from_imported_prepared_bundle(db_session, artifact_root, tmp_path):
    source = write_prepared_session_package(tmp_path / "demo.artifact-package.zip")
    registry = ArtifactRegistry(
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        
    )
    artifact = registry.import_file(db_session, source, source_type="imported-local")
    provider = FakeModelProvider(
        {"run": "〔公开〕The room answers.\n〔私·s1〕You feel watched."}
    )
    runner = RunTurnRunner(provider=provider)

    envelopes = await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=[artifact.id],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
    )
    plan = create_delivery_plan("table_1", envelopes)

    assert artifact.kind == "artifact-package"
    assert artifact.domain_type == "prepared-session"
    assert artifact.package_format_version == ARTIFACT_FORMAT_VERSION
    assert plan.deliveries[0].kind == "table-public"
    assert plan.deliveries[1].kind == "seat-private"
    assert plan.deliveries[1].seat_key == "s1"
