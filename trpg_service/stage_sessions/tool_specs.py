def default_stage_tool_specs() -> dict[str, str]:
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
        "register_authoring_material": (
            "Add an author-provided text, URL, artifact, or note to the material "
            "index without deciding its creative meaning for the user."
        ),
        "record_workspace_note": (
            "Store a short internal note for facts, concerns, pending issues, or "
            "conversation commitments that should survive prompt compaction."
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
            "This is not a QQ command."
        ),
        "record_play_unit_graph": (
            "Record internal build-world evidence for the current draft's "
            "playable decomposition into mixed, scoped, or composite units. "
            "This is not a QQ command."
        ),
        "record_generation_contract": (
            "Record internal build-world evidence for generation and "
            "randomization boundaries when random or procedural content "
            "exists. This is not a QQ command."
        ),
        "record_build_semantic_gate_report": (
            "Record internal build-world evidence for scoped semantic quality "
            "results, supporting evidence, and author repair hints. This is "
            "not a QQ command."
        ),
        "record_rule_package_verification_report": (
            "Record an internal build-world rule-package source-verification "
            "report for the current draft after source verifier evidence has "
            "been reviewed in the StageSession. This model-callable evidence "
            "tool stores compact examples/contentExamples/errors by draftId; "
            "it is not a QQ command and does not parse natural-language "
            "service commands."
        ),
        "list_patch_proposals": (
            "List author edit patch proposals in the build workbench with compact "
            "status, reviewBlockId, authorEditedMarkdown, and baseDraftPath fields."
        ),
        "map_patch_proposal": (
            "Map one author edit patch proposal into JSON Patch operations and "
            "validate it immediately. Payload: proposalId and structuredPatch "
            'such as [{"op":"replace","path":"/scenes/0/title","value":"..."}]. '
            "Paths must stay under the proposal baseDraftPath review block."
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
            "the selected prepared bundle when the run AI decides to enter play."
        ),
    }
