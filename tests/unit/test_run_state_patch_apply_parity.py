from copy import deepcopy

from tests.unit.test_entity_relations_validation import seeded_relation_state
from tests.unit.test_run_state_patch_validation import make_context, make_known_refs
from trpg_service.runners.run_state_patch import apply_run_state_patch
from trpg_service.runners.run_state_validation import RunStatePatchValidator


def _numeric_trace_for_disposition(before: int, after: int) -> list[dict]:
    return [
        {
            "kind": "numeric",
            "path": "entityRelations.relations[0].disposition",
            "before": before,
            "after": after,
            "source": "check:deception:fail",
        }
    ]


def test_relation_record_level_set_is_applied():
    state = seeded_relation_state()
    replacement = {
        "id": "rel.warden-party.trust",
        "from": "npc.warden",
        "to": "faction.party",
        "type": "disposition",
        "disposition": 55,
        "since_turn": 5,
    }
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0]", "value": replacement}
        ],
        "ruleTrace": _numeric_trace_for_disposition(40, 55),
    }
    validation = RunStatePatchValidator().validate(
        run_state=deepcopy(state),
        patch=patch,
        context=make_context(make_known_refs()),
    )
    assert validation.ok is True

    apply_run_state_patch(state, validation.accepted_patch, turn_seq=5)

    assert state["entityRelations"]["relations"][0]["disposition"] == 55
    assert state["entityRelations"]["relations"][0]["since_turn"] == 5


def test_validator_accepted_relation_edits_always_change_state():
    """Guard that accepted entityRelations edits affect the applied state."""
    state = seeded_relation_state()
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "entityRelations.entities",
                "value": {"id": "npc.smith", "type": "npc", "name": "Smith"},
            },
            {
                "op": "set",
                "path": "entityRelations.entities[0]",
                "value": {
                    "id": "faction.party",
                    "type": "faction",
                    "name": "The Company",
                },
            },
        ]
    }
    validation = RunStatePatchValidator().validate(
        run_state=deepcopy(state),
        patch=patch,
        context=make_context(make_known_refs()),
    )
    assert validation.ok is True

    apply_run_state_patch(state, validation.accepted_patch, turn_seq=4)

    entity_ids = [entity["id"] for entity in state["entityRelations"]["entities"]]
    assert "npc.smith" in entity_ids
    assert state["entityRelations"]["entities"][0]["name"] == "The Company"
