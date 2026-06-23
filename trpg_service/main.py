from fastapi import FastAPI

from trpg_service.api import artifacts, jobs, napcat, napcat_bindings, outbox, runs, tables
from trpg_service.ai.providers.factory import create_model_provider
from trpg_service.ai.providers.metrics import (
    InstrumentedModelProvider,
    ModelProviderMetrics,
)
from trpg_service.config import Settings, resolve_web_search_openai_config
from trpg_service.diagnostics import build_stage_session_diagnostics
from trpg_service.engine_bridge.bundle import BundleBridge
from trpg_service.engine_bridge.validate import ValidationBridge
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.materials import ConfigurableWebSearcher
from trpg_service.runners.build_world import BuildMilestoneRunner
from trpg_service.runners.prepare_character import PrepareCharacterRunner
from trpg_service.runners.prepare_menu_selection import PrepareMenuSelectionRunner
from trpg_service.runners.prepare_safety import PrepareSafetyRunner
from trpg_service.stage_sessions.build_bundle_tools import StageBuildBundleTools
from trpg_service.stage_sessions.build_tools import StageBuildTools
from trpg_service.stage_sessions.conversation_tools import StageConversationTools
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.prepare_bundle_tools import StagePrepareBundleTools
from trpg_service.stage_sessions.prepare_draft_tools import StagePrepareDraftTools
from trpg_service.stage_sessions.prepare_player_tools import StagePreparePlayerTools
from trpg_service.stage_sessions.prepare_session_tools import StagePrepareSessionTools
from trpg_service.stage_sessions.prepare_tools import PrepareStageTools
from trpg_service.stage_sessions.profiles import StageProfileProvider
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.tool_specs import default_stage_tool_specs
from trpg_service.stage_sessions.validation import StageJsonValidationBridge
from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.group_job_manager import DatabaseGroupJobManager
from trpg_service.storage.group_run_starter import DatabaseGroupRunStarter
from trpg_service.storage.inbound_events import SqliteInboundEventStore
from trpg_service.storage.outbox import SqliteOutbox
from trpg_service.storage.runtime_context import NapCatBindingRuntimeContextResolver
from trpg_service.storage.run_state_store import DatabaseRunStateStore
from trpg_service.storage.seat_bindings import SeatBindingStore
from trpg_service.storage.stage_routes import StageRouteBindingStore


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="Obsidian Gate", version="0.1.0")
    app.state.settings = settings
    app.state.engine = create_sqlite_engine(settings.trpg_db_url)
    create_tables(app.state.engine)
    model_metrics = ModelProviderMetrics()
    model_provider = InstrumentedModelProvider(
        create_model_provider(settings),
        model_metrics,
    )
    app.state.model_metrics = model_metrics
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
    group_job_manager = DatabaseGroupJobManager(
        app.state.engine,
        settings.trpg_artifact_root,
        build_runner=BuildMilestoneRunner(model_provider, web_searcher=web_searcher.search),
        prepare_character_runner=PrepareCharacterRunner(
            model_provider,
            web_searcher=web_searcher.search,
        ),
        prepare_menu_selection_runner=PrepareMenuSelectionRunner(model_provider),
        prepare_safety_runner=PrepareSafetyRunner(model_provider),
        validation_bridge=ValidationBridge(settings.trpg_skill_source),
        bundle_bridge=BundleBridge(settings.trpg_skill_source),
    )
    group_job_manager.build_runner.material_reader = group_job_manager.read_material
    group_job_manager.prepare_character_runner.material_reader = (
        group_job_manager.read_material
    )
    stage_tool_handlers = StageWorkspaceTools().tool_handlers()
    stage_tool_handlers.update(StageConversationTools(app.state.engine).tool_handlers())
    stage_tool_handlers.update(
        StageBuildTools(
            validation_bridge=StageJsonValidationBridge(
                ValidationBridge(settings.trpg_skill_source),
                settings.trpg_artifact_root / ".stage-validation",
            )
        ).tool_handlers()
    )
    stage_tool_handlers.update(
        StageBuildBundleTools(
            engine=app.state.engine,
            artifact_root=settings.trpg_artifact_root,
            validation_bridge=ValidationBridge(settings.trpg_skill_source),
            bundle_bridge=BundleBridge(settings.trpg_skill_source),
        ).tool_handlers()
    )
    stage_tool_handlers.update(
        StageMaterialTools(
            app.state.engine,
            url_material_fetcher=group_job_manager.url_material_fetcher,
            web_searcher=web_searcher.search,
        ).tool_handlers()
    )
    stage_tool_handlers.update(
        StagePrepareDraftTools(
            validation_bridge=StageJsonValidationBridge(
                ValidationBridge(settings.trpg_skill_source),
                settings.trpg_artifact_root / ".stage-validation",
            )
        ).tool_handlers()
    )
    stage_tool_handlers.update(
        StagePrepareBundleTools(
            engine=app.state.engine,
            artifact_root=settings.trpg_artifact_root,
            validation_bridge=ValidationBridge(settings.trpg_skill_source),
            bundle_bridge=BundleBridge(settings.trpg_skill_source),
        ).tool_handlers()
    )
    stage_tool_handlers.update(StagePreparePlayerTools().tool_handlers())
    stage_tool_handlers.update(StagePrepareSessionTools().tool_handlers())
    stage_tool_handlers.update(PrepareStageTools(app.state.engine).tool_handlers())
    stage_tool_handlers.update(
        RunStageTools(
            app.state.engine,
            artifact_root=settings.trpg_artifact_root,
        ).tool_handlers()
    )
    app.state.stage_session_service = InMemoryStageSessionService(
        provider=model_provider,
        engine=app.state.engine,
        tool_handlers=stage_tool_handlers,
        tool_specs=default_stage_tool_specs(),
        stage_profiles=StageProfileProvider(settings.trpg_skill_source),
    )
    app.state.floor_runtime = FloorRuntime(
        provider=model_provider,
        outbox=SqliteOutbox(app.state.engine),
        context_resolver=NapCatBindingRuntimeContextResolver(app.state.engine),
        artifact_path_resolver=DatabaseArtifactPathResolver(app.state.engine),
        material_reader=group_job_manager.read_material,
        web_searcher=web_searcher.search,
        run_state_store=DatabaseRunStateStore(app.state.engine, settings.trpg_artifact_root),
        group_run_starter=DatabaseGroupRunStarter(app.state.engine, settings.trpg_artifact_root),
        group_job_manager=group_job_manager,
        stage_session_service=app.state.stage_session_service,
        stage_route_store=StageRouteBindingStore(app.state.engine),
        seat_binding_store=SeatBindingStore(app.state.engine),
        inbound_event_store=SqliteInboundEventStore(app.state.engine),
    )
    app.include_router(artifacts.router)
    app.include_router(jobs.router)
    app.include_router(tables.router)
    app.include_router(runs.router)
    app.include_router(outbox.router)
    app.include_router(napcat_bindings.router)
    app.include_router(napcat.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/diagnostics")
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
                "usesDedicatedOpenAIConfig": (
                    web_search_openai_config.uses_dedicated_config
                ),
            },
            "napcat": {
                "accessTokenConfigured": bool(settings.napcat_access_token),
            },
            "storage": {
                "dbUrl": settings.trpg_db_url,
                "artifactRoot": str(settings.trpg_artifact_root),
            },
            "stageSessions": build_stage_session_diagnostics(app.state.engine),
        }

    return app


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


app = create_app()
