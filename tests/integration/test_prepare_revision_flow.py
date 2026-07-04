import json
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from tests.support.packages import write_v2_scenario_package
from trpg_service.artifact_packages import ArtifactPackageReader
from trpg_service.stage_sessions.prepare_bundle_tools import StagePrepareBundleTools
from trpg_service.stage_sessions.prepare_player_tools import StagePreparePlayerTools
from trpg_service.stage_sessions.prepare_readiness import prepare_readiness_status
from trpg_service.stage_sessions.prepare_revision_tools import StagePrepareRevisionTools
from trpg_service.stage_sessions.prepare_session_tools import StagePrepareSessionTools
from trpg_service.stage_sessions.prepare_tools import PrepareStageTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


class BridgeResult:
    def __init__(self, ok: bool, command: list[str]):
        self.ok = ok
        self.stdout = "ok" if ok else "failed"
        self.stderr = "" if ok else "validation failed"
        self.returncode = 0 if ok else 1
        self.command = command


class RecordingValidationBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def validate(self, artifact_path: Path, schema=None):
        self.calls.append({"path": Path(artifact_path), "schema": schema})
        return BridgeResult(self.ok, ["validate", str(artifact_path)])


@dataclass
class PrepareHarness:
    engine: object
    artifact_root: Path
    workspace: dict
    prepare_tools: PrepareStageTools
    player_tools: StagePreparePlayerTools
    session_tools: StagePrepareSessionTools
    revision_tools: StagePrepareRevisionTools
    bundle_tools: StagePrepareBundleTools
    validator: RecordingValidationBridge


def test_private_safety_before_binding_merges_and_seals(tmp_path):
    harness = _prepare_harness(tmp_path)
    scenario_id = _add_scenario(
        harness,
        "dragon-gate",
        scenario=_authored_scenario("dragon-gate"),
    )
    _select_and_read_lobby(harness, scenario_id)

    _as_private_message(harness.workspace, user_id="201", message_id="m_private_1")
    _ok(
        harness.session_tools.save_safety_draft(
            {"visibility": "private", "lines": ["memory erasure"]},
            harness.workspace,
        )
    )
    _as_group_message(harness.workspace, message_id="m_bind")
    _ok(
        harness.player_tools.assign_prepare_seat(
            {
                "seatId": "s1",
                "platform": "napcat",
                "userId": "201",
                "displayName": "Seat One",
                "sourceEventIds": ["m_bind"],
            },
            harness.workspace,
        )
    )
    _as_private_message(harness.workspace, user_id="201", message_id="m_private_2")
    _ok(
        harness.session_tools.save_safety_draft(
            {"visibility": "private", "veils": ["body horror"]},
            harness.workspace,
        )
    )
    _as_group_message(harness.workspace, message_id="m_complete")
    _confirm_character(harness, "pc_drake", "Drake")
    _ok(
        harness.player_tools.assign_prepare_seat(
            {
                "seatId": "s1",
                "pcId": "pc_drake",
                "platform": "napcat",
                "userId": "201",
                "sourceEventIds": ["m_assign_pc"],
            },
            harness.workspace,
        )
    )
    _complete_authored_table(harness, optional_rules=["letters"])

    prepare_workspace = harness.workspace["prepareWorkspace"]
    assert prepare_workspace["safetyDraft"]["privateTerms"] == [
        {
            "seat": "s1",
            "userId": "201",
            "lines": ["memory erasure"],
            "veils": ["body horror"],
            "sourceEventIds": ["m_private_1", "m_private_2"],
        }
    ]
    readiness = prepare_readiness_status(harness.workspace)
    assert readiness["ready"] is True

    _assemble_and_seal(harness, "flow_a")
    private_payload = _sealed_member(harness, "session.private-seat-s1")
    assert private_payload["privateSafety"] == {
        "lines": ["memory erasure"],
        "veils": ["body horror"],
        "sourceEventIds": ["m_private_1", "m_private_2"],
    }


