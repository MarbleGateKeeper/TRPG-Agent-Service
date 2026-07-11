from __future__ import annotations

import re
from pathlib import Path


def test_legacy_build_workbench_document_protocol_is_deleted():
    forbidden = {
        "structureTree": re.compile(r"\bstructureTree\b"),
        "contentBlocks": re.compile(r"\bcontentBlocks\b"),
        "selectedOption": re.compile(r"\bselectedOption\b(?!Ids)"),
        "selected_option": re.compile(r"\bselected_option\b"),
        "SelectedOption": re.compile(r"\bSelectedOption\b"),
        "recordReviewBlockShown": re.compile(r"\brecordReviewBlockShown\b"),
        "structuralCollapsed": re.compile(r"\bstructuralCollapsed\b"),
        "SectionView": re.compile(r"\bSectionView\b"),
        "SectionNav": re.compile(r"\bSectionNav\b"),
        "AttentionZone": re.compile(r"\bAttentionZone\b"),
    }
    files = [
        path
        for root in (Path("trpg_service"), Path("web/build-workbench/src"))
        for path in root.rglob("*")
        if path.suffix in {".py", ".ts", ".tsx"}
    ]
    hits = {
        token: [str(path) for path in files if pattern.search(path.read_text(encoding="utf-8"))]
        for token, pattern in forbidden.items()
    }
    assert {token: paths for token, paths in hits.items() if paths} == {}
