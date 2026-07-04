from copy import deepcopy

from trpg_service.runners.rule_routing import successful_rule_trace_paths
from trpg_service.runners.run_state_patch import apply_run_state_patch
from trpg_service.runners.run_state_validation import (
    MISSING_MANDATORY_RULE_CALL,
    MISSING_NUMERIC_RESOLUTION,
    RUN_STATE_PATCH_CLOCK_REGRESSION,
    RUN_STATE_PATCH_FORBIDDEN_PATH,
    RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,
    RUN_STATE_PATCH_INVALID_SHAPE,
    RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,
    RUN_STATE_PATCH_PROGRESS_REGRESSION,
    RUN_STATE_PATCH_UNKNOWN_REFERENCE,
    DefaultRangePolicy,
    RunStateInvariantContext,
    RunStatePatchValidator,
)


def make_run_state() -> dict:
    return {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {
            "basePins": [],
            "overlay": {"clocks": [{"id": "clock_door", "ticks": 2, "max": 6}]},
        },
        "position": {"scene": "scene_gate", "location": "gate"},
        "party": [
            {
                "id": "pc1",
                "stats": {"hp": 5},
                "resourceRanges": {"hp": {"min": 0, "max": 10}},
            }
        ],
        "sessionLog": [],
    }


def make_run_state_without_ranges() -> dict:
    run_state = make_run_state()
    run_state["party"][0].pop("resourceRanges", None)
    return run_state


def make_run_state_without_ranges_for_gold() -> dict:
    run_state = make_run_state_without_ranges()
    run_state["party"][0]["stats"]["gold"] = 10
    return run_state


def make_run_state_with_progress() -> dict:
    run_state = make_run_state()
    run_state["campaignProgress"] = {"act": 2, "milestone": "gate-opened"}
    return run_state


def make_known_refs() -> dict:
    return {
        "scenes": {"scene_gate", "scene_tower"},
        "locations": {"gate", "tower"},
        "contentExtensions": set(),
    }


def make_context(
    known_refs: dict,
    *,
    rule_controlled_paths: frozenset[str] = frozenset(),
    successful_rule_trace_paths: frozenset[str] = frozenset(),
) -> RunStateInvariantContext:
    return RunStateInvariantContext(
        known_scene_ids=frozenset(known_refs["scenes"]),
        known_location_ids=frozenset(known_refs["locations"]),
        rule_controlled_paths=rule_controlled_paths,
        successful_rule_trace_paths=successful_rule_trace_paths,
    )


def make_context_with_policy(known_refs: dict, policy: DefaultRangePolicy) -> RunStateInvariantContext:
    return RunStateInvariantContext(
        known_scene_ids=frozenset(known_refs["scenes"]),
        known_location_ids=frozenset(known_refs["locations"]),
        default_range_policy=policy,
    )


def assert_result_contract(result) -> None:
    assert isinstance(result.ok, bool)
    assert hasattr(result, "accepted_patch")
    assert isinstance(result.rejected_edits, tuple)
    assert isinstance(result.reasons, tuple)
    assert isinstance(result.audit_trace, tuple)
    assert isinstance(result.safe_visible_output_allowed, bool)


def test_invariant_context_preserves_positional_rule_trace_fields():
    context = RunStateInvariantContext(
        frozenset({"scene_gate"}),
        frozenset({"gate"}),
        frozenset({"party[0].stats.hp"}),
        frozenset(),
    )

    assert context.rule_controlled_paths == frozenset({"party[0].stats.hp"})
    assert isinstance(context.default_range_policy, DefaultRangePolicy)