def test_change_mind_revision_flow_records_reverse_operations_and_seals(tmp_path):
    harness = _prepare_harness(tmp_path)
    scenario_id = _add_scenario(
        harness,
        "revision-gate",
        scenario=_authored_scenario(
            "revision-gate",
            runtime_extensible=True,
            optional_rules=[
                {"id": "letters", "name": "Letters"},
                {"id": "omens", "name": "Omens"},
            ],
        ),
    )
    _select_and_read_lobby(harness, scenario_id)
    _confirm_character(harness, "pc_old", "Old Lantern")
    _ok(
        harness.player_tools.assign_prepare_seat(
            {
                "seatId": "s1",
                "pcId": "pc_old",
                "platform": "napcat",
                "userId": "201",
                "sourceEventIds": ["m_assign_old"],
            },
            harness.workspace,
        )
    )
    _complete_authored_table(harness, optional_rules=["letters", "omens"])
    _save_private_no_concerns(harness, seat_id="s1", user_id="201")
    _ok(
        harness.session_tools.save_prepare_content_extension(
            {
                "extensionId": "ext.clockmaker",
                "contentExtension": {
                    "id": "ext.clockmaker",
                    "type": "background",
                    "def": {
                        "name": "Clockmaker",
                        "features": ["Repairs the gate mechanism"],
                    },
                    "stage": "prepare",
                },
                "reviewStatus": "confirmed",
                "sourceEventIds": ["m_extension"],
            },
            harness.workspace,
        )
    )
    assert prepare_readiness_status(harness.workspace)["ready"] is True

    _ok(
        harness.revision_tools.retire_player_character(
            {"pcId": "pc_old", "sourceEventIds": ["m_retire"]},
            harness.workspace,
        )
    )
    _confirm_character(harness, "pc_new", "New Lantern")
    _ok(
        harness.revision_tools.unbind_seat_user(
            {"platform": "napcat", "userId": "201", "sourceEventIds": ["m_unbind"]},
            harness.workspace,
        )
    )
    _ok(
        harness.player_tools.assign_prepare_seat(
            {
                "seatId": "s2",
                "pcId": "pc_new",
                "platform": "napcat",
                "userId": "202",
                "sourceEventIds": ["m_assign_new"],
            },
            harness.workspace,
        )
    )
    _save_private_no_concerns(harness, seat_id="s2", user_id="202")
    _ok(
        harness.revision_tools.withdraw_content_extension(
            {"extensionId": "ext.clockmaker", "sourceEventIds": ["m_withdraw"]},
            harness.workspace,
        )
    )
    _ok(
        harness.session_tools.save_table_choices(
            {"replaceOptionalRules": [], "sourceEventIds": ["m_replace_rules"]},
            harness.workspace,
        )
    )

    readiness = prepare_readiness_status(harness.workspace)
    assert readiness["ready"] is True
    draft = _assemble_and_seal(harness, "flow_b")
    assert draft["selectedOptionalRules"] == []
    assert "contentExtensions" not in draft
    revision_tools = {
        entry["tool"]
        for entry in harness.workspace["prepareWorkspace"].get("revisionLog", [])
    }
    assert {
        "retire_player_character",
        "unbind_seat_user",
        "withdraw_content_extension",
    } <= revision_tools


def test_switching_scenario_resets_old_completion_before_reconfirmation(tmp_path):
    harness = _prepare_harness(tmp_path)
    first_scenario_id = _add_scenario(
        harness,
        "old-gate",
        scenario=_authored_scenario("old-gate"),
    )
    second_scenario_id = _add_scenario(
        harness,
        "new-gate",
        scenario=_authored_scenario("new-gate"),
    )
    _select_and_read_lobby(harness, first_scenario_id)
    _confirm_character(harness, "pc_drake", "Drake")
    _ok(
        harness.player_tools.assign_prepare_seat(
            {
                "seatId": "s1",
                "pcId": "pc_drake",
                "platform": "napcat",
                "userId": "201",
                "sourceEventIds": ["m_assign_old_world"],
            },
            harness.workspace,
        )
    )
    _complete_authored_table(harness, optional_rules=["letters"])
    _save_private_no_concerns(harness, seat_id="s1", user_id="201")
    assert prepare_readiness_status(harness.workspace)["ready"] is True

    result = harness.prepare_tools.select_scenario_bundle(
        {"artifactId": second_scenario_id, "sourceEventIds": ["m_switch"]},
        harness.workspace,
    )
    _ok(result)
    assert result["scenarioSwitched"] is True
    _ok(harness.prepare_tools.read_scenario_lobby({}, harness.workspace))

    prepare_workspace = harness.workspace["prepareWorkspace"]
    assert "tableChoices" not in prepare_workspace
    assert "confirmationLedger" not in prepare_workspace
    assert prepare_workspace["playerCharacterDrafts"][0]["reviewStatus"] == "draft"
    assert "pcId" not in prepare_workspace["seatDrafts"][0]
    readiness = prepare_readiness_status(harness.workspace)
    reasons = {blocker["reason"] for blocker in readiness["sealBlockers"]}
    assert readiness["ready"] is False
    assert "missing_character_confirmation" in reasons
    assert "missing_selected_difficulty" in reasons

    _confirm_character(harness, "pc_drake", "Drake")
    _ok(
        harness.player_tools.assign_prepare_seat(
            {
                "seatId": "s1",
                "pcId": "pc_drake",
                "platform": "napcat",
                "userId": "201",
                "sourceEventIds": ["m_assign_new_world"],
            },
            harness.workspace,
        )
    )
    _complete_authored_table(harness, optional_rules=["letters"])
    assert prepare_readiness_status(harness.workspace)["ready"] is True
    draft = _assemble_and_seal(harness, "flow_c")
    assert draft["meta"]["scenarioId"] == "new-gate"


