import json
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from trpg_service.build_workbench.decision_agenda import gate_crossing_warnings
from trpg_service.build_workbench.playability import (
    canonical_content_hash,
    current_playability_snapshot,
    validate_generation_contract,
    validate_play_unit_graph,
    validate_playability_contract,
    validate_semantic_gate_report,
)
from trpg_service.stage_sessions.build_scenario_readiness import (
    validate_scenario_readiness,
)
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.stage_sessions.workspace_state import build_workbench
from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools


@dataclass
class StageBuildTools(ToolDefinitionProviderMixin):
    validation_bridge: object | None = None

    def _tool_handlers(self) -> dict:
        return {
            "save_background_package_draft": self.save_background_package_draft,
            "save_rule_package_draft": self.save_rule_package_draft,
            "save_scenario_draft": self.save_scenario_draft,
            "record_build_semantic_gate_report": self.record_build_semantic_gate_report,
            "record_generation_contract": self.record_generation_contract,
            "record_play_unit_graph": self.record_play_unit_graph,
            "record_playability_contract": self.record_playability_contract,
            "validate_background_package_draft": self.validate_background_package_draft,
            "validate_rule_package_draft": self.validate_rule_package_draft,
            "validate_scenario_draft": self.validate_scenario_draft,
        }

    def save_scenario_draft(self, request: dict, workspace: dict) -> dict:
        scenario = request.get("scenario")
        if not isinstance(scenario, dict):
            return {"ok": False, "reason": "missing_scenario"}
        return self._save_build_draft(
            request=request,
            workspace=workspace,
            draft_type="scenario",
            content=scenario,
        )

    def save_background_package_draft(self, request: dict, workspace: dict) -> dict:
        package = request.get("backgroundPackage")
        if not isinstance(package, dict):
            return {"ok": False, "reason": "missing_background_package"}
        return self._save_build_draft(
            request=request,
            workspace=workspace,
            draft_type="background-package",
            content=package,
        )

    def save_rule_package_draft(self, request: dict, workspace: dict) -> dict:
        package = request.get("rulePackage")
        if not isinstance(package, dict):
            return {"ok": False, "reason": "missing_rule_package"}
        return self._save_build_draft(
            request=request,
            workspace=workspace,
            draft_type="rule-package",
            content=package,
        )

    def _save_build_draft(
        self,
        request: dict,
        workspace: dict,
        draft_type: str,
        content: dict,
    ) -> dict:
        previous_draft = self._previous_draft_for_save(request, workspace, draft_type)
        changed_sections = (
            _changed_top_level_sections(previous_draft.get("content"), content)
            if previous_draft is not None
            else []
        )
        draft_request = {
            "draftId": request.get("draftId"),
            "draftType": draft_type,
            "title": request.get("title"),
            "content": content,
            "sourceEventIds": request.get("sourceEventIds"),
        }
        result = StageWorkspaceTools().save_draft_version(draft_request, workspace)
        if not result.get("ok"):
            return result
        draft = result["draft"]
        build_workspace = workspace.setdefault("buildWorkspace", {})
        draft_artifacts = build_workspace.setdefault("draftArtifacts", {})
        draft_artifacts[draft_type] = {
            "draftId": draft["id"],
            "version": draft["version"],
            "title": draft.get("title"),
        }
        warnings = gate_crossing_warnings(workspace, draft_type, changed_sections)
        if warnings:
            result["warnings"] = warnings
        return result

    def validate_scenario_draft(self, request: dict, workspace: dict) -> dict:
        draft_id = request.get("draftId")
        if not isinstance(draft_id, str) or not draft_id.strip():
            return {"ok": False, "reason": "missing_draft_id"}
        draft = self._find_draft(workspace, draft_id.strip())
        if draft is None:
            return {
                "ok": False,
                "reason": "draft_not_found",
                "draftId": draft_id,
            }
        validation = self._validate_payload(draft["content"], schema="scenario")
        validation = self._with_scenario_readiness(validation, draft["content"])
        validation = self._with_validation_change(
            validation,
            previous=draft.get("validation"),
        )
        draft["validation"] = validation
        return self._validation_tool_result(draft, validation)

    def validate_background_package_draft(self, request: dict, workspace: dict) -> dict:
        return self._validate_build_draft(
            request=request,
            workspace=workspace,
            draft_type="background-package",
            schema="background-package",
        )

    def validate_rule_package_draft(self, request: dict, workspace: dict) -> dict:
        return self._validate_build_draft(
            request=request,
            workspace=workspace,
            draft_type="rule-package",
            schema="rule-engine",
        )

    def record_playability_contract(self, request: dict, workspace: dict) -> dict:
        context = self._playability_record_context(request, workspace)
        if context.get("ok") is False:
            return context
        draft = context["draft"]
        product_type = context["productType"]
        contract = (
            request.get("playabilityContract")
            if "playabilityContract" in request
            else request.get("contract")
        )
        contract, relocated = self._with_latest_draft_metadata(
            contract,
            draft=draft,
            product_type=product_type,
            id_field="contractId",
            id_prefix="playability_contract",
        )
        validation = validate_playability_contract(
            contract,
            draft=draft,
            product_type=product_type,
        )
        if not validation.get("ok"):
            return validation
        stored = self._store_playability_record(
            workspace,
            collection="contracts",
            id_field="contractId",
            record=validation["contract"],
        )
        return self._record_success(
            record_type="playabilityContract",
            draft=draft,
            key="contract",
            record=stored,
            metadata_relocated=context["metadataRelocated"] or relocated,
        )

    def record_play_unit_graph(self, request: dict, workspace: dict) -> dict:
        context = self._playability_record_context(request, workspace)
        if context.get("ok") is False:
            return context
        draft = context["draft"]
        product_type = context["productType"]
        graph = request.get("playUnitGraph") if "playUnitGraph" in request else request.get("graph")
        graph, relocated = self._with_latest_draft_metadata(
            graph,
            draft=draft,
            product_type=product_type,
            id_field="graphId",
            id_prefix="play_unit_graph",
        )
        validation = validate_play_unit_graph(
            graph,
            draft=draft,
            product_type=product_type,
        )
        if not validation.get("ok"):
            return validation
        stored = self._store_playability_record(
            workspace,
            collection="playUnitGraphs",
            id_field="graphId",
            record=validation["playUnitGraph"],
        )
        return self._record_success(
            record_type="playUnitGraph",
            draft=draft,
            key="playUnitGraph",
            record=stored,
            metadata_relocated=context["metadataRelocated"] or relocated,
        )

    def record_generation_contract(self, request: dict, workspace: dict) -> dict:
        context = self._playability_record_context(request, workspace)
        if context.get("ok") is False:
            return context
        draft = context["draft"]
        product_type = context["productType"]
        contract = (
            request.get("generationContract")
            if "generationContract" in request
            else request.get("contract")
        )
        contract, relocated = self._with_latest_draft_metadata(
            contract,
            draft=draft,
            product_type=product_type,
            id_field="generationContractId",
            id_prefix="generation_contract",
        )
        validation = validate_generation_contract(
            contract,
            draft=draft,
            product_type=product_type,
        )
        if not validation.get("ok"):
            return validation
        stored = self._store_playability_record(
            workspace,
            collection="generationContracts",
            id_field="generationContractId",
            record=validation["generationContract"],
        )
        return self._record_success(
            record_type="generationContract",
            draft=draft,
            key="generationContract",
            record=stored,
            metadata_relocated=context["metadataRelocated"] or relocated,
        )

    def record_build_semantic_gate_report(self, request: dict, workspace: dict) -> dict:
        context = self._playability_record_context(request, workspace)
        if context.get("ok") is False:
            return context
        draft = context["draft"]
        product_type = context["productType"]
        snapshot = current_playability_snapshot(workspace, product_type)
        contract = snapshot.get("contract")
        if not isinstance(contract, dict):
            return {
                "ok": False,
                "reason": "missing_playability_contract",
                "draftId": draft["id"],
            }
        graph = snapshot.get("graph")
        if not isinstance(graph, dict):
            return {
                "ok": False,
                "reason": "missing_play_unit_graph",
                "draftId": draft["id"],
            }
        generation_contract = snapshot.get("generationContract")
        generation_contract = self._valid_generation_contract(
            generation_contract,
            draft=draft,
            product_type=product_type,
        )
        if (
            self._generation_contract_required(contract, graph)
            and generation_contract is None
        ):
            return {
                "ok": False,
                "reason": "missing_generation_contract",
                "draftId": draft["id"],
            }
        report = (
            request.get("semanticGateReport")
            if "semanticGateReport" in request
            else request.get("report")
        )
        report, relocated = self._with_latest_draft_metadata(
            report,
            draft=draft,
            product_type=product_type,
            id_field="reportId",
            id_prefix="semantic_gate_report",
        )
        validation = validate_semantic_gate_report(
            report,
            draft=draft,
            contract=contract,
            graph=graph,
            generation_contract=(
                generation_contract if isinstance(generation_contract, dict) else None
            ),
            product_type=product_type,
        )
        if not validation.get("ok"):
            return validation
        stored = self._store_playability_record(
            workspace,
            collection="semanticGateReports",
            id_field="reportId",
            record=validation["semanticGateReport"],
        )
        return self._record_success(
            record_type="semanticGateReport",
            draft=draft,
            key="semanticGateReport",
            record=stored,
            metadata_relocated=context["metadataRelocated"] or relocated,
        )

    def _validate_build_draft(
        self,
        request: dict,
        workspace: dict,
        draft_type: str,
        schema: str,
    ) -> dict:
        draft_id = request.get("draftId")
        if not isinstance(draft_id, str) or not draft_id.strip():
            return {"ok": False, "reason": "missing_draft_id"}
        draft = self._find_draft(workspace, draft_id.strip(), draft_type)
        if draft is None:
            return {
                "ok": False,
                "reason": "draft_not_found",
                "draftId": draft_id,
            }
        validation = self._validate_payload(draft["content"], schema=schema)
        validation = self._with_validation_change(
            validation,
            previous=draft.get("validation"),
        )
        draft["validation"] = validation
        return self._validation_tool_result(draft, validation)

    def _find_draft(
        self,
        workspace: dict,
        draft_id: str,
        draft_type: str = "scenario",
    ) -> dict | None:
        candidates = []
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("id") == draft_id and draft.get("draftType") == draft_type:
                candidates.append(draft)
        if not candidates:
            return None
        return max(candidates, key=self._draft_version_sort_key)

    def _draft_version_sort_key(self, draft: dict) -> int:
        version = draft.get("version")
        if isinstance(version, bool):
            return -1
        if isinstance(version, int):
            return version
        if isinstance(version, str) and version.strip().isdigit():
            return int(version.strip())
        return -1

    def _latest_draft(self, workspace: dict, draft_type: str) -> dict | None:
        candidates = []
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("draftType") == draft_type:
                candidates.append(draft)
        if not candidates:
            return None
        return max(candidates, key=self._draft_version_sort_key)

    def _previous_draft_for_save(
        self,
        request: dict,
        workspace: dict,
        draft_type: str,
    ) -> dict | None:
        draft_id = request.get("draftId")
        if isinstance(draft_id, str) and draft_id.strip():
            return self._find_draft(workspace, draft_id.strip(), draft_type)
        return self._latest_draft(workspace, draft_type)

    def _playability_record_context(self, request: dict, workspace: dict) -> dict:
        product_type = self._product_type(request)
        draft = self._latest_draft(workspace, product_type)
        if draft is None:
            draft_id = request.get("draftId")
            if isinstance(draft_id, str) and draft_id.strip():
                return {
                    "ok": False,
                    "reason": "draft_not_found",
                    "draftId": draft_id,
                }
            return {
                "ok": False,
                "reason": "draft_not_found",
                "productType": product_type,
            }
        return {
            "ok": True,
            "draft": draft,
            "productType": product_type,
            "metadataRelocated": self._request_metadata_relocated(
                request,
                draft=draft,
                product_type=product_type,
            ),
        }

    def _product_type(self, request: dict) -> str:
        product_type = request.get("productType")
        if not isinstance(product_type, str) or not product_type.strip():
            return "scenario"
        return product_type.strip()

    def _with_latest_draft_metadata(
        self,
        record: object,
        *,
        draft: dict,
        product_type: str,
        id_field: str,
        id_prefix: str,
    ) -> tuple[object, bool]:
        if not isinstance(record, dict):
            return record, False
        prepared = deepcopy(record)
        relocated = self._record_metadata_relocated(
            prepared,
            draft=draft,
            product_type=product_type,
        )
        prepared["productType"] = product_type
        prepared["draftId"] = draft["id"]
        prepared["draftVersion"] = draft["version"]
        prepared["contentHash"] = self._draft_content_hash(draft)
        record_id = prepared.get(id_field)
        if not isinstance(record_id, str) or not record_id.strip() or relocated:
            prepared[id_field] = f"{id_prefix}_{uuid4().hex}"
        return prepared, relocated

    def _request_metadata_relocated(
        self,
        request: dict,
        *,
        draft: dict,
        product_type: str,
    ) -> bool:
        return self._metadata_relocated(
            request,
            draft=draft,
            product_type=product_type,
            fields=("productType", "draftId", "draftVersion", "contentHash"),
        )

    def _record_metadata_relocated(
        self,
        record: dict,
        *,
        draft: dict,
        product_type: str,
    ) -> bool:
        return self._metadata_relocated(
            record,
            draft=draft,
            product_type=product_type,
            fields=("productType", "draftId", "draftVersion", "contentHash"),
        )

    def _metadata_relocated(
        self,
        value: dict,
        *,
        draft: dict,
        product_type: str,
        fields: tuple[str, ...],
    ) -> bool:
        expected = {
            "productType": product_type,
            "draftId": draft["id"],
            "draftVersion": draft["version"],
            "contentHash": self._draft_content_hash(draft),
        }
        return any(field in value and value.get(field) != expected[field] for field in fields)

    def _draft_content_hash(self, draft: dict) -> str | None:
        if isinstance(draft.get("contentHash"), str) and draft["contentHash"].strip():
            return draft["contentHash"]
        if "content" in draft:
            return canonical_content_hash(draft["content"])
        return None

    def _store_playability_record(
        self,
        workspace: dict,
        *,
        collection: str,
        id_field: str,
        record: dict,
    ) -> dict:
        playability = self._playability_workspace(workspace)
        records = playability.get(collection)
        if not isinstance(records, list):
            records = []
            playability[collection] = records
        record_id = record.get(id_field)
        stored = deepcopy(record)
        for index, existing in enumerate(records):
            if isinstance(existing, dict) and existing.get(id_field) == record_id:
                records[index] = stored
                return deepcopy(stored)
        records.append(stored)
        return deepcopy(stored)

    def _playability_workspace(self, workspace: dict) -> dict:
        workbench = build_workbench(workspace)
        playability = workbench.get("playability")
        if not isinstance(playability, dict):
            playability = {}
            workbench["playability"] = playability
        return playability

    def _valid_generation_contract(
        self,
        generation_contract: object,
        *,
        draft: dict,
        product_type: str,
    ) -> dict | None:
        if not isinstance(generation_contract, dict):
            return None
        validation = validate_generation_contract(
            generation_contract,
            draft=draft,
            product_type=product_type,
        )
        if validation.get("ok") and isinstance(validation.get("generationContract"), dict):
            return validation["generationContract"]
        return None

    def _generation_contract_required(self, contract: dict, graph: dict) -> bool:
        source_mode = contract.get("sourceMode")
        if isinstance(source_mode, dict) and any(
            source_mode.get(flag) is True
            for flag in ("randomRequested", "proceduralGenerated")
        ):
            return True
        capabilities = contract.get("requiredCapabilities")
        if (
            isinstance(capabilities, dict)
            and capabilities.get("supportsRandomization") is True
        ):
            return True
        boundaries = contract.get("globalBoundaries")
        if isinstance(boundaries, dict):
            policy = boundaries.get("randomnessPolicy")
            if isinstance(policy, str) and policy != "none":
                return True

        units = graph.get("units")
        if not isinstance(units, list):
            return False
        return any(
            isinstance(unit, dict) and self._unit_requires_generation_contract(unit)
            for unit in units
        )

    def _unit_requires_generation_contract(self, unit: dict) -> bool:
        if self._string_list_values(unit.get("unitKinds")) & {"generator", "random-table"}:
            return True
        profile = unit.get("randomnessProfile")
        if not isinstance(profile, dict):
            return False
        if any(
            profile.get(flag) is True
            for flag in (
                "randomizesContent",
                "prepareRandomizesContent",
                "runRandomizesContent",
                "randomizesDuringPrepare",
                "randomizesDuringRun",
            )
        ):
            return True
        for key in (
            "mode",
            "policy",
            "randomnessPolicy",
            "preparePolicy",
            "runPolicy",
            "prepareMode",
            "runMode",
            "generationTiming",
        ):
            if self._randomness_profile_value_requires_generation(profile.get(key)):
                return True
        return False

    def _randomness_profile_value_requires_generation(self, value: object) -> bool:
        if isinstance(value, bool):
            return value
        if not isinstance(value, str):
            return False
        normalized = value.strip().lower()
        if normalized in {"", "none", "off", "false", "static", "authored"}:
            return False
        return True

    def _string_list_values(self, value: object) -> set[str]:
        if not isinstance(value, list):
            return set()
        values: set[str] = set()
        for item in value:
            if isinstance(item, str):
                values.add(item)
            elif isinstance(item, dict) and isinstance(item.get("facetId"), str):
                values.add(item["facetId"])
        return values

    def _record_success(
        self,
        *,
        record_type: str,
        draft: dict,
        key: str,
        record: dict,
        metadata_relocated: bool = False,
    ) -> dict:
        result = {
            "ok": True,
            "recordType": record_type,
            "draftId": draft["id"],
            "version": draft["version"],
            key: deepcopy(record),
        }
        if metadata_relocated:
            result["note"] = (
                f"metadata relocated to the latest draft (v{draft['version']})"
            )
        return result

    def _validate_payload(self, payload: dict, schema: str) -> dict:
        if self.validation_bridge is None:
            return _failed_validation_report(
                schema,
                "validation bridge is not configured",
            )
        if hasattr(self.validation_bridge, "validate_json_payload"):
            result = self.validation_bridge.validate_json_payload(payload, schema)
            if isinstance(result, dict):
                normalized = dict(result)
                normalized.pop("audit", None)
                return normalized
            return _failed_validation_report(schema, "validator returned no report")
        return _failed_validation_report(
            schema,
            "validation bridge does not support JSON payload validation",
        )

    def _with_scenario_readiness(self, validation: dict, scenario: dict) -> dict:
        readiness = validate_scenario_readiness(scenario)
        merged = dict(validation)
        diagnostics = [
            item
            for item in merged.get("diagnostics") or []
            if isinstance(item, dict)
        ]
        diagnostics.extend(
            _readiness_diagnostic("error", message)
            for message in readiness["errors"]
        )
        diagnostics.extend(
            _readiness_diagnostic("warning", message)
            for message in readiness["warnings"]
        )
        diagnostics.sort(key=_diagnostic_sort_key)
        merged["diagnostics"] = diagnostics[:100]
        merged["diagnosticsIncomplete"] = bool(
            merged.get("diagnosticsIncomplete") or len(diagnostics) > 100
        )
        merged["errorCount"] = sum(
            item.get("severity") == "error" for item in diagnostics
        )
        merged["warningCount"] = sum(
            item.get("severity") == "warning" for item in diagnostics
        )
        merged["passed"] = bool(
            merged.get("execution") == "completed" and not merged["errorCount"]
        )
        merged["diagnosticDigest"] = _diagnostic_digest(diagnostics)
        merged["readiness"] = readiness
        return merged

    def _with_validation_change(
        self,
        validation: dict,
        *,
        previous,
    ) -> dict:
        current_identities = _diagnostic_identities(validation)
        previous_identities = _diagnostic_identities(previous)
        merged = dict(validation)
        merged["change"] = {
            "added": len(current_identities - previous_identities),
            "resolved": len(previous_identities - current_identities),
            "unchanged": len(current_identities & previous_identities),
        }
        return merged

    def _validation_tool_result(self, draft: dict, validation: dict) -> dict:
        executed = validation.get("execution") == "completed"
        return {
            "ok": executed,
            "outcome": "passed" if validation.get("passed") else "needs-work",
            "detail": _validation_detail(validation),
            "draftId": draft["id"],
            "version": draft["version"],
            "validation": validation,
        }


