from trpg_service.smoke.workbench_intake import (
    TAIL_MARKER,
    build_intake_material_text,
    intake_metrics,
)


def test_intake_material_forces_second_page_read():
    text = build_intake_material_text()

    assert len(text) > 8000
    assert text.index(TAIL_MARKER) > 6000


def test_intake_metrics_counts_paged_reads_and_tail_reference():
    events = [
        {
            "kind": "tool-result",
            "payload": {
                "tool": "read_material",
                "payload": {
                    "offset": 0,
                    "text": "a" * 6000,
                    "totalChars": 8500,
                    "truncated": True,
                },
            },
        },
        {
            "kind": "tool-result",
            "payload": {
                "tool": "read_material",
                "payload": {
                    "offset": 6000,
                    "text": "b" * 2500,
                    "totalChars": 8500,
                    "truncated": False,
                },
            },
        },
    ]
    workspace = {"draftVersions": [{"id": "draft_1"}]}

    metrics = intake_metrics(events, workspace, [f"结尾引用 {TAIL_MARKER}"])

    assert metrics["readMaterialCalls"] == 2
    assert metrics["materialsTotalChars"] == 8500
    assert metrics["readMaterialCoveredChars"] == 8500
    assert metrics["draftPersisted"] is True
    assert metrics["tailMarkerReferenced"] is True
