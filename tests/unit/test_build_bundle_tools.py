import json
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy import select

from tests.support.packages import write_v2_rule_package as write_support_rule_package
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
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.build_workbench import playability
from trpg_service.build_workbench.playability import canonical_content_hash
from trpg_service.build_workbench.review_units import ReviewLedger
from trpg_service.stage_sessions.build_bundle_registration import BuildArtifactRegistrar
from trpg_service.stage_sessions.build_bundle_tools import StageBuildBundleTools
from trpg_service.stage_sessions.build_bundle_writer import (
    scenario_lobby,
    scenario_player_setup,
)
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord, StageSessionRecord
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


class RecordingBundleBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def verify(self, bundle_path: Path):
        self.calls.append(Path(bundle_path))
        return BridgeResult(self.ok, ["bundle", "verify", str(bundle_path)])


class PassingRulePackageVerificationBridge:
    def __init__(self):
        self.calls = []

    def verify(self, bundle_dir: Path) -> dict:
        self.calls.append(Path(bundle_dir))
        return {
            "ok": True,
            "summary": "Rule examples 1/1, content examples 1/1.",
            "examples": [{"desc": "draft smoke", "passed": True}],
            "contentExamples": [{"desc": "content smoke", "passed": True}],
            "errors": [],
        }


class FailingRulePackageVerificationBridge:
    def __init__(self):
        self.calls = []

    def verify(self, bundle_dir: Path) -> dict:
        self.calls.append(Path(bundle_dir))
        return {
            "ok": False,
            "summary": "瑙勫垯渚嬮\uE55B 0/1",
            "examples": [{"desc": "bad example", "passed": False}],
            "contentExamples": [],
            "errors": ["run_examples() failed"],
        }


class MalformedTruthyRulePackageVerificationBridge:
    def __init__(self):
        self.calls = []

    def verify(self, bundle_dir: Path) -> dict:
        self.calls.append(Path(bundle_dir))
        return {
            "ok": "false",
            "summary": "Malformed verifier report.",
            "examples": [{"desc": "bad truthy ok", "passed": False}],
            "contentExamples": [],
            "errors": [],
        }


class NoisyFailingRulePackageVerificationBridge:
    def __init__(self):
        self.calls = []

    def verify(self, bundle_dir: Path) -> dict:
        self.calls.append(Path(bundle_dir))
        return {
            "ok": False,
            "summary": "S" * 2000,
            "examples": [
                {"desc": f"example {index}", "passed": False}
                for index in range(25)
            ],
            "contentExamples": [
                {"desc": f"content {index}", "passed": False}
                for index in range(15)
            ],
            "errors": [
                {"message": "structured error", "detail": "D" * 500},
                "E" * 2000,
                *[f"extra error {index}" for index in range(30)],
            ],
            "stdout": "raw stdout must not escape" * 100,
            "stderr": "raw stderr must not escape" * 100,
            "command": ["python", "verify_bundle.py", str(bundle_dir)],
            "returncode": 1,
        }


def scenario_draft() -> dict:
    return {
        "meta": {
            "scenarioId": "dragon-gate",
            "schemaVersion": "0.1",
            "source": "request",
        },
        "hardConstraints": ["Do not move the gate."],
        "arc": {"summary": "Open or seal the dragon gate."},
        "defaultTimeline": [],
        "endingConditions": ["The gate's fate is decided."],
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }


def flexible_scenario_draft(content_mode: str = "freeform") -> dict:
    meta = {
        "scenarioId": f"{content_mode}-open-road",
        "schemaVersion": "0.1",
        "source": "request",
        "contentMode": content_mode,
        "endingPosture": "negotiated",
        "intendedExperience": "open-ended exploration",
        "experienceProfile": {
            "anchor": "Discover what matters through play.",
            "axes": [{"axis": "exploration", "role": "dominant"}],
        },
        "scope": {
            "targetScale": "one-shot",
            "primaryCurrency": "nodes",
            "contentBudget": {},
        },
    }
    if content_mode == "toolkit-generator":
        meta["worldGenProtocol"] = {
            "genProcedure": [
                {"step": "one", "question": "What place opens play?"}
            ],
            "promptDecks": [{"id": "weather", "cards": ["first snow"]}],
            "exemplars": ["A lantern market generated from two prompts."],
            "safetyMechanics": "Pause and revise any generated element.",
            "facilitationKit": {
                "yesAndProtocol": "Accept an offer, then ground its details."
            },
        }
    return {
        "meta": meta,
        "hardConstraints": ["Respect the table's declared boundaries."],
        "playerSetup": {
            "briefSpoilerFree": "Build the world together and follow the open road.",
        },
        "freeformContent": {
            "prose": "Begin with a question and follow the table's interests."
        },
    }


def background_package_draft() -> dict:
    return {
        "meta": {
            "id": "old-city",
            "version": "0.1.0",
            "title": "Old City",
            "scope": "A reusable city district.",
        },
        "canon": {
            "summaries": [
                {
                    "id": "old-city-summary",
                    "altitude": 1,
                    "covers": ["gate-seven"],
                    "summary": "The city remembers every gate opening.",
                }
            ],
            "entities": [
                {
                    "id": "gate-seven",
                    "type": "place",
                    "name": "Gate Seven",
                    "provenance": "canon",
                }
            ],
        },
        "hardConstraints": ["Gate Seven cannot open under a full moon."],
    }


def rule_package_draft() -> dict:
    return {
        "meta": {"id": "risk-die", "version": "0.1.0", "title": "Risk Die"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
        "data": ["content/moves.json"],
    }


def rule_package_draft_with_bodies() -> dict:
    package = rule_package_draft()
    package.update(
        {
            "engineSource": (
                "def resolve(request, state):\n"
                "    return {'ok': True, 'total': request.get('total'), 'source': 'draft'}\n\n"
                "def run_examples():\n"
                "    return [{'desc': 'draft smoke', 'passed': True}]\n"
            ),
            "rulesText": "# Risk Die\nRoll one die from the validated draft.",
            "fileContents": {"content/moves.json": [{"id": "draft-push"}]},
        }
    )
    return package


def write_background_package_bundle(path: Path) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="background-package",
            schema_version="1.0",
            id="old-city",
            title="Old City",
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
        member_contents={"background.main": background_package_draft()},
    )
    return ArtifactPackageWriter(path.parent).write(
        spec,
        file_name=path.name,
    ).path


def write_rule_package_bundle(path: Path) -> Path:
    return write_support_rule_package(
        path.parent,
        package_id="risk-die",
        controlled_paths=("content/moves.json",),
    )


def add_library_artifact(engine, kind: str, path: Path, manifest: dict) -> str:
    manifest = ArtifactPackageReader(path).manifest().to_json_dict()
    with session_scope(engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=str(path),
                sha256=sha256_file(path),
                size_bytes=path.stat().st_size,
                validation_status="valid",
                validation_report={"status": "valid"},
                package_format_version=manifest["artifactFormatVersion"],
                package_kind=manifest["packageKind"],
                domain_type=manifest["domainType"],
                stage_produced_by=manifest["stage"]["producedBy"],
                stage_handoff_to=manifest["stage"]["handoffTo"],
                primary_member_id=manifest["primaryMemberId"],
                manifest=manifest,
                source={"type": "test"},
            ),
        ).id


def refresh_artifact_hash(engine, artifact_id: str) -> None:
    artifact_root = _artifact_root_for_engine(engine)
    with session_scope(engine) as session:
        artifact = session.get(ArtifactRecord, artifact_id)
        assert artifact is not None
        path = artifact_abs_path(artifact, artifact_root)
        artifact.sha256 = sha256_file(path)
        artifact.size_bytes = path.stat().st_size


def replace_zip_member(path: Path, member_name: str, content: bytes | str) -> None:
    payload = content.encode("utf-8") if isinstance(content, str) else content
    replacement_path = path.with_suffix(path.suffix + ".tmp")
    with ZipFile(path, "r") as source, ZipFile(
        replacement_path,
        "w",
        compression=ZIP_DEFLATED,
    ) as replacement:
        replaced = False
        for info in source.infolist():
            if info.filename == member_name:
                replacement.writestr(info.filename, payload)
                replaced = True
            else:
                replacement.writestr(info, source.read(info.filename))
        assert replaced
    replacement_path.replace(path)


def replace_members_json(path: Path, transform) -> None:
    with ZipFile(path, "r") as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
    members = {"members": package_document["members"]}
    transform(members)
    package_document["members"] = members["members"]
    replace_zip_member(
        path,
        "package.json",
        json.dumps(package_document, ensure_ascii=False, indent=2, sort_keys=True),
    )


def legacy_dependency_fields(dependency: dict) -> dict:
    return {
        key: dependency[key]
        for key in ("role", "package", "version", "file", "members")
        if key in dependency
    }


def member_audiences(member: dict) -> list[dict]:
    return member.get("audiences") or []


def validation_ok(schema: str) -> dict:
    return {"ok": True, "schema": schema, "errors": []}


def build_confirmation_ledger(draft_id: str = "draft_scn_1") -> dict:
    def confirmation(kind: str, status: str = "confirmed") -> dict:
        return {
            "kind": kind,
            "status": status,
            "appliesToDraftId": draft_id,
            "summary": f"Author accepted {kind}.",
            "sourceEventIds": [f"sev_{kind}"],
        }

    return {
        "productType": "scenario",
        "milestones": {
            "scope_budget": confirmation("scope_budget"),
            "diverse_skeleton": confirmation("diverse_skeleton"),
            "default_timeline": confirmation("default_timeline"),
            "beats_details_sea": confirmation("beats_details_sea"),
            "player_packaging": confirmation("player_packaging"),
        },
        "requiredConfirmations": [
            confirmation("difficulty-presets"),
            confirmation("rules-full-mechanics", status="not-applicable"),
        ],
        "clearanceItems": [],
    }


def background_confirmation_ledger(draft_id: str = "draft_bg_1") -> dict:
    def confirmation(kind: str, status: str = "confirmed") -> dict:
        return {
            "kind": kind,
            "status": status,
            "appliesToDraftId": draft_id,
            "summary": f"Author accepted {kind}.",
            "sourceEventIds": [f"sev_{kind}"],
        }

    return {
        "productType": "background-package",
        "milestones": {},
        "requiredConfirmations": [
            confirmation("background-package-scope"),
            confirmation("background-package-canon-contents"),
            confirmation("background-package-hard-constraints"),
            confirmation("background-package-canon-fidelity"),
        ],
        "clearanceItems": [],
    }


def rule_confirmation_ledger(draft_id: str = "draft_rule_1") -> dict:
    def confirmation(kind: str, status: str = "confirmed") -> dict:
        return {
            "kind": kind,
            "status": status,
            "appliesToDraftId": draft_id,
            "summary": f"Author accepted {kind}.",
            "sourceEventIds": [f"sev_{kind}"],
        }

    return {
        "productType": "rule-package",
        "milestones": {},
        "requiredConfirmations": [
            confirmation("rule-package-input-scope"),
            confirmation("rule-package-mechanics-full"),
            confirmation("rule-package-content-catalog-runtime-extensible"),
            confirmation("rule-package-worked-examples-coverage"),
            confirmation("rule-package-overrides-conflicts", status="not-applicable"),
        ],
        "clearanceItems": [],
    }


def build_confirmation_ledger_with_raw_fields() -> dict:
    ledger = build_confirmation_ledger()
    ledger["milestones"]["scope_budget"]["rawTranscript"] = (
        "NEVER_BUNDLE_LEDGER_RAW"
    )
    ledger["requiredConfirmations"][0]["debugNotes"] = "NEVER_BUNDLE_LEDGER_DEBUG"
    ledger["clearanceItems"] = [
        {
            "id": "fact_gate_keeper",
            "kind": "pending-review-fact",
            "status": "resolved",
            "summary": "Gate keeper name confirmed.",
            "sourceEventIds": ["sev_clear"],
            "rawTranscript": "NEVER_BUNDLE_CLEARANCE_RAW",
        }
    ]
    return ledger


def canon_fidelity_report(draft_id: str = "draft_scn_1", draft_version: int = 1) -> dict:
    return {
        "productType": "scenario",
        "draftId": draft_id,
        "draftVersion": draft_version,
        "status": "passed",
        "summary": "Core facts checked against author materials and confirmations.",
        "sourceEventIds": ["sev_canon_audit"],
        "checks": {
            "coreFactsChecklist": "passed",
            "sourceRecall": "passed",
            "claimPrecision": "passed",
            "generatedConfirmedBasis": "passed",
            "pendingReview": "passed",
        },
        "issues": [],
    }


def scenario_artifacts(engine) -> list[dict]:
    artifact_root = _artifact_root_for_engine(engine)
    with session_scope(engine) as session:
        records = session.scalars(
            select(ArtifactRecord).where(ArtifactRecord.domain_type == "scenario")
        )
        return [
            {
                "id": artifact.id,
                "kind": artifact.kind,
                "path": str(artifact_abs_path(artifact, artifact_root)),
                "validation_status": artifact.validation_status,
                "package_format_version": artifact.package_format_version,
                "package_kind": artifact.package_kind,
                "domain_type": artifact.domain_type,
                "stage_produced_by": artifact.stage_produced_by,
                "stage_handoff_to": artifact.stage_handoff_to,
                "primary_member_id": artifact.primary_member_id,
                "manifest": artifact.manifest,
                "group_id": artifact.group_id,
                "owner_user_id": artifact.owner_user_id,
                "stage_session_id": artifact.stage_session_id,
                "source": artifact.source,
            }
            for artifact in records
        ]


