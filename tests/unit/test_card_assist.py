import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event

import pytest
from sqlalchemy import update

from tests.support.providers import FailingProvider, SequentialProvider
from tests.unit.test_table_invites_cards import _game
from trpg_service import texts
from trpg_service.ai.providers.base import ModelRequest, ModelResponse, ModelToolCall
from trpg_service.ai.providers.factory import create_model_provider
from trpg_service.config import Settings
from trpg_service.storage.cards import CardAssistMessageStore, CardNodeStore
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.models import (
    ContentPackageVersionRecord,
    ScenarioRecord,
)
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.card_assist import CardAssistService
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError

NOW = datetime(2042, 2, 3, 4, 5, tzinfo=UTC)


class _BlockingFitnessProvider:
    def __init__(self) -> None:
        self.started = Event()
        self.release = Event()
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        self.started.set()
        if not self.release.wait(timeout=10):
            raise RuntimeError("fitness provider release timed out")
        return ModelResponse(text=json.dumps({"fit": True, "issues": []}))


def _service(tmp_path, provider=None):
    game = _game(tmp_path, min_players=1)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    provider = provider or SequentialProvider(
        responses_by_purpose={"card-assist": ["Start with a defining motive."]}
    )
    messages = CardAssistMessageStore(game.cards.engine)
    content_entries = ContentEntryStore(game.cards.engine)
    service = CardAssistService(
        provider=provider,
        table_service=game.tables_service,
        messages=messages,
        content_entries=content_entries,
        audits=PlayTableAuditStore(game.cards.engine),
    )
    return game, table, provider, messages, content_entries, service


def _bind_entry(
    store,
    version_ref,
    value,
    *,
    audience,
    position,
    document_key,
    document="scenario",
    document_role=None,
):
    if isinstance(value, str):
        payload_kind = "text"
        payload_text = value
        payload_json = None
    else:
        payload_kind = "json"
        payload_text = None
        payload_json = value
    encoded = repr(
        (value, audience, position, document, document_key, document_role)
    ).encode()
    entry = store.ensure_entry(
        content_hash=sha256(encoded).hexdigest(),
        payload_kind=payload_kind,
        payload_text=payload_text,
        payload_json=payload_json,
    )
    store.bind(
        version_ref=version_ref,
        document=document,
        document_key=document_key,
        entry_id=entry.id,
        audience=[audience],
        position=position,
        document_role=document_role,
    )


async def test_send_records_one_synchronous_text_exchange_and_history(tmp_path):
    game, table, provider, messages, _, service = _service(tmp_path)

    first = await service.send(game.host_id, table.id, "Help me begin.", now=NOW)
    second = await service.send(game.host_id, table.id, "Give me a flaw.", now=NOW)

    assert first.text == "Start with a defining motive."
    assert first.card_draft is None
    assert second.text == "Start with a defining motive."
    assert [request.purpose for request in provider.requests] == [
        "card-assist",
        "card-assist",
    ]
    assert all(len(request.tools) == 1 for request in provider.requests)
    assert all(request.tools[0].name == "save_card_draft" for request in provider.requests)
    assert all(request.max_output_tokens == 4_096 for request in provider.requests)
    stored = messages.list_for_seat(game.seats.get_by_player(table.id, game.host_id).id)
    assert [(item.role, item.text) for item in stored] == [
        ("user", "Help me begin."),
        ("assistant", "Start with a defining motive."),
        ("user", "Give me a flaw."),
        ("assistant", "Start with a defining motive."),
    ]
    assert all(
        left.created_at < right.created_at for left, right in zip(stored, stored[1:], strict=False)
    )
    history = service.history(game.host_id, table.id)
    assert [item.id for item in history.messages] == [item.id for item in stored]
    assert history.card_draft is None


@pytest.mark.parametrize("text", ["", "   ", "\r\n\t"])
async def test_send_rejects_blank_user_message_before_provider(tmp_path, text):
    game, table, provider, messages, _, service = _service(tmp_path)
    seat = game.seats.get_by_player(table.id, game.host_id)

    with pytest.raises(TableError, match="invalid_card_assist_message"):
        await service.send(game.host_id, table.id, text, now=NOW)

    assert provider.requests == []
    assert messages.list_for_seat(seat.id) == []


