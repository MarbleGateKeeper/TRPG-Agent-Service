from __future__ import annotations

from typing import Any

from trpg_service.build_workbench.workspace_view import latest_product_drafts
from trpg_service.stage_sessions.build_bundle_preseal import (
    BUILD_CONFIRMATION_DONE_STATUSES,
    REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS,
    REQUIRED_RULE_PACKAGE_CONFIRMATIONS,
    REQUIRED_SCENARIO_CONFIRMATIONS,
    SCENARIO_MILESTONE_KINDS,
    BuildPresealPolicy,
)

STORABLE_STATUSES = (
    "open",
    "proposed",
    "decided",
    "deferred",
    "not-applicable",
)

SCENARIO_STAGES = (
    ("foundations", "奠基"),
    ("scope", "规模"),
    ("skeleton", "骨架"),
    ("timeline", "时间线"),
    ("beats-details", "细节"),
    ("player-packaging", "玩家面"),
    ("factory", "出厂"),
)

_MILESTONE_SCOPE_BUDGET = SCENARIO_MILESTONE_KINDS["scope_budget"]
_MILESTONE_SKELETON = SCENARIO_MILESTONE_KINDS["diverse_skeleton"]
_MILESTONE_TIMELINE = SCENARIO_MILESTONE_KINDS["default_timeline"]
_MILESTONE_BEATS_DETAILS = SCENARIO_MILESTONE_KINDS["beats_details_sea"]
_MILESTONE_PLAYER_PACKAGING = SCENARIO_MILESTONE_KINDS["player_packaging"]

SCENARIO_DECISION_CATALOG = (
    {
        "kind": "intent-anchor",
        "stage": "foundations",
        "title": "意图锚确认",
        "prompt": "把对作者意图的理解与扩展复述给作者确认(含玩家扮谁、世界形而上、关键设定走向)",
        "source": "agenda",
    },
    {
        "kind": "content-mode",
        "stage": "foundations",
        "title": "内容模式",
        "prompt": "authored-scenario / authored-sandbox / toolkit-generator / hybrid",
        "source": "agenda",
    },
    {
        "kind": "player-count",
        "stage": "foundations",
        "title": "游玩人数",
        "prompt": "单人还是多人、人数范围",
        "source": "agenda",
    },
    {
        "kind": "rules-track",
        "stage": "foundations",
        "title": "规则两轨",
        "prompt": "自由叙事不挂规则集,还是挂规则包/自写规则",
        "source": "agenda",
    },
    {
        "kind": _MILESTONE_SCOPE_BUDGET,
        "stage": "scope",
        "title": "规模与预算",
        "source": "ledger",
        "category": "milestone",
    },
    {
        "kind": "generation-tier",
        "stage": "scope",
        "title": "快而糙/慢而精",
        "prompt": "生成深度与成本取舍(minimal/full)",
        "source": "agenda",
    },
    {
        "kind": _MILESTONE_SKELETON,
        "stage": "skeleton",
        "title": "骨架方向",
        "source": "ledger",
        "category": "milestone",
    },
    {
        "kind": _MILESTONE_TIMELINE,
        "stage": "timeline",
        "title": "默认时间线",
        "source": "ledger",
        "category": "milestone",
    },
    {
        "kind": "evolution-scope",
        "stage": "timeline",
        "title": "演化推理范围",
        "prompt": "哪些方面要做世界演化推理(余波、势力反应、人物命运等)",
        "source": "agenda",
    },
    {
        "kind": _MILESTONE_BEATS_DETAILS,
        "stage": "beats-details",
        "title": "节拍细节",
        "source": "ledger",
        "category": "milestone",
    },
    {
        "kind": "expansion-direction",
        "stage": "beats-details",
        "title": "扩充方向",
        "prompt": "细节加厚往哪些方向走(方向级候选上桌,微观兑现归 AI)",
        "source": "agenda",
    },
    {
        "kind": "background-packaging",
        "stage": "beats-details",
        "title": "背景是否拆包",
        "prompt": "世界设定拆成可复用背景包、内联保留,或不适用",
        "source": "agenda",
    },
    {
        "kind": _MILESTONE_PLAYER_PACKAGING,
        "stage": "player-packaging",
        "title": "玩家包装",
        "source": "ledger",
        "category": "milestone",
    },
    {
        "kind": REQUIRED_SCENARIO_CONFIRMATIONS[0],
        "stage": "player-packaging",
        "title": "难度预设",
        "source": "ledger",
        "category": "required",
    },
    {
        "kind": REQUIRED_SCENARIO_CONFIRMATIONS[1],
        "stage": "player-packaging",
        "title": "完整规则机制",
        "source": "ledger",
        "category": "required",
    },
    {
        "kind": "review-export",
        "stage": "factory",
        "title": "审阅稿导出",
        "prompt": "要不要导出完整审阅稿方便通读(默认不导出)",
        "source": "agenda",
        "opensWhen": "milestones-complete",
    },
    {
        "kind": "twist-consent",
        "stage": "beats-details",
        "title": "反转意图门",
        "prompt": "想埋反转须先征求作者同意",
        "source": "agenda",
        "latent": True,
    },
)

