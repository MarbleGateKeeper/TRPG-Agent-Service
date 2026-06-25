from dataclasses import dataclass
import json
from pathlib import Path
from pathlib import PurePosixPath
import re
from tempfile import NamedTemporaryFile
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED
from zipfile import ZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.build_workbench.readiness import build_workbench_readiness
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact
from trpg_service.stage_sessions.ledger_prompt import compact_confirmation_ledger


REQUIRED_SCENARIO_BUILD_MILESTONES = (
    "scope_budget",
    "diverse_skeleton",
    "default_timeline",
    "beats_details_sea",
    "player_packaging",
)

REQUIRED_SCENARIO_CONFIRMATIONS = (
    "difficulty-presets",
    "rules-full-mechanics",
)

REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS = (
    "background-package-scope",
    "background-package-canon-contents",
    "background-package-hard-constraints",
    "background-package-canon-fidelity",
)

REQUIRED_RULE_PACKAGE_CONFIRMATIONS = (
    "rule-package-input-scope",
    "rule-package-mechanics-full",
    "rule-package-content-catalog-runtime-extensible",
    "rule-package-worked-examples-coverage",
    "rule-package-overrides-conflicts",
)

MAX_RULE_PACKAGE_REPORT_ERRORS = 10
MAX_RULE_PACKAGE_REPORT_ERROR_LENGTH = 300
MAX_RULE_PACKAGE_REPORT_SUMMARY_LENGTH = 500

BUILD_CONFIRMATION_DONE_STATUSES = {
    "accepted",
    "accepted-with-edits",
    "confirmed",
    "edited",
    "not-applicable",
    "rejected-resolved",
    "resolved",
    "waived",
}

BUILD_OPEN_STATUSES = {
    "blocked",
    "needs-review",
    "open",
    "pending",
    "pending-review",
    "todo",
}

CANON_FIDELITY_PASSING_STATUSES = {
    "passed",
    "passed-with-waivers",
    "waived",
}

CANON_FIDELITY_OPEN_STATUSES = {
    "blocked",
    "failed",
    "needs-review",
    "open",
    "pending",
    "pending-review",
}

CANON_FIDELITY_BLOCKING_SEVERITIES = {
    "blocker",
    "blocking",
    "critical",
    "high",
}


