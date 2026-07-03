from trpg_service.runners.runtime_context import (
    RELATION_SUBGRAPH_TRUNCATED,
    select_relation_subgraph,
)


def graph():
    return {
        "entities": [
            {"id": "faction.party", "type": "faction", "name": "Party"},
            {"id": "npc.warden", "type": "npc", "name": "Warden"},
            {"id": "npc.baker", "type": "npc", "name": "Baker"},
            {"id": "pc.lin", "type": "pc", "name": "Lin", "attrs": {"seatId": "s1"}},
        ],
        "relations": [
            {
                "id": "rel.warden-party",
                "from": "npc.warden",
                "to": "faction.party",
                "type": "disposition",
                "disposition": 40,
                "since_turn": 3,
            },
            {
                "id": "rel.baker-market",
                "from": "npc.baker",
                "to": "location.market",
                "type": "located_at",
                "since_turn": 1,
            },
        ],
    }


def test_subgraph_selects_only_seed_touching_relations():
    truncated = []
    result = select_relation_subgraph(
        entity_relations=graph(),
        seed_ids={"npc.warden", "faction.party"},
        max_member_tokens=1200,
        truncated_members=truncated,
    )
    relation_ids = {relation["id"] for relation in result["relations"]}
    assert relation_ids == {"rel.warden-party"}
    entity_ids = {entity["id"] for entity in result["entities"]}
    assert entity_ids == {"npc.warden", "faction.party"}
    assert "rel.baker-market" not in relation_ids
    assert truncated == []


def test_subgraph_truncates_over_budget_and_emits_diagnostic():
    big = graph()
    big["relations"] = [
        {
            "id": f"rel.{index}",
            "from": "npc.warden",
            "to": "faction.party",
            "type": "disposition",
            "disposition": 1,
            "since_turn": index,
            "notes": "x" * 400,
        }
        for index in range(1, 40)
    ]
    truncated = []
    result = select_relation_subgraph(
        entity_relations=big,
        seed_ids={"npc.warden"},
        max_member_tokens=200,
        truncated_members=truncated,
    )
    assert len(result["relations"]) < 39
    assert any(member.reason == RELATION_SUBGRAPH_TRUNCATED for member in truncated)
