from tests.unit.test_run_state_patch_validation import (
    assert_result_contract,
    make_context,
    make_known_refs,
    make_run_state,
)
from trpg_service.runners.rule_routing import numeric_fallback_routing
from trpg_service.runners.run_state_validation import (
    RUN_STATE_PATCH_RELATION_DANGLING_REF,
    RUN_STATE_PATCH_RELATION_DISPOSITION_OUT_OF_RANGE,
    RUN_STATE_PATCH_RELATION_DUPLICATE_ID,
    RUN_STATE_PATCH_RELATION_INVALID_SHAPE,
    RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE,
    RUN_STATE_PATCH_RELATION_SINCE_TURN_REGRESSION,
    RUN_STATE_PATCH_RELATION_TYPE_NOT_ALLOWED,
    RunStateInvariantContext,
    RunStatePatchValidator,
)


def seeded_relation_state() -> dict:
    run_state = make_run_state()
    run_state["entityRelations"] = {
        "entities": [
            {"id": "faction.party", "type": "faction", "name": "The Party"},
            {"id": "npc.warden", "type": "npc", "name": "Warden Kessler"},
        ],
        "relations": [
            {
                "id": "rel.warden-party.trust",
                "from": "npc.warden",
                "to": "faction.party",
                "type": "disposition",
                "disposition": 40,
                "since_turn": 3,
            }
        ],
    }
    return run_state


def validate(run_state, patch):
    return RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )


def _numeric_trace(path, before, after):
    return [
        {
            "kind": "numeric",
            "path": path,
            "before": before,
            "after": after,
            "source": "check:deception:fail",
        }
    ]


def test_rejects_relation_with_unknown_type():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "entityRelations.relations",
                "value": {
                    "id": "rel.x",
                    "from": "npc.warden",
                    "to": "faction.party",
                    "type": "loves-secretly",
                    "since_turn": 4,
                },
            }
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert_result_contract(result)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_TYPE_NOT_ALLOWED in result.reasons


def test_rejects_malformed_entity_missing_required_keys():
    patch = {
        "edits": [
            {"op": "add", "path": "entityRelations.entities", "value": {"id": "npc.ghost"}}
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_INVALID_SHAPE in result.reasons


def test_rejects_duplicate_relation_id_after_apply():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "entityRelations.relations",
                "value": {
                    "id": "rel.warden-party.trust",
                    "from": "npc.warden",
                    "to": "faction.party",
                    "type": "ally",
                    "since_turn": 4,
                },
            }
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_DUPLICATE_ID in result.reasons


def test_rejects_relation_referencing_absent_entity():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "entityRelations.relations",
                "value": {
                    "id": "rel.new",
                    "from": "npc.warden",
                    "to": "npc.does-not-exist",
                    "type": "rival",
                    "since_turn": 5,
                },
            }
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_DANGLING_REF in result.reasons


def test_accepts_atomic_add_entity_then_relation():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "entityRelations.entities",
                "value": {"id": "npc.scout", "type": "npc", "name": "Scout"},
            },
            {
                "op": "add",
                "path": "entityRelations.relations",
                "value": {
                    "id": "rel.scout-party",
                    "from": "npc.scout",
                    "to": "faction.party",
                    "type": "knows",
                    "since_turn": 5,
                },
            },
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert_result_contract(result)
    assert result.ok is True
    assert result.accepted_patch == patch


def test_accepts_whole_relation_record_with_disposition_numeric_trace():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "entityRelations.relations",
                "value": {
                    "id": "rel.new-trust",
                    "from": "npc.warden",
                    "to": "faction.party",
                    "type": "disposition",
                    "disposition": 10,
                    "since_turn": 5,
                },
            }
        ],
        "ruleTrace": _numeric_trace("entityRelations.relations[1].disposition", None, 10),
    }
    result = validate(seeded_relation_state(), patch)
    assert_result_contract(result)
    assert result.ok is True


def test_rejects_whole_relation_record_disposition_without_numeric_trace():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "entityRelations.relations",
                "value": {
                    "id": "rel.new-trust",
                    "from": "npc.warden",
                    "to": "faction.party",
                    "type": "disposition",
                    "disposition": 10,
                    "since_turn": 5,
                },
            }
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert_result_contract(result)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE in result.reasons


def test_rejects_bulk_relation_set_with_untraced_disposition_delta():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "entityRelations.relations",
                "value": [
                    {
                        "id": "rel.warden-party.trust",
                        "from": "npc.warden",
                        "to": "faction.party",
                        "type": "disposition",
                        "disposition": 5,
                        "since_turn": 7,
                    },
                    {
                        "id": "rel.party-warden.debt",
                        "from": "faction.party",
                        "to": "npc.warden",
                        "type": "disposition",
                        "disposition": -50,
                        "since_turn": 7,
                    },
                ],
            }
        ],
        "ruleTrace": _numeric_trace("entityRelations.relations[0].disposition", 40, 5),
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE in result.reasons


