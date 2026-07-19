import asyncio
import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from tests.support.library_versions import persist_rule_package_fixture
from tests.support.providers import SequentialProvider
from trpg_service.adapters.napcat.dispatcher import DispatchResult
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.storage.table_run_repository import get_run

START = datetime(2052, 8, 1, 9, 0, tzinfo=UTC)
GROUP_ID = "91001"


@dataclass
class FakeClock:
    current: datetime = START

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: int) -> datetime:
        self.current += timedelta(**kwargs)
        return self.current


@dataclass
class FakeDispatcher:
    actions: list[dict] = field(default_factory=list)

    async def send_action(self, action: dict) -> DispatchResult:
        self.actions.append(action)
        return DispatchResult(True)


@dataclass
class RecordingValidationBridge:
    ok: bool = True
    calls: list[tuple[Path, dict]] = field(default_factory=list)

    def validate(self, path: Path, schema=None):
        source = Path(path)
        self.calls.append((source, json.loads(source.read_text(encoding="utf-8"))))
        return SimpleNamespace(ok=self.ok, returncode=0 if self.ok else 1)


def _app(tmp_path: Path, clock: FakeClock):
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            trpg_db_url=f"sqlite:///{tmp_path / 'phase4-e2e.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            napcat_access_token="test-token",
            public_base_url="https://trpg.example/",
        )
    )
    app.state.platform_clock = clock
    app.state.group_whitelist_store.add(GROUP_ID)
    app.state.napcat_dispatcher = FakeDispatcher()
    return app


def _provision(app, qq_user_id: str, clock: FakeClock):
    result = app.state.account_service.provision(qq_user_id, now=clock())
    assert result.initial_password is not None
    return result.account, result.initial_password


def _persist_scenario_rows(app, version_id: str, scenario_id: str) -> None:
    app.state.content_entry_service.persist_document(
        version_id,
        "scenario",
        {
            "publicLore": {
                "scenarioId": scenario_id,
                "text": "PUBLIC_PHASE4_CANARY",
            },
            "gmLore": {"text": "GM_PHASE4_CANARY"},
        },
        audience_by_key={"publicLore": ["public"], "gmLore": ["gm"]},
    )


def _publish_world(app, author_id: str, clock: FakeClock):
    series = app.state.library_service.create_series(
        author_id,
        name="Phase Four Chronicle",
        now=clock(),
    )
    rule = app.state.library_service.create_content_package(
        author_id,
        name="Phase Four Rules",
        kind="rule",
        overlay=False,
        series_id=series.id,
        now=clock.advance(minutes=1),
    )
    rule_version = app.state.library_service.publish_content_package_version(
        author_id,
        rule.id,
        artifact_id=None,
        migration_notes=None,
        now=clock.advance(minutes=1),
    )
    persist_rule_package_fixture(
        app.state.content_entry_service,
        rule_version.id,
        package_id=rule.id,
        title=rule.name,
    )
    scenario = app.state.library_service.create_scenario(
        author_id,
        name="The Two Intermissions",
        series_id=series.id,
        now=clock.advance(minutes=1),
    )
    version = app.state.library_service.publish_scenario_version(
        author_id,
        scenario.id,
        rule_stack=[rule_version.id],
        background_stack=[],
        min_players=3,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=clock.advance(minutes=1),
    )
    _persist_scenario_rows(app, version.id, scenario.id)
    app.state.library_service.create_canon_node(
        author_id,
        series.id,
        parent_id=None,
        title="Mainline",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=clock.advance(minutes=1),
    )
    app.state.library_service.set_publish_level(
        author_id,
        "scenario",
        scenario.id,
        "public",
        now=clock.advance(minutes=1),
    )
    return series, rule_version, scenario, version


def _publish_fixed_scenario_version(
    app,
    author_id: str,
    scenario,
    rule_version,
    clock: FakeClock,
):
    version = app.state.library_service.publish_scenario_version(
        author_id,
        scenario.id,
        rule_stack=[rule_version.id],
        background_stack=[],
        min_players=3,
        max_players=4,
        artifact_id=None,
        migration_notes="Engine-compatible row revision",
        now=clock.advance(minutes=1),
    )
    _persist_scenario_rows(app, version.id, scenario.id)
    return version


