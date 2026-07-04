from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from datetime import datetime, timezone
import json
from zipfile import ZipFile

import pytest

from trpg_service.artifact_packages import (
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.runners.run_context import RunContextError
from trpg_service.runners.run_turn import RunTurnRunner


def _write_legacy_prepared_bundle(tmp_path):
    bundle_path = tmp_path / "observatory.prepared-bundle.zip"
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "observatory.session.json"},
        "carriedScenario": {"file": "observatory.scn.json"},
        "liveSave": {"file": "observatory.run.json"},
    }
    scenario = {
        "meta": {"scenarioId": "observatory", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "The old observatory waits."},
    }
    session_doc = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_1", "name": "Lin", "seatId": "s1"}],
        "seats": [{"seatId": "s1", "pcId": "pc_1"}],
        "selectedDifficulty": "standard",
    }
    run_state = {
        "meta": {"campaignId": "camp_observatory", "schemaVersion": "0.1"},
        "activeScenario": {
            "scenarioId": "observatory",
            "scenarioRef": "observatory.scn.json",
            "sessionRef": "observatory.session.json",
        },
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "opening", "location": "old observatory"},
        "party": [{"id": "pc_1", "name": "Lin", "seatId": "s1"}],
        "sessionLog": [],
    }
    with ZipFile(bundle_path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        archive.writestr("observatory.scn.json", json.dumps(scenario, ensure_ascii=False))
        archive.writestr(
            "observatory.session.json",
            json.dumps(session_doc, ensure_ascii=False),
        )
        archive.writestr(
            "observatory.run.json",
            json.dumps(run_state, ensure_ascii=False),
        )
    return bundle_path


def _write_v1_rule_package(tmp_path):
    package_path = tmp_path / "obsidian-d6.artifact-package.zip"
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="rule-package",
        schema_version="1.0",
        id="obsidian-d6",
        title="Obsidian D6",
        stage=PackageStage(produced_by="build", handoff_to="run"),
        primary_member_id="rule.entry",
        created_at=datetime(2026, 6, 29, tzinfo=timezone.utc),
        source={"type": "unit-test"},
        capabilities={
            "ruleEngine": {
                "runtime": {
                    "language": "python",
                    "entryMemberId": "rule.entry",
                    "timeoutMs": 5000,
                    "network": "deny",
                    "filesystem": "package-readonly",
                },
                "exports": {
                    "resolve": {
                        "requestSchemaMemberId": "rule.request-schema",
                        "resultSchemaMemberId": "rule.result-schema",
                    }
                },
            }
        },
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _rule_member("rule.entry", "content/engine.py", "rule-entry"),
            _rule_member("rule.request-schema", "schemas/request.schema.json", "rule-schema"),
            _rule_member("rule.result-schema", "schemas/result.schema.json", "rule-schema"),
        ],
        ai_index={"readProfiles": {"run": {"readFirst": ["rule.entry"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="rule.*", audience="group"),
                VisibilityRule(member="rule.*", audience="service"),
                VisibilityRule(member="rule.*", audience="audit"),
            ],
        ),
        provenance={"type": "unit-test"},
        member_contents={
            "rule.entry": "def resolve(request, state):\n    return {'ok': True}\n",
            "rule.request-schema": {"type": "object", "properties": {}},
            "rule.result-schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}},
        },
    )
    return ArtifactPackageWriter(tmp_path).write(spec, file_name=package_path.name).path


def _rule_member(member_id: str, path: str, role: str) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="text/x-python" if path.endswith(".py") else "application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility="group",
        summary=member_id,
        read_priority="read-first",
    )


@pytest.mark.asyncio
async def test_non_v1_prepared_bundle_is_rejected_before_model_call(tmp_path):
    zip_path = _write_legacy_prepared_bundle(tmp_path)
    provider = FakeModelProvider({"run": "〔公开〕ok"})

    with pytest.raises(RunContextError, match="artifact-package-v1"):
        await RunTurnRunner(provider=provider).run_turn_output(
            run_id="run_1",
            input_artifact_ids=["prepared.observatory"],
            messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
            prepared_bundle_paths=[zip_path],
            current_run_state_path=None,
        )

    assert provider.requests == []


@pytest.mark.asyncio
async def test_v1_rule_package_prepared_path_is_rejected_before_model_call(tmp_path):
    rule_package = _write_v1_rule_package(tmp_path)
    provider = FakeModelProvider({"run": "〔公开〕ok"})

    with pytest.raises(RunContextError, match="prepared-session"):
        await RunTurnRunner(provider=provider).run_turn_output(
            run_id="run_1",
            input_artifact_ids=["obsidian-d6"],
            messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
            prepared_bundle_paths=[rule_package],
            current_run_state_path=None,
        )

    assert provider.requests == []


def test_legacy_serializer_is_gone():
    from trpg_service.runners.run_turn_prompt import RunTurnPromptBuilder

    assert not hasattr(RunTurnPromptBuilder, "prompt_messages_from_legacy_context")
