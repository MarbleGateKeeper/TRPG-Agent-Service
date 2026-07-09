from __future__ import annotations

from trpg_service.build_workbench.decision_agenda import (
    SCENARIO_DECISION_CATALOG,
    decision_agenda_projection,
    gate_crossing_warnings,
)
from trpg_service.stage_sessions.build_bundle_preseal import (
    REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS,
    REQUIRED_RULE_PACKAGE_CONFIRMATIONS,
    REQUIRED_SCENARIO_CONFIRMATIONS,
    SCENARIO_MILESTONE_KINDS,
)


def _confirmation(
    kind: str,
    *,
    draft_id: str | None = None,
    draft_version: int | None = None,
) -> dict:
    confirmation = {
        "kind": kind,
        "status": "confirmed",
        "summary": "ok",
        "sourceEventIds": ["sev_1"],
    }
    if draft_id is not None:
        confirmation["appliesToDraftId"] = draft_id
    if draft_version is not None:
        confirmation["appliesToDraftVersion"] = draft_version
    return confirmation


def _ws(
    ledger_milestones=(),
    required=(),
    overlay=None,
    *,
    draft_id: str | None = None,
    draft_version: int | None = None,
):
    ws = {
        "buildWorkspace": {
            "confirmationLedgers": {
                "scenario": {
                    "productType": "scenario",
                    "milestones": {
                        k: _confirmation(k, draft_id=draft_id, draft_version=draft_version)
                        for k in ledger_milestones
                    },
                    "requiredConfirmations": [
                        _confirmation(
                            k,
                            draft_id=draft_id,
                            draft_version=draft_version,
                        )
                        for k in required
                    ],
                }
            }
        }
    }
    if draft_id is not None:
        ws["draftVersions"] = [
            {
                "id": draft_id,
                "draftType": "scenario",
                "version": draft_version or 1,
                "content": {"meta": {"title": "test"}},
            }
        ]
    if overlay:
        ws["buildWorkspace"]["decisionAgendas"] = {"scenario": overlay}
    return ws


def _items(projection: dict) -> dict[str, dict]:
    return {item["kind"]: item for stage in projection["stages"] for item in stage["items"]}


def test_scenario_ledger_catalog_reuses_preseal_confirmation_kinds():
    catalog = {item["kind"]: item for item in SCENARIO_DECISION_CATALOG}
    expected = set(SCENARIO_MILESTONE_KINDS.values()) | set(
        REQUIRED_SCENARIO_CONFIRMATIONS
    )

    assert expected <= set(catalog)
    assert all(catalog[kind]["source"] == "ledger" for kind in expected)


def test_projection_seeds_full_scenario_catalog_without_any_storage():
    proj = decision_agenda_projection(_ws(), "scenario")
    kinds = [item["kind"] for stage in proj["stages"] for item in stage["items"]]

    assert "rules-track" in kinds and "background-packaging" in kinds
    assert "twist-consent" not in kinds
    assert "review-export" in kinds
    assert _items(proj)["review-export"]["status"] == "upcoming"


def test_ledger_kind_decided_is_derived_not_stored():
    proj = decision_agenda_projection(_ws(ledger_milestones=("scope-budget",)), "scenario")
    item = _items(proj)["scope-budget"]

    assert item["status"] == "decided"
    assert item["source"] == "ledger"


def test_milestone_projection_matches_preseal_stale_semantics():
    version_stale = _ws(
        ledger_milestones=("scope-budget",),
        draft_id="draft_scn_current",
        draft_version=1,
    )
    version_stale["draftVersions"][0]["version"] = 2

    assert (
        _items(decision_agenda_projection(version_stale, "scenario"))["scope-budget"][
            "status"
        ]
        == "decided"
    )

    draft_mismatch = _ws(
        ledger_milestones=("scope-budget",),
        draft_id="draft_scn_old",
        draft_version=2,
    )
    draft_mismatch["draftVersions"][0]["id"] = "draft_scn_current"

    assert (
        _items(decision_agenda_projection(draft_mismatch, "scenario"))["scope-budget"][
            "status"
        ]
        == "open"
    )


def test_required_projection_matches_preseal_stale_semantics():
    current = _ws(
        required=("difficulty-presets",),
        draft_id="draft_scn_current",
        draft_version=2,
    )
    assert (
        _items(decision_agenda_projection(current, "scenario"))["difficulty-presets"][
            "status"
        ]
        == "decided"
    )

    version_stale = _ws(
        required=("difficulty-presets",),
        draft_id="draft_scn_current",
        draft_version=1,
    )
    version_stale["draftVersions"][0]["version"] = 2
    assert (
        _items(decision_agenda_projection(version_stale, "scenario"))[
            "difficulty-presets"
        ]["status"]
        == "open"
    )


def test_overlay_statuses_and_progress_counts():
    overlay = {
        "rules-track": {"status": "proposed", "summary": "默认:轻规则自由叙事"},
        "generation-tier": {"status": "deferred", "summary": "作者稍后决定"},
    }
    proj = decision_agenda_projection(_ws(overlay=overlay), "scenario")
    rules = _items(proj)["rules-track"]

    assert rules["status"] == "proposed"
    assert "轻规则" in rules["summary"]
    assert proj["progress"]["decided"] == 0
    assert proj["progress"]["visible"] >= 15


def test_all_milestones_confirmed_opens_review_export_and_latent_twist():
    all_ms = (
        "scope-budget",
        "skeleton",
        "timeline",
        "beats-details",
        "player-packaging",
    )
    overlay = {"twist-consent": {"status": "proposed", "summary": "想埋 X 反转"}}
    proj = decision_agenda_projection(_ws(ledger_milestones=all_ms, overlay=overlay), "scenario")
    kinds = {item["kind"]: item["status"] for stage in proj["stages"] for item in stage["items"]}

    assert kinds["review-export"] == "open"
    assert kinds["twist-consent"] == "proposed"


def test_background_and_rule_package_catalogs_reuse_preseal_required_kinds():
    for ptype, required in (
        ("background-package", REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS),
        ("rule-package", REQUIRED_RULE_PACKAGE_CONFIRMATIONS),
    ):
        proj = decision_agenda_projection(_ws(), ptype)
        kinds = [item["kind"] for stage in proj["stages"] for item in stage["items"]]
        assert set(required) <= set(kinds)


def test_custom_overlay_kind_appears_with_declared_stage():
    overlay = {"my-extra": {"status": "open", "title": "临时议程项", "stage": "beats-details"}}
    proj = decision_agenda_projection(_ws(overlay=overlay), "scenario")
    stage = next(stage for stage in proj["stages"] if stage["stage"] == "beats-details")

    assert any(
        item["kind"] == "my-extra" and item["title"] == "临时议程项"
        for item in stage["items"]
    )


def test_gate_crossing_warns_on_later_stage_section_with_earlier_milestone_open():
    warnings = gate_crossing_warnings(
        _ws(ledger_milestones=("scope-budget",)),
        "scenario",
        ["beats"],
    )

    assert warnings
    assert warnings[0]["warning"] == "gate_crossing"
    assert warnings[0]["milestone"] == "skeleton"
    assert "skeleton" in warnings[0]["message"]


def test_gate_crossing_silent_for_custom_sections_and_decided_stages():
    all_ms = (
        "scope-budget",
        "skeleton",
        "timeline",
        "beats-details",
        "player-packaging",
    )

    assert gate_crossing_warnings(_ws(ledger_milestones=all_ms), "scenario", ["beats"]) == []
    assert gate_crossing_warnings(_ws(), "scenario", ["myCustomSection"]) == []
