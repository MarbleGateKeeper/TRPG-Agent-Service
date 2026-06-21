from dataclasses import dataclass
import re
from uuid import uuid4

from sqlalchemy.engine import Engine

from trpg_service.runners.prepare_lobby import (
    PrepareLobbyError,
    load_scenario_bundle_lobby,
    render_prepare_lobby_message,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import (
    add_job_event,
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
    def __init__(self, engine: Engine):
        self.engine = engine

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