def test_patch_validator_accepts_valid_position_and_overlay_edits():
    run_state = make_run_state()
    patch = {
        "edits": [
            {"op": "set", "path": "position.scene", "value": "scene_tower"},
            {"op": "set", "path": "position.location", "value": "tower"},
            {
                "op": "add",
                "path": "worldState.overlay.clocks",
                "value": {"id": "clock_alarm", "ticks": 1, "max": 4},
            },
        ],
        "ruleTrace": [{"status": "ok", "path": "worldState.overlay.clocks"}],
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.accepted_patch == patch
    assert result.accepted_patch is not patch
    assert result.rejected_edits == ()
    assert result.reasons == ()
    assert result.audit_trace
    assert all(isinstance(entry, dict) for entry in result.audit_trace)
    assert result.safe_visible_output_allowed is True

    result.accepted_patch["edits"][0]["value"] = "scene_gate"
    assert patch["edits"][0]["value"] == "scene_tower"


def test_patch_validator_rejects_forbidden_meta_and_session_paths():
    patch = {
        "edits": [
            {"op": "set", "path": "meta.schemaVersion", "value": "999"},
            {"op": "add", "path": "sessionLog", "value": {"text": "unsafe"}},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_FORBIDDEN_PATH,)
    assert result.safe_visible_output_allowed is True


def test_rejected_forbidden_path_keeps_visible_output_allowed():
    patch = {"edits": [{"op": "set", "path": "meta.schemaVersion", "value": "999"}]}
    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )
    assert result.ok is False
    assert result.reasons == (RUN_STATE_PATCH_FORBIDDEN_PATH,)
    # Forbidden-path is a schema-shaped rejection: v1 intent keeps narration safe.
    assert result.safe_visible_output_allowed is True


def test_patch_validator_rejects_malformed_patch_and_edit_shapes():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "worldState.overlay.weather",
                "value": float("nan"),
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_INVALID_SHAPE,)


def test_patch_validator_rejects_exact_roots_ignored_by_patch_applier():
    for path, value in (
        ("position", {"scene": "scene_tower", "location": "tower"}),
        ("worldState.overlay", {"weather": "rain"}),
        ("campaignProgress", {"milestone": "gate-opened"}),
        ("party", []),
    ):
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": value},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_FORBIDDEN_PATH,)


def test_patch_validator_allows_entity_relations_root_path():
    run_state = make_run_state()
    run_state["entityRelations"] = {
        "entities": [{"id": "faction.party", "type": "faction", "name": "The Party"}],
        "relations": [],
    }
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "entityRelations.entities",
                "value": {"id": "npc.warden", "type": "npc", "name": "Warden Kessler"},
            }
        ]
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert RUN_STATE_PATCH_FORBIDDEN_PATH not in result.reasons


def test_patch_validator_rejects_unknown_scene_reference():
    patch = {
        "edits": [
            {"op": "set", "path": "position.scene", "value": "scene_unknown"},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_UNKNOWN_REFERENCE,)


def test_rejected_unknown_reference_marks_visible_output_unsafe():
    patch = {"edits": [{"op": "set", "path": "position.scene", "value": "scene_unknown"}]}
    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )
    assert result.ok is False
    assert result.reasons == (RUN_STATE_PATCH_UNKNOWN_REFERENCE,)
    # Fabricated reference is a leak/safety-tainted class -> hold narration.
    assert result.safe_visible_output_allowed is False


def test_patch_validator_rejects_non_scalar_scene_reference_without_raising():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "position.scene",
                "value": {"id": "scene_unknown"},
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_UNKNOWN_REFERENCE,)


def test_patch_validator_rejects_nested_unknown_scene_and_location_references():
    for edit in (
        {
            "op": "set",
            "path": "pending",
            "value": [{"id": "pending1", "kind": "followup", "scene": "scene_unknown"}],
        },
        {
            "op": "set",
            "path": "worldState.overlay.events",
            "value": [{"details": {"sceneId": "scene_unknown"}}],
        },
        {
            "op": "set",
            "path": "worldState.overlay.events",
            "value": [{"details": [{"locationRef": "location_unknown"}]}],
        },
    ):
        patch = {"edits": [edit]}

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_UNKNOWN_REFERENCE,)


def test_patch_validator_rejects_clock_regression():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "worldState.overlay.clocks",
                "value": {"id": "clock_door", "ticks": 1, "max": 6},
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_CLOCK_REGRESSION,)


def test_patch_validator_rejects_indexed_clock_tick_regression():
    for path in (
        "worldState.overlay.clocks[0].ticks",
        "worldState.overlay.clocks.0.ticks",
    ):
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": 1},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_CLOCK_REGRESSION,)


