import json

import pytest
from jsonschema import Draft202012Validator

from trpg_service.engine import validate as engine_validate
from trpg_service.engine.validate import lint_scenario
from trpg_service.engine_bridge.validate import ValidationBridge

STRUCTURED_MODES = [
    "authored-scenario",
    "authored-sandbox",
    "hybrid",
    None,
]
FLEXIBLE_MODES = ["freeform", "toolkit-generator"]


def _meta(content_mode: str | None = "freeform", *, source: str = "request") -> dict:
    meta = {
        "scenarioId": "u7-flexible-scenario",
        "schemaVersion": "0.1",
        "source": source,
        "intendedExperience": "open-ended exploration",
        "experienceProfile": {
            "anchor": "Discover what matters through play.",
            "axes": [{"axis": "exploration", "role": "dominant"}],
        },
        "scope": {
            "targetScale": "one-shot",
            "primaryCurrency": "nodes",
            "contentBudget": {},
        },
    }
    if content_mode is not None:
        meta["contentMode"] = content_mode
    return meta


def _minimal_flexible_scenario(
    content_mode: str = "freeform",
    *,
    source: str = "request",
) -> dict:
    return {
        "meta": _meta(content_mode, source=source),
        "hardConstraints": ["Respect the table's declared boundaries."],
        "playerSetup": {
            "briefSpoilerFree": "Build the world together and follow what interests the table.",
        },
        "freeformContent": {
            "prose": ["No fixed scene graph is needed."],
            "arbitrary": {"shape": True},
        },
    }


def _validate(tmp_path, scenario: dict, *, name: str = "scenario"):
    target = tmp_path / f"{name}.scn.json"
    target.write_text(json.dumps(scenario, ensure_ascii=False), encoding="utf-8")
    return ValidationBridge().validate(target)


@pytest.mark.parametrize("content_mode", FLEXIBLE_MODES)
def test_flexible_modes_accept_minimal_structural_scenario_through_real_bridge(
    tmp_path,
    content_mode,
):
    scenario = _minimal_flexible_scenario(content_mode)
    scenario["meta"]["endingPosture"] = "open"

    result = _validate(tmp_path, scenario, name=content_mode)

    assert result.ok is True, result.stdout
    assert "arc" not in scenario
    assert "defaultTimeline" not in scenario
    assert "endingConditions" not in scenario


@pytest.mark.parametrize("content_mode", STRUCTURED_MODES)
def test_structured_and_omitted_modes_keep_existing_five_root_requirements(
    tmp_path,
    content_mode,
):
    scenario = _minimal_flexible_scenario()
    scenario["meta"] = _meta(content_mode)

    result = _validate(tmp_path, scenario, name=f"structured-{content_mode}")

    assert result.ok is False
    assert "'arc' is a required property" in result.stdout
    assert "'defaultTimeline' is a required property" in result.stdout
    assert "'endingConditions' is a required property" in result.stdout


@pytest.mark.parametrize("content_mode", STRUCTURED_MODES)
def test_structured_modes_reject_freeform_content_body(content_mode):
    scenario = {
        "meta": _meta(content_mode),
        "hardConstraints": ["Respect the table's declared boundaries."],
        "arc": {"throughline": "Follow the authored throughline."},
        "defaultTimeline": [],
        "endingConditions": [],
        "freeformContent": {"prose": ["Must not ride along on structured modes."]},
    }
    schema = json.loads(
        (engine_validate.SCHEMAS_DIR / "scenario.schema.json").read_text(
            encoding="utf-8"
        )
    )
    validator = Draft202012Validator(
        schema,
        registry=engine_validate._load_registry(),
    )

    errors = sorted(validator.iter_errors(scenario), key=lambda error: list(error.path))

    assert [
        (list(error.path), error.validator)
        for error in errors
    ] == [(["freeformContent"], "not")]


@pytest.mark.parametrize("content_mode", STRUCTURED_MODES)
def test_structured_schema_alone_requires_nonempty_casting_options(content_mode):
    scenario = _minimal_flexible_scenario()
    scenario["meta"] = _meta(content_mode)
    scenario["arc"] = {"throughline": "Follow the authored throughline."}
    scenario["defaultTimeline"] = []
    scenario["endingConditions"] = []
    scenario["playerSetup"]["castingOptions"] = []
    scenario.pop("freeformContent")
    schema = json.loads(
        (engine_validate.SCHEMAS_DIR / "scenario.schema.json").read_text(
            encoding="utf-8"
        )
    )
    validator = Draft202012Validator(
        schema,
        registry=engine_validate._load_registry(),
    )

    errors = sorted(validator.iter_errors(scenario), key=lambda error: list(error.path))

    assert [
        (list(error.path), error.validator)
        for error in errors
    ] == [(["playerSetup", "castingOptions"], "minItems")]


