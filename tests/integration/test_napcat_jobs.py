import json
import re
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.runners.build_world import BuildMilestoneRunner
from trpg_service.runners.run_context import load_prepared_bundle_context
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    get_job,
    get_napcat_job_binding_by_group,
    update_job_checkpoint,
)


def make_fake_skill_source(root: Path) -> Path:
    (root / "engine").mkdir(parents=True)
    (root / "skills" / "build-world").mkdir(parents=True)
    (root / "skills" / "prepare-world").mkdir(parents=True)
    (root / "skills" / "run-world").mkdir(parents=True)
    (root / "schemas").mkdir(parents=True)
    (root / "skills" / "build-world" / "SKILL.md").write_text("build", encoding="utf-8")
    (root / "skills" / "prepare-world" / "SKILL.md").write_text("prepare", encoding="utf-8")
    (root / "skills" / "run-world" / "SKILL.md").write_text("run", encoding="utf-8")
    log_file = root / "engine-calls.jsonl"
    (root / "engine" / "validate.py").write_text(
        "import json, os, sys\n"
        f"open({str(log_file)!r}, 'a', encoding='utf-8').write(json.dumps("
        "{'tool': 'validate', 'args': sys.argv[1:]}, ensure_ascii=False) + '\\n')\n"
        "if os.environ.get('FAKE_ENGINE_VALIDATE_FAIL') == '1':\n"
        "    print('fake validation failed')\n"
        "    sys.exit(2)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    (root / "engine" / "bundle.py").write_text(
        "import json, os, sys\n"
        f"open({str(log_file)!r}, 'a', encoding='utf-8').write(json.dumps("
        "{'tool': 'bundle', 'args': sys.argv[1:]}, ensure_ascii=False) + '\\n')\n"
        "if os.environ.get('FAKE_ENGINE_BUNDLE_FAIL') == '1':\n"
        "    print('fake bundle verification failed')\n"
        "    sys.exit(2)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    return root


def add_artifact_record(app, kind: str, bundle_status: str = "not-bundle") -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=f"memory://{kind}",
        sha256="4" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="valid" if kind.endswith("-json") else "skipped",
        validation_report=None,
        bundle_status=bundle_status,
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": f"memory://{kind}"},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_json_artifact_record(app, path: Path, kind: str, document: dict) -> str:
    path.write_text(json.dumps(document), encoding="utf-8")
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=str(path),
        sha256="6" * 64,
        size_bytes=path.stat().st_size,
        schema_name=None,
        validation_status="valid",
        validation_report=None,
        bundle_status="not-bundle",
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": str(path)},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_text_artifact_record(app, path: Path, kind: str, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=str(path),
        sha256="7" * 64,
        size_bytes=path.stat().st_size,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="not-bundle",
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": str(path)},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_bundle_artifact_record(app, bundle_path: Path, kind: str) -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=str(bundle_path),
        sha256="5" * 64,
        size_bytes=bundle_path.stat().st_size,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": str(bundle_path)},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


class RecordingProvider:
    def __init__(self, response_text: str = "〔公开〕Noted."):
        self.requests = []
        self.response_text = response_text

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


class SequentialProvider:
    def __init__(self, response_texts: list[str]):
        self.requests = []
        self.response_texts = response_texts

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.response_texts) - 1)
        return ModelResponse(text=self.response_texts[index])


class FakeUrlMaterialFetcher:
    def __init__(self, materials: dict[str, dict]):
        self.materials = materials
        self.calls: list[str] = []

    def fetch(self, url: str) -> dict:
        self.calls.append(url)
        return dict(self.materials[url])


def write_scenario_bundle(
    path: Path,
    include_secret_objectives: bool = False,
    include_hard_requirements: bool = False,
    include_player_entry_context: bool = False,
    include_character_mapping_context: bool = False,
    include_stat_minimum: bool = False,
    party_size: dict | None = None,
    build_provenance: dict | None = None,
    source: str | None = None,
    continuation: dict | None = None,
) -> Path:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "observatory.scn.json"},
    }
    keeper_option = {
        "id": "keeper",
        "name": "The Keeper",
        "descriptionSpoilerFree": "A careful witness with keys to the sealed wing.",
    }
    heir_option = {
        "id": "heir",
        "name": "The Heir",
        "descriptionSpoilerFree": "Someone whose family name opens doors and wounds.",
    }
    if include_secret_objectives:
        keeper_option["secretObjective"] = {
            "goal": "Keep the sealed wing closed until dawn.",
            "hiddenRole": "last keyholder",
            "winsIf": "No one opens the sealed wing before dawn.",
        }
        heir_option["secretObjective"] = {
            "goal": "Open the sealed wing and recover the family ledger.",
            "hiddenRole": "dispossessed heir",
            "winsIf": "The family ledger leaves the observatory with you.",
        }
    if include_hard_requirements:
        keeper_option["hardRequirements"] = [
            {
                "id": "sealed-wing-tie",
                "text": "Must explain why the sealed wing matters.",
                "mustMention": "sealed wing key",
            }
        ]
    if include_character_mapping_context:
        keeper_option["statStandard"] = {"scale": "grounded", "maxRank": 2}
        if include_stat_minimum:
            keeper_option["statStandard"]["minRank"] = 0
        keeper_option["leverage"] = ["old etiquette"]
        keeper_option["contentRefs"] = ["starter:archivist"]
        keeper_option["characterCreation"] = {
            "hardRequirements": ["Must be a local with a reason to enter the sealed wing."],
            "recommendedRequirements": ["Has a practical skill useful in an old observatory."],
        }
    scenario = {
        "meta": {"scenarioId": "observatory", "contentMode": "authored-scenario"},
        "playerSetup": {
            "briefSpoilerFree": "The old observatory waits under locked stars.",
            "partySize": party_size or {"min": 1, "max": 3, "supportsSolo": True},
            "castingOptions": [keeper_option, heir_option],
            "optionalRules": [
                {
                    "id": "scar-clock",
                    "name": "Scar Clock",
                    "impactSpoilerFree": "Adds visible pressure when old mistakes return.",
                }
            ],
        },
        "difficultyPresets": [
            {
                "id": "soft",
                "name": "Soft landing",
                "experienceNote": "Mistakes bend the road instead of ending it.",
            },
            {
                "id": "hard",
                "name": "No safety net",
                "experienceNote": "Bad calls can close doors permanently.",
            },
        ],
    }
    if source:
        scenario["meta"]["source"] = source
    if continuation:
        scenario["continuation"] = continuation
    if include_player_entry_context:
        scenario["accessPoints"] = [
            {
                "id": "locked-stair",
                "title": "Locked Stair",
                "descriptionSpoilerFree": "A stairwell lock recognizes an old brass key.",
                "appliesToCasting": ["keeper"],
            }
        ]
        scenario["strongStart"] = [
            {
                "id": "clock-strikes",
                "title": "Clock Strikes",
                "descriptionSpoilerFree": "The table opens as the dome clock strikes thirteen.",
                "appliesToCasting": ["keeper"],
            }
        ]
        scenario["statSchema"] = {
            "mode": "freeform",
            "dimensions": [
                {
                    "id": "nerve",
                    "name": "Nerve",
                    "meaning": "Holding steady under impossible astronomy.",
                }
            ],
        }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("observatory.scn.json", json.dumps(scenario))
        if build_provenance is not None:
            archive.writestr(
                "build-provenance.json",
                json.dumps(build_provenance, ensure_ascii=False),
            )
    return path


def write_table_character_standard_scenario_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "open-table",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "open-table.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "open-table", "contentMode": "authored-scenario"},
        "playerSetup": {
            "briefSpoilerFree": "A frontier city opens its rolls to any plausible arrival.",
            "partySize": {"min": 1, "max": 4, "supportsSolo": True},
            "characterCreation": {
                "hardRequirements": [
                    {
                        "id": "frontier-city-reason",
                        "text": "Must have a concrete reason to enter the frontier city.",
                        "mustMention": "frontier city",
                    }
                ],
                "recommendedRequirements": [
                    "Bring one unresolved tie to a guild, family, or expedition."
                ],
            },
            "statStandard": {"scale": "grounded", "maxRank": 2},
            "optionalRules": [],
        },
        "difficultyPresets": [
            {"id": "standard", "name": "Standard", "experienceNote": "The road stays fair."}
        ],
        "statSchema": {
            "mode": "freeform",
            "dimensions": [{"id": "grit", "name": "Grit"}],
        },
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("open-table.scn.json", json.dumps(scenario))
    return path


def write_toolkit_generator_scenario_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "road-song",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "road-song.scn.json"},
    }
    scenario = {
        "meta": {
            "scenarioId": "road-song",
            "contentMode": "toolkit-generator",
            "authorityDistribution": "GMless-distributed",
            "worldAuthorship": "table-generated",
            "worldGenProtocol": {
                "genProcedure": [
                    {
                        "step": "tone",
                        "question": "What emotional weather should the road carry?",
                        "table": ["hopeful ruins", "quiet dread"],
                    },
                    {
                        "step": "need",
                        "question": "What does the first community need from travelers?",
                        "table": ["a song", "a bridge", "a warning"],
                    },
                ],
                "promptDecks": [
                    {
                        "id": "road-signs",
                        "theme": "signs seen at the edge of travel",
                        "cards": ["broken moon", "floating market"],
                    }
                ],
                "safetyMechanics": "Use pause as the stop signal before changing a scene.",
                "facilitationKit": {
                    "readingTheTable": "Invite quieter players before resolving a prompt.",
                    "pacing": "Close each scene after one meaningful change.",
                },
            },
        },
        "playerSetup": {
            "briefSpoilerFree": "A road-song toolkit for making a shared wandering world.",
            "partySize": {"min": 1, "max": 4, "supportsSolo": True},
            "optionalRules": [],
        },
        "difficultyPresets": [],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("road-song.scn.json", json.dumps(scenario))
    return path


def write_rule_package_runtime_extensible_scenario_bundle(path: Path) -> Path:
    rule_dir = "deps/obsidian-gate-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/obsidian-gate-core.ruleengine.json"
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "observatory.scn.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "obsidian-gate-core",
                "version": "0.1.0",
                "file": rule_manifest_file,
                "members": [
                    f"{rule_dir}/engine.py",
                    f"{rule_dir}/content-schema.json",
                    f"{rule_dir}/vocab.json",
                ],
            }
        ],
    }
    keeper_option = {
        "id": "keeper",
        "name": "The Keeper",
        "descriptionSpoilerFree": "A careful witness with keys to the sealed wing.",
        "contentRefs": ["starter:archivist"],
        "hardRequirements": [
            {
                "id": "sealed-wing-tie",
                "text": "Must explain why the sealed wing matters.",
                "mustMention": "sealed wing key",
            }
        ],
        "characterCreation": {
            "hardRequirements": ["Must be a local with a reason to enter the sealed wing."],
            "runtimeExtensible": [{"type": "background", "stage": "prepare"}],
        },
    }
    scenario = {
        "meta": {
            "scenarioId": "observatory",
            "contentMode": "authored-scenario",
            "rulePackages": [{"package": "obsidian-gate-core", "version": "0.1.0"}],
        },
        "playerSetup": {
            "briefSpoilerFree": "The old observatory waits under locked stars.",
            "partySize": {"min": 1, "max": 3, "supportsSolo": True},
            "castingOptions": [keeper_option],
            "optionalRules": [],
        },
        "difficultyPresets": [
            {"id": "normal", "name": "Normal", "experienceNote": "The road stays steady."},
            {"id": "hard", "name": "Hard", "experienceNote": "The road bites back."},
        ],
    }
    rule_manifest = {
        "meta": {"id": "obsidian-gate-core", "version": "0.1.0"},
        "entry": "engine.py",
        "vocab": "vocab.json",
        "contentSchema": "content-schema.json",
    }
    content_schema = {
        "types": {
            "background": {
                "shape": {
                    "required": ["name", "features"],
                    "fields": {
                        "name": {"type": "string"},
                        "features": {"type": "array", "minItems": 1},
                    },
                },
                "runtimeExtensible": {"stage": "prepare"},
            },
            "artifact": {
                "shape": {"required": ["name"], "fields": {"name": {"type": "string"}}}
            },
        }
    }
    engine = (
        "def validate_content(content_type, item):\n"
        "    return []\n"
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("observatory.scn.json", json.dumps(scenario))
        archive.writestr(rule_manifest_file, json.dumps(rule_manifest))
        archive.writestr(f"{rule_dir}/engine.py", engine)
        archive.writestr(f"{rule_dir}/content-schema.json", json.dumps(content_schema))
        archive.writestr(f"{rule_dir}/vocab.json", json.dumps({}))
    return path


def write_library_bundle(
    path: Path,
    *,
    bundle_type: str,
    primary_role: str,
    primary_file: str,
    primary_doc: dict,
    build_provenance: dict,
    extra_members: dict[str, str | dict | list] | None = None,
) -> Path:
    manifest = {
        "bundleType": bundle_type,
        "schemaVersion": "0.1",
        "producedBy": "build",
        "primary": {"role": primary_role, "file": primary_file},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(primary_file, json.dumps(primary_doc))
        for member, content in (extra_members or {}).items():
            if isinstance(content, str):
                archive.writestr(member, content)
            else:
                archive.writestr(member, json.dumps(content, ensure_ascii=False))
        archive.writestr(
            "build-provenance.json",
            json.dumps(build_provenance, ensure_ascii=False),
        )
    return path


def make_app(tmp_path: Path):
    return create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=make_fake_skill_source(tmp_path / "skill-source"),
        )
    )


def active_prepare_job_id(app, group_id: str = "100") -> str:
    with session_scope(app.state.engine) as session:
        binding = get_napcat_job_binding_by_group(session, group_id)
        assert binding is not None
        return binding.job_id


def active_build_job_id(app, group_id: str = "100") -> str:
    with session_scope(app.state.engine) as session:
        binding = get_napcat_job_binding_by_group(session, group_id)
        assert binding is not None
        job = get_job(session, binding.job_id)
        assert job is not None
        assert job.type == "build-world"
        return job.id


def assert_player_facing_prepare_message(message: str) -> None:
    forbidden_terms = [
        "step=",
        "activeJob=",
        "prepare-world",
        "build-world",
        "scenario-bundle",
        "artifact",
        "/trpg",
    ]
    for term in forbidden_terms:
        assert term not in message


def assert_player_facing_prepare_completion_message(message: str) -> None:
    assert_player_facing_prepare_message(message)
    forbidden_terms = [
        "preparedBundle=",
        "activeJob=",
        "step=",
        "prepared-bundle",
        "run-world",
    ]
    for term in forbidden_terms:
        assert term not in message


def assert_player_facing_build_guidance(message: str) -> None:
    forbidden_terms = [
        "/trpg",
        "activeJob=",
        "step=",
        "build-world",
        "job_",
    ]
    for term in forbidden_terms:
        assert term not in message


def assert_player_facing_build_completion_message(message: str) -> None:
    forbidden_terms = [
        "/trpg",
        "activeJob=",
        "step=",
        "build-world",
        "prepare-world",
        "scenarioBundle=",
        "backgroundPackage=",
        "rulePackage=",
        "scenario-bundle",
        "background-package",
        "rule-package",
        "job_",
    ]
    for term in forbidden_terms:
        assert term not in message


def extract_visible_artifact_id(message: str) -> str:
    match = re.search(r"\bart_[0-9a-f]+\b", message)
    assert match is not None, message
    return match.group(0)


def assert_player_facing_job_status_message(message: str) -> None:
    forbidden_terms = [
        "TRPG Active Job",
        "activeJob=",
        "type=",
        "status=",
        "step=",
        "events=",
        "build-world",
        "prepare-world",
        "run-world",
        "job_",
        "active job",
    ]
    for term in forbidden_terms:
        assert term not in message


def assert_player_facing_run_start_message(message: str) -> None:
    forbidden_terms = [
        "/trpg",
        "activeJob=",
        "step=",
        "preparedBundle=",
        "prepared-bundle",
        "run-world",
        "artifact",
        "job_",
    ]
    for term in forbidden_terms:
        assert term not in message


def receive_group_action(websocket) -> dict:
    for _ in range(10):
        action = websocket.receive_json()
        if action.get("action") == "send_group_msg":
            return action
    raise AssertionError("No send_group_msg action received")


def group_message(message_id: int, user_id: int, raw_message: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": raw_message,
    }


def private_message(message_id: int, user_id: int, raw_message: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "private",
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": raw_message,
    }


def advance_prepare_job_to_difficulty_selection(app, websocket, scenario_bundle_id: str) -> str:
    websocket.send_json(group_message(900, 200, f"/prepare world {scenario_bundle_id}"))
    websocket.receive_json()
    job_id = active_prepare_job_id(app)
    websocket.send_json(group_message(901, 200, "/trpg choose keeper"))
    websocket.receive_json()
    websocket.send_json(
        group_message(
            902,
            200,
            "/trpg character Lin | A careful archivist who keeps the sealed-wing keys.",
        )
    )
    websocket.receive_json()
    websocket.send_json(group_message(903, 200, "/trpg confirm character"))
    websocket.receive_json()
    return job_id


def advance_prepare_job_to_optional_rules_selection(app, websocket, scenario_bundle_id: str) -> str:
    job_id = advance_prepare_job_to_difficulty_selection(app, websocket, scenario_bundle_id)
    websocket.send_json(group_message(904, 200, "/trpg difficulty hard"))
    websocket.receive_json()
    return job_id


def advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id: str) -> str:
    job_id = advance_prepare_job_to_optional_rules_selection(app, websocket, scenario_bundle_id)
    websocket.send_json(group_message(905, 200, "/trpg optional scar-clock"))
    websocket.receive_json()
    return job_id


def advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id: str) -> str:
    job_id = advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id)
    websocket.send_json(
        group_message(
            906,
            200,
            "/trpg safety stop=pause; lines=eye injury, animal harm; veils=romance",
        )
    )
    websocket.receive_json()
    return job_id


def accept_all_build_milestones(websocket, first_message_id: int = 700) -> None:
    for offset in range(5):
        websocket.send_json(group_message(first_message_id + offset, 200, "/trpg build accept"))
        websocket.receive_json()


def set_confirmed_build_milestones(app, job_id: str, milestones: list[dict]) -> None:
    with session_scope(app.state.engine) as session:
        job = get_job(session, job_id)
        assert job is not None
        update_job_checkpoint(
            session,
            job,
            {
                **(job.checkpoint or {}),
                "step": "ready-for-final-confirm",
                "currentMilestone": None,
                "confirmedMilestones": milestones,
            },
        )


def test_napcat_build_job_command_binds_group_and_records_multi_author_input(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(800, 200, "/create world Haunted observatory"))
        started = websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(801, 200, "Keep it investigative and low combat."))
        initiator_ack = websocket.receive_json()
        websocket.send_json(group_message(802, 201, "I want the ghost to be sympathetic."))
        coauthor_ack = websocket.receive_json()
        websocket.send_json(group_message(803, 200, "/trpg job status"))
        status = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    user_inputs = [event for event in events if event["kind"] == "user-input"]

    assert started["action"] == "send_group_msg"
    assert started["params"]["group_id"] == 100
    assert_player_facing_build_guidance(started["params"]["message"])
    assert_player_facing_build_guidance(initiator_ack["params"]["message"])
    assert_player_facing_build_guidance(coauthor_ack["params"]["message"])
    assert job["type"] == "build-world"
    assert job["status"] == "waiting-for-user"
    assert job["input"]["brief"] == "Haunted observatory"
    assert job["checkpoint"]["step"] == "scale-and-budget"
    assert job["checkpoint"]["initiator"]["platformUserId"] == "200"
    assert job["checkpoint"]["lastInput"]["text"] == "I want the ghost to be sympathetic."
    assert job["checkpoint"]["currentMilestone"]["source"] == "fallback"

    assert [event["payload"]["text"] for event in user_inputs] == [
        "Keep it investigative and low combat.",
        "I want the ghost to be sympathetic.",
    ]
    assert user_inputs[0]["payload"]["role"] == "initiator"
    assert user_inputs[1]["payload"]["role"] == "coauthor"
    assert user_inputs[0]["payload"]["source"] == "napcat-group"
    assert user_inputs[0]["payload"]["groupId"] == "100"
    assert user_inputs[0]["payload"]["userId"] == "200"
    assert user_inputs[0]["payload"]["messageId"] == "801"
    assert_player_facing_job_status_message(status["params"]["message"])
    assert "共创" in status["params"]["message"]
    assert "进行中" in status["params"]["message"]
    assert "世界规模" in status["params"]["message"]


def test_napcat_build_guidance_uses_natural_language_not_legacy_commands(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8030, 200, "/create world Haunted observatory"))
        started = websocket.receive_json()
        assert_player_facing_build_guidance(started["params"]["message"])
        assert "自然语言" in started["params"]["message"]

        websocket.send_json(group_message(8031, 200, "确认当前里程碑"))
        next_milestone = websocket.receive_json()
        assert_player_facing_build_guidance(next_milestone["params"]["message"])
        assert "自然语言" in next_milestone["params"]["message"]

        for offset in range(4):
            websocket.send_json(group_message(8032 + offset, 200, "确认当前里程碑"))
            final_gate = websocket.receive_json()

    assert_player_facing_build_guidance(final_gate["params"]["message"])
    assert "生成产物" in final_gate["params"]["message"]


def test_napcat_build_job_drafts_first_milestone_from_starting_brief(tmp_path):
    app = make_app(tmp_path)
    app.state.floor_runtime.group_job_manager.build_runner = BuildMilestoneRunner(
        provider=RecordingProvider(
            json.dumps(
                {
                    "summary": "Start with a two-player observatory mystery about a kind ghost.",
                    "proposal": {
                        "partySize": {"min": 1, "max": 2, "supportsSolo": True},
                        "scope": "one-shot",
                        "anchor": "the dome clock strikes thirteen",
                    },
                    "questions": ["Should the ending feel hopeful or bitter?"],
                }
            )
        )
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8031, 200, "/create world Haunted observatory"))
        started = websocket.receive_json()
        job_id = active_build_job_id(app)

    job = client.get(f"/jobs/{job_id}").json()
    provider = app.state.floor_runtime.group_job_manager.build_runner.provider

    assert provider.requests[0].purpose == "build"
    assert "Haunted observatory" in provider.requests[0].messages[1]["content"]
    assert "Start with a two-player observatory mystery" in started["params"]["message"]
    assert job["checkpoint"]["currentMilestone"]["source"] == "model"
    assert job["checkpoint"]["currentMilestone"]["proposal"]["anchor"] == (
        "the dome clock strikes thirteen"
    )


def test_napcat_build_draft_renders_author_world_map_and_review_context(tmp_path):
    app = make_app(tmp_path)
    app.state.floor_runtime.group_job_manager.build_runner = BuildMilestoneRunner(
        provider=RecordingProvider(
            json.dumps(
                {
                    "summary": "The observatory has become a compact ghost mystery.",
                    "proposal": {"anchor": "the dome clock strikes thirteen"},
                    "worldMap": [
                        "The dead astronomer wants the clock repaired, not revenge.",
                        "The town council benefits if the observatory stays sealed.",
                    ],
                    "changeLedger": [
                        "Kept the kind ghost from the original brief.",
                        "Set aside the war subplot as a later seed.",
                    ],
                    "reviewFocus": [
                        "Confirm whether the council is corrupt or merely afraid.",
                    ],
                    "pendingFacts": [
                        {
                            "subject": "dead astronomer",
                            "fact": "was murdered by the council",
                            "status": "pending-review",
                        }
                    ],
                    "questions": ["Should the ending feel hopeful or bitter?"],
                }
            )
        )
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8032, 200, "/create world Haunted observatory"))
        drafted = websocket.receive_json()
        job_id = active_build_job_id(app)

    job = client.get(f"/jobs/{job_id}").json()
    message = drafted["params"]["message"]

    assert "作者可读世界图" in message
    assert "The dead astronomer wants the clock repaired" in message
    assert "这一轮变更" in message
    assert "Set aside the war subplot" in message
    assert "需要拍板" in message
    assert "council is corrupt" in message
    assert "待确认承重事实" in message
    assert "dead astronomer" in message
    assert job["checkpoint"]["currentMilestone"]["worldMap"][0] == (
        "The dead astronomer wants the clock repaired, not revenge."
    )
    assert job["checkpoint"]["currentMilestone"]["pendingFacts"][0]["status"] == (
        "pending-review"
    )