def _install_provider(app):
    provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [json.dumps({"fit": True, "issues": []})],
            "run": [
                json.dumps(
                    {
                        "deliveries": [
                            {
                                "audience": "public",
                                "text": "PUBLIC_RUN_NARRATION_CANARY",
                            }
                        ]
                    }
                )
            ],
            "table-narrative": [
                json.dumps(
                    {
                        "options": [
                            {"text": "Take the river road", "kind": "departed"},
                            {"text": "Fall at the sealed gate", "kind": "died"},
                        ]
                    }
                ),
                "DEPARTED_NARRATIVE_CANARY",
                json.dumps(
                    {
                        "narrative": "FIRST_SUSPEND_NARRATIVE_CANARY",
                        "summary": "FIRST_SUSPEND_SUMMARY_CANARY",
                    }
                ),
                json.dumps(
                    {
                        "narrative": "SECOND_SUSPEND_NARRATIVE_CANARY",
                        "summary": "SECOND_SUSPEND_SUMMARY_CANARY",
                    }
                ),
                json.dumps({"narrative": "FIRST_RESUME_RECAP_CANARY"}),
                json.dumps(
                    {
                        "options": [
                            {"text": "Leave before dawn", "kind": "departed"},
                            {"text": "Die holding the lantern", "kind": "died"},
                        ]
                    }
                ),
                "DIED_NARRATIVE_CANARY",
            ],
        }
    )
    card_assist = replace(app.state.card_assist_service, provider=provider)
    card_service = replace(app.state.card_service, fitness_checker=card_assist)
    departure_service = replace(
        app.state.table_departure_service,
        card_service=card_service,
        completion_bridge=card_assist._complete_from_sync_context,
    )
    app.state.card_assist_service = card_assist
    app.state.card_service = card_service
    app.state.table_run_service.completion_bridge = (
        card_assist._complete_from_sync_context
    )
    app.state.table_departure_service = departure_service
    app.state.floor_runtime.provider = provider
    app.state.floor_runtime.table_departure_service = departure_service
    return provider


def _prepare_table(
    app,
    *,
    table,
    host,
    players,
    series_id: str,
    rule_version_id: str,
    clock: FakeClock,
    label: str,
):
    for player in players:
        app.state.table_service.invite(
            host.id,
            table.id,
            player.qq_user_id,
            now=clock.advance(minutes=1),
        )
        app.state.table_service.respond(
            player.id,
            table.id,
            accept=True,
            now=clock.advance(minutes=1),
        )
    cards = {}
    for index, account in enumerate((host, *players), start=1):
        card = app.state.card_service.create_card(
            account.id,
            series_id=series_id,
            name=f"{label} Hero {index}",
            sheet={"name": f"{label} Hero {index}", "resolve": index + 3},
            rule_version_ref=rule_version_id,
            now=clock.advance(minutes=1),
        )
        app.state.card_service.assign_card(
            account.id,
            table.id,
            card.id,
            now=clock.advance(minutes=1),
        )
        app.state.card_service.set_ready(
            account.id,
            table.id,
            True,
            now=clock.advance(minutes=1),
        )
        cards[account.id] = card
    assert app.state.play_table_store.get(table.id).status == "ready"
    return cards


def _open_table(app, host_id: str, scenario_code: str, clock: FakeClock):
    return app.state.table_service.open_table(
        host_id,
        GROUP_ID,
        scenario_code,
        now=clock.advance(minutes=1),
    )


def _run_artifact_id(app, run_id: str) -> str:
    with session_scope(app.state.engine) as session:
        run = get_run(session, run_id)
        assert run is not None
        return run.current_run_artifact_id


def _memorial_kind(app, card_id: str, table_id: str) -> str:
    return next(
        node.kind
        for node in app.state.card_node_store.tree_for_card(card_id)
        if node.source_table_id == table_id
    )