@pytest.mark.parametrize(
    ("malformed_meta", "case_name"),
    [
        (None, "null"),
        ("not-an-object", "string"),
        ([], "array"),
    ],
)
def test_malformed_meta_cannot_vacuously_select_flexible_branch(
    tmp_path,
    malformed_meta,
    case_name,
):
    scenario = _minimal_flexible_scenario()
    scenario["meta"] = malformed_meta

    result = _validate(tmp_path, scenario, name=f"malformed-meta-{case_name}")

    assert result.ok is False
    assert "is not of type 'object'" in result.stdout
    assert "'arc' is a required property" in result.stdout
    assert "'defaultTimeline' is a required property" in result.stdout
    assert "'endingConditions' is a required property" in result.stdout


@pytest.mark.parametrize("content_mode", FLEXIBLE_MODES)
@pytest.mark.parametrize("hard_constraints", [None, {"constraint": "not-an-array"}])
def test_flexible_modes_reject_missing_or_malformed_hard_constraints(
    tmp_path,
    content_mode,
    hard_constraints,
):
    scenario = _minimal_flexible_scenario(content_mode)
    if hard_constraints is None:
        scenario.pop("hardConstraints")
    else:
        scenario["hardConstraints"] = hard_constraints

    result = _validate(tmp_path, scenario, name=f"constraints-{content_mode}")

    assert result.ok is False
    assert "hardConstraints" in result.stdout


@pytest.mark.parametrize("content_mode", FLEXIBLE_MODES)
@pytest.mark.parametrize("brief", [None, "", " \t\n"])
def test_flexible_modes_reject_missing_or_blank_player_brief(
    tmp_path,
    content_mode,
    brief,
):
    scenario = _minimal_flexible_scenario(content_mode)
    if brief is None:
        scenario["playerSetup"].pop("briefSpoilerFree")
    else:
        scenario["playerSetup"]["briefSpoilerFree"] = brief

    result = _validate(tmp_path, scenario, name=f"brief-{content_mode}")

    assert result.ok is False
    assert "briefSpoilerFree" in result.stdout


@pytest.mark.parametrize("content_mode", FLEXIBLE_MODES)
def test_flexible_modes_allow_explicitly_empty_casting_options(tmp_path, content_mode):
    scenario = _minimal_flexible_scenario(content_mode)
    scenario["playerSetup"]["castingOptions"] = []

    result = _validate(tmp_path, scenario, name=f"empty-casting-{content_mode}")

    assert result.ok is True, result.stdout
    errors, _warnings = lint_scenario(scenario)
    assert not any("castingOptions 为空" in error for error in errors)


def test_schema_rejects_invalid_ending_posture(tmp_path):
    scenario = _minimal_flexible_scenario()
    scenario["meta"]["endingPosture"] = "closed"

    result = _validate(tmp_path, scenario, name="invalid-ending-posture")

    assert result.ok is False
    assert "endingPosture" in result.stdout


def test_schema_keeps_rejecting_undeclared_top_level_keys(tmp_path):
    scenario = _minimal_flexible_scenario()
    scenario["undeclaredFlexibleEscapeHatch"] = True

    result = _validate(tmp_path, scenario, name="undeclared-root-key")

    assert result.ok is False
    assert "Additional properties are not allowed" in result.stdout
    assert "undeclaredFlexibleEscapeHatch" in result.stdout


def test_continue_source_still_requires_continuation_for_flexible_mode(tmp_path):
    scenario = _minimal_flexible_scenario(source="continue")

    result = _validate(tmp_path, scenario, name="continue-without-continuation")

    assert result.ok is False
    assert "'continuation' is a required property" in result.stdout


def _lint_taxonomy_scenario(content_mode: str | None) -> dict:
    meta = {"conflictOrientation": "PvP"}
    if content_mode is not None:
        meta["contentMode"] = content_mode
    return {
        "meta": meta,
        "experienceProfile": {
            "axes": [
                {
                    "axis": "investigation mystery",
                    "value": "dense clues",
                    "role": "dominant",
                }
            ]
        },
        "sea": {
            "entities": [
                {
                    "id": "sea-contradiction",
                    "summary": "承载反转的闲笔",
                    "coreFacts": [
                        {
                            "content": "A forced but unrecruitable detail.",
                            "recruitable": False,
                            "salience": "always",
                        }
                    ],
                }
            ]
        },
        "defaultTimeline": [
            {"rippleStatus": [{"status": "fired"}]},
        ],
        "nodeGraph": {
            "nodes": [
                {
                    "id": "thin-site",
                    "siteContentMode": "skeleton-stub",
                    "clues": [{"conclusionKey": "truth"}],
                }
            ]
        },
        "competitive": {"hiddenRoleDesign": {"generation": "deal cards"}},
        "playerSetup": {
            "briefSpoilerFree": "Investigate together.",
            "partySize": {
                "max": 3,
                "supportsSolo": False,
                "supportsMulti": True,
            },
            "castingOptions": [
                {
                    "id": "investigator",
                    "kind": "self-build",
                    "entryRefs": ["missing-entry"],
                    "strongStartRef": "missing-start",
                }
            ],
        },
        "accessPoints": [
            {"id": "entry", "appliesToCasting": ["missing-casting"]},
        ],
        "strongStart": [
            {"id": "start", "appliesToCasting": ["missing-casting"]},
        ],
    }