_PACKAGE_TITLES = {
    "background-package-scope": "背景包范围",
    "background-package-canon-contents": "背景包正典内容",
    "background-package-hard-constraints": "背景包硬性约束",
    "background-package-canon-fidelity": "背景包设定一致性",
    "rule-package-input-scope": "规则包输入范围",
    "rule-package-mechanics-full": "规则包完整机制",
    "rule-package-content-catalog-runtime-extensible": "规则包内容目录",
    "rule-package-worked-examples-coverage": "规则包示例覆盖",
    "rule-package-overrides-conflicts": "规则包覆盖与冲突",
}

BACKGROUND_PACKAGE_STAGES = tuple(
    (kind, _PACKAGE_TITLES[kind]) for kind in REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS
)
RULE_PACKAGE_STAGES = tuple(
    (kind, _PACKAGE_TITLES[kind]) for kind in REQUIRED_RULE_PACKAGE_CONFIRMATIONS
)
BACKGROUND_PACKAGE_DECISION_CATALOG = tuple(
    {
        "kind": kind,
        "stage": kind,
        "title": _PACKAGE_TITLES[kind],
        "source": "ledger",
        "category": "required",
    }
    for kind in REQUIRED_BACKGROUND_PACKAGE_CONFIRMATIONS
)
RULE_PACKAGE_DECISION_CATALOG = tuple(
    {
        "kind": kind,
        "stage": kind,
        "title": _PACKAGE_TITLES[kind],
        "source": "ledger",
        "category": "required",
    }
    for kind in REQUIRED_RULE_PACKAGE_CONFIRMATIONS
)

_STAGES_BY_PRODUCT = {
    "scenario": SCENARIO_STAGES,
    "background-package": BACKGROUND_PACKAGE_STAGES,
    "rule-package": RULE_PACKAGE_STAGES,
}
_CATALOG_BY_PRODUCT = {
    "scenario": SCENARIO_DECISION_CATALOG,
    "background-package": BACKGROUND_PACKAGE_DECISION_CATALOG,
    "rule-package": RULE_PACKAGE_DECISION_CATALOG,
}
_SCENARIO_LEGACY_MILESTONE_BY_KIND = {
    canonical: legacy for legacy, canonical in SCENARIO_MILESTONE_KINDS.items()
}
_POLICY = BuildPresealPolicy()

SECTION_STAGE_MAP = {
    "arc": "skeleton",
    "arcCandidates": "skeleton",
    "designPressures": "skeleton",
    "timeline": "timeline",
    "defaultTimeline": "timeline",
    "beats": "beats-details",
    "scenes": "beats-details",
    "nodeGraph": "beats-details",
    "sideThreads": "beats-details",
    "clues": "beats-details",
    "sea": "beats-details",
    "playerSetup": "player-packaging",
    "accessPoints": "player-packaging",
    "strongStart": "player-packaging",
    "statSchema": "player-packaging",
    "difficultyPresets": "player-packaging",
    "castingOptions": "player-packaging",
    "partySize": "player-packaging",
}

STAGE_MILESTONE_PRECONDITIONS = {
    "skeleton": (_MILESTONE_SCOPE_BUDGET,),
    "timeline": (_MILESTONE_SCOPE_BUDGET, _MILESTONE_SKELETON),
    "beats-details": (
        _MILESTONE_SCOPE_BUDGET,
        _MILESTONE_SKELETON,
        _MILESTONE_TIMELINE,
    ),
    "player-packaging": (
        _MILESTONE_SCOPE_BUDGET,
        _MILESTONE_SKELETON,
        _MILESTONE_TIMELINE,
        _MILESTONE_BEATS_DETAILS,
    ),
}


