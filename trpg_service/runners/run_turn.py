from collections.abc import Callable
import json
from pathlib import Path

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.floor.audience import AudienceEnvelope, parse_audience_text
from trpg_service.runners.run_context import (
    RUN_WORLD_SOURCE_DISCIPLINE,
    load_prepared_bundle_context,
    load_run_state,
)
from trpg_service.runners.rule_tools import resolve_rule_request
from trpg_service.runners.run_turn_output import RunTurnOutput, split_run_state_patch
from trpg_service.runners.tool_loop import has_tool_requests, run_tool_requests, strip_json_fence


_RUN_STATE_PATCH_FENCE = "```trpg-run-state-patch"
_WITHHELD_AUDIENCE_TEXT = "Unroutable audience-labelled output withheld."
_LINE_SAFETY_MESSAGE = (
    "安全约定挡住了这段呈现。我先停在这里，请大家确认要跳过、淡出，还是改写这一段。"
)
_VEIL_SAFETY_MESSAGE = "这部分按安全约定淡出处理。我们把镜头移开，只保留必要后果。"


class RunTurnRunner:
    def __init__(
        self,
        provider: ModelProvider,
        material_reader: Callable[[dict], dict] | None = None,
        web_searcher: Callable[[dict], dict] | None = None,
        rule_resolver: Callable[[dict], dict] | None = None,
    ):
        self.provider = provider
        self.material_reader = material_reader
        self.web_searcher = web_searcher
        self.rule_resolver = rule_resolver

    async def run_turn(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
        current_run_state_path: str | Path | None = None,
    ) -> list[AudienceEnvelope]:
        output = await self.run_turn_output(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            messages=messages,
            prepared_bundle_paths=prepared_bundle_paths,
            current_run_state_path=current_run_state_path,
        )
        return output.envelopes

    async def run_turn_output(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        messages: list[dict],
        prepared_bundle_paths: list | None = None,
        current_run_state_path: str | Path | None = None,
    ) -> RunTurnOutput:
        prepared_contexts = [
            load_prepared_bundle_context(path) for path in (prepared_bundle_paths or [])
        ]
        current_run_state = (
            load_run_state(current_run_state_path) if current_run_state_path is not None else None
        )
        prompt_messages = self._prompt_messages(
            run_id=run_id,
            input_artifact_ids=input_artifact_ids,
            prepared_contexts=prepared_contexts,
            current_run_state=current_run_state,
            messages=messages,
            material_tool_results=[],
        )
        response = await self.provider.complete(
            ModelRequest(purpose="run", messages=prompt_messages, temperature=0.4)
        )
        tool_results: list[dict] = []
        rule_resolver = self.rule_resolver or (
            lambda request: resolve_rule_request(
                prepared_bundle_paths or [],
                request,
            )
        )
        for tool_round in range(1, 4):
            if not has_tool_requests(response.text):
                break
            new_tool_results = run_tool_requests(
                response.text,
                material_reader=self.material_reader,
                web_searcher=self.web_searcher,
                rule_resolver=rule_resolver,
            )
            if not new_tool_results:
                break
            tool_results.extend(new_tool_results)
            prompt_messages = self._prompt_messages(
                run_id=run_id,
                input_artifact_ids=input_artifact_ids,
                prepared_contexts=prepared_contexts,
                current_run_state=current_run_state,
                messages=messages,
                material_tool_results=tool_results,
            )
            response = await self.provider.complete(
                ModelRequest(
                    purpose="run",
                    messages=prompt_messages,
                    temperature=0.4,
                    metadata={"materialToolRound": tool_round, "runId": run_id},
                )
            )
        safety_terms = _safety_terms_from_contexts(prepared_contexts)
        output = self._apply_safety_gate(
            self._parse_output(response.text, tool_results, prepared_contexts),
            safety_terms,
        )
        if not self._needs_repair(response.text, output):
            return output

        repair_response = await self.provider.complete(
            ModelRequest(
                purpose="run",
                messages=self._repair_messages(prompt_messages, response.text),
                temperature=0.2,
                metadata={"repairOf": run_id},
            )
        )
        return self._apply_safety_gate(
            self._parse_output(repair_response.text, tool_results, prepared_contexts),
            safety_terms,
        )

    def _prompt_messages(
        self,
        run_id: str,
        input_artifact_ids: list[str],
        prepared_contexts: list,
        current_run_state: dict | None,
        messages: list[dict],
        material_tool_results: list[dict],
    ) -> list[dict]:
        prepared_bundle_static_contexts = [
            {
                "manifest": context.manifest,
                "scenario": context.scenario,
                "session": context.session,
                "rulePackageContract": (
                    "Vendored rule-engine package entries expose "
                    "resolve(request, state) and run_examples(); "
                    "the model decides when to request resolve_rule, "
                    "then the service executes the package and persists "
                    "valid returned edits/trace."
                ),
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
            "toolResults": material_tool_results,
            "materialToolResults": material_tool_results,
            "ruleToolResults": [
                result
                for result in material_tool_results
                if result.get("tool") == "resolve_rule"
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
                    "matching seat with 〔私·sN〕 labels. Do not reveal secretObjective content "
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

    def _parse_output(
        self,
        text: str,
        tool_results: list[dict] | None = None,
        prepared_contexts: list | None = None,
    ) -> RunTurnOutput:
        structured = _parse_structured_output(
            text,
            pc_id_to_seat_key=_pc_id_to_seat_key(prepared_contexts or []),
        )
        if structured is not None:
            patch = _merge_rule_tool_patch(structured.run_state_patch, tool_results or [])
            return RunTurnOutput(
                envelopes=structured.envelopes,
                run_state_patch=patch,
            )
        visible_text, patch = split_run_state_patch(text)
        patch = _merge_rule_tool_patch(patch, tool_results or [])
        return RunTurnOutput(
            envelopes=parse_audience_text(visible_text),
            run_state_patch=patch,
        )

    def _needs_repair(self, raw_text: str, output: RunTurnOutput) -> bool:
        if _RUN_STATE_PATCH_FENCE in raw_text and split_run_state_patch(raw_text)[1] is None:
            return True
        return any(
            envelope.kind == "gm-only" and envelope.text == _WITHHELD_AUDIENCE_TEXT
            for envelope in output.envelopes
        )

    def _repair_messages(self, original_messages: list[dict], previous_output: str) -> list[dict]:
        return [
            {
                "role": "system",
                "content": (
                    "Repair the previous TRPG run-turn output so it strictly follows the service "
                    "contract. Preserve the same fictional facts and audience routing intent. "
                    "Use only valid labels: 〔公开〕, 〔私·sN〕, 〔私·s1,s2〕, 〔仅GM〕, "
                    "〔待·sN〕, 〔毕〕, or 〔阶段毕〕. If a trpg-run-state-patch block is present, "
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

    def _apply_safety_gate(
        self,
        output: RunTurnOutput,
        safety_terms: "SafetyTerms",
    ) -> RunTurnOutput:
        if not safety_terms.lines and not safety_terms.veils:
            return output
        checked_envelopes: list[AudienceEnvelope] = []
        safety_reason: str | None = None
        for envelope in output.envelopes:
            checked, blocked_reason = _safety_checked_envelope(envelope, safety_terms)
            checked_envelopes.append(checked)
            safety_reason = safety_reason or blocked_reason
        return RunTurnOutput(
            envelopes=checked_envelopes,
            run_state_patch=None if safety_reason is not None else output.run_state_patch,
            safety_blocked=safety_reason is not None,
            safety_reason=safety_reason,
        )


class SafetyTerms:
    def __init__(self, lines: list[str] | None = None, veils: list[str] | None = None):
        self.lines = _normalized_terms(lines or [])
        self.veils = _normalized_terms(veils or [])


def _safety_terms_from_contexts(prepared_contexts: list) -> SafetyTerms:
    lines: list[str] = []
    veils: list[str] = []
    for context in prepared_contexts:
        safety = context.session.get("safety") if isinstance(context.session, dict) else None
        if not isinstance(safety, dict):
            continue
        lines.extend(_string_list(safety.get("lines")))
        veils.extend(_string_list(safety.get("veils")))
        per_player = safety.get("perPlayer")
        if isinstance(per_player, list):
            for entry in per_player:
                if not isinstance(entry, dict):
                    continue
                lines.extend(_string_list(entry.get("lines")))
                veils.extend(_string_list(entry.get("veils")))
    return SafetyTerms(lines=lines, veils=veils)


def _stable_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _safety_checked_envelope(
    envelope: AudienceEnvelope,
    safety_terms: SafetyTerms,
) -> tuple[AudienceEnvelope, str | None]:
    if envelope.kind not in {"public", "private"}:
        return envelope, None
    text = envelope.text.casefold()
    if any(term in text for term in safety_terms.lines):
        return (
            AudienceEnvelope(
                kind=envelope.kind,
                text=_LINE_SAFETY_MESSAGE,
                seat_keys=envelope.seat_keys,
                control=envelope.control,
            ),
            "session-safety-line",
        )
    if any(term in text for term in safety_terms.veils):
        return (
            AudienceEnvelope(
                kind=envelope.kind,
                text=_VEIL_SAFETY_MESSAGE,
                seat_keys=envelope.seat_keys,
                control=envelope.control,
            ),
            "session-safety-veil",
        )
    return envelope, None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _normalized_terms(values: list[str]) -> list[str]:
    return list(
        dict.fromkeys(
            value.strip().casefold()
            for value in values
            if isinstance(value, str) and value.strip()
        )
    )


def _parse_structured_output(
    text: str,
    pc_id_to_seat_key: dict[str, str] | None = None,
) -> RunTurnOutput | None:
    try:
        parsed = json.loads(strip_json_fence(text))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    deliveries = parsed.get("deliveries")
    if not isinstance(deliveries, list):
        return None
    patch = parsed.get("runStatePatch")
    if patch is not None and not isinstance(patch, dict):
        patch = None
    return RunTurnOutput(
        envelopes=_structured_deliveries_to_envelopes(
            deliveries,
            pc_id_to_seat_key=pc_id_to_seat_key or {},
        ),
        run_state_patch=patch,
    )


def _structured_deliveries_to_envelopes(
    deliveries: list,
    pc_id_to_seat_key: dict[str, str] | None = None,
) -> list[AudienceEnvelope]:
    pc_id_to_seat_key = pc_id_to_seat_key or {}
    envelopes: list[AudienceEnvelope] = []
    for delivery in deliveries:
        if not isinstance(delivery, dict):
            continue
        audience = _normalized_audience(delivery.get("audience") or delivery.get("kind"))
        text = str(delivery.get("text") or "").strip()
        seat_keys = _structured_seat_keys(delivery, pc_id_to_seat_key)
        if not audience and seat_keys:
            audience = "private"
        if audience == "public":
            if text:
                envelopes.append(AudienceEnvelope(kind="public", text=text))
        elif audience == "private":
            if text and seat_keys:
                envelopes.append(
                    AudienceEnvelope(kind="private", text=text, seat_keys=seat_keys)
                )
            elif text:
                envelopes.append(
                    AudienceEnvelope(kind="private", text=text, seat_keys=[])
                )
        elif audience == "gm-only":
            if text:
                envelopes.append(AudienceEnvelope(kind="gm-only", text=text))
        elif audience == "wait":
            envelopes.append(AudienceEnvelope(control="wait", seat_keys=seat_keys))
        elif audience == "turn-finished":
            envelopes.append(AudienceEnvelope(control="turn-finished"))
        elif audience == "phase-finished":
            envelopes.append(AudienceEnvelope(control="phase-finished"))
    return envelopes


def _normalized_audience(value) -> str:
    if not isinstance(value, str):
        return ""
    normalized = value.strip().casefold().replace("_", "-")
    aliases = {
        "table-public": "public",
        "group": "public",
        "seat-private": "private",
        "private-seat": "private",
        "audit": "gm-only",
        "audit-only": "gm-only",
        "gm": "gm-only",
        "host": "gm-only",
        "finish-turn": "turn-finished",
        "turn-finish": "turn-finished",
        "finish-phase": "phase-finished",
        "phase-finish": "phase-finished",
    }
    return aliases.get(normalized, normalized)


def _structured_seat_keys(
    delivery: dict,
    pc_id_to_seat_key: dict[str, str] | None = None,
) -> list[str]:
    pc_id_to_seat_key = pc_id_to_seat_key or {}
    value = (
        delivery.get("seatKeys")
        or delivery.get("seat_keys")
        or delivery.get("seats")
        or delivery.get("seat")
        or delivery.get("seatKey")
        or delivery.get("seat_key")
        or delivery.get("target")
        or delivery.get("targets")
        or delivery.get("recipient")
        or delivery.get("recipients")
        or delivery.get("to")
    )
    seat_keys = _target_values_to_seat_keys(value)
    pc_targets = _target_values_to_pc_ids(
        delivery.get("pcId")
        or delivery.get("pcIds")
        or delivery.get("pc_id")
        or delivery.get("pc_ids")
        or (
            delivery.get("audience")
            if isinstance(delivery.get("audience"), list)
            else None
        )
    )
    for pc_id in pc_targets:
        seat_key = pc_id_to_seat_key.get(pc_id)
        if seat_key is not None:
            seat_keys.append(seat_key)
    return list(dict.fromkeys(seat_keys))


def _target_values_to_seat_keys(value) -> list[str]:
    values = _target_values(value)
    return [target for target in values if target.startswith("s")]


def _target_values_to_pc_ids(value) -> list[str]:
    values = _target_values(value)
    return [target for target in values if target.startswith("pc")]


def _target_values(value) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _pc_id_to_seat_key(prepared_contexts: list) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for context in prepared_contexts:
        session = getattr(context, "session", None)
        if not isinstance(session, dict):
            continue
        seats = session.get("seats")
        if not isinstance(seats, list):
            continue
        for seat in seats:
            if not isinstance(seat, dict):
                continue
            pc_id = seat.get("pcId")
            seat_id = seat.get("seatId")
            if isinstance(pc_id, str) and isinstance(seat_id, str):
                mapping[pc_id] = seat_id
    return mapping


def _merge_rule_tool_patch(
    model_patch: dict | None,
    tool_results: list[dict],
) -> dict | None:
    rule_patch = _patch_from_rule_tool_results(tool_results)
    if model_patch is None:
        return rule_patch
    if rule_patch is None:
        return model_patch
    merged: dict = dict(model_patch)
    merged_edits = _merged_patch_list(model_patch, rule_patch, "edits")
    if merged_edits:
        merged["edits"] = merged_edits
    merged_rule_trace = _merged_patch_list(model_patch, rule_patch, "ruleTrace")
    if merged_rule_trace:
        merged["ruleTrace"] = merged_rule_trace
    return merged


def _merged_patch_list(model_patch: dict, rule_patch: dict, key: str) -> list:
    merged = []
    model_value = model_patch.get(key)
    if isinstance(model_value, list):
        merged.extend(model_value)
    rule_value = rule_patch.get(key)
    if isinstance(rule_value, list):
        merged.extend(rule_value)
    return merged


def _patch_from_rule_tool_results(tool_results: list[dict]) -> dict | None:
    edits = []
    rule_trace = []
    for tool_result in tool_results:
        if not _is_successful_rule_tool_result(tool_result):
            continue
        result = tool_result.get("result")
        if not isinstance(result, dict):
            continue
        edits.extend(_safe_rule_edits(result.get("edits")))
        trace_entry = _safe_rule_trace_entry(tool_result, result.get("trace"))
        if trace_entry is not None:
            rule_trace.append(trace_entry)
    if not edits and not rule_trace:
        return None
    patch: dict = {}
    if edits:
        patch["edits"] = edits
    if rule_trace:
        patch["ruleTrace"] = rule_trace
    return patch


def _is_successful_rule_tool_result(tool_result: dict) -> bool:
    return (
        isinstance(tool_result, dict)
        and tool_result.get("tool") == "resolve_rule"
        and tool_result.get("status") == "ok"
    )


def _safe_rule_edits(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    edits = []
    for edit in value:
        if not isinstance(edit, dict):
            continue
        op = edit.get("op")
        path = edit.get("path")
        if op not in {"add", "set"} or not isinstance(path, str) or not path.strip():
            continue
        edits.append(
            {
                "op": op,
                "path": path,
                "value": edit.get("value"),
            }
        )
    return edits


def _safe_rule_trace_entry(tool_result: dict, value) -> dict | None:
    if not isinstance(value, (dict, list)):
        return None
    entry: dict = {
        "requestId": tool_result.get("requestId"),
        "rulePackId": tool_result.get("package"),
    }
    if isinstance(value, dict):
        rule_ref = value.get("ruleRef")
        if isinstance(rule_ref, str) and rule_ref.strip():
            entry["ruleRef"] = rule_ref
        trace = value.get("trace", value)
        if isinstance(trace, (dict, list)):
            entry["trace"] = trace
    else:
        entry["trace"] = value
    if "ruleRef" not in entry:
        entry["ruleRef"] = str(tool_result.get("requestId") or "resolve_rule")
    return {
        key: item
        for key, item in entry.items()
        if isinstance(item, (dict, list)) or isinstance(item, str) and item
    }
