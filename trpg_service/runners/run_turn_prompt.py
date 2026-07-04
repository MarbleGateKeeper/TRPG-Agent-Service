import json

from trpg_service.runners.run_context import RUN_WORLD_SOURCE_DISCIPLINE
from trpg_service.runners.runtime_context import BudgetedRuntimeContext


_REPAIR_SYSTEM_PROMPT = (
    "Repair the previous TRPG run-turn output so it strictly follows the service "
    "contract. Preserve the same fictional facts and audience routing intent. "
    "Use only valid labels: 〔公开〕, 〔私·sN〕, 〔私·s1,s2〕, 〔仅GM〕, "
    "〔待·sN〕, 〔毕〕, or 〔阶段毕〕. If a trpg-run-state-patch block is present, "
    "it must be one valid fenced JSON object. Return only the repaired output."
)


class RunTurnPromptBuilder:
    def prompt_messages(
        self,
        *,
        budgeted_context: BudgetedRuntimeContext,
    ) -> list[dict]:
        return [
            {
                "role": "system",
                "content": _system_prompt(),
            },
            {
                "role": "user",
                "content": _stable_json(
                    {
                        "runtimeContext": budgeted_context.to_prompt_payload(),
                    }
                ),
            },
        ]

    def repair_messages(
        self,
        original_messages: list[dict],
        previous_output: str,
        *,
        max_excerpt_chars: int = 4000,
    ) -> list[dict]:
        excerpt = previous_output[:max_excerpt_chars]
        return [
            {
                "role": "system",
                "content": _REPAIR_SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": _stable_json(
                    {
                        "instruction": "Return only the repaired output.",
                        "previousOutputExcerpt": excerpt,
                        "previousOutputTruncated": len(previous_output) > max_excerpt_chars,
                    }
                ),
            },
        ]


def prompt_safe_messages(messages: list[dict]) -> list[dict]:
    safe_messages: list[dict] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        safe_messages.append(
            {key: value for key, value in message.items() if key != "messageId"}
        )
    return safe_messages


def _stable_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _system_prompt() -> str:
    return (
        "You are running a TRPG turn from the supplied runtime context. "
        "Use currentPosition, currentScene, selectedEntities, relation_subgraph, "
        "tableState, recentHistory, historySummary, privateSeatContext, "
        "inlineMembers, ruleContext, runStateView, and toolResults as the bounded "
        "source for this turn. "
        "historySummary, when present, is the authoritative recap of earlier folded "
        "turns: coversTurns tells you which turns it replaces, recap lists key events, "
        "stateHighlights lists durable facts and open threads. Treat it as true history "
        "that recentHistory no longer shows. "
        "Prefer returning one structured JSON object with deliveries and optional "
        "runStatePatch. deliveries is an ordered list of objects: use "
        "audience=public with text for group-visible narration, audience=private "
        "with seatKeys and text for seat-bound private delivery, or pcId/pcIds "
        "or audience=[pcId] when the runtime context identifies the private seat; "
        "audience=gm-only with text for audit-only host notes, or control values "
        "wait, turn-finished, and phase-finished. Source-contract audience-labelled "
        "text remains accepted as a transitional input format, but structured "
        "deliveries are less fragile. "
        "When the turn changes durable run state, include runStatePatch in the "
        "structured JSON object or append one internal ```trpg-run-state-patch "
        "fenced JSON object after the player-facing text. "
        "privateSeatContext is keyed by seat id; use each seat's private context "
        "only for that seat's private delivery. "
        "runStateView.messages may include channel=private player actions; those "
        "private channel inputs are GM-visible intent and may only be answered "
        "through matching private delivery, while public narration may show only "
        "observable consequences. "
        "seatSecrets and safety.perPlayer are GM-only run-state roots: avoid "
        "per-seat safety terms, advance secretObjective content through the owning "
        "seat's private delivery, and when a secret is publicly revealed add its "
        "key phrase to revealedSecrets. "
        "revealedSecrets marks private phrases that are already public; do not "
        "treat those marked phrases as leaks. "
        "Secret objectives are private per seat: privateSeatContext and "
        "runtime context entries with audience must only be revealed to the "
        "matching seat with \u3014\u79c1\xb7sN\u3015 labels. "
        "Do not reveal secretObjective content in public output. "
        "Do not reveal private seat content in public output. "
        "Do not include the patch text in player-facing narration. The patch may contain "
        "edits with op add or set for runtime paths such as worldState.overlay.*, "
        "position.*, pending, focusMemory, foreshadowState, campaignProgress.*, party.*, "
        "and contentExtensions, plus ruleTrace entries for ruleTraceLog. "
        "Only add run-time contentExtensions whose rule package contentSchema declares "
        "runtimeExtensible for stage=run. "
        "If runStateView.lastTurnValidation is present, part or all of your previous "
        "runStatePatch was rejected for the listed reasonCodes and was NOT applied. "
        "Re-check those paths against the current state before narrating; do not "
        "assume rejected edits took effect. "
        "When a resolve_rule tool call returns valid result.edits or result.trace, "
        "the service persists those machine outputs into the run-state patch; narrate "
        "their visible consequences, but do not duplicate the same rule edits. "
        + RUN_WORLD_SOURCE_DISCIPLINE
        + "Do not patch activeScenario, meta, manifest, scenario, or session. "
        "If a player references a material, rule note, artifact, URL, or prior output "
        "that you need before resolving the turn, first return one JSON object with "
        "toolRequests using tool=read_material and materialRef. If resolving the turn "
        "requires broader subject or genre research, first return one JSON object with "
        "toolRequests using tool=search_web and query. If resolving a rule-controlled "
        "outcome, first return one JSON object with toolRequests using tool=resolve_rule. "
        "The service supplies the authoritative state to resolve_rule automatically; "
        "you do not need to include a state field. "
        "When no rule package governs a random numeric outcome, first return one JSON "
        "object with toolRequests using tool=resolve_numeric, a dice expression such as "
        "2d6+1 or uniform(1,100), and editPath set to the exact runStatePatch path the "
        "result will be written to. The service rolls deterministically and returns the "
        "result; use that exact number in your runStatePatch edit. Do not invent random "
        "numbers for stat, damage, or resource changes. Narrative bookkeeping numbers "
        "under campaignProgress.* and worldState.overlay.* do not need a roll. "
        "Do not narrate until the needed toolResults are supplied."
    )