def test_napcat_build_job_initiator_can_cancel_with_natural_language(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(804, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(805, 200, "取消这次共创，先不做了。"))
        cancelled = websocket.receive_json()
        websocket.send_json(group_message(806, 200, "/trpg job status"))
        status = websocket.receive_json()
        websocket.send_json(group_message(807, 200, "This should not enter the old job."))
        after_cancel = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert cancelled["action"] == "send_group_msg"
    assert cancelled["params"]["message"] == "已取消当前共创任务。"
    assert "activeJob=" not in cancelled["params"]["message"]
    assert job_id not in cancelled["params"]["message"]
    assert_player_facing_job_status_message(status["params"]["message"])
    assert status["params"]["message"] == "当前 QQ 群没有正在进行的流程。"
    assert after_cancel["ok"] is True
    assert after_cancel["kind"] == "message"
    assert job["status"] == "cancelled"
    assert job["error"] is None
    assert job["checkpoint"]["cancelledBy"]["platformUserId"] == "200"
    assert job["checkpoint"]["cancelledBy"]["sourceText"] == "取消这次共创，先不做了。"
    assert job["checkpoint"]["cancelledBy"]["scope"] == "napcat-group"
    assert [event["kind"] for event in events if event["kind"] == "job-cancelled"] == [
        "job-cancelled"
    ]
    assert "This should not enter the old job." not in str(events)


def test_napcat_build_job_coauthor_cannot_cancel(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8041, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(8042, 201, "取消这个任务。"))
        rejected = websocket.receive_json()
        websocket.send_json(group_message(8043, 200, "/trpg job status"))
        status = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert rejected["params"]["message"] == "只有发起者可以取消当前共创任务。"
    assert_player_facing_job_status_message(status["params"]["message"])
    assert "共创" in status["params"]["message"]
    assert "进行中" in status["params"]["message"]
    assert job["status"] == "waiting-for-user"


def test_napcat_build_job_can_start_from_existing_run_artifact_context(tmp_path):
    app = make_app(tmp_path)
    run_artifact_id = add_artifact_record(app, "run-json")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                825,
                200,
                f"/create world Continue from {run_artifact_id} and make the next scenario.",
            )
        )
        started = websocket.receive_json()
        job_id = active_build_job_id(app)

    job = client.get(f"/jobs/{job_id}").json()

    assert started["action"] == "send_group_msg"
    assert job["type"] == "build-world"
    assert job["status"] == "waiting-for-user"
    assert job["inputArtifactIds"] == [run_artifact_id]
    assert job["input"]["brief"] == f"Continue from {run_artifact_id} and make the next scenario."
    assert job["input"]["authoringSources"] == [
        {"artifactId": run_artifact_id, "kind": "run-json"}
    ]
    assert job["checkpoint"]["sourceArtifacts"] == [
        {"artifactId": run_artifact_id, "kind": "run-json"}
    ]


def test_napcat_build_job_records_background_package_product_type(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(826, 200, "/create world 做一个可复用的城市背景包。")
        )
        started = websocket.receive_json()
        job_id = active_build_job_id(app)

    job = client.get(f"/jobs/{job_id}").json()

    assert started["action"] == "send_group_msg"
    assert job["input"]["brief"] == "做一个可复用的城市背景包。"
    assert job["input"]["productType"] == "background-package"
    assert job["checkpoint"]["productType"] == "background-package"
    assert job["checkpoint"]["currentMilestone"]["id"] == "canon-scope"
    assert job["checkpoint"]["currentMilestone"]["title"] == "正典范围"


def test_napcat_build_job_records_rule_package_product_type(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(827, 200, "/create world 做一套轻量 d6 规则引擎包。")
        )
        started = websocket.receive_json()
        job_id = active_build_job_id(app)

    job = client.get(f"/jobs/{job_id}").json()

    assert started["action"] == "send_group_msg"
    assert job["input"]["brief"] == "做一套轻量 d6 规则引擎包。"
    assert job["input"]["productType"] == "rule-package"
    assert job["checkpoint"]["productType"] == "rule-package"
    assert job["checkpoint"]["currentMilestone"]["id"] == "rules-scope"
    assert job["checkpoint"]["currentMilestone"]["title"] == "规则范围"


def test_napcat_build_control_without_active_job_is_player_facing(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(82701, 200, "/trpg build accept"))
        response = websocket.receive_json()

    assert response["action"] == "send_group_msg"
    assert_player_facing_build_guidance(response["params"]["message"])
    assert "没有" in response["params"]["message"]
    assert "共创" in response["params"]["message"]


def test_napcat_build_background_package_accept_advances_product_milestone(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(8271, 200, "/create world 做一个可复用的城市背景包。")
        )
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(8272, 200, "/trpg build accept"))
        accepted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert_player_facing_build_guidance(accepted["params"]["message"])
    assert "当前创作环节：正典实体" in accepted["params"]["message"]
    assert job["checkpoint"]["currentMilestone"]["id"] == "canon-entities"
    assert job["checkpoint"]["confirmedMilestones"][0]["id"] == "canon-scope"


def test_napcat_build_rule_package_accept_advances_product_milestone(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(8273, 200, "/create world 做一套轻量 d6 规则引擎包。")
        )
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(8274, 200, "/trpg build accept"))
        accepted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert_player_facing_build_guidance(accepted["params"]["message"])
    assert "当前创作环节：机制模型" in accepted["params"]["message"]
    assert job["checkpoint"]["currentMilestone"]["id"] == "mechanics-model"
    assert job["checkpoint"]["confirmedMilestones"][0]["id"] == "rules-scope"


def test_napcat_build_background_package_prompt_carries_product_type(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Shape the reusable city canon.",
                "proposal": {"canonSlices": ["city factions"]},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(828, 200, "/create world 做一个可复用的城市背景包。")
        )
        websocket.receive_json()
        websocket.send_json(group_message(829, 200, "先确认这座城的正典边界。"))
        websocket.receive_json()

    system_prompt = provider.requests[0].messages[0]["content"]
    user_prompt = provider.requests[0].messages[1]["content"]
    assert "background-package" in system_prompt
    assert "hardConstraints" in system_prompt
    assert "productType" in user_prompt
    assert "background-package" in user_prompt


def test_napcat_build_rule_package_prompt_carries_product_type(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Shape the reusable d6 engine.",
                "proposal": {"engine": "d6 pool"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(830, 200, "/create world 做一套轻量 d6 规则引擎包。")
        )
        websocket.receive_json()
        websocket.send_json(group_message(831, 200, "先确认判定机制和例题。"))
        websocket.receive_json()

    system_prompt = provider.requests[0].messages[0]["content"]
    user_prompt = provider.requests[0].messages[1]["content"]
    assert "rule-package" in system_prompt
    assert "run_examples" in system_prompt
    assert "productType" in user_prompt
    assert "rule-package" in user_prompt


def test_napcat_build_job_requires_initiator_to_accept_milestone(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(804, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(805, 201, "/trpg build accept"))
        rejected = websocket.receive_json()

        websocket.send_json(group_message(806, 200, "/trpg build accept"))
        accepted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert_player_facing_build_guidance(rejected["params"]["message"])
    assert_player_facing_build_guidance(accepted["params"]["message"])
    assert "当前创作环节：多样化骨架" in accepted["params"]["message"]
    assert job["status"] == "waiting-for-user"
    assert job["checkpoint"]["step"] == "diversity-skeleton"
    assert job["checkpoint"]["currentMilestone"]["id"] == "diversity-skeleton"
    assert job["checkpoint"]["confirmedMilestones"][0]["id"] == "scale-and-budget"
    assert job["checkpoint"]["confirmedMilestones"][0]["acceptedBy"]["platformUserId"] == "200"
    decision_events = [
        event["kind"]
        for event in events
        if event["kind"] in {"build-milestone-rejected", "build-milestone-accepted"}
    ]
    assert decision_events == [
        "build-milestone-rejected",
        "build-milestone-accepted",
    ]


def test_napcat_build_job_accepts_milestone_from_clear_natural_language(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8061, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(8062, 201, "Looks good, accept this milestone."))
        rejected = websocket.receive_json()

        websocket.send_json(group_message(8063, 200, "Looks good, accept this milestone."))
        accepted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    build_events = [event for event in events if event["kind"].startswith("build-")]

    assert_player_facing_build_guidance(rejected["params"]["message"])
    assert_player_facing_build_guidance(accepted["params"]["message"])
    assert "当前创作环节：多样化骨架" in accepted["params"]["message"]
    assert job["checkpoint"]["step"] == "diversity-skeleton"
    assert job["checkpoint"]["confirmedMilestones"][0]["id"] == "scale-and-budget"
    assert job["checkpoint"]["confirmedMilestones"][0]["acceptedInput"] == (
        "Looks good, accept this milestone."
    )
    assert build_events[0]["kind"] == "build-milestone-drafted"
    assert build_events[1]["kind"] == "build-milestone-rejected"
    assert build_events[1]["payload"]["sourceText"] == "Looks good, accept this milestone."
    assert build_events[2]["kind"] == "build-milestone-accepted"
    assert build_events[2]["payload"]["sourceText"] == "Looks good, accept this milestone."
    assert [event["kind"] for event in build_events] == [
        "build-milestone-drafted",
        "build-milestone-rejected",
        "build-milestone-accepted",
    ]


def test_napcat_build_revise_prefix_is_natural_language_during_active_job(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "The milestone was refreshed from the author's natural-language note.",
                "proposal": {"scope": "one-shot", "tone": "softer"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(807, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(
            group_message(
                808,
                200,
                "/trpg build revise Make it a one-shot for 2 players with a softer ending.",
            )
        )
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    milestone = job["checkpoint"]["currentMilestone"]
    prompt = provider.requests[-1].messages[2]["content"]

    assert "The milestone was refreshed" in drafted["params"]["message"]
    assert job["checkpoint"]["step"] == "scale-and-budget"
    assert milestone["id"] == "scale-and-budget"
    assert "revisionNotes" not in milestone
    assert milestone["source"] == "model"
    assert "/trpg build revise Make it a one-shot" in prompt


def test_napcat_build_draft_prefix_is_natural_language_during_active_job(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "A two-player observatory mystery with a sympathetic ghost.",
                "proposal": {
                    "partySize": {"min": 1, "max": 2, "supportsSolo": True},
                    "scope": "one-shot",
                },
                "questions": ["Should the ending lean hopeful or bitter?"],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(809, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(810, 200, "Keep it investigative."))
        websocket.receive_json()
        websocket.send_json(group_message(811, 200, "/trpg build draft"))
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    milestone = job["checkpoint"]["currentMilestone"]
    prompt = provider.requests[-1].messages[2]["content"]

    assert "A two-player observatory mystery" in drafted["params"]["message"]
    assert "Should the ending lean hopeful or bitter?" in drafted["params"]["message"]
    assert milestone["id"] == "scale-and-budget"
    assert milestone["summary"] == "A two-player observatory mystery with a sympathetic ghost."
    assert milestone["proposal"]["partySize"]["max"] == 2
    assert milestone["questions"] == ["Should the ending lean hopeful or bitter?"]
    assert milestone["source"] == "model"
    assert "/trpg build draft" in prompt


def test_napcat_create_world_starts_build_with_natural_language_brief(tmp_path):
    app = make_app(tmp_path)
    app.state.floor_runtime.group_job_manager.build_runner.provider = RecordingProvider(
        json.dumps(
            {
                "summary": "A world where dragon clans remember inherited skies.",
                "proposal": {"partySize": {"min": 1, "max": 4}},
                "questions": [],
            }
        )
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                8111,
                200,
                "/create world 我想要一个都是龙族的世界，冲突来自血脉记忆。",
            )
        )
        started = websocket.receive_json()

    job_id = active_build_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()
    prompt = app.state.floor_runtime.group_job_manager.build_runner.provider.requests[0].messages[
        1
    ]["content"]

    assert "A world where dragon clans remember inherited skies." in started["params"]["message"]
    assert job["input"]["brief"] == "我想要一个都是龙族的世界，冲突来自血脉记忆。"
    assert "我想要一个都是龙族的世界" in prompt


def test_napcat_build_natural_language_input_refreshes_model_draft(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "A low-combat investigative observatory mystery.",
                "proposal": {"tone": "quiet dread", "combatDensity": "low"},
                "questions": ["Should the ghost be an ally or a pressure source?"],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(812, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(group_message(813, 200, "Keep it investigative and low combat."))
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    milestone = job["checkpoint"]["currentMilestone"]
    prompt = provider.requests[-1].messages[2]["content"]

    assert "A low-combat investigative observatory mystery" in drafted["params"]["message"]
    assert "Should the ghost be an ally or a pressure source?" in drafted["params"]["message"]
    assert "Keep it investigative and low combat." in prompt
    assert "authorInterruptionPolicy" in prompt
    assert "mixed-initiative-interruption" in prompt
    assert "classify-locate-route" in prompt
    assert "return-to-current-rhythm" in prompt
    assert milestone["source"] == "model"
    assert milestone["proposal"]["combatDensity"] == "low"


def test_napcat_build_prefixed_natural_language_during_active_job_refreshes_draft(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "The active build absorbed the authoring note.",
                "proposal": {"focus": "river oath consequences"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(814, 200, "/create world 做一个河神誓约调查本。"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(
            group_message(815, 200, "/trpg build 新增一个被河流记住的背誓者。")
        )
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prompt = provider.requests[-1].messages[2]["content"]

    assert "The active build absorbed the authoring note." in drafted["params"]["message"]
    assert "build-world 已在运行" not in drafted["params"]["message"]
    assert "/trpg build 新增一个被河流记住的背誓者。" in prompt
    assert job["checkpoint"]["currentMilestone"]["source"] == "model"


def test_napcat_build_draft_includes_existing_artifact_sources_in_model_context(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Continue the table fallout into a new scenario.",
                "proposal": {"scope": "one-shot"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    run_artifact_id = add_json_artifact_record(
        app,
        tmp_path / "sealed-wing.run.json",
        "run-json",
        {
            "meta": {"campaignId": "camp_observatory", "schemaVersion": "0.1"},
            "activeScenario": {
                "scenarioId": "sealed-wing-aftermath",
                "scenarioRef": "observatory.scn.json",
            },
            "worldState": {
                "basePins": ["meteor-ledger"],
                "overlay": {"threat": "the clock has started answering back"},
            },
            "party": [
                {
                    "seatId": "s1",
                    "name": "Lin",
                    "summary": "Archivist who opened the sealed wing.",
                }
            ],
            "sessionLog": [
                {"turn": 1, "public": "The observatory dome refused to open."},
                {
                    "turn": 2,
                    "public": "Lin opened the sealed wing and freed the clock.",
                },
            ],
            "pending": ["Decide what the clock wants next."],
        },
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                825,
                200,
                f"/create world Continue from {run_artifact_id} and make the next scenario.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(826, 200, "/trpg build draft"))
        websocket.receive_json()

    prompt = provider.requests[0].messages[1]["content"]

    assert run_artifact_id in prompt
    assert "authoringSources" in prompt
    assert "artifactSummaries" in prompt
    assert "run-json" in prompt
    assert "sealed-wing-aftermath" in prompt
    assert "Lin" in prompt
    assert "opened the sealed wing" in prompt
    assert "Decide what the clock wants next" in prompt


def test_napcat_build_draft_includes_campaign_carryover_context(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Carry the campaign aftermath into the next scenario.",
                "proposal": {"scope": "one-shot"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    campaign_artifact_id = add_json_artifact_record(
        app,
        tmp_path / "sealed-wing.camp.json",
        "campaign-json",
        {
            "meta": {
                "campaignId": "camp_observatory",
                "schemaVersion": "0.1",
                "title": "Sealed Wing Campaign",
                "backgroundStack": [{"package": "observatory", "version": "1.2.0"}],
            },
            "worldState": {
                "basePins": [{"package": "observatory", "version": "1.2.0"}],
                "overlay": {
                    "events": [
                        {
                            "id": "event_clock_freed",
                            "seq": 1,
                            "when": "past",
                            "description": "Lin freed the clock under the sealed dome.",
                            "provenance": "established",
                        }
                    ],
                    "clocks": [
                        {
                            "id": "clock_star_lens",
                            "name": "Star Lens wakes",
                            "segments": 6,
                            "filled": 2,
                        }
                    ],
                },
            },
            "party": [
                {
                    "id": "pc_lin",
                    "name": "Lin",
                    "stats": {"nerve": 2},
                    "growth": {"scar": "heard the thirteenth bell"},
                }
            ],
            "scenarioLog": [
                {
                    "scenarioId": "sealed-wing-aftermath",
                    "status": "played",
                    "outcome": "The clock escaped its observatory prison.",
                    "recap": "Lin opened the sealed wing and changed the town calendar.",
                }
            ],
            "standingConfig": {
                "safety": {"lines": ["eye injury"], "stopSignal": "pause"},
                "difficulty": {"selected": "hard", "runtimeAdjustable": True},
            },
            "longHorizon": {
                "fronts": ["the freed clock seeks witnesses"],
                "eraNotes": "Every winter night is one hour longer.",
            },
            "ruleDataExtensions": [
                {
                    "type": "condition",
                    "id": "bell-scar",
                    "def": {
                        "label": "Bell Scar",
                        "rules": "Once per session, hear the missing hour.",
                    },
                    "rulePackage": "bell-omens",
                    "origin": "crafted",
                    "stage": "run",
                }
            ],
        },
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                827,
                200,
                f"/create world Continue from {campaign_artifact_id} and make the next winter scenario.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(828, 200, "Use the campaign carry-over first."))
        websocket.receive_json()

    prompt = provider.requests[0].messages[1]["content"]

    assert campaign_artifact_id in prompt
    assert "campaign-json" in prompt
    assert "camp_observatory" in prompt
    assert "Lin opened the sealed wing" in prompt
    assert "Bell Scar" in prompt
    assert "Every winter night is one hour longer" in prompt
    assert "promotionCandidates" in prompt
    assert "authorConfirmationRequired" in prompt
    assert "background-package" in prompt
    assert "rule-package" in prompt
    assert "serviceMustNotAutoPromote" in prompt


def test_napcat_build_confirm_folds_campaign_json_into_continuation(tmp_path):
    app = make_app(tmp_path)
    campaign = {
        "meta": {
            "campaignId": "camp_observatory",
            "schemaVersion": "0.1",
            "backgroundStack": [{"package": "observatory", "version": "1.2.0"}],
        },
        "worldState": {
            "basePins": [{"package": "observatory", "version": "1.2.0"}],
            "overlay": {
                "events": [
                    {
                        "id": "event_clock_freed",
                        "seq": 1,
                        "when": "past",
                        "description": "Lin freed the clock under the sealed dome.",
                        "provenance": "established",
                    }
                ],
                "clocks": [
                    {
                        "id": "clock_star_lens",
                        "name": "Star Lens wakes",
                        "segments": 6,
                        "filled": 2,
                    }
                ],
            },
        },
        "party": [
            {
                "id": "pc_lin",
                "name": "Lin",
                "stats": {"nerve": 2},
                "growth": {"scar": "heard the thirteenth bell"},
            }
        ],
        "scenarioLog": [
            {
                "scenarioId": "sealed-wing-aftermath",
                "status": "played",
                "recap": "Lin opened the sealed wing and changed the town calendar.",
            }
        ],
        "standingConfig": {
            "safety": {"lines": ["eye injury"], "stopSignal": "pause"},
            "difficulty": {"selected": "hard", "runtimeAdjustable": True},
        },
        "longHorizon": {
            "fronts": ["the freed clock seeks witnesses"],
            "eraNotes": "Every winter night is one hour longer.",
        },
        "ruleDataExtensions": [
            {
                "type": "condition",
                "id": "bell-scar",
                "def": {
                    "label": "Bell Scar",
                    "rules": "Once per session, hear the missing hour.",
                },
                "rulePackage": "bell-omens",
                "origin": "crafted",
                "stage": "run",
            }
        ],
    }
    campaign_artifact_id = add_json_artifact_record(
        app,
        tmp_path / "sealed-wing.camp.json",
        "campaign-json",
        campaign,
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                829,
                200,
                f"/create world Continue from {campaign_artifact_id} and make the next winter scenario.",
            )
        )
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 8291)
        websocket.send_json(group_message(8296, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()
    job = client.get(f"/jobs/{job_id}").json()

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert job["status"] == "completed"
    assert scenario["meta"]["source"] == "continue"
    assert scenario["continuation"] == {
        "fromCampaign": "camp_observatory",
        "carriedWorld": campaign["worldState"],
        "carriedParty": campaign["party"],
        "carriedStandingConfig": campaign["standingConfig"],
        "carriedLongHorizon": campaign["longHorizon"],
        "carriedRuleData": campaign["ruleDataExtensions"],
    }


def test_napcat_build_draft_includes_existing_build_artifact_summary_in_model_context(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Revise the observatory into a sharper scenario.",
                "proposal": {"scope": "one-shot"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                827,
                200,
                f"/create world Revise {scenario_bundle_id} into a colder sequel.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(828, 200, "/trpg build draft"))
        websocket.receive_json()

    prompt = provider.requests[-1].messages[1]["content"]

    assert scenario_bundle_id in prompt
    assert "artifactSummaries" in prompt
    assert "scenario-bundle" in prompt
    assert "observatory" in prompt
    assert "The old observatory waits under locked stars" in prompt
    assert "The Keeper" in prompt
    assert "Scar Clock" in prompt


def test_napcat_build_draft_indexes_existing_bundle_build_provenance(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Use the previous author decisions as iteration material.",
                "proposal": {"iteration": "colder sequel"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    provenance = {
        "phase": "build-world",
        "jobId": "job_previous",
        "productType": "scenario-bundle",
        "brief": "Original haunted observatory",
        "sourceArtifacts": [],
        "researchMaterials": [],
        "confirmedMilestones": [
            {
                "id": "scale-and-budget",
                "summary": "Confirmed scale keeps two players trapped overnight.",
                "proposal": {
                    "clock": "CLOCK_STRIKES_THIRTEEN",
                    "pressure": "The sealed wing answers only after midnight.",
                },
            }
        ],
    }
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        build_provenance=provenance,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                827,
                200,
                f"/create world Revise {scenario_bundle_id} into a colder sequel.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(828, 200, "Carry forward the accepted decisions."))
        websocket.receive_json()

    prompt = provider.requests[-1].messages[1]["content"]

    assert scenario_bundle_id in prompt
    assert "artifactSummaries" in prompt
    assert "buildProvenance" in prompt
    assert "Original haunted observatory" in prompt
    assert "Confirmed scale keeps two players trapped overnight" in prompt
    assert "CLOCK_STRIKES_THIRTEEN" not in prompt


def test_napcat_build_model_can_request_bundle_build_provenance_before_drafting(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_bundle",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "artifact",
                                "artifactId": "ARTIFACT_ID_PLACEHOLDER",
                            },
                            "reason": "Need the previous accepted build decisions.",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "summary": "The previous build provenance anchors the sequel.",
                    "proposal": {"clock": "CLOCK_STRIKES_THIRTEEN"},
                    "questions": [],
                }
            ),
        ]
    )
    provenance = {
        "phase": "build-world",
        "jobId": "job_previous",
        "productType": "scenario-bundle",
        "brief": "Original haunted observatory",
        "sourceArtifacts": [],
        "researchMaterials": [],
        "confirmedMilestones": [
            {
                "id": "scale-and-budget",
                "summary": "Confirmed scale keeps two players trapped overnight.",
                "proposal": {
                    "clock": "CLOCK_STRIKES_THIRTEEN",
                    "pressure": "The sealed wing answers only after midnight.",
                },
            }
        ],
    }
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        build_provenance=provenance,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider.response_texts[0] = provider.response_texts[0].replace(
        "ARTIFACT_ID_PLACEHOLDER",
        scenario_bundle_id,
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                829,
                200,
                f"/create world Revise {scenario_bundle_id} into a colder sequel.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(830, 200, "Read the prior accepted decisions first."))
        drafted = websocket.receive_json()

    second_prompt = provider.requests[1].messages[2]["content"]

    assert "The previous build provenance anchors the sequel." in drafted["params"]["message"]
    assert "materialToolResults" in second_prompt
    assert "buildProvenance" in second_prompt
    assert "confirmedMilestones" in second_prompt
    assert "CLOCK_STRIKES_THIRTEEN" in second_prompt


def test_napcat_build_draft_indexes_existing_background_package_provenance(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Use the reusable background package as source canon.",
                "proposal": {"source": "tide city canon"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    provenance = {
        "phase": "build-world",
        "jobId": "job_background",
        "productType": "background-package",
        "brief": "Reusable tide city canon",
        "sourceArtifacts": [],
        "researchMaterials": [],
        "confirmedMilestones": [
            {
                "id": "canon-scope",
                "summary": "Confirmed canon covers the seventh tide gate.",
                "proposal": {"gate": "SEVENTH_TIDE_GATE"},
            }
        ],
    }
    bundle = write_library_bundle(
        tmp_path / "tide-city.background-package-bundle.zip",
        bundle_type="background-package",
        primary_role="background-package",
        primary_file="tide-city.bgpkg.json",
        primary_doc={"meta": {"id": "tide-city"}},
        build_provenance=provenance,
    )
    package_id = add_bundle_artifact_record(app, bundle, "background-package")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(831, 200, f"/create world Make a scenario from {package_id}.")
        )
        websocket.receive_json()
        websocket.send_json(group_message(832, 200, "Use the canon, but decide details later."))
        websocket.receive_json()

    prompt = provider.requests[-1].messages[1]["content"]

    assert package_id in prompt
    assert "background-package" in prompt
    assert "buildProvenance" in prompt
    assert "Reusable tide city canon" in prompt
    assert "Confirmed canon covers the seventh tide gate" in prompt
    assert "SEVENTH_TIDE_GATE" not in prompt


def test_napcat_build_model_can_request_rule_package_provenance_before_drafting(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule_pkg",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "artifact",
                                "artifactId": "ARTIFACT_ID_PLACEHOLDER",
                            },
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "summary": "The previous rule-package decisions anchor the new draft.",
                    "proposal": {"resolution": "RISK_DIE_2D6"},
                    "questions": [],
                }
            ),
        ]
    )
    provenance = {
        "phase": "build-world",
        "jobId": "job_rule",
        "productType": "rule-package",
        "brief": "Reusable risk die rules",
        "sourceArtifacts": [],
        "researchMaterials": [],
        "confirmedMilestones": [
            {
                "id": "mechanics-model",
                "summary": "Confirmed 2d6 plus a risk die as the core resolution.",
                "proposal": {"resolution": "RISK_DIE_2D6"},
            }
        ],
    }
    bundle = write_library_bundle(
        tmp_path / "risk-die.rule-package-bundle.zip",
        bundle_type="rule-package",
        primary_role="rule-engine",
        primary_file="risk-die.ruleengine.json",
        primary_doc={"meta": {"id": "risk-die"}, "entry": "engine.py", "rulesDoc": "rules.md"},
        build_provenance=provenance,
    )
    package_id = add_bundle_artifact_record(app, bundle, "rule-package")
    provider.response_texts[0] = provider.response_texts[0].replace(
        "ARTIFACT_ID_PLACEHOLDER",
        package_id,
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(833, 200, f"/create world Iterate this rule package {package_id}.")
        )
        websocket.receive_json()
        websocket.send_json(group_message(834, 200, "Read the accepted mechanics first."))
        drafted = websocket.receive_json()

    second_prompt = provider.requests[1].messages[2]["content"]

    assert "previous rule-package decisions anchor" in drafted["params"]["message"]
    assert "materialToolResults" in second_prompt
    assert "rule-package" in second_prompt
    assert "buildProvenance" in second_prompt
    assert "Confirmed 2d6 plus a risk die" in second_prompt
    assert "RISK_DIE_2D6" in second_prompt


def test_napcat_build_draft_includes_imported_text_material_in_model_context(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Turn the folklore notes into a playable investigation.",
                "proposal": {"anchor": "bell tower rain omen"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    notes_artifact_id = add_text_artifact_record(
        app,
        tmp_path / "rain-bell-notes.review.md",
        "review-md",
        (
            "# Rain Bell Notes\n\n"
            "The village only hears the bell when no one is pulling the rope.\n"
            "Witnesses say the third ring means someone has lied to the river.\n"
        ),
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                829,
                200,
                f"/create world 把这份民俗材料 {notes_artifact_id} 做成调查本。",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(830, 200, "重点放在第三声钟响的后果。"))
        websocket.receive_json()

    prompt = provider.requests[0].messages[1]["content"]

    assert notes_artifact_id in prompt
    assert "artifactSummaries" in prompt
    assert "review-md" in prompt
    assert "Rain Bell Notes" in prompt
    assert "third ring means someone has lied to the river" in prompt


def test_napcat_build_natural_language_can_add_text_material_after_start(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Fold the newly supplied map notes into the current scale choice.",
                "proposal": {"map": "three flooded streets and one dry shrine"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    map_artifact_id = add_text_artifact_record(
        app,
        tmp_path / "flood-map.txt",
        "other",
        "Map note: three flooded streets converge on one dry shrine under the rail bridge.",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(831, 200, "/create world 做一个雨夜城市传说调查本。"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        websocket.send_json(
            group_message(832, 201, f"参考这份地图材料 {map_artifact_id}，把空间压缩到一晚。")
        )
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prompt = provider.requests[-1].messages[1]["content"]

    assert job["inputArtifactIds"] == [map_artifact_id]
    assert job["input"]["authoringSources"] == [
        {"artifactId": map_artifact_id, "kind": "other"}
    ]
    assert map_artifact_id in prompt
    assert "flood-map.txt" in prompt
    assert "three flooded streets converge on one dry shrine" in prompt


def test_napcat_build_text_material_summary_is_clipped(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "Use the clipped source material safely.",
                "proposal": {"scope": "one-shot"},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    long_tail = "TAIL_SHOULD_NOT_REACH_MODEL"
    long_artifact_id = add_text_artifact_record(
        app,
        tmp_path / "long-source.md",
        "other",
        "A" * 5000 + long_tail,
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(833, 200, f"/create world 读取这份长材料 {long_artifact_id} 作为素材。")
        )
        websocket.receive_json()
        websocket.send_json(group_message(834, 200, "先估算这份材料适合的体量。"))
        websocket.receive_json()

    prompt = provider.requests[0].messages[1]["content"]

    assert long_artifact_id in prompt
    assert long_tail not in prompt
    assert "truncated" in prompt


def test_napcat_build_start_registers_url_material_without_prefetching(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "The linked source is available as authoring material.",
                "proposal": {"sourceMotif": "pending model-directed reading"},
                "questions": [],
            }
        )
    )
    fetcher = FakeUrlMaterialFetcher(
        {
            "https://example.test/tide-gauge": {
                "url": "https://example.test/tide-gauge",
                "status": "readable",
                "title": "Abandoned Tide Gauge",
                "text": "A coastal station logged impossible low tides before every disappearance.",
                "truncated": False,
            }
        }
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    app.state.floor_runtime.group_job_manager.url_material_fetcher = fetcher
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                835,
                200,
                "/create world 用 https://example.test/tide-gauge 这篇资料做一个海岸调查本。",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(836, 200, "把资料里的潮位异常作为核心线索。"))
        websocket.receive_json()

    prompt = provider.requests[0].messages[1]["content"]

    assert fetcher.calls == []
    assert "researchMaterials" in prompt
    assert "https://example.test/tide-gauge" in prompt
    assert "unread" in prompt
    assert "impossible low tides before every disappearance" not in prompt


def test_napcat_build_start_indexes_attachment_segment_url_without_prefetching(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "The attached handout is available as unread material.",
                "proposal": {"sourceMotif": "pending attachment reading"},
                "questions": [],
            }
        )
    )
    fetcher = FakeUrlMaterialFetcher(
        {
            "https://example.test/handout.png": {
                "url": "https://example.test/handout.png",
                "status": "readable",
                "title": "Handout",
                "text": "The attached handout contains a hidden star map.",
                "truncated": False,
            }
        }
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    app.state.floor_runtime.group_job_manager.url_material_fetcher = fetcher
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 837,
                "message": [
                    {"type": "text", "data": {"text": "/create world Use this handout "}},
                    {
                        "type": "image",
                        "data": {
                            "file": "handout.png",
                            "url": "https://example.test/handout.png",
                        },
                    },
                    {"type": "text", "data": {"text": " as visual inspiration."}},
                ],
            }
        )
        websocket.receive_json()
        websocket.send_json(group_message(838, 200, "Keep the image source model-readable."))
        websocket.receive_json()

    prompt = provider.requests[0].messages[1]["content"]

    assert fetcher.calls == []
    assert "researchMaterials" in prompt
    assert "https://example.test/handout.png" in prompt
    assert "unread" in prompt
    assert "hidden star map" not in prompt


def test_napcat_build_model_can_request_url_material_before_drafting(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_1",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "url",
                                "url": "https://example.test/full-tide-notes",
                            },
                            "reason": "Need the full tide notes before drafting.",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "summary": "The full notes define the investigation scale.",
                    "proposal": {"anchor": "full tide notes"},
                    "questions": [],
                }
            ),
        ]
    )

    fetcher = FakeUrlMaterialFetcher(
        {
            "https://example.test/full-tide-notes": {
                "url": "https://example.test/full-tide-notes",
                "status": "readable",
                "title": "Full Tide Notes",
                "text": "The seventh tide exposes a stairwell under the station floor.",
                "truncated": False,
            }
        }
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    app.state.floor_runtime.group_job_manager.url_material_fetcher = fetcher
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                839,
                200,
                "/create world 先研究 https://example.test/full-tide-notes 再确定规模。",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(840, 200, "开始看这份材料的可玩承载力。"))
        drafted = websocket.receive_json()

    second_prompt = provider.requests[1].messages[2]["content"]

    assert fetcher.calls == [
        "https://example.test/full-tide-notes",
    ]
    assert "The full notes define the investigation scale." in drafted["params"]["message"]
    assert "materialToolResults" in second_prompt
    assert "seventh tide exposes a stairwell" in second_prompt


def test_napcat_build_model_can_chain_search_then_read_material(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "coastal false lights folklore",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_read",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "url",
                                "url": "https://example.test/false-lights",
                            },
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "summary": "Search and reading both support a false-lights premise.",
                    "proposal": {"anchor": "false lights on the reef"},
                    "questions": [],
                }
            ),
        ]
    )
    search_calls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request["id"],
            "tool": "search_web",
            "status": "ok",
            "results": [
                {
                    "title": "False Lights",
                    "url": "https://example.test/false-lights",
                    "snippet": "Wreckers use false lights near reefs.",
                }
            ],
        }

    fetcher = FakeUrlMaterialFetcher(
        {
            "https://example.test/false-lights": {
                "url": "https://example.test/false-lights",
                "status": "readable",
                "title": "False Lights",
                "text": "The full source links false lights to wreckers and disappearances.",
                "truncated": False,
            }
        }
    )
    manager = app.state.floor_runtime.group_job_manager
    manager.build_runner.provider = provider
    manager.build_runner.web_searcher = search_web
    manager.url_material_fetcher = fetcher
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(841, 200, "/create world Research false lights."))
        websocket.receive_json()
        websocket.send_json(group_message(842, 200, "Use the strongest playable source."))
        drafted = websocket.receive_json()

    third_prompt = provider.requests[2].messages[2]["content"]

    assert search_calls == [
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "coastal false lights folklore",
        }
    ]
    assert fetcher.calls == ["https://example.test/false-lights"]
    assert "Search and reading both support" in drafted["params"]["message"]
    assert "Wreckers use false lights near reefs" in third_prompt
    assert "links false lights to wreckers" in third_prompt


def test_napcat_build_model_can_request_text_artifact_material_before_drafting(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_text",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "artifact",
                                "artifactId": "ARTIFACT_ID_PLACEHOLDER",
                            },
                            "reason": "Need the complete local notes before drafting.",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "summary": "The complete local notes define the premise.",
                    "proposal": {"anchor": "masked archive"},
                    "questions": [],
                }
            ),
        ]
    )
    notes_id = add_text_artifact_record(
        app,
        tmp_path / "masked-archive.txt",
        "other",
        "A" * 5000
        + " COMPLETE_TAIL: the masked archive opens only when every visitor tells a different true name.",
    )
    provider.response_texts[0] = provider.response_texts[0].replace(
        "ARTIFACT_ID_PLACEHOLDER",
        notes_id,
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(841, 200, f"/create world 参考这份材料 {notes_id}。"))
        websocket.receive_json()
        websocket.send_json(group_message(842, 200, "先完整读取材料再定规模。"))
        drafted = websocket.receive_json()

    second_prompt = provider.requests[1].messages[2]["content"]

    assert "The complete local notes define the premise." in drafted["params"]["message"]
    assert "materialToolResults" in second_prompt
    assert "COMPLETE_TAIL" in second_prompt


def test_group_job_manager_exposes_phase_neutral_material_reader(tmp_path):
    app = make_app(tmp_path)
    manager = app.state.floor_runtime.group_job_manager

    request = {"id": "req_1", "materialRef": {"kind": "url", "url": "https://example.test"}}
    assert manager.read_build_material(request) == manager.read_material(request)
    assert (
        app.state.floor_runtime.material_reader.__func__
        is manager.read_material.__func__
    )


def test_agentic_runners_have_configured_web_searcher(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=make_fake_skill_source(tmp_path / "skill-source"),
            web_search_provider="bridge",
            web_search_endpoint_url="",
        )
    )
    build_searcher = app.state.floor_runtime.group_job_manager.build_runner.web_searcher
    prepare_searcher = (
        app.state.floor_runtime.group_job_manager.prepare_character_runner.web_searcher
    )
    run_searcher = app.state.floor_runtime.web_searcher

    assert build_searcher is not None
    assert prepare_searcher is not None
    assert run_searcher is not None
    assert build_searcher({"id": "req_build", "query": "coastal folklore"})[
        "status"
    ] == "disabled"
    assert prepare_searcher({"id": "req_prepare", "query": "clockmaker archetype"})[
        "status"
    ] == "disabled"
    assert run_searcher({"id": "req_run", "query": "eclipse omen"})[
        "status"
    ] == "disabled"


