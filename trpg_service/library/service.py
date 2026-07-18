from dataclasses import dataclass
from datetime import datetime

from trpg_service.accounts.policy import PublishLevel, can_create_content
from trpg_service.library.visibility import ViewerContext, can_view_subject, viewer_context
from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.library import (
    AchievementDefinitionStore,
    CanonNodeStore,
    ContentPackageStore,
    PublishGrantStore,
    ScenarioStore,
    SeriesStore,
)
from trpg_service.storage.models import (
    AccountRecord,
    AchievementDefinitionRecord,
    CanonNodeRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    PublishGrantRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
)

_EVOLUTION_PROFILES = {"card", "overlay", "full"}
_PACKAGE_KINDS = {"rule", "background"}
_GRANTEE_TYPES = {"account", "group"}


MAX_STACK_ITEMS = 64


class LibraryError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class LibraryWorks:
    series: list[SeriesRecord]
    content_packages: list[ContentPackageRecord]
    scenarios: list[ScenarioRecord]


@dataclass(frozen=True)
class CanonTree:
    series: SeriesRecord
    nodes: list[CanonNodeRecord]


@dataclass(frozen=True)
class LibraryService:
    accounts: AccountStore
    series: SeriesStore
    grants: PublishGrantStore
    content_packages: ContentPackageStore
    scenarios: ScenarioStore
    canon_nodes: CanonNodeStore
    achievements: AchievementDefinitionStore

    def create_series(
        self,
        owner_account_id: str,
        *,
        name: str,
        now: datetime,
        summary: str | None = None,
        default_evolution_profile: str = "full",
    ) -> SeriesRecord:
        self._require_creator(owner_account_id)
        self._validate_evolution_profile(default_evolution_profile)
        return self.series.create(
            owner_account_id=owner_account_id,
            name=name,
            summary=summary,
            default_evolution_profile=default_evolution_profile,
            now=now,
        )

    def create_content_package(
        self,
        owner_account_id: str,
        *,
        name: str,
        kind: str,
        overlay: bool,
        series_id: str | None,
        now: datetime,
        summary: str | None = None,
        source_proposal_id: str | None = None,
    ) -> ContentPackageRecord:
        self._require_creator(owner_account_id)
        if kind not in _PACKAGE_KINDS:
            raise LibraryError("invalid_package_kind")
        if overlay and kind != "background":
            raise LibraryError("invalid_overlay")
        if series_id is not None:
            self._owned_series(owner_account_id, series_id)
        return self.content_packages.create(
            owner_account_id=owner_account_id,
            series_id=series_id,
            kind=kind,
            overlay=overlay,
            name=name,
            summary=summary,
            now=now,
            source_proposal_id=source_proposal_id,
        )

    def publish_content_package_version(
        self,
        owner_account_id: str,
        package_id: str,
        *,
        artifact_id: str | None,
        migration_notes: str | None,
        now: datetime,
        major_upgrade: bool = False,
        preserve_previous: bool = False,
    ) -> ContentPackageVersionRecord:
        self.validate_content_package_publish(owner_account_id, package_id)
        return self.content_packages.publish_version(
            package_id,
            artifact_id=artifact_id,
            migration_notes=migration_notes,
            now=now,
            major_upgrade=major_upgrade,
            preserve_previous=preserve_previous,
        )

    def update_content_package_version_parameters(
        self,
        owner_account_id: str,
        package_id: str,
        version_id: str,
        values: dict,
    ) -> ContentPackageVersionRecord:
        self._require_creator(owner_account_id)
        self._owned_content_package(owner_account_id, package_id)
        try:
            record = self.content_packages.update_version_parameters(
                package_id,
                version_id,
                values,
            )
        except ValueError as error:
            if str(error) == "version_params_locked":
                raise LibraryError("version_params_locked") from error
            raise
        if record is None:
            raise LibraryError("not_found")
        return record

    def create_scenario(
        self,
        owner_account_id: str,
        *,
        name: str,
        series_id: str | None,
        now: datetime,
        summary: str | None = None,
        evolution_profile: str = "card",
    ) -> ScenarioRecord:
        self._require_creator(owner_account_id)
        self._validate_evolution_profile(evolution_profile)
        if series_id is not None:
            self._owned_series(owner_account_id, series_id)
        return self.scenarios.create(
            owner_account_id=owner_account_id,
            series_id=series_id,
            name=name,
            summary=summary,
            evolution_profile=evolution_profile,
            now=now,
        )

    def publish_scenario_version(
        self,
        owner_account_id: str,
        scenario_id: str,
        *,
        rule_stack: list[str],
        background_stack: list[str],
        min_players: int | None,
        max_players: int | None,
        artifact_id: str | None,
        migration_notes: str | None,
        now: datetime,
        major_upgrade: bool = False,
        preserve_previous: bool = False,
    ) -> ScenarioVersionRecord:
        self.validate_scenario_publish(
            owner_account_id,
            scenario_id,
            rule_stack=rule_stack,
            background_stack=background_stack,
            min_players=min_players,
            max_players=max_players,
        )
        return self.scenarios.publish_version(
            scenario_id,
            rule_stack=rule_stack,
            background_stack=background_stack,
            min_players=min_players,
            max_players=max_players,
            artifact_id=artifact_id,
            migration_notes=migration_notes,
            now=now,
            major_upgrade=major_upgrade,
            preserve_previous=preserve_previous,
        )

    def update_scenario_version_parameters(
        self,
        owner_account_id: str,
        scenario_id: str,
        version_id: str,
        values: dict,
    ) -> ScenarioVersionRecord:
        self._require_creator(owner_account_id)
        self._owned_scenario(owner_account_id, scenario_id)
        current = self.scenarios.get_version(version_id)
        if current is None or current.scenario_id != scenario_id:
            raise LibraryError("not_found")
        self._validate_player_count(
            values.get("min_players", current.min_players),
            values.get("max_players", current.max_players),
        )
        try:
            record = self.scenarios.update_version_parameters(
                scenario_id,
                version_id,
                values,
            )
        except ValueError as error:
            if str(error) == "version_params_locked":
                raise LibraryError("version_params_locked") from error
            raise
        if record is None:
            raise LibraryError("not_found")
        return record

    def validate_content_package_publish(
        self,
        owner_account_id: str,
        package_id: str,
        *,
        expected_kind: str | None = None,
    ) -> ContentPackageRecord:
        self._require_creator(owner_account_id)
        package = self._owned_content_package(owner_account_id, package_id)
        if expected_kind is not None and package.kind != expected_kind:
            raise LibraryError("invalid_package_kind")
        return package

    def validate_scenario_publish(
        self,
        owner_account_id: str,
        scenario_id: str,
        *,
        rule_stack: list[str],
        background_stack: list[str],
        min_players: int | None,
        max_players: int | None,
    ) -> ScenarioRecord:
        self._require_creator(owner_account_id)
        scenario = self._owned_scenario(owner_account_id, scenario_id)
        self._validate_player_count(min_players, max_players)
        account = self._account(owner_account_id)
        context = viewer_context(account)
        self._validate_stack(rule_stack, "rule", context)
        self._validate_stack(background_stack, "background", context)
        return scenario

    def set_publish_level(
        self,
        owner_account_id: str,
        subject_type: str,
        subject_id: str,
        publish_level: str,
        *,
        now: datetime,
    ) -> SeriesRecord | ScenarioRecord:
        try:
            normalized_level = PublishLevel(publish_level).value
        except ValueError as exc:
            raise LibraryError("invalid_publish_level") from exc
        self._owned_subject(owner_account_id, subject_type, subject_id)
        if subject_type == "series":
            self.series.set_publish_level(subject_id, normalized_level, now=now)
            return self._owned_series(owner_account_id, subject_id)
        self.scenarios.set_publish_level(subject_id, normalized_level, now=now)
        return self._owned_scenario(owner_account_id, subject_id)

    def set_series_evolution_profile(
        self,
        owner_account_id: str,
        series_id: str,
        profile: str,
        *,
        now: datetime,
    ) -> SeriesRecord:
        self._require_creator(owner_account_id)
        self._validate_evolution_profile(profile)
        self._owned_series(owner_account_id, series_id)
        self.series.set_default_evolution_profile(series_id, profile, now=now)
        return self._owned_series(owner_account_id, series_id)

    def set_scenario_evolution_profile(
        self,
        owner_account_id: str,
        scenario_id: str,
        profile: str,
        *,
        now: datetime,
    ) -> ScenarioRecord:
        self._require_creator(owner_account_id)
        self._validate_evolution_profile(profile)
        self._owned_scenario(owner_account_id, scenario_id)
        self.scenarios.set_evolution_profile(scenario_id, profile, now=now)
        return self._owned_scenario(owner_account_id, scenario_id)

    def grant_subject(
        self,
        owner_account_id: str,
        subject_type: str,
        subject_id: str,
        *,
        grantee_type: str,
        grantee_id: str,
        now: datetime,
    ) -> PublishGrantRecord:
        self._owned_subject(owner_account_id, subject_type, subject_id)
        if grantee_type not in _GRANTEE_TYPES:
            raise LibraryError("invalid_grantee")
        return self.grants.grant(
            subject_type=subject_type,
            subject_id=subject_id,
            grantee_type=grantee_type,
            grantee_id=grantee_id,
            now=now,
        )

    def revoke_subject(
        self,
        owner_account_id: str,
        subject_type: str,
        subject_id: str,
        *,
        grantee_type: str,
        grantee_id: str,
    ) -> bool:
        self._owned_subject(owner_account_id, subject_type, subject_id)
        return self.grants.revoke(
            subject_type=subject_type,
            subject_id=subject_id,
            grantee_type=grantee_type,
            grantee_id=grantee_id,
        )

    def list_works(self, owner_account_id: str) -> LibraryWorks:
        self._account(owner_account_id)
        return LibraryWorks(
            series=self.series.list_by_owner(owner_account_id),
            content_packages=self.content_packages.list_by_owner(owner_account_id),
            scenarios=self.scenarios.list_by_owner(owner_account_id),
        )

    def create_canon_node(
        self,
        owner_account_id: str,
        series_id: str,
        *,
        parent_id: str | None,
        title: str,
        anchored_stack: list[str],
        accumulated_overlays: list[str],
        now: datetime,
        summary: str | None = None,
        state_delta: dict | None = None,
        openable: bool = False,
        source_table_id: str | None = None,
        source_proposal_id: str | None = None,
    ) -> CanonNodeRecord:
        self._require_creator(owner_account_id)
        series = self._owned_series(owner_account_id, series_id)
        context = viewer_context(self._account(owner_account_id))
        self._validate_stack(anchored_stack, None, context)
        self._validate_overlay_stack(accumulated_overlays, context)
        if parent_id is not None:
            try:
                self.canon_nodes.path_to_root(parent_id)
            except ValueError as exc:
                if str(exc) == "canon_depth_exceeded":
                    raise LibraryError("canon_depth_exceeded") from exc
                raise LibraryError("invalid_parent") from exc
        try:
            node = self.canon_nodes.create_node(
                series_id=series_id,
                parent_id=parent_id,
                title=title,
                summary=summary,
                state_delta=state_delta,
                openable=openable,
                source_table_id=source_table_id,
                source_proposal_id=source_proposal_id,
                anchored_stack=anchored_stack,
                accumulated_overlays=accumulated_overlays,
                now=now,
            )
        except ValueError as exc:
            if str(exc) == "invalid_parent":
                raise LibraryError("invalid_parent") from exc
            raise
        if parent_id is None and series.mainline_node_id is None:
            self.series.set_mainline_node(series_id, node.id, now=now)
        return node

    def list_visible_series(self, context: ViewerContext) -> list[SeriesRecord]:
        return [
            record
            for record in self.series.list_all()
            if can_view_subject(
                record,
                self.grants.grants_for_subject("series", record.id),
                context,
            )
        ]

    def list_visible_scenarios(self, context: ViewerContext) -> list[ScenarioRecord]:
        return [
            record
            for record in self.scenarios.list_all()
            if can_view_subject(
                record,
                self.grants.grants_for_subject("scenario", record.id),
                context,
            )
        ]

    def get_visible_series(self, context: ViewerContext, series_id: str) -> SeriesRecord:
        record = self.series.get(series_id)
        if record is None or not can_view_subject(
            record,
            self.grants.grants_for_subject("series", series_id),
            context,
        ):
            raise LibraryError("not_found")
        return record

    def get_visible_scenario(self, context: ViewerContext, scenario_id: str) -> ScenarioRecord:
        record = self.scenarios.get(scenario_id)
        if record is None or not can_view_subject(
            record,
            self.grants.grants_for_subject("scenario", scenario_id),
            context,
        ):
            raise LibraryError("not_found")
        return record

    def set_canon_openable(
        self,
        owner_account_id: str,
        node_id: str,
        openable: bool,
        *,
        now: datetime,
    ) -> CanonNodeRecord:
        node = self.canon_nodes.get(node_id)
        if node is None:
            raise LibraryError("not_found")
        self._owned_series(owner_account_id, node.series_id)
        self.canon_nodes.set_openable(node_id, openable, now=now)
        updated = self.canon_nodes.get(node_id)
        if updated is None:
            raise LibraryError("not_found")
        return updated

    def set_mainline_node(
        self,
        owner_account_id: str,
        series_id: str,
        node_id: str,
        *,
        now: datetime,
    ) -> SeriesRecord:
        self._owned_series(owner_account_id, series_id)
        node = self.canon_nodes.get(node_id)
        if node is None or node.series_id != series_id:
            raise LibraryError("invalid_node")
        self.series.set_mainline_node(series_id, node_id, now=now)
        return self._owned_series(owner_account_id, series_id)

    def get_canon_tree(
        self,
        owner_account_id: str,
        series_id: str,
    ) -> CanonTree:
        series = self._owned_series(owner_account_id, series_id)
        records = self.canon_nodes.list_by_series(series_id)
        children: dict[str | None, list[CanonNodeRecord]] = {}
        for record in records:
            children.setdefault(record.parent_id, []).append(record)
        ordered: list[CanonNodeRecord] = []

        def append_branch(node: CanonNodeRecord) -> None:
            ordered.append(node)
            for child in children.get(node.id, []):
                append_branch(child)

        for root in children.get(None, []):
            append_branch(root)
        return CanonTree(series=series, nodes=ordered)

    def delete_canon_node(
        self,
        owner_account_id: str,
        node_id: str,
        *,
        now: datetime,
    ) -> bool:
        node = self.canon_nodes.get(node_id)
        if node is None:
            raise LibraryError("not_found")
        series = self._owned_series(owner_account_id, node.series_id)
        try:
            removed = self.canon_nodes.delete_leaf(node_id)
        except ValueError as exc:
            if str(exc) == "canon_node_has_children":
                raise LibraryError("canon_node_has_children") from exc
            raise
        if removed and series.mainline_node_id == node_id:
            self.series.set_mainline_node(series.id, None, now=now)
        return removed

    def create_achievement(
        self,
        owner_account_id: str,
        *,
        scope_type: str,
        scope_id: str,
        name: str,
        condition_text: str,
        hidden: bool,
        now: datetime,
    ) -> AchievementDefinitionRecord:
        self._require_creator(owner_account_id)
        self._owned_subject(owner_account_id, scope_type, scope_id)
        return self.achievements.create(
            scope_type=scope_type,
            scope_id=scope_id,
            name=name,
            condition_text=condition_text,
            hidden=hidden,
            now=now,
        )

    def list_achievements(
        self,
        owner_account_id: str,
        *,
        scope_type: str,
        scope_id: str,
    ) -> list[AchievementDefinitionRecord]:
        self._owned_subject(owner_account_id, scope_type, scope_id)
        return self.achievements.list_for_scope(scope_type, scope_id)

    def delete_achievement(
        self,
        owner_account_id: str,
        definition_id: str,
    ) -> bool:
        definition = self.achievements.get(definition_id)
        if definition is None:
            raise LibraryError("not_found")
        self._owned_subject(
            owner_account_id,
            definition.scope_type,
            definition.scope_id,
        )
        return self.achievements.delete(definition_id)

    def _account(self, account_id: str) -> AccountRecord:
        account = self.accounts.get_by_id(account_id)
        if account is None:
            raise LibraryError("not_found")
        return account

    def _require_creator(self, account_id: str) -> AccountRecord:
        account = self._account(account_id)
        if not can_create_content(can_create=account.can_create, status=account.status):
            raise LibraryError("creator_capability_required")
        return account

    def require_creator(self, account_id: str) -> AccountRecord:
        return self._require_creator(account_id)

    def _owned_series(self, owner_account_id: str, series_id: str) -> SeriesRecord:
        record = self.series.get(series_id)
        if record is None or record.owner_account_id != owner_account_id:
            raise LibraryError("not_found")
        return record

    def _owned_content_package(
        self,
        owner_account_id: str,
        package_id: str,
    ) -> ContentPackageRecord:
        record = self.content_packages.get(package_id)
        if record is None or record.owner_account_id != owner_account_id:
            raise LibraryError("not_found")
        return record

    def _owned_scenario(self, owner_account_id: str, scenario_id: str) -> ScenarioRecord:
        record = self.scenarios.get(scenario_id)
        if record is None or record.owner_account_id != owner_account_id:
            raise LibraryError("not_found")
        return record

    def _owned_subject(
        self,
        owner_account_id: str,
        subject_type: str,
        subject_id: str,
    ) -> SeriesRecord | ScenarioRecord:
        if subject_type == "series":
            return self._owned_series(owner_account_id, subject_id)
        if subject_type == "scenario":
            return self._owned_scenario(owner_account_id, subject_id)
        raise LibraryError("not_found")

    def _validate_stack(
        self,
        version_ids: list[str],
        expected_kind: str | None,
        context: ViewerContext,
    ) -> None:
        if len(version_ids) > MAX_STACK_ITEMS:
            raise LibraryError("stack_too_large")
        for version_id in version_ids:
            version = self.content_packages.get_version(version_id)
            package = self.content_packages.get(version.package_id) if version is not None else None
            if (
                version is None
                or package is None
                or (expected_kind is not None and package.kind != expected_kind)
                or not self._can_view_content_package(package, context)
            ):
                raise LibraryError("stack_reference_invalid")

    def _validate_overlay_stack(
        self,
        version_ids: list[str],
        context: ViewerContext,
    ) -> None:
        if len(version_ids) > MAX_STACK_ITEMS:
            raise LibraryError("stack_too_large")
        for version_id in version_ids:
            version = self.content_packages.get_version(version_id)
            package = self.content_packages.get(version.package_id) if version is not None else None
            if (
                version is None
                or package is None
                or package.kind != "background"
                or not package.overlay
                or not self._can_view_content_package(package, context)
            ):
                raise LibraryError("stack_reference_invalid")

    def _can_view_content_package(
        self,
        package: ContentPackageRecord,
        context: ViewerContext,
    ) -> bool:
        if context.account.status != "active":
            return False
        if package.owner_account_id == context.account.id:
            return True
        if package.series_id is None:
            return False
        series = self.series.get(package.series_id)
        if series is None:
            return False
        return can_view_subject(
            series,
            self.grants.grants_for_subject("series", series.id),
            context,
        )

    @staticmethod
    def _validate_player_count(
        min_players: int | None,
        max_players: int | None,
    ) -> None:
        if min_players is not None and min_players < 1:
            raise LibraryError("invalid_player_count")
        if max_players is not None and max_players < 1:
            raise LibraryError("invalid_player_count")
        if min_players is not None and max_players is not None and min_players > max_players:
            raise LibraryError("invalid_player_count")

    @staticmethod
    def _validate_evolution_profile(profile: str) -> None:
        if profile not in _EVOLUTION_PROFILES:
            raise LibraryError("invalid_evolution_profile")