def test_accepts_bulk_relation_set_with_trace_for_each_disposition_delta():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "entityRelations.relations",
                "value": [
                    {
                        "id": "rel.warden-party.trust",
                        "from": "npc.warden",
                        "to": "faction.party",
                        "type": "disposition",
                        "disposition": 5,
                        "since_turn": 7,
                    },
                    {
                        "id": "rel.party-warden.debt",
                        "from": "faction.party",
                        "to": "npc.warden",
                        "type": "disposition",
                        "disposition": -50,
                        "since_turn": 7,
                    },
                ],
            }
        ],
        "ruleTrace": [
            *_numeric_trace("entityRelations.relations[0].disposition", 40, 5),
            *_numeric_trace("entityRelations.relations[1].disposition", None, -50),
        ],
    }
    result = validate(seeded_relation_state(), patch)
    assert_result_contract(result)
    assert result.ok is True


def test_accepts_root_replacement_when_existing_disposition_is_unchanged():
    state = seeded_relation_state()
    patch = {"edits": [{"op": "set", "path": "entityRelations", "value": state["entityRelations"]}]}
    result = validate(state, patch)
    assert_result_contract(result)
    assert result.ok is True


def test_rejects_record_replacement_that_removes_existing_disposition_without_trace():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "entityRelations.relations[0]",
                "value": {
                    "id": "rel.warden-party.trust",
                    "from": "npc.warden",
                    "to": "faction.party",
                    "type": "disposition",
                    "since_turn": 3,
                },
            }
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE in result.reasons


def test_accepts_record_replacement_that_removes_existing_disposition_with_trace():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "entityRelations.relations[0]",
                "value": {
                    "id": "rel.warden-party.trust",
                    "from": "npc.warden",
                    "to": "faction.party",
                    "type": "disposition",
                    "since_turn": 3,
                },
            }
        ],
        "ruleTrace": _numeric_trace("entityRelations.relations[0].disposition", 40, None),
    }
    result = validate(seeded_relation_state(), patch)
    assert_result_contract(result)
    assert result.ok is True


def test_rejects_reusing_one_trace_for_two_disposition_deltas_on_same_path():
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": 5},
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": -20},
        ],
        "ruleTrace": _numeric_trace("entityRelations.relations[0].disposition", 40, 5),
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE in result.reasons


def test_accepts_two_disposition_deltas_on_same_path_with_matching_traces():
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": 5},
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": -20},
        ],
        "ruleTrace": [
            *_numeric_trace("entityRelations.relations[0].disposition", 40, 5),
            *_numeric_trace("entityRelations.relations[0].disposition", 5, -20),
        ],
    }
    result = validate(seeded_relation_state(), patch)
    assert_result_contract(result)
    assert result.ok is True


def test_rejects_relation_field_edit_that_creates_dangling_ref():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "entityRelations.relations[0].from",
                "value": "npc.missing",
            }
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_DANGLING_REF in result.reasons


def test_rejects_entity_collection_replacement_that_leaves_dangling_relation():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "entityRelations.entities",
                "value": [
                    {"id": "npc.warden", "type": "npc", "name": "Warden Kessler"},
                ],
            }
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_DANGLING_REF in result.reasons


def test_rejects_malformed_entity_relations_root_replacement():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "entityRelations",
                "value": {"entities": "bad", "relations": []},
            }
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_INVALID_SHAPE in result.reasons


def test_rejects_unknown_relation_numeric_field_in_actual_numeric_routing_pipeline():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "entityRelations.relations[0].unknownScore",
                "value": 99,
            }
        ]
    }
    routing = numeric_fallback_routing(patch, rule_abis=[])
    assert routing.derived_numeric_paths == ()

    result = RunStatePatchValidator().validate(
        run_state=seeded_relation_state(),
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            numeric_edit_paths=frozenset(routing.derived_numeric_paths),
        ),
    )
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_INVALID_SHAPE in result.reasons


def test_rejects_disposition_above_range():
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": 250}
        ],
        "ruleTrace": _numeric_trace("entityRelations.relations[0].disposition", 40, 250),
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_DISPOSITION_OUT_OF_RANGE in result.reasons


def test_accepts_disposition_boundary_values():
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": -100}
        ],
        "ruleTrace": _numeric_trace("entityRelations.relations[0].disposition", 40, -100),
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is True


def test_rejects_since_turn_regression():
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].since_turn", "value": 1}
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_SINCE_TURN_REGRESSION in result.reasons


def test_accepts_since_turn_equal_or_greater():
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].since_turn", "value": 7}
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is True


def test_rejects_disposition_change_without_numeric_trace():
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": 5}
        ]
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is False
    assert RUN_STATE_PATCH_RELATION_MISSING_NUMERIC_TRACE in result.reasons


def test_accepts_disposition_change_with_numeric_trace():
    patch = {
        "edits": [
            {"op": "set", "path": "entityRelations.relations[0].disposition", "value": 5}
        ],
        "ruleTrace": _numeric_trace("entityRelations.relations[0].disposition", 40, 5),
    }
    result = validate(seeded_relation_state(), patch)
    assert result.ok is True
