from datetime import timedelta

from tests.integration.test_platform_tables_api import NOW, _setup
from trpg_service.storage.evolution_proposals import EvolutionProposalStore


def _proposal(store, setup, channel, payload, *, table_id=None):
    return store.create(
        table_id=table_id or setup["table"].id,
        series_id=setup["series"].id,
        channel=channel,
        payload=payload,
        created_at=NOW,
    )


def _overlay_payload(title):
    return {
        "title": title,
        "summary": "A bounded addition to the chronicle.",
        "materials": [
            {
                "kind": "rumor",
                "name": "Gate Talk",
                "description": "Travelers repeat what happened at the gate.",
            }
        ],
    }


def _world_payload(title):
    return {
        "title": title,
        "summary": "The gate now changes regional travel.",
        "stateDelta": {"gate": "open"},
        "anchoredStack": ["UNTRUSTED"],
        "accumulatedOverlays": ["UNTRUSTED"],
    }


def test_author_proposal_api_filters_and_enforces_owner_and_decision_states(tmp_path):
    setup = _setup(tmp_path)
    store = EvolutionProposalStore(setup["app"].state.engine)
    archive_table = setup["app"].state.table_service.open_table(
        setup["host"].id,
        "81001",
        setup["scenario"].share_code,
        now=NOW + timedelta(minutes=1),
    )
    invalid_table = setup["app"].state.table_service.open_table(
        setup["host"].id,
        "81001",
        setup["scenario"].share_code,
        now=NOW + timedelta(minutes=2),
    )
    overlay = _proposal(
        store,
        setup,
        "overlay",
        _overlay_payload("Gate Echoes"),
    )
    world = _proposal(
        store,
        setup,
        "world",
        _world_payload("The Open Gate"),
    )
    archived_candidate = _proposal(
        store,
        setup,
        "overlay",
        _overlay_payload("Discarded Echo"),
        table_id=archive_table.id,
    )
    invalid_downgrade = _proposal(
        store,
        setup,
        "overlay",
        _overlay_payload("Not a World Change"),
        table_id=invalid_table.id,
    )

    by_series = setup["author_client"].get(
        "/platform/api/author/proposals",
        params={"seriesId": setup["series"].id},
    )
    by_scenario = setup["author_client"].get(
        "/platform/api/author/proposals",
        params={"scenarioId": setup["scenario"].id},
    )

    assert by_series.status_code == 200
    assert by_scenario.status_code == 200
    expected_ids = {
        overlay.id,
        world.id,
        archived_candidate.id,
        invalid_downgrade.id,
    }
    assert {item["id"] for item in by_series.json()["proposals"]} == expected_ids
    assert {item["id"] for item in by_scenario.json()["proposals"]} == expected_ids
    assert all(
        item["scenarioId"] == setup["scenario"].id
        for item in by_series.json()["proposals"]
    )
    assert {
        item["id"]: item["tableId"] for item in by_series.json()["proposals"]
    } == {
        overlay.id: setup["table"].id,
        world.id: setup["table"].id,
        archived_candidate.id: archive_table.id,
        invalid_downgrade.id: invalid_table.id,
    }

    hidden_list = setup["outsider_client"].get(
        "/platform/api/author/proposals",
        params={"seriesId": setup["series"].id},
    )
    hidden_decision = setup["outsider_client"].post(
        f"/platform/api/author/proposals/{overlay.id}/adopt"
    )
    assert hidden_list.status_code == 404
    assert hidden_decision.status_code == 404

    adopted = setup["author_client"].post(
        f"/platform/api/author/proposals/{overlay.id}/adopt"
    )
    replay = setup["author_client"].post(
        f"/platform/api/author/proposals/{overlay.id}/adopt"
    )
    downgraded = setup["author_client"].post(
        f"/platform/api/author/proposals/{world.id}/downgrade"
    )
    archived = setup["author_client"].post(
        f"/platform/api/author/proposals/{archived_candidate.id}/archive"
    )
    invalid = setup["author_client"].post(
        f"/platform/api/author/proposals/{invalid_downgrade.id}/downgrade"
    )

    assert adopted.status_code == 200
    assert adopted.json()["status"] == "adopted"
    assert adopted.json()["adoptedResourceType"] == "content_package_version"
    assert replay.status_code == 409
    assert replay.json() == {"detail": "proposal_already_decided"}
    assert downgraded.status_code == 200
    assert downgraded.json()["status"] == "downgraded"
    assert downgraded.json()["adoptedResourceType"] == "content_package_version"
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert archived.json()["adoptedResourceId"] is None
    assert invalid.status_code == 400
    assert invalid.json() == {"detail": "proposal_not_downgradable"}
