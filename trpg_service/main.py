import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Depends, FastAPI

from trpg_service.accounts.service import AccountService
from trpg_service.adapters.napcat.broker import NapCatActionBroker
from trpg_service.adapters.napcat.dispatcher import NapCatActionDispatcher
from trpg_service.ai.providers.factory import create_model_provider
from trpg_service.ai.providers.metrics import (
    InstrumentedModelProvider,
    ModelProviderMetrics,
)
from trpg_service.api import (
    artifacts,
    build_workbench,
    home,
    napcat,
    napcat_bindings,
    outbox,
    platform_accounts,
    platform_admin,
    platform_author,
    platform_cards,
    platform_library,
    platform_records,
    platform_tables,
    runs,
    tables,
)
from trpg_service.api.auth import require_admin_token
from trpg_service.build_workbench.context_assembly import (
    resolve_build_model_profile,
)
from trpg_service.build_workbench.sessions import BuildWorkbenchSessionService
from trpg_service.build_workbench.sweeper import sweep_once
from trpg_service.config import Settings, resolve_web_search_openai_config
from trpg_service.diagnostics import (
    build_napcat_runtime_diagnostics,
    build_stage_session_diagnostics,
    storage_diagnostics,
)
from trpg_service.engine_bridge.rule_package import RulePackageVerificationBridge
from trpg_service.engine_bridge.validate import ValidationBridge
from trpg_service.floor.pacing import GmPacingArbiter, ModelPacingArbiter
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.floor.worker import ConversationWorker, ConversationWorkerScheduler
from trpg_service.library.content import ContentEntryService
from trpg_service.library.derive import RowNativePackageDeriver
from trpg_service.library.evolution import EvolutionService
from trpg_service.library.imports import LibraryImportService
from trpg_service.library.publishing import LibraryPublishingService
from trpg_service.library.service import LibraryService
from trpg_service.library.workbench_publish import (
    WorkbenchRevisionLoader,
    WorkbenchSealMaterializer,
)
from trpg_service.logging_setup import configure_logging
from trpg_service.materials import ConfigurableWebSearcher
from trpg_service.operational_reports import build_operational_reports
from trpg_service.records import RecordsService
from trpg_service.retrieval import create_memory_embedding_pipeline
from trpg_service.runners.memory_tools import RunMemoryRecallService
from trpg_service.runners.runtime_context import budget_from_context_window
from trpg_service.runners.tokenizer import ProviderTokenizer
from trpg_service.stage_sessions.author_memory_tools import StageAuthorMemoryTools
from trpg_service.stage_sessions.build_bundle_tools import StageBuildBundleTools
from trpg_service.stage_sessions.build_ledger_tools import StageBuildLedgerTools
from trpg_service.stage_sessions.build_patch_tools import StageBuildPatchTools
from trpg_service.stage_sessions.build_tools import StageBuildTools
from trpg_service.stage_sessions.conversation_tools import StageConversationTools
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.napcat_material_tools import NapCatMaterialTools
from trpg_service.stage_sessions.profile_tools import StageProfileTools
from trpg_service.stage_sessions.profiles import StageProfileProvider
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.tool_registry import ToolRegistry
from trpg_service.stage_sessions.validation import StageJsonValidationBridge
from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools
from trpg_service.storage.accounts import AccountStore, GroupWhitelistStore, WebSessionStore
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.cards import (
    CardAssistMessageStore,
    CardNodeStore,
    CardSnapshotStore,
    CharacterCardStore,
)
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.departures import PlayTableDepartureStore
from trpg_service.storage.evolution_proposals import EvolutionProposalStore
from trpg_service.storage.inbound_events import SqliteInboundEventStore
from trpg_service.storage.inbound_queue import InboundQueueStore
from trpg_service.storage.library import (
    AchievementDefinitionStore,
    CanonNodeStore,
    ContentPackageStore,
    PublishGrantStore,
    ScenarioStore,
    SeriesStore,
)
from trpg_service.storage.outbox import SqliteOutbox
from trpg_service.storage.play_table_runs import (
    PlayTableRunStore,
    ScenarioRunValidationStore,
)
from trpg_service.storage.run_state_store import DatabaseRunStateStore
from trpg_service.storage.runtime_context import NapCatBindingRuntimeContextResolver
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.storage.settlement_decisions import PlayTableSettlementDecisionStore
from trpg_service.storage.settlements import PlayTableSettlementStore
from trpg_service.storage.stage_routes import StageRouteBindingStore
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore
from trpg_service.tables.achievements import AchievementService
from trpg_service.tables.card_assist import CardAssistService
from trpg_service.tables.card_validation import CardMechanicsValidator
from trpg_service.tables.cards import CardService
from trpg_service.tables.departures import TableDepartureService
from trpg_service.tables.rule_stack_artifacts import RuleStackArtifactMaterializer
from trpg_service.tables.run_service import TableRunService
from trpg_service.tables.runtime_context import TableBoundRuntimeContextResolver
from trpg_service.tables.scheduler import OutboxTableNotifier, TableDeadlineScheduler
from trpg_service.tables.service import TableService
from trpg_service.tables.settlement_trigger import TableSettlementService
from trpg_service.tables.visibility import SettlementVisibilityService

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    app.state.main_loop = asyncio.get_running_loop()
    session_service = getattr(app.state, "build_workbench_session_service", None)
    settings = getattr(app.state, "settings", None)
    if session_service is not None and settings is not None:
        sweep_once(
            app.state.engine,
            session_service,
            settings.trpg_artifact_root,
        )
    stop_task = None
    if session_service is not None and settings is not None:
        stop_task = asyncio.create_task(
            _workbench_sweeper_loop(
                app,
                session_service,
                settings.trpg_artifact_root,
            )
        )
    deadline_task = None
    deadline_scheduler = getattr(app.state, "table_deadline_scheduler", None)
    if deadline_scheduler is not None:
        deadline_scheduler.startup_scan(app.state.platform_clock())
        deadline_task = asyncio.create_task(deadline_scheduler.run_forever())
    try:
        yield
    finally:
        if deadline_task is not None:
            deadline_task.cancel()
            try:
                await deadline_task
            except asyncio.CancelledError:
                pass
        if stop_task is not None:
            stop_task.cancel()
            try:
                await stop_task
            except asyncio.CancelledError:
                pass
        close = getattr(getattr(app.state, "model_provider", None), "aclose", None)
        if callable(close):
            await close()
        embedding_close = getattr(
            getattr(app.state, "memory_embedding_pipeline", None),
            "aclose",
            None,
        )
        if callable(embedding_close):
            await embedding_close()


