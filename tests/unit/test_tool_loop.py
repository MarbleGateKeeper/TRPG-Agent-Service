import json

from trpg_service.runners.tool_loop import parse_tool_requests, run_tool_requests


def _payload(requests):
    return json.dumps({"toolRequests": requests})


def test_parse_accepts_resolve_numeric_with_expression_and_edit_path():
    parsed = parse_tool_requests(
        _payload(
            [
                {
                    "id": "n1",
                    "tool": "resolve_numeric",
                    "expression": "2d6+1",
                    "editPath": "party[0].stats.hp",
                }
            ]
        )
    )
    assert len(parsed) == 1
    assert parsed[0]["tool"] == "resolve_numeric"


def test_parse_rejects_resolve_numeric_missing_fields():
    assert parse_tool_requests(_payload([{"tool": "resolve_numeric", "expression": "2d6"}])) == []
    assert parse_tool_requests(
        _payload([{"tool": "resolve_numeric", "editPath": "party[0].stats.hp"}])
    ) == []


def test_run_tool_requests_dispatches_numeric_resolver():
    seen = []

    def resolver(request):
        seen.append(request)
        return {"tool": "resolve_numeric", "status": "ok"}

    results = run_tool_requests(
        _payload(
            [
                {
                    "id": "n1",
                    "tool": "resolve_numeric",
                    "expression": "1d20",
                    "editPath": "party[0].stats.hp",
                }
            ]
        ),
        numeric_resolver=resolver,
    )
    assert len(results) == 1
    assert seen[0]["expression"] == "1d20"


def test_existing_tools_still_parse():
    parsed = parse_tool_requests(
        _payload(
            [
                {"tool": "search_web", "query": "medieval locks"},
                {"tool": "unknown_tool", "x": 1},
            ]
        )
    )
    assert [request["tool"] for request in parsed] == ["search_web"]