@pytest.mark.parametrize(
    ("payload", "expected_fit", "expected_issues"),
    [
        ({"fit": True, "issues": []}, True, []),
        (
            {"fit": False, "issues": ["Future technology conflicts with the setting."]},
            False,
            ["Future technology conflicts with the setting."],
        ),
    ],
)
def test_check_fitness_uses_only_working_copy_and_public_pinned_scenario_content(
    tmp_path,
    payload,
    expected_fit,
    expected_issues,
):
    provider = SequentialProvider(responses_by_purpose={"card-assist": [json.dumps(payload)]})
    game, table, _, messages, entries, service = _service(tmp_path, provider)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Fitness Hero",
        sheet={"background": "WORKING_COPY_CANARY"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    _bind_entry(
        entries,
        table.scenario_version_id,
        {"hardConstraints": ["PUBLIC_GATE_CANARY"]},
        audience="public",
        position=0,
        document_key="hardConstraints",
    )
    _bind_entry(
        entries,
        table.scenario_version_id,
        {"playerSetup": ["PLAYER_SETUP_CANARY"]},
        audience="public",
        position=1,
        document_key="playerSetup",
    )
    _bind_entry(
        entries,
        table.scenario_version_id,
        "GM_PRIVATE_CANARY",
        audience="gm",
        position=2,
        document_key="secret",
    )
    scenario = game.library.scenarios.get_by_share_code(game.scenario_code)
    newer_version = game.library.publish_scenario_version(
        game.author_id,
        scenario.id,
        rule_stack=[game.rule_v1_id],
        background_stack=[],
        min_players=1,
        max_players=3,
        artifact_id=None,
        migration_notes=None,
        now=NOW + timedelta(seconds=1),
    )
    _bind_entry(
        entries,
        newer_version.id,
        "LATEST_VERSION_CANARY",
        audience="public",
        position=0,
        document_key="latestOnly",
    )

    result = service.check_fitness(game.seats.get_by_player(table.id, game.host_id))

    assert result.fit is expected_fit
    assert result.issues == expected_issues
    [request] = provider.requests
    assert request.purpose == "card-assist"
    assert request.response_format == {"type": "json_object"}
    assert request.max_output_tokens == 768
    assert request.tools == []
    system_message = request.messages[0]["content"]
    assert "at most 8 issues" in system_message
    assert "500 characters per issue" in system_message
    assert "2,000 issue characters total" in system_message
    serialized_messages = json.dumps(request.messages)
    assert "WORKING_COPY_CANARY" in serialized_messages
    assert "PUBLIC_GATE_CANARY" in serialized_messages
    assert "PLAYER_SETUP_CANARY" in serialized_messages
    assert "GM_PRIVATE_CANARY" not in serialized_messages
    assert "LATEST_VERSION_CANARY" not in serialized_messages
    assert table.scenario_version_id in request.metadata.values()
    assert messages.list_for_seat(game.seats.get_by_player(table.id, game.host_id).id) == []


def test_check_fitness_prioritizes_player_gates_over_earlier_public_content(tmp_path):
    provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [json.dumps({"fit": True, "issues": []})],
        }
    )
    game, table, _, _, entries, service = _service(tmp_path, provider)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Budgeted Hero",
        sheet={"background": "WORKING_COPY_CANARY"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    _bind_entry(
        entries,
        table.scenario_version_id,
        "ORDINARY_PUBLIC_CANARY " + ("x" * 9_000),
        audience="public",
        position=0,
        document_key="lore",
    )
    _bind_entry(
        entries,
        table.scenario_version_id,
        {"hardConstraints": ["LATE_HARD_CONSTRAINT_CANARY"]},
        audience="public",
        position=1,
        document_key="hardConstraints",
    )
    _bind_entry(
        entries,
        table.scenario_version_id,
        {"playerSetup": ["LATE_PLAYER_SETUP_CANARY"]},
        audience="group",
        position=2,
        document="player-setup",
        document_key="setup",
    )

    service.check_fitness(game.seats.get_by_player(table.id, game.host_id))

    request_content = provider.requests[0].messages[1]["content"]
    assert "LATE_HARD_CONSTRAINT_CANARY" in request_content
    assert "LATE_PLAYER_SETUP_CANARY" in request_content


def test_player_safe_supply_uses_safe_documents_or_public_audience_only(tmp_path):
    game, table, _, _, entries, service = _service(tmp_path)
    included = [
        ("PUBLIC_SCENARIO_CANARY", "scenario", "public"),
        ("GROUP_LOBBY_CANARY", "lobby", "group"),
        ("GROUP_PLAYER_SETUP_CANARY", "player-setup", "group"),
    ]
    excluded = [
        ("GROUP_SCENARIO_CANARY", "scenario", "group"),
        ("GM_CANARY", "scenario", "gm"),
        ("SEAT_CANARY", "scenario", "seat:seat-private"),
        ("AUDIT_CANARY", "provenance", "audit"),
        ("REVEAL_CANARY", "scenario", "reveal-on-settlement"),
    ]
    for position, (canary, document, audience) in enumerate(included + excluded):
        _bind_entry(
            entries,
            table.scenario_version_id,
            canary,
            audience=audience,
            position=position,
            document=document,
            document_key=f"entry-{position}",
        )

    assist_content = service._public_content(table.scenario_version_id)
    fitness_content = service._fitness_content(table.scenario_version_id)

    for canary, _, _ in included:
        assert canary in assist_content
        assert canary in fitness_content
    for canary, _, _ in excluded:
        assert canary not in assist_content
        assert canary not in fitness_content


def test_ready_releases_sqlite_writer_lock_while_fitness_provider_is_blocked(tmp_path):
    provider = _BlockingFitnessProvider()
    game, table, _, _, _, fitness = _service(tmp_path, provider)
    cards = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        fitness_checker=fitness,
    )
    card = cards.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Nonblocking Hero",
        sheet={"background": "A patient archivist."},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    cards.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.groups.add("group-2")

    with ThreadPoolExecutor(max_workers=2) as executor:
        ready_future = executor.submit(cards.set_ready, game.host_id, table.id, True, now=NOW)
        unrelated_table = None
        write_completed_before_release = False
        try:
            assert provider.started.wait(timeout=5)
            write_future = executor.submit(
                game.tables_service.open_table,
                game.host_id,
                "group-2",
                game.scenario_code,
                now=NOW,
            )
            try:
                unrelated_table = write_future.result(timeout=1)
                write_completed_before_release = True
            except FutureTimeoutError:
                pass
        finally:
            provider.release.set()
        ready_seat = ready_future.result(timeout=5)
        if unrelated_table is None:
            unrelated_table = write_future.result(timeout=5)

    assert write_completed_before_release is True
    assert unrelated_table.group_id == "group-2"
    assert ready_seat.ready is True


def test_ready_cas_rejects_working_copy_changed_while_fitness_provider_is_blocked(tmp_path):
    provider = _BlockingFitnessProvider()
    game, table, _, _, _, fitness = _service(tmp_path, provider)
    cards = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        fitness_checker=fitness,
    )
    card = cards.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Revision Hero",
        sheet={"background": "Before the provider call."},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    assigned = cards.assign_card(game.host_id, table.id, card.id, now=NOW)

    with ThreadPoolExecutor(max_workers=2) as executor:
        ready_future = executor.submit(cards.set_ready, game.host_id, table.id, True, now=NOW)
        updated = None
        update_completed_before_release = False
        try:
            assert provider.started.wait(timeout=5)
            update_future = executor.submit(
                cards.update_working_copy,
                game.host_id,
                table.id,
                {"background": "Changed while fitness was pending."},
                now=NOW + timedelta(seconds=1),
            )
            try:
                updated = update_future.result(timeout=1)
                update_completed_before_release = True
            except FutureTimeoutError:
                pass
        finally:
            provider.release.set()
        if updated is None:
            updated = update_future.result(timeout=5)

        assert update_completed_before_release is True
        with pytest.raises(TableError, match="card_working_copy_context_changed"):
            ready_future.result(timeout=5)

    persisted = game.seats.get_by_player(table.id, game.host_id)
    assert updated.working_revision == assigned.working_revision + 1
    assert persisted.working_sheet == {"background": "Changed while fitness was pending."}
    assert persisted.ready is False


def test_ready_runs_fitness_and_continues_when_card_fits(tmp_path):
    provider = SequentialProvider(
        responses_by_purpose={"card-assist": [json.dumps({"fit": True, "issues": []})]}
    )
    game, table, _, _, _, fitness = _service(tmp_path, provider)
    cards = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        fitness_checker=fitness,
    )
    card = cards.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Fitting Hero",
        sheet={"background": "A local courier."},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    cards.assign_card(game.host_id, table.id, card.id, now=NOW)

    seat = cards.set_ready(game.host_id, table.id, True, now=NOW)

    assert seat.ready is True
    assert game.tables.get(table.id).status == "ready"
    assert len(provider.requests) == 1


def test_ready_blocks_unfit_card_with_issues_and_rolls_back_state(tmp_path):
    issues = ["Future technology conflicts with the setting."]
    provider = SequentialProvider(
        responses_by_purpose={"card-assist": [json.dumps({"fit": False, "issues": issues})]}
    )
    game, table, _, _, _, fitness = _service(tmp_path, provider)
    cards = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        fitness_checker=fitness,
    )
    card = cards.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Unfit Hero",
        sheet={"background": "A starship engineer."},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    cards.assign_card(game.host_id, table.id, card.id, now=NOW)

    with pytest.raises(TableError, match="card_unfit") as blocked:
        cards.set_ready(game.host_id, table.id, True, now=NOW)

    assert blocked.value.details == {"issues": issues}
    assert game.seats.get_by_player(table.id, game.host_id).ready is False
    assert game.tables.get(table.id).status == "preparing"
    assert len(provider.requests) == 1
    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.kind == "card_fitness_blocked"
    assert audit.payload == {"workingRevision": 1, "issues": issues}


