from trpg_service.artifacts.types import ArtifactKind, detect_artifact_kind


def test_detects_compound_json_kinds():
    assert detect_artifact_kind("demo.scn.json") == ArtifactKind.SCENARIO_JSON
    assert detect_artifact_kind("demo.session.json") == ArtifactKind.SESSION_JSON
    assert detect_artifact_kind("demo.run.json") == ArtifactKind.RUN_JSON
    assert detect_artifact_kind("demo.camp.json") == ArtifactKind.CAMPAIGN_JSON
    assert detect_artifact_kind("demo.bgpkg.json") == ArtifactKind.BACKGROUND_PACKAGE
    assert detect_artifact_kind("demo.ruleengine.json") == ArtifactKind.RULE_PACKAGE


def test_detects_bundle_kinds():
    assert detect_artifact_kind("demo.scenario-bundle.zip") == ArtifactKind.SCENARIO_BUNDLE
    assert detect_artifact_kind("demo.prepared-bundle.zip") == ArtifactKind.PREPARED_BUNDLE


def test_detects_artifact_package_zip():
    assert detect_artifact_kind("dragon-gate.artifact-package.zip") == ArtifactKind.ARTIFACT_PACKAGE


def test_unknown_kind_is_other():
    assert detect_artifact_kind("notes.txt") == ArtifactKind.OTHER
