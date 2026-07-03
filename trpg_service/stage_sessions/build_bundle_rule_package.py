from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from pathlib import PurePosixPath
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED
from zipfile import ZipFile


MAX_RULE_PACKAGE_REPORT_ERRORS = 10
MAX_RULE_PACKAGE_REPORT_ERROR_LENGTH = 300
MAX_RULE_PACKAGE_REPORT_SUMMARY_LENGTH = 500


@dataclass(frozen=True)
class RulePackageSourcePolicy:
    def completeness_error(
        self,
        draft: dict,
        package: dict,
        package_file: str,
    ) -> dict | None:
        draft_id = draft.get("id")
        engine_source = self.package_engine_source(package)
        if engine_source is None:
            return {
                "ok": False,
                "reason": "missing_rule_package_engine_source",
                "draftId": draft_id,
            }
        if not self.valid_rule_package_engine_source(engine_source):
            return {
                "ok": False,
                "reason": "invalid_rule_package_engine_source",
                "draftId": draft_id,
            }
        if self.package_rules_text(package) is None:
            return {
                "ok": False,
                "reason": "missing_rule_package_rules_text",
                "draftId": draft_id,
            }
        member_contents = self.member_contents(package)
        for member in self.declared_members(package, package_file):
            if member not in member_contents:
                return {
                    "ok": False,
                    "reason": "missing_rule_package_member_body",
                    "draftId": draft_id,
                    "member": member,
                }
        return None

    def rules_text(self, package: dict, package_id: str) -> str:
        text = self.package_rules_text(package)
        if text is not None:
            return text
        raise ValueError(f"rule package {package_id} is missing rules text")

    def engine_source(self, package: dict) -> str:
        source = self.package_engine_source(package)
        if source is not None and self.valid_rule_package_engine_source(source):
            return source if source.endswith("\n") else f"{source}\n"
        raise ValueError("rule package is missing a valid engine source")

    def package_engine_source(self, package: dict) -> str | None:
        entry = _text(package.get("entry")) or "engine.py"
        return _text(package.get("engineSource")) or self.package_file_text(
            package,
            entry,
        )

    def valid_rule_package_engine_source(self, source: str) -> bool:
        return "def resolve(" in source and "def run_examples(" in source

    def package_rules_text(self, package: dict) -> str | None:
        text = _text(package.get("rulesText")) or _text(package.get("rulesDocText"))
        if text is not None:
            return text
        rules_doc = _text(package.get("rulesDoc")) or "rules.md"
        return self.package_file_text(package, rules_doc)

    def member_contents(self, package: dict) -> dict[str, str]:
        raw = self.package_file_contents(package)
        contents: dict[str, str] = {}
        for raw_member, content in raw.items():
            member = safe_zip_member_path(raw_member)
            if member is not None:
                contents[member] = member_text(content)
        return contents

    def package_file_text(self, package: dict, member: str) -> str | None:
        safe_member = safe_zip_member_path(member)
        if safe_member is None:
            return None
        raw = self.package_file_contents(package)
        if safe_member not in raw:
            return None
        return member_text(raw[safe_member])

    def package_file_contents(self, package: dict) -> dict:
        contents = {}
        for key in ("files", "fileContents"):
            raw = package.get(key)
            if isinstance(raw, dict):
                contents.update(raw)
        return contents

    def declared_members(self, package: dict, package_file: str) -> list[str]:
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
            safe_member = safe_zip_member_path(member)
            if (
                safe_member
                and safe_member not in reserved
                and safe_member not in safe_members
            ):
                safe_members.append(safe_member)
        return safe_members

    def source_members(self, package: dict, primary_file: str) -> list[str]:
        members: list[str] = []
        for key in ("entry", "rulesDoc", "vocab", "contentSchema"):
            member = resolve_sibling_member(primary_file, package.get(key))
            if member is not None:
                members.append(member)
        for key in ("modules", "data", "content"):
            values = package.get(key)
            if not isinstance(values, list):
                continue
            for value in values:
                member = resolve_sibling_member(primary_file, value)
                if member is not None:
                    members.append(member)
        return list(dict.fromkeys(members))

    def extract_verification_dir(
        self,
        bundle_path: Path,
        target_dir: Path,
    ) -> Path:
        target_dir.mkdir(parents=True, exist_ok=True)
        with ZipFile(bundle_path, "r") as archive:
            if "members.json" in archive.namelist():
                return self._extract_v1_verification_dir(archive, target_dir)
            for info in archive.infolist():
                if info.is_dir():
                    continue
                member = safe_zip_member_path(info.filename)
                if member is None:
                    continue
                destination = target_dir.joinpath(*PurePosixPath(member).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(info))
        return target_dir

    def write_verification_provenance(
        self,
        bundle_path: Path,
        rule_package_verification: dict,
    ) -> None:
        with ZipFile(bundle_path, "r") as archive:
            names = set(archive.namelist())
        if "package.json" in names:
            self._write_v2_verification_provenance(
                bundle_path,
                rule_package_verification,
            )
            return
        with ZipFile(bundle_path, "r") as archive:
            if "provenance.json" in archive.namelist():
                self._write_v1_verification_provenance(
                    bundle_path,
                    archive,
                    rule_package_verification,
                )
                return
            provenance = json.loads(archive.read("build-provenance.json").decode("utf-8"))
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

    def _write_v2_verification_provenance(
        self,
        bundle_path: Path,
        rule_package_verification: dict,
    ) -> None:
        with ZipFile(bundle_path, "r") as archive:
            package_document = json.loads(archive.read("package.json").decode("utf-8"))
            if not isinstance(package_document, dict):
                raise ValueError("package.json must be an object")
            members = package_document.get("members")
            if not isinstance(members, list):
                raise ValueError("package.json members must be a list")
            provenance_member = next(
                (
                    member
                    for member in members
                    if isinstance(member, dict) and member.get("id") == "provenance.build"
                ),
                None,
            )
            if not isinstance(provenance_member, dict):
                raise ValueError("rule package is missing provenance.build member")
            provenance_path = safe_zip_member_path(provenance_member.get("path"))
            if provenance_path is None:
                raise ValueError("provenance.build member path is unsafe")
            provenance = json.loads(archive.read(provenance_path).decode("utf-8"))
            if not isinstance(provenance, dict):
                raise ValueError("provenance.build payload must be an object")
            provenance["rulePackageVerification"] = rule_package_verification
            provenance_payload = _json_bytes(provenance)
            verification_payload = _json_bytes(rule_package_verification)
            _apply_payload_digest(provenance_member, provenance_payload)
            verification_member = next(
                (
                    member
                    for member in members
                    if isinstance(member, dict)
                    and member.get("id") == "audit.rule-package-verification"
                ),
                None,
            )
            verification_path = None
            if isinstance(verification_member, dict):
                verification_path = safe_zip_member_path(verification_member.get("path"))
                if verification_path is None:
                    raise ValueError("audit.rule-package-verification member path is unsafe")
                _apply_payload_digest(verification_member, verification_payload)
            package_document["provenance"] = provenance
            package_payload = _json_bytes(package_document)
            replacements = {
                "package.json": package_payload,
                provenance_path: provenance_payload,
            }
            if verification_path is not None:
                replacements[verification_path] = verification_payload
            original_members = [
                (info, archive.read(info.filename))
                for info in archive.infolist()
                if info.filename not in replacements
            ]
        with NamedTemporaryFile(
            "wb",
            delete=False,
            dir=bundle_path.parent,
            suffix=".zip",
        ) as temp_file:
            temp_path = Path(temp_file.name)
        try:
            with ZipFile(temp_path, "w", compression=ZIP_DEFLATED) as output:
                for info, content in original_members:
                    output.writestr(info, content)
                for name, payload in replacements.items():
                    output.writestr(name, payload)
            temp_path.replace(bundle_path)
        finally:
            if temp_path.exists():
                temp_path.unlink()

    def _extract_v1_verification_dir(
        self,
        archive: ZipFile,
        target_dir: Path,
    ) -> Path:
        members = json.loads(archive.read("members.json").decode("utf-8"))["members"]
        member_paths = {
            member.get("id"): member.get("path")
            for member in members
            if isinstance(member, dict)
            and isinstance(member.get("id"), str)
            and isinstance(member.get("path"), str)
        }
        manifest_path = member_paths.get("rule.manifest")
        if manifest_path is not None:
            manifest_payload = archive.read(manifest_path)
            (target_dir / "rule-package.json").write_bytes(manifest_payload)
            package_file = f"{target_dir.name}.json"
            (target_dir / package_file).write_bytes(manifest_payload)
        for member_id, destination in (
            ("rule.entry", "engine.py"),
            ("rule.doc", "rules.md"),
        ):
            source = member_paths.get(member_id)
            if source is not None:
                (target_dir / destination).write_bytes(archive.read(source))
        for member in members:
            if not isinstance(member, dict):
                continue
            member_id = member.get("id")
            member_path = member.get("path")
            if (
                not isinstance(member_id, str)
                or not member_id.startswith("rule.content.")
                or not isinstance(member_path, str)
            ):
                continue
            safe_member = safe_zip_member_path(member_path)
            if safe_member is None:
                continue
            destination = target_dir.joinpath(*PurePosixPath(safe_member).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(member_path))
        return target_dir

    def _write_v1_verification_provenance(
        self,
        bundle_path: Path,
        archive: ZipFile,
        rule_package_verification: dict,
    ) -> None:
        provenance = json.loads(archive.read("provenance.json").decode("utf-8"))
        provenance["rulePackageVerification"] = rule_package_verification
        provenance_payload = _json_bytes(provenance)
        verification_payload = _json_bytes(rule_package_verification)
        members_json = json.loads(archive.read("members.json").decode("utf-8"))
        updated_members = []
        for member in members_json.get("members") or []:
            if not isinstance(member, dict):
                updated_members.append(member)
                continue
            member = dict(member)
            if member.get("id") == "audit.rule-package-verification":
                _apply_payload_digest(member, verification_payload)
            elif member.get("id") == "provenance.build":
                _apply_payload_digest(member, provenance_payload)
            updated_members.append(member)
        members_payload = _json_bytes({"members": updated_members})
        replacements = {
            "provenance.json": provenance_payload,
            "members.json": members_payload,
            "audit/rule-package-verification.json": verification_payload,
            "content/provenance-build.json": provenance_payload,
        }
        existing_names = set(archive.namelist())
        original_members = [
            (info, archive.read(info.filename))
            for info in archive.infolist()
            if info.filename not in replacements
        ]
        with NamedTemporaryFile(
            "wb",
            delete=False,
            dir=bundle_path.parent,
            suffix=".zip",
        ) as temp_file:
            temp_path = Path(temp_file.name)
        try:
            with ZipFile(temp_path, "w", compression=ZIP_DEFLATED) as output:
                for info, content in original_members:
                    output.writestr(info, content)
                for name, payload in replacements.items():
                    if name in existing_names:
                        output.writestr(name, payload)
            archive.close()
            temp_path.replace(bundle_path)
        finally:
            if temp_path.exists():
                temp_path.unlink()

    def normalize_report(self, value) -> dict:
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
            errors = compact_rule_package_report_errors(errors)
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
            summary = truncate_text(
                summary,
                MAX_RULE_PACKAGE_REPORT_SUMMARY_LENGTH,
            )
        if validation_errors:
            ok = False
            errors = compact_rule_package_report_errors([*validation_errors, *errors])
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

    def compact_verification(self, report: dict) -> dict:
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
        summary = report.get("summary") if isinstance(report.get("summary"), str) else ""
        return {
            "ok": True,
            "summary": truncate_text(
                summary,
                MAX_RULE_PACKAGE_REPORT_SUMMARY_LENGTH,
            ),
            "exampleCount": len(examples),
            "contentExampleCount": len(content_examples),
        }

    def compact_failure_report(self, report: dict) -> dict:
        compact = self.compact_verification(report)
        compact["ok"] = False
        compact["errors"] = compact_rule_package_report_errors(
            report.get("errors") if isinstance(report.get("errors"), list) else []
        )
        if isinstance(report.get("returncode"), int):
            compact["returncode"] = report["returncode"]
        return compact


