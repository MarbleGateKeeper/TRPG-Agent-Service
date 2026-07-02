from trpg_service.runners.numeric_fallback import (
    SeedMaterial,
    is_numeric_fallback_expression,
    resolve_numeric,
)


def _material(**overrides) -> SeedMaterial:
    base = {
        "run_id": "run_123",
        "turn_seq": 7,
        "edit_path": "party[0].stats.hp",
        "nonce_index": 0,
    }
    base.update(overrides)
    return SeedMaterial(**base)


def test_resolve_numeric_is_deterministic_for_same_seed_material():
    first = resolve_numeric("2d6+1", _material())
    second = resolve_numeric("2d6+1", _material())

    assert first.result == second.result
    assert first.rolls == second.rolls
    assert first.seed == second.seed
    assert first.status == "fallback-resolved"


def test_resolve_numeric_result_within_expression_bounds():
    result = resolve_numeric("2d6+1", _material())

    assert 3 <= result.result <= 13
    assert len(result.rolls) == 2
    assert all(1 <= roll <= 6 for roll in result.rolls)


def test_resolve_numeric_varies_with_nonce_index():
    draws = {
        resolve_numeric("d20", _material(nonce_index=index)).result
        for index in range(8)
    }
    assert len(draws) > 1


def test_resolve_numeric_varies_with_turn_seq():
    first = resolve_numeric("d20", _material(turn_seq=1))
    second = resolve_numeric("d20", _material(turn_seq=2))
    # Independent draws: seeds differ, so the trace seed differs.
    assert first.seed != second.seed


def test_resolve_numeric_seed_trace_includes_nonce_suffix():
    result = resolve_numeric("d20", _material(nonce_index=3))

    assert result.seed.endswith(":3")
    assert result.to_trace()["seed"].endswith(":3")


def test_resolve_numeric_supports_uniform_expression():
    result = resolve_numeric("uniform(1,100)", _material())
    assert 1 <= result.result <= 100


def test_resolve_numeric_recorded_seed_replays_to_same_number():
    original = resolve_numeric("3d8", _material(nonce_index=2))
    replay = resolve_numeric("3d8", _material(nonce_index=2))
    assert original.seed == replay.seed
    assert original.result == replay.result
    assert original.rolls == replay.rolls


def test_resolve_numeric_rejects_unbounded_or_malformed_expression():
    result = resolve_numeric("1000d1000000", _material())
    assert result.status == "fallback-rejected"
    assert result.result is None

    bad = resolve_numeric("hp = whatever", _material())
    assert bad.status == "fallback-rejected"


def test_resolve_numeric_huge_dice_count_token_fails_closed():
    result = resolve_numeric(("9" * 5000) + "d6", _material())

    assert result.status == "fallback-rejected"
    assert result.result is None


def test_resolve_numeric_huge_dice_sides_token_fails_closed():
    result = resolve_numeric("1d" + ("9" * 5000), _material())

    assert result.status == "fallback-rejected"
    assert result.result is None


def test_resolve_numeric_huge_uniform_bound_token_fails_closed():
    result = resolve_numeric("uniform(1," + ("9" * 5000) + ")", _material())

    assert result.status == "fallback-rejected"
    assert result.result is None


def test_resolve_numeric_non_string_expression_fails_closed():
    result = resolve_numeric(123, _material())

    assert result.status == "fallback-rejected"
    assert result.result is None
    assert result.expression == ""


def test_resolve_numeric_dice_contract_boundaries():
    assert resolve_numeric("100d1000", _material()).status == "fallback-resolved"
    assert resolve_numeric("101d1000", _material()).status == "fallback-rejected"
    assert resolve_numeric("100d1001", _material()).status == "fallback-rejected"
    assert resolve_numeric("0d6", _material()).status == "fallback-rejected"
    assert resolve_numeric("d0", _material()).status == "fallback-rejected"
    assert resolve_numeric("uniform(10,1)", _material()).status == "fallback-rejected"


def test_is_numeric_fallback_expression_detects_dice_and_rng():
    assert is_numeric_fallback_expression("2d6+1") is True
    assert is_numeric_fallback_expression("d20") is True
    assert is_numeric_fallback_expression("uniform(1,100)") is True
    assert is_numeric_fallback_expression("the door creaks") is False


def test_numeric_fallback_trace_carries_no_private_material():
    result = resolve_numeric("2d6+1", _material())
    trace = result.to_trace()
    assert trace["status"] == "fallback-resolved"
    assert trace["editPath"] == "party[0].stats.hp"
    assert trace["expression"] == "2d6+1"
    assert trace["result"] == result.result
    assert trace["seed"].startswith("sha256:")
    assert trace["seedMaterial"] == {
        "runId": "run_123",
        "turnSeq": 7,
        "editPath": "party[0].stats.hp",
        "nonceIndex": 0,
    }
    assert trace["routingReason"] == "no_rule_package_governs_path"