def test_napcat_build_active_job_registers_new_url_material_without_prefetching(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "summary": "The late URL becomes additional authoring material.",
                "proposal": {"lateSource": "festival procession route"},
                "questions": [],
            }
        )
    )
    fetcher = FakeUrlMaterialFetcher(
        {
            "https://example.test/festival-route": {
                "url": "https://example.test/festival-route",
                "status": "readable",
                "title": "Night Festival Route",
                "text": "The route skips one alley because masks there answer questions aloud.",
                "truncated": False,
            }
        }
    )
    app.state.floor_runtime.group_job_manager.build_runner.provider = provider
    app.state.floor_runtime.group_job_manager.url_material_fetcher = fetcher
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(837, 200, "/create world 做一个夜祭面具调查本。"))
        websocket.receive_json()
        job_id = active_build_job_id(app)
        websocket.send_json(
            group_message(
                838,
                201,
                "我找到一篇路线资料：https://example.test/festival-route，可以用来扩展地点。",
            )
        )
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prompt = provider.requests[-1].messages[1]["content"]

    assert fetcher.calls == []
    assert job["input"]["researchMaterials"][0]["url"] == "https://example.test/festival-route"
    assert "researchMaterials" in prompt
    assert "https://example.test/festival-route" in prompt
    assert "unread" in prompt
    assert "masks there answer questions aloud" not in prompt


def test_napcat_build_job_confirm_exports_scenario_bundle_for_prepare(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(804, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)
        websocket.send_json(group_message(805, 200, "Keep it investigative and low combat."))
        websocket.receive_json()
        websocket.send_json(group_message(806, 201, "The ghost should be sympathetic."))
        websocket.receive_json()
        accept_all_build_milestones(websocket, 700)
        websocket.send_json(group_message(807, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

        scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])

        websocket.send_json(group_message(808, 200, f"/prepare world {scenario_bundle_id}"))
        prepare_started = receive_group_action(websocket)

    job = client.get(f"/jobs/{job_id}").json()
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()

    assert confirmed["action"] == "send_group_msg"
    assert_player_facing_build_completion_message(confirmed["params"]["message"])
    assert job["status"] == "completed"
    assert job["checkpoint"]["step"] == "completed"
    assert len(job["checkpoint"]["confirmedMilestones"]) == 5
    assert job["outputArtifactIds"] == [scenario_bundle_id]
    assert artifact["kind"] == "scenario-bundle"
    assert artifact["bundleStatus"] == "valid"

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))
        provenance = json.loads(archive.read("build-provenance.json").decode("utf-8"))

    assert manifest["bundleType"] == "scenario"
    assert manifest["producedBy"] == "build"
    assert manifest["handoffTo"] == "prepare"
    assert provenance["phase"] == "build-world"
    assert provenance["jobId"] == job_id
    assert provenance["productType"] == "scenario-bundle"
    assert provenance["brief"] == "Haunted observatory"
    assert [item["id"] for item in provenance["confirmedMilestones"]] == [
        "scale-and-budget",
        "diversity-skeleton",
        "default-timeline",
        "beats-and-details",
        "player-facing-packaging",
    ]
    assert scenario["meta"]["scenarioId"] == "haunted-observatory"
    assert scenario["meta"]["schemaVersion"] == "0.1"
    assert scenario["meta"]["source"] == "request"
    assert scenario["meta"]["intendedExperience"] == "mystery"
    assert scenario["meta"]["experienceProfile"]["anchor"] == "Haunted observatory"
    assert scenario["meta"]["experienceProfile"]["axes"][0]["axis"] == "mystery"
    assert scenario["meta"]["scope"] == {
        "targetScale": "one-shot",
        "primaryCurrency": "beats",
        "contentBudget": {"beats": 3},
    }
    assert scenario["hardConstraints"] == [
        {
            "constraint": "Respect the established premise and player-facing menu.",
            "tier": "locked",
        }
    ]
    assert scenario["arc"]["throughline"] == "Haunted observatory"
    assert scenario["defaultTimeline"] == [
        {
            "seq": 1,
            "description": (
                "If the players do not intervene, the premise reaches its natural "
                "pressure point."
            ),
        }
    ]
    assert scenario["endingConditions"] == [
        {"trigger": "The table resolves the central question of the scenario."}
    ]
    assert len(scenario["meta"]["buildMilestones"]) == 5
    assert scenario["playerSetup"]["briefSpoilerFree"] == "Haunted observatory"
    assert scenario["playerSetup"]["partySize"] == {
        "min": 1,
        "max": 4,
        "supportsSolo": True,
        "supportsMulti": True,
    }
    assert scenario["playerSetup"]["castingOptions"]
    assert scenario["playerSetup"]["castingOptions"][0]["kind"] == "self-build"
    assert scenario["playerSetup"]["castingOptions"][0]["hardRequirements"] == [
        {
            "id": "premise-tie",
            "text": "Must have a personal reason to enter the premise.",
            "mustMention": "personal reason",
        }
    ]
    assert scenario["playerSetup"]["castingOptions"][0]["characterCreation"] == {
        "hardRequirements": ["Must have a personal reason to enter the premise."]
    }
    assert [option["id"] for option in scenario["playerSetup"]["castingOptions"]] == [
        "investigator",
        "witness",
    ]
    assert scenario["difficultyPresets"]
    assert scenario["statSchema"] == {
        "mode": "freeform",
        "dimensions": [
            {
                "id": "resolve",
                "name": "Resolve",
                "meaning": "Acting under pressure when the world answers back.",
            }
        ],
    }
    assert scenario_bundle_id in confirmed["params"]["message"]
    assert f"/prepare world {scenario_bundle_id}" in confirmed["params"]["message"]
    assert_player_facing_prepare_message(prepare_started["params"]["message"])

    engine_calls = [
        json.loads(line)
        for line in (tmp_path / "skill-source" / "engine-calls.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    assert engine_calls[-2]["tool"] == "validate"
    assert Path(engine_calls[-2]["args"][0]).name == "haunted-observatory.scn.json"
    assert engine_calls[-1]["tool"] == "bundle"
    assert engine_calls[-1]["args"][0] == "verify"
    assert Path(engine_calls[-1]["args"][1]) == Path(artifact["path"])


def test_napcat_build_job_confirms_bundle_from_clear_natural_language(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8071, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 8072)

        websocket.send_json(group_message(8077, 201, "Looks good, export the bundle."))
        rejected = websocket.receive_json()

        websocket.send_json(group_message(8078, 200, "Looks good, export the bundle."))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    scenario_bundle_id = job["outputArtifactIds"][0]
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    bundle_event = next(
        event for event in events if event["kind"] == "build-scenario-bundle-created"
    )

    assert rejected["params"]["message"]
    assert_player_facing_build_completion_message(confirmed["params"]["message"])
    assert scenario_bundle_id in confirmed["params"]["message"]
    assert job["status"] == "completed"
    assert job["checkpoint"]["step"] == "completed"
    assert scenario_bundle_id.startswith("art_")
    assert bundle_event["payload"]["sourceText"] == "Looks good, export the bundle."


def test_napcat_build_revise_preserves_source_scenario_origin(tmp_path):
    app = make_app(tmp_path)
    source_bundle = write_scenario_bundle(
        tmp_path / "imported-observatory.scenario-bundle.zip",
        source="import",
    )
    source_bundle_id = add_bundle_artifact_record(app, source_bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                8081,
                200,
                f"/create world Revise {source_bundle_id} into a colder sequel.",
            )
        )
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 8082)
        websocket.send_json(group_message(8087, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()
    job = client.get(f"/jobs/{job_id}").json()

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert job["status"] == "completed"
    assert scenario["meta"]["source"] == "import"


def test_napcat_build_revise_preserves_continue_origin_context(tmp_path):
    app = make_app(tmp_path)
    continuation = {
        "campaignId": "camp_stars",
        "carriedParty": ["keeper"],
        "openClocks": ["star-lens-wakes"],
    }
    source_bundle = write_scenario_bundle(
        tmp_path / "continued-observatory.scenario-bundle.zip",
        source="continue",
        continuation=continuation,
    )
    source_bundle_id = add_bundle_artifact_record(app, source_bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                8088,
                200,
                f"/create world Continue from {source_bundle_id} with a harsher winter.",
            )
        )
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 8089)
        websocket.send_json(group_message(8094, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()
    job = client.get(f"/jobs/{job_id}").json()

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert job["status"] == "completed"
    assert scenario["meta"]["source"] == "continue"
    assert scenario["continuation"] == continuation


def test_napcat_build_scenario_vendors_referenced_library_artifacts(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)
    background_bundle = write_library_bundle(
        tmp_path / "tide-city.background-package-bundle.zip",
        bundle_type="background-package",
        primary_role="background-package",
        primary_file="tide-city.bgpkg.json",
        primary_doc={
            "meta": {"id": "tide-city", "version": "0.1.0", "title": "Tide City"},
            "canon": {"summaries": [{"id": "core", "text": "The seventh gate floods."}]},
            "hardConstraints": ["The seventh gate floods at dawn."],
        },
        build_provenance={"phase": "build-world", "productType": "background-package"},
    )
    rule_bundle = write_library_bundle(
        tmp_path / "risk-die.rule-package-bundle.zip",
        bundle_type="rule-package",
        primary_role="rule-engine",
        primary_file="risk-die.ruleengine.json",
        primary_doc={
            "meta": {"id": "risk-die", "version": "0.2.0", "title": "Risk Die"},
            "entry": "engine.py",
            "rulesDoc": "rules.md",
        },
        build_provenance={"phase": "build-world", "productType": "rule-package"},
        extra_members={
            "engine.py": (
                "def resolve(request, state):\n"
                "    return {'ok': True, 'risk': request.get('risk')}\n"
                "\n"
                "def run_examples():\n"
                "    return [{'desc': 'smoke', 'passed': True, 'expected': True, 'got': True}]\n"
            ),
            "rules.md": "# Risk Die\n\nRoll with a visible risk die.",
        },
    )
    background_id = add_bundle_artifact_record(app, background_bundle, "background-package")
    rule_id = add_bundle_artifact_record(app, rule_bundle, "rule-package")

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                820,
                200,
                f"/create world Make a scenario using {background_id} and {rule_id}.",
            )
        )
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 821)
        websocket.send_json(group_message(826, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()
    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))
        member_names = set(archive.namelist())
        vendored_background = archive.read("deps/tide-city@0.1.0.bgpkg.json").decode("utf-8")
        vendored_rule_manifest = archive.read(
            "deps/risk-die@0.2.0.ruleengine/risk-die.ruleengine.json"
        ).decode("utf-8")
        vendored_rules = archive.read("deps/risk-die@0.2.0.ruleengine/rules.md").decode(
            "utf-8"
        )

    assert job_id
    assert scenario["meta"]["backgroundPackages"] == [
        {"package": "tide-city", "version": "0.1.0"}
    ]
    assert scenario["meta"]["rulePackages"] == [{"package": "risk-die", "version": "0.2.0"}]
    assert {
        "deps/tide-city@0.1.0.bgpkg.json",
        "deps/risk-die@0.2.0.ruleengine/risk-die.ruleengine.json",
        "deps/risk-die@0.2.0.ruleengine/engine.py",
        "deps/risk-die@0.2.0.ruleengine/rules.md",
    } <= member_names
    assert {
        (item["role"], item["package"], item["version"], item["file"])
        for item in manifest["vendoredDependencies"]
    } == {
        (
            "background-package",
            "tide-city",
            "0.1.0",
            "deps/tide-city@0.1.0.bgpkg.json",
        ),
        (
            "rule-engine",
            "risk-die",
            "0.2.0",
            "deps/risk-die@0.2.0.ruleengine/risk-die.ruleengine.json",
        ),
    }
    rule_dependency = next(
        item for item in manifest["vendoredDependencies"] if item["role"] == "rule-engine"
    )
    assert "deps/risk-die@0.2.0.ruleengine/engine.py" in rule_dependency["members"]
    assert "The seventh gate floods" in vendored_background
    assert '"id": "risk-die"' in vendored_rule_manifest
    assert "visible risk die" in vendored_rules