@dataclass
class StageBuildBundleTools:
    engine: Engine
    artifact_root: Path
    validation_bridge: object | None = None
    bundle_bridge: object | None = None
    rule_package_verification_bridge: object | None = None

    def tool_handlers(self) -> dict:
        return {
            "seal_background_package": self.seal_background_package,
            "seal_rule_package": self.seal_rule_package,
            "seal_scenario_bundle": self.seal_scenario_bundle,
        }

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
        validation_error = self._draft_validation_error(draft)
        if validation_error is not None:
            return validation_error
        preseal_error = self._scenario_preseal_error(draft, scenario, workspace)
        if preseal_error is not None:
            return preseal_error
        if self.validation_bridge is None:
            return {
                "ok": False,
                "reason": "missing_validation_bridge",
                "draftId": draft.get("id"),
            }
        if self.bundle_bridge is None:
            return {
                "ok": False,
                "reason": "missing_bundle_bridge",
                "draftId": draft.get("id"),
            }
        readiness_error = self._workbench_readiness_error(workspace, "scenario")
        if readiness_error is not None:
            return readiness_error
        scenario_id = self._scenario_id(request, scenario)
        safe_id = self._safe_bundle_id(scenario_id)
        scenario_file = f"{safe_id}.scn.json"
        dependencies_or_error = self._scenario_dependencies(request)
        if isinstance(dependencies_or_error, dict):
            return dependencies_or_error
        dependencies = dependencies_or_error
        manifest = {
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "scenarioId": scenario_id,
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": scenario_file},
            "mustNotContain": ["*.review.md", "*.camp.json"],
        }
        if dependencies:
            manifest["vendoredDependencies"] = [
                dependency["manifestEntry"] for dependency in dependencies
            ]
        seal_id = _request_string(request, "sealId") or f"stage-{uuid4().hex}"
        provenance = self._build_provenance(draft, workspace)
        bundle_path = self._write_scenario_bundle(
            seal_id=seal_id,
            safe_id=safe_id,
            manifest=manifest,
            scenario_file=scenario_file,
            scenario=scenario,
            build_provenance=provenance,
            dependencies=dependencies,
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
                workspace=workspace,
            )
            scenario_bundle = {
                "artifactId": artifact.id,
                "draftId": draft["id"],
                "validationStatus": artifact.validation_status,
            }
            scenario_bundle_workspace = {**scenario_bundle, "path": artifact.path}
            self._record_sealed_workbench_artifact(
                workspace,
                product_type="scenario",
                artifact=artifact,
                draft_id=draft["id"],
            )
        build_workspace = workspace.setdefault("buildWorkspace", {})
        build_workspace["sealedScenarioBundle"] = scenario_bundle_workspace
        draft["sealedScenarioBundle"] = scenario_bundle_workspace
        return {
            "ok": True,
            "scenarioBundle": scenario_bundle,
            "validationReport": validation_report,
        }

    def seal_background_package(self, request: dict, workspace: dict) -> dict:
        draft = self._draft(request, workspace, "background-package")
        if draft is None:
            return {
                "ok": False,
                "reason": "draft_not_found",
                "draftId": request.get("draftId"),
            }
        package = draft.get("content")
        if not isinstance(package, dict):
            return {"ok": False, "reason": "invalid_background_package_draft"}
        validation_error = self._draft_validation_error(draft)
        if validation_error is not None:
            return validation_error
        preseal_error = self._library_preseal_error(
            draft=draft,
            package=package,
            workspace=workspace,
            product_type="background-package",
            required_confirmations=REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS,
        )
        if preseal_error is not None:
            return preseal_error
        readiness_error = self._workbench_readiness_error(
            workspace,
            "background-package",
        )
        if readiness_error is not None:
            return readiness_error
        package_id = self._package_id(request, package, "background-package")
        package_file = f"{package_id}.bgpkg.json"
        manifest = self._build_library_manifest(
            bundle_type="background-package",
            package_id=package_id,
            primary_role="background-package",
            primary_file=package_file,
        )
        seal_id = _request_string(request, "sealId") or f"stage-{uuid4().hex}"
        provenance = self._build_provenance(
            draft,
            workspace,
            product_type="background-package",
        )
        bundle_path = self._write_background_package_bundle(
            seal_id=seal_id,
            safe_id=package_id,
            manifest=manifest,
            package_file=package_file,
            package=package,
            build_provenance=provenance,
        )
        verification_report = self._verify_library_bundle(
            bundle_path,
            "verify-background-package-bundle",
        )
        if verification_report["status"] != "valid":
            return {
                "ok": False,
                "reason": "background_package_bundle_verification_failed",
                "verificationReport": verification_report,
            }
        with session_scope(self.engine) as session:
            artifact = self._register_library_bundle(
                session=session,
                path=bundle_path,
                manifest=manifest,
                draft_id=draft["id"],
                kind="background-package",
                verification_report=verification_report,
                workspace=workspace,
            )
            background_package = {
                "artifactId": artifact.id,
                "draftId": draft["id"],
                "validationStatus": artifact.validation_status,
            }
            background_package_workspace = {**background_package, "path": artifact.path}
            self._record_sealed_workbench_artifact(
                workspace,
                product_type="background-package",
                artifact=artifact,
                draft_id=draft["id"],
            )
        build_workspace = workspace.setdefault("buildWorkspace", {})
        build_workspace["sealedBackgroundPackage"] = background_package_workspace
        draft["sealedBackgroundPackage"] = background_package_workspace
        return {
            "ok": True,
            "backgroundPackage": background_package,
            "verificationReport": verification_report,
        }

    def seal_rule_package(self, request: dict, workspace: dict) -> dict:
        draft = self._draft(request, workspace, "rule-package")
        if draft is None:
            return {
                "ok": False,
                "reason": "draft_not_found",
                "draftId": request.get("draftId"),
            }
        package = draft.get("content")
        if not isinstance(package, dict):
            return {"ok": False, "reason": "invalid_rule_package_draft"}
        validation_error = self._draft_validation_error(draft)
        if validation_error is not None:
            return validation_error
        preseal_error = self._library_preseal_error(
            draft=draft,
            package=package,
            workspace=workspace,
            product_type="rule-package",
            required_confirmations=REQUIRED_RULE_PACKAGE_CONFIRMATIONS,
        )
        if preseal_error is not None:
            return preseal_error
        package_id = self._package_id(request, package, "rule-package")
        package_file = f"{package_id}.ruleengine.json"
        completeness_error = self._rule_package_completeness_error(
            draft,
            package,
            package_file,
        )
        if completeness_error is not None:
            return completeness_error
        if self.rule_package_verification_bridge is None:
            return {
                "ok": False,
                "reason": "missing_rule_package_verification_bridge",
                "draftId": draft.get("id"),
            }
        readiness_error = self._workbench_readiness_error(workspace, "rule-package")
        if readiness_error is not None:
            return readiness_error
        manifest = self._build_library_manifest(
            bundle_type="rule-package",
            package_id=package_id,
            primary_role="rule-engine",
            primary_file=package_file,
        )
        seal_id = _request_string(request, "sealId") or f"stage-{uuid4().hex}"
        provenance = self._build_provenance(
            draft,
            workspace,
            product_type="rule-package",
        )
        bundle_path = self._write_rule_package_bundle(
            seal_id=seal_id,
            safe_id=package_id,
            manifest=manifest,
            package_file=package_file,
            package=package,
            rules_text=self._rules_text(package, package_id),
            engine_source=self._engine_source(package),
            member_contents=self._member_contents(package),
            build_provenance=provenance,
        )
        verification_report = self._verify_library_bundle(
            bundle_path,
            "verify-rule-package-bundle",
        )
        if verification_report["status"] != "valid":
            return {
                "ok": False,
                "reason": "rule_package_bundle_verification_failed",
                "verificationReport": verification_report,
            }
        with TemporaryDirectory(
            prefix=".rule-package-source-verification-",
            dir=bundle_path.parent,
        ) as verification_root:
            rule_engine_dir = Path(verification_root) / f"{package_id}.ruleengine"
            self._extract_rule_package_verification_dir(
                bundle_path,
                rule_engine_dir,
            )
            raw_rule_report = self.rule_package_verification_bridge.verify(
                rule_engine_dir
            )
            rule_report = self._normalize_rule_package_report(raw_rule_report)
        if rule_report.get("ok") is not True:
            return {
                "ok": False,
                "reason": "rule_package_source_verification_failed",
                "draftId": draft["id"],
                "report": self._compact_rule_package_failure_report(rule_report),
            }
        rule_package_verification = self._compact_rule_package_verification(rule_report)
        self._write_rule_package_verification_provenance(
            bundle_path,
            rule_package_verification,
        )
        verification_report = self._verify_library_bundle(
            bundle_path,
            "verify-rule-package-bundle",
        )
        if verification_report["status"] != "valid":
            return {
                "ok": False,
                "reason": "rule_package_bundle_verification_failed",
                "verificationReport": verification_report,
            }
        with session_scope(self.engine) as session:
            artifact = self._register_library_bundle(
                session=session,
                path=bundle_path,
                manifest=manifest,
                draft_id=draft["id"],
                kind="rule-package",
                verification_report=verification_report,
                workspace=workspace,
                source_verification=rule_package_verification,
            )
            rule_package = {
                "artifactId": artifact.id,
                "draftId": draft["id"],
                "validationStatus": artifact.validation_status,
            }
            rule_package_workspace = {
                **rule_package,
                "path": artifact.path,
                "rulePackageVerification": rule_package_verification,
            }
            self._record_sealed_workbench_artifact(
                workspace,
                product_type="rule-package",
                artifact=artifact,
                draft_id=draft["id"],
            )
        build_workspace = workspace.setdefault("buildWorkspace", {})
        build_workspace["sealedRulePackage"] = rule_package_workspace
        draft["sealedRulePackage"] = rule_package_workspace
        return {
            "ok": True,
            "rulePackage": rule_package,
            "verificationReport": verification_report,
            "rulePackageVerification": rule_package_verification,
        }

    def _scenario_draft(self, request: dict, workspace: dict) -> dict | None:
        draft_id = _request_string(request, "draftId") or self._current_draft_id(
            workspace,
            "scenario",
        )
        if draft_id is None:
            return None
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("id") == draft_id and draft.get("draftType") == "scenario":
                return draft
        return None

    def _draft(self, request: dict, workspace: dict, draft_type: str) -> dict | None:
        draft_id = _request_string(request, "draftId") or self._current_draft_id(
            workspace,
            draft_type,
        )
        if draft_id is None:
            return None
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("id") == draft_id and draft.get("draftType") == draft_type:
                return draft
        return None

    def _current_draft_id(self, workspace: dict, draft_type: str) -> str | None:
        build_workspace = workspace.get("buildWorkspace")
        if not isinstance(build_workspace, dict):
            return None
        draft_artifacts = build_workspace.get("draftArtifacts")
        if not isinstance(draft_artifacts, dict):
            return None
        pointer = draft_artifacts.get(draft_type)
        if not isinstance(pointer, dict):
            return None
        return _request_string(pointer, "draftId")

    def _scenario_dependencies(self, request: dict) -> list[dict] | dict:
        raw_ids = request.get("dependencyArtifactIds")
        if raw_ids is None:
            return []
        if not isinstance(raw_ids, list):
            return {"ok": False, "reason": "invalid_dependency_artifact_ids"}
        dependencies: list[dict] = []
        seen: set[str] = set()
        with session_scope(self.engine) as session:
            for raw_id in raw_ids:
                if not isinstance(raw_id, str) or not raw_id.strip():
                    return {"ok": False, "reason": "invalid_dependency_artifact_id"}
                artifact_id = raw_id.strip()
                if artifact_id in seen:
                    continue
                seen.add(artifact_id)
                artifact = session.get(ArtifactRecord, artifact_id)
                if artifact is None:
                    return {
                        "ok": False,
                        "reason": "dependency_artifact_not_found",
                        "artifactId": artifact_id,
                    }
                dependency = self._scenario_dependency_from_artifact(artifact)
                if "reason" in dependency:
                    dependency["artifactId"] = artifact_id
                    return dependency
                dependencies.append(dependency)
        return dependencies

    def _scenario_dependency_from_artifact(self, artifact: ArtifactRecord) -> dict:
        if artifact.kind not in {"background-package", "rule-package"}:
            return {
                "ok": False,
                "reason": "unsupported_dependency_artifact_kind",
                "kind": artifact.kind,
            }
        if artifact.bundle_status != "valid":
            return {"ok": False, "reason": "dependency_bundle_not_valid"}
        path = Path(artifact.path)
        if not path.is_file():
            return {"ok": False, "reason": "dependency_artifact_path_not_found"}
        try:
            with ZipFile(path, "r") as archive:
                source_manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                primary = source_manifest.get("primary")
                if not isinstance(primary, dict):
                    return {"ok": False, "reason": "dependency_primary_missing"}
                if artifact.kind == "background-package":
                    return self._background_dependency(archive, primary)
                return self._rule_dependency(archive, primary)
        except (OSError, KeyError, json.JSONDecodeError):
            return {"ok": False, "reason": "dependency_bundle_unreadable"}

    def _background_dependency(self, archive: ZipFile, primary: dict) -> dict:
        primary_file = self._safe_zip_member_path(primary.get("file"))
        if primary_file is None:
            return {"ok": False, "reason": "dependency_primary_path_unsafe"}
        try:
            package = json.loads(archive.read(primary_file).decode("utf-8"))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError):
            return {"ok": False, "reason": "dependency_primary_unreadable"}
        meta = package.get("meta") if isinstance(package.get("meta"), dict) else {}
        package_id = self._safe_bundle_id(_request_string(meta, "id") or "background-package")
        version = _request_string(meta, "version") or "0.0.0"
        target = f"deps/{package_id}@{self._safe_bundle_id(version)}.bgpkg.json"
        return {
            "manifestEntry": {
                "role": "background-package",
                "package": package_id,
                "version": version,
                "file": target,
            },
            "members": [{"target": target, "content": archive.read(primary_file)}],
        }

    def _rule_dependency(self, archive: ZipFile, primary: dict) -> dict:
        primary_file = self._safe_zip_member_path(primary.get("file"))
        if primary_file is None:
            return {"ok": False, "reason": "dependency_primary_path_unsafe"}
        try:
            package = json.loads(archive.read(primary_file).decode("utf-8"))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError):
            return {"ok": False, "reason": "dependency_primary_unreadable"}
        meta = package.get("meta") if isinstance(package.get("meta"), dict) else {}
        package_id = self._safe_bundle_id(_request_string(meta, "id") or "rule-package")
        version = _request_string(meta, "version") or "0.0.0"
        base_dir = f"deps/{package_id}@{self._safe_bundle_id(version)}.ruleengine"
        primary_target = f"{base_dir}/{Path(primary_file).name}"
        copied_members = [{"target": primary_target, "content": archive.read(primary_file)}]
        manifest_members: list[str] = []
        for source_member in self._rule_package_source_members(package, primary_file):
            try:
                content = archive.read(source_member)
            except KeyError:
                return {
                    "ok": False,
                    "reason": "dependency_member_missing",
                    "member": source_member,
                }
            relative_member = _relative_member(source_member, primary_file)
            target_member = f"{base_dir}/{relative_member}"
            copied_members.append({"target": target_member, "content": content})
            manifest_members.append(target_member)
        return {
            "manifestEntry": {
                "role": "rule-engine",
                "package": package_id,
                "version": version,
                "file": primary_target,
                "members": manifest_members,
            },
            "members": copied_members,
        }

    def _rule_package_source_members(self, package: dict, primary_file: str) -> list[str]:
        members: list[str] = []
        for key in ("entry", "rulesDoc", "vocab", "contentSchema"):
            member = _resolve_sibling_member(primary_file, package.get(key))
            if member is not None:
                members.append(member)
        for key in ("modules", "data", "content"):
            values = package.get(key)
            if not isinstance(values, list):
                continue
            for value in values:
                member = _resolve_sibling_member(primary_file, value)
                if member is not None:
                    members.append(member)
        return list(dict.fromkeys(members))

    def _draft_validation_error(self, draft: dict) -> dict | None:
        validation = draft.get("validation")
        if not isinstance(validation, dict):
            return {
                "ok": False,
                "reason": "draft_not_validated",
                "draftId": draft.get("id"),
            }
        if validation.get("ok") is not True:
            return {
                "ok": False,
                "reason": "draft_validation_failed",
                "draftId": draft.get("id"),
                "validation": validation,
            }
        return None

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

    def _package_id(self, request: dict, package: dict, default: str) -> str:
        requested = _request_string(request, "bundleId")
        if requested:
            return self._safe_bundle_id(requested)
        meta = package.get("meta") if isinstance(package.get("meta"), dict) else {}
        package_id = _request_string(meta, "id")
        return self._safe_bundle_id(package_id or default)

    def _build_library_manifest(
        self,
        bundle_type: str,
        package_id: str,
        primary_role: str,
        primary_file: str,
    ) -> dict:
        return {
            "bundleType": bundle_type,
            "schemaVersion": "0.1",
            "okfVersion": "0.1",
            "scenarioId": package_id,
            "producedBy": "build",
            "primary": {"role": primary_role, "file": primary_file},
            "vendoredDependencies": [],
            "mustNotContain": ["*.review.md", "*.camp.json"],
        }

    def _workbench_readiness_error(
        self,
        workspace: dict,
        product_type: str,
    ) -> dict | None:
        if not isinstance(workspace.get("buildWorkbench"), dict):
            return None
        readiness = build_workbench_readiness(workspace, product_type)
        if readiness.get("ready") is True:
            return None
        return {
            "ok": False,
            "reason": "workbench_not_ready",
            "readiness": readiness,
        }

    def _record_sealed_workbench_artifact(
        self,
        workspace: dict,
        *,
        product_type: str,
        artifact: ArtifactRecord,
        draft_id: str,
    ) -> None:
        workbench = workspace.get("buildWorkbench")
        if not isinstance(workbench, dict):
            return
        session = workbench.setdefault("session", {})
        if not isinstance(session, dict):
            session = {}
            workbench["session"] = session
        session["status"] = "sealed"
        sealed_artifacts = session.setdefault("sealedArtifacts", {})
        if not isinstance(sealed_artifacts, dict):
            sealed_artifacts = {}
            session["sealedArtifacts"] = sealed_artifacts
        metadata = {
            "artifactId": artifact.id,
            "kind": artifact.kind,
            "productType": product_type,
            "sha256": artifact.sha256,
            "sizeBytes": artifact.size_bytes,
            "validationStatus": artifact.validation_status,
            "bundleStatus": artifact.bundle_status,
            "draftId": draft_id,
            "manifestSummary": self._manifest_summary(artifact.bundle_manifest),
        }
        retention_expires_at = _request_string(session, "artifactRetentionExpiresAt")
        if retention_expires_at is not None:
            metadata["retentionExpiresAt"] = retention_expires_at
        sealed_artifacts[product_type] = metadata

    def _manifest_summary(self, manifest) -> dict:
        if not isinstance(manifest, dict):
            return {}
        summary = {
            key: manifest[key]
            for key in (
                "bundleType",
                "schemaVersion",
                "primary",
                "scenarioId",
                "okfVersion",
            )
            if key in manifest
        }
        return summary

    def _build_provenance(
        self,
        draft: dict,
        workspace: dict,
        *,
        product_type: str | None = None,
    ) -> dict:
        provenance = {
            "type": "build-world-stage",
            "draftId": draft["id"],
            "draftVersion": draft.get("version"),
            "title": draft.get("title"),
            "summaries": workspace.get("summaries") or [],
            "materialIndex": _compact_material_index(workspace.get("materialIndex")),
        }
        ledger = self._confirmation_ledger(workspace, product_type=product_type)
        if ledger is not None:
            provenance["confirmationLedger"] = compact_confirmation_ledger(ledger)
        if product_type in {None, "scenario"}:
            canon_report = self._canon_fidelity_report(draft, workspace)
            if canon_report is not None:
                provenance["canonFidelityReport"] = self._compact_canon_report(
                    canon_report
                )
        return provenance

    def _scenario_preseal_error(
        self,
        draft: dict,
        scenario: dict,
        workspace: dict,
    ) -> dict | None:
        draft_id = draft.get("id")
        ledger_error = self._confirmation_ledger_error(draft, workspace)
        if ledger_error is not None:
            return ledger_error
        canon_error = self._scenario_canon_fidelity_error(draft, workspace)
        if canon_error is not None:
            return canon_error
        workspace_index_error = self._workspace_index_clearance_error(
            draft_id,
            workspace,
        )
        if workspace_index_error is not None:
            return workspace_index_error
        pending_review_path = self._pending_review_path(scenario)
        if pending_review_path is not None:
            return {
                "ok": False,
                "reason": "pending_review_in_draft",
                "draftId": draft_id,
                "path": pending_review_path,
            }
        return None

    def _library_preseal_error(
        self,
        *,
        draft: dict,
        package: dict,
        workspace: dict,
        product_type: str,
        required_confirmations: tuple[str, ...],
    ) -> dict | None:
        draft_id = draft.get("id")
        ledger_error = self._library_confirmation_ledger_error(
            draft=draft,
            workspace=workspace,
            product_type=product_type,
            required_confirmations=required_confirmations,
        )
        if ledger_error is not None:
            return ledger_error
        workspace_index_error = self._workspace_index_clearance_error(
            draft_id,
            workspace,
        )
        if workspace_index_error is not None:
            return workspace_index_error
        pending_review_path = self._pending_review_path(package)
        if pending_review_path is not None:
            return {
                "ok": False,
                "reason": "pending_review_in_draft",
                "draftId": draft_id,
                "path": pending_review_path,
            }
        if self.validation_bridge is None:
            return {
                "ok": False,
                "reason": "missing_validation_bridge",
                "draftId": draft_id,
            }
        if self.bundle_bridge is None:
            return {
                "ok": False,
                "reason": "missing_bundle_bridge",
                "draftId": draft_id,
            }
        return None

    def _confirmation_ledger_error(
        self,
        draft: dict,
        workspace: dict,
    ) -> dict | None:
        draft_id = draft.get("id")
        draft_version = draft.get("version")
        ledger = self._confirmation_ledger(workspace, product_type="scenario")
        if ledger is None:
            return {
                "ok": False,
                "reason": "missing_build_confirmation_ledger",
                "draftId": draft_id,
            }
        if ledger.get("productType") not in {None, "scenario"}:
            return {
                "ok": False,
                "reason": "invalid_build_confirmation_ledger_product",
                "draftId": draft_id,
                "productType": ledger.get("productType"),
            }
        milestones = ledger.get("milestones")
        if not isinstance(milestones, dict):
            milestones = {}
        for milestone in REQUIRED_SCENARIO_BUILD_MILESTONES:
            confirmation = milestones.get(milestone)
            if not self._valid_build_confirmation(
                confirmation,
                draft_id=draft_id,
                draft_version=draft_version,
            ):
                stale = self._stale_confirmation_error(
                    confirmation,
                    draft_id=draft_id,
                    draft_version=draft_version,
                )
                if stale is not None:
                    return stale
                return {
                    "ok": False,
                    "reason": "missing_build_milestone_confirmation",
                    "draftId": draft_id,
                    "milestone": milestone,
                }
        required = ledger.get("requiredConfirmations")
        required_by_kind = {
            item.get("kind"): item
            for item in required or []
            if isinstance(item, dict) and isinstance(item.get("kind"), str)
        }
        for kind in REQUIRED_SCENARIO_CONFIRMATIONS:
            confirmation = required_by_kind.get(kind)
            if not self._valid_build_confirmation(
                confirmation,
                draft_id=draft_id,
                draft_version=draft_version,
            ):
                stale = self._stale_confirmation_error(
                    confirmation,
                    draft_id=draft_id,
                    draft_version=draft_version,
                )
                if stale is not None:
                    return stale
                return {
                    "ok": False,
                    "reason": "missing_build_required_confirmation",
                    "draftId": draft_id,
                    "confirmation": kind,
                }
        for item in ledger.get("clearanceItems") or []:
            if not isinstance(item, dict):
                continue
            if self._is_open_build_status(item.get("status")):
                return {
                    "ok": False,
                    "reason": "open_build_clearance_item",
                    "draftId": draft_id,
                    "itemId": item.get("id"),
                }
        return None

    def _scenario_canon_fidelity_error(
        self,
        draft: dict,
        workspace: dict,
    ) -> dict | None:
        draft_id = draft.get("id")
        report = self._canon_fidelity_report(draft, workspace)
        if report is None:
            return {
                "ok": False,
                "reason": "missing_canon_fidelity_report",
                "draftId": draft_id,
            }
        status = _normalized_status(report.get("status"))
        if status not in CANON_FIDELITY_PASSING_STATUSES:
            return {
                "ok": False,
                "reason": "canon_fidelity_report_not_passed",
                "draftId": draft_id,
                "status": report.get("status"),
            }
        open_issue = self._open_blocking_canon_issue(report.get("issues") or [])
        if open_issue is not None:
            return {
                "ok": False,
                "reason": "canon_fidelity_open_blocking_issue",
                "draftId": draft_id,
                "issueId": open_issue.get("id"),
            }
        return None

    def _library_confirmation_ledger_error(
        self,
        *,
        draft: dict,
        workspace: dict,
        product_type: str,
        required_confirmations: tuple[str, ...],
    ) -> dict | None:
        draft_id = draft.get("id")
        draft_version = draft.get("version")
        ledger = self._confirmation_ledger(workspace, product_type=product_type)
        if ledger is None:
            return {
                "ok": False,
                "reason": "missing_build_confirmation_ledger",
                "draftId": draft_id,
            }
        if ledger.get("productType") != product_type:
            return {
                "ok": False,
                "reason": "invalid_build_confirmation_ledger_product",
                "draftId": draft_id,
                "productType": ledger.get("productType"),
            }
        required = ledger.get("requiredConfirmations")
        required_by_kind = {
            item.get("kind"): item
            for item in required or []
            if isinstance(item, dict) and isinstance(item.get("kind"), str)
        }
        for kind in required_confirmations:
            confirmation = required_by_kind.get(kind)
            if not self._valid_build_confirmation(
                confirmation,
                draft_id=draft_id,
                draft_version=draft_version,
            ):
                stale = self._stale_confirmation_error(
                    confirmation,
                    draft_id=draft_id,
                    draft_version=draft_version,
                )
                if stale is not None:
                    return stale
                return {
                    "ok": False,
                    "reason": "missing_build_required_confirmation",
                    "draftId": draft_id,
                    "confirmation": kind,
                }
        for item in ledger.get("clearanceItems") or []:
            if not isinstance(item, dict):
                continue
            if self._is_open_build_status(item.get("status")):
                return {
                    "ok": False,
                    "reason": "open_build_clearance_item",
                    "draftId": draft_id,
                    "itemId": item.get("id"),
                }
        return None

    def _confirmation_ledger(
        self,
        workspace: dict,
        *,
        product_type: str | None = None,
    ) -> dict | None:
        build_workspace = workspace.get("buildWorkspace")
        if not isinstance(build_workspace, dict):
            return None
        if product_type is not None:
            ledgers = build_workspace.get("confirmationLedgers")
            if isinstance(ledgers, dict):
                ledger = ledgers.get(product_type)
                if isinstance(ledger, dict):
                    return ledger
        ledger = build_workspace.get("confirmationLedger")
        return ledger if isinstance(ledger, dict) else None

    def _canon_fidelity_report(
        self,
        draft: dict,
        workspace: dict,
        *,
        product_type: str = "scenario",
    ) -> dict | None:
        build_workspace = workspace.get("buildWorkspace")
        if not isinstance(build_workspace, dict):
            return None
        reports_by_product = build_workspace.get("canonFidelityReports")
        if not isinstance(reports_by_product, dict):
            return None
        reports = reports_by_product.get(product_type)
        if not isinstance(reports, list):
            return None
        draft_id = draft.get("id")
        draft_version = draft.get("version")
        versionless_match = None
        for report in reports:
            if not isinstance(report, dict):
                continue
            if report.get("draftId") != draft_id:
                continue
            report_version = report.get("draftVersion")
            if isinstance(report_version, int) and isinstance(draft_version, int):
                if report_version == draft_version:
                    return report
                continue
            if report_version is None:
                versionless_match = report
        return versionless_match

    def _compact_canon_report(self, report: dict) -> dict:
        allowed_keys = (
            "productType",
            "draftId",
            "draftVersion",
            "status",
            "summary",
            "sourceEventIds",
            "checks",
        )
        compact = {key: report[key] for key in allowed_keys if key in report}
        issues = []
        for item in report.get("issues") or []:
            if not isinstance(item, dict):
                continue
            issue = {
                key: item[key]
                for key in (
                    "id",
                    "kind",
                    "severity",
                    "status",
                    "summary",
                    "sourceEventIds",
                    "path",
                )
                if key in item
            }
            issues.append(issue)
        compact["issues"] = issues
        return compact

    def _open_blocking_canon_issue(self, issues: list) -> dict | None:
        for issue in issues:
            if not isinstance(issue, dict):
                continue
            severity = _normalized_status(issue.get("severity"))
            status = _normalized_status(issue.get("status"))
            if severity in CANON_FIDELITY_BLOCKING_SEVERITIES and (
                status is None or status in CANON_FIDELITY_OPEN_STATUSES
            ):
                return issue
        return None

    def _workspace_index_clearance_error(
        self,
        draft_id,
        workspace: dict,
    ) -> dict | None:
        workspace_index = workspace.get("workspaceIndex")
        if not isinstance(workspace_index, dict):
            return None
        checks = (
            ("pendingFacts", "open_workspace_index_pending_fact"),
            ("reviewItems", "open_workspace_index_review_item"),
        )
        for key, reason in checks:
            for item in workspace_index.get(key) or []:
                if not isinstance(item, dict):
                    continue
                stage = _request_string(item, "stage")
                if stage not in {None, "build", "build-world"}:
                    continue
                if self._is_open_build_status(item.get("status")):
                    return {
                        "ok": False,
                        "reason": reason,
                        "draftId": draft_id,
                        "itemId": item.get("id"),
                    }
        return None

    def _valid_build_confirmation(
        self,
        confirmation,
        *,
        draft_id,
        draft_version,
    ) -> bool:
        if not isinstance(confirmation, dict):
            return False
        if self._stale_confirmation_error(
            confirmation,
            draft_id=draft_id,
            draft_version=draft_version,
        ) is not None:
            return False
        status = _normalized_status(confirmation.get("status"))
        if status not in BUILD_CONFIRMATION_DONE_STATUSES:
            return False
        if _request_string(confirmation, "summary") is None:
            return False
        if not _string_list(confirmation.get("sourceEventIds")):
            return False
        return True

    def _stale_confirmation_error(
        self,
        confirmation,
        *,
        draft_id,
        draft_version,
    ) -> dict | None:
        if not isinstance(confirmation, dict):
            return None
        confirmation_draft_id = (
            _request_string(confirmation, "appliesToDraftId")
            or _request_string(confirmation, "draftId")
        )
        if confirmation_draft_id is not None and confirmation_draft_id != draft_id:
            return {
                "ok": False,
                "reason": "stale_build_confirmation",
                "draftId": draft_id,
                "confirmationDraftId": confirmation_draft_id,
            }
        confirmation_version = confirmation.get("appliesToDraftVersion")
        if confirmation_version is None:
            confirmation_version = confirmation.get("draftVersion")
        if (
            isinstance(confirmation_version, int)
            and isinstance(draft_version, int)
            and confirmation_version != draft_version
        ):
            return {
                "ok": False,
                "reason": "stale_build_confirmation",
                "draftId": draft_id,
                "confirmationDraftVersion": confirmation_version,
            }
        return None

    def _is_open_build_status(self, status) -> bool:
        normalized = _normalized_status(status)
        if normalized is None:
            return True
        return normalized in BUILD_OPEN_STATUSES or (
            normalized not in BUILD_CONFIRMATION_DONE_STATUSES
        )

    def _pending_review_path(self, value, path: str = "") -> str | None:
        if isinstance(value, dict):
            for key, item in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                if (
                    key == "status"
                    and isinstance(item, str)
                    and item.strip().casefold() == "pending-review"
                ):
                    return child_path
                nested = self._pending_review_path(item, child_path)
                if nested is not None:
                    return nested
        elif isinstance(value, list):
            for index, item in enumerate(value):
                child_path = f"{path}[{index}]" if path else f"[{index}]"
                nested = self._pending_review_path(item, child_path)
                if nested is not None:
                    return nested
        return None

    def _write_scenario_bundle(
        self,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        scenario_file: str,
        scenario: dict,
        build_provenance: dict,
        dependencies: list[dict],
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
            for dependency in dependencies:
                for member in dependency["members"]:
                    output.writestr(member["target"], member["content"])
            output.writestr("index.md", self._scenario_index_markdown(safe_id, scenario_file))
        return target

    def _write_background_package_bundle(
        self,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        package_file: str,
        package: dict,
        build_provenance: dict,
    ) -> Path:
        target_dir = self.artifact_root / "background-package" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.background-package-bundle.zip"
        with ZipFile(target, "w") as output:
            output.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                package_file,
                json.dumps(package, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                "build-provenance.json",
                json.dumps(build_provenance, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                "index.md",
                self._library_index_markdown(
                    safe_id,
                    "background-package",
                    package_file,
                ),
            )
        return target

    def _write_rule_package_bundle(
        self,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        package_file: str,
        package: dict,
        rules_text: str,
        engine_source: str,
        member_contents: dict[str, str],
        build_provenance: dict,
    ) -> Path:
        target_dir = self.artifact_root / "rule-package" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.rule-package-bundle.zip"
        with ZipFile(target, "w") as output:
            output.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                package_file,
                json.dumps(package, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                "build-provenance.json",
                json.dumps(build_provenance, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr("engine.py", engine_source)
            output.writestr("rules.md", rules_text)
            for member in self._rule_package_declared_members(package, package_file):
                output.writestr(member, member_contents[member])
            output.writestr(
                "index.md",
                self._library_index_markdown(safe_id, "rule-package", package_file),
            )
        return target

    def _library_index_markdown(
        self,
        safe_id: str,
        bundle_type: str,
        primary_file: str,
    ) -> str:
        return "\n".join(
            [
                f"# {safe_id} {bundle_type}",
                "",
                f"- Primary: `{primary_file}`",
                "- Handoff: standalone build-world library product",
            ]
        )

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

    def _verify_library_bundle(self, bundle_path: Path, check_name: str) -> dict:
        report: dict = {"status": "valid", "checks": []}
        if self.bundle_bridge is not None:
            result = self.bundle_bridge.verify(bundle_path)
            report["checks"].append(self._bridge_result_payload(check_name, result))
            if not result.ok:
                report["status"] = "invalid"
        return report

    def _extract_rule_package_verification_dir(
        self,
        bundle_path: Path,
        target_dir: Path,
    ) -> Path:
        target_dir.mkdir(parents=True, exist_ok=True)
        with ZipFile(bundle_path, "r") as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                member = self._safe_zip_member_path(info.filename)
                if member is None:
                    continue
                destination = target_dir.joinpath(*PurePosixPath(member).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(info))
        return target_dir

    def _write_rule_package_verification_provenance(
        self,
        bundle_path: Path,
        rule_package_verification: dict,
    ) -> None:
        with ZipFile(bundle_path, "r") as archive:
            provenance = json.loads(
                archive.read("build-provenance.json").decode("utf-8")
            )
            members = [
                (info, archive.read(info.filename))
                for info in archive.infolist()
                if info.filename != "build-provenance.json"
            ]
        provenance["rulePackageVerification"] = rule_package_verification
        replacement = json.dumps(
            provenance,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        with NamedTemporaryFile(
            "wb",
            delete=False,
            dir=bundle_path.parent,
            suffix=".zip",
        ) as temp_file:
            temp_path = Path(temp_file.name)
        try:
            with ZipFile(temp_path, "w", compression=ZIP_DEFLATED) as output:
                for info, content in members:
                    output.writestr(info, content)
                output.writestr("build-provenance.json", replacement)
            temp_path.replace(bundle_path)
        finally:
            if temp_path.exists():
                temp_path.unlink()

    def _normalize_rule_package_report(self, value) -> dict:
        if not isinstance(value, dict):
            return {
                "ok": False,
                "errors": ["source verifier returned a non-object report"],
                "examples": [],
                "contentExamples": [],
                "summary": "source verifier invalid report",
            }
        report = json.loads(json.dumps(value, ensure_ascii=False, default=str))
        validation_errors = []
        ok = report.get("ok")
        if not isinstance(ok, bool):
            validation_errors.append("invalid_rule_package_verification_report.ok")
            ok = False
        errors = report.get("errors")
        if not isinstance(errors, list):
            validation_errors.append("invalid_rule_package_verification_report.errors")
            errors = []
        else:
            errors = _compact_rule_package_report_errors(errors)
        examples = report.get("examples")
        if not isinstance(examples, list):
            validation_errors.append("invalid_rule_package_verification_report.examples")
            examples = []
        content_examples = report.get("contentExamples")
        if not isinstance(content_examples, list):
            validation_errors.append(
                "invalid_rule_package_verification_report.contentExamples"
            )
            content_examples = []
        summary = report.get("summary")
        if not isinstance(summary, str):
            validation_errors.append("invalid_rule_package_verification_report.summary")
            summary = ""
        else:
            summary = _truncate_text(
                summary,
                MAX_RULE_PACKAGE_REPORT_SUMMARY_LENGTH,
            )
        if validation_errors:
            ok = False
            errors = _compact_rule_package_report_errors([*validation_errors, *errors])
        normalized = {
            "ok": ok,
            "errors": errors,
            "examples": examples,
            "contentExamples": content_examples,
            "summary": summary,
        }
        if isinstance(report.get("returncode"), int):
            normalized["returncode"] = report["returncode"]
        return normalized

    def _compact_rule_package_verification(self, report: dict) -> dict:
        examples = (
            report.get("examples")
            if isinstance(report.get("examples"), list)
            else []
        )
        content_examples = (
            report.get("contentExamples")
            if isinstance(report.get("contentExamples"), list)
            else []
        )
        summary = (
            report.get("summary")
            if isinstance(report.get("summary"), str)
            else ""
        )
        return {
            "ok": True,
            "summary": _truncate_text(
                summary,
                MAX_RULE_PACKAGE_REPORT_SUMMARY_LENGTH,
            ),
            "exampleCount": len(examples),
            "contentExampleCount": len(content_examples),
        }

    def _compact_rule_package_failure_report(self, report: dict) -> dict:
        compact = self._compact_rule_package_verification(report)
        compact["ok"] = False
        compact["errors"] = _compact_rule_package_report_errors(
            report.get("errors") if isinstance(report.get("errors"), list) else []
        )
        if isinstance(report.get("returncode"), int):
            compact["returncode"] = report["returncode"]
        return compact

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
        workspace: dict,
    ) -> ArtifactRecord:
        source = {
            "type": "build-world-stage",
            "draftId": draft_id,
        }
        source.update(_runtime_source_context(workspace))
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
            source=source,
        )
        return add_artifact(session, artifact)

    def _register_library_bundle(
        self,
        session,
        path: Path,
        manifest: dict,
        draft_id: str,
        kind: str,
        verification_report: dict,
        workspace: dict,
        source_verification: dict | None = None,
    ) -> ArtifactRecord:
        source = {
            "type": "build-world-stage",
            "draftId": draft_id,
        }
        source.update(_runtime_source_context(workspace))
        if source_verification is not None:
            source["rulePackageVerification"] = source_verification
        artifact = ArtifactRecord(
            kind=kind,
            project_id=None,
            path=str(path),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            schema_name=None,
            validation_status=verification_report.get("status") or "skipped",
            validation_report=verification_report,
            bundle_status="valid",
            bundle_manifest=manifest,
            source=source,
        )
        return add_artifact(session, artifact)

    def _rule_package_completeness_error(
        self,
        draft: dict,
        package: dict,
        package_file: str,
    ) -> dict | None:
        draft_id = draft.get("id")
        engine_source = self._package_engine_source(package)
        if engine_source is None:
            return {
                "ok": False,
                "reason": "missing_rule_package_engine_source",
                "draftId": draft_id,
            }
        if not self._valid_rule_package_engine_source(engine_source):
            return {
                "ok": False,
                "reason": "invalid_rule_package_engine_source",
                "draftId": draft_id,
            }
        if self._package_rules_text(package) is None:
            return {
                "ok": False,
                "reason": "missing_rule_package_rules_text",
                "draftId": draft_id,
            }
        member_contents = self._member_contents(package)
        for member in self._rule_package_declared_members(package, package_file):
            if member not in member_contents:
                return {
                    "ok": False,
                    "reason": "missing_rule_package_member_body",
                    "draftId": draft_id,
                    "member": member,
                }
        return None

    def _rules_text(self, package: dict, package_id: str) -> str:
        text = self._package_rules_text(package)
        if text is not None:
            return text
        raise ValueError(f"rule package {package_id} is missing rules text")

    def _engine_source(self, package: dict) -> str:
        source = self._package_engine_source(package)
        if source is not None and self._valid_rule_package_engine_source(source):
            return source if source.endswith("\n") else f"{source}\n"
        raise ValueError("rule package is missing a valid engine source")

    def _package_engine_source(self, package: dict) -> str | None:
        entry = _request_string(package, "entry") or "engine.py"
        return _request_string(package, "engineSource") or self._package_file_text(
            package,
            entry,
        )

    def _valid_rule_package_engine_source(self, source: str) -> bool:
        return "def resolve(" in source and "def run_examples(" in source

    def _package_rules_text(self, package: dict) -> str | None:
        text = _request_string(package, "rulesText") or _request_string(
            package,
            "rulesDocText",
        )
        if text is not None:
            return text
        rules_doc = _request_string(package, "rulesDoc") or "rules.md"
        return self._package_file_text(package, rules_doc)

    def _member_contents(self, package: dict) -> dict[str, str]:
        raw = self._package_file_contents(package)
        contents: dict[str, str] = {}
        for raw_member, content in raw.items():
            member = self._safe_zip_member_path(raw_member)
            if member is not None:
                contents[member] = self._member_text(content)
        return contents

    def _package_file_text(self, package: dict, member: str) -> str | None:
        safe_member = self._safe_zip_member_path(member)
        if safe_member is None:
            return None
        raw = self._package_file_contents(package)
        if safe_member not in raw:
            return None
        return self._member_text(raw[safe_member])

    def _package_file_contents(self, package: dict) -> dict:
        contents = {}
        for key in ("files", "fileContents"):
            raw = package.get(key)
            if isinstance(raw, dict):
                contents.update(raw)
        return contents

    def _member_text(self, content) -> str:
        if isinstance(content, str):
            return content if content.endswith("\n") else f"{content}\n"
        return json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    def _rule_package_declared_members(self, package: dict, package_file: str) -> list[str]:
        reserved = {"manifest.json", package_file, "engine.py", "rules.md", "index.md"}
        members = []
        for key in ("modules", "data", "content"):
            value = package.get(key)
            if isinstance(value, list):
                members.extend(value)
        for key in ("vocab", "contentSchema"):
            value = package.get(key)
            if isinstance(value, str):
                members.append(value)
        safe_members = []
        for member in members:
            safe_member = self._safe_zip_member_path(member)
            if safe_member and safe_member not in reserved and safe_member not in safe_members:
                safe_members.append(safe_member)
        return safe_members

    def _safe_zip_member_path(self, value) -> str | None:
        if not isinstance(value, str) or not value.strip():
            return None
        normalized = value.strip().replace("\\", "/")
        raw_parts = normalized.split("/")
        if any(":" in part for part in raw_parts):
            return None
        if any(part in {"", ".", ".."} for part in raw_parts):
            return None
        path = PurePosixPath(normalized)
        if path.is_absolute():
            return None
        return path.as_posix()


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _compact_rule_package_report_errors(errors: list) -> list[str]:
    return [
        _truncate_text(
            _rule_package_report_error_text(error),
            MAX_RULE_PACKAGE_REPORT_ERROR_LENGTH,
        )
        for error in errors[:MAX_RULE_PACKAGE_REPORT_ERRORS]
    ]


def _rule_package_report_error_text(error) -> str:
    if isinstance(error, str):
        return error
    return json.dumps(error, ensure_ascii=False, default=str, sort_keys=True)


def _truncate_text(value: str, max_length: int) -> str:
    if len(value) <= max_length:
        return value
    return f"{value[: max_length - 3]}..."


def _normalized_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().casefold()
    return value or None


def _compact_material_index(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [
        _compact_material_entry(item)
        for item in value
        if isinstance(item, dict)
    ]


def _compact_material_entry(item: dict) -> dict:
    allowed_keys = (
        "id",
        "kind",
        "title",
        "summary",
        "artifactId",
        "url",
        "sourceEventIds",
    )
    return {key: item[key] for key in allowed_keys if key in item}


def _runtime_source_context(workspace: dict) -> dict:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        return {}
    source = {}
    for source_key, runtime_key in (("groupId", "groupId"), ("userId", "userId")):
        value = runtime_context.get(runtime_key)
        if isinstance(value, str) and value.strip():
            source[source_key] = value.strip()
    return source


def _resolve_sibling_member(base_member: str, sibling_member) -> str | None:
    safe_sibling = _safe_zip_member_path(sibling_member)
    if safe_sibling is None:
        return None
    base_parent = PurePosixPath(base_member).parent
    if str(base_parent) == ".":
        return safe_sibling
    return _safe_zip_member_path((base_parent / safe_sibling).as_posix())


def _relative_member(source_member: str, primary_file: str) -> str:
    primary_parent = PurePosixPath(primary_file).parent
    source_path = PurePosixPath(source_member)
    if str(primary_parent) == ".":
        return source_path.as_posix()
    try:
        return source_path.relative_to(primary_parent).as_posix()
    except ValueError:
        return source_path.name


def _safe_zip_member_path(value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().replace("\\", "/")
    raw_parts = normalized.split("/")
    if any(":" in part for part in raw_parts):
        return None
    if any(part in {"", ".", ".."} for part in raw_parts):
        return None
    path = PurePosixPath(normalized)
    if path.is_absolute():
        return None
    return path.as_posix()
