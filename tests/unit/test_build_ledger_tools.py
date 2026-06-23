from trpg_service.stage_sessions.build_ledger_tools import StageBuildLedgerTools


def test_record_build_confirmation_stores_milestone_confirmation():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_build_confirmation(
        {
            "kind": "scope_budget",
            "category": "milestone",
            "status": "accepted",
            "summary": "Author accepted a compact three-session scope.",
            "draftId": "draft_scn_1",
            "draftVersion": 2,
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["buildWorkspace"]["confirmationLedger"] == {
        "productType": "scenario",
        "milestones": {
            "scope_budget": {
                "kind": "scope_budget",
                "status": "accepted",
                "summary": "Author accepted a compact three-session scope.",
                "appliesToDraftId": "draft_scn_1",
                "appliesToDraftVersion": 2,
                "sourceEventIds": ["sev_1"],
            }
        },
        "requiredConfirmations": [],
        "clearanceItems": [],
    }


def test_record_build_confirmation_stores_required_confirmation_by_kind():
    tools = StageBuildLedgerTools()
    workspace = {
        "buildWorkspace": {
            "confirmationLedger": {
                "productType": "scenario",
                "milestones": {},
                "requiredConfirmations": [
                    {
                        "kind": "difficulty-presets",
                        "status": "confirmed",
                        "summary": "Old confirmation",
                        "sourceEventIds": ["old"],
                    }
                ],
                "clearanceItems": [],
            }
        }
    }

    result = tools.record_build_confirmation(
        {
            "kind": "difficulty-presets",
            "category": "required",
            "status": "confirmed",
            "summary": "Author confirmed normal and harsh difficulty presets.",
            "draftId": "draft_scn_1",
            "sourceEventIds": ["sev_diff"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["buildWorkspace"]["confirmationLedger"][
        "requiredConfirmations"
    ] == [
        {
            "kind": "difficulty-presets",
            "status": "confirmed",
            "summary": "Author confirmed normal and harsh difficulty presets.",
            "appliesToDraftId": "draft_scn_1",
            "sourceEventIds": ["sev_diff"],
        }
    ]


def test_record_build_confirmation_can_start_rule_package_ledger():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_build_confirmation(
        {
            "productType": "rule-package",
            "kind": "rule-package-input-scope",
            "category": "required",
            "status": "confirmed",
            "summary": "Author confirmed the reusable rule-engine scope.",
            "draftId": "draft_rule_1",
            "sourceEventIds": ["sev_rule_scope"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["buildWorkspace"]["confirmationLedger"]["productType"] == (
        "rule-package"
    )
    assert workspace["buildWorkspace"]["confirmationLedger"][
        "requiredConfirmations"
    ] == [
        {
            "kind": "rule-package-input-scope",
            "status": "confirmed",
            "summary": "Author confirmed the reusable rule-engine scope.",
            "appliesToDraftId": "draft_rule_1",
            "sourceEventIds": ["sev_rule_scope"],
        }
    ]


def test_record_build_confirmation_preserves_existing_different_product_ledger():
    tools = StageBuildLedgerTools()
    workspace = {
        "buildWorkspace": {
            "confirmationLedger": {
                "productType": "scenario",
                "milestones": {},
                "requiredConfirmations": [],
                "clearanceItems": [],
            }
        }
    }

    result = tools.record_build_confirmation(
        {
            "productType": "rule-package",
            "kind": "rule-package-input-scope",
            "category": "required",
            "status": "confirmed",
            "summary": "Author confirmed the reusable rule-engine scope.",
            "draftId": "draft_rule_1",
            "sourceEventIds": ["sev_rule_scope"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["buildWorkspace"]["confirmationLedger"]["productType"] == (
        "scenario"
    )
    assert workspace["buildWorkspace"]["confirmationLedgers"]["rule-package"][
        "requiredConfirmations"
    ] == [
        {
            "kind": "rule-package-input-scope",
            "status": "confirmed",
            "summary": "Author confirmed the reusable rule-engine scope.",
            "appliesToDraftId": "draft_rule_1",
            "sourceEventIds": ["sev_rule_scope"],
        }
    ]


def test_record_build_confirmation_rejects_missing_evidence():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_build_confirmation(
        {
            "kind": "player_packaging",
            "category": "milestone",
            "status": "confirmed",
            "summary": "Author confirmed player menu.",
        },
        workspace,
    )

    assert result == {"ok": False, "reason": "missing_source_event_ids"}
    assert workspace == {}


def test_record_build_clearance_stores_resolved_item():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_build_clearance(
        {
            "itemId": "fact_gate_keeper",
            "kind": "pending-review-fact",
            "status": "resolved",
            "severity": "blocking",
            "summary": "Author renamed the gate keeper to the Bronze Usher.",
            "sourceEventIds": ["sev_clear"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["buildWorkspace"]["confirmationLedger"]["clearanceItems"] == [
        {
            "id": "fact_gate_keeper",
            "kind": "pending-review-fact",
            "status": "resolved",
            "severity": "blocking",
            "summary": "Author renamed the gate keeper to the Bronze Usher.",
            "sourceEventIds": ["sev_clear"],
        }
    ]


def test_record_build_clearance_upserts_by_item_id():
    tools = StageBuildLedgerTools()
    workspace = {}
    tools.record_build_clearance(
        {
            "itemId": "review_density",
            "kind": "density-warning",
            "status": "open",
            "summary": "Density warning needs review.",
            "sourceEventIds": ["sev_open"],
        },
        workspace,
    )

    result = tools.record_build_clearance(
        {
            "itemId": "review_density",
            "kind": "density-warning",
            "status": "waived",
            "summary": "Author waived the density warning for a deliberately dense city.",
            "sourceEventIds": ["sev_waive"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["buildWorkspace"]["confirmationLedger"]["clearanceItems"] == [
        {
            "id": "review_density",
            "kind": "density-warning",
            "status": "waived",
            "summary": "Author waived the density warning for a deliberately dense city.",
            "sourceEventIds": ["sev_waive"],
        }
    ]
