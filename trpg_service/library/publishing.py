from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any, Protocol

from trpg_service.library.content import ContentEntryService
from trpg_service.library.service import LibraryError, LibraryService
from trpg_service.storage.models import ContentPackageVersionRecord, ScenarioVersionRecord


class ScenarioValidationBridge(Protocol):
    def validate(self, artifact_path: str | Path, schema: str | None = None): ...


class RuleVerificationBridge(Protocol):
    def verify(self, bundle_dir: str | Path) -> dict: ...


@dataclass(frozen=True)
class LibraryPublishingService:
    library: LibraryService
    content: ContentEntryService
    artifact_root: Path
    validation_bridge: ScenarioValidationBridge | None
    rule_verification_bridge: RuleVerificationBridge | None

    def publish_scenario_from_documents(
        self,
        owner_account_id: str,
        scenario_id: str,
        *,
        documents: Mapping[str, Any],
        audience_overrides: Mapping[str, Mapping[str, Sequence[str]]],
        rule_stack: list[str],
        background_stack: list[str],
        min_players: int | None,
        max_players: int | None,
        migration_notes: str | None,
        now: datetime,
    ) -> ScenarioVersionRecord:
        self.library.validate_scenario_publish(
            owner_account_id,
            scenario_id,
            rule_stack=rule_stack,
            background_stack=background_stack,
            min_players=min_players,
            max_players=max_players,
        )
        scenario = documents.get("scenario")
        if not isinstance(scenario, dict) or self.validation_bridge is None:
            raise LibraryError("engine_validation_failed")
        validation_root = self.artifact_root / "scenario" / scenario_id / ".validation"
        validation_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="publish-", dir=validation_root) as directory:
            scenario_path = Path(directory) / f"{scenario_id}.scn.json"
            scenario_path.write_text(
                json.dumps(scenario, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            result = self.validation_bridge.validate(scenario_path)
        if not bool(getattr(result, "ok", False)):
            raise LibraryError("engine_validation_failed")
        version = self.library.publish_scenario_version(
            owner_account_id,
            scenario_id,
            rule_stack=rule_stack,
            background_stack=background_stack,
            min_players=min_players,
            max_players=max_players,
            artifact_id=None,
            migration_notes=migration_notes,
            now=now,
        )
        for document, payload in documents.items():
            self.content.persist_document(
                version.id,
                document,
                payload,
                audience_by_key=audience_overrides.get(document, {}),
            )
        return version

    def publish_rule_package_from_documents(
        self,
        owner_account_id: str,
        package_id: str,
        *,
        documents: Mapping[str, Any],
        audiences_by_document: Mapping[str, Sequence[str]],
        migration_notes: str | None,
        now: datetime,
    ) -> ContentPackageVersionRecord:
        self.library.validate_content_package_publish(
            owner_account_id,
            package_id,
            expected_kind="rule",
        )
        if self.rule_verification_bridge is None:
            raise LibraryError("engine_validation_failed")
        validation_root = self.artifact_root / "rule-package" / package_id / ".validation"
        validation_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="publish-", dir=validation_root) as directory:
            bundle_dir = Path(directory)
            for document, payload in documents.items():
                path = _document_path(bundle_dir, document)
                path.parent.mkdir(parents=True, exist_ok=True)
                _write_document(path, payload)
            report = self.rule_verification_bridge.verify(bundle_dir)
        if report.get("ok") is not True:
            raise LibraryError("engine_validation_failed")
        version = self.library.publish_content_package_version(
            owner_account_id,
            package_id,
            artifact_id=None,
            migration_notes=migration_notes,
            now=now,
        )
        for document, payload in documents.items():
            audience = list(audiences_by_document.get(document, ("owner",)))
            audience_by_key = (
                {key: audience for key in payload}
                if isinstance(payload, dict)
                else {"$": audience}
            )
            self.content.persist_document(
                version.id,
                document,
                payload,
                audience_by_key=audience_by_key,
            )
        return version


def _document_path(root: Path, document: str) -> Path:
    if "\\" in document:
        raise LibraryError("invalid_document_path")
    relative = PurePosixPath(document)
    if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise LibraryError("invalid_document_path")
    return root.joinpath(*relative.parts)


def _write_document(path: Path, payload: Any) -> None:
    if isinstance(payload, bytes):
        path.write_bytes(payload)
        return
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
        return
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