def decision_agenda_projection(workspace: dict, product_type: str) -> dict:
    workspace = workspace if isinstance(workspace, dict) else {}
    product_type = product_type if isinstance(product_type, str) and product_type else "scenario"
    stages = list(_STAGES_BY_PRODUCT.get(product_type, ()))
    catalog = list(_CATALOG_BY_PRODUCT.get(product_type, ()))
    overlay = _decision_agenda_overlay(workspace, product_type)
    catalog_by_kind = {_text(item.get("kind")): item for item in catalog}
    ledger = _POLICY.confirmation_ledger(workspace, product_type=product_type)
    draft = latest_product_drafts(workspace).get(product_type)

    stage_items: dict[str, list[dict]] = {stage_key: [] for stage_key, _ in stages}
    visible = 0
    decided = 0

    for item in catalog:
        projected = _project_catalog_item(
            item,
            overlay.get(item["kind"]),
            ledger=ledger,
            draft=draft,
            product_type=product_type,
        )
        if projected is None:
            continue
        stage = projected["stage"]
        if stage not in stage_items:
            stages.append((stage, _stage_title(stage)))
            stage_items[stage] = []
        stage_items[stage].append(projected)
        if projected["status"] != "upcoming":
            visible += 1
            if projected["status"] == "decided":
                decided += 1

    for kind, entry in overlay.items():
        if kind in catalog_by_kind:
            continue
        projected = _project_custom_item(kind, entry)
        if projected is None:
            continue
        stage = projected["stage"]
        if stage not in stage_items:
            stages.append((stage, _stage_title(stage)))
            stage_items[stage] = []
        stage_items[stage].append(projected)
        visible += 1
        if projected["status"] == "decided":
            decided += 1

    return {
        "productType": product_type,
        "stages": [
            {"stage": stage_key, "title": title, "items": stage_items[stage_key]}
            for stage_key, title in stages
            if stage_items.get(stage_key)
        ],
        "progress": {"decided": decided, "visible": visible},
    }


def decision_catalog_item(product_type: str, kind: str) -> dict | None:
    for item in _CATALOG_BY_PRODUCT.get(product_type, ()):
        if item.get("kind") == kind:
            return dict(item)
    return None


def is_ledger_decision_kind(product_type: str, kind: str) -> bool:
    item = decision_catalog_item(product_type, kind)
    return item is not None and item.get("source") == "ledger"


def gate_crossing_warnings(
    workspace: dict,
    product_type: str,
    top_level_sections: list[str],
) -> list[dict]:
    if product_type != "scenario":
        return []
    projection = decision_agenda_projection(workspace, product_type)
    items = {
        item["kind"]: item
        for stage in projection["stages"]
        for item in stage["items"]
        if isinstance(item.get("kind"), str)
    }
    warnings = []
    seen = set()
    for section in top_level_sections:
        if not isinstance(section, str):
            continue
        stage = SECTION_STAGE_MAP.get(section)
        if stage is None:
            continue
        for milestone in STAGE_MILESTONE_PRECONDITIONS.get(stage, ()):
            if items.get(milestone, {}).get("status") == "decided":
                continue
            key = (stage, milestone)
            if key in seen:
                continue
            seen.add(key)
            warnings.append(
                {
                    "warning": "gate_crossing",
                    "stage": stage,
                    "milestone": milestone,
                    "message": (
                        f"sections for stage '{stage}' were written while "
                        f"earlier milestone '{milestone}' is not confirmed - "
                        "stop and put that decision to the author first"
                    ),
                }
            )
    return warnings


def _project_catalog_item(
    item: dict,
    overlay_entry: dict | None,
    *,
    ledger: dict | None,
    draft: dict | None,
    product_type: str,
) -> dict | None:
    if item.get("latent") and overlay_entry is None:
        return None
    base = _base_item(item)
    if item.get("opensWhen") == "milestones-complete" and not _scenario_milestones_decided(
        ledger,
        draft,
    ):
        base["status"] = "upcoming"
        return base

    confirmation = _ledger_confirmation(item, ledger, product_type)
    if item.get("source") == "ledger" and _valid_confirmation_for_item(
        item,
        confirmation,
        draft,
    ):
        base["status"] = "decided"
        _copy_confirmation_fields(base, confirmation)
        return base

    status = _overlay_status(overlay_entry)
    if item.get("source") == "ledger" and status == "decided":
        status = None
    base["status"] = status or "open"
    if overlay_entry is not None:
        _copy_overlay_fields(base, overlay_entry)
    return base


