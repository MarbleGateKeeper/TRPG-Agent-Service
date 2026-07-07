from __future__ import annotations

import re
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from trpg_service.artifact_packages.models import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.artifact_packages.writer import ArtifactPackageWriter
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.storage.artifact_paths import relative_artifact_path
from trpg_service.storage.artifact_repository import add_artifact
from trpg_service.storage.models import ArtifactRecord, new_id


def write_camp_package(
    *,
    session: Session,
    artifact_root: str | Path,
    camp: dict,
    runtime: dict,
    previous_camp_artifact_id: str | None,
    validation_report: dict,
    produced_by: str = "run",
    source_type: str = "run-world-stage",
) -> ArtifactRecord:
    campaign_id = _campaign_id(camp)
    package_token = new_id("camp")
    source = {
        "type": source_type,
        "groupId": runtime["groupId"],
        "campaignId": campaign_id,
    }
    for key in (
        "runId",
        "tableId",
        "preparedBundleArtifactId",
        "runArchiveRef",
    ):
        value = runtime.get(key)
        if isinstance(value, str) and value:
            source[key] = value
    if previous_camp_artifact_id is not None:
        source["sourceArtifactId"] = previous_camp_artifact_id

    target_dir = Path(artifact_root) / "campaigns" / runtime["groupId"]
    written = _write_camp_package(
        target_dir=target_dir,
        package_id=f"{_safe_package_token(campaign_id)}.{package_token}",
        title=f"{campaign_id} campaign wrap-up",
        camp=camp,
        runtime=runtime,
        source=source,
        validation_report=validation_report,
        produced_by=produced_by,
    )
    return _register_camp_package_artifact(
        session=session,
        path=written.path,
        artifact_root=artifact_root,
        source=source,
        validation_report=validation_report,
    )


def _write_camp_package(
    *,
    target_dir: Path,
    package_id: str,
    title: str,
    camp: dict,
    runtime: dict,
    source: dict,
    validation_report: dict,
    produced_by: str,
):
    schema_version = str(camp.get("meta", {}).get("schemaVersion") or "0.1")
    members = [
        _package_member(
            "campaign.main",
            "content/campaign.json",
            "campaign",
            "Final campaign state for build continuation.",
            audiences=_group_audiences(),
        ),
        _package_member(
            "provenance.run",
            "content/provenance-run.json",
            "provenance",
            "Run and prepared-session provenance for this campaign wrap-up.",
            audiences=_audit_group_audiences(),
        ),
        _package_member(
            "validation.campaign",
            "audit/validation-campaign.json",
            "validation-report",
            "Campaign schema validation report at wrap-up time.",
            audiences=_audit_group_audiences(),
        ),
    ]
    member_contents = {
        "campaign.main": deepcopy(camp),
        "provenance.run": _provenance(runtime, camp),
        "validation.campaign": validation_report,
    }
    chronicle = _chronicle_markdown(camp.get("chronicle"))
    if chronicle is not None:
        members.append(
            _package_member(
                "campaign.chronicle",
                "content/campaign-chronicle.md",
                "campaign-chronicle",
                "Human-readable campaign chronicle.",
                audiences=_group_audiences(),
                media_type="text/markdown",
            )
        )
        member_contents["campaign.chronicle"] = chronicle

    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="campaign",
        schema_version=schema_version,
        id=package_id,
        title=title,
        stage=PackageStage(produced_by=produced_by, handoff_to="build"),
        primary_member_id="campaign.main",
        created_at=datetime.now(UTC),
        source=source,
        capabilities={
            "campaign": {
                "campaignMemberId": "campaign.main",
                **(
                    {"chronicleMemberId": "campaign.chronicle"}
                    if chronicle is not None
                    else {}
                ),
            }
        },
        dependencies=(),
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=members,
        read_profiles=_camp_read_profiles(chronicle is not None),
        provenance=source,
        member_contents=member_contents,
    )
    return ArtifactPackageWriter(target_dir).write(spec)