@pytest.mark.parametrize("content_mode", FLEXIBLE_MODES)
def test_flexible_lint_preserves_only_safety_error_and_downgrades_references(
    content_mode,
):
    errors, warnings = lint_scenario(_lint_taxonomy_scenario(content_mode))

    assert len(errors) == 1
    assert errors[0].startswith("[海·矛盾]")
    assert sum("[玩家面·引用]" in warning for warning in warnings) == 4
    assert any("entryRef 'missing-entry'" in warning for warning in warnings)
    assert any("strongStartRef 'missing-start'" in warning for warning in warnings)
    assert any("accessPoint 'entry'" in warning for warning in warnings)
    assert any("strongStart 'start'" in warning for warning in warnings)

    retained_warning_prefixes = [
        "[海被写成剧情]",
        "[密度读数]",
        "[密度诊断]",
        "[哑火配额]",
        "[数值]",
    ]
    for prefix in retained_warning_prefixes:
        assert any(warning.startswith(prefix) for warning in warnings), prefix

    exempt_fragments = [
        "[PVP]",
        "[三线索]",
        "缺硬性要求",
        "[多人]",
    ]
    for fragment in exempt_fragments:
        assert not any(fragment in item for item in [*errors, *warnings]), fragment


@pytest.mark.parametrize("content_mode", STRUCTURED_MODES)
def test_structured_lint_taxonomy_and_messages_remain_unchanged(content_mode):
    errors, warnings = lint_scenario(_lint_taxonomy_scenario(content_mode))

    expected_errors = [
        "[PVP] conflictOrientation=PvP 但 competitive.winConditions 缺——PvP 本须定胜负条件(区别于世界结局 endingMatrix)。",
        "[三线索] 结论 'truth' 只有 1 条线索指向(<3)——单点卡死风险(三线索律)。",
        "[玩家面] 自建/原型选项 'investigator' 缺硬性要求(hardRequirements)——自建必须有硬性约束(Requirement A)。",
        "[玩家面·引用] 选角 'investigator' 的 entryRef 'missing-entry' 不在 accessPoints。",
        "[玩家面·引用] 选角 'investigator' 的 strongStartRef 'missing-start' 不在 strongStart。",
        "[玩家面·引用] accessPoint 'entry' 的 appliesToCasting 'missing-casting' 不在 castingOptions。",
        "[玩家面·引用] strongStart 'start' 的 appliesToCasting 'missing-casting' 不在 castingOptions。",
    ]
    for message in expected_errors:
        assert message in errors
    expected_warnings = [
        "[PVP] conflictOrientation=PvP 但无 competitive.playerBalance(玩家间平衡设计·作者自定)——确认对抗设计在场。",
        "[PVP] 有 competitive.hiddenRoleDesign 但 castingOptions 无 secretObjective——隐藏目标须能私密分发到座位(接座位地基 L3)。",
        "[多人] 支持多人(max=3)但选角选项<2 且无 sideThread.spotlightFor——确认多人聚光灯够分。",
    ]
    for message in expected_warnings:
        assert message in warnings


@pytest.mark.parametrize("content_mode", FLEXIBLE_MODES)
@pytest.mark.parametrize("brief", [None, "", " \t"])
def test_direct_flexible_lint_requires_nonblank_player_brief(content_mode, brief):
    scenario = _minimal_flexible_scenario(content_mode)
    if brief is None:
        scenario["playerSetup"].pop("briefSpoilerFree")
    else:
        scenario["playerSetup"]["briefSpoilerFree"] = brief

    errors, _warnings = lint_scenario(scenario)

    assert (
        f"[玩家面] contentMode={content_mode} 要求 "
        "playerSetup.briefSpoilerFree 非空白。"
    ) in errors


@pytest.mark.parametrize("content_mode", FLEXIBLE_MODES)
def test_flexible_lint_emits_no_dangling_reference_warning_when_omitted(content_mode):
    scenario = _minimal_flexible_scenario(content_mode)
    scenario["playerSetup"]["castingOptions"] = [
        {"id": "wanderer", "kind": "pregen"},
    ]

    _errors, warnings = lint_scenario(scenario)

    assert not any("[玩家面·引用]" in warning for warning in warnings)


@pytest.mark.parametrize("content_mode", FLEXIBLE_MODES)
def test_flexible_lint_exempts_party_size_declaration(content_mode):
    scenario = _minimal_flexible_scenario(content_mode)
    scenario["playerSetup"]["partySize"] = {
        "supportsSolo": False,
        "supportsMulti": False,
    }

    errors, _warnings = lint_scenario(scenario)

    assert not any("playerSetup.partySize" in error for error in errors)


@pytest.mark.parametrize("content_mode", STRUCTURED_MODES)
def test_structured_lint_keeps_party_size_error(content_mode):
    scenario = _minimal_flexible_scenario()
    scenario["meta"] = _meta(content_mode)
    scenario["playerSetup"]["partySize"] = {
        "supportsSolo": False,
        "supportsMulti": False,
    }

    errors, _warnings = lint_scenario(scenario)

    assert (
        "[玩家面] playerSetup.partySize 未对单人/多人表态"
        "(supportsSolo/supportsMulti 至少一为真)。"
    ) in errors
