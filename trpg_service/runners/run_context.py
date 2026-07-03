import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from trpg_service.artifact_packages.addressing import (
    prepared_session_member_id,
    run_state_member_id,
)
from trpg_service.artifact_packages.contracts import (
    PREPARED_SESSION_TO_RUN_V2,
    package_satisfies_contract,
)
from trpg_service.artifact_packages.models import ArtifactPackageError, AudienceContext
from trpg_service.artifact_packages.reader import ArtifactPackageReader

_TEXT_MEMBER_LIMIT = 20_000

RUN_WORLD_SOURCE_DISCIPLINE = (
    "Run-world is not a one-message Q&A bot. For meaningful time movement, "
    "simulate world/NPC/faction clocks before presenting. "
    "In short: simulate before presenting. "
    "Use resolve_rule for heavy or vendored rules; Do not calculate heavy rule "
    "outcomes yourself. "
    "Persist durable changes through runStatePatch edits, including "
    "worldState.overlay, contentExtensions, and ruleTrace entries. "
    "Route output through structured public/private/audit deliveries; "
    "unroutable private content must be withheld, never downgraded to public. "
)


class RunContextError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreparedBundleContext:
    bundle_type: str
    manifest: dict
    scenario: dict
    session: dict
    run_state: dict
    rule_packages: list[dict] = field(default_factory=list)


def _read_json_member(archive: ZipFile, member: str) -> dict:
    try:
        return json.loads(archive.read(member).decode("utf-8"))
    except KeyError as exc:
        raise RunContextError(f"prepared bundle is missing {member}") from exc


def _safe_member_path(value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().replace("\\", "/")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    path = PurePosixPath(normalized)
    if path.is_absolute():
        return None
    return path.as_posix()


def _read_optional_json_member(archive: ZipFile, member: str) -> dict | None:
    try:
        value = json.loads(archive.read(member).decode("utf-8"))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _read_optional_text_member(archive: ZipFile, member: str) -> str | None:
    try:
        data = archive.read(member)
    except KeyError:
        return None
    try:
        return data[:_TEXT_MEMBER_LIMIT].decode("utf-8")
    except UnicodeDecodeError:
        return None


def _resolve_sibling_member(base_member: str, sibling_member: str) -> str | None:
    safe_sibling = _safe_member_path(sibling_member)
    if safe_sibling is None:
        return None
    base_parent = PurePosixPath(base_member).parent
    if str(base_parent) == ".":
        return safe_sibling
    return _safe_member_path((base_parent / safe_sibling).as_posix())


def _load_rule_packages(archive: ZipFile, manifest: dict) -> list[dict]:
    packages = []
    members = set(archive.namelist())
    dependencies = manifest.get("vendoredDependencies")
    if not isinstance(dependencies, list):
        return packages

    for dependency in dependencies:
        if not isinstance(dependency, dict) or dependency.get("role") != "rule-engine":
            continue
        package_file = _safe_member_path(dependency.get("file"))
        if package_file is None:
            continue
        package_members = [
            safe_member
            for value in dependency.get("members") or []
            if (safe_member := _safe_member_path(value)) is not None
        ]
        package_index = {
            "role": "rule-engine",
            "package": dependency.get("package"),
            "version": dependency.get("version"),
            "file": package_file,
            "members": package_members,
        }
        rule_manifest = (
            _read_optional_json_member(archive, package_file)
            if package_file in members
            else None
        )
        if rule_manifest is not None:
            package_index["manifest"] = rule_manifest
            rules_doc = rule_manifest.get("rulesDoc")
            if isinstance(rules_doc, str):
                rules_doc_member = _resolve_sibling_member(package_file, rules_doc)
                if rules_doc_member in members:
                    rules_text = _read_optional_text_member(archive, rules_doc_member)
                    if rules_text is not None:
                        package_index["rulesDocText"] = rules_text
        packages.append(package_index)
    return packages


def _run_audience() -> AudienceContext:
    return AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))