def member_text(content) -> str:
    if isinstance(content, str):
        return content if content.endswith("\n") else f"{content}\n"
    return json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def compact_rule_package_report_errors(errors: list) -> list[str]:
    return [
        truncate_text(
            rule_package_report_error_text(error),
            MAX_RULE_PACKAGE_REPORT_ERROR_LENGTH,
        )
        for error in errors[:MAX_RULE_PACKAGE_REPORT_ERRORS]
    ]


def rule_package_report_error_text(error) -> str:
    if isinstance(error, str):
        return error
    return json.dumps(error, ensure_ascii=False, default=str, sort_keys=True)


def truncate_text(value: str, max_length: int) -> str:
    if len(value) <= max_length:
        return value
    return f"{value[: max_length - 3]}..."


def _json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")


def _apply_payload_digest(member: dict, payload: bytes) -> None:
    member["sha256"] = hashlib.sha256(payload).hexdigest()
    member["sizeBytes"] = len(payload)


def resolve_sibling_member(base_member: str, sibling_member) -> str | None:
    safe_sibling = safe_zip_member_path(sibling_member)
    if safe_sibling is None:
        return None
    base_parent = PurePosixPath(base_member).parent
    if str(base_parent) == ".":
        return safe_sibling
    return safe_zip_member_path((base_parent / safe_sibling).as_posix())


def relative_member(source_member: str, primary_file: str) -> str:
    primary_parent = PurePosixPath(primary_file).parent
    source_path = PurePosixPath(source_member)
    if str(primary_parent) == ".":
        return source_path.as_posix()
    try:
        return source_path.relative_to(primary_parent).as_posix()
    except ValueError:
        return source_path.name


def safe_zip_member_path(value) -> str | None:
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


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
