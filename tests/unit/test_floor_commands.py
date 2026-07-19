import pytest

from trpg_service.floor.commands import (
    CommandKind,
    classify_command,
    is_account_private_command,
    is_ignored_command,
    is_run_management_command,
    is_settle_request,
    is_table_group_command,
    is_table_private_command,
    is_unknown_slash,
)
from trpg_service.texts import TABLE_GENERIC_FAILURE, table_command_error_message


@pytest.mark.parametrize(
    "text",
    [
        "/create world",
        "/build world Haunted stars",
        "/start world Lantern coast",
        "/prepare world use art_123",
        "/enter world use art_456",
        "  /CREATE   WORLD retired  ",
    ],
)
def test_retired_stage_commands_are_explicitly_ignored(text):
    decision = classify_command(text)
    assert decision.kind == CommandKind.IGNORED
    assert decision.stage is None
    assert decision.body is None
    assert is_ignored_command(text) is True
    assert is_unknown_slash(text) is False


@pytest.mark.parametrize("text", ["/join", "/leave", "/status", "/go", "/swap", "/swap @123"])
def test_run_management_commands(text):
    assert is_run_management_command(text) is True
    assert classify_command(text).kind == CommandKind.RUN_MANAGEMENT


def test_safety_slash_forms_are_not_unknown():
    for text in ["/x-card", "/xcard", "/X-CARD"]:
        assert classify_command(text).kind == CommandKind.SAFETY


def test_safety_bare_forms_classified():
    for text in ["x-card", "X", "叫停", "暂停"]:
        assert classify_command(text).kind == CommandKind.SAFETY


@pytest.mark.parametrize("text", ["/登录", "/重置密码"])
def test_account_private_commands_have_a_distinct_classification(text):
    assert is_account_private_command(text) is True
    assert classify_command(text).kind == CommandKind.ACCOUNT_PRIVATE
    assert is_unknown_slash(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "/开桌 A1B2C3",
        "/邀请 @10005",
        "/桌况",
        "/开始",
        "/取消桌",
        "/挂桌",
        "/续桌",
        "/结团",
        "/重开 table_123",
        "/离场 @10005",
        "/选 2",
        "/自定义 从钟楼密道独自离开",
    ],
)
def test_table_group_commands_have_a_distinct_classification(text):
    assert is_table_group_command(text) is True
    assert classify_command(text).kind == CommandKind.TABLE_GROUP
    assert is_unknown_slash(text) is False


def test_table_private_departure_command_has_distinct_classification():
    assert is_table_private_command("/离场") is True
    assert classify_command("/离场").kind == CommandKind.TABLE_PRIVATE
    assert is_unknown_slash("/离场") is False


def test_invalid_table_transition_has_specific_user_copy():
    message = table_command_error_message("invalid_table_transition")

    assert message != TABLE_GENERIC_FAILURE
    assert "状态" in message


def test_rule_stack_preflight_failure_has_specific_actionable_copy():
    message = table_command_error_message("rule_stack_preflight_failed")

    assert message != TABLE_GENERIC_FAILURE
    assert "规则包" in message
    assert "就绪" in message


def test_ordinary_text_untouched():
    assert classify_command("我推开门").kind == CommandKind.ORDINARY


def test_settle_phrases_match_exactly():
    assert is_settle_request("结算")
    assert is_settle_request("结算这一轮。")
    assert is_settle_request("行动结束")
    assert is_settle_request("我们行动完了")
    assert is_settle_request("settle turn")


def test_negated_or_embedded_settle_does_not_match():
    assert not is_settle_request("先别结算")
    assert not is_settle_request("等会儿再结算好吗")


def test_unknown_slash_ignores_non_product_commands():
    assert is_unknown_slash("/trpg build old") is True
    assert is_unknown_slash("/not-a-command") is True
    assert is_unknown_slash("/x-card") is False
    assert is_unknown_slash("/prepare world use art") is False
    assert is_unknown_slash("ordinary text") is False
