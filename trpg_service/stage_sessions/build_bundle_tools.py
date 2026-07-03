from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifact_packages import ArtifactPackageReader
from trpg_service.artifact_packages import ArtifactPackageError
from trpg_service.artifact_packages import AudienceContext
from trpg_service.artifact_packages.contracts import SCENARIO_TO_PREPARE_V2
from trpg_service.artifact_packages.contracts import evaluate_contract
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.build_workbench.readiness import build_workbench_readiness
from trpg_service.build_workbench.playability import current_playability_snapshot
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.stage_sessions.build_bundle_preseal import BuildPresealPolicy
from trpg_service.stage_sessions.build_bundle_registration import BuildArtifactRegistrar
from trpg_service.stage_sessions.build_bundle_registration import stage_artifact_payload
from trpg_service.stage_sessions.build_bundle_rule_package import RulePackageSourcePolicy
from trpg_service.stage_sessions.build_bundle_rule_package import (
    relative_member as bundle_relative_member,
)
from trpg_service.stage_sessions.build_bundle_rule_package import safe_zip_member_path
from trpg_service.stage_sessions.build_bundle_writer import BundleWriter
from trpg_service.stage_sessions.ledger_prompt import compact_confirmation_ledger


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
        readiness_error = self._workbench_readiness_error(workspace, "scenario")
        if readiness_error is not None:
            return readiness_error
        if not isinstance(workspace.get("buildWorkbench"), dict):
            preseal_error = BuildPresealPolicy().scenario_error(request, workspace, draft)
            if preseal_error is not None:
                return preseal_error
        if self.validation_bridge is None:
            return {
                "ok": False,
                "reason": "missing_validation_bridge",
                "draftId": draft.get("id"),
            }
        scenario_id = self._scenario_id(request, scenario)
        safe_id = self._safe_bundle_id(scenario_id)
        scenario_file = f"{safe_id}.scn.json"
        dependencies_or_error = self._scenario_dependencies(request)
        if isinstance(dependencies_or_error, dict):
            return dependencies_or_error
        dependencies = dependencies_or_error
        writer = BundleWriter(self.artifact_root)
        manifest = writer.scenario_manifest(
            scenario_id=scenario_id,
            scenario_file=scenario_file,
            dependencies=dependencies,
        )
        seal_id = _request_string(request, "sealId") or f"stage-{uuid4().hex}"
        provenance = self._build_provenance(draft, workspace)
        playability_snapshot = current_playability_snapshot(workspace, "scenario")
        bundle_path = writer.write_scenario_bundle(
            seal_id=seal_id,
            safe_id=safe_id,
            manifest=manifest,
            scenario_file=scenario_file,
            scenario=scenario,
            build_provenance=provenance,
            dependencies=dependencies,
            playability_snapshot=playability_snapshot,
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
        bundle_path = writer.write_scenario_bundle(
            seal_id=seal_id,
            safe_id=safe_id,
            manifest=manifest,
            scenario_file=scenario_file,
            scenario=scenario,
            build_provenance=provenance,
            dependencies=dependencies,
            playability_snapshot=playability_snapshot,
            validation_report=validation_report,
        )
        contract_check = self._validate_scenario_package_contract(bundle_path)
        validation_report["checks"].append(contract_check)
        if not contract_check["ok"]:
            validation_report["status"] = "invalid"
            return {
                "ok": False,
                "reason": self._validation_failure_reason(validation_report),
                "validationReport": validation_report,
            }
        bundle_path = writer.write_scenario_bundle(
            seal_id=seal_id,
            safe_id=safe_id,
            manifest=manifest,
            scenario_file=scenario_file,
            scenario=scenario,
            build_provenance=provenance,
            dependencies=dependencies,
            playability_snapshot=playability_snapshot,
            validation_report=validation_report,
        )
        manifest = _artifact_manifest_from_path(bundle_path)
        with session_scope(self.engine) as session:
            registrar = BuildArtifactRegistrar()
            artifact = registrar.register_scenario_bundle(
                session=session,
                bundle_path=bundle_path,
                manifest=manifest,
                draft_id=draft["id"],
                validation_report=validation_report,
                workspace=workspace,
                artifact_root=self.artifact_root,
            )
            scenario_bundle = {
                **stage_artifact_payload(artifact),
                "draftId": draft["id"],
            }
            scenario_bundle_workspace = {**scenario_bundle, "path": str(bundle_path)}
            registrar.record_sealed_workbench_artifact(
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
        preseal_error = BuildPresealPolicy().library_error(
            "background-package",
            request,
            workspace,
            draft,
        )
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
        readiness_error = self._workbench_readiness_error(
            workspace,
            "background-package",
        )
        if readiness_error is not None:
            return readiness_error
        package_id = self._package_id(request, package, "background-package")
        package_file = f"{package_id}.bgpkg.json"
        writer = BundleWriter(self.artifact_root)
        manifest = writer.library_manifest(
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
        bundle_path = writer.write_background_package_bundle(
            seal_id=seal_id,
            safe_id=package_id,
            manifest=manifest,
            package_file=package_file,
            package=package,
            build_provenance=provenance,
        )
        manifest = _artifact_manifest_from_path(bundle_path)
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
            registrar = BuildArtifactRegistrar()
            artifact = registrar.register_library_bundle(
                session=session,
                bundle_path=bundle_path,
                manifest=manifest,
                draft_id=draft["id"],
                kind="background-package",
                verification_report=verification_report,
                workspace=workspace,
                artifact_root=self.artifact_root,
            )
            background_package = {
                **stage_artifact_payload(artifact),
                "draftId": draft["id"],
            }
            background_package_workspace = {
                **background_package,
                "path": str(bundle_path),
            }
            registrar.record_sealed_workbench_artifact(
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
        preseal_error = BuildPresealPolicy().library_error(
            "rule-package",
            request,
            workspace,
            draft,
        )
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
        package_id = self._package_id(request, package, "rule-package")
        package_file = f"{package_id}.ruleengine.json"
        rule_package_policy = RulePackageSourcePolicy()
        completeness_error = rule_package_policy.completeness_error(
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
        writer = BundleWriter(self.artifact_root)
        manifest = writer.library_manifest(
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
        member_contents = rule_package_policy.member_contents(package)
        bundle_path = writer.write_rule_package_bundle(
            seal_id=seal_id,
            safe_id=package_id,
            manifest=manifest,
            package_file=package_file,
            package=package,
            rules_text=rule_package_policy.rules_text(package, package_id),
            engine_source=rule_package_policy.engine_source(package),
            member_contents=member_contents,
            declared_members=rule_package_policy.declared_members(package, package_file),
            build_provenance=provenance,
        )
        manifest = _artifact_manifest_from_path(bundle_path)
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
            rule_package_policy.extract_verification_dir(
                bundle_path,
                rule_engine_dir,
            )
            raw_rule_report = self.rule_package_verification_bridge.verify(
                rule_engine_dir
            )
            rule_report = rule_package_policy.normalize_report(raw_rule_report)
        if rule_report.get("ok") is not True:
            return {
                "ok": False,
                "reason": "rule_package_source_verification_failed",
                "draftId": draft["id"],
                "report": rule_package_policy.compact_failure_report(rule_report),
            }
        rule_package_verification = rule_package_policy.compact_verification(rule_report)
        rule_package_policy.write_verification_provenance(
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
            registrar = BuildArtifactRegistrar()
            artifact = registrar.register_library_bundle(
                session=session,
                bundle_path=bundle_path,
                manifest=manifest,
                draft_id=draft["id"],
                kind="rule-package",
                verification_report=verification_report,
                workspace=workspace,
                source_verification=rule_package_verification,
                artifact_root=self.artifact_root,
            )
            rule_package = {
                **stage_artifact_payload(artifact),
                "draftId": draft["id"],
            }
            rule_package_workspace = {
                **rule_package,
                "path": str(bundle_path),
                "rulePackageVerification": rule_package_verification,
            }
            registrar.record_sealed_workbench_artifact(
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
        seen_targets: set[str] = set()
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
                for target in _dependency_member_targets(dependency):
                    if target in seen_targets:
                        return {
                            "ok": False,
                            "reason": "dependency_member_target_collision",
                            "target": target,
                            "artifactId": artifact_id,
                        }
                    seen_targets.add(target)
                dependencies.append(dependency)
        return dependencies

    def _scenario_dependency_from_artifact(self, artifact: ArtifactRecord) -> dict:
        dependency_type = self._dependency_artifact_type(artifact)
        if dependency_type is None:
            return {
                "ok": False,
                "reason": "unsupported_dependency_artifact_kind",
                "kind": artifact.kind,
                "domainType": artifact.domain_type,
            }
        if artifact.bundle_status != "valid":
            return {"ok": False, "reason": "dependency_bundle_not_valid"}
        path = artifact_abs_path(artifact, self.artifact_root)
        if not path.is_file():
            return {"ok": False, "reason": "dependency_artifact_path_not_found"}
        if artifact.kind == "artifact-package":
            if artifact.sha256 != sha256_file(path):
                return {"ok": False, "reason": "dependency_artifact_hash_mismatch"}
            dependency = self._v1_dependency_from_artifact(path, dependency_type)
            return _with_dependency_hash(dependency, artifact.sha256)
        try:
            with ZipFile(path, "r") as archive:
                source_manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                primary = source_manifest.get("primary")
                if not isinstance(primary, dict):
                    return {"ok": False, "reason": "dependency_primary_missing"}
                if dependency_type == "background-package":
                    dependency = self._background_dependency(archive, primary)
                else:
                    dependency = self._rule_dependency(archive, primary)
                return _with_dependency_hash(dependency, artifact.sha256)
        except (OSError, KeyError, json.JSONDecodeError):
            return {"ok": False, "reason": "dependency_bundle_unreadable"}

    def _dependency_artifact_type(self, artifact: ArtifactRecord) -> str | None:
        if artifact.kind in {"background-package", "rule-package"}:
            return artifact.kind
        if (
            artifact.kind == "artifact-package"
            and artifact.domain_type in {"background-package", "rule-package"}
        ):
            return artifact.domain_type
        return None

    def _v1_dependency_from_artifact(
        self,
        path: Path,
        dependency_type: str,
    ) -> dict:
        try:
            reader = ArtifactPackageReader(path)
            reader.validate_metadata()
            members_by_id = {
                member.id: member
                for member in reader.all_members()
            }
            with ZipFile(path, "r") as archive:
                if dependency_type == "background-package":
                    return self._v1_background_dependency(archive, members_by_id)
                return self._v1_rule_dependency(archive, members_by_id)
        except (
            ArtifactPackageError,
            OSError,
            KeyError,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ):
            return {"ok": False, "reason": "dependency_bundle_unreadable"}

    def _v1_background_dependency(
        self,
        archive: ZipFile,
        members_by_id: dict,
    ) -> dict:
        package_bytes = _verified_v1_member_payload(
            archive,
            members_by_id,
            "background.main",
        )
        if package_bytes is None:
            return {"ok": False, "reason": "dependency_primary_missing"}
        if isinstance(package_bytes, dict):
            return package_bytes
        package = json.loads(package_bytes.decode("utf-8"))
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
            "members": [{"target": target, "content": package_bytes}],
        }

    def _v1_rule_dependency(
        self,
        archive: ZipFile,
        members_by_id: dict,
    ) -> dict:
        package_bytes = _verified_v1_member_payload(
            archive,
            members_by_id,
            "rule.manifest",
        )
        if package_bytes is None:
            return {"ok": False, "reason": "dependency_primary_missing"}
        if isinstance(package_bytes, dict):
            return package_bytes
        package = json.loads(package_bytes.decode("utf-8"))
        meta = package.get("meta") if isinstance(package.get("meta"), dict) else {}
        package_id = self._safe_bundle_id(_request_string(meta, "id") or "rule-package")
        version = _request_string(meta, "version") or "0.0.0"
        base_dir = f"deps/{package_id}@{self._safe_bundle_id(version)}.ruleengine"
        primary_target = f"{base_dir}/{package_id}.ruleengine.json"
        copied_members = [{"target": primary_target, "content": package_bytes}]
        target_paths = {primary_target}
        manifest_members: list[str] = []
        for member_id, relative_member in self._v1_rule_dependency_members(members_by_id):
            target_member = f"{base_dir}/{relative_member}"
            if target_member in target_paths:
                return {
                    "ok": False,
                    "reason": "dependency_member_target_collision",
                    "target": target_member,
                }
            target_paths.add(target_member)
            member_bytes = _verified_v1_member_payload(
                archive,
                members_by_id,
                member_id,
            )
            if isinstance(member_bytes, dict):
                return member_bytes
            if member_bytes is None:
                return {"ok": False, "reason": "dependency_member_missing"}
            copied_members.append({"target": target_member, "content": member_bytes})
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

    def _v1_rule_dependency_members(
        self,
        members_by_id: dict,
    ) -> list[tuple[str, str]]:
        members: list[tuple[str, str]] = []
        for member_id, relative_member in (
            ("rule.entry", "engine.py"),
            ("rule.resolve-request-schema", "resolve-request.schema.json"),
            ("rule.resolve-result-schema", "resolve-result.schema.json"),
            ("rule.doc", "rules.md"),
        ):
            if member_id in members_by_id:
                members.append((member_id, relative_member))
        for member_id, member in sorted(members_by_id.items()):
            if not member_id.startswith("rule.content."):
                continue
            relative_member = safe_zip_member_path(member.path)
            if relative_member is not None:
                members.append((member_id, relative_member))
        return members

    def _background_dependency(self, archive: ZipFile, primary: dict) -> dict:
        primary_file = safe_zip_member_path(primary.get("file"))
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
        primary_file = safe_zip_member_path(primary.get("file"))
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
        for source_member in RulePackageSourcePolicy().source_members(
            package,
            primary_file,
        ):
            try:
                content = archive.read(source_member)
            except KeyError:
                return {
                    "ok": False,
                    "reason": "dependency_member_missing",
                    "member": source_member,
                }
            relative_member = bundle_relative_member(source_member, primary_file)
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

    def _workbench_readiness_error(
        self,
        workspace: dict,
        product_type: str,
    ) -> dict | None:
        if product_type != "scenario" or not isinstance(workspace.get("buildWorkbench"), dict):
            return None
        readiness = build_workbench_readiness(workspace, product_type)
        if readiness.get("ready") is True:
            return None
        return {
            "ok": False,
            "reason": "workbench_not_ready",
            "readiness": readiness,
        }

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
        preseal_policy = BuildPresealPolicy()
        ledger = preseal_policy.confirmation_ledger(
            workspace,
            product_type=product_type,
        )
        if ledger is not None:
            provenance["confirmationLedger"] = compact_confirmation_ledger(ledger)
        if product_type in {None, "scenario"}:
            canon_report = preseal_policy.canon_fidelity_report(workspace, draft)
            if canon_report is not None:
                provenance["canonFidelityReport"] = preseal_policy.compact_canon_report(
                    canon_report
                )
        return provenance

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
        return report

    def _validate_scenario_package_contract(self, scenario_bundle_path: Path) -> dict:
        try:
            reader = ArtifactPackageReader(scenario_bundle_path)
            reader.validate_metadata()
            contract_result = evaluate_contract(
                reader,
                SCENARIO_TO_PREPARE_V2,
                _scenario_contract_audience(),
            )
            return {
                "check": "scenario-to-prepare-contract",
                "ok": contract_result.ok,
                "reason": contract_result.reason,
            }
        except ArtifactPackageError as error:
            return {
                "check": "scenario-to-prepare-contract",
                "ok": False,
                "reason": f"{error.reason}: {error.detail}",
            }

    def _verify_library_bundle(self, bundle_path: Path, check_name: str) -> dict:
        report: dict = {"status": "valid", "checks": []}
        if self.bundle_bridge is not None:
            result = self.bundle_bridge.verify(bundle_path)
            report["checks"].append(self._bridge_result_payload(check_name, result))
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

def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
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


def _with_dependency_hash(dependency: dict, sha256: str | None) -> dict:
    if not isinstance(dependency, dict) or "reason" in dependency:
        return dependency
    manifest_entry = dependency.get("manifestEntry")
    if isinstance(manifest_entry, dict) and isinstance(sha256, str) and sha256:
        manifest_entry = dict(manifest_entry)
        manifest_entry["sha256"] = sha256
        dependency = {**dependency, "manifestEntry": manifest_entry}
    return dependency


def _scenario_contract_audience() -> AudienceContext:
    return AudienceContext(group_id="build-validation", roles=frozenset({"group"}))


def _artifact_manifest_from_path(path: Path) -> dict:
    try:
        manifest = ArtifactPackageReader(path).validate_metadata().to_json_dict()
    except ArtifactPackageError as exc:
        raise ValueError(f"artifact package manifest is invalid: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("artifact package manifest must be an object")
    return manifest


def _verified_v1_member_payload(
    archive: ZipFile,
    members_by_id: dict,
    member_id: str,
) -> bytes | dict | None:
    member = members_by_id.get(member_id)
    if member is None:
        return None
    try:
        payload = archive.read(member.path)
    except KeyError:
        return {
            "ok": False,
            "reason": "dependency_member_integrity_failed",
            "member": member_id,
        }
    if len(payload) != member.size_bytes:
        return {
            "ok": False,
            "reason": "dependency_member_integrity_failed",
            "member": member_id,
        }
    if member.sha256 and hashlib.sha256(payload).hexdigest() != member.sha256:
        return {
            "ok": False,
            "reason": "dependency_member_integrity_failed",
            "member": member_id,
        }
    return payload


def _dependency_member_targets(dependency: dict) -> list[str]:
    targets: list[str] = []
    for member in dependency.get("members") or []:
        if not isinstance(member, dict):
            continue
        target = member.get("target")
        if isinstance(target, str):
            targets.append(target)
    return targets