@pytest.mark.parametrize(
    ("provider", "expected_reason"),
    [
        (FailingProvider(RuntimeError("PROVIDER_EXCEPTION_CANARY")), "provider_failure"),
        (
            SequentialProvider(responses_by_purpose={"card-assist": ["MODEL_OUTPUT_CANARY"]}),
            "response_invalid",
        ),
    ],
)
def test_ready_fails_open_and_persists_sanitized_fitness_failure_audit(
    tmp_path,
    provider,
    expected_reason,
):
    game, table, _, messages, entries, fitness = _service(tmp_path, provider)
    cards = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        fitness_checker=fitness,
    )
    card = cards.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Fail Open Hero",
        sheet={"background": "WORKING_SHEET_CANARY"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    cards.assign_card(game.host_id, table.id, card.id, now=NOW)
    _bind_entry(
        entries,
        table.scenario_version_id,
        "SCENARIO_PROMPT_CANARY",
        audience="public",
        position=0,
        document_key="playerSetup",
    )

    seat = cards.set_ready(game.host_id, table.id, True, now=NOW)

    assert seat.ready is True
    assert game.tables.get(table.id).status == "ready"
    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.kind == "card_fitness_check_failed"
    assert audit.seat_id == seat.id
    assert audit.payload == {
        "reason": expected_reason,
        "workingRevision": seat.working_revision,
    }
    encoded = json.dumps(audit.payload)
    assert "PROVIDER_EXCEPTION_CANARY" not in encoded
    assert "MODEL_OUTPUT_CANARY" not in encoded
    assert "WORKING_SHEET_CANARY" not in encoded
    assert "SCENARIO_PROMPT_CANARY" not in encoded
    assert messages.list_for_seat(seat.id) == []


def test_oversized_fitness_response_is_rejected_before_json_parse(monkeypatch):
    from trpg_service.tables import card_assist as card_assist_module

    parsed = False
    original_loads = json.loads

    def observe_parse(value):
        nonlocal parsed
        parsed = True
        return original_loads(value)

    monkeypatch.setattr(card_assist_module.json, "loads", observe_parse)

    with pytest.raises(ValueError, match="invalid_card_fitness_response"):
        card_assist_module._fitness_result_from_response(
            ModelResponse(text="RAW_RESPONSE_CANARY" + ("x" * 100_000))
        )

    assert parsed is False


@pytest.mark.parametrize(
    "response_text",
    ["RAW_RESPONSE_CANARY" + ("x" * 100_000)],
    ids=["raw-response"],
)
def test_over_budget_fitness_output_fails_open_with_sanitized_audit(
    tmp_path,
    response_text,
):
    provider = SequentialProvider(responses_by_purpose={"card-assist": [response_text]})
    game, table, _, messages, _, fitness = _service(tmp_path, provider)
    cards = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        fitness_checker=fitness,
    )
    card = cards.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Over Budget Hero",
        sheet={"background": "SAFE_WORKING_COPY"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    cards.assign_card(game.host_id, table.id, card.id, now=NOW)

    seat = cards.set_ready(game.host_id, table.id, True, now=NOW)

    assert seat.ready is True
    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.kind == "card_fitness_check_failed"
    assert audit.payload == {
        "reason": "response_invalid",
        "workingRevision": seat.working_revision,
    }
    encoded_audit = json.dumps(audit.payload)
    assert "RAW_RESPONSE_CANARY" not in encoded_audit
    assert "COUNT_CANARY" not in encoded_audit
    assert "ITEM_CANARY" not in encoded_audit
    assert "AGGREGATE_CANARY" not in encoded_audit
    assert messages.list_for_seat(seat.id) == []


@pytest.mark.parametrize(
    "response_text",
    [
        json.dumps({"fit": False, "issues": ["COUNT_CANARY"] * 65}),
        json.dumps({"fit": False, "issues": ["ITEM_CANARY" + ("x" * 600)]}),
        json.dumps(
            {
                "fit": False,
                "issues": [f"AGGREGATE_CANARY_{index}_" + ("x" * 400) for index in range(8)],
            }
        ),
        json.dumps({"fit": False, "issues": ["EXTRA_KEY_CANARY"], "extra": "ignored"}),
    ],
    ids=["issue-count", "issue-item", "issue-aggregate", "extra-key"],
)
def test_oversized_unfit_verdicts_truncate_and_still_block(tmp_path, response_text):
    # 模型判 unfit 但 issues 越界/带多余键时必须截断后照样拦截,
    # 不能因为模型啰嗦反而 fail-open 放行(验收 m4)。
    provider = SequentialProvider(responses_by_purpose={"card-assist": [response_text]})
    game, table, _, messages, _, fitness = _service(tmp_path, provider)
    cards = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        fitness_checker=fitness,
    )
    card = cards.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Verbose Unfit Hero",
        sheet={"background": "SAFE_WORKING_COPY"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    cards.assign_card(game.host_id, table.id, card.id, now=NOW)

    with pytest.raises(TableError, match="card_unfit"):
        cards.set_ready(game.host_id, table.id, True, now=NOW)

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert seat.ready is False
    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.kind == "card_fitness_blocked"
    issues = audit.payload["issues"]
    assert 1 <= len(issues) <= 8
    assert all(len(issue) <= 500 for issue in issues)
    assert messages.list_for_seat(seat.id) == []


def test_host_fitness_override_is_durable_for_only_the_current_working_revision(tmp_path):
    provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [
                json.dumps(
                    {
                        "fit": False,
                        "issues": ["MODEL_ISSUE_CANARY"],
                    }
                )
            ]
        }
    )
    game, table, _, _, _, fitness = _service(tmp_path, provider)
    cards = CardService(
        cards=game.cards,
        table_service=game.tables_service,
        fitness_checker=fitness,
    )
    card = cards.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Overridden Hero",
        sheet={"background": "The original version."},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    assigned = cards.assign_card(game.host_id, table.id, card.id, now=NOW)

    with pytest.raises(TableError, match="card_fitness_override_stale"):
        fitness.override_fitness(
            game.host_id,
            table.id,
            assigned.id,
            expected_revision=assigned.working_revision + 1,
            now=NOW,
        )
    overridden = fitness.override_fitness(
        game.host_id,
        table.id,
        assigned.id,
        expected_revision=assigned.working_revision,
        now=NOW,
    )
    ready = cards.set_ready(game.host_id, table.id, True, now=NOW)

    assert overridden.id == assigned.id
    assert ready.ready is True
    assert provider.requests == []
    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.kind == "card_fitness_overridden"
    assert audit.payload == {
        "reason": "host_override",
        "workingRevision": assigned.working_revision,
    }
    assert "MODEL_ISSUE_CANARY" not in json.dumps(audit.payload)

    cards.set_ready(game.host_id, table.id, False, now=NOW)
    cards.update_working_copy(
        game.host_id,
        table.id,
        {"background": "A changed version."},
        now=NOW,
    )

    with pytest.raises(TableError, match="card_unfit"):
        cards.set_ready(game.host_id, table.id, True, now=NOW)

    assert len(provider.requests) == 1
    assert game.seats.get(assigned.id).ready is False


