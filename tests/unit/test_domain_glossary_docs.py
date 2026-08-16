from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CONTEXT = ROOT / "CONTEXT.md"

REQUIRED_TERMS = [
    "Artifact",
    "Artifact Package",
    "Package Kind",
    "Domain Type",
    "Member",
    "AI Read Plan",
    "Visibility Audience",
    "Scenario",
    "Prepared Session",
    "Run State",
    "Rule Package",
    "Background Package",
    "Content Extension",
    "Seat",
    "Private Log",
    "Audit Trace",
    "Handoff Contract",
    "Legacy Terms",
]


def test_context_glossary_defines_stable_terms():
    text = CONTEXT.read_text(encoding="utf-8")

    assert text.startswith("# Context\n")
    assert "\n## Glossary\n" in text
    for term in REQUIRED_TERMS:
        assert f"\n### {term}\n" in text


def test_context_glossary_contains_no_machine_specific_paths():
    text = CONTEXT.read_text(encoding="utf-8")

    for fragment in ("trpg_service/", "tests/", "C:/Users/", "F:/", "F:\\"):
        assert fragment not in text