def test_toolkit_generator_scenario_saves_table_gen_setup_and_seals(tmp_path):
    harness = _prepare_harness(tmp_path)
    scenario_id = _add_scenario(
        harness,
        "generator-gate",
        scenario={
            "meta": {
                "scenarioId": "generator-gate",
                "title": "Generator Gate",
                "contentMode": "toolkit-generator",
                "worldGenProtocol": {
                    "genProcedure": [
                        {"id": "home", "prompt": "Name a safe meeting place."}
                    ]
                },
            },
            "playerSetup": {"briefSpoilerFree": "A table-made gate waits."},
        },
    )
    _select_and_read_lobby(harness, scenario_id)

    table_gen_setup = {
        "relationshipSeeds": [
            {"from": "s1", "to": "s2", "text": "old friends"}
        ],
        "toneAnswers": [{"promptId": "home", "answer": "the rain garden"}],
        "initialWorld": {"places": ["rain garden"]},
        "facilitatorAssignment": {"mode": "rotating"},
        "sourceEventIds": ["m_tablegen"],
    }
    _ok(
        harness.session_tools.save_table_gen_setup(
            {"tableGenSetup": table_gen_setup, "sourceEventIds": ["m_tablegen"]},
            harness.workspace,
        )
    )
    _ok(
        harness.session_tools.save_safety_draft(
            {"stopSignal": "pause", "sourceEventIds": ["m_safety"]},
            harness.workspace,
        )
    )
    _ok(
        harness.session_tools.record_table_confirmation(
            {"summary": "Toolkit setup confirmed.", "sourceEventIds": ["m_confirm"]},
            harness.workspace,
        )
    )

    readiness = prepare_readiness_status(harness.workspace)
    assert readiness["ready"] is True
    draft = _assemble_and_seal(harness, "flow_d")
    assert draft["tableGenSetup"] == table_gen_setup
    assert draft["playerCharacters"] == []


def _prepare_harness(tmp_path: Path) -> PrepareHarness:
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'prepare-revision.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    workspace = {
        "prepareWorkspace": {},
        "_runtimeContext": {
            "scope": "group",
            "groupId": "100",
            "userId": "200",
            "messageId": "m_start",
        },
    }
    validator = RecordingValidationBridge(ok=True)
    return PrepareHarness(
        engine=engine,
        artifact_root=artifact_root,
        workspace=workspace,
        prepare_tools=PrepareStageTools(engine=engine, artifact_root=artifact_root),
        player_tools=StagePreparePlayerTools(),
        session_tools=StagePrepareSessionTools(),
        revision_tools=StagePrepareRevisionTools(),
        bundle_tools=StagePrepareBundleTools(
            engine=engine,
            artifact_root=artifact_root,
            validation_bridge=validator,
        ),
        validator=validator,
    )


def _add_scenario(harness: PrepareHarness, scenario_id: str, *, scenario: dict) -> str:
    package_path = write_v2_scenario_package(
        harness.artifact_root / "source" / scenario_id,
        scenario=scenario,
    )
    manifest = ArtifactPackageReader(package_path).manifest().to_json_dict()
    with session_scope(harness.engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=str(package_path),
                sha256="7" * 64,
                size_bytes=package_path.stat().st_size,
                validation_status="valid",
                validation_report=None,
                package_format_version=manifest["artifactFormatVersion"],
                package_kind=manifest["packageKind"],
                domain_type=manifest["domainType"],
                stage_produced_by=manifest["stage"]["producedBy"],
                stage_handoff_to=manifest["stage"]["handoffTo"],
                primary_member_id=manifest["primaryMemberId"],
                manifest=manifest,
                group_id="100",
                source={"type": "build-world-stage", "groupId": "100"},
            ),
        ).id