async def _workbench_sweeper_loop(
    app: FastAPI,
    session_service: BuildWorkbenchSessionService,
    artifact_root,
) -> None:
    while True:
        await asyncio.sleep(3600)
        sweep_once(app.state.engine, session_service, artifact_root)


def _dispatch_table_action(app: FastAPI, action: dict) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    asyncio.create_task(app.state.napcat_dispatcher.send_action(action))


def create_app(settings: Settings | None = None) -> FastAPI:
    configure_logging()
    settings = settings or Settings()
    app = FastAPI(title="Obsidian Gate", version="0.1.0", lifespan=_lifespan)
    app.state.settings = settings
    app.state.validation_bridge = ValidationBridge()
    app.state.rule_package_verification_bridge = RulePackageVerificationBridge()
    app.state.napcat_dispatcher = NapCatActionDispatcher()
    app.state.engine = create_sqlite_engine(settings.trpg_db_url)
    create_tables(app.state.engine)
    app.state.memory_embedding_pipeline = create_memory_embedding_pipeline(
        app.state.engine,
        settings,
        loop_getter=lambda: getattr(app.state, "main_loop", None),
    )
    app.state.account_store = AccountStore(app.state.engine)
    app.state.group_whitelist_store = GroupWhitelistStore(app.state.engine)
    app.state.web_session_store = WebSessionStore(app.state.engine)
    app.state.account_service = AccountService(
        app.state.account_store,
        app.state.web_session_store,
    )
    app.state.series_store = SeriesStore(app.state.engine)
    app.state.publish_grant_store = PublishGrantStore(app.state.engine)
    app.state.content_package_store = ContentPackageStore(app.state.engine)
    app.state.scenario_store = ScenarioStore(app.state.engine)
    app.state.canon_node_store = CanonNodeStore(app.state.engine)
    app.state.achievement_definition_store = AchievementDefinitionStore(app.state.engine)
    app.state.content_entry_store = ContentEntryStore(app.state.engine)
    app.state.content_entry_service = ContentEntryService(app.state.content_entry_store)
    app.state.play_table_store = PlayTableStore(app.state.engine)
    app.state.play_table_seat_store = PlayTableSeatStore(app.state.engine)
    app.state.character_card_store = CharacterCardStore(app.state.engine)
    app.state.card_node_store = CardNodeStore(app.state.engine)
    app.state.card_snapshot_store = CardSnapshotStore(app.state.engine)
    app.state.card_assist_message_store = CardAssistMessageStore(app.state.engine)
    app.state.play_table_audit_store = PlayTableAuditStore(app.state.engine)
    app.state.evolution_proposal_store = EvolutionProposalStore(app.state.engine)
    app.state.library_service = LibraryService(
        accounts=app.state.account_store,
        series=app.state.series_store,
        grants=app.state.publish_grant_store,
        content_packages=app.state.content_package_store,
        scenarios=app.state.scenario_store,
        canon_nodes=app.state.canon_node_store,
        achievements=app.state.achievement_definition_store,
    )
    app.state.table_service = TableService(
        accounts=app.state.account_store,
        account_service=app.state.account_service,
        groups=app.state.group_whitelist_store,
        library=app.state.library_service,
        tables=app.state.play_table_store,
        seats=app.state.play_table_seat_store,
        cards=app.state.character_card_store,
        snapshots=app.state.card_snapshot_store,
    )
    app.state.play_table_run_store = PlayTableRunStore(app.state.engine)
    app.state.scenario_run_validation_store = ScenarioRunValidationStore(app.state.engine)
    app.state.table_run_service = TableRunService(
        engine=app.state.engine,
        artifact_root=settings.trpg_artifact_root,
        table_service=app.state.table_service,
        content=app.state.content_entry_service,
        validation_bridge=app.state.validation_bridge,
        audits=app.state.play_table_audit_store,
        run_links=app.state.play_table_run_store,
        validation_cache=app.state.scenario_run_validation_store,
        rule_artifacts=RuleStackArtifactMaterializer(
            engine=app.state.engine,
            artifact_root=settings.trpg_artifact_root,
            content=app.state.content_entry_service,
            rule_package_verification_bridge=(
                app.state.rule_package_verification_bridge
            ),
        ),
    )
    app.state.outbox = SqliteOutbox(app.state.engine)
    app.state.library_import_service = LibraryImportService(
        engine=app.state.engine,
        artifact_root=settings.trpg_artifact_root,
        library=app.state.library_service,
        content=app.state.content_entry_service,
    )
    app.state.library_publishing_service = LibraryPublishingService(
        library=app.state.library_service,
        content=app.state.content_entry_service,
        artifact_root=settings.trpg_artifact_root,
        validation_bridge=app.state.validation_bridge,
        rule_verification_bridge=app.state.rule_package_verification_bridge,
    )
    app.state.row_native_package_deriver = RowNativePackageDeriver(
        artifact_root=settings.trpg_artifact_root,
        entries=app.state.content_entry_store,
        content_packages=app.state.content_package_store,
        scenarios=app.state.scenario_store,
    )
    app.state.workbench_seal_materializer = WorkbenchSealMaterializer(
        accounts=app.state.account_store,
        library=app.state.library_service,
        content=app.state.content_entry_service,
    )
    app.state.workbench_revision_loader = WorkbenchRevisionLoader(
        library=app.state.library_service,
        content=app.state.content_entry_service,
    )
    app.state.platform_clock = lambda: datetime.now(UTC)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    app.state.napcat_broker = NapCatActionBroker(app.state.napcat_dispatcher)
    app.state.inbound_queue = InboundQueueStore(app.state.engine)
    recovered = app.state.inbound_queue.recover_stale_processing()
    if recovered["requeuedEvents"] or recovered["failedJobs"]:
        logger.warning(
            "startup recovery: requeued %s inbound events, failed %s stale jobs",
            recovered["requeuedEvents"],
            recovered["failedJobs"],
        )
    model_metrics = ModelProviderMetrics()
    raw_model_provider = create_model_provider(settings)
    build_model_profile = resolve_build_model_profile(
        provider_id=settings.model_provider.strip().casefold() or "unknown",
        model_id=settings.openai_model.strip()
        or settings.model_provider.strip().casefold()
        or "unknown",
        provider_context_window=_provider_context_window(raw_model_provider),
        operator_context_window=settings.build_model_context_window_tokens,
        operator_request_cap=settings.build_model_request_token_cap,
        operator_max_output=settings.build_model_max_output_tokens,
    )
    model_provider = InstrumentedModelProvider(
        raw_model_provider,
        model_metrics,
    )
    app.state.model_provider = model_provider
    app.state.model_metrics = model_metrics
    app.state.card_assist_service = CardAssistService(
        provider=model_provider,
        table_service=app.state.table_service,
        messages=app.state.card_assist_message_store,
        content_entries=app.state.content_entry_store,
        audits=app.state.play_table_audit_store,
        loop_getter=lambda: getattr(app.state, "main_loop", None),
    )
    app.state.card_service = CardService(
        cards=app.state.character_card_store,
        table_service=app.state.table_service,
        validator=CardMechanicsValidator(app.state.play_table_audit_store),
        nodes=app.state.card_node_store,
        fitness_checker=app.state.card_assist_service,
    )
    app.state.table_run_service.completion_bridge = (
        app.state.card_assist_service._complete_from_sync_context
    )
    app.state.play_table_departure_store = PlayTableDepartureStore(app.state.engine)
    app.state.table_departure_service = TableDepartureService(
        engine=app.state.engine,
        artifact_root=settings.trpg_artifact_root,
        table_service=app.state.table_service,
        card_service=app.state.card_service,
        completion_bridge=app.state.card_assist_service._complete_from_sync_context,
        audits=app.state.play_table_audit_store,
    )
    app.state.play_table_settlement_decision_store = PlayTableSettlementDecisionStore(
        app.state.engine
    )
    app.state.play_table_settlement_store = PlayTableSettlementStore(app.state.engine)
    app.state.achievement_service = AchievementService(
        engine=app.state.engine,
        completion_bridge=app.state.card_assist_service._complete_from_sync_context,
        audits=app.state.play_table_audit_store,
    )
    app.state.evolution_service = EvolutionService(
        engine=app.state.engine,
        completion_bridge=app.state.card_assist_service._complete_from_sync_context,
        audits=app.state.play_table_audit_store,
        library=app.state.library_service,
        content=app.state.content_entry_service,
    )
    app.state.table_settlement_service = TableSettlementService(
        engine=app.state.engine,
        artifact_root=settings.trpg_artifact_root,
        table_service=app.state.table_service,
        completion_bridge=app.state.card_assist_service._complete_from_sync_context,
        audits=app.state.play_table_audit_store,
        card_service=app.state.card_service,
        achievement_service=app.state.achievement_service,
        evolution_service=app.state.evolution_service,
    )
    app.state.settlement_visibility_service = SettlementVisibilityService(
        engine=app.state.engine,
        artifact_root=settings.trpg_artifact_root,
    )
    app.state.records_service = RecordsService(
        engine=app.state.engine,
        artifact_root=settings.trpg_artifact_root,
        visibility=app.state.settlement_visibility_service,
    )
    app.state.table_deadline_scheduler = TableDeadlineScheduler(
        tables=app.state.play_table_store,
        seats=app.state.play_table_seat_store,
        notifier=OutboxTableNotifier(
            accounts=app.state.account_store,
            outbox=app.state.outbox,
            dispatch=lambda action: _dispatch_table_action(app, action),
        ),
        clock=lambda: app.state.platform_clock(),
        departure_expirer=app.state.table_departure_service.expire_pending,
        settlement_expirer=app.state.table_settlement_service.expire_pending,
    )
    web_search_openai_config = resolve_web_search_openai_config(settings)
    web_searcher = ConfigurableWebSearcher(
        provider=settings.web_search_provider,
        endpoint_url=settings.web_search_endpoint_url,
        api_key=settings.web_search_api_key,
        openai_base_url=web_search_openai_config.base_url,
        openai_api_key=web_search_openai_config.api_key,
        openai_model=web_search_openai_config.model,
        timeout_sec=web_search_openai_config.timeout_sec,
    )
    stage_profile_provider = StageProfileProvider()
    stage_material_tools = StageMaterialTools(
        app.state.engine,
        web_searcher=web_searcher.search,
        artifact_root=settings.trpg_artifact_root,
    )
    napcat_material_tools = NapCatMaterialTools(app.state.napcat_broker)
    stage_tool_providers = [
        StageWorkspaceTools(
            engine=app.state.engine,
            artifact_root=settings.trpg_artifact_root,
        ),
        StageConversationTools(app.state.engine),
        StageProfileTools(stage_profile_provider),
        StageBuildTools(
            validation_bridge=StageJsonValidationBridge(
                app.state.validation_bridge,
                settings.trpg_artifact_root / ".stage-validation",
            )
        ),
        StageBuildPatchTools(),
        StageBuildBundleTools(
            engine=app.state.engine,
            artifact_root=settings.trpg_artifact_root,
            validation_bridge=app.state.validation_bridge,
            rule_package_verification_bridge=app.state.rule_package_verification_bridge,
        ),
        StageBuildLedgerTools(),
        StageAuthorMemoryTools(
            engine=app.state.engine,
            artifact_root=settings.trpg_artifact_root,
            embedding_pipeline=app.state.memory_embedding_pipeline,
        ),
        stage_material_tools,
        napcat_material_tools,
        RunStageTools(
            app.state.engine,
            artifact_root=settings.trpg_artifact_root,
            validation_bridge=StageJsonValidationBridge(
                app.state.validation_bridge,
                settings.trpg_artifact_root / ".stage-validation",
            ),
        ),
    ]
    stage_tool_registry = ToolRegistry.collect(stage_tool_providers)
    app.state.stage_session_service = InMemoryStageSessionService(
        provider=model_provider,
        engine=app.state.engine,
        tool_handlers=stage_tool_registry.handlers(),
        tool_specs=stage_tool_registry.specs(),
        tool_input_schemas=stage_tool_registry.input_schemas(),
        tool_stage_allowlists=stage_tool_registry.stage_allowlists(),
        stage_profiles=stage_profile_provider,
        build_model_profile=build_model_profile,
    )
    app.state.build_workbench_session_service = BuildWorkbenchSessionService(app.state.engine)
    app.state.run_memory_recall_service = RunMemoryRecallService(
        app.state.engine,
        settings.trpg_artifact_root,
        embedding_pipeline=app.state.memory_embedding_pipeline,
    )
    app.state.floor_runtime = FloorRuntime(
        provider=model_provider,
        outbox=app.state.outbox,
        context_resolver=NapCatBindingRuntimeContextResolver(app.state.engine),
        artifact_path_resolver=DatabaseArtifactPathResolver(
            app.state.engine,
            settings.trpg_artifact_root,
        ),
        material_reader=lambda request: stage_material_tools.read_material(request, {}),
        web_searcher=web_searcher.search,
        run_budget=budget_from_context_window(settings.model_context_window_tokens),
        run_turn_context_resolver=TableBoundRuntimeContextResolver(
            app.state.engine,
            merged_safety_view=app.state.table_service.merged_safety_view,
            tokenizer=ProviderTokenizer(model_provider),
        ),
        memory_recaller=app.state.run_memory_recall_service.recall,
        run_state_store=DatabaseRunStateStore(app.state.engine, settings.trpg_artifact_root),
        stage_session_service=app.state.stage_session_service,
        public_base_url=settings.public_base_url,
        stage_route_store=StageRouteBindingStore(app.state.engine),
        seat_binding_store=SeatBindingStore(app.state.engine),
        inbound_event_store=SqliteInboundEventStore(app.state.engine),
        account_service=app.state.account_service,
        table_service=app.state.table_service,
        table_run_service=app.state.table_run_service,
        table_departure_service=app.state.table_departure_service,
        table_settlement_service=app.state.table_settlement_service,
        platform_clock=lambda: app.state.platform_clock(),
    )
    pacing_model_arbiter = (
        ModelPacingArbiter(
            provider=model_provider,
            min_confidence=settings.qq_pacing_model_min_confidence,
        )
        if settings.qq_pacing_model_enabled
        else None
    )
    app.state.conversation_worker = ConversationWorker(
        store=app.state.inbound_queue,
        runtime=app.state.floor_runtime,
        dispatcher=app.state.napcat_dispatcher,
        arbiter=GmPacingArbiter(
            quiet_window_sec=settings.qq_pacing_quiet_window_sec,
            model_arbiter=pacing_model_arbiter,
        ),
    )
    app.state.conversation_worker_scheduler = ConversationWorkerScheduler(
        app.state.conversation_worker
    )
    app.include_router(artifacts.router)
    app.include_router(build_workbench.router)
    app.include_router(platform_accounts.router)
    app.include_router(platform_admin.router)
    app.include_router(platform_author.router)
    app.include_router(platform_cards.router)
    app.include_router(platform_library.router)
    app.include_router(platform_records.router)
    app.include_router(platform_tables.router)
    home.mount_frontend_assets(app)
    app.include_router(home.router)
    app.include_router(tables.router)
    app.include_router(runs.router)
    app.include_router(outbox.router)
    app.include_router(napcat_bindings.router)
    app.include_router(napcat.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/diagnostics", dependencies=[Depends(require_admin_token)])
    def diagnostics() -> dict:
        return {
            "status": "ok",
            "service": "Obsidian Gate",
            "model": {
                "provider": settings.model_provider,
                "baseUrl": settings.openai_base_url,
                "model": settings.openai_model,
                "timeoutSec": settings.openai_timeout_sec,
                "apiKeyConfigured": bool(settings.openai_api_key),
                "responseCacheEnabled": settings.model_response_cache_enabled,
                "runOverride": _model_run_override(settings),
                "runtime": app.state.model_metrics.snapshot(),
            },
            "webSearch": {
                "provider": settings.web_search_provider,
                "enabled": _web_search_enabled(settings),
                "apiKeyConfigured": bool(settings.web_search_api_key),
                "openaiApiKeyConfigured": bool(web_search_openai_config.api_key),
                "usesDedicatedOpenAIConfig": (web_search_openai_config.uses_dedicated_config),
            },
            "napcat": {
                "accessTokenConfigured": bool(settings.napcat_access_token),
                **build_napcat_runtime_diagnostics(
                    app.state.engine,
                    dispatcher=app.state.napcat_dispatcher,
                    broker=app.state.napcat_broker,
                    scheduler=app.state.conversation_worker_scheduler,
                ),
            },
            "storage": storage_diagnostics(settings),
            "stageSessions": build_stage_session_diagnostics(app.state.engine),
            "operations": build_operational_reports(app.state.engine),
        }

    return app


def _provider_context_window(provider) -> int | None:
    current = provider
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        value = getattr(current, "context_window_tokens", None)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        current = getattr(current, "inner", None) or getattr(
            current,
            "default_provider",
            None,
        )
    return None


def _model_run_override(settings: Settings) -> dict:
    enabled = any(
        [
            settings.run_openai_base_url,
            settings.run_openai_api_key,
            settings.run_openai_model,
            settings.run_openai_timeout_sec is not None,
        ]
    )
    return {
        "enabled": enabled,
        "baseUrl": settings.run_openai_base_url or settings.openai_base_url,
        "model": settings.run_openai_model or settings.openai_model,
        "apiKeyConfigured": bool(settings.run_openai_api_key or settings.openai_api_key),
    }


def _web_search_enabled(settings: Settings) -> bool:
    provider = settings.web_search_provider.strip().casefold()
    if provider == "openai-responses":
        config = resolve_web_search_openai_config(settings)
        return bool(config.api_key and config.model)
    return bool(settings.web_search_endpoint_url)
