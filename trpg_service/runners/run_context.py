import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from trpg_service.artifact_packages.addressing import (
    run_state_member_id,
)
from trpg_service.artifact_packages.models import ArtifactPackageError, AudienceContext
from trpg_service.artifact_packages.reader import ArtifactPackageReader

RUN_WORLD_SOURCE_DISCIPLINE = (
    "Run-world is not a one-message Q&A bot. For meaningful time movement, "
    "simulate world/NPC/faction clocks before presenting. "
    "In short: simulate before presenting. "
    "Use resolve_rule for heavy or vendored rules; Do not calculate heavy rule "
    "outcomes yourself. "
    "Persist durable changes through runStatePatch edits, including "
    "worldState.overlay, contentExtensions, and ruleTrace entries. "
    "Route output through structured public/private/audit deliveries; "
    "unroutable private content must be withheld, never downgraded to public. "
)


class RunContextError(RuntimeError):
    pass


def _run_audience() -> AudienceContext:
    return AudienceContext(group_id="run", roles=frozenset({"group", "gm", "audit"}))


def load_run_state(run_state_path: str | Path) -> dict:
    path = Path(run_state_path)
    if path.is_file():
        try:
            with ZipFile(path, "r") as archive:
                names = set(archive.namelist())
                if "package.json" in names:
                    reader = ArtifactPackageReader(path)
                    audience = _run_audience()
                    capabilities = reader.manifest().capabilities
                    public_state = reader.read_member(
                        run_state_member_id(capabilities, "public"),
                        audience,
                    ).json
                    gm_payload = reader.read_member(
                        run_state_member_id(capabilities, "gm"),
                        audience,
                    ).json
                    public_log = reader.read_member(
                        run_state_member_id(capabilities, "session_log"),
                        audience,
                    ).json
                    history_summary = None
                    try:
                        history_summary = reader.read_member(
                            run_state_member_id(capabilities, "history_summary"),
                            audience,
                        ).json
                    except ArtifactPackageError:
                        history_summary = None
                    from trpg_service.storage.run_artifacts import (
                        _merge_or_passthrough_run_state,
                    )

                    merged = _merge_or_passthrough_run_state(
                        public_state,
                        gm_payload,
                        public_log if isinstance(public_log, list) else [],
                    )
                    if isinstance(history_summary, dict):
                        merged["historySummary"] = history_summary
                    return merged
        except ArtifactPackageError as exc:
            raise RunContextError(f"run state package is unreadable: {path}: {exc}") from exc
        except (BadZipFile, OSError):
            pass
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RunContextError(f"could not read run state: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RunContextError(f"run state is not valid JSON: {path}") from exc