def artifacts_of_kind(engine, kind: str) -> list[dict]:
    artifact_root = _artifact_root_for_engine(engine)
    with session_scope(engine) as session:
        if kind in {"scenario", "background-package", "rule-package"}:
            predicate = ArtifactRecord.domain_type == kind
        else:
            predicate = ArtifactRecord.kind == kind
        records = session.scalars(
            select(ArtifactRecord).where(predicate)
        )
        return [
            {
                "id": artifact.id,
                "kind": artifact.kind,
                "path": str(artifact_abs_path(artifact, artifact_root)),
                "validation_status": artifact.validation_status,
                "package_format_version": artifact.package_format_version,
                "package_kind": artifact.package_kind,
                "domain_type": artifact.domain_type,
                "stage_produced_by": artifact.stage_produced_by,
                "stage_handoff_to": artifact.stage_handoff_to,
                "primary_member_id": artifact.primary_member_id,
                "manifest": artifact.manifest,
                "group_id": artifact.group_id,
                "owner_user_id": artifact.owner_user_id,
                "stage_session_id": artifact.stage_session_id,
                "source": artifact.source,
            }
            for artifact in records
        ]


def _artifact_root_for_engine(engine) -> Path:
    database = engine.url.database
    if database is None:
        return Path("artifacts")
    return Path(database).parent / "artifacts"


def validated_scenario_workspace(
    *,
    scenario: dict | None = None,
    ledger: dict | None = None,
    workspace_index: dict | None = None,
    canon_report: dict | None = None,
) -> dict:
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario or scenario_draft(),
                "validation": validation_ok("scenario"),
            }
        ],
    }
    if ledger is not None:
        workspace["buildWorkspace"] = {"confirmationLedger": ledger}
        if canon_report is not None:
            workspace["buildWorkspace"]["canonFidelityReports"] = {
                "scenario": [canon_report]
            }
    if workspace_index is not None:
        workspace["workspaceIndex"] = workspace_index
    return workspace


def workbench_scenario_draft() -> dict:
    draft = scenario_draft()
    draft.update(
        {
            "premise": "A sealed dragon gate is waking under the old city.",
            "cast": [
                {
                    "id": "warden-ash",
                    "name": "Warden Ash",
                    "role": "Gate keeper",
                }
            ],
            "locations": [
                {
                    "id": "gate-vault",
                    "name": "Gate Vault",
                    "summary": "A stone chamber below the seventh arch.",
                }
            ],
            "clues": [
                {
                    "id": "clue-ember-key",
                    "summary": "Warm ash marks the true lock.",
                }
            ],
            "beats": [
                {
                    "id": "beat-open",
                    "summary": "The party chooses whether to open the gate.",
                }
            ],
        }
    )
    return draft


def workbench_scenario_workspace() -> dict:
    return {
        "buildWorkspace": {
            "confirmationLedger": build_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [canon_fidelity_report()]},
        },
        "buildWorkbench": {
            "session": {
                "status": "active",
                "artifactRetentionExpiresAt": "2026-07-31T00:00:00Z",
            }
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": workbench_scenario_draft(),
                "validation": validation_ok("scenario"),
            }
        ],
    }


def accept_all_workbench_review_units(
    workspace: dict,
    *,
    product_type: str = "scenario",
) -> None:
    ledger = ReviewLedger(workspace)
    for unit in ledger.units(product_type):
        if unit["blockingLevel"] != "required":
            continue
        result = ledger.decide(
            unit["id"],
            "accepted",
            unit["currentContentHash"],
            f"sev_accept_{unit['id']}",
            "user_1",
            f"Accepted {unit['purpose']}.",
        )
        assert result["reviewUnit"]["effectiveStatus"] == "confirmed"


def _ready_workspace_with_current_playability_records(
    *,
    include_generation_contract: bool = False,
    scenario: dict | None = None,
    empty_graph: bool = False,
) -> dict:
    workspace = workbench_scenario_workspace()
    draft = workspace["draftVersions"][0]
    if scenario is None:
        draft["content"]["debugFullDraftText"] = "NEVER_FULL_DRAFT_CONTENT"
        draft["content"]["playerSetup"]["privateNotes"] = (
            "NEVER_FULL_DRAFT_PLAYER_TEXT"
        )
    else:
        draft["content"] = scenario
    draft["contentHash"] = canonical_content_hash(draft["content"])
    accept_all_workbench_review_units(workspace)

    contract = _playability_contract(draft)
    graph = _play_unit_graph(draft, requires_generation=include_generation_contract)
    if empty_graph:
        graph["units"] = []
    generation_contract = (
        _generation_contract(draft) if include_generation_contract else None
    )
    report = _semantic_gate_report(
        draft,
        contract,
        graph,
        generation_contract=generation_contract,
    )
    workspace["buildWorkbench"]["playability"] = {
        "contracts": [contract],
        "playUnitGraphs": [graph],
        "generationContracts": (
            [generation_contract] if generation_contract is not None else []
        ),
        "semanticGateReports": [report],
    }
    return workspace


def _playability_contract(draft: dict) -> dict:
    return {
        "contractId": f"playability:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "audiencePromise": {
            "publicPitch": "A dragon gate sightseeing route with gentle choices.",
            "gmPromise": "Gentle choices, textured places, and clear handoff.",
            "preparePromise": "Ready places, boundaries, and optional hooks.",
            "runPromise": "The table can begin with a welcoming gate scene.",
        },
        "sourceMode": {
            "authored": True,
            "imported": False,
            "randomRequested": False,
            "proceduralGenerated": False,
            "userSeeded": False,
            "hybrid": False,
        },
        "globalBoundaries": {
            "pressureCeiling": "low",
            "rulesWeightCeiling": "freeform",
            "randomnessPolicy": "none",
            "toneTags": ["gentle", "curious"],
            "safetyTags": [],
            "forbiddenContent": [],
            "spoilerPolicy": "GM-facing secrets stay out of player-facing copy.",
        },
        "compositionSummary": {
            "primaryFacets": ["relaxed", "sightseeing"],
            "secondaryFacets": [],
            "variableFacets": [],
        },
        "requiredCapabilities": {
            "supportsPrepare": True,
            "supportsRun": True,
            "supportsRandomization": False,
            "supportsSeatPrivateMaterial": False,
            "supportsRuleRouting": False,
            "supportsLongSessionRetrieval": False,
            "supportsStandaloneReuse": True,
        },
        "authorConfirmation": {
            "status": "confirmed",
            "confirmedBy": "author_1",
        },
    }


def _play_unit_graph(draft: dict, *, requires_generation: bool = False) -> dict:
    return {
        "graphId": f"play-unit-graph:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "units": [
            {
                "unitId": "gate-vault",
                "title": "Gate Vault Arrival",
                "unitKinds": ["scene"],
                "facets": ["relaxed", "sightseeing"],
                "structuralRoles": ["entry"],
                "parentUnitId": None,
                "childUnitIds": [],
                "entryConditions": [],
                "exitOutcomes": [],
                "localRhythm": {"beats": ["arrive", "choose", "depart"]},
                "pressureProfile": {"ceiling": "low"},
                "informationProfile": {"gatesProgress": False},
                "ruleProfile": {"weight": "freeform"},
                "randomnessProfile": {
                    "policy": "table-driven" if requires_generation else "none"
                },
                "visibilityProfile": {"gmOnly": False},
                "stateEvolutionHooks": [{"state": "gate_attention", "delta": 1}],
                "evidenceRefs": ["draft://gate-vault"],
            }
        ],
    }


def _generation_contract(draft: dict) -> dict:
    return {
        "generationContractId": f"generation:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "generationMode": "prepare-fixed",
        "inputSurface": {"source": "author-request", "seed": "dragon-gate"},
        "outputScope": {
            "mayGenerate": ["gate color omens"],
            "mustNotGenerate": ["new player backstory", "core plot replacement"],
        },
        "outputInvariants": ["preserve the gate vault", "keep pressure low"],
        "safetyFiltering": ["apply table safety tags"],
        "provenancePolicy": {
            "randomSource": "seeded-table",
            "replayabilityRequired": True,
        },
        "sampleValidation": {"required": True},
        "prepareFinalizationPolicy": {"freezeOutputs": True},
        "runTimeGenerationPolicy": {"allowed": False},
    }


def _semantic_gate_report(
    draft: dict,
    contract: dict,
    graph: dict,
    *,
    generation_contract: dict | None = None,
) -> dict:
    required = playability.required_obligation_ids(
        contract,
        graph,
        generation_contract,
    )
    unit_scoped = _scoped_unit_obligation_ids(graph, required)
    units = graph.get("units") or []
    unit_id = units[0]["unitId"] if units else None
    contract_obligations = required - unit_scoped
    if unit_id is not None:
        contract_obligations.discard("entry-affordance")
    contract_results = [
        _gate_result(obligation_id)
        for obligation_id in sorted(contract_obligations)
    ]
    for result in contract_results:
        if result["obligationId"] == "state-evolution-hooks":
            result["status"] = "warning"
            result["severity"] = "important"
            result["message"] = "State hooks pass but need one clearer visible trigger."
            result["repairHint"] = "Consider adding one clearer state hook."
    return {
        "reportId": f"semantic-gates:scenario:{draft['id']}:{draft['version']}",
        "productType": "scenario",
        "draftId": draft["id"],
        "draftVersion": draft["version"],
        "contentHash": draft["contentHash"],
        "contractSnapshotHash": canonical_content_hash(contract),
        "status": "warning",
        "evaluatedAt": "2026-07-01T00:00:00Z",
        "contractResults": contract_results,
        "unitResults": (
            [
                _gate_result(
                    "entry-affordance",
                    scope={"kind": "unit", "unitId": unit_id},
                )
            ]
            + [
                _gate_result(
                    obligation_id,
                    scope={"kind": "unit", "unitId": unit_id},
                )
                for obligation_id in sorted(unit_scoped)
            ]
            if unit_id is not None
            else []
        ),
        "compositeResults": [],
        "crossGraphResults": [],
        "generationResults": [],
        "packageResults": [],
        "applicability": [],
        "blockers": [],
        "evidence": [{"id": "evidence://registry", "summary": "Registry check"}],
        "summary": {
            "authorVisible": "Ready with one important state hook warning.",
            "prepareVisible": "Prepare can use the play promise and summary.",
            "runVisible": "Run can use the gate-vault unit and obligation index.",
            "repairPriority": ["Consider adding one clearer state hook."],
        },
    }


def _scoped_unit_obligation_ids(graph: dict, obligations: set[str]) -> set[str]:
    scoped: set[str] = set()
    for unit in graph.get("units") or []:
        if not isinstance(unit, dict):
            continue
        facets = set()
        for facet in unit.get("facets") or []:
            if isinstance(facet, dict) and isinstance(facet.get("facetId"), str):
                facets.add(facet["facetId"])
            elif isinstance(facet, str):
                facets.add(facet)
        for facet in facets:
            scoped.update(playability.FACET_OBLIGATION_GROUPS.get(facet, ()))
        if (
            unit.get("informationProfile", {}).get("gatesProgress") is True
            and facets & {"investigation", "mystery"}
        ):
            scoped.add("clue-redundancy")
    return scoped & obligations


def _gate_result(
    obligation_id: str,
    *,
    scope: dict | None = None,
    status: str = "pass",
    severity: str = "important",
) -> dict:
    return {
        "obligationId": obligation_id,
        "scope": scope or {"kind": "contract"},
        "status": status,
        "severity": severity,
        "appliesBecause": "Required by the selected playability obligation registry.",
        "evidenceRefs": [f"evidence://{obligation_id}"],
        "message": f"{obligation_id} was evaluated.",
        "repairHint": "Adjust the draft or contract evidence for this obligation.",
    }


def readiness_blocker_reasons(result: dict) -> set[str]:
    return {
        blocker.get("reason")
        for blocker in result["readiness"]["blockers"]
        if isinstance(blocker, dict)
    }


def assert_dependency_paths_have_members(
    manifest: dict,
    members: list[dict],
    names: set[str],
) -> None:
    declared_paths = {
        member["path"]
        for member in members
        if isinstance(member, dict) and isinstance(member.get("path"), str)
    }
    dependency_paths = []
    for dependency in manifest.get("dependencies") or []:
        if not isinstance(dependency, dict):
            continue
        if isinstance(dependency.get("file"), str):
            dependency_paths.append(dependency["file"])
        dependency_paths.extend(
            member
            for member in dependency.get("members") or []
            if isinstance(member, str)
        )
    assert dependency_paths
    assert set(dependency_paths) <= names
    assert set(dependency_paths) <= declared_paths


def test_build_preseal_policy_reports_missing_confirmation_ledger():
    from trpg_service.stage_sessions.build_bundle_preseal import BuildPresealPolicy

    draft = {
        "id": "draft_scn_1",
        "draftType": "scenario",
        "version": 1,
        "content": workbench_scenario_draft(),
    }

    result = BuildPresealPolicy().scenario_error({}, {"buildWorkspace": {}}, draft)

    assert result == {
        "ok": False,
        "reason": "missing_build_confirmation_ledger",
        "draftId": "draft_scn_1",
    }


def test_build_preseal_policy_accepts_canonical_scenario_milestones():
    from trpg_service.stage_sessions.build_bundle_preseal import (
        SCENARIO_MILESTONE_KINDS,
        BuildPresealPolicy,
    )

    draft = {
        "id": "draft_scn_1",
        "draftType": "scenario",
        "version": 1,
        "content": workbench_scenario_draft(),
    }
    ledger = build_confirmation_ledger()
    ledger["milestones"] = {
        SCENARIO_MILESTONE_KINDS[milestone]: confirmation
        for milestone, confirmation in ledger["milestones"].items()
    }
    workspace = {"buildWorkspace": {"confirmationLedger": ledger}}

    result = BuildPresealPolicy().scenario_confirmation_error(draft, workspace)

    assert result is None or result["reason"] != "missing_build_milestone_confirmation"


