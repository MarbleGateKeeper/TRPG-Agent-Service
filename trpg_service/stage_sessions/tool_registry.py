from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from trpg_service.ai.providers.base import ModelToolSpec
from trpg_service.stage_sessions.types import StageToolHandler

STAGE_KINDS = frozenset({"build-world", "prepare-world", "run-world"})
SHARED_STAGE = "shared"
DEFAULT_INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": True,
}


def _default_tool_descriptions() -> dict[str, str]:
    return {
        "update_workspace_summary": (
            "Save a compact long-context summary with source event ids after "
            "important decisions, research conclusions, or table agreements."
        ),
        "update_workspace_index": (
            "Save or revise compact long-session indexes: confirmed decisions, "
            "pending facts, open threads, and review items. Use after the AI "
            "has understood natural conversation; this does not advance a "
            "fixed workflow."
        ),
        "save_draft_version": (
            "Persist a versioned internal draft for long build/prepare work. "
            "Use this for recoverability, not as a user-visible rollback feature."
        ),
        "read_draft_version": (
            "Read a previously saved draft by draftId when revision or sealing "
            "needs the full draft body."
        ),
        "save_draft_section": (
            "Replace, create, or delete one section of the latest draft "
            "version by dot path and store the result as a new version. "
            "Prefer this over full save_*_draft calls when revising "
            "existing content."
        ),
        "read_draft_section": (
            "Read one section subtree of the latest draft by dot path, or "
            "the section directory (keys, types, sizes) when sectionPath is "
            "omitted. Prefer this over read_draft_version for large drafts."
        ),
        "register_authoring_material": (
            "Add an author-provided text, URL, artifact, or note to the material "
            "index without deciding its creative meaning for the user."
        ),
        "record_workspace_note": (
            "Store a short internal note for facts, concerns, pending issues, or "
            "conversation commitments that should survive prompt compaction."
        ),
        "import_bundle_as_draft": (
            "Import a visible sealed scenario, background-package, or rule-package "
            "artifact bundle back into an editable build-world draft for revision. "
            "Payload: artifactId, optional productType matching the package domainType."
        ),
        "read_conversation_events": (
            "Read current stage-session inbound user messages by page, especially "
            "unsummarized events, when long build/prepare context needs recovery "
            "before updating summaries or drafts."
        ),
        "read_stage_reference": (
            "Read one exact allowlisted source Skill reference document for the "
            "current stage by name after checking STAGE_PROFILE_REFERENCE_INDEX. "
            "Payload: name. The response is bounded and may be truncated."
        ),
        "inspect_artifact": (
            "Inspect artifact metadata and bundle manifest by artifactId before "
            "deciding whether it can be useful material. Stage-created artifacts "
            "from other groups are hidden."
        ),
        "list_artifact_candidates": (
            "List recent artifact candidates by contract such as scenario-to-prepare "
            "or prepared-to-run when users refer to a world/table without an artifact id. "
            "Defaults to the current group plus global/imported artifacts and returns "
            "metadata only; choose relevance yourself."
        ),
        "register_material_ref": (
            "Register a known URL or artifact as an unread material handle so it "
            "can be read later by materialId."
        ),
        "search_web": (
            "Search the configured service-owned web bridge when build, prepare, "
            "or run needs external research. Payload: query."
        ),
        "read_material": (
            "Read a registered material by materialId or explicit materialRef. "
            "For bundle artifacts, pass materialRef.member to read a specific "
            "manifest-declared member such as index.md, primary, carriedScenario, "
            "liveSave, vendored dependency files/members, or shards. "
            "Use after choosing which source is relevant. Stage-created artifacts "
            "from other groups are hidden."
        ),
        "list_message_attachments": (
            "List structured QQ image/file attachments from the current inbound "
            "stage message. This is an AI tool, not a QQ command. The response "
            "hides local paths and raw segment data."
        ),
        "import_message_attachment": (
            "Import one current-message QQ image/file attachment as a controlled "
            "material reference using its attachmentId. Use before reading or "
            "discussing participant-supplied media/files. The response does not "
            "expose local cache paths."
        ),
        "list_group_files": (
            "List QQ group files visible to the current group, optionally filtered "
            "by a natural-language query or folderId, when players ask you to find "
            "a group file. This is an AI tool, not a QQ command."
        ),
        "fetch_group_file": (
            "Get a QQ group file URL by fileId and busid, then register it as a "
            "material reference for later read_material. Only works in the current "
            "group context and does not expose local filesystem paths."
        ),
        "import_group_file_as_artifact": (
            "Download a QQ group file by fileId and busid, verify it is a "
            "service-created artifact-package zip, and register it as a "
            "group-scoped artifact. Use this for sealed package zips; other "
            "files should use material tools."
        ),
        "propose_artifact_delivery": (
            "Create an upload proposal for a service-registered artifact in the "
            "current QQ group after sealing a final build, prepare, or run artifact. "
            "The response hides local paths; ask players in natural language before "
            "recording confirmation."
        ),
        "record_artifact_delivery_confirmation": (
            "Record natural-language player confirmation or refusal for a proposed "
            "artifact group-file upload. Call this only after the AI has asked the "
            "group and a player has answered."
        ),
        "commit_artifact_group_upload": (
            "Upload a confirmed registered artifact to the current QQ group files "
            "through NapCat upload_group_file. Requires a confirmed proposal and "
            "rejects changed artifact snapshots."
        ),
        "commit_artifact_private_upload": (
            "Upload the original full package from a confirmed delivery proposal "
            "to the confirming or proposing QQ user through NapCat "
            "upload_private_file. Use when a requester needs a restorable backup "
            "that may contain GM or seat-private members."
        ),
        "read_artifact_delivery_status": (
            "Read a delivery proposal status without exposing local artifact paths."
        ),
        "save_scenario_draft": (
            "Save a build-world scenario draft after the AI has created or "
            "revised scenario JSON content. Payload: scenario."
        ),
        "validate_scenario_draft": (
            "Validate a saved scenario draft through the source Skill schema "
            "bridge and service-side prepare-handoff readiness checks before "
            "sealing."
        ),
        "save_background_package_draft": (
            "Save a build-world background-package draft for reusable canon, "
            "setting facts, or world-model material."
        ),
        "validate_background_package_draft": (
            "Validate a saved background-package draft before sealing a library "
            "product."
        ),
        "save_rule_package_draft": (
            "Save a build-world rule-package draft for reusable rules, rule "
            "engine metadata/source, content schemas, member file bodies, or "
            "rule docs."
        ),
        "validate_rule_package_draft": (
            "Validate a saved rule-package draft before sealing a library "
            "product."
        ),
        "record_build_confirmation": (
            "Record internal build-world evidence after the AI has shown "
            "substantive scenario, background-package, or rule-package content "
            "to the author and received an accepted/edited/resolved "
            "natural-language decision. Include productType when recording "
            "standalone background-package or rule-package evidence. This is "
            "a sealing ledger, not a QQ command or rollback feature."
        ),
        "update_decision_agenda": (
            "Register build-world decision agenda state such as open items, "
            "deferred/not-applicable decisions, or AI defaults as proposed in "
            "the same turn. Milestone and required ledger kinds still go "
            "through record_build_confirmation; the agenda derives decided "
            "from that confirmation ledger."
        ),
        "record_build_clearance": (
            "Record that a build-world pending-review fact, review item, "
            "risk, or warning was resolved or explicitly waived through "
            "natural conversation before sealing. Use this to clear the "
            "pre-seal ledger; do not present it as a user command."
        ),
        "record_canon_fidelity_report": (
            "Record a build-world canon-fidelity audit report after the AI "
            "has semantically checked the current scenario draft against "
            "author materials, confirmations, pending-review facts, and "
            "source Skill canon-fidelity rules. This records evidence and "
            "unblocks sealing only when the report passes; the service does "
            "not pretend to perform the semantic audit in code."
        ),
        "record_playability_contract": (
            "Record internal build-world evidence for the current draft's "
            "author-confirmed play promise, boundaries, and capabilities. "
            "draft metadata is auto-filled from the latest draft; supply only "
            "the contract body. This is not a QQ command."
        ),
        "record_play_unit_graph": (
            "Record internal build-world evidence for the current draft's "
            "playable decomposition into mixed, scoped, or composite units. "
            "draft metadata is auto-filled from the latest draft; supply only "
            "the contract body. This is not a QQ command."
        ),
        "record_generation_contract": (
            "Record internal build-world evidence for generation and "
            "randomization boundaries when random or procedural content "
            "exists. draft metadata is auto-filled from the latest draft; "
            "supply only the contract body. This is not a QQ command."
        ),
        "record_build_semantic_gate_report": (
            "Record internal build-world evidence for scoped semantic quality "
            "results, supporting evidence, and author repair hints. draft "
            "metadata is auto-filled from the latest draft; supply only the "
            "contract body. This is not a QQ command."
        ),
        "record_rule_package_verification_report": (
            "Record an internal build-world rule-package source-verification "
            "report for the current draft after source verifier evidence has "
            "been reviewed in the StageSession. This model-callable evidence "
            "tool stores compact examples/contentExamples/errors by draftId; "
            "it is not a QQ command and does not parse natural-language "
            "service commands."
        ),
        "record_camp_promotion": (
            "Append build-side promotionLog entries to a visible campaign camp "
            "artifact by writing a new immutable campaign package version. Use "
            "after promoted run-world extensions have been folded into a "
            "background or rule package version."
        ),
        "list_patch_proposals": (
            "List author edit patch proposals in the build workbench with compact "
            "status, sourceAnchor, authorEditedText, baseJsonPointer, and "
            "baseContentHash fields."
        ),
        "map_patch_proposal": (
            "Map one author edit patch proposal into JSON Patch operations and "
            "validate it immediately. Payload: proposalId and structuredPatch "
            'such as [{"op":"replace","path":"/scenes/0/title","value":"..."}]. '
            "Paths must stay under the proposal baseJsonPointer sourceAnchor."
        ),
        "seal_scenario_bundle": (
            "Package a validated build-world scenario draft into a scenario "
            "bundle artifact for prepare-world handoff only after the "
            "build confirmation ledger has all five source-skill milestone "
            "confirmations, required difficulty/rules/player-facing "
            "confirmations, a passing canon-fidelity report for the current "
            "draft, no open clearance items, no pending-review draft facts, "
            "and configured validation/bundle bridges. Pass dependencyArtifactIds "
            "when the scenario must vendor validated background-package or "
            "rule-package artifacts."
        ),
        "seal_background_package": (
            "Package a validated build-world background-package draft into a "
            "standalone reusable library artifact only after the internal "
            "build confirmation ledger uses productType background-package, "
            "records author confirmation of scope, canon contents, hard "
            "constraints, and canon-fidelity clearance, has no open clearance "
            "items or pending-review draft facts, and validation/bundle bridges "
            "are configured."
        ),
        "seal_rule_package": (
            "Package a validated build-world rule-package draft into a "
            "standalone reusable library artifact. File bodies come from the "
            "validated draft, not from the sealing request. Seal only after "
            "the internal build confirmation ledger uses productType "
            "rule-package, records author confirmation of input scope, full "
            "mechanics, content catalog/runtime extensibility, worked-example "
            "coverage, and overrides/conflicts handling, has no open clearance "
            "items or pending-review draft facts, validation/bundle bridges "
            "are configured, and the unpacked generated rule-engine directory "
            "passes the source Skill engine/verify_bundle.py gate."
        ),
        "select_scenario_bundle": (
            "Select and contract-check a scenario bundle when prepare-world has "
            "enough conversational context to choose a source scenario. "
            "If artifactId is omitted, select the latest visible matching "
            "candidate for the current group. "
            "Stage-created artifacts from other groups are hidden."
        ),
        "read_scenario_lobby": (
            "Read spoiler-safe lobby context, creation standards, menus, stat "
            "schema, and compact world facts from the selected scenario bundle."
        ),
        "save_player_character_draft": (
            "Persist a prepare-world player character draft, import, or revision "
            "with reviewStatus such as draft or confirmed. Confirmed drafts "
            "are checked against selected casting refs and objective "
            "statSchema/statStandard bounds."
        ),
        "assign_prepare_seat": (
            "Persist prepare-world seat metadata and optional NapCat user-to-seat "
            "binding for later private delivery routing."
        ),
        "remove_prepare_seat": (
            "Remove a prepare-world seat by seatId and clear any user binding for "
            "that seat when players change the table roster."
        ),
        "clear_seat_pc": (
            "Clear a seat's assigned pcId and private objective by seatId while "
            "keeping the seat itself."
        ),
        "retire_player_character": (
            "Retire a prepare-world player character by pcId, removing its draft, "
            "confirmation ledger entry, and seat assignments."
        ),
        "unbind_seat_user": (
            "Remove a NapCat or platform user binding by platform and userId "
            "without changing seat metadata."
        ),
        "remove_private_safety_term": (
            "Remove one private safety term by seat, or by userId when the term "
            "was recorded before seat binding."
        ),
        "withdraw_content_extension": (
            "Withdraw a prepare-stage content extension by extensionId, keeping "
            "the draft audit trail while removing the confirmed payload."
        ),
        "save_table_choices": (
            "Save prepare-world difficulty and optional-rule choices after the "
            "AI has confirmed them through natural conversation. Pass "
            "replaceOptionalRules to replace selected optional rules instead "
            "of merging them."
        ),
        "save_table_gen_setup": (
            "Save a non-empty tableGenSetup object for toolkit-generator or "
            "hybrid prepare flows; the payload replaces the previous setup."
        ),
        "save_safety_draft": (
            "Save prepare-world stop signal, lines, and veils after natural "
            "conversation. When a player gives safety terms privately, call "
            "this with visibility/private context so the raw terms are kept "
            "as internal per-seat safety and are not merged into public table "
            "summary text. For a private player with no private concerns, pass "
            "noConcerns true."
        ),
        "read_prepare_readiness_status": (
            "read-only prepare-world readiness/status report before assembly "
            "or sealing. Returns safe repair hints and diagnostics without "
            "exposing raw private text."
        ),
        "record_table_confirmation": (
            "Record the final table confirmation after the AI has shown the "
            "characters, difficulty, optional rules, safety terms, seats, and "
            "remaining open questions through natural conversation."
        ),
        "save_prepare_content_extension": (
            "Persist prepare-stage custom content such as careers, items, skills, "
            "backgrounds, or factions that the source scenario/rules allow."
        ),
        "assemble_session_draft": (
            "Assemble confirmed prepare workspace data into a schema-shaped "
            "session draft only when required inputs are present and confirmed "
            "characters still satisfy objective casting/stat boundaries."
        ),
        "save_session_draft": (
            "Save a prepare-world session draft explicitly supplied by the AI. "
            "Prefer assemble_session_draft when using workspace data."
        ),
        "validate_session_draft": (
            "Validate a saved session draft through the source Skill schema "
            "bridge before sealing."
        ),
        "seal_prepared_bundle": (
            "Package a validated prepare-world session draft into a prepared "
            "bundle artifact for run-world handoff."
        ),
        "select_prepared_bundle": (
            "Select and contract-check a prepared bundle when run-world has "
            "enough conversational context to choose a table source. "
            "If artifactId is omitted, select the latest visible matching "
            "candidate for the current group. "
            "Stage-created artifacts from other groups are hidden."
        ),
        "read_prepared_bundle_context": (
            "Read manifest, session, and initial live-save context from the "
            "selected prepared bundle before starting or explaining the run."
        ),
        "read_relevant_scenario_slice": (
            "Read exact scenario items by ids supplied by the run AI from the "
            "already loaded prepared bundle context. Request small exact id sets; "
            "service output is bounded and may be truncated."
        ),
        "start_run_from_prepared_bundle": (
            "Create durable table/run records and the NapCat group binding from "
            "the selected prepared bundle when the run AI decides to enter play. "
            "If the group already has an active run, require explicit table "
            "confirmation before passing replaceActive."
        ),
        "seal_campaign_wrapup": (
            "Seal a confirmed campaign wrap-up from run-world after desktop "
            "confirmation. The AI must distill durable campaign consequences, "
            "party growth, scenario recap, and standing configuration before "
            "calling this tool; payload is the full camp JSON plus confirmNote."
        ),
    }

