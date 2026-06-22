from dataclasses import dataclass
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


@dataclass
class StageBuildBundleTools:
    engine: Engine
    artifact_root: Path
    validation_bridge: object | None = None
    bundle_bridge: object | None = None

    def tool_handlers(self) -> dict:
        return {"seal_scenario_bundle": self.seal_scenario_bundle}

    def seal_scenario_bundle(self, request: dict, workspace: dict) -> dict:
        draft = self._scenario_draft(request, workspace)
        if draft is None:
            return {
                "ok": False,
                "reason": "draft_not_found",
                "draftId": request.get("draftId"),
            }
        scenario = draft.get("content")
        if not isinstance(scenario, dict):
            return {"ok": False, "reason": "invalid_scenario_draft"}
        scenario_id = self._scenario_id(request, scenario)
        safe_id = self._safe_bundle_id(scenario_id)
        scenario_file = f"{safe_id}.scn.json"
        manifest = {
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "scenarioId": scenario_id,
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": scenario_file},
        }
        seal_id = _request_string(request, "sealId") or f"stage-{uuid4().hex}"
        provenance = self._build_provenance(draft, workspace)
        bundle_path = self._write_scenario_bundle(
            seal_id=seal_id,
            safe_id=safe_id,
            manifest=manifest,
            scenario_file=scenario_file,
            scenario=scenario,
            build_provenance=provenance,
        )
        validation_report = self._validate_scenario_outputs(
            seal_id=seal_id,
            scenario_file=scenario_file,
            scenario=scenario,
            scenario_bundle_path=bundle_path,
        )
        if validation_report["status"] != "valid":
            return {
                "ok": False,
                "reason": self._validation_failure_reason(validation_report),
                "validationReport": validation_report,
            }
        with session_scope(self.engine) as session:
            artifact = self._register_scenario_bundle(
                session=session,
                path=bundle_path,
                manifest=manifest,
                draft_id=draft["id"],
                validation_report=validation_report,
            )
            scenario_bundle = {
                "artifactId": artifact.id,
                "path": artifact.path,
                "draftId": draft["id"],
                "validationStatus": artifact.validation_status,
            }
        build_workspace = workspace.setdefault("buildWorkspace", {})
        build_workspace["sealedScenarioBundle"] = scenario_bundle
        draft["sealedScenarioBundle"] = scenario_bundle
        return {
            "ok": True,
            "scenarioBundle": scenario_bundle,
            "validationReport": validation_report,
        }

    def _scenario_draft(self, request: dict, workspace: dict) -> dict | None:
        draft_id = _request_string(request, "draftId") or self._current_scenario_draft_id(
            workspace
        )
        if draft_id is None:
            return None
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("id") == draft_id and draft.get("draftType") == "scenario":
                return draft
        return None

    def _current_scenario_draft_id(self, workspace: dict) -> str | None:
        build_workspace = workspace.get("buildWorkspace")
        if not isinstance(build_workspace, dict):
            return None
        draft_artifacts = build_workspace.get("draftArtifacts")
        if not isinstance(draft_artifacts, dict):
            return None
        scenario_pointer = draft_artifacts.get("scenario")
        if not isinstance(scenario_pointer, dict):
            return None
        return _request_string(scenario_pointer, "draftId")

    def _scenario_id(self, request: dict, scenario: dict) -> str:
        requested = _request_string(request, "bundleId")
        if requested:
            return self._safe_bundle_id(requested)
        meta = scenario.get("meta") if isinstance(scenario.get("meta"), dict) else {}
        scenario_id = _request_string(meta, "scenarioId")
        return scenario_id or "scenario"

    def _safe_bundle_id(self, scenario_id: str) -> str:
        safe_id = re.sub(r"[^\w.-]+", "-", scenario_id, flags=re.UNICODE).strip(".-")
        return safe_id or "scenario"

    def _build_provenance(self, draft: dict, workspace: dict) -> dict:
        return {
            "type": "build-world-stage",
            "draftId": draft["id"],
            "draftVersion": draft.get("version"),
            "title": draft.get("title"),
            "summaries": workspace.get("summaries") or [],
            "materialIndex": workspace.get("materialIndex") or [],
        }

    def _write_scenario_bundle(
        self,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        scenario_file: str,
        scenario: dict,
        build_provenance: dict,
    ) -> Path:
        target_dir = self.artifact_root / "scenario" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.scenario-bundle.zip"
        with ZipFile(target, "w") as output:
            output.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                scenario_file,
                json.dumps(scenario, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                "build-provenance.json",
                json.dumps(build_provenance, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr("index.md", self._scenario_index_markdown(safe_id, scenario_file))
        return target

    def _scenario_index_markdown(self, safe_id: str, scenario_file: str) -> str:
        return "\n".join(
            [
                f"# {safe_id} scenario bundle",
                "",
                f"- Scenario: `{scenario_file}`",
                "- Handoff: build-world -> prepare-world",
            ]
        )

    def _validate_scenario_outputs(
        self,
        seal_id: str,
        scenario_file: str,
        scenario: dict,
        scenario_bundle_path: Path,
    ) -> dict:
        report: dict = {"status": "valid", "checks": []}
        validation_dir = self.artifact_root / "scenario" / seal_id / ".validation"
        validation_dir.mkdir(parents=True, exist_ok=True)
        scenario_path = validation_dir / scenario_file
        scenario_path.write_text(
            json.dumps(scenario, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        if self.validation_bridge is not None:
            result = self.validation_bridge.validate(scenario_path)
            report["checks"].append(self._bridge_result_payload("validate-scenario", result))
            if not result.ok:
                report["status"] = "invalid"
        if self.bundle_bridge is not None:
            result = self.bundle_bridge.verify(scenario_bundle_path)
            report["checks"].append(
                self._bridge_result_payload("verify-scenario-bundle", result)
            )
            if not result.ok:
                report["status"] = "invalid"
        return report

    def _validation_failure_reason(self, validation_report: dict) -> str:
        failed_check = next(
            (
                check
                for check in validation_report.get("checks") or []
                if not check.get("ok")
            ),
            {},
        )
        if failed_check.get("check") == "validate-scenario":
            return "scenario_output_validation_failed"
        return "scenario_bundle_verification_failed"

    def _bridge_result_payload(self, check: str, result) -> dict:
        return {
            "check": check,
            "ok": bool(result.ok),
            "returncode": getattr(result, "returncode", None),
            "stdout": getattr(result, "stdout", ""),
            "stderr": getattr(result, "stderr", ""),
            "command": list(getattr(result, "command", [])),
        }

    def _register_scenario_bundle(
        self,
        session,
        path: Path,
        manifest: dict,
        draft_id: str,
        validation_report: dict,
    ) -> ArtifactRecord:
        artifact = ArtifactRecord(
            kind="scenario-bundle",
            project_id=None,
            path=str(path),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            schema_name=None,
            validation_status=validation_report.get("status") or "skipped",
            validation_report=validation_report,
            bundle_status="valid",
            bundle_manifest=manifest,
            source={
                "type": "build-world-stage",
                "draftId": draft_id,
            },
        )
        return add_artifact(session, artifact)


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
