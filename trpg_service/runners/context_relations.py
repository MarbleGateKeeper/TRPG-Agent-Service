from __future__ import annotations

from collections.abc import Sequence

from trpg_service.runners.context_budget import (
    RELATION_SUBGRAPH_TRUNCATED,
    RuntimeContextMemberDiagnostic,
    estimate_tokens,
)


def select_relation_subgraph(
    *,
    entity_relations,
    seed_ids,
    max_member_tokens: int,
    truncated_members: list[RuntimeContextMemberDiagnostic],
) -> dict:
    entities = entity_relations.get("entities") if isinstance(entity_relations, dict) else None
    relations = entity_relations.get("relations") if isinstance(entity_relations, dict) else None
    if not isinstance(entities, list) or not isinstance(relations, list):
        return {"entities": [], "relations": []}

    seeds = {seed for seed in seed_ids if isinstance(seed, str) and seed}
    selected_relations = [
        relation
        for relation in relations
        if isinstance(relation, dict)
        and (
            relation.get("from") in seeds
            or relation.get("to") in seeds
        )
    ]
    ordered_relations = _prioritize_relations(selected_relations)
    fitted_relations = _fit_relations_to_budget(
        entities,
        ordered_relations,
        max_member_tokens,
    )
    if len(fitted_relations) < len(ordered_relations):
        truncated_members.append(
            RuntimeContextMemberDiagnostic(
                member_id="run-state.entityRelations",
                reason=RELATION_SUBGRAPH_TRUNCATED,
                estimated_tokens=estimate_tokens(
                    _relation_subgraph_payload(entities, ordered_relations)
                ),
            )
        )
    return _relation_subgraph_payload(entities, fitted_relations)


def _prioritize_relations(relations: Sequence[dict]) -> list[dict]:
    return sorted(
        relations,
        key=lambda relation: (
            _relation_since_turn(relation),
            _relation_disposition_weight(relation),
        ),
        reverse=True,
    )


def _fit_relations_to_budget(
    entities: list,
    ordered_relations: Sequence[dict],
    max_member_tokens: int,
) -> list[dict]:
    fitted: list[dict] = []
    for relation in ordered_relations:
        candidate = [*fitted, relation]
        if estimate_tokens(_relation_subgraph_payload(entities, candidate)) <= max_member_tokens:
            fitted.append(relation)
    return fitted


def _relation_subgraph_payload(entities: list, relations: Sequence[dict]) -> dict:
    touched_ids = {
        endpoint
        for relation in relations
        for endpoint in (relation.get("from"), relation.get("to"))
        if isinstance(endpoint, str)
    }
    selected_entities = [
        entity
        for entity in entities
        if isinstance(entity, dict) and entity.get("id") in touched_ids
    ]
    return {"entities": selected_entities, "relations": list(relations)}


def _relation_since_turn(relation: dict) -> int:
    since_turn = relation.get("since_turn")
    return since_turn if isinstance(since_turn, int) and not isinstance(since_turn, bool) else -1


def _relation_disposition_weight(relation: dict) -> float:
    disposition = relation.get("disposition")
    if isinstance(disposition, bool) or not isinstance(disposition, int | float):
        return 0.0
    return abs(float(disposition))