def test_napcat_build_scenario_keeps_colliding_vendored_rule_paths_distinct(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)
    first_bundle = write_library_bundle(
        tmp_path / "risk-slash.rule-package-bundle.zip",
        bundle_type="rule-package",
        primary_role="rule-engine",
        primary_file="package.ruleengine.json",
        primary_doc={
            "meta": {"id": "risk/die", "version": "0.1.0", "title": "Slash Risk Die"},
            "entry": "engine.py",
            "rulesDoc": "rules.md",
        },
        build_provenance={"phase": "build-world", "productType": "rule-package"},
        extra_members={
            "engine.py": "def resolve(request, state):\n    return {'ok': True, 'src': 'slash'}\n",
            "rules.md": "# Slash Risk Die\n\nUse the slash package rule.",
        },
    )
    second_bundle = write_library_bundle(
        tmp_path / "risk-space.rule-package-bundle.zip",
        bundle_type="rule-package",
        primary_role="rule-engine",
        primary_file="package.ruleengine.json",
        primary_doc={
            "meta": {"id": "risk die", "version": "0.1.0", "title": "Space Risk Die"},
            "entry": "engine.py",
            "rulesDoc": "rules.md",
        },
        build_provenance={"phase": "build-world", "productType": "rule-package"},
        extra_members={
            "engine.py": "def resolve(request, state):\n    return {'ok': True, 'src': 'space'}\n",
            "rules.md": "# Space Risk Die\n\nUse the space package rule.",
        },
    )
    first_id = add_bundle_artifact_record(app, first_bundle, "rule-package")
    second_id = add_bundle_artifact_record(app, second_bundle, "rule-package")

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                827,
                200,
                f"/create world Make a scenario using {first_id} and {second_id}.",
            )
        )
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 828)
        websocket.send_json(group_message(833, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()
    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        rule_entries = [
            item
            for item in manifest["vendoredDependencies"]
            if item["role"] == "rule-engine"
        ]
        archive_text = {
            name: archive.read(name).decode("utf-8")
            for name in archive.namelist()
            if name.endswith("rules.md")
        }

    assert job_id
    assert [entry["package"] for entry in rule_entries] == ["risk/die", "risk die"]
    assert len({entry["file"] for entry in rule_entries}) == 2
    assert len(archive_text) == 2
    assert any("slash package rule" in text for text in archive_text.values())
    assert any("space package rule" in text for text in archive_text.values())


def test_scenario_library_dependency_dest_paths_sanitize_package_id_and_version(tmp_path):
    app = make_app(tmp_path)
    manager = app.state.floor_runtime.group_job_manager
    bundle = write_library_bundle(
        tmp_path / "unsafe.background-package-bundle.zip",
        bundle_type="background-package",
        primary_role="background-package",
        primary_file="unsafe.bgpkg.json",
        primary_doc={
            "meta": {
                "id": "guild/../../unsafe",
                "version": "0.1/../2",
                "title": "Unsafe Path Package",
            },
            "canon": {"summaries": [{"id": "core", "text": "Canon body."}]},
            "hardConstraints": ["Keep path safe."],
        },
        build_provenance={"phase": "build-world", "productType": "background-package"},
    )
    artifact = ArtifactRecord(
        kind="background-package",
        project_id=None,
        path=str(bundle),
        sha256="8" * 64,
        size_bytes=bundle.stat().st_size,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest=None,
        source={"type": "test"},
    )

    dependency = manager._scenario_dependency_from_library_artifact(artifact)

    assert dependency is not None
    assert dependency["ref"] == {"package": "guild/../../unsafe", "version": "0.1/../2"}
    assert dependency["manifestEntry"]["file"] == "deps/guild-unsafe@0.1-2.bgpkg.json"
    assert list(dependency["members"]) == ["deps/guild-unsafe@0.1-2.bgpkg.json"]


def test_napcat_build_confirm_uses_confirmed_scenario_structure_proposals(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(809, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        set_confirmed_build_milestones(
            app,
            job_id,
            [
                {
                    "id": "scale-and-budget",
                    "title": "Scale and budget",
                    "status": "confirmed",
                    "summary": "Confirmed a compact mini-campaign with four major beats.",
                    "proposal": {
                        "scope": "mini-campaign",
                        "primaryCurrency": "beats",
                        "contentBudget": {"beats": 4},
                    },
                },
                {
                    "id": "diversity-skeleton",
                    "title": "Diversity skeleton",
                    "status": "confirmed",
                    "summary": "Confirmed keeper and heir viewpoints.",
                    "proposal": {},
                },
                {
                    "id": "default-timeline",
                    "title": "Default timeline",
                    "status": "confirmed",
                    "summary": "Confirmed the world moves if the players wait.",
                    "proposal": {
                        "defaultTimeline": [
                            {
                                "seq": 1,
                                "description": (
                                    "The star lens begins answering questions no one asked."
                                ),
                                "participants": ["star-lens", "sealed-wing"],
                                "effects": "The dome door warms and old records unlock.",
                                "drivenBy": "The lens wants a witness before dawn.",
                            },
                            {
                                "seq": 2,
                                "description": "The sealed wing calls the old families home.",
                                "participants": ["sealed-wing"],
                                "effects": "Absent heirs receive identical invitations.",
                            },
                        ]
                    },
                },
                {
                    "id": "beats-and-details",
                    "title": "Beats and details",
                    "status": "confirmed",
                    "summary": "Confirmed the core playable arc and hard locks.",
                    "proposal": {
                        "arc": {
                            "throughline": (
                                "The keepers decide whether truth is safer sealed."
                            ),
                            "stakesOrDraw": (
                                "Every answer makes the dome easier to open."
                            ),
                            "climax": "The locked star lens turns toward the town.",
                            "beats": [
                                {
                                    "id": "arrival-clock",
                                    "agenda": (
                                        "Find why the dome clock struck thirteen."
                                    ),
                                    "beatKind": "agenda",
                                    "summary": "The clock strikes with no mechanism.",
                                    "scaleHint": "scene",
                                },
                                {
                                    "id": "ledger-choice",
                                    "agenda": (
                                        "Choose what to do with the family ledger."
                                    ),
                                    "beatKind": "agenda",
                                    "summary": "The ledger names every false witness.",
                                    "scaleHint": "scene",
                                },
                            ],
                        },
                        "hardConstraints": [
                            {
                                "constraint": (
                                    "The sealed wing cannot open before the clock "
                                    "strikes thirteen."
                                ),
                                "tier": "locked",
                            }
                        ],
                        "endingConditions": [
                            {
                                "trigger": (
                                    "The table decides whether to reveal the observatory ledger."
                                ),
                                "towardClose": (
                                    "The dome either opens or remains sealed by choice."
                                ),
                                "openness": "Other truthful resolutions remain possible.",
                            }
                        ],
                    },
                },
                {
                    "id": "player-facing-packaging",
                    "title": "Player-facing packaging",
                    "status": "confirmed",
                    "summary": "Confirmed the player-facing menu.",
                    "proposal": {},
                },
            ],
        )

        websocket.send_json(group_message(810, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert scenario["meta"]["scope"] == {
        "targetScale": "mini-campaign",
        "primaryCurrency": "beats",
        "contentBudget": {"beats": 4},
    }
    assert scenario["hardConstraints"] == [
        {
            "constraint": "The sealed wing cannot open before the clock strikes thirteen.",
            "tier": "locked",
        }
    ]
    assert scenario["arc"] == {
        "throughline": "The keepers decide whether truth is safer sealed.",
        "stakesOrDraw": "Every answer makes the dome easier to open.",
        "climax": "The locked star lens turns toward the town.",
        "beats": [
            {
                "id": "arrival-clock",
                "agenda": "Find why the dome clock struck thirteen.",
                "beatKind": "agenda",
                "summary": "The clock strikes with no mechanism.",
                "scaleHint": "scene",
            },
            {
                "id": "ledger-choice",
                "agenda": "Choose what to do with the family ledger.",
                "beatKind": "agenda",
                "summary": "The ledger names every false witness.",
                "scaleHint": "scene",
            },
        ],
    }
    assert scenario["defaultTimeline"] == [
        {
            "seq": 1,
            "description": "The star lens begins answering questions no one asked.",
            "participants": ["star-lens", "sealed-wing"],
            "effects": "The dome door warms and old records unlock.",
            "drivenBy": "The lens wants a witness before dawn.",
        },
        {
            "seq": 2,
            "description": "The sealed wing calls the old families home.",
            "participants": ["sealed-wing"],
            "effects": "Absent heirs receive identical invitations.",
        },
    ]
    assert scenario["endingConditions"] == [
        {
            "trigger": "The table decides whether to reveal the observatory ledger.",
            "towardClose": "The dome either opens or remains sealed by choice.",
            "openness": "Other truthful resolutions remain possible.",
        }
    ]


def test_napcat_build_confirm_preserves_scenario_local_canon_core_facts(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8101, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        set_confirmed_build_milestones(
            app,
            job_id,
            [
                {
                    "id": "scale-and-budget",
                    "title": "Scale and budget",
                    "status": "confirmed",
                    "summary": "Confirmed a one-shot scale.",
                    "proposal": {"scope": "one-shot"},
                },
                {
                    "id": "diversity-skeleton",
                    "title": "Diversity skeleton",
                    "status": "confirmed",
                    "summary": "Confirmed viewpoint diversity.",
                    "proposal": {},
                },
                {
                    "id": "default-timeline",
                    "title": "Default timeline",
                    "status": "confirmed",
                    "summary": "Confirmed the default pressure.",
                    "proposal": {},
                },
                {
                    "id": "beats-and-details",
                    "title": "Beats and details",
                    "status": "confirmed",
                    "summary": "Confirmed local canon facts.",
                    "proposal": {
                        "localCanon": {
                            "entities": [
                                {
                                    "id": "star-lens",
                                    "type": "item",
                                    "name": "Star Lens",
                                    "summary": "A lens that answers only unasked questions.",
                                    "coreFacts": [
                                        {
                                            "key": "activation",
                                            "value": "answers only unasked questions",
                                            "salience": "always",
                                            "provenance": "generated",
                                        },
                                        {
                                            "key": "owner",
                                            "value": "observatory keepers",
                                            "status": "confirmed",
                                            "provenance": "established",
                                            "evidence": "The author confirmed the keepers own it.",
                                        },
                                    ],
                                }
                            ]
                        }
                    },
                },
                {
                    "id": "player-facing-packaging",
                    "title": "Player-facing packaging",
                    "status": "confirmed",
                    "summary": "Confirmed player setup.",
                    "proposal": {},
                },
            ],
        )

        websocket.send_json(group_message(8102, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert scenario["localCanon"]["entities"] == [
        {
            "id": "star-lens",
            "type": "item",
            "name": "Star Lens",
            "provenance": "generated",
            "summary": "A lens that answers only unasked questions.",
            "coreFacts": [
                {
                    "key": "activation",
                    "value": "answers only unasked questions",
                    "salience": "always",
                    "provenance": "generated",
                    "status": "pending-review",
                },
                {
                    "key": "owner",
                    "value": "observatory keepers",
                    "provenance": "established",
                    "status": "confirmed",
                    "evidence": "The author confirmed the keepers own it.",
                },
            ],
        }
    ]


def test_napcat_build_confirm_preserves_scenario_local_canon_events_narratives_and_clocks(
    tmp_path,
):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8103, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        set_confirmed_build_milestones(
            app,
            job_id,
            [
                {
                    "id": "scale-and-budget",
                    "title": "Scale and budget",
                    "status": "confirmed",
                    "summary": "Confirmed a one-shot scale.",
                    "proposal": {"scope": "one-shot"},
                },
                {
                    "id": "diversity-skeleton",
                    "title": "Diversity skeleton",
                    "status": "confirmed",
                    "summary": "Confirmed viewpoint diversity.",
                    "proposal": {},
                },
                {
                    "id": "default-timeline",
                    "title": "Default timeline",
                    "status": "confirmed",
                    "summary": "Confirmed the default pressure.",
                    "proposal": {},
                },
                {
                    "id": "beats-and-details",
                    "title": "Beats and details",
                    "status": "confirmed",
                    "summary": "Confirmed local canon structures.",
                    "proposal": {
                        "localCanon": {
                            "events": [
                                {
                                    "id": "first-bell",
                                    "seq": 1,
                                    "when": "past",
                                    "description": (
                                        "The first bell rang under a starless dome."
                                    ),
                                    "participants": ["keeper-line"],
                                    "provenance": "generated",
                                }
                            ],
                            "narratives": [
                                {
                                    "id": "sealed-wing-legend",
                                    "kind": "arc",
                                    "title": "Sealed Wing Legend",
                                    "summary": "Every keeper retells why the west wing stayed shut.",
                                    "beats": ["first-bell"],
                                    "provenance": "generated",
                                }
                            ],
                            "clocks": [
                                {
                                    "id": "dome-pressure",
                                    "name": "Dome Pressure",
                                    "type": "countdown",
                                    "segments": 6,
                                    "filled": 2,
                                    "advanceCondition": "The dome strains toward the second bell.",
                                }
                            ],
                        }
                    },
                },
                {
                    "id": "player-facing-packaging",
                    "title": "Player-facing packaging",
                    "status": "confirmed",
                    "summary": "Confirmed player setup.",
                    "proposal": {},
                },
            ],
        )

        websocket.send_json(group_message(8104, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert scenario["localCanon"]["events"] == [
        {
            "id": "first-bell",
            "seq": 1,
            "when": "past",
            "description": "The first bell rang under a starless dome.",
            "participants": ["keeper-line"],
            "provenance": "generated",
        }
    ]
    assert scenario["localCanon"]["narratives"] == [
        {
            "id": "sealed-wing-legend",
            "kind": "arc",
            "title": "Sealed Wing Legend",
            "summary": "Every keeper retells why the west wing stayed shut.",
            "beats": ["first-bell"],
            "provenance": "generated",
        }
    ]
    assert scenario["localCanon"]["clocks"] == [
        {
            "id": "dome-pressure",
            "name": "Dome Pressure",
            "type": "countdown",
            "segments": 6,
            "filled": 2,
            "advanceCondition": "The dome strains toward the second bell.",
        }
    ]


def test_napcat_build_confirm_exports_background_package_bundle(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(818, 200, "/create world 做一个可复用的城市背景包。"))
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 720)
        websocket.send_json(group_message(819, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    package_id = extract_visible_artifact_id(confirmed["params"]["message"])
    job = client.get(f"/jobs/{job_id}").json()
    artifact = client.get(f"/artifacts/{package_id}").json()

    assert_player_facing_build_completion_message(confirmed["params"]["message"])
    assert job["status"] == "completed"
    assert job["outputArtifactIds"] == [package_id]
    assert artifact["kind"] == "background-package"
    assert artifact["bundleStatus"] == "valid"

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        package = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))
        provenance = json.loads(archive.read("build-provenance.json").decode("utf-8"))

    assert manifest["bundleType"] == "background-package"
    assert manifest["producedBy"] == "build"
    assert "handoffTo" not in manifest
    assert manifest["primary"]["role"] == "background-package"
    assert manifest["primary"]["file"].endswith(".bgpkg.json")
    assert provenance["phase"] == "build-world"
    assert provenance["jobId"] == job_id
    assert provenance["productType"] == "background-package"
    assert provenance["brief"] == "做一个可复用的城市背景包。"
    assert package["meta"]["id"] == "做一个可复用的城市背景包"
    assert package["meta"]["version"] == "0.1.0"
    assert package["hardConstraints"]
    assert package["canon"]["summaries"]


def test_napcat_build_background_package_body_uses_confirmed_proposals(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8191, 200, "/create world 做一个可复用的城市背景包。"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        set_confirmed_build_milestones(
            app,
            job_id,
            [
                {
                    "id": "canon-scope",
                    "title": "正典范围",
                    "status": "confirmed",
                    "summary": "确认正典只覆盖潮汐城邦。",
                    "proposal": {
                        "scope": "潮汐城邦与七座潮门",
                        "summary": "潮汐城邦靠七座潮门维持昼夜与航路。",
                    },
                },
                {
                    "id": "canon-entities",
                    "title": "正典实体",
                    "status": "confirmed",
                    "summary": "确认潮门和守门家族是核心实体。",
                    "proposal": {
                        "entities": [
                            {
                                "id": "gate-seven",
                                "kind": "place",
                                "name": "第七潮门",
                                "summary": "只在无月夜开启的城门。",
                            }
                        ],
                        "relations": [
                            {
                                "id": "gate-family-duty",
                                "from": "gate-seven",
                                "to": "tide-keepers",
                                "kind": "guarded-by",
                                "summary": "守门家族负责记录每次开启。",
                            }
                        ],
                    },
                },
                {
                    "id": "constraints-and-dependencies",
                    "title": "约束与依赖",
                    "status": "confirmed",
                    "summary": "确认硬约束。",
                    "proposal": {
                        "hardConstraints": ["第七潮门不能在满月夜开启。"],
                        "dependsOn": [{"package": "old-sea", "version": ">=1.0.0 <2.0.0"}],
                        "localOverrides": [
                            {
                                "overrides": "old-sea:moon-tides",
                                "newView": "本城邦以潮门仪式修正潮汐。",
                                "reason": "作者确认的局部视角。",
                            }
                        ],
                        "conflicts": [
                            {
                                "with": "storm-canon",
                                "about": "潮门是否能被风暴强行打开",
                                "resolution": "本包中不能。",
                                "by": "author",
                            }
                        ],
                    },
                },
                {
                    "id": "summaries-and-export",
                    "title": "摘要与导出",
                    "status": "confirmed",
                    "summary": "确认摘要。",
                    "proposal": {
                        "summaries": [
                            {
                                "id": "tidal-city-summary",
                                "altitude": 1,
                                "covers": ["gate-seven"],
                                "summary": "潮汐城邦的政治和航路都围绕潮门。",
                            }
                        ]
                    },
                },
                {
                    "id": "background-verification",
                    "title": "背景包校验",
                    "status": "confirmed",
                    "summary": "确认导出。",
                    "proposal": {},
                },
            ],
        )

        websocket.send_json(group_message(8192, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    package_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{package_id}").json()
    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        package = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert package["meta"]["scope"] == "潮汐城邦与七座潮门"
    assert package["canon"]["entities"][0]["id"] == "gate-seven"
    assert package["canon"]["relations"][0]["id"] == "gate-family-duty"
    assert package["canon"]["summaries"][0]["id"] == "tidal-city-summary"
    assert package["hardConstraints"] == ["第七潮门不能在满月夜开启。"]
    assert package["dependsOn"] == [{"package": "old-sea", "version": ">=1.0.0 <2.0.0"}]
    assert package["localOverrides"][0]["overrides"] == "old-sea:moon-tides"
    assert package["conflicts"][0]["with"] == "storm-canon"


def test_napcat_build_background_package_preserves_entity_core_facts(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(81921, 200, "/create world 做一个可复用的城市背景包。"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        set_confirmed_build_milestones(
            app,
            job_id,
            [
                {
                    "id": "canon-scope",
                    "title": "正典范围",
                    "status": "confirmed",
                    "summary": "确认正典只覆盖潮汐城邦。",
                    "proposal": {
                        "scope": "潮汐城邦与七座潮门",
                        "summary": "潮汐城邦靠七座潮门维持昼夜与航路。",
                    },
                },
                {
                    "id": "canon-entities",
                    "title": "正典实体",
                    "status": "confirmed",
                    "summary": "确认潮门和守门家族是核心实体。",
                    "proposal": {
                        "entities": [
                            {
                                "id": "gate-seven",
                                "kind": "place",
                                "name": "第七潮门",
                                "summary": "只在无月夜开启的城门。",
                                "provenance": "generated",
                                "coreFacts": [
                                    {
                                        "key": "opening-condition",
                                        "value": "只在无月夜开启",
                                        "type": "string",
                                        "salience": "always",
                                        "provenance": "generated",
                                    },
                                    {
                                        "key": "builder",
                                        "value": "第一任潮王",
                                        "status": "confirmed",
                                        "provenance": "generated",
                                        "evidence": "作者明确拍板第一任潮王建造第七潮门。",
                                    },
                                ],
                            }
                        ]
                    },
                },
                {
                    "id": "constraints-and-dependencies",
                    "title": "约束与依赖",
                    "status": "confirmed",
                    "summary": "确认硬约束。",
                    "proposal": {"hardConstraints": ["第七潮门不能在满月夜开启。"]},
                },
                {
                    "id": "summaries-and-export",
                    "title": "摘要与导出",
                    "status": "confirmed",
                    "summary": "确认摘要。",
                    "proposal": {},
                },
                {
                    "id": "background-verification",
                    "title": "背景包校验",
                    "status": "confirmed",
                    "summary": "确认导出。",
                    "proposal": {},
                },
            ],
        )

        websocket.send_json(group_message(81922, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    package_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{package_id}").json()
    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        package = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    entity = package["canon"]["entities"][0]
    assert entity["id"] == "gate-seven"
    assert entity["provenance"] == "generated"
    assert entity["coreFacts"] == [
        {
            "key": "opening-condition",
            "value": "只在无月夜开启",
            "type": "string",
            "salience": "always",
            "provenance": "generated",
            "status": "pending-review",
        },
        {
            "key": "builder",
            "value": "第一任潮王",
            "provenance": "generated",
            "status": "confirmed",
            "evidence": "作者明确拍板第一任潮王建造第七潮门。",
        },
    ]


def test_napcat_build_background_package_preserves_canon_events_and_narratives(
    tmp_path,
):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(81923, 200, "/create world reusable city background package"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        set_confirmed_build_milestones(
            app,
            job_id,
            [
                {
                    "id": "canon-scope",
                    "title": "Canon scope",
                    "status": "confirmed",
                    "summary": "Confirmed city scope.",
                    "proposal": {
                        "scope": "Tide city and its keeper history.",
                        "summary": "A city whose gates remember old tides.",
                    },
                },
                {
                    "id": "canon-entities",
                    "title": "Canon entities",
                    "status": "confirmed",
                    "summary": "Confirmed the historical spine.",
                    "proposal": {
                        "events": [
                            {
                                "id": "gate-drowning",
                                "seq": 1,
                                "when": "past",
                                "description": (
                                    "Gate Seven drowned the lower canal in the first "
                                    "king's reign."
                                ),
                                "participants": ["gate-seven", "first-king"],
                                "provenance": "canon",
                            }
                        ],
                        "narratives": [
                            {
                                "id": "keeper-oath",
                                "kind": "arc",
                                "title": "Keeper Oath",
                                "summary": (
                                    "The keeper families define themselves by preventing "
                                    "another drowning."
                                ),
                                "beats": ["gate-drowning"],
                                "provenance": "canon",
                            }
                        ],
                    },
                },
                {
                    "id": "constraints-and-dependencies",
                    "title": "Constraints",
                    "status": "confirmed",
                    "summary": "Confirmed constraints.",
                    "proposal": {"hardConstraints": ["Gate Seven remembers every opening."]},
                },
                {
                    "id": "summaries-and-export",
                    "title": "Summaries and export",
                    "status": "confirmed",
                    "summary": "Confirmed summaries.",
                    "proposal": {},
                },
                {
                    "id": "background-verification",
                    "title": "Background verification",
                    "status": "confirmed",
                    "summary": "Confirmed export.",
                    "proposal": {},
                },
            ],
        )

        websocket.send_json(group_message(81924, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    package_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{package_id}").json()
    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        package = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert package["canon"]["events"] == [
        {
            "id": "gate-drowning",
            "seq": 1,
            "when": "past",
            "description": "Gate Seven drowned the lower canal in the first king's reign.",
            "participants": ["gate-seven", "first-king"],
            "provenance": "canon",
        }
    ]
    assert package["canon"]["narratives"] == [
        {
            "id": "keeper-oath",
            "kind": "arc",
            "title": "Keeper Oath",
            "summary": "The keeper families define themselves by preventing another drowning.",
            "beats": ["gate-drowning"],
            "provenance": "canon",
        }
    ]


def test_napcat_build_confirm_exports_rule_package_bundle(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(821, 200, "/create world 做一套轻量 d6 规则引擎包。"))
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 730)
        websocket.send_json(group_message(822, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    package_id = extract_visible_artifact_id(confirmed["params"]["message"])
    job = client.get(f"/jobs/{job_id}").json()
    artifact = client.get(f"/artifacts/{package_id}").json()

    assert_player_facing_build_completion_message(confirmed["params"]["message"])
    assert job["status"] == "completed"
    assert job["outputArtifactIds"] == [package_id]
    assert artifact["kind"] == "rule-package"
    assert artifact["bundleStatus"] == "valid"

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        package = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))
        rules_doc = archive.read(package["rulesDoc"]).decode("utf-8")
        provenance = json.loads(archive.read("build-provenance.json").decode("utf-8"))

    assert manifest["bundleType"] == "rule-package"
    assert manifest["producedBy"] == "build"
    assert "handoffTo" not in manifest
    assert manifest["primary"]["role"] == "rule-engine"
    assert manifest["primary"]["file"].endswith(".ruleengine.json")
    assert provenance["phase"] == "build-world"
    assert provenance["jobId"] == job_id
    assert provenance["productType"] == "rule-package"
    assert provenance["brief"] == "做一套轻量 d6 规则引擎包。"
    assert package["meta"]["id"] == "做一套轻量-d6-规则引擎包"
    assert package["meta"]["version"] == "0.1.0"
    assert package["entry"] == "engine.py"
    assert package["rulesDoc"] == "rules.md"
    assert "轻量 d6" in rules_doc


def test_napcat_build_rule_package_body_uses_confirmed_proposals(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8221, 200, "/create world 做一套轻量 d6 规则引擎包。"))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        set_confirmed_build_milestones(
            app,
            job_id,
            [
                {
                    "id": "rules-scope",
                    "title": "规则范围",
                    "status": "confirmed",
                    "summary": "确认规则包覆盖轻量 d6 调查判定。",
                    "proposal": {
                        "title": "潮门 d6 引擎",
                        "deps": [{"pack": "base-d6", "version": ">=1.0.0 <2.0.0"}],
                    },
                },
                {
                    "id": "mechanics-model",
                    "title": "机制模型",
                    "status": "confirmed",
                    "summary": "确认 2d6 + 风险骰。",
                    "proposal": {
                        "modules": ["risk.py"],
                        "files": [
                            {
                                "path": "risk.py",
                                "content": (
                                    "RISK_TABLE = {'clean': 10, 'cost': 7}\n"
                                    "def risk_label(total):\n"
                                    "    return 'clean' if total >= 10 else 'cost'\n"
                                ),
                            }
                        ],
                        "rulesDoc": (
                            "Resolve rolls 2d6 plus a risk die. 10+ is clean success, "
                            "7-9 is costly success, 6- is a GM move."
                        ),
                    },
                },
                {
                    "id": "content-catalog",
                    "title": "内容目录",
                    "status": "confirmed",
                    "summary": "确认技能与状态词表。",
                    "proposal": {
                        "vocab": "vocab.json",
                        "contentSchema": "content-schema.json",
                        "content": ["content/moves.json"],
                        "fileContents": {
                            "vocab.json": {
                                "outcomes": ["clean-success", "costly-success", "gm-move"]
                            },
                            "content-schema.json": {
                                "types": {
                                    "move": {
                                        "shape": {
                                            "required": ["id", "type", "trigger"],
                                            "fields": {
                                                "id": {"type": "string"},
                                                "type": {"type": "string"},
                                                "trigger": {"type": "string"},
                                            },
                                        }
                                    }
                                }
                            },
                            "content/moves.json": [
                                {"id": "gm-pressure", "type": "move", "trigger": "6-"}
                            ],
                        },
                    },
                },
                {
                    "id": "examples-and-verification",
                    "title": "例题与验证",
                    "status": "confirmed",
                    "summary": "确认例题。",
                    "proposal": {
                        "data": ["examples.json"],
                        "fileContents": {
                            "examples.json": [
                                {
                                    "desc": "10+ produces a clean success",
                                    "expected": "clean-success",
                                }
                            ]
                        },
                        "localOverrides": [
                            {
                                "overrides": "base-d6:assist",
                                "newView": "协助只给风险骰重掷。",
                                "reason": "降低叠加加值。",
                            }
                        ],
                        "conflicts": [
                            {
                                "with": "heroic-d6",
                                "about": "10+ 是否额外给资源",
                                "resolution": "本包不给。",
                                "by": "author",
                            }
                        ],
                    },
                },
                {
                    "id": "rule-package-export",
                    "title": "规则包导出",
                    "status": "confirmed",
                    "summary": "确认导出。",
                    "proposal": {},
                },
            ],
        )

        websocket.send_json(group_message(8222, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    package_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{package_id}").json()
    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        package = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))
        rules_doc = archive.read(package["rulesDoc"]).decode("utf-8")
        risk_module = archive.read("risk.py").decode("utf-8")
        examples = json.loads(archive.read("examples.json").decode("utf-8"))
        vocab = json.loads(archive.read("vocab.json").decode("utf-8"))
        content_schema = json.loads(archive.read("content-schema.json").decode("utf-8"))
        moves = json.loads(archive.read("content/moves.json").decode("utf-8"))
        archive_members = set(archive.namelist())

    assert package["meta"]["title"] == "潮门 d6 引擎"
    assert package["meta"]["deps"] == [{"pack": "base-d6", "version": ">=1.0.0 <2.0.0"}]
    assert package["modules"] == ["risk.py"]
    assert package["data"] == ["examples.json"]
    assert package["vocab"] == "vocab.json"
    assert package["contentSchema"] == "content-schema.json"
    assert package["content"] == ["content/moves.json"]
    assert package["localOverrides"][0]["overrides"] == "base-d6:assist"
    assert package["conflicts"][0]["with"] == "heroic-d6"
    assert "Resolve rolls 2d6 plus a risk die" in rules_doc
    assert {"risk.py", "examples.json", "vocab.json", "content-schema.json", "content/moves.json"} <= archive_members
    assert "RISK_TABLE" in risk_module
    assert "Placeholder module" not in risk_module
    assert examples[0]["expected"] == "clean-success"
    assert "clean-success" in vocab["outcomes"]
    assert "move" in content_schema["types"]
    assert moves[0]["id"] == "gm-pressure"


def test_napcat_build_rule_package_uses_confirmed_engine_source(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)
    engine_source = "\n".join(
        [
            "def resolve(request, state):",
            "    target = request.get('target', 7)",
            "    total = sum(request.get('dice', []))",
            "    return {'ok': True, 'result': 'risk_result', 'passed': total >= target}",
            "",
            "",
            "def run_examples():",
            "    return [",
            "        {",
            "            'desc': 'risk check passes on 8 vs 7',",
            "            'passed': resolve({'dice': [4, 4], 'target': 7}, {})['passed'] is True,",
            "            'expected': True,",
            "            'got': True,",
            "        }",
            "    ]",
            "",
        ]
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8223, 200, "/create world Create a reusable rule package."))
        websocket.receive_json()
        job_id = active_build_job_id(app)

        set_confirmed_build_milestones(
            app,
            job_id,
            [
                {
                    "id": "rules-scope",
                    "title": "Rules scope",
                    "status": "confirmed",
                    "summary": "Confirm a reusable risk check package.",
                    "proposal": {"title": "Risk Check Package"},
                },
                {
                    "id": "mechanics-model",
                    "title": "Mechanics model",
                    "status": "confirmed",
                    "summary": "Confirm executable engine source.",
                    "proposal": {
                        "engineSource": engine_source,
                        "rulesDoc": (
                            "Call resolve with dice and target. The engine returns risk_result."
                        ),
                    },
                },
                {
                    "id": "content-catalog",
                    "title": "Content catalog",
                    "status": "confirmed",
                    "summary": "No extra content files.",
                    "proposal": {},
                },
                {
                    "id": "examples-and-verification",
                    "title": "Examples and verification",
                    "status": "confirmed",
                    "summary": "The engine source includes run_examples.",
                    "proposal": {},
                },
                {
                    "id": "rule-package-export",
                    "title": "Rule package export",
                    "status": "confirmed",
                    "summary": "Confirm export.",
                    "proposal": {},
                },
            ],
        )

        websocket.send_json(group_message(8224, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    package_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{package_id}").json()
    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        package = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))
        written_engine = archive.read(package["entry"]).decode("utf-8")
        rules_doc = archive.read(package["rulesDoc"]).decode("utf-8")

    assert package["entry"] == "engine.py"
    assert "engineSource" not in package["meta"]
    assert "risk_result" in written_engine
    assert "def resolve(request, state):" in written_engine
    assert "def run_examples():" in written_engine
    assert "return {'ok': True, 'request': request, 'state': state}" not in written_engine
    assert "The current service artifact is a minimal executable package contract." not in rules_doc
    assert "risk_result" in rules_doc


def test_rule_package_declared_members_ignore_unsafe_or_reserved_paths(tmp_path):
    app = make_app(tmp_path)
    manager = app.state.floor_runtime.group_job_manager
    package = {
        "entry": "engine.py",
        "rulesDoc": "rules.md",
        "modules": [
            "risk.py",
            "../escape.py",
            "/absolute.py",
            "nested\\helper.py",
            "engine.py",
        ],
        "data": ["./dot.json", "content/../bad.json", "examples.json"],
        "vocab": "manifest.json",
        "contentSchema": "schema.json",
        "content": ["content/moves.json", "content//bad.json"],
    }

    assert manager._rule_package_declared_members(package, "demo.ruleengine.json") == [
        "risk.py",
        "nested/helper.py",
        "examples.json",
        "content/moves.json",
        "schema.json",
    ]


def test_napcat_build_confirm_uses_player_facing_packaging_proposal(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "FAKE_BUILD_RESPONSE",
        json.dumps(
            {
                "summary": "Player menu for the observatory table.",
                "proposal": {
                    "briefSpoilerFree": "A sealed observatory asks who gets to open the sky.",
                    "partySize": {"min": 2, "max": 3, "supportsSolo": False},
                    "castingOptions": [
                        {
                            "id": "keeper",
                            "name": "The Keeper",
                            "kind": "self-build",
                            "descriptionSpoilerFree": "A keyholder with reasons to delay sunrise.",
                            "hardRequirements": [
                                {
                                    "id": "sealed-wing-tie",
                                    "text": "Must explain why the sealed wing matters.",
                                    "mustMention": "sealed wing key",
                                }
                            ],
                            "recommendedRequirements": ["Has a reason to fear dawn."],
                            "statStandard": {"scale": "grounded", "maxRank": 2},
                            "entryRefs": ["locked-stair"],
                            "strongStartRef": "clock-strikes",
                        },
                        {
                            "id": "heir",
                            "name": "The Heir",
                            "descriptionSpoilerFree": "A claimant looking for the family ledger.",
                        },
                    ],
                    "difficultyPresets": [
                        {
                            "id": "soft",
                            "name": "Soft landing",
                            "experienceNote": "Mistakes bend the road instead of ending it.",
                        }
                    ],
                    "optionalRules": [
                        {
                            "id": "scar-clock",
                            "name": "Scar Clock",
                            "impactSpoilerFree": "Adds visible pressure when old mistakes return.",
                        }
                    ],
                    "accessPoints": [
                        {
                            "id": "locked-stair",
                            "title": "Locked Stair",
                            "descriptionSpoilerFree": "A stairwell lock recognizes an old brass key.",
                            "appliesToCasting": ["keeper"],
                        }
                    ],
                    "strongStart": [
                        {
                            "id": "clock-strikes",
                            "title": "Clock Strikes",
                            "descriptionSpoilerFree": "The table opens as the dome clock strikes thirteen.",
                            "appliesToCasting": ["keeper"],
                        }
                    ],
                    "statSchema": {
                        "mode": "freeform",
                        "dimensions": [
                            {
                                "id": "nerve",
                                "name": "Nerve",
                                "meaning": "Holding steady under impossible astronomy.",
                            }
                        ],
                    },
                },
                "questions": [],
            }
        ),
    )
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(812, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)
        for offset in range(4):
            websocket.send_json(group_message(813 + offset, 200, "/trpg build accept"))
            websocket.receive_json()
        websocket.send_json(group_message(817, 200, "/trpg build draft"))
        websocket.receive_json()
        websocket.send_json(group_message(818, 200, "/trpg build accept"))
        websocket.receive_json()
        websocket.send_json(group_message(819, 200, "/trpg build confirm"))
        confirmed = websocket.receive_json()

    scenario_bundle_id = extract_visible_artifact_id(confirmed["params"]["message"])
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()
    job = client.get(f"/jobs/{job_id}").json()

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert job["checkpoint"]["confirmedMilestones"][-1]["id"] == "player-facing-packaging"
    assert scenario["playerSetup"]["briefSpoilerFree"] == (
        "A sealed observatory asks who gets to open the sky."
    )
    assert scenario["playerSetup"]["partySize"] == {
        "min": 2,
        "max": 3,
        "supportsSolo": False,
        "supportsMulti": True,
    }
    assert [option["id"] for option in scenario["playerSetup"]["castingOptions"]] == [
        "keeper",
        "heir",
    ]
    keeper = scenario["playerSetup"]["castingOptions"][0]
    heir = scenario["playerSetup"]["castingOptions"][1]
    assert keeper["kind"] == "self-build"
    assert heir["kind"] == "self-build"
    assert keeper["hardRequirements"][0]["mustMention"] == "sealed wing key"
    assert keeper["characterCreation"]["hardRequirements"] == [
        "Must explain why the sealed wing matters."
    ]
    assert keeper["recommendedRequirements"] == ["Has a reason to fear dawn."]
    assert keeper["characterCreation"]["recommendedRequirements"] == [
        "Has a reason to fear dawn."
    ]
    assert keeper["statStandard"] == {"scale": "grounded", "maxRank": 2}
    assert keeper["entryRefs"] == ["locked-stair"]
    assert keeper["strongStartRef"] == "clock-strikes"
    assert [preset["id"] for preset in scenario["difficultyPresets"]] == ["soft"]
    assert [rule["id"] for rule in scenario["playerSetup"]["optionalRules"]] == ["scar-clock"]
    assert [point["id"] for point in scenario["accessPoints"]] == ["locked-stair"]
    assert [start["id"] for start in scenario["strongStart"]] == ["clock-strikes"]
    assert scenario["statSchema"]["dimensions"][0]["id"] == "nerve"

    websocket_lobby = TestClient(app)
    with websocket_lobby.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(820, 200, f"/prepare world {scenario_bundle_id}"))
        prepare_started = receive_group_action(websocket)

    assert_player_facing_prepare_message(prepare_started["params"]["message"])
    assert "keeper" in prepare_started["params"]["message"]
    assert "heir" in prepare_started["params"]["message"]
    assert "soft" in prepare_started["params"]["message"]
    assert "scar-clock" in prepare_started["params"]["message"]
    assert "sealed wing key" in prepare_started["params"]["message"]
    assert "locked-stair" not in prepare_started["params"]["message"]
    assert "clock-strikes" not in prepare_started["params"]["message"]
    assert "Nerve" not in prepare_started["params"]["message"]
    assert "接入点" not in prepare_started["params"]["message"]
    assert "强开场" not in prepare_started["params"]["message"]
    assert "建卡维度" not in prepare_started["params"]["message"]
    assert "investigator" not in prepare_started["params"]["message"]


def test_napcat_build_confirm_resolves_player_packaging_string_refs(
    tmp_path,
    monkeypatch,
):
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8201, 200, "/create world Haunted observatory"))
        receive_group_action(websocket)
        job_id = active_build_job_id(app)

    casting_source = [
        {
            "id": "keeper",
            "name": "The Keeper",
            "kind": "self-build",
            "descriptionSpoilerFree": "A keyholder with reasons to delay sunrise.",
            "hardRequirements": [
                {
                    "id": "sealed-wing-tie",
                    "text": "Must explain why the sealed wing matters.",
                    "mustMention": "sealed wing key",
                }
            ],
            "entryRefs": ["locked-stair"],
            "strongStartRef": "clock-strikes",
        },
        {
            "id": "heir",
            "name": "The Heir",
            "kind": "archetype",
            "descriptionSpoilerFree": "A claimant looking for the family ledger.",
            "hardRequirements": [
                {
                    "id": "family-ledger",
                    "text": "Must care about the family ledger.",
                    "mustMention": "family ledger",
                }
            ],
        },
    ]
    difficulty_source = [
        {
            "id": "soft",
            "name": "Soft landing",
            "experienceNote": "Mistakes bend the road instead of ending it.",
        }
    ]
    optional_source = [
        {
            "id": "scar-clock",
            "name": "Scar Clock",
            "impactSpoilerFree": "Adds visible pressure when old mistakes return.",
        }
    ]
    access_source = [
        {
            "id": "locked-stair",
            "title": "Locked Stair",
            "descriptionSpoilerFree": "A stairwell lock recognizes an old brass key.",
            "appliesToCasting": ["keeper"],
        }
    ]
    start_source = [
        {
            "id": "clock-strikes",
            "title": "Clock Strikes",
            "descriptionSpoilerFree": "The table opens as the dome clock strikes thirteen.",
            "appliesToCasting": ["keeper"],
        }
    ]
    confirmed = [
        {
            "id": "scale-and-budget",
            "title": "Scale",
            "status": "confirmed",
            "proposal": {
                "partySize": {"min": 2, "max": 3, "supportsSolo": False},
                "castingOptions": casting_source,
            },
        },
        {
            "id": "diversity-skeleton",
            "title": "Diversity",
            "status": "confirmed",
            "proposal": {},
        },
        {
            "id": "default-timeline",
            "title": "Timeline",
            "status": "confirmed",
            "proposal": {},
        },
        {
            "id": "beats-and-details",
            "title": "Details",
            "status": "confirmed",
            "proposal": {
                "difficultyPresets": difficulty_source,
                "optionalRules": optional_source,
                "accessPoints": access_source,
                "strongStart": start_source,
                "statSchema": {
                    "mode": "freeform",
                    "dimensions": [
                        {
                            "id": "nerve",
                            "name": "Nerve",
                            "meaning": "Holding steady under impossible astronomy.",
                        }
                    ],
                },
            },
        },
        {
            "id": "player-facing-packaging",
            "title": "Player Packaging",
            "status": "confirmed",
            "proposal": {
                "briefSpoilerFree": "A sealed observatory asks who gets to open the sky.",
                "castingOptions": ["keeper", "heir"],
                "difficultyPresets": ["soft"],
                "optionalRules": ["scar-clock"],
                "accessPoints": ["locked-stair"],
                "strongStart": ["clock-strikes"],
            },
        },
    ]
    with session_scope(app.state.engine) as session:
        job = get_job(session, job_id)
        update_job_checkpoint(
            session,
            job,
            {
                **(job.checkpoint or {}),
                "step": "ready-for-final-confirm",
                "currentMilestone": None,
                "confirmedMilestones": confirmed,
            },
        )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8202, 200, "/trpg build confirm"))
        confirmed_message = receive_group_action(websocket)

    scenario_bundle_id = extract_visible_artifact_id(
        confirmed_message["params"]["message"]
    )
    artifact = client.get(f"/artifacts/{scenario_bundle_id}").json()

    with ZipFile(Path(artifact["path"]), "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        scenario = json.loads(archive.read(manifest["primary"]["file"]).decode("utf-8"))

    assert scenario["playerSetup"]["partySize"] == {
        "min": 2,
        "max": 3,
        "supportsSolo": False,
        "supportsMulti": True,
    }
    assert [option["id"] for option in scenario["playerSetup"]["castingOptions"]] == [
        "keeper",
        "heir",
    ]
    assert scenario["playerSetup"]["castingOptions"][0]["hardRequirements"][0][
        "mustMention"
    ] == "sealed wing key"
    assert scenario["playerSetup"]["castingOptions"][1]["kind"] == "archetype"
    assert [preset["id"] for preset in scenario["difficultyPresets"]] == ["soft"]
    assert [rule["id"] for rule in scenario["playerSetup"]["optionalRules"]] == [
        "scar-clock"
    ]
    assert [point["id"] for point in scenario["accessPoints"]] == ["locked-stair"]
    assert [start["id"] for start in scenario["strongStart"]] == ["clock-strikes"]
    assert scenario["statSchema"]["dimensions"][0]["id"] == "nerve"
    assert "investigator" not in {
        option["id"] for option in scenario["playerSetup"]["castingOptions"]
    }


def test_napcat_build_confirm_rejects_when_scenario_bundle_verification_fails(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("FAKE_ENGINE_BUNDLE_FAIL", "1")
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(821, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 830)
        websocket.send_json(group_message(822, 200, "/trpg build confirm"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert rejected["action"] == "send_group_msg"
    assert_player_facing_build_completion_message(rejected["params"]["message"])
    assert "scenarioBundle=" not in rejected["params"]["message"]
    assert job["status"] == "waiting-for-user"
    assert job["checkpoint"]["step"] == "ready-for-final-confirm"
    assert job["outputArtifactIds"] == []

    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    rejection = [event for event in events if event["kind"] == "build-scenario-confirm-rejected"]
    assert rejection
    assert rejection[-1]["payload"]["reason"] == "scenario-bundle-verification-failed"


def test_napcat_build_confirm_rejects_when_scenario_validation_fails(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("FAKE_ENGINE_VALIDATE_FAIL", "1")
    app = make_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(823, 200, "/create world Haunted observatory"))
        websocket.receive_json()
        job_id = active_build_job_id(app)
        accept_all_build_milestones(websocket, 840)
        websocket.send_json(group_message(824, 200, "/trpg build confirm"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert rejected["action"] == "send_group_msg"
    assert_player_facing_build_completion_message(rejected["params"]["message"])
    assert "scenarioBundle=" not in rejected["params"]["message"]
    assert job["status"] == "waiting-for-user"
    assert job["checkpoint"]["step"] == "ready-for-final-confirm"
    assert job["outputArtifactIds"] == []

    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    rejection = [event for event in events if event["kind"] == "build-scenario-confirm-rejected"]
    assert rejection
    assert rejection[-1]["payload"]["reason"] == "scenario-output-validation-failed"


def test_napcat_prepare_job_command_starts_from_valid_scenario_bundle(tmp_path):
    app = make_app(tmp_path)
    scenario_bundle_id = add_artifact_record(app, "scenario-bundle", bundle_status="valid")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(810, 200, f"/prepare world {scenario_bundle_id}"))
        started = websocket.receive_json()

    job_id = active_prepare_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()

    assert started["action"] == "send_group_msg"
    assert started["params"]["group_id"] == 100
    assert_player_facing_prepare_message(started["params"]["message"])
    assert job["type"] == "prepare-world"
    assert job["status"] == "waiting-for-user"
    assert job["inputArtifactIds"] == [scenario_bundle_id]
    assert job["checkpoint"]["step"] == "lobby"


def test_napcat_prepare_start_errors_are_player_facing(tmp_path):
    app = make_app(tmp_path)
    wrong_artifact_id = add_artifact_record(app, "prepared-bundle", bundle_status="valid")
    missing_artifact_id = "art_deadbeef"
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(81001, 200, "/prepare world"))
        missing_id = websocket.receive_json()
        websocket.send_json(group_message(81002, 200, f"/prepare world {missing_artifact_id}"))
        not_found = websocket.receive_json()
        websocket.send_json(group_message(81003, 200, f"/prepare world {wrong_artifact_id}"))
        wrong_kind = websocket.receive_json()

    for response in (missing_id, not_found, wrong_kind):
        assert response["action"] == "send_group_msg"
        assert_player_facing_prepare_message(response["params"]["message"])

    assert "剧本" in missing_id["params"]["message"]
    assert "找不到" in not_found["params"]["message"]
    assert missing_artifact_id in not_found["params"]["message"]
    assert "剧本" in wrong_kind["params"]["message"]


def test_napcat_prepare_job_initiator_can_cancel_with_natural_language(tmp_path):
    app = make_app(tmp_path)
    scenario_bundle_id = add_artifact_record(app, "scenario-bundle", bundle_status="valid")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8101, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(8102, 200, "这次准备先取消。"))
        cancelled = websocket.receive_json()
        websocket.send_json(group_message(8103, 200, "/trpg job status"))
        status = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert cancelled["action"] == "send_group_msg"
    assert_player_facing_prepare_message(cancelled["params"]["message"])
    assert cancelled["params"]["message"] == "已取消当前准备流程。"
    assert job_id not in cancelled["params"]["message"]
    assert_player_facing_job_status_message(status["params"]["message"])
    assert status["params"]["message"] == "当前 QQ 群没有正在进行的流程。"
    assert job["status"] == "cancelled"
    assert job["checkpoint"]["cancelledBy"]["platformUserId"] == "200"
    assert job["checkpoint"]["cancelledBy"]["sourceText"] == "这次准备先取消。"


def test_napcat_prepare_start_accepts_artifact_id_inside_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                811,
                200,
                f"/prepare world 我们用这个剧本 {scenario_bundle_id} 开一桌偏调查的准备。",
            )
        )
        started = websocket.receive_json()

    job_id = active_prepare_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()

    assert started["action"] == "send_group_msg"
    assert job["type"] == "prepare-world"
    assert job["inputArtifactIds"] == [scenario_bundle_id]
    assert job["checkpoint"]["step"] == "lobby"


def test_napcat_prepare_start_uses_trailing_natural_language_as_lobby_input(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                8111,
                200,
                f"/prepare world 用这个剧本 {scenario_bundle_id} 开一桌，我想成为 keeper。",
            )
        )
        selected = websocket.receive_json()

    job_id = active_prepare_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["type"] == "prepare-world"
    assert job["inputArtifactIds"] == [scenario_bundle_id]
    assert job["checkpoint"]["step"] == "character-creation"
    assert job["checkpoint"]["selectedCasting"] == {
        "castingOptionRef": "keeper",
        "selectedBy": {"platform": "napcat", "platformUserId": "200"},
    }
    assert_player_facing_prepare_message(selected["params"]["message"])
    assert "keeper" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-casting-selected"
    assert events[-1]["payload"]["sourceText"] == "用这个剧本 开一桌，我想成为 keeper。"


def test_napcat_prepare_start_can_select_casting_and_draft_character_from_trailing_natural_language(
    tmp_path,
):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_hard_requirements=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": "A careful archivist carrying the sealed wing key.",
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    client = TestClient(app)
    player_text = (
        "I want to be the Keeper. "
        "My character is Lin, a careful archivist carrying the sealed wing key."
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                8112,
                200,
                f"/prepare world use this scenario {scenario_bundle_id}. {player_text}",
            )
        )
        drafted = websocket.receive_json()

    job_id = active_prepare_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    draft = job["checkpoint"]["pendingCharacterDrafts"]["200"]

    assert job["type"] == "prepare-world"
    assert job["inputArtifactIds"] == [scenario_bundle_id]
    assert job["checkpoint"]["step"] == "character-confirmation"
    assert job["checkpoint"]["selectedCasting"]["castingOptionRef"] == "keeper"
    assert draft["name"] == "Lin"
    assert draft["summary"] == "A careful archivist carrying the sealed wing key."
    assert draft["castingOptionRef"] == "keeper"
    assert draft["status"] == "pending-confirmation"
    assert "confirmedCharacters" not in job["checkpoint"]
    assert provider.requests[0].purpose == "prepare-character"
    assert f"use this scenario. {player_text}" in provider.requests[0].messages[2]["content"]
    assert_player_facing_prepare_message(drafted["params"]["message"])
    assert "Lin" in drafted["params"]["message"]
    assert events[-2]["kind"] == "prepare-casting-selected"
    assert events[-2]["payload"]["sourceText"] == f"use this scenario. {player_text}"
    assert events[-1]["kind"] == "prepare-character-draft-submitted"
    assert events[-1]["payload"]["sourceText"] == f"use this scenario. {player_text}"


def test_napcat_prepare_job_reads_player_menu_from_scenario_bundle(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_secret_objectives=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(820, 200, f"/prepare world {scenario_bundle_id}"))
        started = websocket.receive_json()

    job_id = active_prepare_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()
    lobby = job["checkpoint"]["lobby"]

    assert lobby["scenarioId"] == "observatory"
    assert lobby["briefSpoilerFree"] == "The old observatory waits under locked stars."
    assert lobby["partySize"] == {"min": 1, "max": 3, "supportsSolo": True}
    assert [option["id"] for option in lobby["castingOptions"]] == ["keeper", "heir"]
    assert [preset["id"] for preset in lobby["difficultyPresets"]] == ["soft", "hard"]
    assert [rule["id"] for rule in lobby["optionalRules"]] == ["scar-clock"]
    assert_player_facing_prepare_message(started["params"]["message"])
    assert "The old observatory waits under locked stars." in started["params"]["message"]
    assert "keeper" in started["params"]["message"]
    assert "heir" in started["params"]["message"]
    assert "soft" in started["params"]["message"]
    assert "hard" in started["params"]["message"]
    assert "Keep the sealed wing closed" not in started["params"]["message"]
    assert "family ledger" not in started["params"]["message"]


def test_napcat_prepare_job_choose_casting_option_advances_to_character_creation(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(830, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(831, 200, "/trpg choose keeper"))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "character-creation"
    assert job["checkpoint"]["selectedCasting"] == {
        "castingOptionRef": "keeper",
        "selectedBy": {"platform": "napcat", "platformUserId": "200"},
    }
    assert_player_facing_prepare_message(selected["params"]["message"])
    assert "keeper" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-casting-selected"
    assert events[-1]["payload"]["castingOptionRef"] == "keeper"


def test_napcat_prepare_malformed_legacy_choose_prompt_stays_player_facing(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8310, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()

        websocket.send_json(group_message(8311, 200, "/trpg choose"))
        rejected = websocket.receive_json()

    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert "入场身份" in rejected["params"]["message"]


def test_napcat_prepare_job_selects_casting_option_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(832, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(833, 200, "I want to be the Keeper."))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "character-creation"
    assert job["checkpoint"]["selectedCasting"] == {
        "castingOptionRef": "keeper",
        "selectedBy": {"platform": "napcat", "platformUserId": "200"},
    }
    assert_player_facing_prepare_message(selected["params"]["message"])
    assert "keeper" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-casting-selected"
    assert events[-1]["payload"]["sourceText"] == "I want to be the Keeper."


def test_napcat_prepare_job_selects_casting_option_from_chinese_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(834, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(835, 200, "我想选 keeper"))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "character-creation"
    assert job["checkpoint"]["selectedCasting"]["castingOptionRef"] == "keeper"
    assert_player_facing_prepare_message(selected["params"]["message"])
    assert "keeper" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-casting-selected"
    assert events[-1]["payload"]["sourceText"] == "我想选 keeper"


def test_napcat_prepare_job_rejects_casting_option_outside_player_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(840, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(841, 200, "/trpg choose ghost"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "lobby"
    assert "selectedCasting" not in job["checkpoint"]
    assert "ghost" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert events[-1]["kind"] == "prepare-casting-rejected"
    assert events[-1]["payload"]["castingOptionRef"] == "ghost"


def test_napcat_prepare_job_records_character_draft_after_casting_selection(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(850, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(851, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                852,
                200,
                "/trpg character Lin | A careful archivist who keeps the sealed-wing keys.",
            )
        )
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    draft = job["checkpoint"]["pendingCharacterDrafts"]["200"]

    assert job["checkpoint"]["step"] == "character-confirmation"
    assert draft["id"].startswith("pc_")
    assert draft["name"] == "Lin"
    assert draft["summary"] == "A careful archivist who keeps the sealed-wing keys."
    assert draft["castingOptionRef"] == "keeper"
    assert draft["status"] == "pending-confirmation"
    assert draft["submittedBy"] == {"platform": "napcat", "platformUserId": "200"}
    assert_player_facing_prepare_message(drafted["params"]["message"])
    assert "Lin" in drafted["params"]["message"]


def test_napcat_prepare_job_records_character_draft_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_hard_requirements=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(856, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(857, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                858,
                200,
                "My character is Lin, a careful archivist carrying the sealed wing key.",
            )
        )
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    draft = job["checkpoint"]["pendingCharacterDrafts"]["200"]

    assert job["checkpoint"]["step"] == "character-confirmation"
    assert draft["name"] == "Lin"
    assert draft["summary"] == "a careful archivist carrying the sealed wing key."
    assert draft["castingOptionRef"] == "keeper"
    assert_player_facing_prepare_message(drafted["params"]["message"])
    assert "Lin" in drafted["params"]["message"]
    submitted = [
        event for event in events if event["kind"] == "prepare-character-draft-submitted"
    ][0]
    assert submitted["payload"]["sourceText"] == (
        "My character is Lin, a careful archivist carrying the sealed wing key."
    )


def test_napcat_prepare_character_natural_language_prefers_model_over_heuristic_parse(
    tmp_path,
):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": (
                    "A careful archivist adapted from the full player request, "
                    "carrying the sealed wing key."
                ),
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_hard_requirements=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8581, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(8582, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                8583,
                200,
                (
                    "My character is Lin, a careful archivist carrying the sealed wing key, "
                    "inspired by a doomed scholar from another work."
                ),
            )
        )
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prompt = provider.requests[0].messages[2]["content"]
    draft = job["checkpoint"]["pendingCharacterDrafts"]["200"]

    assert "inspired by a doomed scholar from another work" in prompt
    assert draft["summary"] == (
        "A careful archivist adapted from the full player request, "
        "carrying the sealed wing key."
    )


def test_napcat_prepare_character_model_structured_fields_are_preserved(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": (
                    "A careful archivist carrying the sealed wing key. "
                    "She stays steady when the dome clock breaks."
                ),
                "stats": {"nerve": 2},
                "leverage": ["old etiquette"],
                "drives": {"primary": "protect the sealed wing"},
                "requirementSatisfaction": {
                    "sealed-wing-tie": "She carries the sealed wing key."
                },
                "mechanics": [
                    {"contentRef": "starter:archivist", "params": {"rank": 1}},
                    {"ruleRef": "ritual:lockpick", "params": {}},
                ],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
            include_hard_requirements=True,
            include_player_entry_context=True,
            include_character_mapping_context=True,
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8584, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(8585, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                8586,
                200,
                "Make Lin a careful archivist with a key, but keep the card readable.",
            )
        )
        drafted = websocket.receive_json()
        websocket.send_json(group_message(8587, 200, "Yes, that is right."))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    draft_event = [
        event
        for event in client.get(f"/jobs/{job_id}/events").json()["events"]
        if event["kind"] == "prepare-character-draft-submitted"
    ][0]
    character = job["checkpoint"]["confirmedCharacters"][0]

    assert "Lin" in drafted["params"]["message"]
    assert_player_facing_prepare_message(drafted["params"]["message"])
    assert "statSchema" not in drafted["params"]["message"]
    assert "nerve" not in drafted["params"]["message"].casefold()
    assert draft_event["payload"]["characterDraft"]["stats"] == {"nerve": 2}
    assert draft_event["payload"]["characterDraft"]["requirementsChecked"] == {
        "hardRequirements": [
            {
                "id": "sealed-wing-tie",
                "text": "Must explain why the sealed wing matters.",
                "mustMention": "sealed wing key",
            }
        ],
        "requirementSatisfaction": {
            "sealed-wing-tie": "She carries the sealed wing key."
        },
    }
    assert character["stats"] == {"nerve": 2}
    assert character["leverage"] == ["old etiquette"]
    assert character["drives"] == {"primary": "protect the sealed wing"}
    assert character["mechanics"] == [
        {"contentRef": "starter:archivist", "params": {"rank": 1}},
        {"ruleRef": "ritual:lockpick", "params": {}},
    ]


def test_napcat_prepare_character_content_extensions_reach_prepared_bundle(tmp_path):
    app = make_app(tmp_path)
    extension = {
        "type": "background",
        "id": "custom.background.clockmaker",
        "def": {
            "name": "Clockmaker",
            "features": ["Repair old observatory machinery"],
        },
        "rulePackage": "obsidian-gate-core",
        "origin": "player-custom-background",
        "stage": "prepare",
    }
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": "A clockmaker archivist carrying the sealed wing key.",
                "requirementSatisfaction": {
                    "sealed-wing-tie": "Lin carries the sealed wing key."
                },
                "mechanics": [
                    {"contentRef": "custom.background.clockmaker", "params": {}}
                ],
                "contentExtensions": [extension],
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_rule_package_runtime_extensible_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8594, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(8595, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                8596,
                200,
                "Make Lin a clockmaker who can repair old observatory machinery.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(8597, 200, "Yes, that is right."))
        websocket.receive_json()
        websocket.send_json(group_message(8598, 200, "/trpg difficulty hard"))
        websocket.receive_json()
        websocket.send_json(group_message(8599, 200, "/trpg optional none"))
        websocket.receive_json()
        websocket.send_json(group_message(8600, 200, "/trpg safety stop=pause"))
        websocket.receive_json()
        websocket.send_json(group_message(8601, 200, "/trpg confirm table"))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    draft_event = [
        event
        for event in client.get(f"/jobs/{job_id}/events").json()["events"]
        if event["kind"] == "prepare-character-draft-submitted"
    ][0]
    artifact = client.get(f"/artifacts/{job['outputArtifactIds'][0]}").json()
    context = load_prepared_bundle_context(Path(artifact["path"]))
    character = context.session["playerCharacters"][0]

    assert draft_event["payload"]["characterDraft"]["contentExtensions"] == [extension]
    assert context.session["contentExtensions"] == [extension]
    assert context.run_state["contentExtensions"] == [extension]
    assert character["mechanics"] == [
        {"contentRef": "custom.background.clockmaker", "params": {}},
        {"contentRef": "starter:archivist", "params": {}},
    ]


def test_napcat_prepare_character_content_extensions_are_deduplicated(tmp_path):
    app = make_app(tmp_path)
    first_extension = {
        "type": "background",
        "id": "custom.background.clockmaker",
        "def": {"name": "Clockmaker", "features": ["Repair brass gears"]},
        "stage": "prepare",
    }
    updated_extension = {
        "type": "background",
        "id": "custom.background.clockmaker",
        "def": {"name": "Clockmaker", "features": ["Repair dome machinery"]},
        "stage": "prepare",
    }
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": "A clockmaker archivist carrying the sealed wing key.",
                "requirementSatisfaction": {
                    "sealed-wing-tie": "Lin carries the sealed wing key."
                },
                "mechanics": [
                    {"contentRef": "custom.background.clockmaker", "params": {}}
                ],
                "contentExtensions": [updated_extension],
                "questions": [],
            }
        )
    )
    manager = app.state.floor_runtime.group_job_manager
    manager.prepare_character_runner.provider = provider
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_rule_package_runtime_extensible_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8602, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        with session_scope(app.state.engine) as session:
            job_record = get_job(session, job_id)
            update_job_checkpoint(
                session,
                job_record,
                {**job_record.checkpoint, "contentExtensions": [first_extension]},
            )
        websocket.send_json(group_message(8603, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(group_message(8604, 200, "Make Lin a clockmaker."))
        websocket.receive_json()
        websocket.send_json(group_message(8605, 200, "Yes, that is right."))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert job["checkpoint"]["contentExtensions"] == [updated_extension]


def test_napcat_prepare_character_rejects_content_extensions_without_runtime_permission(tmp_path):
    app = make_app(tmp_path)
    extension = {
        "type": "artifact",
        "id": "custom.artifact.clockwork-lens",
        "def": {"name": "Clockwork Lens"},
        "rulePackage": "obsidian-gate-core",
        "origin": "player-custom-artifact",
        "stage": "prepare",
    }
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": "A keeper carrying the sealed wing key.",
                "requirementSatisfaction": {
                    "sealed-wing-tie": "Lin carries the sealed wing key."
                },
                "mechanics": [
                    {"contentRef": "custom.artifact.clockwork-lens", "params": {}}
                ],
                "contentExtensions": [extension],
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_rule_package_runtime_extensible_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip"
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8606, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(8607, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(group_message(8608, 200, "Give Lin a custom clockwork lens."))
        websocket.receive_json()
        websocket.send_json(group_message(8609, 200, "Yes, that is right."))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert rejected["params"]["message"]
    assert job["checkpoint"]["step"] == "character-confirmation"
    assert "contentExtensions" not in job["checkpoint"]
    assert events[-1]["kind"] == "prepare-character-confirm-rejected"
    assert events[-1]["payload"]["reason"] == "content-extension-validation-failed"


def test_napcat_prepare_character_accepts_runtime_extensible_content_extensions(tmp_path):
    app = make_app(tmp_path)
    extension = {
        "type": "background",
        "id": "custom.background.clockmaker",
        "def": {
            "name": "Clockmaker",
            "features": ["Repair old observatory machinery"],
        },
        "rulePackage": "obsidian-gate-core",
        "origin": "player-custom-background",
        "stage": "prepare",
    }
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": "A keeper carrying the sealed wing key.",
                "requirementSatisfaction": {
                    "sealed-wing-tie": "Lin carries the sealed wing key."
                },
                "mechanics": [
                    {"contentRef": "custom.background.clockmaker", "params": {}}
                ],
                "contentExtensions": [extension],
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_rule_package_runtime_extensible_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip"
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8610, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(8611, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(group_message(8612, 200, "Make Lin a clockmaker."))
        websocket.receive_json()
        websocket.send_json(group_message(8613, 200, "Yes, that is right."))
        websocket.receive_json()
        websocket.send_json(group_message(8614, 200, "/trpg difficulty normal"))
        websocket.receive_json()
        websocket.send_json(group_message(8615, 200, "/trpg optional none"))
        websocket.receive_json()
        websocket.send_json(group_message(8616, 200, "/trpg safety stop=pause"))
        websocket.receive_json()
        websocket.send_json(group_message(8617, 200, "/trpg confirm table"))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    artifact = client.get(f"/artifacts/{job['outputArtifactIds'][0]}").json()
    context = load_prepared_bundle_context(Path(artifact["path"]))

    assert context.session["contentExtensions"] == [extension]
    assert context.run_state["contentExtensions"] == [extension]


def test_napcat_prepare_character_model_structured_stats_are_validated(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": "A careful archivist carrying the sealed wing key.",
                "stats": {"nerve": 5},
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
            include_hard_requirements=True,
            include_player_entry_context=True,
            include_character_mapping_context=True,
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8588, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(8589, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                8590,
                200,
                "Make Lin a careful archivist with a key, but keep the card readable.",
            )
        )
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    rejection = [
        event
        for event in client.get(f"/jobs/{job_id}/events").json()["events"]
        if event["kind"] == "prepare-character-draft-rejected"
        and event["payload"].get("reason") == "stat-standard-not-met"
    ][0]

    assert job["checkpoint"]["step"] == "character-creation"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert "建卡强度超出了" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert rejection["payload"]["statIssues"] == [
        {"statId": "nerve", "label": "Nerve", "value": 5, "maxRank": 2}
    ]


def test_napcat_prepare_character_model_requirement_satisfaction_can_support_hard_check(
    tmp_path,
):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": "A careful archivist carrying the forbidden brass key.",
                "stats": {"nerve": 1},
                "requirementSatisfaction": {
                    "sealed-wing-tie": "The forbidden brass key is the sealed wing key."
                },
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
            include_hard_requirements=True,
            include_player_entry_context=True,
            include_character_mapping_context=True,
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8591, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(8592, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                8593,
                200,
                "Make Lin a careful archivist with the old forbidden brass key.",
            )
        )
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    draft = job["checkpoint"]["pendingCharacterDrafts"]["200"]

    assert job["checkpoint"]["step"] == "character-confirmation"
    assert "Lin" in drafted["params"]["message"]
    assert_player_facing_prepare_message(drafted["params"]["message"])
    assert draft["requirementsChecked"]["requirementSatisfaction"] == {
        "sealed-wing-tie": "The forbidden brass key is the sealed wing key."
    }


def test_napcat_prepare_job_records_character_draft_from_chinese_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_hard_requirements=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(859, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(860, 200, "我想选 keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                861,
                200,
                "我的角色叫林，是一个带着sealed wing key的谨慎档案员。",
            )
        )
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    draft = job["checkpoint"]["pendingCharacterDrafts"]["200"]

    assert job["checkpoint"]["step"] == "character-confirmation"
    assert draft["name"] == "林"
    assert draft["summary"] == "一个带着sealed wing key的谨慎档案员。"
    assert draft["castingOptionRef"] == "keeper"
    assert_player_facing_prepare_message(drafted["params"]["message"])
    assert "林" in drafted["params"]["message"]
    submitted = [
        event for event in events if event["kind"] == "prepare-character-draft-submitted"
    ][0]
    assert submitted["payload"]["sourceText"] == (
        "我的角色叫林，是一个带着sealed wing key的谨慎档案员。"
    )


def test_napcat_prepare_character_creation_can_use_model_for_freeform_reference(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": (
                    "A careful archivist inspired by a doomed scholar archetype, "
                    "carrying the sealed wing key."
                ),
                "questions": [],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
            include_hard_requirements=True,
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(853, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        websocket.send_json(group_message(854, 200, "我想演 The Keeper。"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                855,
                200,
                "我想要一个像某部作品里的悲剧学者那样的人，但要适合这个本。",
            )
        )
        drafted = websocket.receive_json()

    job_id = active_prepare_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()
    dynamic_prompt = provider.requests[0].messages[2]["content"]
    static_prompt = provider.requests[0].messages[1]["content"]
    draft = job["checkpoint"]["pendingCharacterDrafts"]["200"]

    assert "Lin" in drafted["params"]["message"]
    assert "像某部作品里的悲剧学者" in dynamic_prompt
    assert "hardRequirements" in static_prompt
    assert draft["name"] == "Lin"
    assert draft["summary"].endswith("carrying the sealed wing key.")
    assert draft["status"] == "pending-confirmation"


def test_napcat_prepare_character_creation_model_can_request_url_material(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_character",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "url",
                                "url": "https://example.test/tragic-scholar",
                            },
                            "reason": "Need the referenced character material before adaptation.",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "name": "Lin",
                    "summary": (
                        "A careful archivist adapted from the tragic scholar notes, "
                        "carrying the sealed wing key."
                    ),
                    "questions": [],
                }
            ),
        ]
    )
    fetcher = FakeUrlMaterialFetcher(
        {
            "https://example.test/tragic-scholar": {
                "url": "https://example.test/tragic-scholar",
                "status": "readable",
                "title": "Tragic Scholar",
                "text": "The source character keeps forbidden notes and fears locked rooms.",
                "truncated": False,
            }
        }
    )
    manager = app.state.floor_runtime.group_job_manager
    manager.prepare_character_runner.provider = provider
    manager.url_material_fetcher = fetcher
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
            include_hard_requirements=True,
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(856, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        websocket.send_json(group_message(857, 200, "我想演 keeper。"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                858,
                200,
                "我想参考 https://example.test/tragic-scholar 里的角色来建卡。",
            )
        )
        drafted = websocket.receive_json()

    job_id = active_prepare_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()
    second_prompt = provider.requests[1].messages[2]["content"]

    assert fetcher.calls == ["https://example.test/tragic-scholar"]
    assert "forbidden notes and fears locked rooms" in second_prompt
    assert "Lin" in drafted["params"]["message"]
    assert job["checkpoint"]["pendingCharacterDrafts"]["200"]["name"] == "Lin"


def test_napcat_prepare_character_model_can_chain_search_then_read_material(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "tragic scholar character archetype",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_read",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "url",
                                "url": "https://example.test/scholar",
                            },
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "name": "Iris",
                    "summary": (
                        "A tragic scholar adapted for the Keeper, carrying the sealed wing key."
                    ),
                    "questions": [],
                }
            ),
        ]
    )
    search_calls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request["id"],
            "tool": "search_web",
            "status": "ok",
            "results": [
                {
                    "title": "Tragic Scholar",
                    "url": "https://example.test/scholar",
                    "snippet": "The archetype centers guilt and forbidden knowledge.",
                }
            ],
        }

    fetcher = FakeUrlMaterialFetcher(
        {
            "https://example.test/scholar": {
                "url": "https://example.test/scholar",
                "status": "readable",
                "title": "Tragic Scholar",
                "text": "The full source emphasizes careful habits and locked secrets.",
                "truncated": False,
            }
        }
    )
    manager = app.state.floor_runtime.group_job_manager
    manager.prepare_character_runner.provider = provider
    manager.prepare_character_runner.web_searcher = search_web
    manager.url_material_fetcher = fetcher
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
            include_hard_requirements=True,
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(862, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        websocket.send_json(group_message(863, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(864, 200, "Make me a tragic scholar adapted for this scenario.")
        )
        drafted = websocket.receive_json()

    job_id = active_prepare_job_id(app)
    job = client.get(f"/jobs/{job_id}").json()
    third_prompt = provider.requests[2].messages[2]["content"]

    assert search_calls == [
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "tragic scholar character archetype",
        }
    ]
    assert fetcher.calls == ["https://example.test/scholar"]
    assert "guilt and forbidden knowledge" in third_prompt
    assert "careful habits and locked secrets" in third_prompt
    assert "Iris" in drafted["params"]["message"]
    assert job["checkpoint"]["pendingCharacterDrafts"]["200"]["name"] == "Iris"


def test_napcat_prepare_character_model_sees_available_material_index(tmp_path):
    app = make_app(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Lin",
                "summary": "A careful archivist carrying the sealed wing key.",
                "questions": [],
            }
        )
    )
    manager = app.state.floor_runtime.group_job_manager
    manager.prepare_character_runner.provider = provider
    notes_id = add_text_artifact_record(
        app,
        tmp_path / "character-notes.txt",
        "other",
        "Character reference notes for a scholar with a forbidden key.",
    )
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_scenario_bundle(
            tmp_path / "observatory.scenario-bundle.zip",
            include_hard_requirements=True,
        ),
        "scenario-bundle",
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(846, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        websocket.send_json(group_message(847, 200, "I want to play the keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                848,
                200,
                f"I want to build a character from {notes_id} and https://example.test/reference.",
            )
        )
        websocket.receive_json()

    prompt = provider.requests[0].messages[1]["content"]

    assert "availableMaterials" in prompt
    assert notes_id in prompt
    assert scenario_bundle_id in prompt
    assert "https://example.test/reference" in prompt


def test_napcat_prepare_job_rejects_character_draft_missing_hard_requirement(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_hard_requirements=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(852, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(853, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                854,
                200,
                "/trpg character Lin | A careful archivist who keeps old catalogues.",
            )
        )
        rejected = websocket.receive_json()
        websocket.send_json(
            group_message(
                855,
                200,
                "/trpg character Lin | A careful archivist carrying the sealed wing key.",
            )
        )
        accepted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert rejected["params"]["message"]
    assert "sealed wing key" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert accepted["params"]["message"]
    assert_player_facing_prepare_message(accepted["params"]["message"])
    assert "Lin" in accepted["params"]["message"]
    assert job["checkpoint"]["step"] == "character-confirmation"
    rejection = [
        event
        for event in events
        if event["kind"] == "prepare-character-draft-rejected"
        and event["payload"].get("reason") == "hard-requirements-not-met"
    ][0]
    assert rejection["payload"]["missingRequirements"][0]["mustMention"] == "sealed wing key"
    assert "Lin" in accepted["params"]["message"]
    submitted = [
        event for event in events if event["kind"] == "prepare-character-draft-submitted"
    ][0]
    assert submitted["payload"]["characterDraft"]["name"] == "Lin"


def test_napcat_prepare_job_rejects_character_draft_outside_stat_standard(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_player_entry_context=True,
        include_character_mapping_context=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(856, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(857, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                858,
                200,
                "/trpg character Lin | A careful archivist. Nerve 5.",
            )
        )
        rejected = websocket.receive_json()
        websocket.send_json(
            group_message(
                859,
                200,
                "/trpg character Lin | A careful archivist. Nerve 2.",
            )
        )
        accepted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    rejection = [
        event
        for event in events
        if event["kind"] == "prepare-character-draft-rejected"
        and event["payload"].get("reason") == "stat-standard-not-met"
    ][0]

    assert rejected["params"]["message"]
    assert "建卡强度超出了" in rejected["params"]["message"]
    assert "请把这个人的擅长重新说一次" in rejected["params"]["message"]
    assert "杩" not in rejected["params"]["message"]
    assert "Nerve" in rejected["params"]["message"]
    assert "2" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert accepted["params"]["message"]
    assert_player_facing_prepare_message(accepted["params"]["message"])
    assert job["checkpoint"]["step"] == "character-confirmation"
    assert job["checkpoint"]["pendingCharacterDrafts"]["200"]["stats"] == {"nerve": 2}
    assert rejection["payload"]["statIssues"] == [
        {"statId": "nerve", "label": "Nerve", "value": 5, "maxRank": 2}
    ]


def test_napcat_prepare_job_rejects_character_draft_below_stat_standard_minimum(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_player_entry_context=True,
        include_character_mapping_context=True,
        include_stat_minimum=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(1040, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(1041, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                1042,
                200,
                "/trpg character Lin | A careful archivist. Nerve -1.",
            )
        )
        rejected = websocket.receive_json()
        websocket.send_json(
            group_message(
                1043,
                200,
                "/trpg character Lin | A careful archivist. Nerve 0.",
            )
        )
        accepted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    rejection = [
        event
        for event in events
        if event["kind"] == "prepare-character-draft-rejected"
        and event["payload"].get("reason") == "stat-standard-not-met"
    ][0]

    assert rejected["params"]["message"]
    assert "Nerve" in rejected["params"]["message"]
    assert "-1" in rejected["params"]["message"]
    assert "0" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert accepted["params"]["message"]
    assert_player_facing_prepare_message(accepted["params"]["message"])
    assert job["checkpoint"]["step"] == "character-confirmation"
    assert job["checkpoint"]["pendingCharacterDrafts"]["200"]["stats"] == {"nerve": 0}
    assert rejection["payload"]["statIssues"] == [
        {"statId": "nerve", "label": "Nerve", "value": -1, "minRank": 0}
    ]


def test_napcat_prepare_job_rejects_character_draft_before_casting_selection(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(860, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(861, 200, "/trpg character Lin | Too early."))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "lobby"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert "先完成演绎选择" in rejected["params"]["message"]
    assert events[-1]["kind"] == "prepare-character-draft-rejected"
    assert events[-1]["payload"]["reason"] == "casting-not-selected"


def test_napcat_prepare_job_confirms_character_draft_for_session_binding(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(870, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(871, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                872,
                200,
                "/trpg character Lin | A careful archivist who keeps the sealed-wing keys.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(873, 200, "/trpg confirm character"))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    character = job["checkpoint"]["confirmedCharacters"][0]
    selected_casting = job["checkpoint"]["selectedCasting"][0]

    assert job["checkpoint"]["step"] == "difficulty-selection"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert character["id"].startswith("pc_")
    assert character["name"] == "Lin"
    assert character["castingOptionRef"] == "keeper"
    assert character["stats"] == {}
    assert character["preferences"] == "A careful archivist who keeps the sealed-wing keys."
    assert selected_casting == {
        "castingOptionRef": "keeper",
        "pcId": character["id"],
    }
    assert "Lin" in confirmed["params"]["message"]
    assert_player_facing_prepare_message(confirmed["params"]["message"])
    assert events[-1]["kind"] == "prepare-character-confirmed"
    assert events[-1]["payload"]["character"]["id"] == character["id"]


def test_napcat_prepare_job_confirms_character_draft_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(874, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(875, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                876,
                200,
                "My character is Lin, a careful archivist who keeps the sealed-wing keys.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(877, 200, "Yes, that is right."))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    character = job["checkpoint"]["confirmedCharacters"][0]

    assert job["checkpoint"]["step"] == "difficulty-selection"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert character["name"] == "Lin"
    assert character["castingOptionRef"] == "keeper"
    assert "Lin" in confirmed["params"]["message"]
    assert events[-1]["kind"] == "prepare-character-confirmed"
    assert events[-1]["payload"]["sourceText"] == "Yes, that is right."


def test_napcat_prepare_job_confirms_character_and_selects_difficulty_from_one_message(
    tmp_path,
):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8771, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(8772, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                8773,
                200,
                "My character is Lin, a careful archivist who keeps the sealed-wing keys.",
            )
        )
        websocket.receive_json()
        player_text = "Yes, that is right. I vote for hard."
        websocket.send_json(group_message(8774, 200, player_text))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    character = job["checkpoint"]["confirmedCharacters"][0]

    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert character["name"] == "Lin"
    assert character["castingOptionRef"] == "keeper"
    assert job["checkpoint"]["selectedDifficulty"] == "hard"
    assert_player_facing_prepare_message(selected["params"]["message"])
    assert "hard" in selected["params"]["message"]
    assert events[-2]["kind"] == "prepare-character-confirmed"
    assert events[-2]["payload"]["sourceText"] == player_text
    assert events[-1]["kind"] == "prepare-difficulty-selected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "hard"
    assert events[-1]["payload"]["sourceText"] == player_text


def test_napcat_prepare_job_confirms_character_selects_difficulty_and_optional_rules_from_one_message(
    tmp_path,
):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8775, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(8776, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                8777,
                200,
                "My character is Lin, a careful archivist who keeps the sealed-wing keys.",
            )
        )
        websocket.receive_json()
        player_text = "Yes, that is right. I vote for hard and want the scar-clock rule."
        websocket.send_json(group_message(8778, 200, player_text))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    character = job["checkpoint"]["confirmedCharacters"][0]

    assert job["checkpoint"]["step"] == "safety-setup"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert character["name"] == "Lin"
    assert job["checkpoint"]["selectedDifficulty"] == "hard"
    assert job["checkpoint"]["selectedOptionalRules"] == ["scar-clock"]
    assert_player_facing_prepare_message(selected["params"]["message"])
    assert "scar-clock" in selected["params"]["message"]
    assert events[-3]["kind"] == "prepare-character-confirmed"
    assert events[-3]["payload"]["sourceText"] == player_text
    assert events[-2]["kind"] == "prepare-difficulty-selected"
    assert events[-2]["payload"]["sourceText"] == player_text
    assert events[-1]["kind"] == "prepare-optional-rules-selected"
    assert events[-1]["payload"]["optionalRuleRefs"] == ["scar-clock"]
    assert events[-1]["payload"]["sourceText"] == player_text


def test_napcat_prepare_job_selects_optional_rules_and_records_safety_from_one_message(
    tmp_path,
):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(
            app,
            websocket,
            scenario_bundle_id,
        )
        player_text = (
            "Let's use Scar Clock for pressure. "
            "Stop signal is pause; lines are eye injury; veils are romance."
        )
        websocket.send_json(group_message(8779, 200, player_text))
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["selectedOptionalRules"] == ["scar-clock"]
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
    }
    assert_player_facing_prepare_message(recorded["params"]["message"])
    assert "pause" in recorded["params"]["message"]
    assert events[-2]["kind"] == "prepare-optional-rules-selected"
    assert events[-2]["payload"]["optionalRuleRefs"] == ["scar-clock"]
    assert events[-2]["payload"]["sourceText"] == player_text
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
    }
    assert events[-1]["payload"]["sourceText"] == player_text


def test_napcat_prepare_job_chains_confirmation_choices_and_safety_from_one_message(
    tmp_path,
):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(8781, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(8782, 200, "I want to be the Keeper."))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                8783,
                200,
                "My character is Lin, a careful archivist who keeps the sealed-wing keys.",
            )
        )
        websocket.receive_json()
        player_text = (
            "Yes, that is right. I vote for hard and want the scar-clock rule. "
            "Stop signal is pause; lines are eye injury; veils are romance."
        )
        websocket.send_json(group_message(8784, 200, player_text))
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "table-confirmation"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert job["checkpoint"]["confirmedCharacters"][0]["name"] == "Lin"
    assert job["checkpoint"]["selectedDifficulty"] == "hard"
    assert job["checkpoint"]["selectedOptionalRules"] == ["scar-clock"]
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
    }
    assert_player_facing_prepare_message(recorded["params"]["message"])
    assert "pause" in recorded["params"]["message"]
    assert [event["kind"] for event in events[-4:]] == [
        "prepare-character-confirmed",
        "prepare-difficulty-selected",
        "prepare-optional-rules-selected",
        "prepare-safety-recorded",
    ]
    for event in events[-4:]:
        assert event["payload"]["sourceText"] == player_text


def test_napcat_prepare_job_confirms_character_draft_from_chinese_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(878, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(879, 200, "我想选 keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                880,
                200,
                "我的角色叫林，是一个保管旧钥匙的谨慎档案员。",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(881, 200, "对，就这样。"))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    character = job["checkpoint"]["confirmedCharacters"][0]

    assert job["checkpoint"]["step"] == "difficulty-selection"
    assert "pendingCharacterDrafts" not in job["checkpoint"]
    assert character["name"] == "林"
    assert character["castingOptionRef"] == "keeper"
    assert "林" in confirmed["params"]["message"]
    assert events[-1]["kind"] == "prepare-character-confirmed"
    assert events[-1]["payload"]["sourceText"] == "对，就这样。"


def test_napcat_prepare_job_allows_second_player_character_before_difficulty(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(875, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(876, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(group_message(877, 200, "/trpg character Lin | Keeper of old keys."))
        websocket.receive_json()
        websocket.send_json(group_message(878, 200, "/trpg confirm character"))
        websocket.receive_json()

        websocket.send_json(group_message(879, 201, "/trpg choose heir"))
        second_selected = websocket.receive_json()
        websocket.send_json(group_message(880, 201, "/trpg character Mara | Heir to the sealed wing."))
        websocket.receive_json()
        websocket.send_json(group_message(881, 201, "/trpg confirm character"))
        second_confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    checkpoint = job["checkpoint"]
    characters = checkpoint["confirmedCharacters"]
    selected_casting = checkpoint["selectedCasting"]

    assert checkpoint["step"] == "difficulty-selection"
    assert checkpoint["prepareSeatBindings"] == {"200": "s1", "201": "s2"}
    assert checkpoint["seats"] == [
        {"seatId": "s1", "pcId": characters[0]["id"]},
        {"seatId": "s2", "pcId": characters[1]["id"]},
    ]
    assert [character["name"] for character in characters] == ["Lin", "Mara"]
    assert selected_casting == [
        {"castingOptionRef": "keeper", "pcId": characters[0]["id"]},
        {"castingOptionRef": "heir", "pcId": characters[1]["id"]},
    ]
    assert_player_facing_prepare_message(second_selected["params"]["message"])
    assert "heir" in second_selected["params"]["message"]
    assert_player_facing_prepare_message(second_confirmed["params"]["message"])


def test_napcat_prepare_multiplayer_characters_are_packaged_in_session(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(883, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(884, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(group_message(885, 200, "/trpg character Lin | Keeper of old keys."))
        websocket.receive_json()
        websocket.send_json(group_message(886, 200, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(887, 201, "/trpg choose heir"))
        websocket.receive_json()
        websocket.send_json(group_message(888, 201, "/trpg character Mara | Heir to the sealed wing."))
        websocket.receive_json()
        websocket.send_json(group_message(889, 201, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(890, 200, "/trpg difficulty hard"))
        websocket.receive_json()
        websocket.send_json(group_message(891, 200, "/trpg optional scar-clock"))
        websocket.receive_json()
        websocket.send_json(group_message(892, 200, "/trpg safety stop=pause; lines=eye injury; veils=romance"))
        websocket.receive_json()
        websocket.send_json(group_message(893, 200, "/trpg confirm table"))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prepared_bundle_id = job["outputArtifactIds"][0]
    artifact = client.get(f"/artifacts/{prepared_bundle_id}").json()
    context = load_prepared_bundle_context(Path(artifact["path"]))
    characters = context.session["playerCharacters"]

    assert [character["name"] for character in characters] == ["Lin", "Mara"]
    assert context.session["selectedCasting"] == [
        {"castingOptionRef": "keeper", "pcId": characters[0]["id"]},
        {"castingOptionRef": "heir", "pcId": characters[1]["id"]},
    ]
    assert context.session["seats"] == [
        {"seatId": "s1", "pcId": characters[0]["id"]},
        {"seatId": "s2", "pcId": characters[1]["id"]},
    ]
    assert context.run_state["party"] == [
        {**characters[0], "seatId": "s1"},
        {**characters[1], "seatId": "s2"},
    ]


def test_napcat_prepare_packs_secret_objectives_by_seat(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_secret_objectives=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(1083, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(1084, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(group_message(1085, 200, "/trpg character Lin | Keeper of old keys."))
        websocket.receive_json()
        websocket.send_json(group_message(1086, 200, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(1087, 201, "/trpg choose heir"))
        websocket.receive_json()
        websocket.send_json(group_message(1088, 201, "/trpg character Mara | Heir to the sealed wing."))
        websocket.receive_json()
        websocket.send_json(group_message(1089, 201, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(1090, 200, "/trpg difficulty hard"))
        websocket.receive_json()
        websocket.send_json(group_message(1091, 200, "/trpg optional scar-clock"))
        websocket.receive_json()
        websocket.send_json(group_message(1092, 200, "/trpg safety stop=pause; lines=eye injury; veils=romance"))
        websocket.receive_json()
        websocket.send_json(group_message(1093, 200, "/trpg confirm table"))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prepared_bundle_id = job["outputArtifactIds"][0]
    artifact = client.get(f"/artifacts/{prepared_bundle_id}").json()
    context = load_prepared_bundle_context(Path(artifact["path"]))
    characters = context.session["playerCharacters"]

    assert context.session["seats"] == [
        {
            "seatId": "s1",
            "pcId": characters[0]["id"],
            "secretObjective": {
                "goal": "Keep the sealed wing closed until dawn.",
                "hiddenRole": "last keyholder",
                "winsIf": "No one opens the sealed wing before dawn.",
            },
        },
        {
            "seatId": "s2",
            "pcId": characters[1]["id"],
            "secretObjective": {
                "goal": "Open the sealed wing and recover the family ledger.",
                "hiddenRole": "dispossessed heir",
                "winsIf": "The family ledger leaves the observatory with you.",
            },
        },
    ]
    secret_entities = context.run_state["worldState"]["overlay"]["secretObjectives"]
    assert secret_entities == [
        {
            "seatId": "s1",
            "pcId": characters[0]["id"],
            "audience": [characters[0]["id"]],
            "secretObjective": context.session["seats"][0]["secretObjective"],
        },
        {
            "seatId": "s2",
            "pcId": characters[1]["id"],
            "audience": [characters[1]["id"]],
            "secretObjective": context.session["seats"][1]["secretObjective"],
        },
    ]


def test_napcat_run_start_preserves_prepare_qq_seat_bindings(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(894, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(895, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(group_message(896, 200, "/trpg character Lin | Keeper of old keys."))
        websocket.receive_json()
        websocket.send_json(group_message(897, 200, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(898, 201, "/trpg choose heir"))
        websocket.receive_json()
        websocket.send_json(group_message(899, 201, "/trpg character Mara | Heir to the sealed wing."))
        websocket.receive_json()
        websocket.send_json(group_message(1000, 201, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(1001, 200, "/trpg difficulty hard"))
        websocket.receive_json()
        websocket.send_json(group_message(1002, 200, "/trpg optional scar-clock"))
        websocket.receive_json()
        websocket.send_json(group_message(1003, 200, "/trpg safety stop=pause; lines=eye injury; veils=romance"))
        websocket.receive_json()
        websocket.send_json(group_message(1004, 200, "/trpg confirm table"))
        websocket.receive_json()
        prepared_bundle_id = client.get(f"/jobs/{job_id}").json()["outputArtifactIds"][0]

        websocket.send_json(group_message(1005, 200, f"/enter world {prepared_bundle_id}"))
        websocket.receive_json()
        websocket.send_json(group_message(1006, 201, "/join"))
        joined_second = websocket.receive_json()
        websocket.send_json(private_message(1007, 201, "I hide the family signet."))
        private_recorded = websocket.receive_json()

    binding = client.get("/adapters/napcat/bindings").json()["items"][0]
    runtime_seat = app.state.floor_runtime.seats.binding_for_user(binding["tableId"], "201")

    assert "s2" in joined_second["params"]["message"]
    assert private_recorded == {"ok": True, "kind": "message"}
    assert runtime_seat is not None
    assert runtime_seat.seat_key == "s2"
    assert app.state.floor_runtime.messages["1007"].seat_key == "s2"


def test_napcat_prepare_allows_second_private_safety_before_table_confirmation(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(1008, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(1009, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(group_message(1010, 200, "/trpg character Lin | Keeper of old keys."))
        websocket.receive_json()
        websocket.send_json(group_message(1011, 200, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(1012, 201, "/trpg choose heir"))
        websocket.receive_json()
        websocket.send_json(group_message(1013, 201, "/trpg character Mara | Heir to the sealed wing."))
        websocket.receive_json()
        websocket.send_json(group_message(1014, 201, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(1015, 200, "/trpg difficulty hard"))
        websocket.receive_json()
        websocket.send_json(group_message(1016, 200, "/trpg optional scar-clock"))
        websocket.receive_json()

        websocket.send_json(
            private_message(
                1017,
                200,
                "Stop signal is pause; lines are eye injury; veils are romance.",
            )
        )
        websocket.receive_json()
        websocket.send_json(
            private_message(
                1018,
                201,
                "Stop signal is pause; lines are family harm; veils are betrayal.",
            )
        )
        second_recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert second_recorded["action"] == "send_private_msg"
    assert second_recorded["params"]["user_id"] == 201
    assert "family harm" not in second_recorded["params"]["message"]
    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury", "family harm"],
        "veils": ["romance", "betrayal"],
        "perPlayer": [
            {
                "seat": "s1",
                "lines": ["eye injury"],
                "veils": ["romance"],
            },
            {
                "seat": "s2",
                "lines": ["family harm"],
                "veils": ["betrayal"],
            },
        ],
    }


def test_napcat_prepare_private_note_acknowledgement_is_readable_chinese(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id)
        websocket.send_json(private_message(1019, 200, "I am not ready to lock safety yet."))
        private_recorded = websocket.receive_json()

    assert private_recorded["action"] == "send_private_msg"
    assert private_recorded["params"]["user_id"] == 200
    assert_player_facing_prepare_message(private_recorded["params"]["message"])
    assert private_recorded["params"]["message"] == "已记录到当前准备流程。"


def test_napcat_prepare_uses_model_for_private_safety_before_table_confirmation(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(
        json.dumps(
            {
                "stopSignal": "pause",
                "lines": ["family harm"],
                "veils": ["betrayal"],
            }
        )
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(10180, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(10181, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(group_message(10182, 200, "/trpg character Lin | Keeper of old keys."))
        websocket.receive_json()
        websocket.send_json(group_message(10183, 200, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(10184, 201, "/trpg choose heir"))
        websocket.receive_json()
        websocket.send_json(group_message(10185, 201, "/trpg character Mara | Heir to the sealed wing."))
        websocket.receive_json()
        websocket.send_json(group_message(10186, 201, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(10187, 200, "/trpg difficulty hard"))
        websocket.receive_json()
        websocket.send_json(group_message(10188, 200, "/trpg optional scar-clock"))
        websocket.receive_json()
        websocket.send_json(private_message(10189, 200, "/trpg safety stop=pause; lines=eye injury; veils=romance"))
        websocket.receive_json()

        app.state.floor_runtime.group_job_manager.prepare_safety_runner.provider = provider
        player_text = "For me, family harm is out and betrayal should fade away."
        websocket.send_json(private_message(10190, 201, player_text))
        second_recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert provider.requests[0].metadata["source"] == "napcat-private"
    assert player_text in provider.requests[0].messages[1]["content"]
    assert second_recorded["action"] == "send_private_msg"
    assert second_recorded["params"]["user_id"] == 201
    assert "family harm" not in second_recorded["params"]["message"]
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury", "family harm"],
        "veils": ["romance", "betrayal"],
        "perPlayer": [
            {"seat": "s1", "lines": ["eye injury"], "veils": ["romance"]},
            {"seat": "s2", "lines": ["family harm"], "veils": ["betrayal"]},
        ],
    }
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["sourceText"] == player_text
    assert events[-1]["payload"]["seatKey"] == "s2"


def test_napcat_prepare_job_rejects_character_confirmation_without_draft(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(880, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(881, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(group_message(882, 200, "/trpg confirm character"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "character-creation"
    assert "confirmedCharacters" not in job["checkpoint"]
    assert "等待" in rejected["params"]["message"]
    assert events[-1]["kind"] == "prepare-character-confirm-rejected"
    assert events[-1]["payload"]["reason"] == "no-pending-character-draft"


def test_napcat_prepare_job_selects_difficulty_from_scenario_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_difficulty_selection(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(910, 200, "/trpg difficulty hard"))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert job["checkpoint"]["selectedDifficulty"] == "hard"
    assert "hard" in selected["params"]["message"]
    assert_player_facing_prepare_message(selected["params"]["message"])
    assert events[-1]["kind"] == "prepare-difficulty-selected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "hard"


def test_napcat_prepare_job_selects_difficulty_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_difficulty_selection(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(915, 200, "I vote for hard."))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert job["checkpoint"]["selectedDifficulty"] == "hard"
    assert "hard" in selected["params"]["message"]
    assert events[-1]["kind"] == "prepare-difficulty-selected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "hard"
    assert events[-1]["payload"]["sourceText"] == "I vote for hard."


def test_napcat_prepare_job_uses_model_for_casting_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(json.dumps({"selectedIds": ["keeper"]}))
    app.state.floor_runtime.group_job_manager.prepare_menu_selection_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(3170, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        player_text = "I want to play the person responsible for the sealed wing."
        websocket.send_json(group_message(3171, 200, player_text))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert provider.requests[0].metadata["optionKey"] == "castingOptions"
    assert player_text in provider.requests[0].messages[1]["content"]
    assert job["checkpoint"]["step"] == "character-creation"
    assert job["checkpoint"]["selectedCasting"]["castingOptionRef"] == "keeper"
    assert events[-1]["kind"] == "prepare-casting-selected"
    assert events[-1]["payload"]["sourceText"] == player_text
    assert "keeper" in selected["params"]["message"]


def test_napcat_prepare_job_enters_character_creation_from_table_standard_without_casting_menu(
    tmp_path,
):
    app = make_app(tmp_path)
    bundle = write_table_character_standard_scenario_bundle(
        tmp_path / "open-table.scenario-bundle.zip"
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(
        json.dumps(
            {
                "name": "Mira",
                "summary": "A guild cartographer with a family debt in the frontier city.",
                "stats": {"grit": 2},
                "requirementSatisfaction": {
                    "frontier-city-reason": "Has a concrete reason to enter the frontier city."
                },
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_character_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(3176, 200, f"/prepare world {scenario_bundle_id}"))
        lobby_message = websocket.receive_json()
        job_id = active_prepare_job_id(app)
        player_text = (
            "I want to make a guild cartographer whose family debt pulls her into the city."
        )
        websocket.send_json(group_message(3177, 200, player_text))
        drafted = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    static_prompt = provider.requests[0].messages[1]["content"]
    dynamic_prompt = provider.requests[0].messages[2]["content"]

    assert "table-self-build" not in lobby_message["params"]["message"]
    assert "入场角色" in lobby_message["params"]["message"]
    assert job["checkpoint"]["step"] == "character-confirmation"
    assert job["checkpoint"]["selectedCasting"]["castingOptionRef"] == "table-self-build"
    assert job["checkpoint"]["pendingCharacterDrafts"]["200"]["name"] == "Mira"
    assert provider.requests[0].purpose == "prepare-character"
    assert player_text in dynamic_prompt
    assert "Must have a concrete reason to enter the frontier city." in static_prompt
    assert events[-2]["kind"] == "prepare-casting-selected"
    assert events[-2]["payload"]["sourceText"] == player_text
    assert events[-1]["kind"] == "prepare-character-draft-submitted"
    assert "Mira" in drafted["params"]["message"]


def test_napcat_prepare_toolkit_generator_records_table_gen_setup(tmp_path):
    app = make_app(tmp_path)
    scenario_bundle_id = add_bundle_artifact_record(
        app,
        write_toolkit_generator_scenario_bundle(
            tmp_path / "road-song.scenario-bundle.zip",
        ),
        "scenario-bundle",
    )
    client = TestClient(app)
    setup_text = (
        "Tone: hopeful ruins; "
        "Need: a song for a bridge town; "
        "Relationship: Mira owes Sol a road song; "
        "Initial world: a floating market under a broken moon; "
        "Facilitator: rotate every scene."
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(3180, 200, f"/prepare world {scenario_bundle_id}"))
        lobby_message = websocket.receive_json()
        job_id = active_prepare_job_id(app)

        websocket.send_json(group_message(3181, 200, setup_text))
        setup_recorded = websocket.receive_json()

        websocket.send_json(
            group_message(
                3182,
                200,
                "Stop signal is pause; lines are body horror; veils are romance.",
            )
        )
        safety_recorded = websocket.receive_json()

        websocket.send_json(group_message(3183, 200, "ready to start"))
        completed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    artifact = client.get(f"/artifacts/{job['outputArtifactIds'][0]}").json()
    context = load_prepared_bundle_context(Path(artifact["path"]))
    table_gen_setup = context.session["tableGenSetup"]

    assert_player_facing_prepare_message(lobby_message["params"]["message"])
    assert_player_facing_prepare_message(setup_recorded["params"]["message"])
    assert_player_facing_prepare_message(safety_recorded["params"]["message"])
    assert_player_facing_prepare_completion_message(completed["params"]["message"])
    assert "What emotional weather should the road carry?" in lobby_message["params"]["message"]
    assert job["status"] == "completed"
    assert "selectedCasting" not in context.session
    assert "playerCharacters" not in context.session
    assert "selectedDifficulty" not in context.session
    assert "selectedOptionalRules" not in context.session
    assert table_gen_setup == {
        "toneAnswers": {
            "tone": "hopeful ruins",
            "need": "a song for a bridge town",
        },
        "relationshipSeeds": ["Mira owes Sol a road song"],
        "initialWorld": {"summary": "a floating market under a broken moon"},
        "facilitatorAssignment": "rotate every scene.",
    }
    assert context.session["safety"] == {
        "stopSignal": "pause",
        "lines": ["body horror"],
        "veils": ["romance"],
    }
    assert context.run_state["party"] == []
    assert context.run_state["worldState"]["overlay"]["tableGenSetup"] == table_gen_setup
    assert context.run_state["worldState"]["overlay"]["initialWorld"] == {
        "summary": "a floating market under a broken moon"
    }


def test_napcat_prepare_job_keeps_build_declared_self_build_standards_in_model_context(
    tmp_path,
):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_character_mapping_context=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(json.dumps({"selectedIds": ["keeper"]}))
    app.state.floor_runtime.group_job_manager.prepare_menu_selection_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(3174, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        player_text = (
            "I want to make a local clockmaker who knows the sealed wing machinery."
        )
        websocket.send_json(group_message(3175, 200, player_text))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prompt = provider.requests[0].messages[1]["content"]

    assert provider.requests[0].metadata["optionKey"] == "castingOptions"
    assert player_text in prompt
    assert "characterCreation" in prompt
    assert "Must be a local with a reason to enter the sealed wing." in prompt
    assert "starter:archivist" in prompt
    assert job["checkpoint"]["step"] == "character-creation"
    assert job["checkpoint"]["selectedCasting"]["castingOptionRef"] == "keeper"
    assert "keeper" in selected["params"]["message"]


def test_napcat_prepare_job_rejects_model_detected_casting_outside_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(
        json.dumps({"outsideMenuRequest": True, "requestedText": "play a ghost child"})
    )
    app.state.floor_runtime.group_job_manager.prepare_menu_selection_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(3172, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        player_text = "I want to play a ghost, not one of these listed people."
        websocket.send_json(group_message(3173, 200, player_text))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert provider.requests[0].metadata["optionKey"] == "castingOptions"
    assert player_text in provider.requests[0].messages[1]["content"]
    assert job["checkpoint"]["step"] == "lobby"
    assert "selectedCasting" not in job["checkpoint"]
    assert "play a ghost child" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert events[-1]["kind"] == "prepare-casting-rejected"
    assert events[-1]["payload"]["castingOptionRef"] == "play a ghost child"
    assert events[-1]["payload"]["sourceText"] == player_text
    assert events[-1]["payload"]["reason"] == "outside-menu-request"


def test_napcat_prepare_job_uses_model_for_difficulty_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(json.dumps({"selectedIds": ["hard"]}))
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_difficulty_selection(app, websocket, scenario_bundle_id)
        app.state.floor_runtime.group_job_manager.prepare_menu_selection_runner.provider = provider
        player_text = "Can we make the table more tense without changing the premise?"
        websocket.send_json(group_message(916, 200, player_text))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert provider.requests[0].purpose == "prepare-menu-selection"
    assert provider.requests[0].metadata["optionKey"] == "difficultyPresets"
    assert player_text in provider.requests[0].messages[1]["content"]
    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert job["checkpoint"]["selectedDifficulty"] == "hard"
    assert events[-1]["kind"] == "prepare-difficulty-selected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "hard"
    assert events[-1]["payload"]["sourceText"] == player_text
    assert "hard" in selected["params"]["message"]


def test_napcat_prepare_job_rejects_model_detected_difficulty_outside_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(
        json.dumps({"outsideMenuRequest": True, "requestedText": "nightmare"})
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_difficulty_selection(app, websocket, scenario_bundle_id)
        app.state.floor_runtime.group_job_manager.prepare_menu_selection_runner.provider = provider
        player_text = "Can we use a nightmare mode beyond the listed difficulty?"
        websocket.send_json(group_message(917, 200, player_text))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert provider.requests[0].metadata["optionKey"] == "difficultyPresets"
    assert job["checkpoint"]["step"] == "difficulty-selection"
    assert "selectedDifficulty" not in job["checkpoint"]
    assert "nightmare" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert events[-1]["kind"] == "prepare-difficulty-rejected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "nightmare"
    assert events[-1]["payload"]["sourceText"] == player_text
    assert events[-1]["payload"]["reason"] == "outside-menu-request"


def test_napcat_prepare_job_uses_model_for_empty_optional_rules_selection(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(json.dumps({"selectedIds": []}))
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(app, websocket, scenario_bundle_id)
        app.state.floor_runtime.group_job_manager.prepare_menu_selection_runner.provider = provider
        player_text = "Let's keep the rules plain and avoid extra pressure tools."
        websocket.send_json(group_message(3180, 200, player_text))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert provider.requests[0].metadata["optionKey"] == "optionalRules"
    assert provider.requests[0].metadata["mode"] == "multi"
    assert player_text in provider.requests[0].messages[1]["content"]
    assert job["checkpoint"]["step"] == "safety-setup"
    assert job["checkpoint"]["selectedOptionalRules"] == []
    assert events[-1]["kind"] == "prepare-optional-rules-selected"
    assert events[-1]["payload"]["optionalRuleRefs"] == []
    assert events[-1]["payload"]["sourceText"] == player_text
    assert_player_facing_prepare_message(selected["params"]["message"])


def test_napcat_prepare_job_rejects_model_detected_optional_rule_outside_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(
        json.dumps({"outsideMenuRequest": True, "requestedText": "doom-clock"})
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(app, websocket, scenario_bundle_id)
        app.state.floor_runtime.group_job_manager.prepare_menu_selection_runner.provider = provider
        player_text = "Can we add a doom clock rule for this table?"
        websocket.send_json(group_message(3181, 200, player_text))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert provider.requests[0].metadata["optionKey"] == "optionalRules"
    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert "selectedOptionalRules" not in job["checkpoint"]
    assert "doom-clock" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert events[-1]["kind"] == "prepare-optional-rules-rejected"
    assert events[-1]["payload"]["optionalRuleRefs"] == ["doom-clock"]
    assert events[-1]["payload"]["sourceText"] == player_text
    assert events[-1]["payload"]["reason"] == "outside-menu-request"


def test_napcat_prepare_job_rejects_difficulty_outside_scenario_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_difficulty_selection(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(920, 200, "/trpg difficulty nightmare"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "difficulty-selection"
    assert "selectedDifficulty" not in job["checkpoint"]
    assert "nightmare" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert events[-1]["kind"] == "prepare-difficulty-rejected"
    assert events[-1]["payload"]["difficultyPresetRef"] == "nightmare"


def test_napcat_prepare_job_selects_optional_rule_from_scenario_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(930, 200, "/trpg optional scar-clock"))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "safety-setup"
    assert job["checkpoint"]["selectedOptionalRules"] == ["scar-clock"]
    assert "scar-clock" in selected["params"]["message"]
    assert_player_facing_prepare_message(selected["params"]["message"])
    assert events[-1]["kind"] == "prepare-optional-rules-selected"
    assert events[-1]["payload"]["optionalRuleRefs"] == ["scar-clock"]


def test_napcat_prepare_job_selects_optional_rule_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(940, 200, "Let's use Scar Clock for pressure."))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "safety-setup"
    assert job["checkpoint"]["selectedOptionalRules"] == ["scar-clock"]
    assert events[-1]["kind"] == "prepare-optional-rules-selected"
    assert events[-1]["payload"]["optionalRuleRefs"] == ["scar-clock"]
    assert events[-1]["payload"]["sourceText"] == "Let's use Scar Clock for pressure."
    assert "scar-clock" in selected["params"]["message"]


def test_napcat_prepare_job_selects_no_optional_rules_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(941, 200, "先不加可选规则，保持干净一点。"))
        selected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "safety-setup"
    assert job["checkpoint"]["selectedOptionalRules"] == []
    assert events[-1]["kind"] == "prepare-optional-rules-selected"
    assert events[-1]["payload"]["optionalRuleRefs"] == []
    assert events[-1]["payload"]["sourceText"] == "先不加可选规则，保持干净一点。"
    assert_player_facing_prepare_message(selected["params"]["message"])


def test_napcat_prepare_job_rejects_optional_rule_outside_scenario_menu(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_optional_rules_selection(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(950, 200, "/trpg optional doom-clock"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "optional-rules-selection"
    assert "selectedOptionalRules" not in job["checkpoint"]
    assert "doom-clock" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert events[-1]["kind"] == "prepare-optional-rules-rejected"
    assert events[-1]["payload"]["optionalRuleRefs"] == ["doom-clock"]


def test_napcat_prepare_job_records_public_safety_from_command(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id)
        websocket.send_json(
            group_message(
                960,
                200,
                "/trpg safety stop=pause; lines=eye injury, animal harm; veils=romance",
            )
        )
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury", "animal harm"],
        "veils": ["romance"],
    }
    assert_player_facing_prepare_message(recorded["params"]["message"])
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["safety"]["stopSignal"] == "pause"


def test_napcat_prepare_job_records_public_safety_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id)
        websocket.send_json(
            group_message(
                970,
                200,
                "Stop signal is pause; lines are eye injury; veils are romance.",
            )
        )
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
    }
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["sourceText"] == (
        "Stop signal is pause; lines are eye injury; veils are romance."
    )
    assert_player_facing_prepare_message(recorded["params"]["message"])


def test_napcat_prepare_job_uses_model_for_public_safety_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    provider = RecordingProvider(
        json.dumps(
            {
                "stopSignal": "pause",
                "lines": ["eye injury", "real-world self harm"],
                "veils": ["romance"],
            }
        )
    )
    app.state.floor_runtime.group_job_manager.prepare_safety_runner.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id)
        player_text = (
            "Let's use pause if anyone needs to stop. I do not want eye injuries "
            "or real-world self harm, and romance should fade out."
        )
        websocket.send_json(group_message(9701, 200, player_text))
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert provider.requests[0].purpose == "prepare-safety"
    assert player_text in provider.requests[0].messages[1]["content"]
    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury", "real-world self harm"],
        "veils": ["romance"],
    }
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["sourceText"] == player_text
    assert_player_facing_prepare_message(recorded["params"]["message"])


def test_napcat_prepare_job_records_public_safety_from_chinese_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id)
        websocket.send_json(
            group_message(
                971,
                200,
                "安全信号用 pause，底线是 eye injury，淡出 romance。",
            )
        )
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
    }
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["sourceText"] == "安全信号用 pause，底线是 eye injury，淡出 romance。"
    assert_player_facing_prepare_message(recorded["params"]["message"])


def test_napcat_prepare_job_records_private_safety_without_group_leak(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id)
        websocket.send_json(
            private_message(
                971,
                200,
                "Stop signal is pause; lines are eye injury; veils are romance.",
            )
        )
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert recorded["action"] == "send_private_msg"
    assert recorded["params"]["user_id"] == 200
    assert_player_facing_prepare_message(recorded["params"]["message"])
    assert "eye injury" not in recorded["params"]["message"]
    assert "romance" not in recorded["params"]["message"]

    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["checkpoint"]["prepareSeatBindings"] == {"200": "s1"}
    assert job["checkpoint"]["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
        "perPlayer": [
            {
                "seat": "s1",
                "lines": ["eye injury"],
                "veils": ["romance"],
            }
        ],
    }
    assert events[-1]["kind"] == "prepare-safety-recorded"
    assert events[-1]["payload"]["source"] == "napcat-private"
    assert events[-1]["payload"]["seatKey"] == "s1"
    assert events[-1]["payload"]["sourceText"] == (
        "Stop signal is pause; lines are eye injury; veils are romance."
    )


def test_napcat_prepare_job_confirms_table_and_registers_prepared_bundle(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(980, 200, "/trpg confirm table"))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    prepared_bundle_id = job["outputArtifactIds"][0]
    artifact = client.get(f"/artifacts/{prepared_bundle_id}").json()
    prepared_bundle_path = Path(artifact["path"])

    assert job["status"] == "completed"
    assert job["checkpoint"]["step"] == "completed"
    assert job["result"]["preparedBundleArtifactId"] == prepared_bundle_id
    assert artifact["kind"] == "prepared-bundle"
    assert artifact["bundleStatus"] == "valid"
    assert prepared_bundle_path.exists()
    assert prepared_bundle_path.name == "observatory.prepared-bundle.zip"
    assert_player_facing_prepare_completion_message(confirmed["params"]["message"])
    assert f"/enter world {prepared_bundle_id}" in confirmed["params"]["message"]

    context = load_prepared_bundle_context(prepared_bundle_path)
    assert context.manifest["bundleType"] == "prepared"
    assert context.manifest["producedBy"] == "prepare"
    assert context.manifest["handoffTo"] == "run"
    assert context.manifest["primary"] == {
        "role": "session",
        "file": "observatory.session.json",
    }
    assert context.manifest["carriedScenario"] == {"file": "observatory.scn.json"}
    assert context.manifest["liveSave"] == {"file": "observatory.run.json"}
    assert context.scenario["meta"]["scenarioId"] == "observatory"
    assert context.session["meta"] == {"scenarioId": "observatory", "schemaVersion": "0.1"}
    assert context.session["selectedCasting"] == job["checkpoint"]["selectedCasting"]
    assert context.session["playerCharacters"] == job["checkpoint"]["confirmedCharacters"]
    assert context.session["selectedDifficulty"] == "hard"
    assert context.session["selectedOptionalRules"] == ["scar-clock"]
    assert context.session["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury", "animal harm"],
        "veils": ["romance"],
    }
    assert context.run_state["meta"]["schemaVersion"] == "0.1"
    assert context.run_state["activeScenario"] == {
        "scenarioId": "observatory",
        "scenarioRef": "observatory.scn.json",
        "sessionRef": "observatory.session.json",
    }
    assert context.run_state["party"] == [
        {**context.session["playerCharacters"][0], "seatId": "s1"}
    ]
    assert context.run_state["worldState"] == {"basePins": [], "overlay": {}}
    assert events[-1]["kind"] == "prepare-table-confirmed"
    assert events[-1]["payload"]["preparedBundleArtifactId"] == prepared_bundle_id


def test_napcat_prepare_job_confirms_table_from_chinese_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)
    confirmation_text = "\u53ef\u4ee5\u5f00\u59cb\u4e86"

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(1794, 200, confirmation_text))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["status"] == "completed"
    assert job["checkpoint"]["step"] == "completed"
    assert job["outputArtifactIds"]
    assert_player_facing_prepare_completion_message(confirmed["params"]["message"])
    assert events[-1]["kind"] == "prepare-table-confirmed"
    assert events[-1]["payload"]["sourceText"] == confirmation_text


def test_napcat_prepare_table_runs_engine_validation_before_registering_bundle(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(1795, 200, "/trpg confirm table"))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prepared_bundle_id = job["outputArtifactIds"][0]
    artifact = client.get(f"/artifacts/{prepared_bundle_id}").json()
    log_file = Path(app.state.settings.trpg_skill_source) / "engine-calls.jsonl"
    calls = [
        json.loads(line)
        for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    assert calls[0]["tool"] == "validate"
    assert calls[0]["args"][0].endswith("observatory.session.json")
    assert calls[1]["tool"] == "bundle"
    assert calls[1]["args"] == ["verify", artifact["path"]]
    assert artifact["validationStatus"] == "valid"
    assert artifact["bundleStatus"] == "valid"


def test_napcat_prepare_table_rejects_when_engine_validation_fails(tmp_path):
    app = make_app(tmp_path)
    source_root = Path(app.state.settings.trpg_skill_source)
    log_file = source_root / "engine-calls.jsonl"
    (source_root / "engine" / "validate.py").write_text(
        "import json, sys\n"
        f"open({str(log_file)!r}, 'a', encoding='utf-8').write(json.dumps("
        "{'tool': 'validate', 'args': sys.argv[1:]}, ensure_ascii=False) + '\\n')\n"
        "print('session invalid')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(1796, 200, "/trpg confirm table"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    rejection = [
        event
        for event in events
        if event["kind"] == "prepare-table-confirm-rejected"
        and event["payload"].get("reason") == "prepared-output-validation-failed"
    ][0]

    assert job["status"] == "waiting-for-user"
    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["outputArtifactIds"] == []
    assert "还不能开场" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert rejection["payload"]["validationReport"]["status"] == "invalid"
    assert rejection["payload"]["validationReport"]["checks"][0]["check"] == "validate-session"


def test_napcat_prepare_table_rejects_unreadable_source_with_player_facing_message(tmp_path):
    app = make_app(tmp_path)
    scenario_bundle_id = add_artifact_record(app, "scenario-bundle", bundle_status="valid")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(1797, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        with session_scope(app.state.engine) as session:
            job = get_job(session, job_id)
            update_job_checkpoint(
                session,
                job,
                {
                    **(job.checkpoint or {}),
                    "step": "table-confirmation",
                    "selectedCasting": {"200": "keeper"},
                    "confirmedCharacters": [{"id": "pc_lin", "name": "Lin"}],
                    "selectedDifficulty": "hard",
                    "selectedOptionalRules": [],
                    "safety": {"stopSignal": "pause", "lines": [], "veils": []},
                },
            )

        websocket.send_json(group_message(1798, 200, "/trpg confirm table"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    rejection = [
        event
        for event in events
        if event["kind"] == "prepare-table-confirm-rejected"
        and event["payload"].get("reason") == "missing-source-scenario-bundle"
    ][0]

    assert job["status"] == "waiting-for-user"
    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["outputArtifactIds"] == []
    assert_player_facing_prepare_message(rejected["params"]["message"])
    assert "剧本" in rejected["params"]["message"]
    assert rejection["payload"]["sourceArtifactId"] == scenario_bundle_id


def test_napcat_prepare_job_rejects_table_confirmation_below_party_size_min(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        party_size={"min": 2, "max": 3, "supportsSolo": False},
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(981, 200, "/trpg confirm table"))
        rejected = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]

    assert job["status"] == "waiting-for-user"
    assert job["checkpoint"]["step"] == "table-confirmation"
    assert job["outputArtifactIds"] == []
    assert "2" in rejected["params"]["message"]
    assert "1" in rejected["params"]["message"]
    assert_player_facing_prepare_message(rejected["params"]["message"])
    rejection = [
        event
        for event in events
        if event["kind"] == "prepare-table-confirm-rejected"
        and event["payload"].get("reason") == "party-size-not-met"
    ][0]
    assert rejection["payload"]["partySize"] == {
        "min": 2,
        "max": 3,
        "actual": 1,
    }


def test_napcat_prepare_table_packages_player_entry_context_for_run(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_player_entry_context=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(981, 200, "/trpg confirm table"))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prepared_bundle_id = job["outputArtifactIds"][0]
    artifact = client.get(f"/artifacts/{prepared_bundle_id}").json()
    context = load_prepared_bundle_context(Path(artifact["path"]))

    assert context.session["accessPointsShown"] == [
        {
            "id": "locked-stair",
            "title": "Locked Stair",
            "descriptionSpoilerFree": "A stairwell lock recognizes an old brass key.",
            "appliesToCasting": ["keeper"],
        }
    ]
    assert context.session["strongStartShown"] == [
        {
            "id": "clock-strikes",
            "title": "Clock Strikes",
            "descriptionSpoilerFree": "The table opens as the dome clock strikes thirteen.",
            "appliesToCasting": ["keeper"],
        }
    ]
    assert "statSchema" not in context.session
    assert context.scenario["statSchema"]["dimensions"][0]["id"] == "nerve"


def test_napcat_prepare_maps_character_details_into_session_and_run_party(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(
        tmp_path / "observatory.scenario-bundle.zip",
        include_player_entry_context=True,
        include_character_mapping_context=True,
    )
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(982, 200, f"/prepare world {scenario_bundle_id}"))
        websocket.receive_json()
        job_id = active_prepare_job_id(app)
        websocket.send_json(group_message(983, 200, "/trpg choose keeper"))
        websocket.receive_json()
        websocket.send_json(
            group_message(
                984,
                200,
                (
                    "/trpg character Lin | A careful archivist who keeps the sealed-wing keys. "
                    "Nerve 2. Drive: protect the sealed wing. "
                    "Leverage: old etiquette. Mechanic: starter:archivist."
                ),
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(985, 200, "/trpg confirm character"))
        websocket.receive_json()
        websocket.send_json(group_message(986, 200, "/trpg difficulty hard"))
        websocket.receive_json()
        websocket.send_json(group_message(987, 200, "/trpg optional scar-clock"))
        websocket.receive_json()
        websocket.send_json(group_message(988, 200, "/trpg safety stop=pause"))
        websocket.receive_json()
        websocket.send_json(group_message(989, 200, "/trpg confirm table"))
        websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prepared_bundle_id = job["outputArtifactIds"][0]
    artifact = client.get(f"/artifacts/{prepared_bundle_id}").json()
    context = load_prepared_bundle_context(Path(artifact["path"]))
    character = job["checkpoint"]["confirmedCharacters"][0]
    expected_details = {
        "stats": {"nerve": 2},
        "leverage": ["old etiquette"],
        "drives": {"primary": "protect the sealed wing"},
        "mechanics": [{"contentRef": "starter:archivist", "params": {}}],
    }

    assert character["name"] == "Lin"
    assert character["castingOptionRef"] == "keeper"
    assert character["preferences"].startswith("A careful archivist")
    for field, expected in expected_details.items():
        assert character[field] == expected
    assert context.session["playerCharacters"][0] == character
    assert context.run_state["party"][0] == {**character, "seatId": "s1"}


def test_napcat_prepare_job_confirms_table_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(981, 200, "Everything looks good, let's start."))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    prepared_bundle_id = job["outputArtifactIds"][0]

    assert job["status"] == "completed"
    assert job["result"]["preparedBundleArtifactId"] == prepared_bundle_id
    assert_player_facing_prepare_completion_message(confirmed["params"]["message"])
    assert events[-1]["kind"] == "prepare-table-confirmed"
    assert events[-1]["payload"]["sourceText"] == "Everything looks good, let's start."


def test_napcat_prepare_private_safety_is_packaged_in_session(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_safety_setup(app, websocket, scenario_bundle_id)
        websocket.send_json(
            private_message(
                972,
                200,
                "Stop signal is pause; lines are eye injury; veils are romance.",
            )
        )
        websocket.receive_json()
        websocket.send_json(group_message(973, 200, "/trpg confirm table"))
        confirmed = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()
    prepared_bundle_id = job["outputArtifactIds"][0]
    artifact = client.get(f"/artifacts/{prepared_bundle_id}").json()
    context = load_prepared_bundle_context(Path(artifact["path"]))

    assert_player_facing_prepare_completion_message(confirmed["params"]["message"])
    assert context.session["seats"] == [
        {"seatId": "s1", "pcId": job["checkpoint"]["confirmedCharacters"][0]["id"]}
    ]
    assert context.session["safety"] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
        "perPlayer": [
            {
                "seat": "s1",
                "lines": ["eye injury"],
                "veils": ["romance"],
            }
        ],
    }


def test_napcat_prepare_completion_releases_group_for_run_commands(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(982, 200, "/trpg confirm table"))
        websocket.receive_json()
        prepared_bundle_id = client.get(f"/jobs/{job_id}").json()["outputArtifactIds"][0]

        websocket.send_json(group_message(983, 200, f"/enter world {prepared_bundle_id}"))
        started = receive_group_action(websocket)
        websocket.send_json(group_message(984, 200, "/join"))
        joined = websocket.receive_json()
        websocket.send_json(group_message(985, 200, "I listen at the sealed wing."))
        recorded = websocket.receive_json()

    job = client.get(f"/jobs/{job_id}").json()

    assert job["status"] == "completed"
    assert_player_facing_run_start_message(started["params"]["message"])
    assert joined["action"] == "send_group_msg"
    assert "s1" in joined["params"]["message"]
    assert recorded == {"ok": True, "kind": "message"}
    assert app.state.floor_runtime.messages["985"].text == "I listen at the sealed wing."


def test_napcat_run_start_accepts_artifact_id_inside_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(986, 200, "/trpg confirm table"))
        websocket.receive_json()
        prepared_bundle_id = client.get(f"/jobs/{job_id}").json()["outputArtifactIds"][0]

        websocket.send_json(
            group_message(
                987,
                200,
                f"/enter world 就用这份准备好的包 {prepared_bundle_id} 开场。",
            )
        )
        started = receive_group_action(websocket)

    assert_player_facing_run_start_message(started["params"]["message"])
    assert prepared_bundle_id


def test_napcat_run_start_records_trailing_natural_language_as_first_input(tmp_path):
    app = make_app(tmp_path)
    app.state.floor_runtime.provider = RecordingProvider()
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(9871, 200, "/trpg confirm table"))
        websocket.receive_json()
        prepared_bundle_id = client.get(f"/jobs/{job_id}").json()["outputArtifactIds"][0]

        websocket.send_json(
            group_message(
                9872,
                200,
                f"/enter world {prepared_bundle_id} 我先检查观测镜上的裂纹。",
            )
        )
        started = receive_group_action(websocket)
        websocket.send_json(group_message(9873, 200, "/go"))
        public = receive_group_action(websocket)

    prompt = app.state.floor_runtime.provider.requests[0].messages[2]["content"]
    dynamic_context = json.loads(prompt)
    run_messages = dynamic_context["messages"]

    assert_player_facing_run_start_message(started["params"]["message"])
    assert public["action"] == "send_group_msg"
    assert app.state.floor_runtime.messages["9872:run-start-input"].text == "我先检查观测镜上的裂纹。"
    assert run_messages == [
        {"seat": "s1", "channel": "public", "text": "我先检查观测镜上的裂纹。"}
    ]
    assert "我先检查观测镜上的裂纹。" in prompt
    assert all("/enter world" not in message["text"] for message in run_messages)
    assert all(prepared_bundle_id not in message["text"] for message in run_messages)


def test_napcat_run_start_errors_are_player_facing(tmp_path):
    app = make_app(tmp_path)
    wrong_artifact_id = add_artifact_record(app, "scenario-bundle", bundle_status="valid")
    missing_artifact_id = "art_deadbeef"
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(group_message(98701, 200, "/enter world"))
        missing_id = websocket.receive_json()
        websocket.send_json(group_message(98702, 200, f"/enter world {missing_artifact_id}"))
        not_found = websocket.receive_json()
        websocket.send_json(group_message(98703, 200, f"/enter world {wrong_artifact_id}"))
        wrong_kind = websocket.receive_json()

    for response in (missing_id, not_found, wrong_kind):
        assert response["action"] == "send_group_msg"
        assert_player_facing_run_start_message(response["params"]["message"])

    assert "准备" in missing_id["params"]["message"]
    assert "找不到" in not_found["params"]["message"]
    assert missing_artifact_id in not_found["params"]["message"]
    assert "准备" in wrong_kind["params"]["message"]


def test_napcat_prepare_seat_binding_applies_to_run_group_messages_without_rejoin(tmp_path):
    app = make_app(tmp_path)
    app.state.floor_runtime.provider = RecordingProvider()
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(989, 200, "/trpg confirm table"))
        websocket.receive_json()
        prepared_bundle_id = client.get(f"/jobs/{job_id}").json()["outputArtifactIds"][0]

        websocket.send_json(group_message(990, 200, f"/enter world {prepared_bundle_id}"))
        started = receive_group_action(websocket)
        websocket.send_json(group_message(991, 200, "I listen at the sealed wing."))
        recorded = websocket.receive_json()
        websocket.send_json(group_message(992, 200, "/go"))
        public = websocket.receive_json()

    prompt = app.state.floor_runtime.provider.requests[0].messages[2]["content"]

    assert prepared_bundle_id
    assert started["action"] == "send_group_msg"
    assert recorded == {"ok": True, "kind": "message"}
    assert public["action"] == "send_group_msg"
    assert '"seat":"s1"' in prompt
    assert "I listen at the sealed wing." in prompt


def test_napcat_prepare_completion_does_not_auto_start_run_from_natural_language(tmp_path):
    app = make_app(tmp_path)
    bundle = write_scenario_bundle(tmp_path / "observatory.scenario-bundle.zip")
    scenario_bundle_id = add_bundle_artifact_record(app, bundle, "scenario-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        job_id = advance_prepare_job_to_table_confirmation(app, websocket, scenario_bundle_id)
        websocket.send_json(group_message(986, 200, "/trpg confirm table"))
        confirmed = websocket.receive_json()
        prepared_bundle_id = client.get(f"/jobs/{job_id}").json()["outputArtifactIds"][0]

        websocket.send_json(group_message(987, 200, "开始"))
        started = websocket.receive_json()

    bindings = client.get("/adapters/napcat/bindings").json()["items"]

    assert_player_facing_prepare_completion_message(confirmed["params"]["message"])
    assert f"/enter world {prepared_bundle_id}" in confirmed["params"]["message"]
    assert bindings == []
    assert started == {"ok": True, "kind": "message"}
