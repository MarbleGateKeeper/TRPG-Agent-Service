import argparse
import json
from pathlib import Path
import re
import tempfile
from typing import Any
import warnings

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_napcat_job_binding_by_group


def run_offline_napcat_flow(root: str | Path | None = None) -> dict:
    from fastapi.testclient import TestClient

    root_path = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="og-smoke-"))
    root_path.mkdir(parents=True, exist_ok=True)
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{root_path / 'smoke.db'}",
            trpg_artifact_root=root_path / "artifacts",
            trpg_skill_source=_make_fake_skill_source(root_path / "skill-source"),
            model_provider="fake",
            fake_run_response=(
                "〔公开〕The observatory answers.\n"
                "〔私·s1〕Only Lin feels the key warm.\n"
                "〔私·s2〕Only Mara hears the second bell.\n"
                "〔私·s1,s2〕Both keys turn in the hidden lock."
            ),
            fake_build_response=json.dumps(
                {
                    "summary": "A compact observatory mystery ready for table setup.",
                    "proposal": {
                        "briefSpoilerFree": "The old observatory waits under locked stars.",
                        "partySize": {"min": 1, "max": 2, "supportsSolo": True},
                        "castingOptions": [
                            {
                                "id": "keeper",
                                "name": "The Keeper",
                                "descriptionSpoilerFree": (
                                    "A careful witness with keys to the sealed wing."
                                ),
                                "hardRequirements": [
                                    {
                                        "id": "sealed-wing-key",
                                        "text": "Must carry the sealed wing key.",
                                        "mustMention": "sealed wing key",
                                    }
                                ],
                            }
                        ],
                        "difficultyPresets": [
                            {
                                "id": "standard",
                                "name": "Standard",
                                "experienceNote": "Consequences stay visible and playable.",
                            }
                        ],
                        "optionalRules": [],
                    },
                    "questions": [],
                }
            ),
        )
    )
    app.state.floor_runtime.stage_session_service = None
    client = TestClient(app)
    with client.websocket_connect("/ws/napcat") as websocket:
        build = _drive_build(client, websocket)
        prepare = _drive_prepare(client, websocket, build["scenarioBundleId"])
        run = _drive_run(client, websocket, prepare["preparedBundleId"])
    checks = {
        "buildScenarioBundleCreated": bool(build["scenarioBundleId"]),
        "preparedBundleCreated": bool(prepare["preparedBundleId"]),
        "runStarted": bool(run["runId"]),
        "naturalLanguageSettle": run["settleText"] == "结算这一轮",
        "publicAndPrivateDelivery": run["groupActions"] >= 1 and run["privateActions"] >= 1,
        "multiUserPrivateRouting": run["privateRoutes"] == [
            {"userId": 200, "message": "Only Lin feels the key warm."},
            {"userId": 201, "message": "Only Mara hears the second bell."},
            {"userId": 200, "message": "Both keys turn in the hidden lock."},
            {"userId": 201, "message": "Both keys turn in the hidden lock."},
        ],
        "runStatePersisted": bool(run["currentRunArtifactId"]),
    }
    return {
        "ok": all(checks.values()),
        "root": str(root_path),
        "build": build,
        "prepare": prepare,
        "run": run,
        "checks": checks,
    }


def _drive_build(client: Any, websocket) -> dict:
    websocket.send_json(_group_message(100, 200, "/create world Haunted observatory"))
    websocket.receive_json()
    job_id = _active_job_id(client)
    for index in range(5):
        websocket.send_json(
            _group_message(101 + index, 200, "Looks good, accept this milestone.")
        )
        websocket.receive_json()
    websocket.send_json(_group_message(106, 200, "Looks good, export the bundle."))
    confirmed = websocket.receive_json()
    scenario_bundle_id = _extract_artifact_id(confirmed["params"]["message"], "scenarioBundle")
    job = client.get(f"/jobs/{job_id}").json()
    return {
        "jobId": job_id,
        "jobStatus": job["status"],
        "scenarioBundleId": scenario_bundle_id,
        "confirmedMilestones": len(job["checkpoint"].get("confirmedMilestones") or []),
    }


def _drive_prepare(client: Any, websocket, scenario_bundle_id: str) -> dict:
    websocket.send_json(_group_message(200, 200, f"/prepare world {scenario_bundle_id}"))
    websocket.receive_json()
    job_id = _active_job_id(client)
    casting_text = "I want to enter as the investigator with a personal reason."
    character_text = (
        "My character is Lin, a careful investigator carrying the sealed wing key "
        "and looking for a personal reason to enter."
    )
    difficulty_text = "Keep the difficulty standard and readable."
    optional_rules_text = "No optional rules for this table."
    safety_text = "The stop signal is pause; lines are eye injury; veils are romance."
    websocket.send_json(_group_message(201, 200, casting_text))
    websocket.receive_json()
    websocket.send_json(_group_message(202, 200, character_text))
    websocket.receive_json()
    websocket.send_json(_group_message(203, 200, "Yes, that is right."))
    websocket.receive_json()
    websocket.send_json(_group_message(204, 200, difficulty_text))
    websocket.receive_json()
    websocket.send_json(_group_message(205, 200, optional_rules_text))
    websocket.receive_json()
    websocket.send_json(_group_message(206, 200, safety_text))
    websocket.receive_json()
    websocket.send_json(_group_message(207, 200, "Everything looks good, let's start."))
    websocket.receive_json()
    job = client.get(f"/jobs/{job_id}").json()
    events = client.get(f"/jobs/{job_id}/events").json()["events"]
    return {
        "jobId": job_id,
        "jobStatus": job["status"],
        "preparedBundleId": job["outputArtifactIds"][0],
        "sourceTexts": _prepare_source_texts(events),
    }