async def test_send_rejects_user_message_over_eight_thousand_characters(tmp_path):
    game, table, provider, messages, _, service = _service(tmp_path)
    seat = game.seats.get_by_player(table.id, game.host_id)

    with pytest.raises(TableError, match="card_assist_message_too_large"):
        await service.send(game.host_id, table.id, "x" * 8_001, now=NOW)

    assert provider.requests == []
    assert messages.list_for_seat(seat.id) == []


async def test_send_preserves_nonblank_user_message_whitespace(tmp_path):
    game, table, provider, messages, _, service = _service(tmp_path)
    original = "  Keep my spacing.  \n"

    await service.send(game.host_id, table.id, original, now=NOW)

    assert provider.requests[0].messages[-1]["content"] == original
    seat = game.seats.get_by_player(table.id, game.host_id)
    assert messages.list_for_seat(seat.id)[0].text == original


async def test_blank_plain_provider_response_is_unavailable_and_not_persisted(tmp_path):
    provider = SequentialProvider(responses_by_purpose={"card-assist": ["  \r\n"]})
    game, table, _, messages, _, service = _service(tmp_path, provider)
    seat = game.seats.get_by_player(table.id, game.host_id)

    with pytest.raises(TableError, match="card_assist_unavailable"):
        await service.send(game.host_id, table.id, "Help me.", now=NOW)

    assert messages.list_for_seat(seat.id) == []
    assert messages.count_user_for_seat(seat.id) == 0


async def test_blank_tool_response_uses_centralized_saved_confirmation(tmp_path):
    provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [
                ModelResponse(
                    text=" \n",
                    tool_calls=[
                        ModelToolCall(
                            id="save",
                            name="save_card_draft",
                            arguments={"sheet": {"resolve": 4}},
                        )
                    ],
                )
            ]
        }
    )
    game, table, _, messages, _, service = _service(tmp_path, provider)
    seat = game.seats.get_by_player(table.id, game.host_id)

    reply = await service.send(game.host_id, table.id, "Save it.", now=NOW)

    assert reply.text == texts.CARD_ASSIST_DRAFT_SAVED
    assert messages.list_for_seat(seat.id)[1].text == texts.CARD_ASSIST_DRAFT_SAVED
    assert reply.card_draft == {"resolve": 4}


async def test_send_applies_one_valid_save_card_draft_and_echoes_it(tmp_path):
    draft = {"name": "Mara", "stats": {"resolve": 4}}
    provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [
                ModelResponse(
                    text="Draft saved.",
                    tool_calls=[
                        ModelToolCall(
                            id="call_save",
                            name="save_card_draft",
                            arguments={"sheet": draft},
                        )
                    ],
                )
            ]
        }
    )
    game, table, _, _, _, service = _service(tmp_path, provider)

    reply = await service.send(game.host_id, table.id, "Save this version.", now=NOW)
    draft["stats"]["resolve"] = 99

    assert reply.text == "Draft saved."
    assert reply.card_draft == {"name": "Mara", "stats": {"resolve": 4}}
    seat = game.seats.get_by_player(table.id, game.host_id)
    assert seat.card_draft == {"name": "Mara", "stats": {"resolve": 4}}
    assert service.history(game.host_id, table.id).card_draft == {
        "name": "Mara",
        "stats": {"resolve": 4},
    }
    assert seat.working_revision == 0


async def test_request_uses_only_public_content_with_an_8k_budget(
    tmp_path,
    monkeypatch,
):
    game, table, provider, _, entries, service = _service(tmp_path)
    huge_public_json = {"aCanary": "PUBLIC_JSON_CANARY", "zBlob": "j" * 200_000}
    _bind_entry(
        entries,
        table.scenario_version_id,
        "PUBLIC_CANARY " + ("p" * 100),
        audience="public",
        position=0,
        document_key="publicText",
    )
    _bind_entry(
        entries,
        table.scenario_version_id,
        huge_public_json,
        audience="public",
        position=1,
        document_key="publicJson",
    )
    _bind_entry(
        entries,
        table.scenario_version_id,
        "PRIVATE_CANARY",
        audience="gm",
        position=2,
        document_key="secret",
    )
    from trpg_service.tables import card_assist as card_assist_module

    original_dumps = card_assist_module.json.dumps

    def reject_eager_huge_json(value, *args, **kwargs):
        if isinstance(value, dict) and len(str(value.get("zBlob", ""))) > 100_000:
            raise AssertionError("huge public JSON must be streamed")
        return original_dumps(value, *args, **kwargs)

    monkeypatch.setattr(card_assist_module.json, "dumps", reject_eager_huge_json)

    await service.send(game.host_id, table.id, "Use the scenario.", now=NOW)

    system = provider.requests[0].messages[0]["content"]
    public_summary = system.split("Public scenario content:\n", 1)[1].split(
        "\nCurrent card sheet:", 1
    )[0]
    assert "The Long Crossing" in system
    assert "Night Rules" in system
    assert "Rule versions and migration notes:" in system
    assert "Night Rules v1: None" in system
    assert "PUBLIC_JSON_CANARY" in public_summary
    assert "PUBLIC_CANARY" in public_summary
    assert "PRIVATE_CANARY" not in system
    assert len(public_summary) == 8_000


def test_bounded_json_streams_large_strings_in_fixed_small_fragments():
    from trpg_service.tables import card_assist as card_assist_module

    fragments = []

    preview = card_assist_module._bounded_json(
        {"blob": "x" * 200_000},
        8_000,
        fragment_observer=fragments.append,
    )

    assert len(preview) == 8_000
    assert max(map(len, fragments)) <= 6
    assert sum(fragment == "x" for fragment in fragments) > 7_000


def test_bounded_json_preserves_insertion_order_and_stops_before_later_values():
    from trpg_service.tables import card_assist as card_assist_module

    visited = []

    class LazyPreviewDict(dict):
        def items(self):
            visited.append("z-first")
            yield "z-first", "x" * 100
            visited.append("sentinel")
            raise AssertionError("budget-full preview accessed a later item")

    preview = card_assist_module._bounded_json(
        LazyPreviewDict({"placeholder": None}),
        13,
    )

    assert preview == '{"z-first": "'
    assert visited == ["z-first"]