DEFAULT_TOOL_DESCRIPTIONS = _default_tool_descriptions()
SHARED_STAGE_TOOLS = frozenset(
    {
        "commit_artifact_group_upload",
        "commit_artifact_private_upload",
        "inspect_artifact",
        "fetch_group_file",
        "import_group_file_as_artifact",
        "import_message_attachment",
        "list_artifact_candidates",
        "list_group_files",
        "list_message_attachments",
        "read_conversation_events",
        "read_draft_version",
        "read_stage_reference",
        "read_material",
        "read_artifact_delivery_status",
        "record_workspace_note",
        "record_artifact_delivery_confirmation",
        "register_authoring_material",
        "register_material_ref",
        "propose_artifact_delivery",
        "save_draft_version",
        "search_web",
        "update_workspace_index",
        "update_workspace_summary",
    }
)
STAGE_SPECIFIC_TOOLS = {
    "build-world": frozenset(
        {
            "record_build_clearance",
            "record_build_confirmation",
            "record_build_semantic_gate_report",
            "record_canon_fidelity_report",
            "record_generation_contract",
            "record_play_unit_graph",
            "record_playability_contract",
            "record_rule_package_verification_report",
            "record_camp_promotion",
            "import_bundle_as_draft",
            "list_patch_proposals",
            "map_patch_proposal",
            "read_draft_section",
            "save_draft_section",
            "save_background_package_draft",
            "save_rule_package_draft",
            "save_scenario_draft",
            "seal_background_package",
            "seal_rule_package",
            "seal_scenario_bundle",
            "update_decision_agenda",
            "validate_background_package_draft",
            "validate_rule_package_draft",
            "validate_scenario_draft",
        }
    ),
    "prepare-world": frozenset(
        {
            "assemble_session_draft",
            "assign_prepare_seat",
            "clear_seat_pc",
            "read_prepare_readiness_status",
            "read_scenario_lobby",
            "record_table_confirmation",
            "remove_prepare_seat",
            "remove_private_safety_term",
            "retire_player_character",
            "save_player_character_draft",
            "save_prepare_content_extension",
            "save_safety_draft",
            "save_session_draft",
            "save_table_gen_setup",
            "save_table_choices",
            "seal_prepared_bundle",
            "select_scenario_bundle",
            "unbind_seat_user",
            "validate_session_draft",
            "withdraw_content_extension",
        }
    ),
    "run-world": frozenset(
        {
            "read_prepared_bundle_context",
            "read_relevant_scenario_slice",
            "seal_campaign_wrapup",
            "select_prepared_bundle",
            "start_run_from_prepared_bundle",
        }
    ),
}
PRODUCT_STAGE_TOOLS = frozenset().union(
    SHARED_STAGE_TOOLS,
    *STAGE_SPECIFIC_TOOLS.values(),
)


