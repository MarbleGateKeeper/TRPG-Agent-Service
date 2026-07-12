from __future__ import annotations

from copy import deepcopy

import pytest

from trpg_service.build_workbench.review_units import ReviewConflict, ReviewLedger


def _draft(product_type: str, content: dict, version: int) -> dict:
    return {
        "id": f"draft-{product_type}-{version}",
        "draftType": product_type,
        "version": version,
        "title": f"{product_type} {version}",
        "content": content,
        "validation": {"ok": True},
    }


def _scenario_workspace(*, version: int = 1, premise: str = "The gate opens") -> dict:
    return {
        "draftVersions": [
            _draft(
                "scenario",
                {
                    "premise": premise,
                    "cast": [{"id": "warden"}],
                },
                version,
            )
        ],
        "buildWorkbench": {},
    }


def _rule_package_workspace() -> dict:
    return {
        "draftVersions": [
            _draft(
                "rule-package",
                {
                    "rulesDoc": "# Risk",
                    "ruleAbi": {
                        "requestSchema": {"type": "object"},
                        "resultSchema": {"type": "object"},
                    },
                    "files": {"engine.py": "def resolve(request): return request"},
                    "content": [{"id": f"entry-{index}"} for index in range(250)],
                    "verification": {"ok": True},
                },
                1,
            )
        ],
        "buildWorkbench": {},
    }


def _premise_unit(ledger: ReviewLedger) -> dict:
    return next(
        unit
        for unit in ledger.units("scenario")
        if unit["anchor"].get("jsonPointer") == "/premise"
    )


def test_unrelated_draft_version_change_keeps_review_confirmed():
    workspace = _scenario_workspace(version=1)
    ledger = ReviewLedger(workspace)
    unit = _premise_unit(ledger)
    accepted = ledger.decide(
        unit["id"],
        "accepted",
        unit["currentContentHash"],
        "idem-1",
        "owner",
        "Ready",
    )
    assert accepted["reviewUnit"]["effectiveStatus"] == "confirmed"

    workspace["draftVersions"].append(
        _draft(
            "scenario",
            {
                "premise": "The gate opens",
                "cast": [{"id": "warden"}, {"id": "guest"}],
            },
            2,
        )
    )

    refreshed = ReviewLedger(workspace).unit(unit["id"])

    assert refreshed["id"] == unit["id"]
    assert refreshed["effectiveStatus"] == "confirmed"
    assert refreshed["anchor"]["revision"]["draftVersion"] == 2


def test_changed_content_is_stale_and_hash_conflict_writes_nothing():
    workspace = _scenario_workspace(version=1, premise="Old")
    ledger = ReviewLedger(workspace)
    unit = _premise_unit(ledger)
    ledger.decide(
        unit["id"],
        "accepted",
        unit["currentContentHash"],
        "idem-1",
        "owner",
    )
    workspace["draftVersions"].append(
        _draft(
            "scenario",
            {"premise": "New", "cast": [{"id": "warden"}]},
            2,
        )
    )
    refreshed = ReviewLedger(workspace)
    assert refreshed.unit(unit["id"])["effectiveStatus"] == "stale"
    before = deepcopy(workspace["buildWorkbench"]["reviewEvents"])

    with pytest.raises(ReviewConflict, match="source_changed"):
        refreshed.decide(unit["id"], "accepted", "0" * 64, "idem-2", "owner")

    assert workspace["buildWorkbench"]["reviewEvents"] == before


def test_decide_atomically_records_shown_and_decision_for_current_hash():
    workspace = _scenario_workspace()
    ledger = ReviewLedger(workspace)
    unit = _premise_unit(ledger)

    result = ledger.decide(
        unit["id"],
        "rejected",
        unit["currentContentHash"],
        "idem-reject",
        "owner",
        "Needs a clearer cost.",
    )

    events = workspace["buildWorkbench"]["reviewEvents"]
    assert [event["kind"] for event in events] == ["shown", "rejected"]
    assert {event["contentHash"] for event in events} == {unit["currentContentHash"]}
    assert result["reviewUnit"]["effectiveStatus"] == "rejected"


def test_idempotent_replay_writes_no_events_and_key_collision_is_rejected():
    workspace = _scenario_workspace()
    ledger = ReviewLedger(workspace)
    unit = _premise_unit(ledger)
    first = ledger.decide(
        unit["id"],
        "accepted",
        unit["currentContentHash"],
        "idem-1",
        "owner",
    )
    before = deepcopy(workspace["buildWorkbench"]["reviewEvents"])

    replay = ledger.decide(
        unit["id"],
        "accepted",
        unit["currentContentHash"],
        "idem-1",
        "owner",
    )

    assert replay["reviewUnit"] == first["reviewUnit"]
    assert workspace["buildWorkbench"]["reviewEvents"] == before
    with pytest.raises(ReviewConflict, match="idempotency_conflict"):
        ledger.decide(
            unit["id"],
            "rejected",
            unit["currentContentHash"],
            "idem-1",
            "owner",
        )
    assert workspace["buildWorkbench"]["reviewEvents"] == before