def test_build_preseal_policy_still_accepts_legacy_scenario_milestones():
    from trpg_service.stage_sessions.build_bundle_preseal import BuildPresealPolicy

    draft = {
        "id": "draft_scn_1",
        "draftType": "scenario",
        "version": 1,
        "content": workbench_scenario_draft(),
    }
    workspace = {"buildWorkspace": {"confirmationLedger": build_confirmation_ledger()}}

    result = BuildPresealPolicy().scenario_confirmation_error(draft, workspace)

    assert result is None or result["reason"] != "missing_build_milestone_confirmation"


def test_build_preseal_policy_accepts_scenario_milestones_after_version_changes():
    from trpg_service.stage_sessions.build_bundle_preseal import BuildPresealPolicy

    draft = {
        "id": "draft_scn_1",
        "draftType": "scenario",
        "version": 5,
        "content": workbench_scenario_draft(),
    }
    ledger = build_confirmation_ledger()
    workspace = {"buildWorkspace": {"confirmationLedger": ledger}}

    result = BuildPresealPolicy().scenario_confirmation_error(draft, workspace)

    assert result is None


def test_build_confirmation_validity_is_bound_to_draft_id_not_version():
    from trpg_service.stage_sessions.build_bundle_preseal import BuildPresealPolicy

    confirmation = {
        "kind": "rules-full-mechanics",
        "status": "confirmed",
        "summary": "Use free narration with full mechanics.",
        "appliesToDraftId": "draft-scenario",
        "sourceEventIds": ["sev_author_choice"],
    }
    policy = BuildPresealPolicy()

    assert policy.valid_build_confirmation(
        confirmation,
        draft_id="draft-scenario",
    )
    assert not policy.valid_build_confirmation(
        confirmation,
        draft_id="draft-replacement",
    )
    assert not policy.valid_build_confirmation(
        {**confirmation, "status": "open"},
        draft_id="draft-scenario",
    )