def _register_camp_package_artifact(
    *,
    session: Session,
    path: Path,
    artifact_root: str | Path,
    source: dict,
    validation_report: dict,
) -> ArtifactRecord:
    manifest = ArtifactPackageReader(path).manifest().to_json_dict()
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=None,
        path=relative_artifact_path(path, artifact_root),
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        validation_status=validation_report.get("status") or "skipped",
        validation_report=validation_report,
        package_format_version=manifest.get("artifactFormatVersion"),
        package_kind=manifest.get("packageKind"),
        domain_type=manifest.get("domainType"),
        stage_produced_by=(manifest.get("stage") or {}).get("producedBy"),
        stage_handoff_to=(manifest.get("stage") or {}).get("handoffTo"),
        primary_member_id=manifest.get("primaryMemberId"),
        manifest=manifest,
        group_id=source.get("groupId"),
        source=source,
    )
    return add_artifact(session, artifact)


def _camp_read_profiles(has_chronicle: bool) -> dict[str, ReadProfile]:
    build_entries = [
        ReadPlanEntry(ref="campaign.main", inline="full", max_tokens=6000),
        ReadPlanEntry(ref="provenance.run", inline="summary"),
        ReadPlanEntry(ref="validation.campaign", inline="none"),
    ]
    audit_entries = [
        ReadPlanEntry(ref="campaign.main", inline="full"),
        ReadPlanEntry(ref="provenance.run", inline="full"),
        ReadPlanEntry(ref="validation.campaign", inline="full"),
    ]
    if has_chronicle:
        build_entries.append(
            ReadPlanEntry(ref="campaign.chronicle", inline="summary", max_tokens=2500)
        )
        audit_entries.append(ReadPlanEntry(ref="campaign.chronicle", inline="full"))
    return {
        "build": ReadProfile(read=tuple(build_entries)),
        "audit": ReadProfile(read=tuple(audit_entries)),
    }


def _provenance(runtime: dict, camp: dict) -> dict:
    meta = camp.get("meta") if isinstance(camp.get("meta"), dict) else {}
    scenario_ids = [
        entry.get("scenarioId")
        for entry in camp.get("scenarioLog") or []
        if isinstance(entry, dict) and isinstance(entry.get("scenarioId"), str)
    ]
    provenance = {
        "groupId": runtime["groupId"],
        "campaignId": meta.get("campaignId"),
        "scenarioIds": scenario_ids,
        "confirmNote": runtime.get("confirmNote"),
    }
    for key in (
        "runId",
        "tableId",
        "preparedBundleArtifactId",
        "runArchiveRef",
        "promotionSourceArtifactId",
    ):
        value = runtime.get(key)
        if isinstance(value, str) and value:
            provenance[key] = value
    return provenance


def _campaign_id(camp: dict) -> str:
    meta = camp.get("meta")
    if isinstance(meta, dict) and isinstance(meta.get("campaignId"), str):
        return meta["campaignId"]
    return "campaign"


def _chronicle_markdown(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    if isinstance(value, list):
        lines = [str(item).strip() for item in value if str(item).strip()]
        if lines:
            return "\n".join(f"- {line}" for line in lines)
    return None


def _safe_package_token(value: str) -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip(".-")
    return token or "campaign"


def _group_audiences() -> tuple[MemberAudience, ...]:
    return (MemberAudience("group"),)


def _audit_group_audiences() -> tuple[MemberAudience, ...]:
    return (MemberAudience("audit"), MemberAudience("group"))


def _package_member(
    member_id: str,
    path: str,
    role: str,
    summary: str,
    *,
    audiences: tuple[MemberAudience, ...],
    media_type: str = "application/json",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type,
        schema=None,
        sha256="",
        size_bytes=0,
        summary=summary,
        audiences=audiences,
    )
