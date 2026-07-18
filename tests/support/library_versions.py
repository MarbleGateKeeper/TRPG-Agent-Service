from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from trpg_service.library.content import ContentEntryService


def publish_content_package_fixture(
    app,
    package_id: str,
    *,
    now: datetime,
    migration_notes: str | None = None,
    major_upgrade: bool = False,
    preserve_previous: bool = False,
):
    package = app.state.content_package_store.get(package_id)
    record = app.state.library_service.publish_content_package_version(
        package.owner_account_id,
        package_id,
        artifact_id=None,
        migration_notes=migration_notes,
        major_upgrade=major_upgrade,
        preserve_previous=preserve_previous,
        now=now,
    )
    document = "background" if package.kind == "background" else "rule-package"
    ContentEntryService(app.state.content_entry_store).persist_document(
        record.id,
        document,
        {"fixture": package.name},
        audience_by_key={"fixture": ["owner"]},
    )
    return record


def publish_scenario_fixture(
    app,
    scenario_id: str,
    *,
    now: datetime,
    rule_stack: Sequence[str] = (),
    background_stack: Sequence[str] = (),
    min_players: int | None = None,
    max_players: int | None = None,
    migration_notes: str | None = None,
    major_upgrade: bool = False,
    preserve_previous: bool = False,
    content: Any | None = None,
    audience_by_key: Mapping[str, Sequence[str]] | None = None,
):
    scenario = app.state.scenario_store.get(scenario_id)
    record = app.state.library_service.publish_scenario_version(
        scenario.owner_account_id,
        scenario_id,
        rule_stack=list(rule_stack),
        background_stack=list(background_stack),
        min_players=min_players,
        max_players=max_players,
        artifact_id=None,
        migration_notes=migration_notes,
        major_upgrade=major_upgrade,
        preserve_previous=preserve_previous,
        now=now,
    )
    payload = content if content is not None else {"meta": {"title": scenario.name}}
    if audience_by_key is not None:
        audiences = audience_by_key
    elif isinstance(payload, Mapping):
        audiences = {key: ["owner"] for key in payload}
    else:
        audiences = {"$": ["owner"]}
    ContentEntryService(app.state.content_entry_store).persist_document(
        record.id,
        "scenario",
        payload,
        audience_by_key=audiences,
    )
    return record