def test_seal_scenario_rejects_unconfirmed_review_units(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = workbench_scenario_workspace()
    ledger = ReviewLedger(workspace)
    first_unit = next(
        unit for unit in ledger.units("scenario") if unit["blockingLevel"] == "required"
    )
    shown = ledger.record_shown(
        first_unit["id"],
        first_unit["currentContentHash"],
        "user_1",
        event_id="sev_show_premise",
    )
    assert shown["reviewUnit"]["effectiveStatus"] == "pending"

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "workbench_not_ready"
    assert result["readiness"]["ready"] is False
    assert "unconfirmed_required_review_unit" in readiness_blocker_reasons(result)
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_rejects_open_patch_proposals(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = workbench_scenario_workspace()
    accept_all_workbench_review_units(workspace)
    workspace["buildWorkbench"]["patchProposals"] = [
        {
            "id": "patch_gate_name",
            "productType": "scenario",
            "status": "ready",
            "summary": "Rename the gate keeper.",
        }
    ]

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "workbench_not_ready"
    assert result["readiness"]["ready"] is False
    assert "open_patch_proposal" in readiness_blocker_reasons(result)
    assert "sealedScenarioBundle" not in workspace.get("buildWorkspace", {})
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_rejects_stale_review_unit_hash(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = workbench_scenario_workspace()
    accept_all_workbench_review_units(workspace)
    draft = workspace["draftVersions"][0]
    draft["content"]["premise"] = "A changed premise invalidates the shown review hash."

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "workbench_not_ready"
    assert result["readiness"]["ready"] is False
    assert "stale_review_unit" in readiness_blocker_reasons(result)
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_records_sealed_workbench_metadata(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = _ready_workspace_with_current_playability_records()
    workspace["buildWorkbench"]["session"].update(
        {
            "stageSessionId": "stg_build_meta",
            "ownerUserId": "owner-build-meta",
            "groupId": "group-build-meta",
        }
    )
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id="stg_build_meta",
                stage="build-world",
                scope="group",
                group_id="group-build-meta",
                user_id="owner-build-meta",
                status="active",
                workspace={"buildWorkbench": {"session": {"status": "active"}}},
            )
        )
        session.flush()

    result = tools.seal_scenario_bundle(
        {"draftId": "draft_scn_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    workbench = workspace["buildWorkbench"]
    assert workbench["session"]["status"] == "sealed"
    sealed = workbench["session"]["sealedArtifacts"]["scenario"]
    assert sealed["artifactId"] == result["scenarioBundle"]["artifactId"]
    assert sealed["kind"] == "artifact-package"
    assert sealed["productType"] == "scenario"
    assert sealed["draftId"] == "draft_scn_1"
    assert sealed["sha256"]
    assert sealed["sizeBytes"] > 0
    assert sealed["validationStatus"] == "valid"
    assert sealed["packageFormatVersion"] == ARTIFACT_FORMAT_VERSION
    assert sealed["domainType"] == "scenario"
    assert sealed["stageProducedBy"] == "build"
    assert sealed["stageHandoffTo"] == "prepare"
    assert sealed["retentionExpiresAt"] == "2026-07-31T00:00:00Z"
    assert sealed["manifestSummary"] == {
        "artifactFormatVersion": ARTIFACT_FORMAT_VERSION,
        "packageKind": "artifact-package",
        "domainType": "scenario",
        "schemaVersion": "0.1",
        "id": "dragon-gate",
        "primaryMemberId": "scenario.main",
        "stage": {"producedBy": "build", "handoffTo": "prepare"},
    }
    assert "path" not in sealed
    assert "path" not in result["scenarioBundle"]
    [artifact] = scenario_artifacts(engine)
    assert artifact["kind"] == "artifact-package"
    assert artifact["package_format_version"] == ARTIFACT_FORMAT_VERSION
    assert artifact["package_kind"] == "artifact-package"
    assert artifact["domain_type"] == "scenario"
    assert artifact["stage_produced_by"] == "build"
    assert artifact["stage_handoff_to"] == "prepare"
    assert artifact["primary_member_id"] == "scenario.main"
    assert artifact["source"]["stageSessionId"] == "stg_build_meta"
    assert artifact["source"]["ownerUserId"] == "owner-build-meta"
    assert artifact["source"]["userId"] == "owner-build-meta"
    assert artifact["source"]["groupId"] == "group-build-meta"
    assert artifact["stage_session_id"] == "stg_build_meta"
    assert artifact["owner_user_id"] == "owner-build-meta"
    assert artifact["group_id"] == "group-build-meta"
    assert artifact["manifest"]["source"] == {
        "type": "build-world-stage",
        "draftId": "draft_scn_1",
        "draftVersion": 1,
    }


def test_build_artifact_registration_prefers_runtime_source_context(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-source.db'}")
    create_tables(engine)
    bundle_path = tmp_path / "dragon-gate.scenario-bundle.zip"
    bundle_path.write_bytes(b"scenario bundle")
    workspace = {
        "_runtimeContext": {
            "stageSessionId": "runtime-stage",
            "ownerUserId": "runtime-owner",
            "userId": "runtime-user",
            "groupId": "runtime-group",
        },
        "buildWorkbench": {
            "session": {
                "stageSessionId": "session-stage",
                "ownerUserId": "session-owner",
                "userId": "session-user",
                "groupId": "session-group",
            }
        },
    }

    with session_scope(engine) as session:
        artifact = BuildArtifactRegistrar().register_scenario_bundle(
            session=session,
            bundle_path=bundle_path,
            manifest={"bundleType": "scenario"},
            draft_id="draft_scn_1",
            validation_report={"status": "valid"},
            workspace=workspace,
        )
        source = artifact.source

    assert source["stageSessionId"] == "runtime-stage"
    assert source["ownerUserId"] == "runtime-owner"
    assert source["userId"] == "runtime-owner"
    assert source["groupId"] == "runtime-group"


def test_seal_scenario_bundle_validates_writes_registers_and_updates_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=validator,
        
    )
    scenario = scenario_draft()
    scenario["scenes"] = [{"id": "scene.gate", "name": "Dragon Gate"}]
    scenario["npcs"] = [
        {"id": "npc.warden", "name": "Gate Warden", "aliases": ["Warden"]}
    ]
    workspace = {
        "buildWorkspace": {
            "draftArtifacts": {
                "scenario": {
                    "draftId": "draft_scn_1",
                    "version": 1,
                    "title": "Dragon Gate",
                }
            },
            "confirmationLedger": build_confirmation_ledger_with_raw_fields(),
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": scenario,
                "validation": validation_ok("scenario"),
            }
        ],
        "summaries": [{"summary": "Author confirmed the dragon gate premise."}],
        "materialIndex": [
            {
                "id": "mat_1",
                "kind": "note",
                "title": "Gate notes",
                "summary": "Usable source notes.",
                "status": "read",
                "artifactId": "art_note",
                "url": "https://example.test/note",
                "sourceEventIds": ["sev_note"],
                "lastRead": {"status": "readable", "kind": "url"},
                "text": "NEVER_BUNDLE_MATERIAL_TEXT",
                "path": r"C:\Projects\TRPG-Service\private\notes.md",
                "raw": {"body": "NEVER_BUNDLE_MATERIAL_RAW"},
            },
            {
                "id": "mat_prev_scenario",
                "kind": "artifact",
                "artifactId": "art_prev_scn",
                "summary": "prior scenario",
                "status": "read",
                "lastRead": {
                    "status": "readable",
                    "artifactId": "art_prev_scn",
                    "path": r"C:\Projects\TRPG-Service\private\scenario.zip",
                },
                "path": r"C:\Projects\TRPG-Service\private\scenario.zip",
            },
            {
                "id": "mat_prev_run",
                "kind": "artifact",
                "artifactId": "art_prev_run",
                "summary": "prior run state",
                "status": "read",
                "path": r"C:\Projects\TRPG-Service\private\run.json",
            },
            {
                "id": "mat_url",
                "kind": "url",
                "url": "https://example.test/source",
                "summary": "external source",
                "status": "unread",
            }
        ],
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
    }
    workspace["buildWorkspace"]["canonFidelityReports"] = {
        "scenario": [canon_fidelity_report()]
    }

    result = tools.seal_scenario_bundle(
        {"draftId": "draft_scn_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    artifact_id = result["scenarioBundle"]["artifactId"]
    assert "path" not in result["scenarioBundle"]
    [artifact] = scenario_artifacts(engine)
    assert artifact["id"] == artifact_id
    assert artifact["kind"] == "artifact-package"
    assert artifact["validation_status"] == "valid"
    assert artifact["package_format_version"] == ARTIFACT_FORMAT_VERSION
    assert artifact["package_kind"] == "artifact-package"
    assert artifact["domain_type"] == "scenario"
    assert artifact["stage_produced_by"] == "build"
    assert artifact["stage_handoff_to"] == "prepare"
    assert artifact["primary_member_id"] == "scenario.main"
    assert artifact["source"]["draftId"] == "draft_scn_1"
    assert artifact["source"]["groupId"] == "100"
    assert artifact["source"]["ownerUserId"] == "200"
    assert artifact["source"]["userId"] == "200"
    assert workspace["buildWorkspace"]["sealedScenarioBundle"]["artifactId"] == artifact_id

    bundle_path = Path(artifact["path"])
    assert bundle_path.exists()
    with ZipFile(bundle_path, "r") as archive:
        names = set(archive.namelist())
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        read_profiles = package_document["readProfiles"]
        entity_index = package_document["entityIndex"]
        chunk_refs = package_document["chunkRefs"]
        scenario_payload = json.loads(
            archive.read("content/scenario.json").decode("utf-8")
        )
        lobby = json.loads(archive.read("content/lobby.json").decode("utf-8"))
        player_setup = json.loads(
            archive.read("content/player-setup.json").decode("utf-8")
        )
        provenance = json.loads(
            archive.read("content/provenance-build.json").decode("utf-8")
        )
        validation = json.loads(
            archive.read("audit/validation-scenario.json").decode("utf-8")
        )
        index_md = archive.read("content/index.md").decode("utf-8")

    assert "manifest.json" not in names
    assert "package.json" in names
    assert "artifact.json" not in names
    assert "members.json" not in names
    assert "ai-index.json" not in names
    assert "visibility.json" not in names
    assert "provenance.json" not in names
    assert manifest["domainType"] == "scenario"
    assert manifest["stage"] == {"producedBy": "build", "handoffTo": "prepare"}
    assert manifest["primaryMemberId"] == "scenario.main"
    assert {member["id"] for member in members} >= {
        "scenario.main",
        "scenario.lobby",
        "scenario.player-setup",
        "provenance.build",
        "validation.scenario",
        "index.human",
    }
    members_by_id = {member["id"]: member for member in members}
    assert package_document["formatVersion"] == "2.0"
    assert member_audiences(members_by_id["provenance.build"]) == [
        {"audience": "audit"}
    ]
    assert member_audiences(members_by_id["validation.scenario"]) == [
        {"audience": "audit"},
        {"audience": "group"},
    ]
    assert read_profiles["prepare"]["read"] == [
        {"ref": "scenario.lobby", "inline": "full", "maxTokens": 2000},
        {"ref": "scenario.player-setup", "inline": "full", "maxTokens": 1500},
        {"ref": "scenario.main", "inline": "none"},
    ]
    assert validation["status"] == "valid"
    assert [check["check"] for check in validation["checks"]] == [
        "validate-scenario",
        "scenario-to-prepare-contract",
    ]
    assert entity_index == [
        {
            "entityId": "npc.warden",
            "name": "Gate Warden",
            "aliases": ["Warden"],
            "memberId": "scenario.main",
            "jsonPath": "$.npcs[0]",
        }
    ]
    assert chunk_refs == [
        {
            "chunkId": "scene.gate",
            "memberId": "scenario.main",
            "jsonPath": "$.scenes[0]",
            "summary": "Dragon Gate",
        }
    ]
    assert scenario_payload == workspace["draftVersions"][0]["content"]
    assert lobby["scenarioId"] == "dragon-gate"
    assert lobby["briefSpoilerFree"] == "A dragon gate waits."
    assert "playerSetup" not in lobby
    assert player_setup == {
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."}
    }
    assert provenance["draftId"] == "draft_scn_1"
    assert provenance["confirmationLedger"] == {
        "productType": "scenario",
        "milestones": {
            "scope_budget": {
                "kind": "scope_budget",
                "status": "confirmed",
                "appliesToDraftId": "draft_scn_1",
                "summary": "Author accepted scope_budget.",
                "sourceEventIds": ["sev_scope_budget"],
            },
            "diverse_skeleton": {
                "kind": "diverse_skeleton",
                "status": "confirmed",
                "appliesToDraftId": "draft_scn_1",
                "summary": "Author accepted diverse_skeleton.",
                "sourceEventIds": ["sev_diverse_skeleton"],
            },
            "default_timeline": {
                "kind": "default_timeline",
                "status": "confirmed",
                "appliesToDraftId": "draft_scn_1",
                "summary": "Author accepted default_timeline.",
                "sourceEventIds": ["sev_default_timeline"],
            },
            "beats_details_sea": {
                "kind": "beats_details_sea",
                "status": "confirmed",
                "appliesToDraftId": "draft_scn_1",
                "summary": "Author accepted beats_details_sea.",
                "sourceEventIds": ["sev_beats_details_sea"],
            },
            "player_packaging": {
                "kind": "player_packaging",
                "status": "confirmed",
                "appliesToDraftId": "draft_scn_1",
                "summary": "Author accepted player_packaging.",
                "sourceEventIds": ["sev_player_packaging"],
            },
        },
        "requiredConfirmations": [
            {
                "kind": "difficulty-presets",
                "status": "confirmed",
                "appliesToDraftId": "draft_scn_1",
                "summary": "Author accepted difficulty-presets.",
                "sourceEventIds": ["sev_difficulty-presets"],
            },
            {
                "kind": "rules-full-mechanics",
                "status": "not-applicable",
                "appliesToDraftId": "draft_scn_1",
                "summary": "Author accepted rules-full-mechanics.",
                "sourceEventIds": ["sev_rules-full-mechanics"],
            },
        ],
        "clearanceItems": [
            {
                "id": "fact_gate_keeper",
                "kind": "pending-review-fact",
                "status": "resolved",
                "summary": "Gate keeper name confirmed.",
                "sourceEventIds": ["sev_clear"],
            }
        ],
    }
    assert provenance["canonFidelityReport"] == canon_fidelity_report()
    assert "NEVER_BUNDLE_LEDGER_RAW" not in json.dumps(
        provenance,
        ensure_ascii=False,
    )
    assert "NEVER_BUNDLE_LEDGER_DEBUG" not in json.dumps(
        provenance,
        ensure_ascii=False,
    )
    assert "NEVER_BUNDLE_CLEARANCE_RAW" not in json.dumps(
        provenance,
        ensure_ascii=False,
    )
    assert provenance["summaries"] == workspace["summaries"]
    assert provenance["materialIndex"] == [
        {
            "id": "mat_1",
            "kind": "note",
            "title": "Gate notes",
            "summary": "Usable source notes.",
            "artifactId": "art_note",
            "url": "https://example.test/note",
            "sourceEventIds": ["sev_note"],
        },
        {
            "id": "mat_prev_scenario",
            "kind": "artifact",
            "summary": "prior scenario",
            "artifactId": "art_prev_scn",
        },
        {
            "id": "mat_prev_run",
            "kind": "artifact",
            "summary": "prior run state",
            "artifactId": "art_prev_run",
        },
        {
            "id": "mat_url",
            "kind": "url",
            "summary": "external source",
            "url": "https://example.test/source",
        },
    ]
    assert "D:\\Workspace" not in json.dumps(provenance, ensure_ascii=False)
    assert "NEVER_BUNDLE_MATERIAL_TEXT" not in json.dumps(
        provenance,
        ensure_ascii=False,
    )
    assert "NEVER_BUNDLE_MATERIAL_RAW" not in json.dumps(
        provenance,
        ensure_ascii=False,
    )
    assert "content/scenario.json" in index_md
    assert validator.calls[0]["path"].name == "dragon-gate.scn.json"


def test_seal_scenario_bundle_writes_playability_quality_members(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = _ready_workspace_with_current_playability_records()
    draft = workspace["draftVersions"][0]

    result = tools.seal_scenario_bundle(
        {"draftId": draft["id"], "sealId": "seal-playability"},
        workspace,
    )

    assert result["ok"] is True
    package_path = Path(workspace["buildWorkspace"]["sealedScenarioBundle"]["path"])
    reader = ArtifactPackageReader(package_path)
    members_by_id = {member.id: member for member in reader.all_members()}
    assert {
        "quality.playability-contract",
        "quality.play-unit-graph",
        "quality.semantic-gate-report",
        "quality.semantic-gate-summary",
        "quality.obligation-index",
    } <= set(members_by_id)
    assert "quality.generation-contract" not in members_by_id

    expected_members = {
        "quality.playability-contract": (
            "contract/playability-contract.json",
            "playability-contract",
            "group",
        ),
        "quality.play-unit-graph": (
            "design/play-unit-graph.json",
            "play-unit-graph",
            "group",
        ),
        "quality.semantic-gate-report": (
            "quality/semantic-gate-report.json",
            "semantic-gate-report",
            "audit",
        ),
        "quality.semantic-gate-summary": (
            "quality/semantic-gate-summary.md",
            "semantic-gate-summary",
            "group",
        ),
        "quality.obligation-index": (
            "quality/obligation-index.json",
            "obligation-index",
            "group",
        ),
    }
    for member_id, (path, role, visibility) in expected_members.items():
        member = members_by_id[member_id]
        assert member.path == path
        assert member.role == role
        assert member.visibility == visibility

    playability_records = workspace["buildWorkbench"]["playability"]
    with ZipFile(package_path, "r") as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
    read_profiles = package_document["readProfiles"]
    visibility_rules = {
        (member.id, audience.audience)
        for member in members_by_id.values()
        for audience in member.audiences
    }
    with ZipFile(package_path, "r") as archive:
        packaged_contract = json.loads(
            archive.read("contract/playability-contract.json").decode("utf-8")
        )
        packaged_graph = json.loads(
            archive.read("design/play-unit-graph.json").decode("utf-8")
        )
        packaged_report = json.loads(
            archive.read("quality/semantic-gate-report.json").decode("utf-8")
        )
        summary_md = archive.read("quality/semantic-gate-summary.md").decode("utf-8")
        obligation_index = json.loads(
            archive.read("quality/obligation-index.json").decode("utf-8")
        )

    assert packaged_contract == playability_records["contracts"][0]
    assert packaged_graph == playability_records["playUnitGraphs"][0]
    assert packaged_report == playability_records["semanticGateReports"][0]
    assert read_profiles == {
        "prepare": {
            "read": [
                {
                    "ref": "quality.playability-contract",
                    "inline": "full",
                    "maxTokens": 1200,
                },
                {
                    "ref": "quality.semantic-gate-summary",
                    "inline": "full",
                    "maxTokens": 800,
                },
                {"ref": "scenario.lobby", "inline": "full", "maxTokens": 2000},
                {
                    "ref": "scenario.player-setup",
                    "inline": "full",
                    "maxTokens": 1500,
                },
                {"ref": "scenario.main", "inline": "none"},
                {"ref": "quality.play-unit-graph", "inline": "none"},
            ],
            "forbidden": [],
        },
        "run": {
            "read": [
                {"ref": "quality.playability-contract", "inline": "summary"},
                {"ref": "quality.semantic-gate-summary", "inline": "summary"},
                {"ref": "quality.play-unit-graph", "inline": "summary"},
                {"ref": "quality.obligation-index", "inline": "summary"},
                {"ref": "scenario.main", "inline": "none"},
            ],
            "forbidden": [],
        },
        "audit": {
            "read": [{"ref": "quality.semantic-gate-report", "inline": "full"}],
            "forbidden": [],
        },
    }
    assert visibility_rules >= {
        ("quality.playability-contract", "group"),
        ("quality.play-unit-graph", "group"),
        ("quality.semantic-gate-report", "audit"),
        ("quality.semantic-gate-report", "service"),
        ("quality.semantic-gate-summary", "group"),
        ("quality.obligation-index", "group"),
    }
    assert "# Semantic Gate Summary" in summary_md
    assert "Play Promise" in summary_md
    assert "Blocking Issues" in summary_md
    assert "Important Warnings" in summary_md
    assert "Repair Priorities" in summary_md
    assert "Prepare Implications" in summary_md
    assert "Run Implications" in summary_md
    assert "state-evolution-hooks" in summary_md
    assert (
        obligation_index["obligations"]["entry-affordance"]["affectedUnitIds"]
        == ["gate-vault"]
    )
    summary_and_index = summary_md + json.dumps(obligation_index, ensure_ascii=False)
    assert "NEVER_FULL_DRAFT_CONTENT" not in summary_and_index
    assert "NEVER_FULL_DRAFT_PLAYER_TEXT" not in summary_and_index


def test_seal_scenario_bundle_rejects_private_quality_summary_without_leaking(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = _ready_workspace_with_current_playability_records()
    draft = workspace["draftVersions"][0]
    playability_records = workspace["buildWorkbench"]["playability"]
    contract = playability_records["contracts"][0]
    report = playability_records["semanticGateReports"][0]
    contract["audiencePromise"]["publicPitch"] = (
        "private player note: NEVER_CONTRACT_PRIVATE_TEXT"
    )
    report["contractSnapshotHash"] = canonical_content_hash(contract)
    warning = next(
        result
        for result in report["contractResults"]
        if result["obligationId"] == "state-evolution-hooks"
    )
    warning["message"] = "private player note: NEVER_PRIVATE_PLAYER_TEXT"
    warning["repairHint"] = "raw prompt excerpt: NEVER_RAW_PROMPT_TEXT"
    report["summary"]["prepareVisible"] = "FULL_DRAFT_CONTENT_SENTINEL"
    report["summary"]["runVisible"] = "private player note: NEVER_RUN_PRIVATE_TEXT"
    report["summary"]["repairPriority"] = [
        "private player note: NEVER_PRIORITY_PRIVATE_TEXT"
    ]

    result = tools.seal_scenario_bundle(
        {"draftId": draft["id"], "sealId": "seal-redacted-summary"},
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "workbench_not_ready"
    blocker_reasons = {
        blocker["reason"]
        for blocker in result["readiness"]["blockers"]
        if isinstance(blocker, dict)
    }
    assert "invalid_playability_contract" in blocker_reasons
    assert "invalid_semantic_gate_report" in blocker_reasons
    assert "sealedScenarioBundle" not in workspace["buildWorkspace"]
    result_text = json.dumps(result, ensure_ascii=False)
    for forbidden in (
        "NEVER_CONTRACT_PRIVATE_TEXT",
        "NEVER_PRIVATE_PLAYER_TEXT",
        "NEVER_RAW_PROMPT_TEXT",
        "FULL_DRAFT_CONTENT_SENTINEL",
        "NEVER_RUN_PRIVATE_TEXT",
        "NEVER_PRIORITY_PRIVATE_TEXT",
    ):
        assert forbidden not in result_text


def test_seal_scenario_bundle_rejects_private_scope_without_leaking(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = _ready_workspace_with_current_playability_records()
    draft = workspace["draftVersions"][0]
    report = workspace["buildWorkbench"]["playability"]["semanticGateReports"][0]
    warning = next(
        result
        for result in report["contractResults"]
        if result["obligationId"] == "state-evolution-hooks"
    )
    warning["scope"] = {
        "kind": "unit",
        "unitId": "private player note: NEVER_SCOPE_PRIVATE_TEXT",
        "memberId": "gate-vault-member",
    }

    result = tools.seal_scenario_bundle(
        {"draftId": draft["id"], "sealId": "seal-redacted-scope"},
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "workbench_not_ready"
    blocker_reasons = {
        blocker["reason"]
        for blocker in result["readiness"]["blockers"]
        if isinstance(blocker, dict)
    }
    assert "invalid_semantic_gate_report" in blocker_reasons
    assert "sealedScenarioBundle" not in workspace["buildWorkspace"]
    result_text = json.dumps(result, ensure_ascii=False)
    assert "NEVER_SCOPE_PRIVATE_TEXT" not in result_text
    assert "gate-vault-member" not in result_text


def test_seal_scenario_bundle_writes_generation_contract_when_present(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = _ready_workspace_with_current_playability_records(
        include_generation_contract=True,
    )
    draft = workspace["draftVersions"][0]

    result = tools.seal_scenario_bundle(
        {"draftId": draft["id"], "sealId": "seal-generation"},
        workspace,
    )

    assert result["ok"] is True
    package_path = Path(workspace["buildWorkspace"]["sealedScenarioBundle"]["path"])
    reader = ArtifactPackageReader(package_path)
    members_by_id = {member.id: member for member in reader.all_members()}
    generation_member = members_by_id["quality.generation-contract"]
    assert generation_member.path == "generation/generation-contract.json"
    assert generation_member.role == "generation-contract"
    assert generation_member.read_priority == "on-demand"
    assert generation_member.visibility == "group"

    with ZipFile(package_path, "r") as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
    read_profiles = package_document["readProfiles"]
    with ZipFile(package_path, "r") as archive:
        generation_contract = json.loads(
            archive.read("generation/generation-contract.json").decode("utf-8")
        )

    assert generation_contract == (
        workspace["buildWorkbench"]["playability"]["generationContracts"][0]
    )
    assert read_profiles["prepare"]["read"][-2:] == [
        {"ref": "quality.play-unit-graph", "inline": "none"},
        {"ref": "quality.generation-contract", "inline": "none"},
    ]
    assert read_profiles["run"]["read"][-2:] == [
        {"ref": "scenario.main", "inline": "none"},
        {"ref": "quality.generation-contract", "inline": "none"},
    ]


def test_seal_freeform_with_empty_graph_keeps_prepare_contract_and_self_build_default(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'freeform-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    scenario = flexible_scenario_draft()
    workspace = _ready_workspace_with_current_playability_records(
        scenario=scenario,
        empty_graph=True,
    )
    draft = workspace["draftVersions"][0]

    result = tools.seal_scenario_bundle(
        {"draftId": draft["id"], "sealId": "seal-freeform"},
        workspace,
    )

    assert result["ok"] is True
    assert result["validationReport"]["status"] == "valid"
    package_path = Path(workspace["buildWorkspace"]["sealedScenarioBundle"]["path"])
    reader = ArtifactPackageReader(package_path)
    roles = {member.role for member in reader.all_members()}
    assert {
        "scenario",
        "scenario-lobby",
        "scenario-player-setup",
        "validation-report",
    } <= roles
    with ZipFile(package_path, "r") as archive:
        packaged_scenario = json.loads(
            archive.read("content/scenario.json").decode("utf-8")
        )
        lobby = json.loads(archive.read("content/lobby.json").decode("utf-8"))
        player_setup = json.loads(
            archive.read("content/player-setup.json").decode("utf-8")
        )
        graph = json.loads(
            archive.read("design/play-unit-graph.json").decode("utf-8")
        )

    assert packaged_scenario == scenario
    assert graph["units"] == []
    assert lobby["contentMode"] == "freeform"
    assert lobby["briefSpoilerFree"] == scenario["playerSetup"]["briefSpoilerFree"]
    assert lobby["castingOptions"] == []
    assert player_setup == {"playerSetup": scenario["playerSetup"]}


def test_seal_toolkit_generator_keeps_worldgen_and_generation_contract_path(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'toolkit-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    scenario = flexible_scenario_draft("toolkit-generator")
    workspace = _ready_workspace_with_current_playability_records(
        include_generation_contract=True,
        scenario=scenario,
    )
    draft = workspace["draftVersions"][0]

    result = tools.seal_scenario_bundle(
        {"draftId": draft["id"], "sealId": "seal-toolkit"},
        workspace,
    )

    assert result["ok"] is True
    package_path = Path(workspace["buildWorkspace"]["sealedScenarioBundle"]["path"])
    reader = ArtifactPackageReader(package_path)
    members_by_id = {member.id: member for member in reader.all_members()}
    assert members_by_id["quality.generation-contract"].role == "generation-contract"
    with ZipFile(package_path, "r") as archive:
        lobby = json.loads(archive.read("content/lobby.json").decode("utf-8"))
        generation_contract = json.loads(
            archive.read("generation/generation-contract.json").decode("utf-8")
        )

    assert lobby["contentMode"] == "toolkit-generator"
    assert lobby["worldGenProtocol"] == scenario["meta"]["worldGenProtocol"]
    assert generation_contract == (
        workspace["buildWorkbench"]["playability"]["generationContracts"][0]
    )


def test_seal_scenario_bundle_keeps_lobby_spoiler_safe_player_setup_separate(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    scenario = scenario_draft()
    scenario["playerSetup"]["privateSpoiler"] = "The dragon is already awake."
    scenario["playerSetup"]["secretObjective"] = "Hide the wyrm key."
    workspace = {
        "buildWorkspace": {
            "confirmationLedger": build_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [canon_fidelity_report()]},
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": scenario,
                "validation": validation_ok("scenario"),
            }
        ],
    }

    result = tools.seal_scenario_bundle(
        {"draftId": "draft_scn_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    [artifact] = scenario_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        lobby = json.loads(archive.read("content/lobby.json").decode("utf-8"))
        player_setup = json.loads(
            archive.read("content/player-setup.json").decode("utf-8")
        )
    assert "playerSetup" not in lobby
    assert "privateSpoiler" not in json.dumps(lobby, ensure_ascii=False)
    assert "secretObjective" not in json.dumps(lobby, ensure_ascii=False)
    assert player_setup["playerSetup"]["privateSpoiler"] == (
        "The dragon is already awake."
    )
    assert "secretObjective" not in json.dumps(player_setup, ensure_ascii=False)


def test_seal_scenario_bundle_vendors_referenced_library_artifacts(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=validator,
        
    )
    background_path = write_background_package_bundle(
        tmp_path / "old-city.artifact-package.zip"
    )
    rule_path = write_rule_package_bundle(tmp_path / "risk-die.artifact-package.zip")
    background_manifest = ArtifactPackageReader(background_path).manifest().to_json_dict()
    rule_manifest = ArtifactPackageReader(rule_path).manifest().to_json_dict()
    background_artifact_id = add_library_artifact(
        engine,
        "background-package",
        background_path,
        background_manifest,
    )
    rule_artifact_id = add_library_artifact(
        engine,
        "rule-package",
        rule_path,
        rule_manifest,
    )
    scenario = scenario_draft()
    scenario["meta"]["backgroundPackages"] = [
        {"package": "old-city", "version": "0.1.0"}
    ]
    scenario["meta"]["rulePackages"] = [
        {"package": "risk-die", "version": "0.1.0"}
    ]
    workspace = {
        "buildWorkspace": {
            "confirmationLedger": build_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [canon_fidelity_report()]},
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": scenario,
                "validation": validation_ok("scenario"),
            }
        ],
    }

    result = tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "bundleId": "dragon-gate",
            "dependencyArtifactIds": [background_artifact_id, rule_artifact_id],
        },
        workspace,
    )

    assert result["ok"] is True
    [artifact] = scenario_artifacts(engine)
    bundle_path = Path(artifact["path"])
    with ZipFile(bundle_path, "r") as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        names = set(archive.namelist())

    assert "manifest.json" not in names
    assert [legacy_dependency_fields(dep) for dep in manifest["dependencies"]] == [
        {
            "role": "background-package",
            "package": "old-city",
            "version": "0.1.0",
            "file": "deps/old-city@0.1.0.bgpkg.json",
        },
        {
            "role": "rule-engine",
            "package": "rule-package",
            "version": "0.0.0",
            "file": "deps/rule-package@0.0.0.ruleengine/rule-package.ruleengine.json",
            "members": [
                "deps/rule-package@0.0.0.ruleengine/engine.py",
                "deps/rule-package@0.0.0.ruleengine/resolve-request.schema.json",
                "deps/rule-package@0.0.0.ruleengine/resolve-result.schema.json",
                "deps/rule-package@0.0.0.ruleengine/rules.md",
                "deps/rule-package@0.0.0.ruleengine/content/moves.json",
            ],
        },
    ]
    assert scenario_artifacts(engine)[0]["manifest"]["dependencies"] == (
        manifest["dependencies"]
    )
    assert "content/scenario.json" in names
    assert "deps/old-city@0.1.0.bgpkg.json" in names
    assert "deps/rule-package@0.0.0.ruleengine/rule-package.ruleengine.json" in names
    assert "deps/rule-package@0.0.0.ruleengine/engine.py" in names
    assert "deps/rule-package@0.0.0.ruleengine/resolve-request.schema.json" in names
    assert "deps/rule-package@0.0.0.ruleengine/resolve-result.schema.json" in names
    assert "deps/rule-package@0.0.0.ruleengine/rules.md" in names
    assert "deps/rule-package@0.0.0.ruleengine/content/moves.json" in names
    assert {
        "deps/old-city@0.1.0.bgpkg.json",
        "deps/rule-package@0.0.0.ruleengine/rule-package.ruleengine.json",
        "deps/rule-package@0.0.0.ruleengine/engine.py",
        "deps/rule-package@0.0.0.ruleengine/resolve-request.schema.json",
        "deps/rule-package@0.0.0.ruleengine/resolve-result.schema.json",
        "deps/rule-package@0.0.0.ruleengine/rules.md",
        "deps/rule-package@0.0.0.ruleengine/content/moves.json",
    } <= {member["path"] for member in members}


def test_seal_scenario_bundle_accepts_v1_background_package_dependency(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    background_workspace = {
        "buildWorkspace": {"confirmationLedger": background_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "title": "Old City",
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
    }
    background_result = tools.seal_background_package(
        {"draftId": "draft_bg_1", "bundleId": "old-city"},
        background_workspace,
    )
    assert background_result["ok"] is True
    background_artifact_id = background_result["backgroundPackage"]["artifactId"]
    scenario_workspace = {
        "buildWorkspace": {
            "confirmationLedger": build_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [canon_fidelity_report()]},
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": scenario_draft(),
                "validation": validation_ok("scenario"),
            }
        ],
    }

    result = tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "bundleId": "dragon-gate",
            "dependencyArtifactIds": [background_artifact_id],
        },
        scenario_workspace,
    )

    assert result["ok"] is True
    [artifact] = scenario_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        names = set(archive.namelist())
        payload = json.loads(
            archive.read("deps/old-city@0.1.0.bgpkg.json").decode("utf-8")
        )
    assert [legacy_dependency_fields(dep) for dep in manifest["dependencies"]] == [
        {
            "role": "background-package",
            "package": "old-city",
            "version": "0.1.0",
            "file": "deps/old-city@0.1.0.bgpkg.json",
        }
    ]
    assert_dependency_paths_have_members(manifest, members, names)
    assert payload == background_package_draft()


def test_seal_scenario_bundle_rejects_duplicate_v1_background_dependency_targets(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    first_workspace = {
        "buildWorkspace": {"confirmationLedger": background_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "title": "Old City",
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
    }
    second_package = background_package_draft()
    second_package["canon"]["summaries"][0]["summary"] = "A different copy."
    second_workspace = {
        "buildWorkspace": {
            "confirmationLedger": background_confirmation_ledger("draft_bg_2")
        },
        "draftVersions": [
            {
                "id": "draft_bg_2",
                "draftType": "background-package",
                "version": 1,
                "title": "Old City Alternate",
                "content": second_package,
                "validation": validation_ok("background-package"),
            }
        ],
    }
    first_result = tools.seal_background_package(
        {"draftId": "draft_bg_1", "bundleId": "old-city-a"},
        first_workspace,
    )
    second_result = tools.seal_background_package(
        {"draftId": "draft_bg_2", "bundleId": "old-city-b"},
        second_workspace,
    )
    assert first_result["ok"] is True
    assert second_result["ok"] is True
    scenario_workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "bundleId": "dragon-gate",
            "dependencyArtifactIds": [
                first_result["backgroundPackage"]["artifactId"],
                second_result["backgroundPackage"]["artifactId"],
            ],
        },
        scenario_workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "dependency_member_target_collision"
    assert result["target"] == "deps/old-city@0.1.0.bgpkg.json"
    assert result["artifactId"] == second_result["backgroundPackage"]["artifactId"]
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_tampered_v1_background_dependency_member(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    background_workspace = {
        "buildWorkspace": {"confirmationLedger": background_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
    }
    background_result = tools.seal_background_package(
        {"draftId": "draft_bg_1", "bundleId": "old-city"},
        background_workspace,
    )
    background_artifact_id = background_result["backgroundPackage"]["artifactId"]
    [background_artifact] = artifacts_of_kind(engine, "background-package")
    replace_zip_member(
        Path(background_artifact["path"]),
        "content/background-package.json",
        json.dumps({"meta": {"id": "old-city", "version": "0.1.0"}, "tampered": True}),
    )
    refresh_artifact_hash(engine, background_artifact_id)
    scenario_workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "bundleId": "dragon-gate",
            "dependencyArtifactIds": [background_artifact_id],
        },
        scenario_workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "dependency_member_integrity_failed"
    assert result["artifactId"] == background_artifact_id
    assert scenario_artifacts(engine) == []


def test_seal_scenario_bundle_accepts_v1_rule_package_dependency(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    rule_workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "title": "Risk Die",
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }
    rule_result = tools.seal_rule_package(
        {"draftId": "draft_rule_1", "bundleId": "risk-die"},
        rule_workspace,
    )
    assert rule_result["ok"] is True
    rule_artifact_id = rule_result["rulePackage"]["artifactId"]
    scenario_workspace = {
        "buildWorkspace": {
            "confirmationLedger": build_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [canon_fidelity_report()]},
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": scenario_draft(),
                "validation": validation_ok("scenario"),
            }
        ],
    }

    result = tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "bundleId": "dragon-gate",
            "dependencyArtifactIds": [rule_artifact_id],
        },
        scenario_workspace,
    )

    assert result["ok"] is True
    [artifact] = scenario_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        names = set(archive.namelist())
        package = json.loads(
            archive.read(
                "deps/risk-die@0.1.0.ruleengine/risk-die.ruleengine.json"
            ).decode("utf-8")
        )
        engine_py = archive.read(
            "deps/risk-die@0.1.0.ruleengine/engine.py"
        ).decode("utf-8")
        rules_md = archive.read(
            "deps/risk-die@0.1.0.ruleengine/rules.md"
        ).decode("utf-8")
        moves = json.loads(
            archive.read("deps/risk-die@0.1.0.ruleengine/content/moves.json").decode(
                "utf-8"
            )
        )
    assert [legacy_dependency_fields(dep) for dep in manifest["dependencies"]] == [
        {
            "role": "rule-engine",
            "package": "risk-die",
            "version": "0.1.0",
            "file": "deps/risk-die@0.1.0.ruleengine/risk-die.ruleengine.json",
            "members": [
                "deps/risk-die@0.1.0.ruleengine/engine.py",
                "deps/risk-die@0.1.0.ruleengine/resolve-request.schema.json",
                "deps/risk-die@0.1.0.ruleengine/resolve-result.schema.json",
                "deps/risk-die@0.1.0.ruleengine/rules.md",
                "deps/risk-die@0.1.0.ruleengine/content/moves.json",
            ],
        }
    ]
    dependency = manifest["dependencies"][0]
    assert len(dependency["sha256"]) == 64
    assert dependency["sha256"] != "0" * 64
    assert dependency["memberPrefix"] == "dependency.rule.1"
    assert dependency["ruleEngine"] == {
        "runtime": {"entryMemberId": "dependency.rule.1.member.1"},
        "schemas": {
            "resolveRequestMemberId": "dependency.rule.1.member.2",
            "resolveResultMemberId": "dependency.rule.1.member.3",
        },
    }
    dependency_members = {
        member["id"]: member
        for member in members
        if member["id"].startswith("dependency.rule.1")
    }
    assert dependency_members
    assert all(
        member_audiences(member) == [{"audience": "group"}]
        for member in dependency_members.values()
    )
    assert_dependency_paths_have_members(manifest, members, names)
    assert package == rule_package_draft_with_bodies()
    assert "'source': 'draft'" in engine_py
    assert rules_md == "# Risk Die\nRoll one die from the validated draft."
    assert moves == [{"id": "draft-push"}]


def test_seal_scenario_bundle_rejects_tampered_v1_rule_dependency_member(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    rule_workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }
    rule_result = tools.seal_rule_package(
        {"draftId": "draft_rule_1", "bundleId": "risk-die"},
        rule_workspace,
    )
    rule_artifact_id = rule_result["rulePackage"]["artifactId"]
    [rule_artifact] = artifacts_of_kind(engine, "rule-package")
    replace_zip_member(
        Path(rule_artifact["path"]),
        "content/engine.py",
        "def resolve(request, state):\n    return {'ok': False, 'tampered': True}\n",
    )
    refresh_artifact_hash(engine, rule_artifact_id)
    scenario_workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "bundleId": "dragon-gate",
            "dependencyArtifactIds": [rule_artifact_id],
        },
        scenario_workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "dependency_member_integrity_failed"
    assert result["artifactId"] == rule_artifact_id
    assert scenario_artifacts(engine) == []


def test_seal_scenario_bundle_rejects_v1_rule_dependency_target_collision(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    rule_workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }
    rule_result = tools.seal_rule_package(
        {"draftId": "draft_rule_1", "bundleId": "risk-die"},
        rule_workspace,
    )
    rule_artifact_id = rule_result["rulePackage"]["artifactId"]
    [rule_artifact] = artifacts_of_kind(engine, "rule-package")

    def collide_with_engine(members_json: dict) -> None:
        for member in members_json["members"]:
            if member["id"] == "rule.content.1":
                member["path"] = "engine.py"
                return
        raise AssertionError("rule.content.1 missing")

    replace_members_json(Path(rule_artifact["path"]), collide_with_engine)
    refresh_artifact_hash(engine, rule_artifact_id)
    scenario_workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "bundleId": "dragon-gate",
            "dependencyArtifactIds": [rule_artifact_id],
        },
        scenario_workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "dependency_member_target_collision"
    assert result["artifactId"] == rule_artifact_id
    assert scenario_artifacts(engine) == []


def test_seal_background_package_bundle_verifies_registers_and_updates_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "buildWorkspace": {
            "draftArtifacts": {
                "background-package": {
                    "draftId": "draft_bg_1",
                    "version": 1,
                    "title": "Old City",
                }
            },
            "confirmationLedger": background_confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "title": "Old City",
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
        "summaries": [{"summary": "Author confirmed the city canon."}],
    }

    result = tools.seal_background_package(
        {"draftId": "draft_bg_1", "bundleId": "old-city"},
        workspace,
    )

    assert result["ok"] is True
    artifact_id = result["backgroundPackage"]["artifactId"]
    assert "path" not in result["backgroundPackage"]
    assert result["backgroundPackage"]["kind"] == "artifact-package"
    assert result["backgroundPackage"]["domainType"] == "background-package"
    assert result["backgroundPackage"]["packageFormatVersion"] == ARTIFACT_FORMAT_VERSION
    assert result["backgroundPackage"]["packageKind"] == "artifact-package"
    assert result["backgroundPackage"]["stageProducedBy"] == "build"
    assert result["backgroundPackage"]["stageHandoffTo"] == "none"
    assert result["backgroundPackage"]["primaryMemberId"] == "background.main"
    assert result["backgroundPackage"]["manifest"]["domainType"] == "background-package"
    assert result["backgroundPackage"]["manifest"]["primaryMemberId"] == (
        "background.main"
    )
    assert "bundleStatus" not in result["backgroundPackage"]
    assert "bundleManifest" not in result["backgroundPackage"]
    assert str(tmp_path) not in json.dumps(result["backgroundPackage"])
    [artifact] = artifacts_of_kind(engine, "background-package")
    assert artifact["id"] == artifact_id
    assert artifact["kind"] == "artifact-package"
    assert artifact["domain_type"] == "background-package"
    assert artifact["package_format_version"] == ARTIFACT_FORMAT_VERSION
    assert artifact["package_kind"] == "artifact-package"
    assert artifact["stage_produced_by"] == "build"
    assert artifact["stage_handoff_to"] == "none"
    assert artifact["primary_member_id"] == "background.main"
    assert artifact["validation_status"] == "valid"
    assert artifact["source"] == {
        "type": "build-world-stage",
        "draftId": "draft_bg_1",
    }
    assert workspace["buildWorkspace"]["sealedBackgroundPackage"][
        "artifactId"
    ] == artifact_id

    bundle_path = Path(artifact["path"])
    reader = ArtifactPackageReader(bundle_path)
    with ZipFile(bundle_path, "r") as archive:
        names = set(archive.namelist())
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        ai_index = reader.raw_ai_index_document()
        package = json.loads(archive.read("content/background-package.json").decode("utf-8"))
        provenance = json.loads(
            archive.read("content/provenance-build.json").decode("utf-8")
        )
        index_md = archive.read("content/index.md").decode("utf-8")

    assert "manifest.json" not in names
    assert manifest["domainType"] == "background-package"
    assert manifest["stage"] == {"producedBy": "build", "handoffTo": "none"}
    assert manifest["primaryMemberId"] == "background.main"
    assert ai_index["readProfiles"]["prepare"]["readFirst"] == ["background.main"]
    assert all("audiences" in member for member in members)
    assert {member["id"] for member in members} >= {
        "background.main",
        "provenance.build",
        "validation.background-package",
        "index.human",
    }
    assert package == background_package_draft()
    assert provenance["draftId"] == "draft_bg_1"
    assert provenance["confirmationLedger"]["productType"] == "background-package"
    assert [
        item["kind"]
        for item in provenance["confirmationLedger"]["requiredConfirmations"]
    ] == [
        "background-package-scope",
        "background-package-canon-contents",
        "background-package-hard-constraints",
        "background-package-canon-fidelity",
    ]
    assert "content/background-package.json" in index_md
    reader = ArtifactPackageReader(bundle_path)
    group_audience = AudienceContext(group_id="100", roles=frozenset({"group"}))
    assert reader.ai_index(group_audience, "prepare")["readFirst"] == [
        "background.main"
    ]
    assert reader.read_member("background.main", group_audience).json == (
        background_package_draft()
    )


def test_seal_background_package_allows_workbench_side_product(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "buildWorkbench": {"session": {"status": "active"}, "reviewEvents": []},
        "buildWorkspace": {
            "draftArtifacts": {
                "background-package": {
                    "draftId": "draft_bg_1",
                    "version": 1,
                    "title": "Old City",
                }
            },
            "confirmationLedger": background_confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "title": "Old City",
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
    }
    accept_all_workbench_review_units(workspace, product_type="background-package")

    result = tools.seal_background_package({"draftId": "draft_bg_1"}, workspace)

    assert result["ok"] is True
    assert artifacts_of_kind(engine, "background-package")


def test_seal_background_package_rejects_unconfirmed_review_units(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    workspace = {
        "buildWorkbench": {"session": {"status": "active"}, "reviewEvents": []},
        "buildWorkspace": {
            "draftArtifacts": {
                "background-package": {
                    "draftId": "draft_bg_1",
                    "version": 1,
                    "title": "Old City",
                }
            },
            "confirmationLedger": background_confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "title": "Old City",
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
    }

    result = tools.seal_background_package({"draftId": "draft_bg_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "workbench_not_ready"
    assert any(
        blocker.get("reason") == "unshown_required_review_unit"
        and blocker.get("productType") == "background-package"
        and blocker.get("reviewUnitId")
        for blocker in result["readiness"]["blockers"]
    )
    assert artifacts_of_kind(engine, "background-package") == []


def test_seal_rule_package_bundle_writes_draft_engine_members_verifies_and_registers(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    rule_bridge = PassingRulePackageVerificationBridge()
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=rule_bridge,
    )
    workspace = {
        "buildWorkspace": {
            "draftArtifacts": {
                "rule-package": {
                    "draftId": "draft_rule_1",
                    "version": 1,
                    "title": "Risk Die",
                }
            },
            "confirmationLedger": rule_confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "title": "Risk Die",
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package(
        {"draftId": "draft_rule_1", "bundleId": "risk-die"},
        workspace,
    )

    assert result["ok"] is True
    artifact_id = result["rulePackage"]["artifactId"]
    assert "path" not in result["rulePackage"]
    assert result["rulePackage"]["kind"] == "artifact-package"
    assert result["rulePackage"]["domainType"] == "rule-package"
    assert result["rulePackage"]["packageFormatVersion"] == ARTIFACT_FORMAT_VERSION
    assert result["rulePackage"]["packageKind"] == "artifact-package"
    assert result["rulePackage"]["stageProducedBy"] == "build"
    assert result["rulePackage"]["stageHandoffTo"] == "none"
    assert result["rulePackage"]["primaryMemberId"] == "rule.entry"
    assert result["rulePackage"]["manifest"]["domainType"] == "rule-package"
    assert result["rulePackage"]["manifest"]["primaryMemberId"] == "rule.entry"
    assert "bundleStatus" not in result["rulePackage"]
    assert "bundleManifest" not in result["rulePackage"]
    assert str(tmp_path) not in json.dumps(result["rulePackage"])
    [artifact] = artifacts_of_kind(engine, "rule-package")
    assert artifact["id"] == artifact_id
    assert artifact["kind"] == "artifact-package"
    assert artifact["domain_type"] == "rule-package"
    assert artifact["package_format_version"] == ARTIFACT_FORMAT_VERSION
    assert artifact["package_kind"] == "artifact-package"
    assert artifact["stage_produced_by"] == "build"
    assert artifact["stage_handoff_to"] == "none"
    assert artifact["primary_member_id"] == "rule.entry"
    assert artifact["validation_status"] == "valid"
    assert workspace["buildWorkspace"]["sealedRulePackage"]["artifactId"] == artifact_id
    assert workspace["buildWorkspace"]["sealedRulePackage"][
        "rulePackageVerification"
    ] == {
        "ok": True,
        "summary": "Rule examples 1/1, content examples 1/1.",
        "exampleCount": 1,
        "contentExampleCount": 1,
    }

    bundle_path = Path(artifact["path"])
    reader = ArtifactPackageReader(bundle_path)
    with ZipFile(bundle_path, "r") as archive:
        names = set(archive.namelist())
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        manifest = package_document["manifest"]
        members = package_document["members"]
        ai_index = reader.raw_ai_index_document()
        package = json.loads(archive.read("content/rule-package.json").decode("utf-8"))
        provenance = json.loads(
            archive.read("content/provenance-build.json").decode("utf-8")
        )
        verification = json.loads(
            archive.read("audit/rule-package-verification.json").decode("utf-8")
        )
        engine_py = archive.read("content/engine.py").decode("utf-8")
        rules_md = archive.read("content/rules.md").decode("utf-8")
        moves = json.loads(archive.read("content/moves.json").decode("utf-8"))

    assert "manifest.json" not in names
    assert manifest["domainType"] == "rule-package"
    assert manifest["stage"] == {"producedBy": "build", "handoffTo": "none"}
    assert manifest["primaryMemberId"] == "rule.entry"
    assert manifest["capabilities"]["ruleEngine"]["runtime"]["entryMemberId"] == (
        "rule.entry"
    )
    assert ai_index["readProfiles"]["run"]["readFirst"] == [
        "rule.manifest",
        "rule.entry",
        "rule.resolve-request-schema",
        "rule.resolve-result-schema",
    ]
    assert all("audiences" in member for member in members)
    assert {member["id"] for member in members} >= {
        "rule.manifest",
        "rule.entry",
        "rule.doc",
        "rule.resolve-request-schema",
        "rule.resolve-result-schema",
        "provenance.build",
        "validation.rule-package",
        "audit.rule-package-verification",
    }
    assert package == rule_package_draft_with_bodies()
    assert provenance["confirmationLedger"]["productType"] == "rule-package"
    assert [
        item["kind"]
        for item in provenance["confirmationLedger"]["requiredConfirmations"]
    ] == [
        "rule-package-input-scope",
        "rule-package-mechanics-full",
        "rule-package-content-catalog-runtime-extensible",
        "rule-package-worked-examples-coverage",
        "rule-package-overrides-conflicts",
    ]
    assert provenance["rulePackageVerification"] == {
        "ok": True,
        "summary": "Rule examples 1/1, content examples 1/1.",
        "exampleCount": 1,
        "contentExampleCount": 1,
    }
    assert verification == provenance["rulePackageVerification"]
    assert "stdout" not in provenance["rulePackageVerification"]
    assert "stderr" not in provenance["rulePackageVerification"]
    assert "command" not in provenance["rulePackageVerification"]
    assert "examples" not in provenance["rulePackageVerification"]
    assert "contentExamples" not in provenance["rulePackageVerification"]
    assert "errors" not in provenance["rulePackageVerification"]
    assert "def resolve(" in engine_py
    assert "'source': 'draft'" in engine_py
    assert rules_md == "# Risk Die\nRoll one die from the validated draft."
    assert moves == [{"id": "draft-push"}]
    assert len(rule_bridge.calls) == 1
    assert not rule_bridge.calls[0].exists()
    assert rule_bridge.calls[0].parent.name.startswith(
        ".rule-package-source-verification-"
    )
    assert not any(bundle_path.parent.glob(".rule-package-source-verification*"))
    assert artifact["source"]["rulePackageVerification"] == {
        "ok": True,
        "summary": "Rule examples 1/1, content examples 1/1.",
        "exampleCount": 1,
        "contentExampleCount": 1,
    }

    reader = ArtifactPackageReader(bundle_path)
    group_audience = AudienceContext(group_id="100", roles=frozenset({"group"}))
    assert reader.ai_index(group_audience, "run")["readFirst"] == [
        "rule.manifest",
        "rule.entry",
        "rule.resolve-request-schema",
        "rule.resolve-result-schema",
    ]
    assert reader.read_member("rule.manifest", group_audience).json == (
        rule_package_draft_with_bodies()
    )


def test_seal_rule_package_allows_workbench_side_product(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    workspace = {
        "buildWorkbench": {"session": {"status": "active"}, "reviewEvents": []},
        "buildWorkspace": {
            "draftArtifacts": {
                "rule-package": {
                    "draftId": "draft_rule_1",
                    "version": 1,
                    "title": "Risk Die",
                }
            },
            "confirmationLedger": rule_confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "title": "Risk Die",
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }
    accept_all_workbench_review_units(workspace, product_type="rule-package")

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is True
    assert artifacts_of_kind(engine, "rule-package")


def test_seal_rule_package_rejects_unconfirmed_review_units(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    workspace = {
        "buildWorkbench": {"session": {"status": "active"}, "reviewEvents": []},
        "buildWorkspace": {
            "draftArtifacts": {
                "rule-package": {
                    "draftId": "draft_rule_1",
                    "version": 1,
                    "title": "Risk Die",
                }
            },
            "confirmationLedger": rule_confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "title": "Risk Die",
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "workbench_not_ready"
    assert any(
        blocker.get("reason") == "unshown_required_review_unit"
        and blocker.get("productType") == "rule-package"
        and blocker.get("reviewUnitId")
        for blocker in result["readiness"]["blockers"]
    )
    assert artifacts_of_kind(engine, "rule-package") == []


def test_seal_rule_package_request_bodies_do_not_override_validated_draft(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "title": "Risk Die",
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package(
        {
            "draftId": "draft_rule_1",
            "bundleId": "risk-die",
            "engineSource": (
                "def resolve(request, state):\n"
                "    return {'ok': False, 'source': 'request-override'}\n\n"
                "def run_examples():\n"
                "    return []\n"
            ),
            "rulesText": "# Request Override",
            "fileContents": {"content/moves.json": [{"id": "request-override"}]},
        },
        workspace,
    )

    assert result["ok"] is True
    [artifact] = artifacts_of_kind(engine, "rule-package")
    with ZipFile(Path(artifact["path"]), "r") as archive:
        engine_py = archive.read("content/engine.py").decode("utf-8")
        rules_md = archive.read("content/rules.md").decode("utf-8")
        moves = json.loads(archive.read("content/moves.json").decode("utf-8"))

    assert "request-override" not in engine_py
    assert "'source': 'draft'" in engine_py
    assert rules_md == "# Risk Die\nRoll one die from the validated draft."
    assert moves == [{"id": "draft-push"}]


def test_seal_rule_package_reads_bodies_from_files_map(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    package = rule_package_draft()
    package["files"] = {
        "engine.py": (
            "def resolve(request, state):\n"
            "    return {'ok': True, 'source': 'files-map'}\n\n"
            "def run_examples():\n"
            "    return [{'desc': 'files map', 'passed': True}]\n"
        ),
        "rules.md": "# Risk Die\nRules from the files map.",
        "content/moves.json": [{"id": "files-map-push"}],
    }
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is True
    [artifact] = artifacts_of_kind(engine, "rule-package")
    with ZipFile(Path(artifact["path"]), "r") as archive:
        engine_py = archive.read("content/engine.py").decode("utf-8")
        rules_md = archive.read("content/rules.md").decode("utf-8")
        moves = json.loads(archive.read("content/moves.json").decode("utf-8"))

    assert "'source': 'files-map'" in engine_py
    assert rules_md == "# Risk Die\nRules from the files map.\n"
    assert moves == [{"id": "files-map-push"}]


def test_seal_rule_package_rejects_missing_engine_source_without_writing(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    package = rule_package_draft()
    package["rulesText"] = "# Risk Die\nRules are present."
    package["fileContents"] = {"content/moves.json": [{"id": "push"}]}
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_rule_package_engine_source",
        "draftId": "draft_rule_1",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert not (tmp_path / "artifacts" / "rule-package").exists()


def test_seal_rule_package_rejects_engine_without_required_exports(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    package = rule_package_draft()
    package["engineSource"] = (
        "def resolve(request, state):\n"
        "    return {'ok': True}\n"
    )
    package["rulesText"] = "# Risk Die\nRules are present."
    package["fileContents"] = {"content/moves.json": [{"id": "push"}]}
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "invalid_rule_package_engine_source",
        "draftId": "draft_rule_1",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert not (tmp_path / "artifacts" / "rule-package").exists()


def test_seal_rule_package_rejects_missing_rules_text_without_writing(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    package = rule_package_draft()
    package["engineSource"] = (
        "def resolve(request, state):\n"
        "    return {'ok': True}\n\n"
        "def run_examples():\n"
        "    return [{'desc': 'draft smoke', 'passed': True}]\n"
    )
    package["fileContents"] = {"content/moves.json": [{"id": "push"}]}
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_rule_package_rules_text",
        "draftId": "draft_rule_1",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert not (tmp_path / "artifacts" / "rule-package").exists()


def test_seal_rule_package_rejects_declared_member_without_body(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    package = rule_package_draft()
    package["engineSource"] = (
        "def resolve(request, state):\n"
        "    return {'ok': True}\n\n"
        "def run_examples():\n"
        "    return [{'desc': 'draft smoke', 'passed': True}]\n"
    )
    package["rulesText"] = "# Risk Die\nRules are present."
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_rule_package_member_body",
        "draftId": "draft_rule_1",
        "member": "content/moves.json",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert not (tmp_path / "artifacts" / "rule-package").exists()


def test_seal_rule_package_rejects_missing_member_body_with_request_bundle_id(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    package = rule_package_draft_with_bodies()
    package["data"] = ["risk-die.ruleengine.json"]
    package["fileContents"] = {"content/moves.json": [{"id": "draft-push"}]}
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package(
        {"draftId": "draft_rule_1", "bundleId": "renamed"},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "missing_rule_package_member_body",
        "draftId": "draft_rule_1",
        "member": "risk-die.ruleengine.json",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert "sealedRulePackage" not in workspace["buildWorkspace"]


def test_seal_rule_package_rejects_source_verification_failure(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    failing_bridge = FailingRulePackageVerificationBridge()
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=failing_bridge,
    )
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "rule_package_source_verification_failed"
    assert result["draftId"] == "draft_rule_1"
    assert result["report"] == {
        "ok": False,
            "summary": "瑙勫垯渚嬮\uE55B 0/1",
        "errors": ["run_examples() failed"],
        "exampleCount": 1,
        "contentExampleCount": 0,
    }
    assert len(failing_bridge.calls) == 1
    assert not failing_bridge.calls[0].exists()
    assert not any(
        (tmp_path / "artifacts" / "rule-package").glob(
            ".rule-package-source-verification*"
        )
    )
    assert artifacts_of_kind(engine, "rule-package") == []
    assert "sealedRulePackage" not in workspace["buildWorkspace"]


def test_seal_rule_package_rejects_truthy_malformed_ok(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    malformed_bridge = MalformedTruthyRulePackageVerificationBridge()
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=malformed_bridge,
    )
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "rule_package_source_verification_failed"
    assert result["report"] == {
        "ok": False,
        "summary": "Malformed verifier report.",
        "errors": ["invalid_rule_package_verification_report.ok"],
        "exampleCount": 1,
        "contentExampleCount": 0,
    }
    assert len(malformed_bridge.calls) == 1
    assert not malformed_bridge.calls[0].exists()
    assert artifacts_of_kind(engine, "rule-package") == []
    assert "sealedRulePackage" not in workspace["buildWorkspace"]


def test_seal_rule_package_bounds_source_verification_failure_payload(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    noisy_bridge = NoisyFailingRulePackageVerificationBridge()
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=noisy_bridge,
    )
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "rule_package_source_verification_failed"
    report = result["report"]
    assert set(report) == {
        "ok",
        "summary",
        "errors",
        "exampleCount",
        "contentExampleCount",
        "returncode",
    }
    assert report["ok"] is False
    assert len(report["summary"]) <= 500
    assert len(report["errors"]) <= 10
    assert all(isinstance(error, str) for error in report["errors"])
    assert all(len(error) <= 300 for error in report["errors"])
    assert report["exampleCount"] == 25
    assert report["contentExampleCount"] == 15
    assert report["returncode"] == 1
    assert "stdout" not in report
    assert "stderr" not in report
    assert "command" not in report
    assert "examples" not in report
    assert "contentExamples" not in report
    assert artifacts_of_kind(engine, "rule-package") == []
    assert "sealedRulePackage" not in workspace["buildWorkspace"]


def test_seal_rule_package_rejects_missing_source_verification_bridge(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_rule_package_verification_bridge",
        "draftId": "draft_rule_1",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert "sealedRulePackage" not in workspace["buildWorkspace"]
    assert not (tmp_path / "artifacts" / "rule-package").exists()


def test_seal_background_package_rejects_missing_confirmation_ledger(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
    }

    result = tools.seal_background_package({"draftId": "draft_bg_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_build_confirmation_ledger",
        "draftId": "draft_bg_1",
    }
    assert artifacts_of_kind(engine, "background-package") == []
    assert not (tmp_path / "artifacts" / "background-package").exists()


def test_seal_background_package_rejects_wrong_confirmation_product(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "buildWorkspace": {"confirmationLedger": build_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
    }

    result = tools.seal_background_package({"draftId": "draft_bg_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "invalid_build_confirmation_ledger_product",
        "draftId": "draft_bg_1",
        "productType": "scenario",
    }
    assert artifacts_of_kind(engine, "background-package") == []
    assert not (tmp_path / "artifacts" / "background-package").exists()


def test_seal_background_package_rejects_unconfirmed_canon_requirement(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    ledger = background_confirmation_ledger()
    ledger["requiredConfirmations"] = [
        item
        for item in ledger["requiredConfirmations"]
        if item["kind"] != "background-package-canon-fidelity"
    ]
    workspace = {
        "buildWorkspace": {"confirmationLedger": ledger},
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "content": background_package_draft(),
                "validation": validation_ok("background-package"),
            }
        ],
    }

    result = tools.seal_background_package({"draftId": "draft_bg_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_build_required_confirmation",
        "draftId": "draft_bg_1",
        "confirmation": "background-package-canon-fidelity",
    }
    assert artifacts_of_kind(engine, "background-package") == []
    assert not (tmp_path / "artifacts" / "background-package").exists()


def test_seal_background_package_rejects_pending_review_in_draft(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    package = background_package_draft()
    package["canon"]["entities"][0]["coreFacts"] = [
        {
            "id": "fact_gate_origin",
            "status": "pending-review",
            "summary": "The AI supplied an origin legend.",
        }
    ]
    workspace = {
        "buildWorkspace": {"confirmationLedger": background_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("background-package"),
            }
        ],
    }

    result = tools.seal_background_package({"draftId": "draft_bg_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "pending_review_in_draft",
        "draftId": "draft_bg_1",
        "path": "canon.entities[0].coreFacts[0].status",
    }
    assert artifacts_of_kind(engine, "background-package") == []
    assert not (tmp_path / "artifacts" / "background-package").exists()


def test_seal_rule_package_rejects_missing_confirmation_ledger(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_build_confirmation_ledger",
        "draftId": "draft_rule_1",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert not (tmp_path / "artifacts" / "rule-package").exists()


def test_seal_rule_package_uses_product_specific_confirmation_ledger(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    workspace = {
        "buildWorkspace": {
            "confirmationLedger": build_confirmation_ledger(),
            "confirmationLedgers": {
                "rule-package": rule_confirmation_ledger(),
            },
        },
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft_with_bodies(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is True
    [artifact] = artifacts_of_kind(engine, "rule-package")
    with ZipFile(Path(artifact["path"]), "r") as archive:
        provenance = json.loads(
            archive.read("content/provenance-build.json").decode("utf-8")
        )
    assert provenance["confirmationLedger"]["productType"] == "rule-package"


def test_seal_rule_package_rejects_unconfirmed_mechanics(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    ledger = rule_confirmation_ledger()
    ledger["requiredConfirmations"] = [
        item
        for item in ledger["requiredConfirmations"]
        if item["kind"] != "rule-package-mechanics-full"
    ]
    workspace = {
        "buildWorkspace": {"confirmationLedger": ledger},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_build_required_confirmation",
        "draftId": "draft_rule_1",
        "confirmation": "rule-package-mechanics-full",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert not (tmp_path / "artifacts" / "rule-package").exists()


def test_seal_rule_package_rejects_missing_validation_bridge_without_writing(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        
    )
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft(),
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_validation_bridge",
        "draftId": "draft_rule_1",
    }
    assert artifacts_of_kind(engine, "rule-package") == []
    assert not (tmp_path / "artifacts" / "rule-package").exists()


def test_seal_rule_package_ignores_unsafe_declared_members(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    package = rule_package_draft_with_bodies()
    package["data"] = [
        "../secret.json",
        "C:/x.json",
        "C:\\x.json",
        "folder/C:/x.json",
        "content/moves.json",
    ]
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is True
    [artifact] = artifacts_of_kind(engine, "rule-package")
    with ZipFile(Path(artifact["path"]), "r") as archive:
        names = set(archive.namelist())
    assert "../secret.json" not in names
    assert "C:/x.json" not in names
    assert "C:\\x.json" not in names
    assert "folder/C:/x.json" not in names
    assert "C/x.json" not in names
    assert "folder/C/x.json" not in names
    assert "content/moves.json" in names


def test_seal_rule_package_ignores_unsafe_draft_file_contents(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    package = rule_package_draft_with_bodies()
    package["data"] = ["content/moves.json"]
    package["fileContents"] = {
        "../secret.json": {"leak": True},
        "C:/x.json": {"leak": True},
        "C:\\x.json": {"leak": True},
        "folder/C:/x.json": {"leak": True},
        "content/moves.json": [{"id": "safe-draft-move"}],
    }
    workspace = {
        "buildWorkspace": {"confirmationLedger": rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": package,
                "validation": validation_ok("rule-package"),
            }
        ],
    }

    result = tools.seal_rule_package({"draftId": "draft_rule_1"}, workspace)

    assert result["ok"] is True
    [artifact] = artifacts_of_kind(engine, "rule-package")
    with ZipFile(Path(artifact["path"]), "r") as archive:
        names = set(archive.namelist())
        moves = json.loads(archive.read("content/moves.json").decode("utf-8"))
    assert "../secret.json" not in names
    assert "secret.json" not in names
    assert "C:/x.json" not in names
    assert "C:\\x.json" not in names
    assert "folder/C:/x.json" not in names
    assert "C/x.json" not in names
    assert "folder/C/x.json" not in names
    assert moves == [{"id": "safe-draft-move"}]


def test_seal_scenario_bundle_rejects_missing_draft_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = {"draftVersions": []}

    result = tools.seal_scenario_bundle({"draftId": "missing"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_not_found",
        "draftId": "missing",
    }
    assert scenario_artifacts(engine) == []
    assert "buildWorkspace" not in workspace


def test_seal_scenario_bundle_uses_current_scenario_draft_pointer(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "buildWorkspace": {
            "draftArtifacts": {
                "scenario": {"draftId": "draft_scn_1", "version": 1}
            },
            "confirmationLedger": build_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [canon_fidelity_report()]},
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario_draft(),
                "validation": validation_ok("scenario"),
            }
        ],
    }

    result = tools.seal_scenario_bundle({}, workspace)

    assert result["ok"] is True
    assert result["scenarioBundle"]["draftId"] == "draft_scn_1"
    [artifact] = scenario_artifacts(engine)
    assert artifact["source"]["draftId"] == "draft_scn_1"


def test_seal_scenario_bundle_rejects_missing_build_confirmation_ledger(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = validated_scenario_workspace()

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_build_confirmation_ledger",
        "draftId": "draft_scn_1",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_missing_canon_fidelity_report(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=None,
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_canon_fidelity_report",
        "draftId": "draft_scn_1",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_stale_canon_fidelity_report(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(draft_version=2),
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_canon_fidelity_report",
        "draftId": "draft_scn_1",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_failed_canon_fidelity_report(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    report = canon_fidelity_report()
    report["status"] = "needs-review"
    report["summary"] = "Source recall found unresolved missing facts."
    workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=report,
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "canon_fidelity_report_not_passed",
        "draftId": "draft_scn_1",
        "status": "needs-review",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_unconfirmed_build_milestone(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    ledger = build_confirmation_ledger()
    ledger["milestones"].pop("player_packaging")
    workspace = validated_scenario_workspace(
        ledger=ledger,
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_build_milestone_confirmation",
        "draftId": "draft_scn_1",
        "milestone": "player-packaging",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_stale_build_confirmation_ledger(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    ledger = build_confirmation_ledger(draft_id="draft_old")
    workspace = validated_scenario_workspace(
        ledger=ledger,
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "stale_build_confirmation",
        "draftId": "draft_scn_1",
        "confirmationDraftId": "draft_old",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_open_build_clearance_item(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    ledger = build_confirmation_ledger()
    ledger["clearanceItems"] = [
        {
            "id": "fact_mayor_name",
            "kind": "pending-review-fact",
            "status": "open",
            "severity": "blocking",
            "summary": "Mayor name was invented by the AI and still needs author review.",
            "sourceEventIds": ["sev_fact"],
        }
    ]
    workspace = validated_scenario_workspace(
        ledger=ledger,
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "open_build_clearance_item",
        "draftId": "draft_scn_1",
        "itemId": "fact_mayor_name",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_workspace_index_pending_fact(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
        workspace_index={
            "pendingFacts": [
                {
                    "id": "fact_gate_keeper",
                    "stage": "build",
                    "status": "open",
                    "summary": "Gate keeper title needs author confirmation.",
                }
            ]
        },
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "open_workspace_index_pending_fact",
        "draftId": "draft_scn_1",
        "itemId": "fact_gate_keeper",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_workspace_index_review_item(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
        workspace_index={
            "reviewItems": [
                {
                    "id": "review_density",
                    "stage": "build",
                    "status": "needs-review",
                    "summary": "Density warning must be handled or waived.",
                }
            ]
        },
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "open_workspace_index_review_item",
        "draftId": "draft_scn_1",
        "itemId": "review_density",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_pending_review_in_draft(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    scenario = scenario_draft()
    scenario["nodeGraph"] = {
        "nodes": [
            {
                "id": "gate-keeper",
                "coreFacts": [
                    {
                        "id": "fact_gate_keeper_name",
                        "status": "pending-review",
                        "summary": "The AI supplied a placeholder title.",
                    }
                ],
            }
        ]
    }
    workspace = validated_scenario_workspace(
        scenario=scenario,
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "pending_review_in_draft",
        "draftId": "draft_scn_1",
        "path": "nodeGraph.nodes[0].coreFacts[0].status",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_rejects_missing_validation_bridge_without_writing(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        
    )
    workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_validation_bridge",
        "draftId": "draft_scn_1",
    }
    assert scenario_artifacts(engine) == []
    assert not (tmp_path / "artifacts" / "scenario").exists()


def test_seal_scenario_bundle_does_not_require_legacy_bundle_bridge(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
    )
    workspace = validated_scenario_workspace(
        ledger=build_confirmation_ledger(),
        canon_report=canon_fidelity_report(),
    )

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is True
    [artifact] = scenario_artifacts(engine)
    assert artifact["kind"] == "artifact-package"
    assert artifact["validation_status"] == "valid"


def test_seal_scenario_bundle_rejects_missing_dependency_artifact_without_registering(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "buildWorkspace": {
            "confirmationLedger": build_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [canon_fidelity_report()]},
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario_draft(),
                "validation": validation_ok("scenario"),
            }
        ],
    }

    result = tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "dependencyArtifactIds": ["art_missing"],
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "dependency_artifact_not_found",
        "artifactId": "art_missing",
    }
    assert scenario_artifacts(engine) == []
    assert "sealedScenarioBundle" not in workspace["buildWorkspace"]


def test_build_sealing_rejects_unvalidated_drafts_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    cases = [
        (
            "scenario",
            tools.seal_scenario_bundle,
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario_draft(),
            },
            scenario_artifacts,
        ),
        (
            "background-package",
            tools.seal_background_package,
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "content": background_package_draft(),
            },
            lambda db_engine: artifacts_of_kind(db_engine, "background-package"),
        ),
        (
            "rule-package",
            tools.seal_rule_package,
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "content": rule_package_draft(),
            },
            lambda db_engine: artifacts_of_kind(db_engine, "rule-package"),
        ),
    ]

    for draft_type, seal, draft, artifact_reader in cases:
        workspace = {"draftVersions": [draft]}

        result = seal({"draftId": draft["id"]}, workspace)

        assert result == {
            "ok": False,
            "reason": "draft_not_validated",
            "draftId": draft["id"],
        }, draft_type
        assert artifact_reader(engine) == []
        assert "buildWorkspace" not in workspace


def test_build_sealing_rejects_failed_draft_validation_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario_draft(),
                "validation": {
                    "ok": False,
                    "schema": "scenario",
                    "errors": ["missing playerSetup"],
                },
            }
        ],
    }

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_validation_failed",
        "draftId": "draft_scn_1",
        "validation": {
            "ok": False,
            "schema": "scenario",
            "errors": ["missing playerSetup"],
        },
    }
    assert scenario_artifacts(engine) == []
    assert "buildWorkspace" not in workspace


def test_seal_scenario_bundle_rejects_failed_readiness_validation_without_registering(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        
    )
    validation = {
        "ok": False,
        "schema": "scenario",
        "errors": ["playerSetup is required for prepare-world handoff"],
        "warnings": [],
        "readiness": {
            "ok": False,
            "errors": ["playerSetup is required for prepare-world handoff"],
            "warnings": [],
        },
    }
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"meta": {"scenarioId": "dragon-gate"}},
                "validation": validation,
            }
        ],
    }

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_validation_failed",
        "draftId": "draft_scn_1",
        "validation": validation,
    }
    assert scenario_artifacts(engine) == []
    assert "buildWorkspace" not in workspace


def test_seal_scenario_bundle_rejects_validation_failure_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-build-seal.db'}")
    create_tables(engine)
    tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=False),
        
    )
    workspace = {
        "buildWorkspace": {
            "confirmationLedger": build_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [canon_fidelity_report()]},
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": scenario_draft(),
                "validation": validation_ok("scenario"),
            }
        ],
    }

    result = tools.seal_scenario_bundle({"draftId": "draft_scn_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "scenario_output_validation_failed"
    assert result["validationReport"]["status"] == "invalid"
    assert scenario_artifacts(engine) == []
    assert "sealedScenarioBundle" not in workspace["buildWorkspace"]


def test_freeform_casting_projections_still_strip_secret_objectives():
    scenario = {
        "meta": {"scenarioId": "freeform.strip", "contentMode": "freeform"},
        "hardConstraints": ["Respect declared boundaries."],
        "playerSetup": {
            "briefSpoilerFree": "An open road built together.",
            "castingOptions": [
                {
                    "id": "drifter",
                    "label": "The Drifter",
                    "kind": "self-build",
                    "secretObjective": {"goal": "NEVER_PROJECT_FREEFORM_SECRET"},
                }
            ],
        },
        "freeformContent": {"prose": ["Anything can happen."]},
    }

    lobby = scenario_lobby(scenario, "fallback")
    setup = scenario_player_setup(scenario)

    serialized = json.dumps({"lobby": lobby, "playerSetup": setup}, ensure_ascii=False)
    assert "NEVER_PROJECT_FREEFORM_SECRET" not in serialized
    assert lobby["castingOptions"][0]["label"] == "The Drifter"
    assert "secretObjective" not in setup["playerSetup"]["castingOptions"][0]


def test_player_setup_projects_explicit_casting_and_safe_pregen_carriers():
    scenario = {
        "meta": {"scenarioId": "crossing"},
        "playerSetup": {
            "castingOptions": [
                {
                    "id": "courier",
                    "label": "The Courier",
                    "kind": "pregen",
                    "pregenRef": "pc.courier",
                    "secretObjective": {"goal": "NEVER_PROJECT_THIS_SECRET"},
                    "characterCreation": {
                        "template": {
                            "role": "courier",
                            "private": {
                                "secretObjective": {
                                    "goal": "NEVER_PROJECT_NESTED_SECRET"
                                }
                            },
                        }
                    },
                }
            ]
        },
        "localCanon": {
            "entities": [
                {
                    "id": "pc.courier",
                    "type": "character",
                    "name": "Mara Vale",
                    "summary": "A trusted courier.",
                    "coreFacts": [
                        {
                            "key": "title",
                            "value": "courier",
                            "evidence": "NEVER_PROJECT_SOURCE_EVIDENCE",
                        }
                    ],
                    "stats": {"resolve": 4},
                    "attributes": {
                        "home": "North Gate",
                        "secretObjective": "NEVER_PROJECT_ENTITY_SECRET",
                    },
                    "textureFacts": [{"content": "NEVER_PROJECT_TEXTURE"}],
                    "audience": ["pc.courier"],
                    "provenance": "canon",
                }
            ]
        },
    }

    lobby = scenario_lobby(scenario, "fallback")
    setup = scenario_player_setup(scenario)

    assert lobby["castingOptions"][0]["label"] == "The Courier"
    assert "secretObjective" not in lobby["castingOptions"][0]
    assert "secretObjective" not in setup["playerSetup"]["castingOptions"][0]
    assert setup["pregenCharacters"] == {
        "pc.courier": {
            "name": "Mara Vale",
            "sheet": {
                "id": "pc.courier",
                "name": "Mara Vale",
                "summary": "A trusted courier.",
                "coreFacts": [{"key": "title", "value": "courier"}],
                "attributes": {"home": "North Gate"},
                "stats": {"resolve": 4},
            },
        }
    }
    serialized = json.dumps({"lobby": lobby, "playerSetup": setup})
    for forbidden in (
        "NEVER_PROJECT_THIS_SECRET",
        "NEVER_PROJECT_NESTED_SECRET",
        "NEVER_PROJECT_SOURCE_EVIDENCE",
        "NEVER_PROJECT_TEXTURE",
        "NEVER_PROJECT_ENTITY_SECRET",
    ):
        assert forbidden not in serialized