def _project_custom_item(kind: str, entry: dict) -> dict | None:
    if not isinstance(entry, dict):
        return None
    stage = _text(entry.get("stage")) or "custom"
    status = _overlay_status(entry) or "open"
    title = _text(entry.get("title")) or kind
    projected = {
        "kind": kind,
        "stage": stage,
        "title": title,
        "status": status,
        "source": "agenda",
    }
    _copy_overlay_fields(projected, entry)
    return projected


def _base_item(item: dict) -> dict:
    projected = {
        "kind": item["kind"],
        "stage": item["stage"],
        "title": item["title"],
        "status": "open",
        "source": item["source"],
    }
    prompt = _text(item.get("prompt"))
    if prompt is not None:
        projected["prompt"] = prompt
    return projected


def _scenario_milestones_decided(ledger: dict | None, draft: dict | None) -> bool:
    if not isinstance(ledger, dict):
        return False
    for canonical in SCENARIO_MILESTONE_KINDS.values():
        item = {"kind": canonical, "category": "milestone"}
        confirmation = _ledger_confirmation(item, ledger, "scenario")
        if not _valid_confirmation_for_item(item, confirmation, draft):
            return False
    return True


def _ledger_confirmation(item: dict, ledger: dict | None, product_type: str) -> dict | None:
    if not isinstance(ledger, dict):
        return None
    kind = _text(item.get("kind"))
    if kind is None:
        return None
    category = item.get("category")
    if product_type == "scenario" and category == "milestone":
        milestones = ledger.get("milestones")
        if not isinstance(milestones, dict):
            return None
        legacy = _SCENARIO_LEGACY_MILESTONE_BY_KIND.get(kind)
        for key in (kind, legacy):
            if isinstance(key, str) and isinstance(milestones.get(key), dict):
                return milestones[key]
        return None
    if category == "required":
        required = ledger.get("requiredConfirmations")
        if not isinstance(required, list):
            return None
        for entry in required:
            if isinstance(entry, dict) and entry.get("kind") == kind:
                return entry
    return None


def _valid_confirmation_for_item(
    item: dict,
    confirmation: dict | None,
    draft: dict | None,
) -> bool:
    if not isinstance(confirmation, dict):
        return False
    if not isinstance(draft, dict):
        return _valid_confirmation_without_draft(confirmation)
    draft_version = None if item.get("category") == "milestone" else draft.get("version")
    return _POLICY.valid_build_confirmation(
        confirmation,
        draft_id=draft.get("id"),
        draft_version=draft_version,
    )


def _valid_confirmation_without_draft(confirmation: dict) -> bool:
    status = _normalized_status(confirmation.get("status"))
    return (
        status in BUILD_CONFIRMATION_DONE_STATUSES
        and _text(confirmation.get("summary")) is not None
        and bool(_string_list(confirmation.get("sourceEventIds")))
    )


def _decision_agenda_overlay(workspace: dict, product_type: str) -> dict[str, dict]:
    build_workspace = workspace.get("buildWorkspace")
    if not isinstance(build_workspace, dict):
        return {}
    agendas = build_workspace.get("decisionAgendas")
    if not isinstance(agendas, dict):
        return {}
    overlay = agendas.get(product_type)
    if not isinstance(overlay, dict):
        return {}
    return {
        key: value
        for key, value in overlay.items()
        if isinstance(key, str) and key.strip() and isinstance(value, dict)
    }


def _copy_confirmation_fields(projected: dict, confirmation: dict) -> None:
    summary = _text(confirmation.get("summary"))
    if summary is not None:
        projected["summary"] = summary
    source_event_ids = _string_list(confirmation.get("sourceEventIds"))
    if source_event_ids:
        projected["sourceEventIds"] = source_event_ids


def _copy_overlay_fields(projected: dict, entry: dict) -> None:
    for key in ("summary", "updatedAt"):
        value = _text(entry.get(key))
        if value is not None:
            projected[key] = value
    source_event_ids = _string_list(entry.get("sourceEventIds"))
    if source_event_ids:
        projected["sourceEventIds"] = source_event_ids


def _overlay_status(entry: dict | None) -> str | None:
    if not isinstance(entry, dict):
        return None
    status = _text(entry.get("status"))
    if status in STORABLE_STATUSES:
        return status
    return None


def _stage_title(stage: str) -> str:
    for stages in _STAGES_BY_PRODUCT.values():
        for stage_key, title in stages:
            if stage_key == stage:
                return title
    return "补充"


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _normalized_status(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().casefold()
    return value or None
