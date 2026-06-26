import json

from trpg_service.runners.run_context import RUN_WORLD_SOURCE_DISCIPLINE


_RULE_PACKAGE_CONTRACT = (
    "Vendored rule-engine package entries expose "
    "resolve(request, state) and run_examples(); "
    "the model decides when to request resolve_rule, "
    "then the service executes the package and persists "
    "valid returned edits/trace."
)


class RunTurnPromptBuilder:
    def prompt_messages(
        self,
        *,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_contexts: list,
        current_run_state: dict | None,
        messages: list[dict],
        tool_results: list[dict],
    ) -> list[dict]:
        prepared_bundle_static_contexts = [
            {
                "manifest": context.manifest,
                "scenario": context.scenario,
                "session": context.session,
                "rulePackageContract": _RULE_PACKAGE_CONTRACT,
                "rulePackages": context.rule_packages,
            }
            for context in prepared_contexts
        ]
        dynamic_context = {
            "runId": run_id,
            "inputArtifactIds": input_artifact_ids,
            "currentRunStates": [
                context.run_state if current_run_state is None else current_run_state
                for context in prepared_contexts
            ],
            "messages": messages,
            "toolResults": tool_results,
            "materialToolResults": tool_results,
            "ruleToolResults": [
                result for result in tool_results if result.get("tool") == "resolve_rule"
            ],
        }
        return [
            {
                "role": "system",
                "content": (
                    "You are running a TRPG turn from a prepared bundle. "
                    "Use the scenario as immutable world context, the session as this table's "
                    "character/difficulty/safety context, and the run state as the mutable live save. "
                    "Prefer returning one structured JSON object with deliveries and optional "
                    "runStatePatch. deliveries is an ordered list of objects: use "
                    "audience=public with text for group-visible narration, audience=private "
                    "with seatKeys and text for seat-bound private delivery, or pcId/pcIds "
                    "or audience=[pcId] when the prepared session.seats mapping identifies "
                    "the private seat; audience=gm-only with text for audit-only host notes, "
                    "or control values wait, "
                    "turn-finished, and phase-finished. Source-contract audience-labelled "
                    "text remains accepted as a transitional input format, but structured "
                    "deliveries are less fragile. "
                    "When the turn changes durable run state, include runStatePatch in the "
                    "structured JSON object or append one internal "
                    "Secret objectives are private per seat: session.seats[].secretObjective "
                    "and worldState.overlay entries with audience must only be revealed to the "
                    "matching seat with \u3014\u79c1\xb7sN\u3015 labels. Do not reveal secretObjective content "
                    "in public output. "
                    "```trpg-run-state-patch fenced JSON object after the player-facing text. "
                    "Do not include the patch text in player-facing narration. The patch may contain "
                    "edits with op add or set for runtime paths such as worldState.overlay.*, "
                    "position.*, pending, focusMemory, foreshadowState, campaignProgress.*, party.*, "
                    "and contentExtensions, plus ruleTrace entries for ruleTraceLog. "
                    "Only add run-time contentExtensions whose rule package contentSchema declares "
                    "runtimeExtensible for stage=run. "
                    "When a resolve_rule tool call returns valid result.edits or result.trace, "
                    "the service persists those machine outputs into the run-state patch; narrate "
                    "their visible consequences, but do not duplicate the same rule edits. "
                    + RUN_WORLD_SOURCE_DISCIPLINE
                    +
                    "Do not patch activeScenario, meta, manifest, scenario, or session. "
                    "If a player references a material, rule note, artifact, URL, or prior output "
                    "that you need before resolving the turn, first return one JSON object with "
                    "toolRequests using tool=read_material and materialRef. If resolving the turn "
                    "requires broader subject or genre research, first return one JSON object with "
                    "toolRequests using tool=search_web and query. Do not narrate until the needed "
                    "toolResults are supplied."
                ),
            },
            {
                "role": "user",
                "content": _stable_json(
                    {
                        "preparedBundleStaticContext": prepared_bundle_static_contexts,
                    }
                ),
            },
            {
                "role": "user",
                "content": _stable_json(dynamic_context),
            },
        ]

    def repair_messages(
        self,
        original_messages: list[dict],
        previous_output: str,
    ) -> list[dict]:
        return [
            {
                "role": "system",
                "content": (
                    "Repair the previous TRPG run-turn output so it strictly follows the service "
                    "contract. Preserve the same fictional facts and audience routing intent. "
                    "Use only valid labels: \u3014\u516c\u5f00\u3015, \u3014\u79c1\xb7sN\u3015, \u3014\u79c1\xb7s1,s2\u3015, \u3014\u4ec5GM\u3015, "
                    "\u3014\u5f85\xb7sN\u3015, \u3014\u6bd5\u3015, or \u3014\u9636\u6bb5\u6bd5\u3015. If a trpg-run-state-patch block is present, "
                    "it must be one valid fenced JSON object. Return only the repaired output."
                ),
            },
            {
                "role": "user",
                "content": repr(
                    {
                        "Original request": original_messages,
                        "Previous output": previous_output,
                    }
                ),
            },
        ]


def _stable_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
