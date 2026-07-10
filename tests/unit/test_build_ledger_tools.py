from trpg_service.stage_sessions.build_ledger_tools import StageBuildLedgerTools


def test_update_decision_agenda_records_proposed_default():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.update_decision_agenda(
        {"kind": "rules-track", "status": "proposed", "summary": "默认:轻规则自由叙事"},
        workspace,
    )

    assert result["ok"] is True
    stored = workspace["buildWorkspace"]["decisionAgendas"]["scenario"]["rules-track"]
    assert stored["status"] == "proposed"
    assert stored["summary"] == "默认:轻规则自由叙事"
    assert "updatedAt" in stored
    assert result["progress"]["visible"] > 0


def test_update_decision_agenda_rejects_decided_on_ledger_kind_with_hint():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.update_decision_agenda(
        {
            "kind": "scope-budget",
            "status": "decided",
            "summary": "史诗回响",
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    assert result["ok"] is False
    assert result["error"] == "ledger_kind_decided_via_agenda"
    assert "record_build_confirmation" in result["hint"]
    assert workspace == {}


def test_update_decision_agenda_decided_requires_source_event_ids():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.update_decision_agenda(
        {"kind": "rules-track", "status": "decided", "summary": "挂规则包"},
        workspace,
    )

    assert result["ok"] is False
    assert "sourceEventIds" in (result.get("hint") or result.get("error"))
    assert workspace == {}


def test_update_decision_agenda_custom_kind_requires_title_and_stage():
    tools = StageBuildLedgerTools()
    workspace = {}

    bad = tools.update_decision_agenda({"kind": "my-extra", "status": "open"}, workspace)
    assert bad["ok"] is False

    good = tools.update_decision_agenda(
        {
            "kind": "my-extra",
            "status": "open",
            "title": "临时议程项",
            "stage": "beats-details",
        },
        workspace,
    )

    assert good["ok"] is True
    stored = workspace["buildWorkspace"]["decisionAgendas"]["scenario"]["my-extra"]
    assert stored["title"] == "临时议程项"
    assert stored["stage"] == "beats-details"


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
                    "sourceEventIds": ["sev_1"],
                }
        },
        "requiredConfirmations": [],
        "clearanceItems": [],
    }