def test_patch_validator_rejects_campaign_progress_regression():
    run_state = make_run_state_with_progress()
    patch = {"edits": [{"op": "set", "path": "campaignProgress.act", "value": 1}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_PROGRESS_REGRESSION,)


def test_patch_validator_rejects_campaign_progress_numeric_counter_type_change():
    run_state = make_run_state_with_progress()
    patch = {"edits": [{"op": "set", "path": "campaignProgress.act", "value": "done"}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_PROGRESS_REGRESSION,)


def test_patch_validator_accepts_non_decreasing_campaign_progress():
    run_state = make_run_state_with_progress()
    patch = {"edits": [{"op": "set", "path": "campaignProgress.act", "value": 3}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_patch_validator_accepts_non_numeric_progress_string_write():
    run_state = make_run_state_with_progress()
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "campaignProgress.milestone",
                "value": "tower-reached",
            }
        ]
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_patch_validator_rejects_existing_numeric_party_stat_type_change_without_range():
    run_state = make_run_state_without_ranges()
    patch = {"edits": [{"op": "set", "path": "party[0].stats.hp", "value": "dead"}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,)


def test_patch_validator_accepts_non_numeric_party_free_stat_string_update():
    run_state = make_run_state_without_ranges()
    run_state["party"][0]["stats"]["title"] = "delver"
    patch = {
        "edits": [{"op": "set", "path": "party[0].stats.title", "value": "warden"}]
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_patch_validator_rejects_party_resource_outside_declared_range():
    patch = {
        "edits": [
            {"op": "set", "path": "party[0].stats.hp", "value": 11},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,)


def test_patch_validator_applies_default_floor_when_no_authored_range():
    run_state = make_run_state_without_ranges()
    patch = {"edits": [{"op": "set", "path": "party[0].stats.hp", "value": -5}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,)


def test_patch_validator_accepts_default_floor_boundary_value():
    run_state = make_run_state_without_ranges()
    patch = {"edits": [{"op": "set", "path": "party[0].stats.hp", "value": 0}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_patch_validator_rejects_write_above_policy_ceiling():
    run_state = make_run_state_without_ranges()
    policy = DefaultRangePolicy(default_ceiling=100)
    patch = {"edits": [{"op": "set", "path": "party[0].stats.hp", "value": 101}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context_with_policy(make_known_refs(), policy),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.reasons == (RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,)


def test_patch_validator_accepts_large_write_under_floor_only_policy():
    run_state = make_run_state_without_ranges()
    patch = {"edits": [{"op": "set", "path": "party[0].stats.hp", "value": 999999}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_patch_validator_authored_range_overrides_default_floor():
    run_state = make_run_state()
    run_state["party"][0]["resourceRanges"] = {"hp": {"min": -20, "max": 10}}
    patch = {"edits": [{"op": "set", "path": "party[0].stats.hp", "value": -5}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_patch_validator_per_resource_default_ceiling_applies():
    run_state = make_run_state_without_ranges()
    policy = DefaultRangePolicy(per_resource=frozenset({("sanity", "max", 100)}))
    run_state["party"][0]["stats"]["sanity"] = 50
    patch = {"edits": [{"op": "set", "path": "party[0].stats.sanity", "value": 150}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context_with_policy(make_known_refs(), policy),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.reasons == (RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,)


def test_patch_validator_accepts_valid_party_leaf_and_stats_parent_edits():
    patch = {
        "edits": [
            {"op": "set", "path": "party[0].stats.hp", "value": 7},
            {"op": "set", "path": "party.0.stats", "value": {"hp": 8}},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.accepted_patch == patch
    assert result.rejected_edits == ()
    assert result.reasons == ()


def test_accepted_patch_keeps_visible_output_allowed():
    patch = {"edits": [{"op": "set", "path": "position.scene", "value": "scene_tower"}]}
    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )
    assert result.ok is True
    assert result.safe_visible_output_allowed is True


def test_patch_validator_rejects_whole_member_party_edits_ignored_by_patch_applier():
    for path in ("party[0]", "party.0"):
        patch = {
            "edits": [
                {
                    "op": "set",
                    "path": path,
                    "value": {
                        "id": "pc1",
                        "stats": {"hp": 11},
                        "resourceRanges": {"hp": {"min": 0, "max": 10}},
                    },
                },
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_FORBIDDEN_PATH,)


def test_patch_validator_rejects_party_stats_replacement_outside_declared_range():
    for path in ("party[0].stats", "party.0.stats"):
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": {"hp": 11}},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,)


def test_patch_validator_rejects_non_dict_party_stats_replacement_without_raising():
    for path in ("party.0.stats", "party[0].stats"):
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": "bad"},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,)


def test_patch_validator_rejects_phantom_indexed_party_edit():
    patch = {
        "edits": [
            {"op": "set", "path": "party[3].name", "value": "Ghost"},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_PARTY_RANGE_VIOLATION,)


def test_patch_validator_rejects_malformed_memory_shapes():
    patch = {
        "edits": [
            {"op": "set", "path": "pending", "value": {"id": "p1"}},
            {"op": "add", "path": "focusMemory", "value": "not-an-object"},
            {"op": "set", "path": "foreshadowState", "value": [{"id": "ok"}, "bad"]},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_rejects_foreshadow_record_missing_id():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "foreshadowState",
                "value": {"status": "planted"},
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_rejects_foreshadow_status_outside_enum():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "foreshadowState",
                "value": [{"id": "shadow1", "status": "queued"}],
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_accepts_root_add_well_formed_foreshadow_record():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "foreshadowState",
                "value": {"id": "shadow1", "status": "planted"},
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.accepted_patch == patch
    assert result.rejected_edits == ()
    assert result.reasons == ()

    run_state = make_run_state()
    apply_run_state_patch(run_state, result.accepted_patch)
    assert run_state["foreshadowState"] == [{"id": "shadow1", "status": "planted"}]


def test_patch_validator_accepts_well_formed_foreshadow_record():
    run_state = make_run_state()
    run_state["foreshadowState"] = [{"id": "shadow1", "status": "planted"}]
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "foreshadowState[0]",
                "value": {"id": "shadow1", "status": "revealed"},
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.accepted_patch == patch
    assert result.rejected_edits == ()
    assert result.reasons == ()

    apply_run_state_patch(run_state, result.accepted_patch)
    assert run_state["foreshadowState"] == [{"id": "shadow1", "status": "revealed"}]


def test_patch_validator_rejects_pending_record_missing_kind():
    run_state = make_run_state()
    run_state["pending"] = [{"id": "pending1", "kind": "followup"}]
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "pending[0]",
                "value": {"id": "pending1", "status": "open"},
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_rejects_root_add_pending_record_missing_kind():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "pending",
                "value": {"id": "pending1", "status": "open"},
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_rejects_root_add_pending_record_invalid_present_status():
    for status in (None, "queued"):
        patch = {
            "edits": [
                {
                    "op": "add",
                    "path": "pending",
                    "value": {"id": "pending1", "kind": "followup", "status": status},
                },
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_accepts_root_add_well_formed_pending_record():
    patch = {
        "edits": [
            {
                "op": "add",
                "path": "pending",
                "value": {"id": "pending1", "kind": "followup", "status": "open"},
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.accepted_patch == patch
    assert result.rejected_edits == ()
    assert result.reasons == ()

    run_state = make_run_state()
    apply_run_state_patch(run_state, result.accepted_patch)
    assert run_state["pending"] == [
        {"id": "pending1", "kind": "followup", "status": "open"}
    ]


def test_patch_validator_accepts_well_formed_pending_record():
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "pending",
                "value": [
                    {"id": "pending1", "kind": "followup", "status": "open"},
                    {"id": "pending2", "kind": "reminder"},
                ],
            },
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.accepted_patch == patch
    assert result.rejected_edits == ()
    assert result.reasons == ()


def test_patch_validator_rejects_pending_kind_child_edit_to_empty_string():
    run_state = make_run_state()
    run_state["pending"] = [{"id": "pending1", "kind": "followup", "status": "open"}]
    patch = {
        "edits": [
            {"op": "set", "path": "pending[0].kind", "value": ""},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_rejects_pending_status_child_edit_outside_enum():
    for status in ("queued", None):
        run_state = make_run_state()
        run_state["pending"] = [
            {"id": "pending1", "kind": "followup", "status": "open"}
        ]
        patch = {
            "edits": [
                {"op": "set", "path": "pending[0].status", "value": status},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=run_state,
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_rejects_foreshadow_status_child_edit_outside_enum():
    run_state = make_run_state()
    run_state["foreshadowState"] = [{"id": "shadow1", "status": "planted"}]
    patch = {
        "edits": [
            {"op": "set", "path": "foreshadowState[0].status", "value": "queued"},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (RUN_STATE_PATCH_INVALID_MEMORY_SHAPE,)


def test_patch_validator_accepts_valid_memory_invariant_child_edits():
    for root, path, existing, value in (
        (
            "pending",
            "pending[0].status",
            {"id": "pending1", "kind": "followup", "status": "open"},
            "resolved",
        ),
        (
            "pending",
            "pending.0.status",
            {"id": "pending1", "kind": "followup", "status": "open"},
            "cancelled",
        ),
        (
            "foreshadowState",
            "foreshadowState[0].status",
            {"id": "shadow1", "status": "planted"},
            "revealed",
        ),
        (
            "foreshadowState",
            "foreshadowState.0.status",
            {"id": "shadow1", "status": "planted"},
            "resolved",
        ),
    ):
        run_state = make_run_state()
        run_state[root] = [existing]
        patch = {"edits": [{"op": "set", "path": path, "value": value}]}

        result = RunStatePatchValidator().validate(
            run_state=run_state,
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is True
        assert result.accepted_patch == patch
        assert result.rejected_edits == ()
        assert result.reasons == ()


def test_patch_validator_rejects_non_indexed_memory_child_paths():
    for path in ("pending.foo", "focusMemory.foo", "foreshadowState.foo"):
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": "bar"},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_FORBIDDEN_PATH,)


def test_patch_validator_rejects_memory_paths_descending_through_scalar_fields():
    for root, path, existing in (
        ("pending", "pending[0].id.foo", {"id": "p1", "kind": "followup"}),
        ("pending", "pending.0.kind.foo", {"id": "p1", "kind": "followup"}),
        (
            "foreshadowState",
            "foreshadowState[0].status.foo",
            {"id": "shadow1", "status": "planted"},
        ),
    ):
        run_state = make_run_state()
        run_state[root] = [existing]
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": "bar"},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=run_state,
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_FORBIDDEN_PATH,)


def test_patch_validator_accepts_existing_indexed_memory_child_edits():
    for path in ("pending.0.note", "pending[0].note"):
        run_state = make_run_state()
        run_state["pending"] = [{"id": "p1", "kind": "followup"}]
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": "watch the gate"},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=run_state,
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is True
        assert result.accepted_patch == patch
        assert result.rejected_edits == ()
        assert result.reasons == ()


def test_patch_validator_rejects_missing_indexed_memory_child_edits():
    for run_state, path in (
        (make_run_state(), "pending.0.note"),
        ({**make_run_state(), "pending": []}, "pending[0].note"),
        ({**make_run_state(), "pending": {"id": "not-a-list"}}, "pending.0.note"),
    ):
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": "watch the gate"},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=run_state,
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_FORBIDDEN_PATH,)


def test_patch_validator_rejects_content_extension_child_paths():
    for path in ("contentExtensions.foo", "contentExtensions.0.foo"):
        patch = {
            "edits": [
                {"op": "set", "path": path, "value": "x"},
            ],
        }

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_FORBIDDEN_PATH,)


def test_patch_validator_accepts_content_extension_root_edits():
    for edit in (
        {
            "op": "add",
            "path": "contentExtensions",
            "value": {"id": "ext1", "type": "artifact"},
        },
        {
            "op": "set",
            "path": "contentExtensions",
            "value": [{"id": "ext1", "type": "artifact"}],
        },
    ):
        patch = {"edits": [edit]}

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is True
        assert result.accepted_patch == patch
        assert result.rejected_edits == ()
        assert result.reasons == ()


def test_patch_validator_rejects_malformed_content_extension_root_edits():
    for edit in (
        {"op": "add", "path": "contentExtensions", "value": "not-an-object"},
        {
            "op": "set",
            "path": "contentExtensions",
            "value": {"id": "ext1", "type": "artifact"},
        },
        {
            "op": "set",
            "path": "contentExtensions",
            "value": [{"id": "ext1"}, "not-an-object"],
        },
    ):
        patch = {"edits": [edit]}

        result = RunStatePatchValidator().validate(
            run_state=make_run_state(),
            patch=patch,
            context=make_context(make_known_refs()),
        )

        assert_result_contract(result)
        assert result.ok is False
        assert result.accepted_patch is None
        assert result.rejected_edits == tuple(patch["edits"])
        assert result.reasons == (RUN_STATE_PATCH_INVALID_SHAPE,)


def test_patch_validator_rejects_rule_controlled_edit_without_rule_trace():
    patch = {
        "edits": [
            {"op": "set", "path": "party.0.stats.hp", "value": 6},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(
            make_known_refs(),
            rule_controlled_paths=frozenset({"party.0.stats.hp"}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (MISSING_MANDATORY_RULE_CALL,)


def test_patch_validator_rejects_derived_numeric_edit_without_any_trace():
    run_state = make_run_state_without_ranges_for_gold()
    patch = {"edits": [{"op": "set", "path": "party[0].stats.gold", "value": 50}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            numeric_edit_paths=frozenset({"party[0].stats.gold"}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (MISSING_NUMERIC_RESOLUTION,)


def test_patch_validator_accepts_overlay_bookkeeping_numeric_edit_without_trace():
    run_state = make_run_state()
    patch = {
        "edits": [
            {
                "op": "set",
                "path": "worldState.overlay.threats",
                "value": [{"id": "threat_1", "level": 7}],
            }
        ]
    }

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            numeric_edit_paths=frozenset({"worldState.overlay.threats"}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_campaign_progress_numeric_edit_needs_no_trace():
    run_state = make_run_state()
    run_state["campaignProgress"] = {"act": 1}
    patch = {"edits": [{"op": "set", "path": "campaignProgress.act", "value": 2}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            numeric_edit_paths=frozenset({"campaignProgress.act"}),
        ),
    )

    assert_result_contract(result)
    assert MISSING_NUMERIC_RESOLUTION not in result.reasons


def test_party_stat_numeric_edit_still_requires_trace():
    patch = {"edits": [{"op": "set", "path": "party[0].stats.hp", "value": 7}]}

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            numeric_edit_paths=frozenset({"party[0].stats.hp"}),
        ),
    )

    assert_result_contract(result)
    assert MISSING_NUMERIC_RESOLUTION in result.reasons


def test_patch_validator_accepts_derived_numeric_edit_with_fallback_trace():
    run_state = make_run_state_without_ranges_for_gold()
    patch = {"edits": [{"op": "set", "path": "party[0].stats.gold", "value": 50}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            numeric_edit_paths=frozenset({"party[0].stats.gold"}),
            numeric_fallback_traces=frozenset({"party[0].stats.gold"}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_patch_validator_accepts_derived_numeric_edit_with_rule_trace():
    run_state = make_run_state_without_ranges_for_gold()
    patch = {"edits": [{"op": "set", "path": "party[0].stats.gold", "value": 50}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            numeric_edit_paths=frozenset({"party[0].stats.gold"}),
            successful_rule_trace_paths=frozenset({"party[0].stats.gold"}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert result.reasons == ()


def test_patch_validator_rule_governed_path_ignores_fallback_trace():
    run_state = make_run_state_without_ranges_for_gold()
    patch = {"edits": [{"op": "set", "path": "party[0].stats.gold", "value": 50}]}

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            rule_controlled_paths=frozenset({"party[0].stats.gold"}),
            numeric_edit_paths=frozenset({"party[0].stats.gold"}),
            numeric_fallback_traces=frozenset({"party[0].stats.gold"}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (MISSING_MANDATORY_RULE_CALL,)


def test_patch_validator_rejects_rule_controlled_edit_with_trace_only_tool_metadata():
    trace_only_tool_result = {
        "requestId": "req_rule",
        "tool": "resolve_rule",
        "status": "ok",
        "package": "risk-die",
        "result": {
            "trace": {
                "ruleRef": "risk-die.damage",
                "nested": {"controlledPath": "party.0.stats.hp"},
            },
        },
    }
    patch = {
        "edits": [
            {"op": "set", "path": "party.0.stats.hp", "value": 6},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(
            make_known_refs(),
            rule_controlled_paths=frozenset({"party.*.stats.hp"}),
            successful_rule_trace_paths=successful_rule_trace_paths(
                tool_results=[trace_only_tool_result]
            ),
        ),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (MISSING_MANDATORY_RULE_CALL,)


def test_patch_validator_rejects_wrong_package_rule_edit_trace_for_controlled_path():
    patch = {
        "edits": [
            {"op": "set", "path": "party.0.stats.hp", "value": 6},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=RunStateInvariantContext(
            known_scene_ids=frozenset(make_known_refs()["scenes"]),
            known_location_ids=frozenset(make_known_refs()["locations"]),
            rule_controlled_paths=frozenset({"party.*.stats.hp"}),
            successful_rule_trace_paths=frozenset({"party.0.stats.hp"}),
            rule_controlled_paths_by_package=frozenset(
                {("risk-die", "party.*.stats.hp")}
            ),
            successful_rule_edit_traces=frozenset({("other-die", "party.0.stats.hp")}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (MISSING_MANDATORY_RULE_CALL,)


def test_patch_validator_rejects_rule_controlled_parent_edit_without_rule_trace():
    patch = {
        "edits": [
            {"op": "set", "path": "party.0.stats", "value": {"hp": 6}},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(
            make_known_refs(),
            rule_controlled_paths=frozenset({"party.0.stats.hp"}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(patch["edits"])
    assert result.reasons == (MISSING_MANDATORY_RULE_CALL,)

    satisfied_result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=patch,
        context=make_context(
            make_known_refs(),
            rule_controlled_paths=frozenset({"party.0.stats.hp"}),
            successful_rule_trace_paths=frozenset({"party.0.stats.hp"}),
        ),
    )

    assert_result_contract(satisfied_result)
    assert satisfied_result.ok is True


def test_patch_validator_enforces_wildcard_rule_controlled_paths():
    leaf_patch = {
        "edits": [
            {"op": "set", "path": "party.0.stats.hp", "value": 6},
        ],
    }

    result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=leaf_patch,
        context=make_context(
            make_known_refs(),
            rule_controlled_paths=frozenset({"party.*.stats.hp"}),
        ),
    )

    assert_result_contract(result)
    assert result.ok is False
    assert result.accepted_patch is None
    assert result.rejected_edits == tuple(leaf_patch["edits"])
    assert result.reasons == (MISSING_MANDATORY_RULE_CALL,)

    satisfied_result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=leaf_patch,
        context=make_context(
            make_known_refs(),
            rule_controlled_paths=frozenset({"party.*.stats.hp"}),
            successful_rule_trace_paths=frozenset({"party.0.stats.hp"}),
        ),
    )

    assert_result_contract(satisfied_result)
    assert satisfied_result.ok is True

    parent_patch = {
        "edits": [
            {"op": "set", "path": "party.0.stats", "value": {"hp": 6}},
        ],
    }

    parent_result = RunStatePatchValidator().validate(
        run_state=make_run_state(),
        patch=parent_patch,
        context=make_context(
            make_known_refs(),
            rule_controlled_paths=frozenset({"party.*.stats.hp"}),
        ),
    )

    assert_result_contract(parent_result)
    assert parent_result.ok is False
    assert parent_result.accepted_patch is None
    assert parent_result.rejected_edits == tuple(parent_patch["edits"])
    assert parent_result.reasons == (MISSING_MANDATORY_RULE_CALL,)


def test_patch_validator_does_not_mutate_run_state():
    run_state = make_run_state()
    original_run_state = deepcopy(run_state)
    patch = {
        "edits": [
            {"op": "set", "path": "position.scene", "value": "scene_tower"},
            {"op": "set", "path": "party[0].stats.hp", "value": 7},
        ],
    }
    original_patch = deepcopy(patch)

    result = RunStatePatchValidator().validate(
        run_state=run_state,
        patch=patch,
        context=make_context(make_known_refs()),
    )

    assert_result_contract(result)
    assert result.ok is True
    assert run_state == original_run_state
    assert patch == original_patch