def _changed_top_level_sections(previous, current: dict) -> list[str]:
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return []
    keys = set(previous) | set(current)
    return sorted(key for key in keys if previous.get(key) != current.get(key))


def _failed_validation_report(schema: str, message: str) -> dict:
    diagnostics = [_readiness_diagnostic("error", message)]
    return {
        "schema": schema,
        "execution": "failed",
        "passed": False,
        "errorCount": 1,
        "warningCount": 0,
        "diagnostics": diagnostics,
        "diagnosticsIncomplete": True,
        "diagnosticDigest": _diagnostic_digest(diagnostics),
    }


def _readiness_diagnostic(severity: str, message: str) -> dict:
    return {
        "severity": severity,
        "path": None,
        "message": str(message),
    }


def _diagnostic_sort_key(item: dict) -> tuple:
    severity_order = 0 if item.get("severity") == "error" else 1
    path = item.get("path")
    return (
        severity_order,
        path is None,
        path or "",
        item.get("message") or "",
    )


def _diagnostic_digest(diagnostics: list[dict]) -> str:
    canonical = json.dumps(
        diagnostics,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def _diagnostic_identities(value) -> set[tuple[str | None, str | None, str | None]]:
    if not isinstance(value, dict):
        return set()
    return {
        (
            item.get("severity"),
            item.get("path"),
            item.get("message"),
        )
        for item in value.get("diagnostics") or []
        if isinstance(item, dict)
    }


def _validation_detail(validation: dict) -> str:
    if validation.get("execution") != "completed":
        return "校验执行失败"
    error_count = validation.get("errorCount")
    if isinstance(error_count, int) and error_count > 0:
        return f"发现 {error_count} 项待修复"
    warning_count = validation.get("warningCount")
    if isinstance(warning_count, int) and warning_count > 0:
        return f"校验通过，发现 {warning_count} 项警告"
    return "校验通过"