def build_workbench_handlers_for_context_phase(
    handlers: dict[str, StageToolHandler],
    phase: str,
) -> dict[str, StageToolHandler]:
    if phase == "apply":
        return dict(handlers)
    if phase not in {"read", "synthesize", "validate"}:
        raise ValueError("invalid_context_phase")
    return {
        name: handler
        for name, handler in handlers.items()
        if name.startswith(("read_", "list_", "validate_"))
        or name in {"inspect_artifact", "search_web"}
    }


DEFAULT_STAGE_ALLOWLISTS = {
    stage: frozenset(SHARED_STAGE_TOOLS | tools)
    for stage, tools in STAGE_SPECIFIC_TOOLS.items()
}
DEFAULT_STAGES_BY_TOOL = {
    **{name: frozenset({SHARED_STAGE}) for name in SHARED_STAGE_TOOLS},
    **{
        name: frozenset({stage})
        for stage, tools in STAGE_SPECIFIC_TOOLS.items()
        for name in tools
    },
}


def object_schema(
    properties: dict,
    *,
    required: list[str],
    additional_properties: bool = True,
) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": additional_properties,
    }


def default_stage_allowlists() -> dict[str, frozenset[str]]:
    return dict(DEFAULT_STAGE_ALLOWLISTS)


DEFAULT_INPUT_SCHEMAS = {
    "save_scenario_draft": object_schema(
        {
            "scenario": {"type": "object"},
            "title": {"type": "string"},
            "draftId": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=["scenario"],
    ),
    "save_background_package_draft": object_schema(
        {
            "backgroundPackage": {"type": "object"},
            "title": {"type": "string"},
            "draftId": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=["backgroundPackage"],
    ),
    "save_rule_package_draft": object_schema(
        {
            "rulePackage": {"type": "object"},
            "title": {"type": "string"},
            "draftId": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=["rulePackage"],
    ),
    "validate_scenario_draft": object_schema(
        {"draftId": {"type": "string"}},
        required=["draftId"],
    ),
    "validate_background_package_draft": object_schema(
        {"draftId": {"type": "string"}},
        required=["draftId"],
    ),
    "validate_rule_package_draft": object_schema(
        {"draftId": {"type": "string"}},
        required=["draftId"],
    ),
    "record_build_confirmation": object_schema(
        {
            "kind": {"type": "string"},
            "summary": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
            "category": {"type": "string", "enum": ["milestone", "required"]},
            "status": {"type": "string"},
            "productType": {"type": "string"},
            "draftId": {"type": "string"},
            "draftVersion": {"type": "integer"},
        },
        required=["kind", "summary", "sourceEventIds"],
    ),
    "update_decision_agenda": object_schema(
        {
            "kind": {"type": "string"},
            "status": {
                "type": "string",
                "enum": [
                    "open",
                    "proposed",
                    "decided",
                    "deferred",
                    "not-applicable",
                ],
            },
            "summary": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
            "productType": {"type": "string"},
            "title": {"type": "string"},
            "stage": {"type": "string"},
        },
        required=["kind", "status"],
    ),
    "save_player_character_draft": object_schema(
        {
            "pcId": {"type": "string"},
            "name": {"type": "string"},
            "draft": {"type": "object"},
            "reviewStatus": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=["pcId"],
    ),
    "assign_prepare_seat": object_schema(
        {
            "seatId": {"type": "string"},
            "label": {"type": "string"},
            "platform": {"type": "string"},
            "userId": {"type": "string"},
            "pcId": {"type": "string"},
        },
        required=["seatId"],
    ),
    "save_safety_draft": object_schema(
        {
            "stopSignal": {"type": "string"},
            "lines": {"type": "array", "items": {"type": "string"}},
            "veils": {"type": "array", "items": {"type": "string"}},
            "visibility": {"type": "string"},
            "seatId": {"type": "string"},
            "userId": {"type": "string"},
            "noConcerns": {"type": "boolean"},
        },
        required=[],
    ),
    "select_scenario_bundle": object_schema(
        {
            "artifactId": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=[],
    ),
    "select_prepared_bundle": object_schema(
        {
            "artifactId": {"type": "string"},
        },
        required=[],
    ),
    "save_table_choices": object_schema(
        {
            "selectedDifficulty": {"type": "string"},
            "selectedOptionalRules": {"type": "array", "items": {"type": "string"}},
            "replaceOptionalRules": {"type": "boolean"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=[],
    ),
    "save_prepare_content_extension": object_schema(
        {
            "extensionId": {"type": "string"},
            "kind": {"type": "string"},
            "content": {"type": "object"},
            "status": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=["extensionId", "kind", "content"],
    ),
    "map_patch_proposal": object_schema(
        {
            "proposalId": {"type": "string"},
            "structuredPatch": {"type": "array", "items": {"type": "object"}},
        },
        required=["proposalId", "structuredPatch"],
    ),
    "seal_campaign_wrapup": object_schema(
        {
            "camp": {"type": "object"},
            "confirmNote": {"type": "string"},
        },
        required=["camp", "confirmNote"],
    ),
    "start_run_from_prepared_bundle": object_schema(
        {
            "artifactId": {"type": "string"},
            "replaceActive": {"type": "boolean"},
        },
        required=[],
    ),
    "read_stage_reference": object_schema(
        {"name": {"type": "string"}},
        required=["name"],
    ),
    "import_group_file_as_artifact": object_schema(
        {
            "fileId": {"type": "string"},
            "busid": {"type": ["integer", "string"]},
            "fileName": {"type": "string"},
        },
        required=["fileId", "busid"],
    ),
    "save_draft_version": object_schema(
        {
            "draftId": {"type": "string"},
            "draftType": {"type": "string"},
            "title": {"type": "string"},
            "content": {"type": "object"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=["draftType", "content"],
    ),
    "save_draft_section": object_schema(
        {
            "draftId": {"type": "string"},
            "sectionPath": {"type": "string"},
            "value": {},
            "title": {"type": "string"},
            "sourceEventIds": {"type": "array", "items": {"type": "string"}},
        },
        required=["draftId", "sectionPath"],
    ),
    "read_draft_section": object_schema(
        {"draftId": {"type": "string"}, "sectionPath": {"type": "string"}},
        required=["draftId"],
    ),
    "import_bundle_as_draft": object_schema(
        {
            "artifactId": {"type": "string"},
            "productType": {"type": "string"},
        },
        required=["artifactId"],
    ),
    "record_playability_contract": object_schema(
        {
            "draftId": {"type": "string"},
            "productType": {"type": "string"},
            "playabilityContract": {"type": "object"},
            "contract": {"type": "object"},
        },
        required=[],
    ),
    "record_camp_promotion": object_schema(
        {
            "campArtifactId": {"type": "string"},
            "entries": {"type": "array", "items": {"type": "object"}},
        },
        required=["campArtifactId", "entries"],
    ),
    "commit_artifact_private_upload": object_schema(
        {
            "proposalId": {"type": "string"},
            "userId": {"type": "string"},
        },
        required=["proposalId", "userId"],
    ),
    "resolve_numeric": object_schema(
        {
            "expression": {"type": "string"},
            "context": {"type": "object"},
        },
        required=["expression"],
    ),
}


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    stages: frozenset[str]
    handler: StageToolHandler
    input_schema: dict = field(default_factory=lambda: dict(DEFAULT_INPUT_SCHEMA))

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("tool name is required")
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError(f"tool {self.name!r} description is required")
        if self.stages == frozenset({SHARED_STAGE}):
            return
        if not self.stages or SHARED_STAGE in self.stages:
            raise ValueError(f"invalid stage set for tool {self.name!r}: {self.stages!r}")
        invalid = sorted(self.stages - STAGE_KINDS)
        if invalid:
            raise ValueError(f"invalid stage for tool {self.name!r}: {invalid[0]}")


class ToolRegistry:
    def __init__(self, definitions: Iterable[ToolDefinition]):
        definitions_by_name: dict[str, ToolDefinition] = {}
        for definition in definitions:
            if definition.name in definitions_by_name:
                raise ValueError(f"duplicate tool definition: {definition.name}")
            definitions_by_name[definition.name] = definition
        self._definitions_by_name = definitions_by_name

    @classmethod
    def collect(cls, providers: Iterable[object]) -> ToolRegistry:
        definitions: list[ToolDefinition] = []
        for provider in providers:
            if callable(provider):
                definitions.extend(provider())
                continue
            producer = getattr(provider, "tool_definitions", None)
            if callable(producer):
                definitions.extend(producer())
                continue
            raise TypeError(
                f"tool provider {type(provider).__name__} must expose "
                "tool_definitions()"
            )
        return cls(definitions)

    def handlers(self) -> dict[str, StageToolHandler]:
        return {
            name: definition.handler
            for name, definition in self._definitions_by_name.items()
        }

    def specs(self) -> dict[str, str]:
        return {
            name: definition.description
            for name, definition in self._definitions_by_name.items()
        }

    def input_schemas(self) -> dict[str, dict]:
        return {
            name: definition.input_schema
            for name, definition in self._definitions_by_name.items()
        }

    def stage_allowlist(self, stage: str) -> frozenset[str]:
        allowed = {
            name
            for name, definition in self._definitions_by_name.items()
            if definition.stages == frozenset({SHARED_STAGE}) or stage in definition.stages
        }
        return frozenset(allowed)

    def stage_allowlists(self) -> dict[str, frozenset[str]]:
        return {stage: self.stage_allowlist(stage) for stage in STAGE_KINDS}

    def model_specs(self, stage: str) -> list[ModelToolSpec]:
        return [
            ModelToolSpec(
                name=name,
                description=definition.description,
                input_schema=definition.input_schema,
            )
            for name, definition in sorted(self._definitions_by_name.items())
            if name in self.stage_allowlist(stage)
        ]


def definitions_from_handlers(
    handlers: dict[str, StageToolHandler],
    *,
    descriptions: dict[str, str] | None = None,
    stages_by_tool: dict[str, frozenset[str]] | None = None,
    input_schemas: dict[str, dict] | None = None,
) -> list[ToolDefinition]:
    descriptions = descriptions or DEFAULT_TOOL_DESCRIPTIONS
    stages_by_tool = stages_by_tool or DEFAULT_STAGES_BY_TOOL
    schemas = input_schemas or DEFAULT_INPUT_SCHEMAS
    return [
        ToolDefinition(
            name=name,
            description=descriptions[name],
            stages=stages_by_tool[name],
            handler=handler,
            input_schema=schemas.get(name, dict(DEFAULT_INPUT_SCHEMA)),
        )
        for name, handler in handlers.items()
    ]


class ToolDefinitionProviderMixin:
    def tool_definitions(self) -> list[ToolDefinition]:
        return definitions_from_handlers(self._tool_handlers())

    def tool_handlers(self) -> dict[str, StageToolHandler]:
        return {
            definition.name: definition.handler
            for definition in self.tool_definitions()
        }
