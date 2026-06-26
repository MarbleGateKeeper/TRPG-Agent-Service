from dataclasses import dataclass


@dataclass(frozen=True)
class BundleContract:
    kind: str
    bundle_type: str
    produced_by: str
    handoff_to: str | None
    primary_role: str


SCENARIO_TO_PREPARE = BundleContract(
    kind="scenario-bundle",
    bundle_type="scenario",
    produced_by="build",
    handoff_to="prepare",
    primary_role="scenario",
)

PREPARED_TO_RUN = BundleContract(
    kind="prepared-bundle",
    bundle_type="prepared",
    produced_by="prepare",
    handoff_to="run",
    primary_role="session",
)


def artifact_satisfies_bundle_contract(artifact, contract: BundleContract) -> bool:
    if artifact is None:
        return False
    if artifact.kind != contract.kind or artifact.bundle_status != "valid":
        return False
    manifest = artifact.bundle_manifest
    if manifest is None:
        return False
    if not isinstance(manifest, dict):
        return False
    primary = manifest.get("primary")
    if not isinstance(primary, dict):
        return False
    checks = {
        "bundleType": contract.bundle_type,
        "producedBy": contract.produced_by,
        "handoffTo": contract.handoff_to,
    }
    for field, expected in checks.items():
        if expected is None:
            continue
        if manifest.get(field) != expected:
            return False
    return primary.get("role") == contract.primary_role