def test_phase4_run_binding_departures_suspend_resume_and_savepoint(tmp_path: Path):
    clock = FakeClock()
    app = _app(tmp_path, clock)
    author, _ = _provision(app, "92001", clock)
    host, host_password = _provision(app, "92002", clock)
    player_one, _ = _provision(app, "92003", clock)
    player_two, _ = _provision(app, "92004", clock)
    series, rule_version, scenario, first_version = _publish_world(
        app,
        author.id,
        clock,
    )
    validation = RecordingValidationBridge(ok=False)
    app.state.table_run_service.validation_bridge = validation

    with TestClient(app, base_url="https://trpg.example") as client:
        provider = _install_provider(app)
        login = client.post(
            "/platform/api/auth/login",
            json={"username": host.qq_user_id, "password": host_password},
        )
        assert login.status_code == 200

        rejected = _open_table(app, host.id, scenario.share_code, clock)
        _prepare_table(
            app,
            table=rejected,
            host=host,
            players=(player_one, player_two),
            series_id=series.id,
            rule_version_id=rule_version.id,
            clock=clock,
            label="Rejected",
        )
        failed_start = client.post(f"/platform/api/tables/{rejected.id}/start")
        assert failed_start.status_code == 409
        assert failed_start.json() == {"detail": "table_run_validation_failed"}
        assert app.state.play_table_store.get(rejected.id).status == "ready"
        assert app.state.play_table_run_store.get_for_play_table(rejected.id) is None
        failed_cache = app.state.scenario_run_validation_store.get(first_version.id)
        assert failed_cache is not None and failed_cache.passed is False
        assert len(validation.calls) == 1
        cancelled = app.state.table_service.cancel(
            host.id,
            rejected.id,
            now=clock.advance(minutes=1),
        )
        assert cancelled.status == "cancelled"

        fixed_version = _publish_fixed_scenario_version(
            app,
            author.id,
            scenario,
            rule_version,
            clock,
        )
        validation.ok = True
        first = _open_table(app, host.id, scenario.share_code, clock)
        assert first.scenario_version_id == fixed_version.id
        first_cards = _prepare_table(
            app,
            table=first,
            host=host,
            players=(player_one, player_two),
            series_id=series.id,
            rule_version_id=rule_version.id,
            clock=clock,
            label="First",
        )
        safety_notes = {
            host.id: "  Veil: mirrors  \nHost source marker",
            player_one.id: "Player one source marker\nFade: drowning",
            player_two.id: "Fade: drowning\nPlayer two source marker  ",
        }
        for account in (host, player_one, player_two):
            app.state.table_service.set_safety_notes(
                account.id,
                first.id,
                safety_notes[account.id],
                now=clock.advance(minutes=1),
            )
        started = client.post(f"/platform/api/tables/{first.id}/start")
        assert started.status_code == 200
        assert started.json()["status"] == "active"
        first_link = app.state.play_table_run_store.get_for_play_table(first.id)
        assert first_link is not None
        initial_artifact_id = _run_artifact_id(app, first_link.run_id)
        passed_cache = app.state.scenario_run_validation_store.get(fixed_version.id)
        assert passed_cache is not None and passed_cache.passed is True
        assert len(validation.calls) == 2

        player_one_key = SeatBindingStore(app.state.engine).seat_key_for_run_user(
            first_link.table_id,
            first_link.run_id,
            player_one.qq_user_id,
        )
        assert player_one_key is not None
        actions = asyncio.run(
            app.state.floor_runtime.process_run_events(
                [
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="private",
                        user_id=player_one.qq_user_id,
                        group_id=None,
                        message_id="phase4-private",
                        text="PRIVATE_PHASE4_ACTION_CANARY",
                        raw={},
                    ),
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="group",
                        user_id=host.qq_user_id,
                        group_id=GROUP_ID,
                        message_id="phase4-go",
                        text="/go",
                        raw={},
                    ),
                ]
            )
        )
        assert len(actions) == 1
        assert actions[0]["action"] == "send_group_msg"
        assert actions[0]["params"] == {
            "group_id": int(GROUP_ID),
            "message": "PUBLIC_RUN_NARRATION_CANARY",
        }
        run_request = next(request for request in provider.requests if request.purpose == "run")
        turn_payload = json.loads(run_request.messages[1]["content"])
        runtime_context = turn_payload["runtimeContext"]
        public_partition = runtime_context["inlineMembers"]["playTable.public"]
        gm_partition = runtime_context["inlineMembers"]["playTable.gm"]
        public_text = json.dumps(public_partition, ensure_ascii=False)
        gm_text = json.dumps(gm_partition, ensure_ascii=False)
        serialized_context = json.dumps(runtime_context, ensure_ascii=False)
        assert "PUBLIC_PHASE4_CANARY" in public_text
        assert "GM_PHASE4_CANARY" not in public_text
        assert "GM_PHASE4_CANARY" in gm_text
        assert "PRIVATE_PHASE4_ACTION_CANARY" in json.dumps(turn_payload)
        assert f'"seat":"{player_one_key}"' in json.dumps(
            turn_payload,
            separators=(",", ":"),
        )
        snapshot_sheets = {
            member["sheet"]["name"] for member in runtime_context["tableState"]["party"]
        }
        assert snapshot_sheets == {
            card.sheet["name"] for card in first_cards.values()
        }
        assert runtime_context["tableState"]["safety"] == {
            "items": [
                "Fade: drowning",
                "Host source marker",
                "Player one source marker",
                "Player two source marker",
                "Veil: mirrors",
            ]
        }
        assert "safety_notes" not in serialized_context
        assert all(account.id not in serialized_context for account in (host, player_one, player_two))
        assert all(
            account.qq_user_id not in serialized_context
            for account in (host, player_one, player_two)
        )
        assert all(
            seat.id not in serialized_context
            for seat in app.state.play_table_seat_store.seats_for(first.id)
        )
        assert all(raw not in serialized_context for raw in safety_notes.values())
        settled_artifact_id = _run_artifact_id(app, first_link.run_id)
        assert settled_artifact_id != initial_artifact_id

        player_one_seat = app.state.play_table_seat_store.get_by_player(
            first.id,
            player_one.id,
        )
        departed = client.post(
            f"/platform/api/tables/{first.id}/departures",
            json={"seatId": player_one_seat.id},
        )
        assert departed.status_code == 201
        assert [option["kind"] for option in departed.json()["options"]] == [
            "departed",
            "died",
        ]
        departed_completion = client.post(
            f"/platform/api/tables/{first.id}/departures/confirm",
            json={"selection": 1},
        )
        assert departed_completion.status_code == 200
        assert departed_completion.json()["kind"] == "departed"
        assert departed_completion.json()["belowMinimum"] is True
        assert _memorial_kind(app, first_cards[player_one.id].id, first.id) == "departed"
        assert app.state.play_table_store.get(first.id).status == "active"

        first_suspended = client.post(f"/platform/api/tables/{first.id}/suspend")
        assert first_suspended.status_code == 200
        assert first_suspended.json()["table"]["status"] == "suspended"
        assert first_suspended.json()["summary"] == "FIRST_SUSPEND_SUMMARY_CANARY"
        assert (
            app.state.play_table_store.get(first.id).suspension_summary
            == "FIRST_SUSPEND_SUMMARY_CANARY"
        )

        second = _open_table(app, host.id, scenario.share_code, clock)
        second_cards = _prepare_table(
            app,
            table=second,
            host=host,
            players=(player_one, player_two),
            series_id=series.id,
            rule_version_id=rule_version.id,
            clock=clock,
            label="Second",
        )
        second_started = client.post(f"/platform/api/tables/{second.id}/start")
        assert second_started.status_code == 200
        assert second_started.json()["status"] == "active"
        second_link = app.state.play_table_run_store.get_for_play_table(second.id)
        assert second_link is not None
        assert second_link.run_id != first_link.run_id
        assert len(validation.calls) == 2
        assert len(second_cards) == 3

        second_suspended = client.post(f"/platform/api/tables/{second.id}/suspend")
        assert second_suspended.status_code == 200
        assert second_suspended.json()["table"]["status"] == "suspended"
        resumed = client.post(f"/platform/api/tables/{first.id}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["table"]["status"] == "active"
        assert resumed.json()["runId"] == first_link.run_id
        assert resumed.json()["narrative"] == "FIRST_RESUME_RECAP_CANARY"
        resume_request = [
            request for request in provider.requests if request.purpose == "table-narrative"
        ][4]
        assert "FIRST_SUSPEND_SUMMARY_CANARY" in resume_request.messages[1]["content"]
        assert _run_artifact_id(app, first_link.run_id) == settled_artifact_id

        player_two_seat = app.state.play_table_seat_store.get_by_player(
            first.id,
            player_two.id,
        )
        died = client.post(
            f"/platform/api/tables/{first.id}/departures",
            json={"seatId": player_two_seat.id},
        )
        assert died.status_code == 201
        died_completion = client.post(
            f"/platform/api/tables/{first.id}/departures/confirm",
            json={"selection": 2},
        )
        assert died_completion.status_code == 200
        assert died_completion.json()["kind"] == "died"
        assert died_completion.json()["belowMinimum"] is True
        assert _memorial_kind(app, first_cards[player_two.id].id, first.id) == "died"
        assert app.state.play_table_store.get(first.id).status == "active"
        reduced_audits = [
            audit
            for audit in app.state.play_table_audit_store.list_for_table(first.id)
            if audit.kind == "table_below_minimum_continuing"
        ]
        assert [audit.payload["playerCount"] for audit in reduced_audits] == [2, 1]
        assert all(audit.payload["reason"] == "departure" for audit in reduced_audits)
        final_link = app.state.play_table_run_store.get_for_play_table(first.id)
        assert final_link is not None
        assert final_link.run_id == first_link.run_id
        assert _run_artifact_id(app, final_link.run_id) == settled_artifact_id

        audit_payloads = json.dumps(
            [audit.payload for audit in app.state.play_table_audit_store.list_for_table(first.id)],
            ensure_ascii=False,
        )
        for forbidden in (
            *safety_notes.values(),
            "GM_PHASE4_CANARY",
            "DEPARTED_NARRATIVE_CANARY",
            "DIED_NARRATIVE_CANARY",
            "FIRST_SUSPEND_NARRATIVE_CANARY",
            "FIRST_RESUME_RECAP_CANARY",
        ):
            assert forbidden not in audit_payloads
        assert [
            request.purpose for request in provider.requests if request.purpose == "run"
        ] == ["run"]