def test_bounded_json_stops_list_iteration_when_budget_is_full():
    from trpg_service.tables import card_assist as card_assist_module

    visited = []

    class LazyPreviewList(list):
        def __iter__(self):
            visited.append("first")
            yield "x" * 100
            visited.append("sentinel")
            raise AssertionError("budget-full preview advanced the list iterator")

    preview = card_assist_module._bounded_json(
        LazyPreviewList(["placeholder"]),
        3,
    )

    assert preview == '["x'
    assert visited == ["first"]


def test_bounded_json_keeps_small_json_standard_and_readable():
    from trpg_service.tables import card_assist as card_assist_module

    value = {
        "z-first": [1, True, None, 'line\nquote"'],
        "a-second": {"nested": 2.5},
    }

    assert card_assist_module._bounded_json(value, 2_000) == json.dumps(
        value,
        ensure_ascii=False,
    )


def test_bounded_json_caps_deep_container_traversal():
    from trpg_service.tables import card_assist as card_assist_module

    value = []
    cursor = value
    for _ in range(100):
        nested = []
        cursor.append(nested)
        cursor = nested

    preview = card_assist_module._bounded_json(value, 2_000)

    assert len(preview) <= 2_000
    assert '"..."' in preview


async def test_request_includes_only_latest_twelve_messages(tmp_path):
    game, table, provider, messages, _, service = _service(tmp_path)
    seat = game.seats.get_by_player(table.id, game.host_id)
    for index in range(14):
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="user" if index % 2 == 0 else "assistant",
            text=f"history-{index:02d}",
            now=NOW + timedelta(seconds=index),
        )

    await service.send(game.host_id, table.id, "current-message", now=NOW)

    request_messages = provider.requests[0].messages
    assert [item["content"] for item in request_messages[1:-1]] == [
        f"history-{index:02d}" for index in range(2, 14)
    ]
    assert request_messages[-1] == {"role": "user", "content": "current-message"}


async def test_history_uses_recent_messages_with_a_thirty_two_thousand_char_budget(
    tmp_path,
):
    game, table, provider, messages, _, service = _service(tmp_path)
    seat = game.seats.get_by_player(table.id, game.host_id)
    contents = []
    for index in range(14):
        content = f"history-{index:02d}:" + (str(index % 10) * (4_500 - 11))
        assert len(content) == 4_500
        contents.append(content)
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="user" if index % 2 == 0 else "assistant",
            text=content,
            now=NOW + timedelta(seconds=index),
        )

    await service.send(game.host_id, table.id, "bounded history", now=NOW)

    request_history = provider.requests[0].messages[1:-1]
    assert [message["role"] for message in request_history] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert request_history[0]["content"] == contents[6][-500:]
    assert [message["content"] for message in request_history[1:]] == contents[7:14]
    assert sum(len(message["content"]) for message in request_history) == 32_000


async def test_rule_sheet_history_and_total_request_context_are_bounded(tmp_path):
    game, table, provider, messages, _, service = _service(tmp_path)
    with game.cards.engine.begin() as connection:
        connection.execute(
            update(ContentPackageVersionRecord)
            .where(ContentPackageVersionRecord.id == game.rule_v1_id)
            .values(migration_notes="m" * 100_000)
        )
        scenario_version = game.library.scenarios.get_version(table.scenario_version_id)
        connection.execute(
            update(ScenarioRecord)
            .where(ScenarioRecord.id == scenario_version.scenario_id)
            .values(name="s" * 1_000)
        )
    card_sheet = {
        "biography": "c" * 50_000,
        "traits": ["x"] * 3_499 + ["SHEET_TAIL_CANARY"],
    }
    serialized_sheet = json.dumps(
        card_sheet,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    assert len(serialized_sheet) < 64 * 1024
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Huge Hero",
        sheet=card_sheet,
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    seat = game.seats.get_by_player(table.id, game.host_id)
    entries = ContentEntryStore(game.cards.engine)
    _bind_entry(
        entries,
        table.scenario_version_id,
        "p" * 9_000,
        audience="public",
        position=0,
        document_key="fullBudget",
    )
    for index in range(12):
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="user" if index % 2 == 0 else "assistant",
            text=str(index) * 4_000,
            now=NOW + timedelta(seconds=index),
        )

    await service.send(game.host_id, table.id, "u" * 8_000, now=NOW)

    request = provider.requests[0]
    system = request.messages[0]["content"]
    rule_summary = system.split("Rule versions and migration notes:\n", 1)[1].split(
        "\nPublic scenario content:", 1
    )[0]
    current_sheet = system.split("Current card sheet:\n", 1)[1]
    public_summary = system.split("Public scenario content:\n", 1)[1].split(
        "\nCurrent card sheet:", 1
    )[0]
    history = request.messages[1:-1]
    from trpg_service.tables import card_assist as card_assist_module

    assert len(rule_summary) == 8_000
    assert len(public_summary) == 8_000
    assert len(current_sheet) == 65_536
    assert "SHEET_TAIL_CANARY" not in current_sheet
    expected_history_budget = min(
        32_000,
        card_assist_module.CARD_ASSIST_REQUEST_MAX_CHARS
        - len(system)
        - len(request.messages[-1]["content"]),
    )
    assert sum(len(message["content"]) for message in history) == expected_history_budget
    assert len(request.messages[-1]["content"]) == 8_000
    assert card_assist_module.CARD_ASSIST_REQUEST_MAX_CHARS == 122_000
    assert sum(len(message["content"]) for message in request.messages) == 122_000


