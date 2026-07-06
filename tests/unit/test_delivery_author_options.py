from trpg_service.stage_sessions.delivery import parse_delivery_result


def _parse(payload: str):
    return parse_delivery_result(payload, {})


def test_public_delivery_options_are_collected():
    result = _parse(
        '{"deliveries":[{"audience":"public","text":"接下来想做哪个?",'
        '"options":[{"id":"npc","label":"写主要人物","hint":"从反派开始"},'
        '{"label":"铺设线索链"}]}]}'
    )
    assert result.public_replies == ["接下来想做哪个?"]
    assert result.author_options == [
        {"id": "npc", "label": "写主要人物", "hint": "从反派开始"},
        {"id": "opt-2", "label": "铺设线索链"},
    ]


def test_options_ignore_invalid_entries_and_cap_at_eight():
    options = ",".join(f'{{"label":"选项{i}"}}' for i in range(12))
    result = _parse(
        '{"deliveries":[{"audience":"public","text":"选一个",'
        f'"options":[{options},42,{{"label":"  "}},"字符串项"]}}]}}'
    )
    assert len(result.author_options) == 8
    assert all(option["label"] for option in result.author_options)


def test_non_public_and_missing_options_yield_empty():
    result = _parse(
        '{"deliveries":[{"audience":"audit","text":"internal",'
        '"options":[{"label":"不应出现"}]},{"audience":"public","text":"好的"}]}'
    )
    assert result.author_options == []


def test_plain_text_result_has_empty_author_options():
    from trpg_service.stage_sessions.types import StageSessionResult

    assert StageSessionResult(public_replies=["hi"]).author_options == []