def _drive_run(client: Any, websocket, prepared_bundle_id: str) -> dict:
    websocket.send_json(_group_message(300, 200, f"/enter world {prepared_bundle_id}"))
    websocket.receive_json()
    binding = client.get("/adapters/napcat/bindings").json()["items"][0]
    websocket.send_json(_group_message(301, 200, "/join"))
    websocket.receive_json()
    websocket.send_json(_group_message(302, 201, "/join"))
    websocket.receive_json()
    websocket.send_json(_group_message(303, 200, "I listen at the sealed wing."))
    websocket.receive_json()
    websocket.send_json(_group_message(304, 201, "I watch the telescope stairs."))
    websocket.receive_json()
    settle_text = "结算这一轮"
    websocket.send_json(_group_message(305, 200, settle_text))
    actions = [websocket.receive_json() for _ in range(5)]
    run = client.get(f"/runs/{binding['runId']}").json()
    return {
        "tableId": binding["tableId"],
        "runId": binding["runId"],
        "currentRunArtifactId": run["currentRunArtifactId"],
        "settleText": settle_text,
        "groupActions": sum(1 for action in actions if action["action"] == "send_group_msg"),
        "privateActions": sum(1 for action in actions if action["action"] == "send_private_msg"),
        "privateRoutes": [
            {
                "userId": action["params"]["user_id"],
                "message": action["params"]["message"],
            }
            for action in actions
            if action["action"] == "send_private_msg"
        ],
    }


def _prepare_source_texts(events: list[dict]) -> dict:
    source_by_kind = {
        "prepare-casting-selected": "casting",
        "prepare-character-draft-submitted": "character",
        "prepare-difficulty-selected": "difficulty",
        "prepare-optional-rules-selected": "optionalRules",
        "prepare-safety-recorded": "safety",
    }
    source_texts: dict[str, str] = {}
    for event in events:
        label = source_by_kind.get(event.get("kind"))
        if label is None:
            continue
        source_text = (event.get("payload") or {}).get("sourceText")
        if isinstance(source_text, str) and source_text:
            source_texts[label] = source_text
    return source_texts


def _make_fake_skill_source(root: Path) -> Path:
    (root / "engine").mkdir(parents=True, exist_ok=True)
    for skill_name in ("build-world", "prepare-world", "run-world"):
        skill_dir = root / "skills" / skill_name
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(skill_name, encoding="utf-8")
    log_file = root / "engine-calls.jsonl"
    (root / "engine" / "validate.py").write_text(
        "import json, sys\n"
        f"open({str(log_file)!r}, 'a', encoding='utf-8').write(json.dumps("
        "{'tool': 'validate', 'args': sys.argv[1:]}, ensure_ascii=False) + '\\n')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    (root / "engine" / "bundle.py").write_text(
        "import json, sys\n"
        f"open({str(log_file)!r}, 'a', encoding='utf-8').write(json.dumps("
        "{'tool': 'bundle', 'args': sys.argv[1:]}, ensure_ascii=False) + '\\n')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    return root


def _group_message(message_id: int, user_id: int, raw_message: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": raw_message,
    }


def _active_job_id(client: Any) -> str:
    with session_scope(client.app.state.engine) as session:
        binding = get_napcat_job_binding_by_group(session, "100")
        if binding is None:
            raise RuntimeError("no active NapCat job binding found")
        return binding.job_id


def _extract_artifact_id(message: str, key: str | None = None) -> str:
    if key is not None:
        keyed_match = re.search(rf"{re.escape(key)}=(art_[0-9a-f]+)", message)
        if keyed_match is not None:
            return keyed_match.group(1)
    visible_match = re.search(r"\bart_[0-9a-f]+\b", message)
    if visible_match is None:
        label = f"{key} artifact id" if key else "artifact id"
        raise RuntimeError(f"{label} not found in message: {message}")
    return visible_match.group(0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run offline NapCat flow smoke.")
    parser.add_argument("--root", help="Optional output root for smoke artifacts.")
    parser.add_argument("--pretty", action="store_true", help="Print indented JSON.")
    args = parser.parse_args()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r"Using `httpx` with `starlette\.testclient` is deprecated.*",
        )
        report = run_offline_napcat_flow(args.root)
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