def _authored_scenario(
    scenario_id: str,
    *,
    runtime_extensible: bool = False,
    optional_rules: list[dict] | None = None,
) -> dict:
    character_creation = {
        "hardRequirements": ["Bring a table-safe motive."],
    }
    if runtime_extensible:
        character_creation["runtimeExtensible"] = True
    return {
        "meta": {
            "scenarioId": scenario_id,
            "title": scenario_id,
            "contentMode": "authored-scenario",
        },
        "playerSetup": {
            "briefSpoilerFree": f"{scenario_id} waits behind the gate.",
            "characterCreation": character_creation,
            "optionalRules": optional_rules
            if optional_rules is not None
            else [{"id": "letters", "name": "Letters"}],
        },
        "difficultyPresets": [{"id": "normal", "experienceNote": "Balanced."}],
    }


def _select_and_read_lobby(harness: PrepareHarness, artifact_id: str) -> None:
    _ok(
        harness.prepare_tools.select_scenario_bundle(
            {"artifactId": artifact_id, "sourceEventIds": ["m_select"]},
            harness.workspace,
        )
    )
    _ok(harness.prepare_tools.read_scenario_lobby({}, harness.workspace))


def _confirm_character(harness: PrepareHarness, pc_id: str, name: str) -> None:
    _ok(
        harness.player_tools.save_player_character_draft(
            {
                "pcId": pc_id,
                "character": {"id": pc_id, "name": name, "stats": {}},
                "reviewStatus": "confirmed",
                "confirmationSummary": f"{name} confirmed.",
                "confirmationSourceEventIds": [f"m_confirm_{pc_id}"],
                "sourceEventIds": [f"m_draft_{pc_id}"],
            },
            harness.workspace,
        )
    )


def _complete_authored_table(
    harness: PrepareHarness,
    *,
    optional_rules: list[str],
) -> None:
    _ok(
        harness.session_tools.save_table_choices(
            {
                "selectedDifficulty": "normal",
                "replaceOptionalRules": optional_rules,
                "sourceEventIds": ["m_table_choices"],
            },
            harness.workspace,
        )
    )
    _ok(
        harness.session_tools.save_safety_draft(
            {"stopSignal": "pause", "sourceEventIds": ["m_public_safety"]},
            harness.workspace,
        )
    )
    _ok(
        harness.session_tools.record_table_confirmation(
            {
                "summary": "The table confirmed prepare choices.",
                "sourceEventIds": ["m_table_confirm"],
            },
            harness.workspace,
        )
    )


def _save_private_no_concerns(
    harness: PrepareHarness,
    *,
    seat_id: str,
    user_id: str,
) -> None:
    _ok(
        harness.session_tools.save_safety_draft(
            {
                "visibility": "private",
                "seat": seat_id,
                "userId": user_id,
                "noConcerns": True,
                "sourceEventIds": [f"m_no_concerns_{seat_id}"],
            },
            harness.workspace,
        )
    )


def _assemble_and_seal(harness: PrepareHarness, flow_id: str) -> dict:
    draft_id = f"draft_{flow_id}"
    assemble = harness.session_tools.assemble_session_draft(
        {"draftId": draft_id, "sourceEventIds": [f"m_assemble_{flow_id}"]},
        harness.workspace,
    )
    _ok(assemble)
    seal = harness.bundle_tools.seal_prepared_bundle(
        {"draftId": draft_id, "bundleId": flow_id, "sealId": flow_id},
        harness.workspace,
    )
    _ok(seal)
    assert harness.validator.calls
    return assemble["session"]


def _sealed_member(harness: PrepareHarness, member_id: str) -> dict:
    path = Path(harness.workspace["prepareWorkspace"]["sealedPreparedBundle"]["path"])
    with ZipFile(path) as archive:
        package = json.loads(archive.read("package.json").decode("utf-8"))
        member = next(item for item in package["members"] if item["id"] == member_id)
        return json.loads(archive.read(member["path"]).decode("utf-8"))


def _as_private_message(workspace: dict, *, user_id: str, message_id: str) -> None:
    workspace["_runtimeContext"] = {
        "scope": "private",
        "groupId": "100",
        "userId": user_id,
        "messageId": message_id,
    }


def _as_group_message(workspace: dict, *, message_id: str) -> None:
    workspace["_runtimeContext"] = {
        "scope": "group",
        "groupId": "100",
        "userId": "200",
        "messageId": message_id,
    }


def _ok(result: dict) -> dict:
    assert result["ok"] is True, result
    return result