def _load_rule_packages_from_package(reader: ArtifactPackageReader) -> list[dict]:
    packages: list[dict] = []
    audience = _run_audience()
    for member in reader.all_members():
        if not member.id.startswith("dependency.rule") and not member.id.startswith("rule."):
            continue
        if member.role != "rule-package-manifest":
            continue
        result = reader.read_member(member.id, audience)
        package_index = {
            "role": "rule-engine",
            "package": None,
            "version": None,
            "file": member.path,
            "members": [
                candidate.path
                for candidate in reader.all_members()
                if (
                    candidate.id.startswith(member.id + ".")
                    or candidate.id == member.id
                    or (
                        member.id.startswith("dependency.rule.")
                        and candidate.id.startswith(
                            ".".join(member.id.split(".")[:3]) + ".member."
                        )
                    )
                )
            ],
        }
        if isinstance(result.json, dict):
            package_index["manifest"] = result.json
            meta = result.json.get("meta")
            if isinstance(meta, dict):
                package_index["package"] = meta.get("id")
                package_index["version"] = meta.get("version")
        packages.append(package_index)
    return packages


def _load_prepared_package_context(bundle_path: str | Path) -> PreparedBundleContext:
    try:
        reader = ArtifactPackageReader(bundle_path)
        audience = _run_audience()
        if not package_satisfies_contract(reader, PREPARED_SESSION_TO_RUN_V2, audience):
            raise RunContextError("prepared package does not satisfy prepared-session-to-run-v1")
        manifest_obj = reader.manifest()
        manifest = manifest_obj.to_json_dict()
        capabilities = manifest_obj.capabilities
        return PreparedBundleContext(
            bundle_type="prepared-session",
            manifest=manifest,
            scenario=reader.read_member(
                prepared_session_member_id(capabilities, "scenario"),
                audience,
            ).json,
            session=reader.read_member(
                prepared_session_member_id(capabilities, "session"),
                audience,
            ).json,
            run_state=reader.read_member(
                prepared_session_member_id(capabilities, "run_gm"),
                audience,
            ).json,
            rule_packages=_load_rule_packages_from_package(reader),
        )
    except ArtifactPackageError as exc:
        raise RunContextError(f"prepared package is unreadable: {exc}") from exc


def load_prepared_bundle_context(bundle_path: str | Path) -> PreparedBundleContext:
    with ZipFile(bundle_path, "r") as archive:
        names = set(archive.namelist())
        if "package.json" in names or "artifact.json" in names:
            return _load_prepared_package_context(bundle_path)
        manifest = _read_json_member(archive, "manifest.json")
        if manifest.get("bundleType") != "prepared":
            raise RunContextError("bundle is not a prepared bundle")
        primary = manifest.get("primary") or {}
        carried_scenario = manifest.get("carriedScenario") or {}
        live_save = manifest.get("liveSave") or {}
        session_file = primary.get("file")
        scenario_file = carried_scenario.get("file")
        run_file = live_save.get("file")
        if not session_file or not scenario_file or not run_file:
            raise RunContextError("prepared bundle manifest must include session, scenario, and run")
        return PreparedBundleContext(
            bundle_type="prepared",
            manifest=manifest,
            scenario=_read_json_member(archive, scenario_file),
            session=_read_json_member(archive, session_file),
            run_state=_read_json_member(archive, run_file),
            rule_packages=_load_rule_packages(archive, manifest),
        )


def load_run_state(run_state_path: str | Path) -> dict:
    path = Path(run_state_path)
    if path.is_file():
        try:
            with ZipFile(path, "r") as archive:
                names = set(archive.namelist())
                if "package.json" in names or "artifact.json" in names:
                    reader = ArtifactPackageReader(path)
                    audience = _run_audience()
                    capabilities = reader.manifest().capabilities
                    public_state = reader.read_member(
                        run_state_member_id(capabilities, "public"),
                        audience,
                    ).json
                    gm_payload = reader.read_member(
                        run_state_member_id(capabilities, "gm"),
                        audience,
                    ).json
                    public_log = reader.read_member(
                        run_state_member_id(capabilities, "session_log"),
                        audience,
                    ).json
                    from trpg_service.storage.run_artifacts import (
                        _merge_or_passthrough_run_state,
                    )

                    return _merge_or_passthrough_run_state(
                        public_state,
                        gm_payload,
                        public_log if isinstance(public_log, list) else [],
                    )
        except ArtifactPackageError as exc:
            raise RunContextError(f"run state package is unreadable: {path}: {exc}") from exc
        except (BadZipFile, OSError):
            pass
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RunContextError(f"could not read run state: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RunContextError(f"run state is not valid JSON: {path}") from exc
