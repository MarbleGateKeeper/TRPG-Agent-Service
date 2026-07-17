from pathlib import Path


def test_production_source_has_no_legacy_bundle_dual_track_terms():
    root = Path("trpg_service")
    legacy_terms = (
        "bundle_status",
        "bundle_manifest",
        "BundleContract",
        "scenario-bundle",
        "prepared-bundle",
        "run-json",
    )
    offenders: list[str] = []
    for path in root.rglob("*.py"):
        if "__pycache__" in path.parts or path.is_relative_to(root / "engine"):
            continue
        text = path.read_text(encoding="utf-8")
        for term in legacy_terms:
            if term in text:
                offenders.append(f"{path}:{term}")

    assert offenders == []