async def test_request_uses_and_updates_the_seat_working_copy(tmp_path):
    draft = {"source": "draft"}
    provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [
                "Review assigned card.",
                ModelResponse(
                    text="Saved draft.",
                    tool_calls=[
                        ModelToolCall(
                            id="save",
                            name="save_card_draft",
                            arguments={"sheet": draft},
                        )
                    ],
                ),
                "Review draft.",
            ]
        }
    )
    game, table, _, _, _, service = _service(tmp_path, provider)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Assigned Hero",
        sheet={"source": "assigned"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    initial_revision = game.seats.get_by_player(table.id, game.host_id).working_revision
    initial_context_revision = game.seats.get_by_player(
        table.id, game.host_id
    ).working_context_revision

    await service.send(game.host_id, table.id, "Review it.", now=NOW)
    await service.send(game.host_id, table.id, "Save a draft.", now=NOW)
    await service.send(game.host_id, table.id, "Review it again.", now=NOW)

    first_system = provider.requests[0].messages[0]["content"]
    third_system = provider.requests[2].messages[0]["content"]
    assert '"source": "assigned"' in first_system
    assert '"source": "draft"' in third_system
    assert '"source": "assigned"' not in third_system
    seat = game.seats.get_by_player(table.id, game.host_id)
    assert seat.card_draft is None
    assert seat.working_sheet == {"source": "draft"}
    assert seat.working_revision == initial_revision + 1
    assert seat.working_context_revision == initial_context_revision
    assert seat.ready is False
    assert game.cards.get(card.id).sheet == {"source": "assigned"}


async def test_delayed_response_rejects_node_switch_without_messages_or_overwrite(tmp_path):
    class DelayedProvider:
        def __init__(self):
            self.requests = []
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def complete(self, request):
            self.requests.append(request)
            self.started.set()
            await self.release.wait()
            return ModelResponse(
                text="Save delayed draft.",
                tool_calls=[
                    ModelToolCall(
                        id="save",
                        name="save_card_draft",
                        arguments={"sheet": {"source": "delayed"}},
                    )
                ],
            )

    provider = DelayedProvider()
    game, table, _, messages, _, service = _service(tmp_path, provider)
    first = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="First Hero",
        sheet={"source": "first"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    second = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Second Hero",
        sheet={"source": "second"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, first.id, now=NOW)
    send_task = asyncio.create_task(
        service.send(game.host_id, table.id, "Revise this card.", now=NOW)
    )
    await asyncio.wait_for(provider.started.wait(), timeout=1)
    second_root = CardNodeStore(game.cards.engine).tree_for_card(second.id)[0]
    game.cards_service.enter_with_node(game.host_id, table.id, second_root.id, now=NOW)
    provider.release.set()

    with pytest.raises(TableError, match="card_assist_context_changed"):
        await send_task

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert messages.list_for_seat(seat.id) == []
    assert seat.card_id == second.id
    assert seat.source_node_id == second_root.id
    assert seat.working_sheet == {"source": "second"}


async def test_delayed_response_rejects_same_node_manual_edit_without_messages(tmp_path):
    class DelayedProvider:
        def __init__(self):
            self.requests = []
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def complete(self, request):
            self.requests.append(request)
            self.started.set()
            await self.release.wait()
            return ModelResponse(
                text="Save delayed draft.",
                tool_calls=[
                    ModelToolCall(
                        id="save",
                        name="save_card_draft",
                        arguments={"sheet": {"source": "delayed"}},
                    )
                ],
            )

    provider = DelayedProvider()
    game, table, _, messages, _, service = _service(tmp_path, provider)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Manual Hero",
        sheet={"source": "initial"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    send_task = asyncio.create_task(
        service.send(game.host_id, table.id, "Revise this card.", now=NOW)
    )
    await asyncio.wait_for(provider.started.wait(), timeout=1)
    game.cards_service.update_working_copy(
        game.host_id,
        table.id,
        {"source": "manual"},
        now=NOW,
    )
    provider.release.set()

    with pytest.raises(TableError, match="card_assist_context_changed"):
        await send_task

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert messages.list_for_seat(seat.id) == []
    assert seat.working_sheet == {"source": "manual"}


async def test_same_context_assist_calls_are_serialized_in_submission_order(tmp_path):
    class CompletionProvider:
        def __init__(self):
            self.requests = []
            self.started = [asyncio.Event(), asyncio.Event()]
            self.release = [asyncio.Event(), asyncio.Event()]

        async def complete(self, request):
            index = len(self.requests)
            self.requests.append(request)
            self.started[index].set()
            await self.release[index].wait()
            return ModelResponse(
                text=f"Saved {index}.",
                tool_calls=[
                    ModelToolCall(
                        id=f"save-{index}",
                        name="save_card_draft",
                        arguments={"sheet": {"completion": index}},
                    )
                ],
            )

    provider = CompletionProvider()
    game, table, _, messages, _, service = _service(tmp_path, provider)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Concurrent Hero",
        sheet={"completion": "initial"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    initial = game.seats.get_by_player(table.id, game.host_id)
    first = asyncio.create_task(service.send(game.host_id, table.id, "First.", now=NOW))
    await asyncio.wait_for(provider.started[0].wait(), timeout=1)
    second = asyncio.create_task(service.send(game.host_id, table.id, "Second.", now=NOW))
    await asyncio.sleep(0)

    assert not provider.started[1].is_set()
    provider.release[0].set()
    await first
    await asyncio.wait_for(provider.started[1].wait(), timeout=1)
    provider.release[1].set()
    await second

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert [(message.role, message.text) for message in messages.list_for_seat(seat.id)] == [
        ("user", "First."),
        ("assistant", "Saved 0."),
        ("user", "Second."),
        ("assistant", "Saved 1."),
    ]
    assert seat.working_sheet == {"completion": 1}
    assert seat.working_revision == initial.working_revision + 2
    assert seat.working_context_revision == initial.working_context_revision


async def test_delayed_response_rejects_ordinary_adaptation_without_messages(tmp_path):
    class DelayedProvider:
        def __init__(self):
            self.requests = []
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def complete(self, request):
            self.requests.append(request)
            self.started.set()
            await self.release.wait()
            return ModelResponse(
                text="Save delayed draft.",
                tool_calls=[
                    ModelToolCall(
                        id="save",
                        name="save_card_draft",
                        arguments={"sheet": {"source": "delayed"}},
                    )
                ],
            )

    game = _game(tmp_path, min_players=1)
    scenario = game.library.scenarios.get_by_share_code(game.scenario_code)
    assert scenario is not None
    game.library.publish_scenario_version(
        game.author_id,
        scenario.id,
        rule_stack=[game.rule_v2_id],
        background_stack=[],
        min_players=1,
        max_players=3,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    provider = DelayedProvider()
    messages = CardAssistMessageStore(game.cards.engine)
    service = CardAssistService(
        provider=provider,
        table_service=game.tables_service,
        messages=messages,
        content_entries=ContentEntryStore(game.cards.engine),
        audits=PlayTableAuditStore(game.cards.engine),
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Adapting Hero",
        sheet={"source": "old"},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    root = CardNodeStore(game.cards.engine).tree_for_card(card.id)[0]
    game.cards_service.enter_with_node(game.host_id, table.id, root.id, now=NOW)
    send_task = asyncio.create_task(
        service.send(game.host_id, table.id, "Revise this card.", now=NOW)
    )
    await asyncio.wait_for(provider.started.wait(), timeout=1)
    game.cards_service.adapt_working_copy(
        game.host_id,
        table.id,
        {"source": "adapted"},
        game.rule_v2_id,
        now=NOW,
    )
    provider.release.set()

    with pytest.raises(TableError, match="card_assist_context_changed"):
        await send_task

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert messages.list_for_seat(seat.id) == []
    assert seat.source_node_id == root.id
    assert seat.working_rule_version_ref == game.rule_v2_id
    assert seat.working_sheet == {"source": "adapted"}


@pytest.mark.parametrize(
    ("case", "expected_reason"),
    [
        ("missing", "not_found"),
        ("invited", "invite_not_accepted"),
        ("closed", "table_not_preparing"),
    ],
)
async def test_send_requires_accepted_seat_and_preparation_state(
    tmp_path,
    case,
    expected_reason,
    caplog,
):
    game, table, provider, messages, _, service = _service(tmp_path)
    player_id = "acc_missing"
    if case == "invited":
        game.tables_service.invite(game.host_id, table.id, "40003", now=NOW)
        player_id = game.player_id
    elif case == "closed":
        game.tables.transition(table.id, "cancelled", now=NOW)
        player_id = game.host_id

    with caplog.at_level("WARNING", logger="trpg_service.tables.card_assist"):
        with pytest.raises(TableError, match=expected_reason):
            await service.send(player_id, table.id, "Do not call the model.", now=NOW)

    assert provider.requests == []
    assert messages.list_for_seat(game.seats.get_by_player(table.id, game.host_id).id) == []
    assert [
        record for record in caplog.records if record.name == "trpg_service.tables.card_assist"
    ] == []


async def test_send_allows_ready_tables(tmp_path):
    game, table, provider, _, _, service = _service(tmp_path)
    game.tables.transition(table.id, "ready", now=NOW)

    reply = await service.send(game.host_id, table.id, "One more edit.", now=NOW)

    assert reply.text == "Start with a defining motive."
    assert len(provider.requests) == 1


async def test_thirtieth_round_succeeds_and_later_rounds_skip_provider(tmp_path, caplog):
    game, table, provider, messages, _, service = _service(tmp_path)
    seat = game.seats.get_by_player(table.id, game.host_id)
    for index in range(29):
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="user",
            text=f"user-{index}",
            now=NOW + timedelta(seconds=index),
        )
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="assistant",
            text=f"assistant-{index}",
            now=NOW + timedelta(seconds=index, microseconds=1),
        )

    await service.send(game.host_id, table.id, "round-30", now=NOW)

    caplog.clear()
    with caplog.at_level("WARNING", logger="trpg_service.tables.card_assist"):
        with pytest.raises(TableError, match="card_assist_exhausted"):
            await service.send(game.host_id, table.id, "round-31", now=NOW)
    assert len(provider.requests) == 1
    assert messages.count_user_for_seat(seat.id) == 30
    assert [
        record for record in caplog.records if record.name == "trpg_service.tables.card_assist"
    ] == []


async def test_concurrent_thirtieth_round_calls_provider_only_once(tmp_path):
    class BlockingProvider:
        def __init__(self):
            self.requests = []
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def complete(self, request):
            self.requests.append(request)
            self.started.set()
            await self.release.wait()
            return ModelResponse(text="Final reply.")

    provider = BlockingProvider()
    game, table, _, messages, _, service = _service(tmp_path, provider)
    seat = game.seats.get_by_player(table.id, game.host_id)
    for index in range(29):
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="user",
            text=f"user-{index}",
            now=NOW + timedelta(seconds=index),
        )
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="assistant",
            text=f"assistant-{index}",
            now=NOW + timedelta(seconds=index, microseconds=1),
        )

    first = asyncio.create_task(service.send(game.host_id, table.id, "First.", now=NOW))
    await asyncio.wait_for(provider.started.wait(), timeout=1)
    second = asyncio.create_task(service.send(game.host_id, table.id, "Second.", now=NOW))
    await asyncio.sleep(0)
    calls_before_release = len(provider.requests)
    provider.release.set()
    outcomes = await asyncio.gather(first, second, return_exceptions=True)

    assert calls_before_release == 1
    assert len(provider.requests) == 1
    assert sum(not isinstance(outcome, Exception) for outcome in outcomes) == 1
    assert sum(
        isinstance(outcome, TableError) and outcome.reason == "card_assist_exhausted"
        for outcome in outcomes
    ) == 1
    assert messages.count_user_for_seat(seat.id) == 30


def test_atomic_exchange_does_not_exceed_thirty_concurrent_user_rounds(tmp_path):
    game, table, _, messages, _, _ = _service(tmp_path)
    seat = game.seats.get_by_player(table.id, game.host_id)
    for index in range(29):
        messages.append(
            table_id=table.id,
            seat_id=seat.id,
            role="user",
            text=f"user-{index}",
            now=NOW + timedelta(seconds=index),
        )

    def append_final_round(index):
        return messages.append_exchange(
            table_id=table.id,
            seat_id=seat.id,
            player_account_id=game.host_id,
            user_text=f"concurrent-{index}",
            assistant_text="reply",
            card_draft=None,
            expected_card_id=seat.card_id,
            expected_source_node_id=seat.source_node_id,
            expected_working_rule_version_ref=seat.working_rule_version_ref,
            expected_working_context_revision=seat.working_context_revision,
            now=NOW,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(append_final_round, index) for index in range(2)]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(future.result(timeout=5))
            except ValueError as exc:
                outcomes.append(str(exc))

    assert sum(not isinstance(outcome, str) for outcome in outcomes) == 1
    assert "card_assist_exhausted" in outcomes
    assert messages.count_user_for_seat(seat.id) == 30


def test_atomic_exchange_rejects_oversized_card_draft_at_storage_boundary(tmp_path):
    game, table, _, messages, _, _ = _service(tmp_path)
    seat = game.seats.get_by_player(table.id, game.host_id)

    with pytest.raises(ValueError, match="card_sheet_too_large"):
        messages.append_exchange(
            table_id=table.id,
            seat_id=seat.id,
            player_account_id=game.host_id,
            user_text="Store this.",
            assistant_text="Stored.",
            card_draft={"blob": "x" * 70_000},
            expected_card_id=seat.card_id,
            expected_source_node_id=seat.source_node_id,
            expected_working_rule_version_ref=seat.working_rule_version_ref,
            expected_working_context_revision=seat.working_context_revision,
            now=NOW,
        )

    assert messages.list_for_seat(seat.id) == []
    assert game.seats.get(seat.id).card_draft is None


@pytest.mark.parametrize(
    "response",
    [
        ModelResponse(text="x" * 32_001),
        ModelResponse(
            text="Save the oversized draft.",
            tool_calls=[
                ModelToolCall(
                    id="oversized",
                    name="save_card_draft",
                    arguments={"sheet": {"blob": "x" * 70_000}},
                )
            ],
        ),
    ],
)
async def test_oversized_assist_response_leaves_no_messages_or_draft(
    tmp_path,
    response,
):
    provider = SequentialProvider(responses_by_purpose={"card-assist": [response]})
    game, table, _, messages, _, service = _service(tmp_path, provider)
    seat = game.seats.get_by_player(table.id, game.host_id)

    with pytest.raises(TableError, match="card_assist_unavailable"):
        await service.send(game.host_id, table.id, "Keep this bounded.", now=NOW)

    assert len(provider.requests) == 1
    assert messages.list_for_seat(seat.id) == []
    assert game.seats.get(seat.id).card_draft is None


@pytest.mark.parametrize(
    "response",
    [
        ModelResponse(
            text="bad parse",
            tool_calls=[
                ModelToolCall(
                    id="bad",
                    name="save_card_draft",
                    arguments={},
                    parse_error="invalid_json",
                )
            ],
        ),
        ModelResponse(
            text="unknown",
            tool_calls=[ModelToolCall(id="bad", name="unknown_tool", arguments={"sheet": {}})],
        ),
        ModelResponse(
            text="many",
            tool_calls=[
                ModelToolCall(id="one", name="save_card_draft", arguments={"sheet": {}}),
                ModelToolCall(id="two", name="save_card_draft", arguments={"sheet": {}}),
            ],
        ),
        ModelResponse(
            text="missing sheet",
            tool_calls=[ModelToolCall(id="bad", name="save_card_draft", arguments={})],
        ),
        ModelResponse(
            text="non-object sheet",
            tool_calls=[ModelToolCall(id="bad", name="save_card_draft", arguments={"sheet": []})],
        ),
        ModelResponse(
            text="extra argument",
            tool_calls=[
                ModelToolCall(
                    id="bad",
                    name="save_card_draft",
                    arguments={"sheet": {"secret": "TOOL_DRAFT_SECRET"}, "extra": True},
                )
            ],
        ),
    ],
)
async def test_invalid_tool_responses_leave_no_messages_or_draft(
    tmp_path,
    response,
    caplog,
):
    provider = SequentialProvider(responses_by_purpose={"card-assist": [response]})
    game, table, _, messages, _, service = _service(tmp_path, provider)
    seat = game.seats.get_by_player(table.id, game.host_id)

    with caplog.at_level("WARNING", logger="trpg_service.tables.card_assist"):
        with pytest.raises(TableError, match="card_assist_unavailable"):
            await service.send(game.host_id, table.id, "USER_SECRET", now=NOW)

    assert len(provider.requests) == 1
    assert messages.list_for_seat(seat.id) == []
    assert game.seats.get(seat.id).card_draft is None
    records = [
        record for record in caplog.records if record.name == "trpg_service.tables.card_assist"
    ]
    assert len(records) == 1
    assert records[0].getMessage() == "card_assist_failure"
    assert records[0].category == "response_invalid"
    assert records[0].tableId == table.id
    assert records[0].seatId == seat.id
    assert records[0].exceptionType == "ValueError"
    assert "USER_SECRET" not in repr(records[0].__dict__)
    assert "TOOL_DRAFT_SECRET" not in repr(records[0].__dict__)


async def test_provider_failure_leaves_no_messages_or_draft(tmp_path, caplog):
    provider = FailingProvider(RuntimeError("MODEL_PROVIDER_SECRET"))
    game, table, _, messages, entries, service = _service(tmp_path, provider)
    seat = game.seats.get_by_player(table.id, game.host_id)
    _bind_entry(
        entries,
        table.scenario_version_id,
        "SCENARIO_CONTEXT_SECRET",
        audience="public",
        position=0,
        document_key="loggingCanary",
    )

    with caplog.at_level("WARNING", logger="trpg_service.tables.card_assist"):
        with pytest.raises(TableError, match="card_assist_unavailable"):
            await service.send(game.host_id, table.id, "USER_MESSAGE_SECRET", now=NOW)

    assert len(provider.requests) == 1
    assert messages.list_for_seat(seat.id) == []
    assert game.seats.get(seat.id).card_draft is None
    records = [
        record for record in caplog.records if record.name == "trpg_service.tables.card_assist"
    ]
    assert len(records) == 1
    assert records[0].getMessage() == "card_assist_failure"
    assert records[0].category == "provider_failure"
    assert records[0].tableId == table.id
    assert records[0].seatId == seat.id
    assert records[0].exceptionType == "RuntimeError"
    serialized_record = repr(records[0].__dict__)
    assert "MODEL_PROVIDER_SECRET" not in serialized_record
    assert "USER_MESSAGE_SECRET" not in serialized_record
    assert "SCENARIO_CONTEXT_SECRET" not in serialized_record


async def test_atomic_storage_failure_rolls_back_both_messages_and_draft(tmp_path, caplog):
    provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [
                ModelResponse(
                    text="Save it.",
                    tool_calls=[
                        ModelToolCall(
                            id="save",
                            name="save_card_draft",
                            arguments={"sheet": {"resolve": 4}},
                        )
                    ],
                )
            ]
        }
    )
    game, table, _, messages, _, service = _service(tmp_path, provider)
    seat = game.seats.get_by_player(table.id, game.host_id)
    with game.cards.engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TRIGGER fail_card_assist_assistant_insert
            BEFORE INSERT ON card_assist_messages
            WHEN NEW.role = 'assistant'
            BEGIN
                SELECT RAISE(ABORT, 'forced assistant failure');
            END
            """
        )

    with caplog.at_level("WARNING", logger="trpg_service.tables.card_assist"):
        with pytest.raises(TableError, match="card_assist_unavailable"):
            await service.send(game.host_id, table.id, "STORAGE_USER_SECRET", now=NOW)

    assert messages.list_for_seat(seat.id) == []
    assert game.seats.get(seat.id).card_draft is None
    records = [
        record for record in caplog.records if record.name == "trpg_service.tables.card_assist"
    ]
    assert len(records) == 1
    assert records[0].getMessage() == "card_assist_failure"
    assert records[0].category == "storage_failure"
    assert records[0].tableId == table.id
    assert records[0].seatId == seat.id
    assert records[0].exceptionType == "IntegrityError"
    assert "STORAGE_USER_SECRET" not in repr(records[0].__dict__)


async def test_success_transaction_revalidates_seat_after_provider_call(tmp_path):
    game, table, provider, messages, _, service = _service(tmp_path)
    seat = game.seats.get_by_player(table.id, game.host_id)
    original_complete = provider.complete

    async def remove_seat_then_complete(request):
        game.seats.remove(seat.id, now=NOW)
        return await original_complete(request)

    provider.complete = remove_seat_then_complete

    with pytest.raises(TableError, match="invite_not_accepted"):
        await service.send(game.host_id, table.id, "Too late.", now=NOW)

    assert messages.list_for_seat(seat.id) == []


async def test_fake_factory_has_explicit_card_assist_main_response():
    provider = create_model_provider(
        Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            fake_build_response="fake-main-output",
        )
    )

    response = await provider.complete(ModelRequest(purpose="card-assist", messages=[]))

    assert response.text == "fake-main-output"


def test_create_app_wires_card_assist_service(tmp_path):
    from trpg_service.main import create_app

    app = create_app(
        Settings(
            _env_file=None,
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_db_url=f"sqlite:///{tmp_path / 'card-assist-main.db'}",
            model_provider="fake",
            model_response_cache_enabled=False,
        )
    )

    service = app.state.card_assist_service
    assert service.provider is app.state.model_provider
    assert service.table_service is app.state.table_service
    assert service.messages is app.state.card_assist_message_store
    assert service.content_entries is app.state.content_entry_store
