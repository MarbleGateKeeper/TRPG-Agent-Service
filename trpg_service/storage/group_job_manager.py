from dataclasses import dataclass
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.runners.prepare_lobby import (
    PrepareLobbyError,
    load_scenario_bundle_lobby,
    render_prepare_lobby_message,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    add_job_event,
    complete_napcat_job_binding,
    create_job,
    get_artifact,
    get_job,
    get_napcat_job_binding_by_group,
    list_job_events,
    update_job_checkpoint,
    upsert_napcat_job_binding,
)


@dataclass(frozen=True)
class GroupJobResult:
    ok: bool
    message: str
    job_id: str | None = None


class DatabaseGroupJobManager:
    def __init__(self, engine: Engine, artifact_root: str | Path):
        self.engine = engine
        self.artifact_root = Path(artifact_root)

    def start_build_job(self, group_id: str, user_id: str, brief: str) -> GroupJobResult:
        with session_scope(self.engine) as session:
            checkpoint = {
                "phase": "build-world",
                "step": "onboarding",
                "initiator": {"platform": "napcat", "platformUserId": user_id},
            }
            job = create_job(
                session,
                job_type="build-world",
                status="waiting-for-user",
                checkpoint=checkpoint,
                input_payload={"brief": brief},
            )
            upsert_napcat_job_binding(
                session,
                group_id=group_id,
                job_id=job.id,
                initiator_user_id=user_id,
            )
            return GroupJobResult(
                ok=True,
                job_id=job.id,
                message=(
                    "已开启 build-world 共创任务。\n"
                    f"activeJob={job.id}\n"
                    "step=onboarding"
                ),
            )

    def start_prepare_job(
        self,
        group_id: str,
        user_id: str,
        scenario_bundle_artifact_id: str,
    ) -> GroupJobResult:
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, scenario_bundle_artifact_id)
            if artifact is None:
                return GroupJobResult(
                    ok=False,
                    message=f"找不到 artifact：{scenario_bundle_artifact_id}",
                )
            if artifact.kind != "scenario-bundle" or artifact.bundle_status != "valid":
                return GroupJobResult(
                    ok=False,
                    message="只能用有效的 scenario-bundle 启动 prepare-world。",
                )
            lobby = self._load_lobby_if_available(artifact.path)
            checkpoint = {
                "phase": "prepare-world",
                "step": "lobby",
                "initiator": {"platform": "napcat", "platformUserId": user_id},
            }
            if lobby is not None:
                checkpoint["lobby"] = lobby
            job = create_job(
                session,
                job_type="prepare-world",
                status="waiting-for-user",
                checkpoint=checkpoint,
                input_artifact_ids=[scenario_bundle_artifact_id],
            )
            upsert_napcat_job_binding(
                session,
                group_id=group_id,
                job_id=job.id,
                initiator_user_id=user_id,
            )
            return GroupJobResult(
                ok=True,
                job_id=job.id,
                message=render_prepare_lobby_message(job.id, lobby)
                if lobby is not None
                else (
                    "已开启 prepare-world 入场准备任务。\n"
                    f"activeJob={job.id}\n"
                    "step=lobby"
                ),
            )

    def _load_lobby_if_available(self, artifact_path: str) -> dict | None:
        if artifact_path.startswith("memory://"):
            return None
        try:
            return load_scenario_bundle_lobby(artifact_path).lobby
        except (OSError, PrepareLobbyError):
            return None

    def record_group_input(
        self,
        group_id: str,
        user_id: str,
        message_id: str | None,
        text: str,
    ) -> GroupJobResult | None:
        with session_scope(self.engine) as session:
            binding = get_napcat_job_binding_by_group(session, group_id)
            if binding is None:
                return None
            job = get_job(session, binding.job_id)
            if job is None:
                return None
            role = "initiator" if user_id == binding.initiator_user_id else "coauthor"
            payload = {
                "source": "napcat-group",
                "groupId": group_id,
                "userId": user_id,
                "messageId": message_id,
                "role": role,
                "text": text,
            }
            add_job_event(session, job_id=job.id, kind="user-input", payload=payload)
            if job.type == "prepare-world" and text.strip().startswith("/trpg choose"):
                return self._record_prepare_casting_choice(session, job, payload)
            if job.type == "prepare-world" and text.strip().startswith("/trpg character"):
                return self._record_prepare_character_draft(session, job, payload)
            if job.type == "prepare-world" and text.strip() == "/trpg confirm character":
                return self._confirm_prepare_character(session, job, payload)
            if job.type == "prepare-world" and text.strip().startswith("/trpg difficulty"):
                return self._record_prepare_difficulty(session, job, payload)
            if job.type == "prepare-world" and text.strip().startswith("/trpg optional"):
                return self._record_prepare_optional_rules(session, job, payload)
            if job.type == "prepare-world" and text.strip().startswith("/trpg safety"):
                return self._record_prepare_safety(session, job, payload)
            if job.type == "prepare-world" and text.strip() == "/trpg confirm table":
                return self._confirm_prepare_table(session, job, payload)
            if job.type == "prepare-world":
                if result := self._record_prepare_natural_language(session, job, payload):
                    return result
            update_job_checkpoint(
                session,
                job,
                {
                    **job.checkpoint,
                    "lastInput": payload,
                },
            )
            return GroupJobResult(
                ok=True,
                job_id=job.id,
                message=f"已记录到 activeJob={job.id}",
            )

    def _record_prepare_casting_choice(self, session, job, payload: dict) -> GroupJobResult:
        parts = payload["text"].strip().split()
        checkpoint = job.checkpoint or {}
        if len(parts) != 3 or parts[:2] != ["/trpg", "choose"]:
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="用法：/trpg choose <casting-option-id>",
            )

        casting_option_ref = parts[2]
        lobby = checkpoint.get("lobby") or {}
        casting_options = lobby.get("castingOptions") or []
        option_ids = {
            option.get("id")
            for option in casting_options
            if isinstance(option, dict) and option.get("id")
        }
        event_payload = {
            **payload,
            "castingOptionRef": casting_option_ref,
        }
        if checkpoint.get("step") != "lobby" or casting_option_ref not in option_ids:
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-casting-rejected",
                payload=event_payload,
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message=(
                    f"无法选择 {casting_option_ref}：它不在当前 scenario-bundle 的玩家菜单内。\n"
                    "prepare-world 不会临时发明新演绎；如需新增，请回到 build-world 修订剧本包。"
                ),
            )

        selected_casting = {
            "castingOptionRef": casting_option_ref,
            "selectedBy": {
                "platform": "napcat",
                "platformUserId": payload["userId"],
            },
        }
        add_job_event(
            session,
            job_id=job.id,
            kind="prepare-casting-selected",
            payload={**event_payload, "selectedCasting": selected_casting},
        )
        update_job_checkpoint(
            session,
            job,
            {
                **checkpoint,
                "step": "character-creation",
                "selectedCasting": selected_casting,
                "lastInput": payload,
            },
        )
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=(
                f"已选择演绎选项：{casting_option_ref}\n"
                "step=character-creation\n"
                "请开始提交或创建角色。"
            ),
        )

    def _record_prepare_character_draft(self, session, job, payload: dict) -> GroupJobResult:
        checkpoint = job.checkpoint or {}
        text = payload["text"].strip()
        body = text.removeprefix("/trpg character").strip()
        if checkpoint.get("step") != "character-creation":
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-character-draft-rejected",
                payload={**payload, "reason": "casting-not-selected"},
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="请先完成演绎选择，再提交角色草案。",
            )
        if "|" not in body:
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-character-draft-rejected",
                payload={**payload, "reason": "invalid-format"},
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="用法：/trpg character <角色名> | <角色草案>",
            )

        name, summary = [part.strip() for part in body.split("|", 1)]
        if not name or not summary:
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-character-draft-rejected",
                payload={**payload, "reason": "empty-character-field"},
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="角色名和角色草案都不能为空。",
            )

        selected_casting = checkpoint.get("selectedCasting") or {}
        casting_option_ref = selected_casting.get("castingOptionRef")
        character_draft = {
            "id": f"pc_{uuid4().hex}",
            "name": name,
            "summary": summary,
            "castingOptionRef": casting_option_ref,
            "status": "pending-confirmation",
            "submittedBy": {
                "platform": "napcat",
                "platformUserId": payload["userId"],
            },
        }
        pending_drafts = {
            **(checkpoint.get("pendingCharacterDrafts") or {}),
            payload["userId"]: character_draft,
        }
        add_job_event(
            session,
            job_id=job.id,
            kind="prepare-character-draft-submitted",
            payload={**payload, "characterDraft": character_draft},
        )
        update_job_checkpoint(
            session,
            job,
            {
                **checkpoint,
                "step": "character-confirmation",
                "pendingCharacterDrafts": pending_drafts,
                "lastInput": payload,
            },
        )
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=(
                f"我把 {name} 的角色草案整理好了：{summary}\n"
                "如果这就是你要带进门的人，请回复 /trpg confirm character。"
            ),
        )

    def _confirm_prepare_character(self, session, job, payload: dict) -> GroupJobResult:
        checkpoint = job.checkpoint or {}
        pending_drafts = dict(checkpoint.get("pendingCharacterDrafts") or {})
        draft = pending_drafts.get(payload["userId"])
        if checkpoint.get("step") != "character-confirmation" or draft is None:
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-character-confirm-rejected",
                payload={**payload, "reason": "no-pending-character-draft"},
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="当前没有等待你确认的角色草案。",
            )

        character = {
            "id": draft["id"],
            "name": draft["name"],
            "stats": draft.get("stats") or {},
            "preferences": draft["summary"],
            "castingOptionRef": draft["castingOptionRef"],
        }
        confirmed_characters = [
            character
            for character in checkpoint.get("confirmedCharacters", [])
            if character.get("id") != draft["id"]
        ]
        confirmed_characters.append(character)
        existing_selected_casting = checkpoint.get("selectedCasting", [])
        if not isinstance(existing_selected_casting, list):
            existing_selected_casting = []
        selected_casting = [
            selection
            for selection in existing_selected_casting
            if isinstance(selection, dict) and selection.get("pcId") != character["id"]
        ]
        selected_casting.append(
            {
                "castingOptionRef": character["castingOptionRef"],
                "pcId": character["id"],
            }
        )
        pending_drafts.pop(payload["userId"], None)
        next_checkpoint = {
            **checkpoint,
            "step": "difficulty-selection",
            "selectedCasting": selected_casting,
            "confirmedCharacters": confirmed_characters,
            "lastInput": payload,
        }
        if pending_drafts:
            next_checkpoint["pendingCharacterDrafts"] = pending_drafts
        else:
            next_checkpoint.pop("pendingCharacterDrafts", None)
        add_job_event(
            session,
            job_id=job.id,
            kind="prepare-character-confirmed",
            payload={**payload, "character": character},
        )
        update_job_checkpoint(session, job, next_checkpoint)
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=(
                f"{character['name']} 已经准备好踏进这个世界。\n"
                "step=difficulty-selection\n"
                "接下来请选择这一桌要承受的路况。"
            ),
        )

    def _record_prepare_natural_language(self, session, job, payload: dict) -> GroupJobResult | None:
        checkpoint = job.checkpoint or {}
        if checkpoint.get("step") == "difficulty-selection":
            difficulty_ref = self._match_lobby_option(
                payload["text"],
                checkpoint.get("lobby") or {},
                "difficultyPresets",
            )
            if difficulty_ref is not None:
                return self._record_prepare_difficulty(
                    session,
                    job,
                    {**payload, "text": f"/trpg difficulty {difficulty_ref}", "sourceText": payload["text"]},
                )
        if checkpoint.get("step") == "optional-rules-selection":
            optional_rule_ref = self._match_lobby_option(
                payload["text"],
                checkpoint.get("lobby") or {},
                "optionalRules",
            )
            if optional_rule_ref is not None:
                return self._record_prepare_optional_rules(
                    session,
                    job,
                    {**payload, "text": f"/trpg optional {optional_rule_ref}", "sourceText": payload["text"]},
                )
        if checkpoint.get("step") == "safety-setup":
            safety = self._parse_natural_safety(payload["text"])
            if safety is not None:
                return self._record_prepare_safety(
                    session,
                    job,
                    {**payload, "text": self._safety_command_text(safety), "sourceText": payload["text"]},
                )
        if checkpoint.get("step") == "table-confirmation" and self._is_table_confirmation_text(
            payload["text"]
        ):
            return self._confirm_prepare_table(
                session,
                job,
                {**payload, "text": "/trpg confirm table", "sourceText": payload["text"]},
            )
        return None

    def _match_lobby_option(self, text: str, lobby: dict, option_key: str) -> str | None:
        normalized_text = text.casefold()
        matches: list[str] = []
        for option in lobby.get(option_key) or []:
            if not isinstance(option, dict):
                continue
            candidates = [option.get("id"), option.get("name")]
            for candidate in candidates:
                if not candidate:
                    continue
                pattern = rf"(?<![\w-]){re.escape(str(candidate).casefold())}(?![\w-])"
                if re.search(pattern, normalized_text):
                    matches.append(option["id"])
                    break
        unique_matches = sorted(set(matches))
        if len(unique_matches) == 1:
            return unique_matches[0]
        return None

    def _is_table_confirmation_text(self, text: str) -> bool:
        normalized_text = text.casefold()
        patterns = (
            r"\beverything looks good\b",
            r"\blooks good\b",
            r"\ball good\b",
            r"\bready to start\b",
            r"\blet'?s start\b",
            r"\bwe can start\b",
            r"\bconfirm\b",
            r"\bapproved\b",
        )
        return any(re.search(pattern, normalized_text) for pattern in patterns)

    def _record_prepare_difficulty(self, session, job, payload: dict) -> GroupJobResult:
        parts = payload["text"].strip().split()
        checkpoint = job.checkpoint or {}
        if len(parts) != 3 or parts[:2] != ["/trpg", "difficulty"]:
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="用法：/trpg difficulty <difficulty-preset-id>",
            )

        difficulty_ref = parts[2]
        lobby = checkpoint.get("lobby") or {}
        difficulty_presets = lobby.get("difficultyPresets") or []
        preset_ids = {
            preset.get("id")
            for preset in difficulty_presets
            if isinstance(preset, dict) and preset.get("id")
        }
        event_payload = {
            **payload,
            "difficultyPresetRef": difficulty_ref,
        }
        if "sourceText" in payload:
            event_payload["sourceText"] = payload["sourceText"]
        if checkpoint.get("step") != "difficulty-selection" or difficulty_ref not in preset_ids:
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-difficulty-rejected",
                payload=event_payload,
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message=(
                    f"无法选择难度 {difficulty_ref}：它不在当前 scenario-bundle 的难度菜单内。\n"
                    "prepare-world 只记录已写好的难度档；如需新增或改写，请回到 build-world 修订剧本包。"
                ),
            )

        add_job_event(
            session,
            job_id=job.id,
            kind="prepare-difficulty-selected",
            payload=event_payload,
        )
        update_job_checkpoint(
            session,
            job,
            {
                **checkpoint,
                "step": "optional-rules-selection",
                "selectedDifficulty": difficulty_ref,
                "lastInput": payload,
            },
        )
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=(
                f"已选择难度：{difficulty_ref}\n"
                "step=optional-rules-selection\n"
                "接下来请选择是否启用可选规则。"
            ),
        )

    def _record_prepare_optional_rules(self, session, job, payload: dict) -> GroupJobResult:
        parts = payload["text"].strip().split()
        checkpoint = job.checkpoint or {}
        if len(parts) < 3 or parts[:2] != ["/trpg", "optional"]:
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="用法：/trpg optional <optional-rule-id...|none>",
            )

        requested_refs = parts[2:]
        if requested_refs == ["none"]:
            optional_rule_refs: list[str] = []
        else:
            optional_rule_refs = list(dict.fromkeys(requested_refs))
        lobby = checkpoint.get("lobby") or {}
        optional_rules = lobby.get("optionalRules") or []
        rule_ids = {
            rule.get("id")
            for rule in optional_rules
            if isinstance(rule, dict) and rule.get("id")
        }
        event_payload = {
            **payload,
            "optionalRuleRefs": optional_rule_refs,
        }
        if "sourceText" in payload:
            event_payload["sourceText"] = payload["sourceText"]
        outside_menu = [rule_ref for rule_ref in optional_rule_refs if rule_ref not in rule_ids]
        if checkpoint.get("step") != "optional-rules-selection" or outside_menu:
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-optional-rules-rejected",
                payload=event_payload,
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message=(
                    f"无法选择可选规则 {', '.join(outside_menu or optional_rule_refs)}："
                    "它不在当前 scenario-bundle 的可选规则菜单内。\n"
                    "prepare-world 不会临时发明新规则；如需新增，请回到 build-world 修订剧本包。"
                ),
            )

        add_job_event(
            session,
            job_id=job.id,
            kind="prepare-optional-rules-selected",
            payload=event_payload,
        )
        update_job_checkpoint(
            session,
            job,
            {
                **checkpoint,
                "step": "safety-setup",
                "selectedOptionalRules": optional_rule_refs,
                "lastInput": payload,
            },
        )
        selected_text = ", ".join(optional_rule_refs) if optional_rule_refs else "不启用可选规则"
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=(
                f"已记录可选规则：{selected_text}\n"
                "step=safety-setup\n"
                "接下来请约定安全工具。"
            ),
        )

    def _record_prepare_safety(self, session, job, payload: dict) -> GroupJobResult:
        checkpoint = job.checkpoint or {}
        safety = self._parse_safety_command(payload["text"])
        event_payload = {**payload}
        if safety is not None:
            event_payload["safety"] = safety
        if "sourceText" in payload:
            event_payload["sourceText"] = payload["sourceText"]
        if checkpoint.get("step") != "safety-setup" or safety is None:
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-safety-rejected",
                payload={**event_payload, "reason": "invalid-safety-format"},
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="用法：/trpg safety stop=<停机词>; lines=<红线...>; veils=<帷幕...>",
            )

        add_job_event(
            session,
            job_id=job.id,
            kind="prepare-safety-recorded",
            payload=event_payload,
        )
        update_job_checkpoint(
            session,
            job,
            {
                **checkpoint,
                "step": "table-confirmation",
                "safety": safety,
                "lastInput": payload,
            },
        )
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=(
                f"已记录安全工具：停机词 {safety['stopSignal']}\n"
                "step=table-confirmation\n"
                "接下来会请整桌确认最终准备内容。"
            ),
        )

    def _confirm_prepare_table(self, session, job, payload: dict) -> GroupJobResult:
        checkpoint = job.checkpoint or {}
        missing_fields = self._missing_prepare_table_fields(checkpoint)
        if checkpoint.get("step") != "table-confirmation" or missing_fields:
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-table-confirm-rejected",
                payload={
                    **payload,
                    "reason": "not-ready-for-table-confirmation",
                    "missingFields": missing_fields,
                },
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            missing_text = ", ".join(missing_fields) if missing_fields else "table-confirmation"
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message=f"还不能封包：缺少 {missing_text}。",
            )

        source_artifact_id = job.input_artifact_ids[0] if job.input_artifact_ids else None
        source_artifact = get_artifact(session, source_artifact_id) if source_artifact_id else None
        if source_artifact is None or source_artifact.path.startswith("memory://"):
            add_job_event(
                session,
                job_id=job.id,
                kind="prepare-table-confirm-rejected",
                payload={
                    **payload,
                    "reason": "missing-source-scenario-bundle",
                    "sourceArtifactId": source_artifact_id,
                },
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="还不能封包：找不到可读取的 scenario-bundle 文件。",
            )

        scenario_bundle = load_scenario_bundle_lobby(source_artifact.path)
        scenario_file = scenario_bundle.manifest["primary"]["file"]
        scenario_id = self._scenario_id(scenario_bundle.manifest, scenario_bundle.scenario)
        safe_id = self._safe_bundle_id(scenario_id)
        session_file = f"{safe_id}.session.json"
        run_file = f"{safe_id}.run.json"
        session_doc = self._build_session_document(
            checkpoint=checkpoint,
            scenario=scenario_bundle.scenario,
            scenario_id=scenario_id,
        )
        run_state = self._build_initial_run_state(
            session_doc=session_doc,
            scenario=scenario_bundle.scenario,
            scenario_file=scenario_file,
            session_file=session_file,
        )
        prepared_manifest = self._build_prepared_manifest(
            scenario_manifest=scenario_bundle.manifest,
            scenario_id=scenario_id,
            session_file=session_file,
            scenario_file=scenario_file,
            run_file=run_file,
        )
        prepared_bundle_path = self._write_prepared_bundle(
            source_bundle_path=Path(source_artifact.path),
            job_id=job.id,
            safe_id=safe_id,
            manifest=prepared_manifest,
            session_file=session_file,
            session_doc=session_doc,
            run_file=run_file,
            run_state=run_state,
        )
        artifact = self._register_prepared_bundle(
            session=session,
            path=prepared_bundle_path,
            manifest=prepared_manifest,
            job_id=job.id,
            source_artifact_id=source_artifact.id,
        )
        next_checkpoint = {
            **checkpoint,
            "step": "completed",
            "sessionDraft": session_doc,
            "initialRunState": run_state,
            "preparedBundleArtifactId": artifact.id,
            "lastInput": payload,
        }
        job.status = "completed"
        job.output_artifact_ids = [artifact.id]
        job.result = {
            "preparedBundleArtifactId": artifact.id,
            "preparedBundlePath": str(prepared_bundle_path),
        }
        job.checkpoint = next_checkpoint
        complete_napcat_job_binding(session, payload["groupId"], job.id)
        session.flush()
        session.refresh(job)
        add_job_event(
            session,
            job_id=job.id,
            kind="prepare-table-confirmed",
            payload={
                **payload,
                "preparedBundleArtifactId": artifact.id,
                "preparedBundlePath": str(prepared_bundle_path),
            },
        )
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=(
                "整桌准备已确认，prepared-bundle 已生成。\n"
                f"activeJob={job.id}\n"
                "step=completed\n"
                f"preparedBundle={artifact.id}\n"
                f"接下来可以用 /trpg start {artifact.id} 交给 run-world。"
            ),
        )

    def _missing_prepare_table_fields(self, checkpoint: dict) -> list[str]:
        required = [
            "selectedCasting",
            "confirmedCharacters",
            "selectedDifficulty",
            "selectedOptionalRules",
            "safety",
        ]
        return [field for field in required if field not in checkpoint]

    def _scenario_id(self, manifest: dict, scenario: dict) -> str:
        return (
            ((scenario.get("meta") or {}).get("scenarioId"))
            or manifest.get("scenarioId")
            or "scenario"
        )

    def _safe_bundle_id(self, scenario_id: str) -> str:
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", scenario_id).strip(".-")
        return safe_id or "scenario"

    def _build_session_document(
        self,
        checkpoint: dict,
        scenario: dict,
        scenario_id: str,
    ) -> dict:
        session_doc = {
            "meta": {"scenarioId": scenario_id, "schemaVersion": "0.1"},
            "selectedCasting": checkpoint["selectedCasting"],
            "playerCharacters": checkpoint["confirmedCharacters"],
            "selectedDifficulty": checkpoint["selectedDifficulty"],
            "selectedOptionalRules": checkpoint["selectedOptionalRules"],
            "safety": checkpoint["safety"],
        }
        scenario_meta = scenario.get("meta") or {}
        pins = {
            "background": scenario_meta.get("backgroundPackages") or [],
            "rules": scenario_meta.get("rulePackages") or [],
        }
        if pins["background"] or pins["rules"]:
            session_doc["pins"] = pins
        lobby = checkpoint.get("lobby") or {}
        if lobby.get("briefSpoilerFree"):
            session_doc["briefSpoilerFreeShown"] = lobby["briefSpoilerFree"]
        if checkpoint.get("contentExtensions"):
            session_doc["contentExtensions"] = checkpoint["contentExtensions"]
        if checkpoint.get("seats"):
            session_doc["seats"] = checkpoint["seats"]
        return session_doc

    def _build_initial_run_state(
        self,
        session_doc: dict,
        scenario: dict,
        scenario_file: str,
        session_file: str,
    ) -> dict:
        scenario_id = session_doc["meta"]["scenarioId"]
        scenario_meta = scenario.get("meta") or {}
        run_state = {
            "meta": {
                "campaignId": f"camp_{self._safe_bundle_id(scenario_id)}",
                "schemaVersion": "0.1",
            },
            "activeScenario": {
                "scenarioId": scenario_id,
                "scenarioRef": scenario_file,
                "sessionRef": session_file,
            },
            "worldState": {
                "basePins": scenario_meta.get("backgroundPackages") or [],
                "overlay": {},
            },
            "party": session_doc["playerCharacters"],
            "sessionLog": [],
            "pending": [],
            "focusMemory": [],
        }
        if session_doc.get("contentExtensions"):
            run_state["contentExtensions"] = session_doc["contentExtensions"]
        return run_state

    def _build_prepared_manifest(
        self,
        scenario_manifest: dict,
        scenario_id: str,
        session_file: str,
        scenario_file: str,
        run_file: str,
    ) -> dict:
        manifest = {
            "bundleType": "prepared",
            "schemaVersion": scenario_manifest.get("schemaVersion", "0.1"),
            "scenarioId": scenario_id,
            "producedBy": "prepare",
            "handoffTo": "run",
            "primary": {"role": "session", "file": session_file},
            "carriedScenario": {"file": scenario_file},
            "liveSave": {"file": run_file},
        }
        for key in ("okfVersion", "vendoredDependencies", "shards", "mustNotContain"):
            if key in scenario_manifest:
                manifest[key] = scenario_manifest[key]
        return manifest

    def _write_prepared_bundle(
        self,
        source_bundle_path: Path,
        job_id: str,
        safe_id: str,
        manifest: dict,
        session_file: str,
        session_doc: dict,
        run_file: str,
        run_state: dict,
    ) -> Path:
        target_dir = self.artifact_root / "prepared" / job_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.prepared-bundle.zip"
        with ZipFile(source_bundle_path, "r") as source, ZipFile(target, "w") as output:
            for member in source.infolist():
                if member.filename == "manifest.json":
                    continue
                if member.filename in {session_file, run_file}:
                    continue
                output.writestr(member, source.read(member.filename))
            output.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                session_file,
                json.dumps(session_doc, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                run_file,
                json.dumps(run_state, ensure_ascii=False, indent=2, sort_keys=True),
            )
        return target

    def _register_prepared_bundle(
        self,
        session,
        path: Path,
        manifest: dict,
        job_id: str,
        source_artifact_id: str,
    ) -> ArtifactRecord:
        artifact = ArtifactRecord(
            kind="prepared-bundle",
            project_id=None,
            path=str(path),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            schema_name=None,
            validation_status="skipped",
            validation_report=None,
            bundle_status="valid",
            bundle_manifest=manifest,
            source={
                "type": "prepare-world",
                "jobId": job_id,
                "sourceArtifactId": source_artifact_id,
            },
        )
        return add_artifact(session, artifact)

    def _parse_safety_command(self, text: str) -> dict | None:
        body = text.strip().removeprefix("/trpg safety").strip()
        if not body:
            return None
        fields = self._parse_semicolon_fields(body)
        stop_signal = fields.get("stop") or fields.get("stopSignal") or fields.get("stop signal")
        if not stop_signal:
            return None
        return {
            "stopSignal": stop_signal,
            "lines": self._split_safety_items(fields.get("lines", "")),
            "veils": self._split_safety_items(fields.get("veils", "")),
        }

    def _parse_natural_safety(self, text: str) -> dict | None:
        fields: dict[str, str] = {}
        patterns = {
            "stop": r"stop signal is (?P<value>[^;.!?]+)",
            "lines": r"lines are (?P<value>[^;.!?]+)",
            "veils": r"veils are (?P<value>[^;.!?]+)",
        }
        for key, pattern in patterns.items():
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                fields[key] = match.group("value").strip()
        stop_signal = fields.get("stop")
        if not stop_signal:
            return None
        return {
            "stopSignal": stop_signal,
            "lines": self._split_safety_items(fields.get("lines", "")),
            "veils": self._split_safety_items(fields.get("veils", "")),
        }

    def _parse_semicolon_fields(self, body: str) -> dict[str, str]:
        fields: dict[str, str] = {}
        for part in body.split(";"):
            if "=" not in part:
                continue
            key, value = part.split("=", 1)
            fields[key.strip()] = value.strip()
        return fields

    def _split_safety_items(self, value: str) -> list[str]:
        return [item.strip().rstrip(".") for item in value.split(",") if item.strip()]

    def _safety_command_text(self, safety: dict) -> str:
        lines = ", ".join(safety.get("lines") or [])
        veils = ", ".join(safety.get("veils") or [])
        return f"/trpg safety stop={safety['stopSignal']}; lines={lines}; veils={veils}"

    def status_for_group(self, group_id: str) -> GroupJobResult:
        with session_scope(self.engine) as session:
            binding = get_napcat_job_binding_by_group(session, group_id)
            if binding is None:
                return GroupJobResult(ok=False, message="当前 QQ 群没有 active job。")
            job = get_job(session, binding.job_id)
            if job is None:
                return GroupJobResult(ok=False, message="当前 QQ 群绑定的 active job 不存在。")
            event_count = len(list_job_events(session, job.id))
            return GroupJobResult(
                ok=True,
                job_id=job.id,
                message=(
                    "TRPG Active Job\n"
                    f"activeJob={job.id}\n"
                    f"type={job.type}\n"
                    f"status={job.status}\n"
                    f"step={job.checkpoint.get('step')}\n"
                    f"events={event_count}"
                ),
            )
