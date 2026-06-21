from enum import StrEnum
from pathlib import Path


class ArtifactKind(StrEnum):
    SCENARIO_JSON = "scenario-json"
    SCENARIO_BUNDLE = "scenario-bundle"
    SESSION_JSON = "session-json"
    RUN_JSON = "run-json"
    PREPARED_BUNDLE = "prepared-bundle"
    CAMPAIGN_JSON = "campaign-json"
    BACKGROUND_PACKAGE = "background-package"
    RULE_PACKAGE = "rule-package"
    REVIEW_MD = "review-md"
    OTHER = "other"


_SUFFIX_MAP = (
    (".scenario-bundle.zip", ArtifactKind.SCENARIO_BUNDLE),
    (".prepared-bundle.zip", ArtifactKind.PREPARED_BUNDLE),
    (".scn.json", ArtifactKind.SCENARIO_JSON),
    (".session.json", ArtifactKind.SESSION_JSON),
    (".run.json", ArtifactKind.RUN_JSON),
    (".camp.json", ArtifactKind.CAMPAIGN_JSON),
    (".bgpkg.json", ArtifactKind.BACKGROUND_PACKAGE),
    (".ruleengine.json", ArtifactKind.RULE_PACKAGE),
    (".review.md", ArtifactKind.REVIEW_MD),
)


def detect_artifact_kind(path_or_name: str | Path) -> ArtifactKind:
    name = Path(path_or_name).name
    for suffix, kind in _SUFFIX_MAP:
        if name.endswith(suffix):
            return kind
    return ArtifactKind.OTHER