def test_milestone_confirmation_warns_on_skipped_predecessor():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_build_confirmation(
        {
            "kind": "skeleton",
            "category": "milestone",
            "summary": "骨架拍定",
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert "scope-budget" in result["warning"]


def test_milestone_confirmation_no_warning_in_order():
    tools = StageBuildLedgerTools()
    workspace = {}
    tools.record_build_confirmation(
        {
            "kind": "scope-budget",
            "category": "milestone",
            "summary": "s",
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    result = tools.record_build_confirmation(
        {
            "kind": "skeleton",
            "category": "milestone",
            "summary": "s",
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert "warning" not in result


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

    assert result["ok"] is False
    assert result["reason"] == "missing_source_event_ids"
    assert "sourceEventIds" in result["hint"]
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


def test_record_canon_fidelity_report_stores_report_for_scenario_draft():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_canon_fidelity_report(
        {
            "productType": "scenario",
            "draftId": "draft_scn_1",
            "draftVersion": 2,
            "status": "passed",
            "summary": "Core facts were checked against author materials.",
            "sourceEventIds": ["sev_audit"],
            "checks": {
                "coreFactsChecklist": "passed",
                "sourceRecall": "passed",
                "claimPrecision": "passed",
                "generatedConfirmedBasis": "passed",
                "pendingReview": "passed",
            },
            "issues": [
                {
                    "id": "issue_density",
                    "severity": "advisory",
                    "status": "waived",
                    "summary": "Author accepted a dense city texture layer.",
                    "sourceEventIds": ["sev_waive"],
                }
            ],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["canonFidelityReady"] is True
    assert workspace["buildWorkspace"]["canonFidelityReports"]["scenario"] == [
        {
            "productType": "scenario",
            "draftId": "draft_scn_1",
            "draftVersion": 2,
            "status": "passed",
            "summary": "Core facts were checked against author materials.",
            "sourceEventIds": ["sev_audit"],
            "checks": {
                "coreFactsChecklist": "passed",
                "sourceRecall": "passed",
                "claimPrecision": "passed",
                "generatedConfirmedBasis": "passed",
                "pendingReview": "passed",
            },
            "issues": [
                {
                    "id": "issue_density",
                    "severity": "advisory",
                    "status": "waived",
                    "summary": "Author accepted a dense city texture layer.",
                    "sourceEventIds": ["sev_waive"],
                }
            ],
        }
    ]


def test_record_canon_fidelity_report_rejects_passed_report_with_open_blocking_issue():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_canon_fidelity_report(
        {
            "draftId": "draft_scn_1",
            "status": "passed",
            "summary": "Audit claimed success despite a blocking issue.",
            "sourceEventIds": ["sev_audit"],
            "issues": [
                {
                    "id": "missing_gender",
                    "severity": "blocking",
                    "status": "open",
                    "summary": "A source character gender fact is missing.",
                    "sourceEventIds": ["sev_issue"],
                }
            ],
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "passed_canon_report_has_open_blocking_issue",
        "issueId": "missing_gender",
    }
    assert workspace == {}


def test_record_rule_package_verification_report_stores_compact_report_by_draft():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_rule_package_verification_report(
        {
            "draftId": "draft_rule_1",
            "status": "PASSED",
            "summary": "Rule examples 1/1, content examples 1/1.",
            "examples": [{"desc": "risk die adds one", "passed": True}],
            "contentExamples": [{"desc": "content item loads", "passed": True}],
            "errors": [],
            "sourceEventIds": ["sev_verify"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["rulePackageVerificationReady"] is True
    assert result["report"] == {
        "draftId": "draft_rule_1",
        "status": "passed",
        "summary": "Rule examples 1/1, content examples 1/1.",
        "examples": [{"desc": "risk die adds one", "passed": True}],
        "contentExamples": [{"desc": "content item loads", "passed": True}],
        "errors": [],
        "sourceEventIds": ["sev_verify"],
    }
    assert workspace["buildWorkspace"]["rulePackageVerificationReports"] == {
        "draft_rule_1": result["report"]
    }


def test_record_rule_package_verification_report_upserts_by_draft_id():
    tools = StageBuildLedgerTools()
    workspace = {}
    tools.record_rule_package_verification_report(
        {
            "draftId": "draft_rule_1",
            "status": "failed",
            "summary": "Rule examples 0/1.",
            "errors": ["run_examples() failed"],
        },
        workspace,
    )

    result = tools.record_rule_package_verification_report(
        {
            "draftId": "draft_rule_1",
            "status": "passed",
            "summary": "Rule examples 1/1.",
            "examples": [{"desc": "fixed example", "passed": True}],
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["buildWorkspace"]["rulePackageVerificationReports"] == {
        "draft_rule_1": {
            "draftId": "draft_rule_1",
            "status": "passed",
            "summary": "Rule examples 1/1.",
            "examples": [{"desc": "fixed example", "passed": True}],
            "contentExamples": [],
            "errors": [],
            "sourceEventIds": [],
        }
    }


def test_record_rule_package_verification_report_rejects_passed_report_with_errors():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_rule_package_verification_report(
        {
            "draftId": "draft_rule_1",
            "status": "passed",
            "summary": "Rule examples 1/1.",
            "errors": ["content item references missing ability"],
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "passed_rule_package_verification_has_errors",
        "errors": ["content item references missing ability"],
    }
    assert workspace == {}


def test_record_rule_package_verification_report_rejects_invalid_status():
    tools = StageBuildLedgerTools()
    workspace = {}

    result = tools.record_rule_package_verification_report(
        {
            "draftId": "draft_rule_1",
            "status": "needs-review",
            "summary": "Verifier report was inconclusive.",
        },
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "invalid_rule_package_verification_status",
    }
    assert workspace == {}


def test_record_build_confirmation_errors_include_usage_hint():
    tools = StageBuildLedgerTools()

    missing_kind = tools.record_build_confirmation({}, {})
    assert missing_kind["ok"] is False
    assert missing_kind["reason"] == "missing_confirmation_kind"
    assert "kind" in missing_kind["hint"]
    assert "sourceEventIds" in missing_kind["hint"]

    missing_sources = tools.record_build_confirmation(
        {"kind": "scope_budget", "summary": "Scope accepted."},
        {},
    )
    assert missing_sources["ok"] is False
    assert missing_sources["reason"] == "missing_source_event_ids"
    assert "sourceEventIds" in missing_sources["hint"]


def test_record_build_confirmation_replaces_kind_and_drops_draft_version():
    tools = StageBuildLedgerTools()
    workspace = {}
    base = {
        "productType": "scenario",
        "category": "required",
        "kind": "difficulty-presets",
        "draftId": "draft-scenario",
    }

    tools.record_build_confirmation(
        {
            **base,
            "draftVersion": 15,
            "status": "confirmed",
            "summary": "Use standard difficulty presets.",
            "sourceEventIds": ["sev_confirm"],
        },
        workspace,
    )
    result = tools.record_build_confirmation(
        {
            **base,
            "draftVersion": 58,
            "status": "open",
            "summary": "Revisit difficulty presets.",
            "sourceEventIds": ["sev_reopen"],
        },
        workspace,
    )

    assert result["confirmationLedger"]["requiredConfirmations"] == [
        {
            "kind": "difficulty-presets",
            "status": "open",
            "summary": "Revisit difficulty presets.",
            "appliesToDraftId": "draft-scenario",
            "sourceEventIds": ["sev_reopen"],
        }
    ]
