import json
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile


class RunContextError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreparedBundleContext:
    bundle_type: str
    manifest: dict
    scenario: dict
    session: dict
    run_state: dict


def _read_json_member(archive: ZipFile, member: str) -> dict:
    try:
        return json.loads(archive.read(member).decode("utf-8"))
    except KeyError as exc:
        raise RunContextError(f"prepared bundle is missing {member}") from exc


def load_prepared_bundle_context(bundle_path: str | Path) -> PreparedBundleContext:
    with ZipFile(bundle_path, "r") as archive:
        manifest = _read_json_member(archive, "manifest.json")
        if manifest.get("bundleType") != "prepared":
            raise RunContextError("bundle is not a prepared bundle")
        primary = manifest.get("primary") or {}
        carried_scenario = manifest.get("carriedScenario") or {}
        live_save = manifest.get("liveSave") or {}
        session_file = primary.get("file")
        scenario_file = carried_scenario.get("file")
        run_file = live_save.get("file")
        if not session_file or not scenario_file or not run_file:
            raise RunContextError("prepared bundle manifest must include session, scenario, and run")
        return PreparedBundleContext(
            bundle_type="prepared",
            manifest=manifest,
            scenario=_read_json_member(archive, scenario_file),
            session=_read_json_member(archive, session_file),
            run_state=_read_json_member(archive, run_file),
        )


def load_run_state(run_state_path: str | Path) -> dict:
    path = Path(run_state_path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RunContextError(f"could not read run state: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RunContextError(f"run state is not valid JSON: {path}") from exc
