from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from zipfile import ZipFile


@dataclass(frozen=True)
class BundleWriter:
    artifact_root: Path

    def scenario_manifest(
        self,
        *,
        scenario_id: str,
        scenario_file: str,
        dependencies: list[dict],
    ) -> dict:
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
        return manifest

    def library_manifest(
        self,
        *,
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

    def write_scenario_bundle(
        self,
        *,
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
            output.writestr("manifest.json", _json_bytes(manifest))
            output.writestr(scenario_file, _json_bytes(scenario))
            output.writestr("build-provenance.json", _json_bytes(build_provenance))
            for dependency in dependencies:
                for member in dependency["members"]:
                    output.writestr(member["target"], member["content"])
            output.writestr("index.md", self.scenario_index_markdown(safe_id, scenario_file))
        return target

    def write_background_package_bundle(
        self,
        *,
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
            output.writestr("manifest.json", _json_bytes(manifest))
            output.writestr(package_file, _json_bytes(package))
            output.writestr("build-provenance.json", _json_bytes(build_provenance))
            output.writestr(
                "index.md",
                self.library_index_markdown(
                    safe_id,
                    "background-package",
                    package_file,
                ),
            )
        return target

    def write_rule_package_bundle(
        self,
        *,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        package_file: str,
        package: dict,
        rules_text: str,
        engine_source: str,
        member_contents: dict[str, str],
        declared_members: list[str],
        build_provenance: dict,
    ) -> Path:
        target_dir = self.artifact_root / "rule-package" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.rule-package-bundle.zip"
        with ZipFile(target, "w") as output:
            output.writestr("manifest.json", _json_bytes(manifest))
            output.writestr(package_file, _json_bytes(package))
            output.writestr("build-provenance.json", _json_bytes(build_provenance))
            output.writestr("engine.py", engine_source)
            output.writestr("rules.md", rules_text)
            for member in declared_members:
                output.writestr(member, member_contents[member])
            output.writestr(
                "index.md",
                self.library_index_markdown(safe_id, "rule-package", package_file),
            )
        return target

    def library_index_markdown(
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

    def scenario_index_markdown(self, safe_id: str, scenario_file: str) -> str:
        return "\n".join(
            [
                f"# {safe_id} scenario bundle",
                "",
                f"- Scenario: `{scenario_file}`",
                "- Handoff: build-world -> prepare-world",
            ]
        )


def _json_bytes(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