def test_shown_only_is_pending_and_applied_author_edit_is_confirmed():
    workspace = _scenario_workspace()
    ledger = ReviewLedger(workspace)
    unit = _premise_unit(ledger)
    assert unit["effectiveStatus"] == "unshown"

    ledger.record_shown(
        unit["id"],
        unit["currentContentHash"],
        "owner",
        event_id="shown-1",
    )
    assert ledger.unit(unit["id"])["effectiveStatus"] == "pending"

    ledger.record_applied_author_edit(
        unit["id"],
        unit["currentContentHash"],
        "owner",
        event_id="edit-1",
    )
    assert ledger.unit(unit["id"])["effectiveStatus"] == "confirmed"


def test_technical_nodes_are_advisory_and_authorial_nodes_required():
    units = ReviewLedger(_rule_package_workspace()).units("rule-package")
    by_purpose = {unit["purpose"]: unit["blockingLevel"] for unit in units}

    assert by_purpose["rule-abi"] == "advisory"
    assert by_purpose["source"] == "advisory"
    assert by_purpose["validation"] == "advisory"
    assert by_purpose["rules-section"] == "required"
    assert by_purpose["content-batch"] == "required"


def test_custom_generic_nodes_are_advisory():
    workspace = _scenario_workspace()
    workspace["draftVersions"][0]["content"]["designerNotes"] = {
        "title": "设计随笔",
        "text": "关于难度曲线的取舍记录。",
    }

    units = ReviewLedger(workspace).units("scenario")
    custom = [
        unit
        for unit in units
        if unit["anchor"].get("jsonPointer") == "/designerNotes"
    ]

    assert custom and all(unit["blockingLevel"] == "advisory" for unit in custom)


def test_decision_sections_produce_no_review_units():
    workspace = _scenario_workspace()
    workspace["draftVersions"][0]["content"]["difficultyCandidates"] = {
        "title": "难度组合",
        "selection": {
            "mode": "multiple",
            "minSelections": 1,
            "maxSelections": 2,
            "allowCustom": True,
        },
        "options": [
            {"id": "a", "label": "清晰线索", "summary": "直给信息"}
        ],
    }
    workspace["draftVersions"][0]["content"]["openQuestions"] = {
        "title": "等待你回答的问题",
        "items": ["适合几位玩家?"],
    }

    units = ReviewLedger(workspace).units("scenario")
    pointers = {unit["anchor"].get("jsonPointer") for unit in units}

    assert "/difficultyCandidates" not in pointers
    assert "/openQuestions" not in pointers


def test_review_definitions_carry_node_id_and_excerpt():
    ledger = ReviewLedger(_scenario_workspace(premise="The gate opens"))
    premise = _premise_unit(ledger)

    assert isinstance(premise["nodeId"], str) and premise["nodeId"]
    assert "The gate opens" in premise["excerpt"]


def test_rule_package_review_units_are_not_one_whole_package_block():
    workspace = _rule_package_workspace()

    units = ReviewLedger(workspace).units("rule-package")
    purposes = {unit["purpose"] for unit in units}

    assert {"rules-section", "rule-abi", "source", "content-batch", "validation"} <= purposes
    assert all(unit["id"].startswith("review:") for unit in units)
    assert all("draft-rule-package-1" not in unit["id"] for unit in units)


def test_required_status_uses_review_unit_reason_names_and_counts():
    workspace = _scenario_workspace()
    ledger = ReviewLedger(workspace)
    premise = _premise_unit(ledger)

    initial = ledger.required_status("scenario")

    assert initial["requiredReviewUnits"] >= 2
    assert initial["confirmedReviewUnits"] == 0
    assert {
        blocker["reason"] for blocker in initial["blockers"]
    } == {"unshown_required_review_unit"}

    ledger.decide(
        premise["id"],
        "accepted",
        premise["currentContentHash"],
        "idem-premise",
        "owner",
    )
    after = ledger.required_status("scenario")

    assert after["confirmedReviewUnits"] == 1
    assert all(blocker["reviewUnitId"] != premise["id"] for blocker in after["blockers"])


def test_review_blockers_carry_title_and_node_id():
    status = ReviewLedger(_scenario_workspace()).required_status("scenario")
    blocker = next(
        blocker
        for blocker in status["blockers"]
        if blocker["reason"] == "unshown_required_review_unit"
    )

    assert blocker["title"]
    assert blocker["nodeId"]


def test_review_excerpt_uses_item_ids_for_content_batches():
    units = ReviewLedger(_rule_package_workspace()).units("rule-package")
    batch = next(
        unit for unit in units if unit["anchor"].get("jsonPointer") == "/content"
    )

    assert batch["excerpt"] == "entry-0、entry-1、entry-2"


def test_custom_mapping_nodes_use_payload_title():
    workspace = _scenario_workspace()
    workspace["draftVersions"][0]["content"]["designerNotes"] = {
        "title": "设计随笔",
        "text": "关于难度曲线的取舍记录。",
    }

    units = ReviewLedger(workspace).units("scenario")
    unit = next(
        candidate
        for candidate in units
        if candidate["anchor"].get("jsonPointer") == "/designerNotes"
    )

    assert unit["title"] == "设计随笔"
