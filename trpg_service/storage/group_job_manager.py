from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import BadZipFile, ZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.materials import UrlMaterialFetcher, extract_urls
from trpg_service.runners.build_world import (
    BuildMilestoneRunner,
    build_milestones_for_product,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    add_job_event,
    cancel_napcat_job_binding,
    complete_napcat_job_binding,
    create_job,
    get_artifact,
    get_job,
    get_napcat_job_binding_by_group,
    list_job_events,
    update_job_checkpoint,
    upsert_napcat_job_binding,
)


_TEXT_MATERIAL_SUFFIXES = {
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".jsonl",
    ".csv",
    ".tsv",
    ".yaml",
    ".yml",
    ".log",
}

@dataclass(frozen=True)
class GroupJobResult:
    ok: bool
    message: str
    job_id: str | None = None


class DatabaseGroupJobManager:
    def __init__(
        self,
        engine: Engine,
        artifact_root: str | Path,
        build_runner: BuildMilestoneRunner | None = None,
        validation_bridge=None,
        bundle_bridge=None,
        url_material_fetcher=None,
    ):
        self.engine = engine
        self.artifact_root = Path(artifact_root)
        self.build_runner = build_runner or BuildMilestoneRunner()
        self.validation_bridge = validation_bridge
        self.bundle_bridge = bundle_bridge
        self.url_material_fetcher = url_material_fetcher or UrlMaterialFetcher()

    def _job_display_label(self, job_type: str) -> str:
        if job_type == "build-world":
            return "共创任务"
        if job_type == "prepare-world":
            return "准备流程"
        return "任务"

    def _render_job_input_recorded_message(self, job_type: str) -> str:
        return f"已记录到当前{self._job_display_label(job_type)}。"

    def _render_job_cancelled_message(self, job_type: str) -> str:
        return f"已取消当前{self._job_display_label(job_type)}。"

    def _render_job_cancel_rejected_message(self, job_type: str) -> str:
        return f"只有发起者可以取消当前{self._job_display_label(job_type)}。"

    def _job_status_display_label(self, status: str) -> str:
        labels = {
            "waiting-for-user": "进行中",
            "completed": "已完成",
            "cancelled": "已取消",
            "failed": "失败",
        }
        return labels.get(status, "处理中")

    def _job_step_display_label(self, job_type: str, step: str | None) -> str | None:
        if not step:
            return None
        if job_type == "build-world":
            labels = {
                "scale-and-budget": "世界规模与创作边界",
                "diversity-skeleton": "多样化骨架",
                "default-timeline": "默认时间线",
                "beats-and-details": "关键段落与细节",
                "player-facing-packaging": "玩家可见封装",
                "canon-scope": "正典范围",
                "canon-entities": "正典实体",
                "constraints-and-dependencies": "约束与依赖",
                "summaries-and-export": "摘要与导出",
                "background-verification": "背景包校验",
                "rules-scope": "规则范围",
                "mechanics-model": "机制模型",
                "content-catalog": "内容目录",
                "examples-and-verification": "例题与校验",
                "rule-package-export": "规则包导出",
                "ready-for-final-confirm": "等待最终确认",
                "completed": "已完成",
            }
            return labels.get(step, "当前创作环节")
        if job_type == "prepare-world":
            labels = {
                "lobby": "准备大厅",
                "character-creation": "角色创建",
                "character-confirmation": "角色确认",
                "difficulty-selection": "难度确认",
                "optional-rules-selection": "可选规则确认",
                "safety-setup": "安全边界确认",
                "table-confirmation": "整桌确认",
                "completed": "已完成",
            }
            return labels.get(step, "当前准备环节")
        return "当前环节"

    def _job_next_action_hint(self, job_type: str) -> str:
        if job_type == "build-world":
            return "继续直接发送创作意见；发起者可以用自然语言确认当前环节。"
        if job_type == "prepare-world":
            return "继续直接发送准备内容；整桌就绪后可以用自然语言确认封包。"
        return "继续直接发送下一步内容。"

    def _render_job_status_message(self, job, event_count: int) -> str:
        lines = [
            f"当前{self._job_display_label(job.type)}："
            f"{self._job_status_display_label(job.status)}"
        ]
        step_label = self._job_step_display_label(
            job.type,
            (job.checkpoint or {}).get("step"),
        )
        if step_label is not None:
            lines.append(f"当前环节：{step_label}")
        lines.append(f"已收到 {event_count} 条记录。")
        if job.status == "waiting-for-user":
            lines.append(self._job_next_action_hint(job.type))
        return "\n".join(lines)

    def start_build_job(self, group_id: str, user_id: str, brief: str) -> GroupJobResult:
        with session_scope(self.engine) as session:
            source_artifacts = self._build_source_artifacts_from_text(session, brief)
            research_materials = self._research_materials_from_text(brief)
            product_type = self._infer_build_product_type(brief)
            first_milestone_id, first_milestone_title = self._first_build_milestone(product_type)
            source_refs = [
                {"artifactId": source["artifactId"], "kind": source["kind"]}
                for source in source_artifacts
            ]
            artifact_summaries = [
                {
                    "artifactId": source["artifactId"],
                    "kind": source["kind"],
                    "summary": source["summary"],
                }
                for source in source_artifacts
                if "summary" in source
            ]
            checkpoint = {
                "phase": "build-world",
                "step": first_milestone_id,
                "initiator": {"platform": "napcat", "platformUserId": user_id},
                "currentMilestone": self._fallback_build_milestone_draft(
                    first_milestone_id,
                    brief,
                    [],
                    product_type=product_type,
                ),
                "confirmedMilestones": [],
                "sourceArtifacts": source_refs,
                "artifactSummaries": artifact_summaries,
                "researchMaterials": research_materials,
                "productType": product_type,
            }
            job = create_job(
                session,
                job_type="build-world",
                status="waiting-for-user",
                checkpoint=checkpoint,
                input_artifact_ids=[
                    artifact["artifactId"] for artifact in source_refs
                ],
                input_payload={
                    "brief": brief,
                    "authoringSources": source_refs,
                    "artifactSummaries": artifact_summaries,
                    "researchMaterials": research_materials,
                    "productType": product_type,
                },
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
                    "已开启世界共创。\n"
                    f"当前创作环节：{first_milestone_title}\n"
                    f"{self._render_build_milestone_action_hint()}"
                ),
            )

    async def start_build_job_async(
        self,
        group_id: str,
        user_id: str,
        brief: str,
    ) -> GroupJobResult:
        result = self.start_build_job(group_id, user_id, brief)
        if not result.ok or result.job_id is None:
            return result
        with session_scope(self.engine) as session:
            job = get_job(session, result.job_id)
            if job is None:
                return result
            checkpoint = job.checkpoint or {}
            current = self._current_build_milestone(job)
            confirmed = list(checkpoint.get("confirmedMilestones") or [])
            public_notes = self._build_public_notes(session, job.id)
            authoring_sources = list(job.input.get("authoringSources") or [])
            artifact_summaries = list(job.input.get("artifactSummaries") or [])
            research_materials = list(job.input.get("researchMaterials") or [])
            product_type = str(job.input.get("productType") or "scenario-bundle")
        draft = await self.build_runner.draft_milestone(
            milestone_id=current["id"],
            title=current["title"],
            brief=brief,
            confirmed_milestones=confirmed,
            public_notes=public_notes,
            authoring_sources=authoring_sources,
            artifact_summaries=artifact_summaries,
            research_materials=research_materials,
            product_type=product_type,
        )
        with session_scope(self.engine) as session:
            job = get_job(session, result.job_id)
            if job is None:
                return result
            checkpoint = job.checkpoint or {}
            update_job_checkpoint(
                session,
                job,
                {
                    **checkpoint,
                    "step": draft["id"],
                    "currentMilestone": draft,
                },
            )
            add_job_event(
                session,
                job_id=job.id,
                kind="build-milestone-drafted",
                payload={
                    "source": "napcat-group",
                    "groupId": group_id,
                    "userId": user_id,
                    "role": "initiator",
                    "text": brief,
                    "milestone": draft,
                },
            )
            return GroupJobResult(
                ok=True,
                job_id=job.id,
                message=self._render_build_milestone_draft(job.id, draft),
            )

    def _infer_build_product_type(self, text: str) -> str:
        normalized = text.casefold()
        if any(
            token in normalized
            for token in (
                "rule package",
                "rule-package",
                "rule engine",
                "rule-engine",
                "ruleset",
                "规则包",
                "規則包",
                "规则引擎",
                "規則引擎",
                "规则系统",
                "規則系統",
            )
        ):
            return "rule-package"
        if any(
            token in normalized
            for token in (
                "background package",
                "background-package",
                "setting package",
                "world package",
                "world bible",
                "背景包",
                "世界包",
                "设定包",
                "設定包",
                "世界设定库",
                "世界設定庫",
                "正典包",
            )
        ):
            return "background-package"
        return "scenario-bundle"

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
            if self._is_job_cancel_request(text):
                return self._cancel_active_job(
                    session,
                    job,
                    binding,
                    user_id=user_id,
                    message_id=message_id,
                    text=text,
                    source="napcat-group",
                    role=role,
                )
            payload = {
                "source": "napcat-group",
                "groupId": group_id,
                "userId": user_id,
                "messageId": message_id,
                "role": role,
                "text": text,
            }
            add_job_event(session, job_id=job.id, kind="user-input", payload=payload)
            if job.type == "build-world" and text.strip() == "/trpg build accept":
                return self._accept_build_milestone(session, job, payload)
            if job.type == "build-world" and self._is_build_milestone_acceptance_text(text):
                return self._accept_build_milestone(
                    session,
                    job,
                    {
                        **payload,
                        "text": "/trpg build accept",
                        "sourceText": text,
                    },
                )
            if job.type == "build-world" and text.strip() == "/trpg build confirm":
                return self._confirm_build_world(session, job, binding.group_id, payload)
            if job.type == "build-world" and self._is_build_final_confirmation_text(
                text,
                job.checkpoint or {},
            ):
                return self._confirm_build_world(
                    session,
                    job,
                    binding.group_id,
                    {
                        **payload,
                        "text": "/trpg build confirm",
                        "sourceText": text,
                    },
                )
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
                message=self._render_job_input_recorded_message(job.type),
            )

    async def record_group_input_async(
        self,
        group_id: str,
        user_id: str,
        message_id: str | None,
        text: str,
    ) -> GroupJobResult | None:
        payload: dict | None = None
        with session_scope(self.engine) as session:
            binding = get_napcat_job_binding_by_group(session, group_id)
            if binding is None:
                return None
            job = get_job(session, binding.job_id)
            if job is None:
                return None
            role = "initiator" if user_id == binding.initiator_user_id else "coauthor"
            if self._is_job_cancel_request(text):
                return self._cancel_active_job(
                    session,
                    job,
                    binding,
                    user_id=user_id,
                    message_id=message_id,
                    text=text,
                    source="napcat-group",
                    role=role,
                )
            payload = {
                "source": "napcat-group",
                "groupId": group_id,
                "userId": user_id,
                "messageId": message_id,
                "role": role,
                "text": text,
            }
            add_job_event(session, job_id=job.id, kind="user-input", payload=payload)
            if job.type != "build-world":
                return self._record_non_build_group_input(session, job, payload)
            if text.strip() == "/trpg build accept":
                return self._accept_build_milestone(session, job, payload)
            if self._is_build_milestone_acceptance_text(text):
                return self._accept_build_milestone(
                    session,
                    job,
                    {
                        **payload,
                        "text": "/trpg build accept",
                        "sourceText": text,
                    },
                )
            if text.strip() == "/trpg build confirm":
                return self._confirm_build_world(session, job, binding.group_id, payload)
            if self._is_build_final_confirmation_text(text, job.checkpoint or {}):
                return self._confirm_build_world(
                    session,
                    job,
                    binding.group_id,
                    {
                        **payload,
                        "text": "/trpg build confirm",
                        "sourceText": text,
                    },
                )
            self._merge_build_authoring_sources_from_text(session, job, text)
            self._merge_build_research_materials_from_text(session, job, text)
            checkpoint = job.checkpoint or {}
            current = self._current_build_milestone(job)
            confirmed = list(checkpoint.get("confirmedMilestones") or [])
            public_notes = self._build_public_notes(session, job.id)
            job_id = job.id
            brief = job.input.get("brief") or "scenario"
            authoring_sources = list(job.input.get("authoringSources") or [])
            artifact_summaries = list(job.input.get("artifactSummaries") or [])
            research_materials = list(job.input.get("researchMaterials") or [])
            product_type = str(job.input.get("productType") or "scenario-bundle")

        draft = await self.build_runner.draft_milestone(
            milestone_id=current["id"],
            title=current["title"],
            brief=brief,
            confirmed_milestones=confirmed,
            public_notes=public_notes,
            authoring_sources=authoring_sources,
            artifact_summaries=artifact_summaries,
            research_materials=research_materials,
            product_type=product_type,
        )
        with session_scope(self.engine) as session:
            job = get_job(session, job_id)
            if job is None:
                return None
            checkpoint = job.checkpoint or {}
            update_job_checkpoint(
                session,
                job,
                {
                    **checkpoint,
                    "step": draft["id"],
                    "currentMilestone": draft,
                    "lastInput": payload,
                },
            )
            add_job_event(
                session,
                job_id=job.id,
                kind="build-milestone-drafted",
                payload={**payload, "milestone": draft},
            )
            return GroupJobResult(
                ok=True,
                job_id=job.id,
                message=self._render_build_milestone_draft(job.id, draft),
            )

    def _record_non_build_group_input(self, session, job, payload: dict) -> GroupJobResult:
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
            message=self._render_job_input_recorded_message(job.type),
        )

    def _cancel_active_job(
        self,
        session,
        job,
        binding,
        *,
        user_id: str,
        message_id: str | None,
        text: str,
        source: str,
        role: str,
    ) -> GroupJobResult:
        payload = {
            "source": source,
            "groupId": binding.group_id,
            "userId": user_id,
            "messageId": message_id,
            "role": role,
            "text": text,
        }
        if user_id != binding.initiator_user_id:
            add_job_event(
                session,
                job_id=job.id,
                kind="job-cancel-rejected",
                payload=payload,
            )
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message=self._render_job_cancel_rejected_message(job.type),
            )
        cancel_record = {
            "platform": "napcat",
            "platformUserId": user_id,
            "messageId": message_id,
            "sourceText": text,
            "scope": source,
        }
        job.status = "cancelled"
        job.checkpoint = {
            **(job.checkpoint or {}),
            "cancelledBy": cancel_record,
        }
        job.error = None
        cancel_napcat_job_binding(session, binding.group_id, job.id)
        add_job_event(
            session,
            job_id=job.id,
            kind="job-cancelled",
            payload={**payload, "cancelledBy": cancel_record},
        )
        session.flush()
        session.refresh(job)
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=self._render_job_cancelled_message(job.type),
        )

    def _is_job_cancel_request(self, text: str) -> bool:
        normalized = re.sub(r"\s+", " ", text.strip().casefold())
        if not normalized:
            return False
        exact = {
            "cancel",
            "cancel this",
            "cancel this job",
            "abort",
            "abort this job",
            "stop this job",
            "drop this job",
            "取消",
            "取消任务",
            "取消这个任务",
            "取消当前任务",
            "取消这次任务",
            "取消这次共创",
            "取消这次准备",
            "这次准备先取消",
            "先取消",
            "先不做了",
            "不做了",
            "停止这个任务",
            "结束这个任务",
            "先取消准备",
            "准备先取消",
        }
        if normalized in exact:
            return True
        cancel_prefixes = (
            "cancel ",
            "abort ",
            "stop this ",
            "drop this ",
            "取消这次",
            "取消这个",
            "取消当前",
            "这次准备先取消",
            "先取消",
        )
        return any(normalized.startswith(prefix) for prefix in cancel_prefixes)

    def _accept_build_milestone(self, session, job, payload: dict) -> GroupJobResult:
        checkpoint = job.checkpoint or {}
        initiator = (checkpoint.get("initiator") or {}).get("platformUserId")
        if payload["userId"] != initiator:
            add_job_event(
                session,
                job_id=job.id,
                kind="build-milestone-rejected",
                payload={**payload, "reason": "coauthor-cannot-accept"},
            )
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="只有发起者可以确认当前共创环节；其他人的输入会作为建议保留。",
            )

        current = self._current_build_milestone(job)
        confirmed = list(checkpoint.get("confirmedMilestones") or [])
        confirmed = [
            milestone for milestone in confirmed if milestone.get("id") != current["id"]
        ]
        accepted = {
            **current,
            "status": "confirmed",
            "acceptedBy": {"platform": "napcat", "platformUserId": payload["userId"]},
            "acceptedInput": payload.get("sourceText") or payload["text"],
        }
        confirmed.append(accepted)
        product_type = self._build_product_type(job)
        next_id = self._next_build_milestone_id(current["id"], product_type)
        next_checkpoint = {
            **checkpoint,
            "confirmedMilestones": confirmed,
            "lastInput": payload,
        }
        if next_id is None:
            next_checkpoint["step"] = "ready-for-final-confirm"
            next_checkpoint["currentMilestone"] = None
            product_label = self._build_product_label(product_type)
            message = (
                f"已确认创作环节：{current['title']}。\n"
                f"这条 {product_label} 产线的硬停点都已拍板。\n"
                f"{self._render_build_final_action_hint()}"
            )
        else:
            next_checkpoint["step"] = next_id
            next_checkpoint["currentMilestone"] = self._fallback_build_milestone_draft(
                next_id,
                job.input.get("brief") or "scenario",
                confirmed,
                product_type=product_type,
            )
            message = (
                f"已确认创作环节：{current['title']}。\n"
                f"当前创作环节：{next_checkpoint['currentMilestone']['title']}\n"
                f"{self._render_build_milestone_action_hint()}"
            )
        add_job_event(
            session,
            job_id=job.id,
            kind="build-milestone-accepted",
            payload={**payload, "milestone": accepted},
        )
        update_job_checkpoint(session, job, next_checkpoint)
        return GroupJobResult(ok=True, job_id=job.id, message=message)

    def _confirm_build_world(
        self,
        session,
        job,
        group_id: str,
        payload: dict,
    ) -> GroupJobResult:
        checkpoint = job.checkpoint or {}
        initiator = (checkpoint.get("initiator") or {}).get("platformUserId")
        if payload["userId"] != initiator:
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message="只有发起者可以生成产物。",
            )
        missing_milestones = self._missing_build_milestones(checkpoint)
        if missing_milestones:
            missing = "、".join(missing_milestones)
            update_job_checkpoint(session, job, {**checkpoint, "lastInput": payload})
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message=(
                    "还不能封包：还有硬停点没有经过发起者确认。\n"
                    f"未确认：{missing}\n"
                    "请先让发起者确认当前创作环节；可以直接说“确认当前里程碑”或“就这样”。"
                ),
            )
        if job.status == "completed" and job.output_artifact_ids:
            product_type = self._build_product_type(job)
            return GroupJobResult(
                ok=True,
                job_id=job.id,
                message=self._render_build_completion_message(
                    product_type,
                    job.output_artifact_ids[0],
                ),
            )

        product_type = self._build_product_type(job)
        if product_type == "background-package":
            return self._confirm_build_background_package(session, job, group_id, payload)
        if product_type == "rule-package":
            return self._confirm_build_rule_package(session, job, group_id, payload)

        scenario_id = self._safe_bundle_id(job.input.get("brief") or "scenario").lower()
        scenario_file = f"{scenario_id}.scn.json"
        public_notes = self._build_public_notes(session, job.id)
        scenario_dependencies = self._build_scenario_dependencies(session, job)
        source_scenario_context = self._source_scenario_context_from_build_inputs(session, job)
        manifest = self._build_scenario_manifest(
            scenario_id,
            scenario_file,
            vendored_dependencies=scenario_dependencies["manifestEntries"],
        )
        scenario = self._build_minimal_scenario_document(
            job,
            scenario_id,
            scenario_dependencies=scenario_dependencies,
            source_scenario_context=source_scenario_context,
        )
        build_provenance = self._build_provenance_document(job)
        bundle_path = self._write_scenario_bundle(
            job_id=job.id,
            safe_id=scenario_id,
            manifest=manifest,
            scenario_file=scenario_file,
            scenario=scenario,
            dependency_members=scenario_dependencies["members"],
            public_notes=public_notes,
            build_provenance=build_provenance,
        )
        verification_report = self._validate_scenario_outputs(
            job_id=job.id,
            scenario_file=scenario_file,
            scenario=scenario,
            scenario_bundle_path=bundle_path,
        )
        if verification_report["status"] != "valid":
            failed_check = next(
                (check for check in verification_report["checks"] if not check["ok"]),
                {},
            )
            reason = (
                "scenario-output-validation-failed"
                if failed_check.get("check") == "validate-scenario"
                else "scenario-bundle-verification-failed"
            )
            next_checkpoint = {
                **checkpoint,
                "step": "ready-for-final-confirm",
                "scenarioDraft": scenario,
                "scenarioBundlePath": str(bundle_path),
                "scenarioBundleVerificationReport": verification_report,
                "lastInput": payload,
            }
            update_job_checkpoint(session, job, next_checkpoint)
            add_job_event(
                session,
                job_id=job.id,
                kind="build-scenario-confirm-rejected",
                payload={
                    **payload,
                    "reason": reason,
                    "scenarioBundlePath": str(bundle_path),
                    "verificationReport": verification_report,
                },
            )
            return GroupJobResult(
                ok=False,
                job_id=job.id,
                message=(
                    "还不能封包：这份剧本产物没有通过出厂校验。"
                    "我会保留当前确认状态，等待修正后重新封包。"
                ),
            )
        artifact = self._register_scenario_bundle(
            session=session,
            path=bundle_path,
            manifest=manifest,
            job_id=job.id,
            verification_report=verification_report,
        )
        next_checkpoint = {
            **checkpoint,
            "step": "completed",
            "scenarioDraft": scenario,
            "scenarioBundleArtifactId": artifact.id,
            "lastInput": payload,
        }
        job.status = "completed"
        job.output_artifact_ids = [artifact.id]
        job.result = {
            "scenarioBundleArtifactId": artifact.id,
            "scenarioBundlePath": str(bundle_path),
        }
        job.checkpoint = next_checkpoint
        complete_napcat_job_binding(session, group_id, job.id)
        session.flush()
        session.refresh(job)
        add_job_event(
            session,
            job_id=job.id,
            kind="build-scenario-bundle-created",
            payload={
                **payload,
                "scenarioBundleArtifactId": artifact.id,
                "scenarioBundlePath": str(bundle_path),
            },
        )
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=self._render_build_completion_message(product_type, artifact.id),
        )

    def _render_build_completion_message(self, product_type: str, artifact_id: str) -> str:
        if product_type == "background-package":
            return (
                "背景资料包已封包完成。\n"
                f"资料包编号：{artifact_id}\n"
                "之后可以在新的世界创作里引用这个编号。"
            )
        if product_type == "rule-package":
            return (
                "规则包已封包完成。\n"
                f"规则包编号：{artifact_id}\n"
                "之后可以在新的世界创作里引用这个编号。"
            )
        return (
            "世界已封包完成。\n"
            f"世界编号：{artifact_id}\n"
            f"接下来可以发送 /prepare world {artifact_id} 进入准备大厅。"
        )

    def _build_product_type(self, job) -> str:
        checkpoint = job.checkpoint or {}
        value = checkpoint.get("productType") or job.input.get("productType")
        if value in {"background-package", "rule-package", "scenario-bundle"}:
            return value
        return "scenario-bundle"

    def _confirm_build_background_package(
        self,
        session,
        job,
        group_id: str,
        payload: dict,
    ) -> GroupJobResult:
        checkpoint = job.checkpoint or {}
        package_id = self._safe_bundle_id(job.input.get("brief") or "background-package")
        package_file = f"{package_id}.bgpkg.json"
        public_notes = self._build_public_notes(session, job.id)
        package = self._build_minimal_background_package_document(job, package_id)
        build_provenance = self._build_provenance_document(job)
        manifest = self._build_library_manifest(
            bundle_type="background-package",
            package_id=package_id,
            primary_role="background-package",
            primary_file=package_file,
        )
        bundle_path = self._write_background_package_bundle(
            job_id=job.id,
            safe_id=package_id,
            manifest=manifest,
            package_file=package_file,
            package=package,
            public_notes=public_notes,
            build_provenance=build_provenance,
        )
        verification_report = self._validate_library_bundle(
            bundle_path,
            "verify-background-package-bundle",
        )
        artifact = self._register_library_bundle(
            session=session,
            path=bundle_path,
            manifest=manifest,
            job_id=job.id,
            kind="background-package",
            verification_report=verification_report,
        )
        job.status = "completed"
        job.output_artifact_ids = [artifact.id]
        job.result = {
            "backgroundPackageArtifactId": artifact.id,
            "backgroundPackagePath": str(bundle_path),
        }
        job.checkpoint = {
            **checkpoint,
            "step": "completed",
            "backgroundPackageDraft": package,
            "backgroundPackageArtifactId": artifact.id,
            "lastInput": payload,
        }
        complete_napcat_job_binding(session, group_id, job.id)
        session.flush()
        session.refresh(job)
        add_job_event(
            session,
            job_id=job.id,
            kind="build-background-package-created",
            payload={
                **payload,
                "backgroundPackageArtifactId": artifact.id,
                "backgroundPackagePath": str(bundle_path),
            },
        )
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=self._render_build_completion_message("background-package", artifact.id),
        )

    def _confirm_build_rule_package(
        self,
        session,
        job,
        group_id: str,
        payload: dict,
    ) -> GroupJobResult:
        checkpoint = job.checkpoint or {}
        package_id = self._safe_bundle_id(job.input.get("brief") or "rule-package")
        package_file = f"{package_id}.ruleengine.json"
        public_notes = self._build_public_notes(session, job.id)
        package = self._build_minimal_rule_package_document(job, package_id)
        engine_source = self._confirmed_rule_engine_source(
            self._confirmed_build_proposals(job),
        )
        member_contents = self._confirmed_rule_package_member_contents(
            self._confirmed_build_proposals(job),
            self._rule_package_declared_members(package, package_file),
        )
        build_provenance = self._build_provenance_document(job)
        manifest = self._build_library_manifest(
            bundle_type="rule-package",
            package_id=package_id,
            primary_role="rule-engine",
            primary_file=package_file,
        )
        bundle_path = self._write_rule_package_bundle(
            job_id=job.id,
            safe_id=package_id,
            manifest=manifest,
            package_file=package_file,
            package=package,
            rules_text=self._rules_markdown_from_confirmed_proposals(job),
            engine_source=engine_source,
            member_contents=member_contents,
            public_notes=public_notes,
            build_provenance=build_provenance,
        )
        verification_report = self._validate_library_bundle(
            bundle_path,
            "verify-rule-package-bundle",
        )
        artifact = self._register_library_bundle(
            session=session,
            path=bundle_path,
            manifest=manifest,
            job_id=job.id,
            kind="rule-package",
            verification_report=verification_report,
        )
        job.status = "completed"
        job.output_artifact_ids = [artifact.id]
        job.result = {
            "rulePackageArtifactId": artifact.id,
            "rulePackagePath": str(bundle_path),
        }
        job.checkpoint = {
            **checkpoint,
            "step": "completed",
            "rulePackageDraft": package,
            "rulePackageArtifactId": artifact.id,
            "lastInput": payload,
        }
        complete_napcat_job_binding(session, group_id, job.id)
        session.flush()
        session.refresh(job)
        add_job_event(
            session,
            job_id=job.id,
            kind="build-rule-package-created",
            payload={
                **payload,
                "rulePackageArtifactId": artifact.id,
                "rulePackagePath": str(bundle_path),
            },
        )
        return GroupJobResult(
            ok=True,
            job_id=job.id,
            message=self._render_build_completion_message("rule-package", artifact.id),
        )

    def _current_build_milestone(self, job) -> dict:
        checkpoint = job.checkpoint or {}
        current = checkpoint.get("currentMilestone")
        if isinstance(current, dict) and current.get("id"):
            return current
        product_type = self._build_product_type(job)
        first_id, _title = self._first_build_milestone(product_type)
        return self._fallback_build_milestone_draft(
            first_id,
            job.input.get("brief") or "scenario",
            [],
            product_type=product_type,
        )

    def _build_source_artifacts_from_text(self, session, text: str) -> list[dict]:
        seen: set[str] = set()
        sources: list[dict] = []
        for artifact_id in re.findall(r"\bart_[0-9a-fA-F]+\b", text):
            if artifact_id in seen:
                continue
            seen.add(artifact_id)
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                continue
            sources.append(self._build_authoring_source(artifact))
        return sources

    def _build_authoring_source(self, artifact: ArtifactRecord) -> dict:
        source = {"artifactId": artifact.id, "kind": artifact.kind}
        summary = self._summarize_authoring_artifact(artifact)
        if summary is not None:
            source["summary"] = summary
        return source

    def _merge_build_authoring_sources_from_text(self, session, job, text: str) -> None:
        new_sources = self._build_source_artifacts_from_text(session, text)
        if not new_sources:
            return
        job_input = dict(job.input or {})
        checkpoint = dict(job.checkpoint or {})
        source_refs = list(job_input.get("authoringSources") or checkpoint.get("sourceArtifacts") or [])
        artifact_summaries = list(
            job_input.get("artifactSummaries") or checkpoint.get("artifactSummaries") or []
        )
        input_artifact_ids = list(job.input_artifact_ids or [])
        seen_source_ids = {
            source.get("artifactId")
            for source in source_refs
            if isinstance(source, dict) and source.get("artifactId")
        }
        seen_summary_ids = {
            summary.get("artifactId")
            for summary in artifact_summaries
            if isinstance(summary, dict) and summary.get("artifactId")
        }
        for source in new_sources:
            artifact_id = source["artifactId"]
            if artifact_id not in seen_source_ids:
                source_refs.append({"artifactId": artifact_id, "kind": source["kind"]})
                seen_source_ids.add(artifact_id)
            if artifact_id not in input_artifact_ids:
                input_artifact_ids.append(artifact_id)
            if "summary" in source and artifact_id not in seen_summary_ids:
                artifact_summaries.append(
                    {
                        "artifactId": artifact_id,
                        "kind": source["kind"],
                        "summary": source["summary"],
                    }
                )
                seen_summary_ids.add(artifact_id)
        job_input["authoringSources"] = source_refs
        job_input["artifactSummaries"] = artifact_summaries
        checkpoint["sourceArtifacts"] = source_refs
        checkpoint["artifactSummaries"] = artifact_summaries
        job.input = job_input
        job.input_artifact_ids = input_artifact_ids
        job.checkpoint = checkpoint
        session.flush()

    def _research_materials_from_text(self, text: str) -> list[dict]:
        materials = []
        for url in extract_urls(text):
            materials.append(
                {
                    "kind": "url",
                    "url": url,
                    "status": "unread",
                    "note": "Registered from user text; model may request read_material.",
                }
            )
        return materials

    def read_material(self, request: dict) -> dict:
        material_ref = request.get("materialRef") if isinstance(request, dict) else None
        if not isinstance(material_ref, dict):
            return {
                "requestId": request.get("id") if isinstance(request, dict) else None,
                "status": "unreadable",
                "error": "missing materialRef",
            }
        if material_ref.get("kind") == "url" and isinstance(material_ref.get("url"), str):
            material = self.url_material_fetcher.fetch(material_ref["url"])
            return {"requestId": request.get("id"), **material}
        if material_ref.get("kind") == "artifact" and isinstance(
            material_ref.get("artifactId"),
            str,
        ):
            return self._read_artifact_material(request.get("id"), material_ref)
        return {
            "requestId": request.get("id"),
            "status": "unsupported",
            "materialRef": material_ref,
        }

    def read_build_material(self, request: dict) -> dict:
        return self.read_material(request)

    def _read_artifact_material(self, request_id: str | None, material_ref: dict) -> dict:
        artifact_id = material_ref["artifactId"]
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                return {
                    "requestId": request_id,
                    "status": "missing",
                    "materialRef": material_ref,
                }
            path = Path(artifact.path)
            if artifact.path.startswith("memory://"):
                return {
                    "requestId": request_id,
                    "status": "unreadable",
                    "artifactId": artifact.id,
                    "kind": artifact.kind,
                    "error": "memory artifact has no readable file body",
                }
            try:
                if artifact.kind == "review-md" or (
                    artifact.kind == "other" and path.suffix.lower() in _TEXT_MATERIAL_SUFFIXES
                ):
                    text = path.read_text(encoding="utf-8")
                    offset = self._non_negative_int(material_ref.get("offset"), default=0)
                    limit = self._positive_int(material_ref.get("limit"), default=12000)
                    fragment = text[offset : offset + limit]
                    return {
                        "requestId": request_id,
                        "status": "readable",
                        "artifactId": artifact.id,
                        "kind": artifact.kind,
                        "fileName": path.name,
                        "offset": offset,
                        "limit": limit,
                        "truncated": offset + limit < len(text),
                        "text": fragment,
                    }
                summary = self._summarize_authoring_artifact(artifact)
                if summary is not None:
                    result = {
                        "requestId": request_id,
                        "status": "summary-only",
                        "artifactId": artifact.id,
                        "kind": artifact.kind,
                        "summary": summary,
                    }
                    build_provenance = self._read_build_provenance_from_bundle(path)
                    if build_provenance is not None:
                        result["buildProvenance"] = build_provenance
                    return result
            except (BadZipFile, OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
                return {
                    "requestId": request_id,
                    "status": "unreadable",
                    "artifactId": artifact.id,
                    "kind": artifact.kind,
                    "error": str(exc),
                }
        return {
            "requestId": request_id,
            "status": "unsupported",
            "artifactId": artifact_id,
            "materialRef": material_ref,
        }

    def _non_negative_int(self, value, default: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(0, parsed)

    def _positive_int(self, value, default: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(1, parsed)

    def _merge_build_research_materials_from_text(self, session, job, text: str) -> None:
        new_materials = self._research_materials_from_text(text)
        if not new_materials:
            return
        job_input = dict(job.input or {})
        checkpoint = dict(job.checkpoint or {})
        materials = list(job_input.get("researchMaterials") or checkpoint.get("researchMaterials") or [])
        seen_urls = {
            material.get("url")
            for material in materials
            if isinstance(material, dict) and material.get("url")
        }
        for material in new_materials:
            if material.get("url") in seen_urls:
                continue
            materials.append(material)
            seen_urls.add(material.get("url"))
        job_input["researchMaterials"] = materials
        checkpoint["researchMaterials"] = materials
        job.input = job_input
        job.checkpoint = checkpoint
        session.flush()

    def _summarize_authoring_artifact(self, artifact: ArtifactRecord) -> dict | None:
        path = Path(artifact.path)
        if artifact.path.startswith("memory://"):
            return None
        try:
            if artifact.kind == "run-json":
                return self._summarize_run_document(
                    json.loads(path.read_text(encoding="utf-8"))
                )
            if artifact.kind == "scenario-json":
                return self._summarize_scenario_document(
                    json.loads(path.read_text(encoding="utf-8"))
                )
            if artifact.kind == "scenario-bundle":
                return self._summarize_scenario_bundle(path)
            if artifact.kind == "prepared-bundle":
                return self._summarize_prepared_bundle(path)
            if artifact.kind == "campaign-json":
                return self._summarize_campaign_document(
                    json.loads(path.read_text(encoding="utf-8"))
                )
            if artifact.kind in {"background-package", "rule-package"}:
                return self._summarize_library_bundle(path)
            if artifact.kind == "review-md":
                return self._summarize_text_material(artifact, path)
            if artifact.kind == "other" and path.suffix.lower() in _TEXT_MATERIAL_SUFFIXES:
                return self._summarize_text_material(artifact, path)
        except (BadZipFile, OSError, KeyError, ValueError, json.JSONDecodeError):
            return {"status": "unreadable"}
        return None

    def _summarize_text_material(self, artifact: ArtifactRecord, path: Path) -> dict:
        text = path.read_text(encoding="utf-8")
        clipped = self._clip_text(text, max_length=1600) or ""
        return {
            "status": "readable",
            "fileName": path.name,
            "sourcePath": (artifact.source or {}).get("sourcePath"),
            "sizeBytes": artifact.size_bytes,
            "truncated": len(text.strip()) > len(clipped.removesuffix("...")),
            "text": clipped,
        }

    def _summarize_scenario_bundle(self, path: Path) -> dict:
        with ZipFile(path, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            scenario_file = (manifest.get("primary") or {}).get("file")
            scenario = (
                json.loads(archive.read(scenario_file).decode("utf-8"))
                if scenario_file
                else {}
            )
            build_provenance = self._read_build_provenance_sidecar(archive)
        summary = {
            "bundleType": manifest.get("bundleType"),
            "scenarioId": manifest.get("scenarioId") or self._scenario_document_id(scenario),
            **self._summarize_scenario_document(scenario),
        }
        compact_provenance = self._compact_build_provenance(build_provenance)
        if compact_provenance is not None:
            summary["buildProvenance"] = compact_provenance
        return summary

    def _source_scenario_context_from_build_inputs(self, session, job) -> dict | None:
        for artifact_id in job.input_artifact_ids or []:
            artifact = get_artifact(session, artifact_id)
            if artifact is None or artifact.path.startswith("memory://"):
                continue
            try:
                scenario = self._source_scenario_document_from_artifact(artifact)
            except (BadZipFile, OSError, KeyError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(scenario, dict):
                continue
            meta = scenario.get("meta") or {}
            source = self._valid_scenario_source(meta.get("source"), default=None)
            if source is None:
                continue
            context = {
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "source": source,
            }
            if source == "continue" and isinstance(scenario.get("continuation"), dict):
                context["continuation"] = scenario["continuation"]
            return context
        return self._campaign_context_from_build_inputs(session, job)

    def _campaign_context_from_build_inputs(self, session, job) -> dict | None:
        for artifact_id in job.input_artifact_ids or []:
            artifact = get_artifact(session, artifact_id)
            if (
                artifact is None
                or artifact.kind != "campaign-json"
                or artifact.path.startswith("memory://")
            ):
                continue
            try:
                campaign = json.loads(Path(artifact.path).read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(campaign, dict):
                continue
            continuation = self._continuation_from_campaign_document(campaign)
            if continuation is None:
                continue
            return {
                "artifactId": artifact.id,
                "kind": artifact.kind,
                "source": "continue",
                "continuation": continuation,
            }
        return None

    def _source_scenario_document_from_artifact(self, artifact: ArtifactRecord) -> dict | None:
        path = Path(artifact.path)
        if artifact.kind == "scenario-json":
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else None
        if artifact.kind == "scenario-bundle":
            with ZipFile(path, "r") as archive:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                primary_file = self._safe_zip_member_path(
                    (manifest.get("primary") or {}).get("file")
                )
                if primary_file is None:
                    return None
                value = json.loads(archive.read(primary_file).decode("utf-8"))
                return value if isinstance(value, dict) else None
        if artifact.kind == "prepared-bundle":
            with ZipFile(path, "r") as archive:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                scenario_file = self._safe_zip_member_path(
                    (manifest.get("carriedScenario") or {}).get("file")
                )
                if scenario_file is None:
                    return None
                value = json.loads(archive.read(scenario_file).decode("utf-8"))
                return value if isinstance(value, dict) else None
        return None

    def _summarize_prepared_bundle(self, path: Path) -> dict:
        with ZipFile(path, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            scenario_file = (manifest.get("carriedScenario") or {}).get("file")
            session_file = (manifest.get("primary") or {}).get("file")
            run_file = (manifest.get("liveSave") or {}).get("file")
            scenario = (
                json.loads(archive.read(scenario_file).decode("utf-8"))
                if scenario_file
                else {}
            )
            session_doc = (
                json.loads(archive.read(session_file).decode("utf-8"))
                if session_file
                else {}
            )
            run_state = (
                json.loads(archive.read(run_file).decode("utf-8")) if run_file else {}
            )
            build_provenance = self._read_build_provenance_sidecar(archive)
        summary = {
            "bundleType": manifest.get("bundleType"),
            "scenarioId": manifest.get("scenarioId") or self._scenario_document_id(scenario),
            "scenario": self._summarize_scenario_document(scenario),
            "session": self._summarize_session_document(session_doc),
        }
        if run_state:
            summary["run"] = self._summarize_run_document(run_state)
        compact_provenance = self._compact_build_provenance(build_provenance)
        if compact_provenance is not None:
            summary["buildProvenance"] = compact_provenance
        return summary

    def _summarize_library_bundle(self, path: Path) -> dict:
        with ZipFile(path, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            primary = manifest.get("primary") or {}
            primary_file = primary.get("file")
            primary_doc = (
                json.loads(archive.read(primary_file).decode("utf-8"))
                if primary_file
                else {}
            )
            build_provenance = self._read_build_provenance_sidecar(archive)
        summary = {
            "bundleType": manifest.get("bundleType"),
            "primaryRole": primary.get("role"),
            "primaryFile": primary_file,
            "packageId": (primary_doc.get("meta") or {}).get("id"),
        }
        compact_provenance = self._compact_build_provenance(build_provenance)
        if compact_provenance is not None:
            summary["buildProvenance"] = compact_provenance
        return {key: value for key, value in summary.items() if value is not None}

    def _read_build_provenance_from_bundle(self, path: Path) -> dict | None:
        try:
            with ZipFile(path, "r") as archive:
                return self._read_build_provenance_sidecar(archive)
        except (BadZipFile, OSError):
            return None

    def _read_build_provenance_sidecar(self, archive: ZipFile) -> dict | None:
        try:
            value = json.loads(archive.read("build-provenance.json").decode("utf-8"))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def _compact_build_provenance(self, provenance: dict | None) -> dict | None:
        if not isinstance(provenance, dict):
            return None
        compact = {
            "phase": provenance.get("phase"),
            "jobId": provenance.get("jobId"),
            "productType": provenance.get("productType"),
            "brief": self._clip_text(provenance.get("brief"), max_length=500),
            "sourceArtifacts": self._compact_provenance_refs(
                provenance.get("sourceArtifacts") or [],
                keys=("artifactId", "kind"),
            ),
            "researchMaterials": self._compact_provenance_refs(
                provenance.get("researchMaterials") or [],
                keys=("kind", "url", "status"),
            ),
            "confirmedMilestones": [
                self._compact_confirmed_milestone(milestone)
                for milestone in (provenance.get("confirmedMilestones") or [])[:8]
                if isinstance(milestone, dict)
            ],
        }
        return {
            key: value
            for key, value in compact.items()
            if value is not None and value != []
        }

    def _compact_provenance_refs(self, refs: list, keys: tuple[str, ...]) -> list[dict]:
        compact_refs = []
        for ref in refs[:8]:
            if not isinstance(ref, dict):
                continue
            compact = {}
            for key in keys:
                value = ref.get(key)
                if isinstance(value, str) and value.strip():
                    compact[key] = self._clip_text(value, max_length=500)
            if compact:
                compact_refs.append(compact)
        return compact_refs

    def _compact_confirmed_milestone(self, milestone: dict) -> dict:
        compact = {
            "id": milestone.get("id"),
            "title": milestone.get("title"),
            "summary": self._clip_text(milestone.get("summary"), max_length=700),
        }
        return {
            key: value
            for key, value in compact.items()
            if isinstance(value, str) and value.strip()
        }

    def _summarize_scenario_document(self, scenario: dict) -> dict:
        player_setup = scenario.get("playerSetup") or {}
        return {
            "scenarioId": self._scenario_document_id(scenario),
            "brief": self._clip_text(player_setup.get("briefSpoilerFree")),
            "partySize": player_setup.get("partySize"),
            "castingOptions": [
                self._compact_named_item(option)
                for option in (player_setup.get("castingOptions") or [])[:4]
                if isinstance(option, dict)
            ],
            "difficultyPresets": [
                self._compact_named_item(option)
                for option in (scenario.get("difficultyPresets") or [])[:4]
                if isinstance(option, dict)
            ],
            "optionalRules": [
                self._compact_named_item(rule)
                for rule in (player_setup.get("optionalRules") or [])[:4]
                if isinstance(rule, dict)
            ],
        }

    def _summarize_session_document(self, session_doc: dict) -> dict:
        return {
            "sessionId": session_doc.get("sessionId"),
            "difficulty": session_doc.get("difficulty"),
            "optionalRuleRefs": session_doc.get("optionalRuleRefs") or [],
            "playerCharacters": [
                self._compact_character(character)
                for character in (session_doc.get("playerCharacters") or [])[:6]
                if isinstance(character, dict)
            ],
        }

    def _summarize_run_document(self, run_state: dict) -> dict:
        return {
            "campaignId": (run_state.get("meta") or {}).get("campaignId"),
            "activeScenario": run_state.get("activeScenario") or {},
            "party": [
                self._compact_character(member)
                for member in (run_state.get("party") or [])[:6]
                if isinstance(member, dict)
            ],
            "recentSessionLog": self._compact_recent_session_log(
                run_state.get("sessionLog") or []
            ),
            "pending": self._clip_sequence(run_state.get("pending") or [], limit=5),
            "worldState": self._compact_json(run_state.get("worldState") or {}),
        }

    def _summarize_campaign_document(self, campaign: dict) -> dict:
        meta = campaign.get("meta") or {}
        return {
            "campaignId": meta.get("campaignId"),
            "title": self._clip_text(meta.get("title")),
            "backgroundStack": meta.get("backgroundStack") or [],
            "worldState": self._compact_json(campaign.get("worldState") or {}),
            "party": [
                self._compact_character(member)
                for member in (campaign.get("party") or [])[:6]
                if isinstance(member, dict)
            ],
            "scenarioLog": self._compact_scenario_log(
                campaign.get("scenarioLog") or []
            ),
            "standingConfig": self._compact_json(campaign.get("standingConfig") or {}),
            "longHorizon": self._compact_json(campaign.get("longHorizon") or {}),
            "ruleDataExtensions": self._compact_content_extensions(
                campaign.get("ruleDataExtensions") or []
            ),
            "promotionLog": self._clip_sequence(
                campaign.get("promotionLog") or [],
                limit=5,
            ),
            "promotionCandidates": self._campaign_promotion_candidates(campaign),
        }

    def _continuation_from_campaign_document(self, campaign: dict) -> dict | None:
        meta = campaign.get("meta") or {}
        campaign_id = self._string_field(meta, "campaignId")
        if not campaign_id:
            return None
        continuation = {"fromCampaign": campaign_id}
        if isinstance(campaign.get("worldState"), dict):
            continuation["carriedWorld"] = campaign["worldState"]
        if isinstance(campaign.get("party"), list):
            continuation["carriedParty"] = campaign["party"]
        if isinstance(campaign.get("standingConfig"), dict):
            continuation["carriedStandingConfig"] = campaign["standingConfig"]
        if isinstance(campaign.get("longHorizon"), dict):
            continuation["carriedLongHorizon"] = campaign["longHorizon"]
        if isinstance(campaign.get("ruleDataExtensions"), list):
            continuation["carriedRuleData"] = campaign["ruleDataExtensions"]
        return continuation

    def _scenario_document_id(self, scenario: dict) -> str | None:
        meta = scenario.get("meta") or {}
        value = meta.get("scenarioId") or scenario.get("scenarioId")
        return str(value) if value is not None else None

    def _compact_named_item(self, item: dict) -> dict:
        compact = {
            "id": item.get("id"),
            "name": item.get("name") or item.get("title"),
        }
        for key in (
            "descriptionSpoilerFree",
            "impactSpoilerFree",
            "experienceNote",
            "summary",
        ):
            if item.get(key):
                compact[key] = self._clip_text(item.get(key))
                break
        return {key: value for key, value in compact.items() if value is not None}

    def _compact_character(self, character: dict) -> dict:
        compact = {
            "seatId": character.get("seatId"),
            "id": character.get("id"),
            "name": character.get("name"),
            "castingOptionRef": character.get("castingOptionRef"),
            "summary": self._clip_text(character.get("summary")),
        }
        return {key: value for key, value in compact.items() if value is not None}

    def _compact_recent_session_log(self, session_log: list) -> list:
        entries: list[dict | str] = []
        for entry in session_log[-3:]:
            if isinstance(entry, dict):
                compact = {"turn": entry.get("turn")}
                for key in ("public", "summary", "text"):
                    if entry.get(key):
                        compact[key] = self._clip_text(entry.get(key), max_length=240)
                        break
                entries.append({key: value for key, value in compact.items() if value is not None})
            else:
                entries.append(self._clip_text(entry, max_length=240))
        return entries

    def _compact_scenario_log(self, scenario_log: list) -> list:
        entries = []
        for entry in scenario_log[-5:]:
            if not isinstance(entry, dict):
                continue
            compact = {
                "scenarioId": entry.get("scenarioId"),
                "status": entry.get("status"),
                "outcome": self._clip_text(entry.get("outcome"), max_length=240),
                "recap": self._clip_text(entry.get("recap"), max_length=360),
            }
            entries.append(
                {key: value for key, value in compact.items() if value is not None}
            )
        return entries

    def _compact_content_extensions(self, extensions: list) -> list:
        entries = []
        for extension in extensions[:8]:
            if not isinstance(extension, dict):
                continue
            compact = {}
            for key in ("id", "type", "rulePackage", "origin", "stage"):
                value = extension.get(key)
                if isinstance(value, str) and value.strip():
                    compact[key] = self._clip_text(value, max_length=300)
            definition = extension.get("def")
            if isinstance(definition, dict):
                for key in ("label", "name", "summary", "rules"):
                    value = definition.get(key)
                    if isinstance(value, str) and value.strip():
                        compact[key] = self._clip_text(value, max_length=300)
            if compact:
                entries.append(compact)
        return entries

    def _campaign_promotion_candidates(self, campaign: dict) -> dict:
        world_state = campaign.get("worldState") or {}
        overlay = world_state.get("overlay") if isinstance(world_state, dict) else {}
        return {
            "authorConfirmationRequired": True,
            "serviceMustNotAutoPromote": True,
            "background-package": self._background_promotion_candidates(
                overlay if isinstance(overlay, dict) else {},
                campaign.get("longHorizon") or {},
            ),
            "rule-package": self._compact_content_extensions(
                campaign.get("ruleDataExtensions") or []
            ),
            "promotionLog": self._clip_sequence(
                campaign.get("promotionLog") or [],
                limit=5,
            ),
        }

    def _background_promotion_candidates(
        self,
        overlay: dict,
        long_horizon,
    ) -> list[dict]:
        candidates: list[dict] = []
        for event in (overlay.get("events") or [])[:5]:
            if not isinstance(event, dict):
                continue
            compact = {
                "kind": "event",
                "id": event.get("id"),
                "when": event.get("when"),
                "description": self._clip_text(
                    event.get("description"),
                    max_length=300,
                ),
                "provenance": event.get("provenance"),
            }
            candidates.append(
                {key: value for key, value in compact.items() if value is not None}
            )
        for clock in (overlay.get("clocks") or [])[:5]:
            if not isinstance(clock, dict):
                continue
            compact = {
                "kind": "clock",
                "id": clock.get("id"),
                "name": self._clip_text(clock.get("name"), max_length=200),
                "segments": clock.get("segments"),
                "filled": clock.get("filled"),
            }
            candidates.append(
                {key: value for key, value in compact.items() if value is not None}
            )
        if isinstance(long_horizon, dict) and long_horizon:
            candidates.append(
                {
                    "kind": "longHorizon",
                    "summary": self._compact_json(long_horizon),
                }
            )
        return candidates

    def _compact_json(self, value) -> str:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        return self._clip_text(text, max_length=500)

    def _clip_sequence(self, values: list, limit: int) -> list:
        clipped = []
        for value in values[:limit]:
            clipped.append(self._clip_text(value, max_length=200))
        return clipped

    def _clip_text(self, value, max_length: int = 300) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if len(text) <= max_length:
            return text
        return f"{text[: max_length - 3]}..."

    def _first_build_milestone(self, product_type: str) -> tuple[str, str]:
        milestones = build_milestones_for_product(product_type)
        return milestones[0]

    def _build_product_label(self, product_type: str) -> str:
        if product_type == "background-package":
            return "background-package"
        if product_type == "rule-package":
            return "rule-package"
        return "scenario-bundle"

    def _next_build_milestone_id(self, current_id: str, product_type: str) -> str | None:
        ids = [
            milestone_id
            for milestone_id, _title in build_milestones_for_product(product_type)
        ]
        try:
            index = ids.index(current_id)
        except ValueError:
            return ids[0]
        next_index = index + 1
        if next_index >= len(ids):
            return None
        return ids[next_index]

    def _missing_build_milestones(self, checkpoint: dict) -> list[str]:
        confirmed_ids = {
            milestone.get("id")
            for milestone in checkpoint.get("confirmedMilestones") or []
            if isinstance(milestone, dict)
        }
        product_type = str(checkpoint.get("productType") or "scenario-bundle")
        return [
            title
            for milestone_id, title in build_milestones_for_product(product_type)
            if milestone_id not in confirmed_ids
        ]

    def _fallback_build_milestone_draft(
        self,
        milestone_id: str,
        brief: str,
        confirmed_milestones: list[dict],
        product_type: str = "scenario-bundle",
    ) -> dict:
        title = dict(build_milestones_for_product(product_type)).get(
            milestone_id,
            milestone_id,
        )
        return self.build_runner.fallback_milestone_draft(
            milestone_id,
            title,
            brief,
            confirmed_milestones,
        )

    def _render_build_milestone_draft(self, job_id: str, draft: dict) -> str:
        lines = [
            "共创草案已生成。",
            f"当前创作环节：{draft['title']}",
            "",
            str(draft.get("summary") or ""),
        ]
        self._extend_build_review_section(lines, "作者可读世界图", draft.get("worldMap"))
        self._extend_build_review_section(lines, "这一轮变更", draft.get("changeLedger"))
        self._extend_build_review_section(lines, "需要拍板", draft.get("reviewFocus"))
        self._extend_build_pending_facts(lines, draft.get("pendingFacts"))
        questions = draft.get("questions") or []
        if questions:
            lines.extend(["", "需要作者确认的问题："])
            lines.extend(f"- {question}" for question in questions)
        lines.extend(
            [
                "",
                self._render_build_milestone_action_hint(),
            ]
        )
        return "\n".join(lines)

    def _render_build_milestone_action_hint(self) -> str:
        return (
            "可以直接用自然语言继续补充或修订；"
            "如果这一段可以定稿，发起者直接说“确认当前里程碑”或“就这样”。"
        )

    def _render_build_final_action_hint(self) -> str:
        return "如果这些都没问题，发起者直接说“导出产物”或“封包”来生成产物。"

    def _extend_build_review_section(
        self,
        lines: list[str],
        title: str,
        items,
    ) -> None:
        normalized = self._build_review_items(items)
        if not normalized:
            return
        lines.extend(["", f"{title}："])
        lines.extend(f"- {item}" for item in normalized)

    def _extend_build_pending_facts(self, lines: list[str], facts) -> None:
        normalized = self._build_pending_fact_items(facts)
        if not normalized:
            return
        lines.extend(["", "待确认承重事实："])
        lines.extend(f"- {item}" for item in normalized)

    def _build_review_items(self, items) -> list[str]:
        if not isinstance(items, list):
            return []
        return [str(item).strip() for item in items if str(item).strip()]

    def _build_pending_fact_items(self, facts) -> list[str]:
        if not isinstance(facts, list):
            return []
        rendered = []
        for fact in facts:
            if isinstance(fact, dict):
                subject = str(fact.get("subject") or "").strip()
                value = str(fact.get("fact") or fact.get("value") or "").strip()
                status = str(fact.get("status") or "pending-review").strip()
                if subject and value:
                    rendered.append(f"{subject}: {value} ({status})")
                elif value:
                    rendered.append(f"{value} ({status})")
            elif str(fact).strip():
                rendered.append(str(fact).strip())
        return rendered

    def _build_scenario_manifest(
        self,
        scenario_id: str,
        scenario_file: str,
        vendored_dependencies: list[dict] | None = None,
    ) -> dict:
        manifest = {
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "scenarioId": scenario_id,
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": scenario_file},
            "mustNotContain": ["*.review.md", "*.camp.json"],
        }
        if vendored_dependencies:
            manifest["vendoredDependencies"] = vendored_dependencies
        return manifest

    def _build_minimal_scenario_document(
        self,
        job,
        scenario_id: str,
        scenario_dependencies: dict | None = None,
        source_scenario_context: dict | None = None,
    ) -> dict:
        brief = str(job.input.get("brief") or "Untitled scenario").strip() or "Untitled scenario"
        confirmed_milestones = (job.checkpoint or {}).get("confirmedMilestones") or []
        player_packaging = self._player_packaging_from_milestones(confirmed_milestones)
        intended_experience = self._infer_intended_experience(brief, confirmed_milestones)
        source_scenario_context = source_scenario_context or {}
        scenario_source = self._valid_scenario_source(
            source_scenario_context.get("source"),
            default="request",
        )
        player_setup = {
            "briefSpoilerFree": player_packaging.get("briefSpoilerFree", brief),
            "partySize": self._normalize_party_size(
                player_packaging.get(
                    "partySize",
                    {"min": 1, "max": 4, "supportsSolo": True},
                )
            ),
            "castingOptions": self._normalize_casting_options(
                player_packaging.get(
                    "castingOptions",
                    [
                        {
                            "id": "investigator",
                            "name": "Investigator",
                            "descriptionSpoilerFree": (
                                "A player-created lead with a personal reason to enter the premise."
                            ),
                            "hardRequirements": [
                                {
                                    "id": "premise-tie",
                                    "text": "Must have a personal reason to enter the premise.",
                                    "mustMention": "personal reason",
                                }
                            ],
                            "characterCreation": {
                                "hardRequirements": [
                                    "Must have a personal reason to enter the premise."
                                ]
                            },
                        },
                        {
                            "id": "witness",
                            "name": "Witness",
                            "descriptionSpoilerFree": (
                                "A player-created witness who notices what others miss."
                            ),
                            "hardRequirements": [
                                {
                                    "id": "scene-tie",
                                    "text": "Must explain why they are present when events begin.",
                                    "mustMention": "present",
                                }
                            ],
                            "characterCreation": {
                                "hardRequirements": [
                                    "Must explain why they are present when events begin."
                                ]
                            },
                        }
                    ],
                )
            ),
            "optionalRules": player_packaging.get(
                "optionalRules",
                [
                    {
                        "id": "low-combat",
                        "name": "Low combat focus",
                        "impactSpoilerFree": "Keeps pressure on investigation and choices.",
                    }
                ],
            ),
        }
        scenario = {
            "meta": {
                "scenarioId": scenario_id,
                "schemaVersion": "0.1",
                "contentMode": "authored-scenario",
                "source": scenario_source,
                "intendedExperience": intended_experience,
                "experienceProfile": {
                    "anchor": brief,
                    "axes": [
                        {
                            "axis": intended_experience,
                            "role": "dominant",
                            "value": "Player-facing discovery and consequential choices.",
                            "successConditions": (
                                "Players can understand what matters and change the outcome."
                            ),
                            "antiGoals": "Do not reduce the table to a fixed railroad.",
                            "provenance": "derived",
                        }
                    ],
                },
                "scope": self._scenario_scope_from_milestones(confirmed_milestones),
                "buildMilestones": [
                    {
                        "id": milestone.get("id"),
                        "title": milestone.get("title"),
                        "status": milestone.get("status"),
                    }
                    for milestone in confirmed_milestones
                    if isinstance(milestone, dict)
                ],
            },
            "playerSetup": player_setup,
            "difficultyPresets": player_packaging.get(
                "difficultyPresets",
                [
                    {
                        "id": "standard",
                        "name": "Standard",
                        "experienceNote": "Keeps consequences visible without ending play abruptly.",
                    }
                ],
            ),
            "hardConstraints": self._scenario_hard_constraints_from_milestones(
                confirmed_milestones
            )
            or [
                {
                    "constraint": "Respect the established premise and player-facing menu.",
                    "tier": "locked",
                }
            ],
            "arc": self._scenario_arc_from_milestones(confirmed_milestones, brief),
            "defaultTimeline": self._scenario_default_timeline_from_milestones(
                confirmed_milestones
            )
            or [
                {
                    "seq": 1,
                    "description": (
                        "If the players do not intervene, the premise reaches its natural "
                        "pressure point."
                    ),
                }
            ],
            "endingConditions": self._scenario_ending_conditions_from_milestones(
                confirmed_milestones
            )
            or [{"trigger": "The table resolves the central question of the scenario."}],
        }
        scenario_dependencies = scenario_dependencies or {}
        background_refs = scenario_dependencies.get("backgroundPackages") or []
        rule_refs = scenario_dependencies.get("rulePackages") or []
        if background_refs:
            scenario["meta"]["backgroundPackages"] = background_refs
        if rule_refs:
            scenario["meta"]["rulePackages"] = rule_refs
        if scenario_source == "continue" and isinstance(
            source_scenario_context.get("continuation"),
            dict,
        ):
            scenario["continuation"] = source_scenario_context["continuation"]
        if "accessPoints" in player_packaging:
            scenario["accessPoints"] = self._normalize_access_points(
                player_packaging["accessPoints"]
            )
        if "strongStart" in player_packaging:
            scenario["strongStart"] = self._normalize_strong_start(
                player_packaging["strongStart"]
            )
        if "statSchema" in player_packaging:
            scenario["statSchema"] = player_packaging["statSchema"]
        else:
            scenario["statSchema"] = {
                "mode": "freeform",
                "dimensions": [
                    {
                        "id": "resolve",
                        "name": "Resolve",
                        "meaning": "Acting under pressure when the world answers back.",
                    }
                ],
            }
        local_canon = self._scenario_local_canon_from_milestones(confirmed_milestones)
        if local_canon:
            scenario["localCanon"] = local_canon
        return scenario

    def _build_scenario_dependencies(self, session, job) -> dict:
        dependency_state = {
            "backgroundPackages": [],
            "rulePackages": [],
            "manifestEntries": [],
            "members": {},
        }
        reserved_member_paths: set[str] = set()
        reserved_dependency_roots: set[str] = set()
        for artifact_id in job.input_artifact_ids or []:
            artifact = get_artifact(session, artifact_id)
            if artifact is None or artifact.kind not in {"background-package", "rule-package"}:
                continue
            dependency = self._scenario_dependency_from_library_artifact(
                artifact,
                reserved_member_paths=reserved_member_paths,
                reserved_dependency_roots=reserved_dependency_roots,
            )
            if dependency is None:
                continue
            if artifact.kind == "background-package":
                dependency_state["backgroundPackages"].append(dependency["ref"])
            else:
                dependency_state["rulePackages"].append(dependency["ref"])
            dependency_state["manifestEntries"].append(dependency["manifestEntry"])
            dependency_state["members"].update(dependency["members"])
            reserved_member_paths.update(dependency["members"])
            dependency_root = dependency.get("dependencyRoot")
            if isinstance(dependency_root, str):
                reserved_dependency_roots.add(dependency_root)
        dependency_state["backgroundPackages"] = self._dedupe_dependency_refs(
            dependency_state["backgroundPackages"],
        )
        dependency_state["rulePackages"] = self._dedupe_dependency_refs(
            dependency_state["rulePackages"],
        )
        return dependency_state

    def _scenario_dependency_from_library_artifact(
        self,
        artifact: ArtifactRecord,
        reserved_member_paths: set[str] | None = None,
        reserved_dependency_roots: set[str] | None = None,
    ) -> dict | None:
        path = Path(artifact.path)
        try:
            with ZipFile(path, "r") as archive:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                primary_file = self._safe_zip_member_path((manifest.get("primary") or {}).get("file"))
                if primary_file is None:
                    return None
                primary_doc = json.loads(archive.read(primary_file).decode("utf-8"))
                package_meta = primary_doc.get("meta") if isinstance(primary_doc, dict) else {}
                package_id = self._string_field(package_meta or {}, "id")
                version = self._string_field(package_meta or {}, "version")
                if not package_id or not version:
                    return None
                if artifact.kind == "background-package":
                    return self._background_dependency_from_archive(
                        archive,
                        primary_file,
                        package_id,
                        version,
                        reserved_member_paths or set(),
                    )
                return self._rule_dependency_from_archive(
                    archive,
                    primary_file,
                    package_id,
                    version,
                    reserved_dependency_roots or set(),
                )
        except (BadZipFile, OSError, KeyError, UnicodeDecodeError, json.JSONDecodeError):
            return None

    def _background_dependency_from_archive(
        self,
        archive: ZipFile,
        primary_file: str,
        package_id: str,
        version: str,
        reserved_member_paths: set[str],
    ) -> dict:
        path_id = self._safe_dependency_path_segment(package_id)
        path_version = self._safe_dependency_path_segment(version)
        base_name = f"{path_id}@{path_version}"
        dest = self._unique_background_dependency_file(
            base_name,
            package_id,
            version,
            primary_file,
            reserved_member_paths,
        )
        data = archive.read(primary_file)
        return {
            "ref": {"package": package_id, "version": version},
            "manifestEntry": {
                "role": "background-package",
                "package": package_id,
                "version": version,
                "file": dest,
                "sha256": self._sha256_bytes(data),
            },
            "members": {dest: data},
            "dependencyRoot": dest,
        }

    def _rule_dependency_from_archive(
        self,
        archive: ZipFile,
        primary_file: str,
        package_id: str,
        version: str,
        reserved_dependency_roots: set[str],
    ) -> dict:
        path_id = self._safe_dependency_path_segment(package_id)
        path_version = self._safe_dependency_path_segment(version)
        base_name = f"{path_id}@{path_version}"
        root = self._unique_rule_dependency_root(
            base_name,
            package_id,
            version,
            primary_file,
            reserved_dependency_roots,
        )
        members: dict[str, bytes] = {}
        member_names: list[str] = []
        primary_dest = f"{root}/{Path(primary_file).name}"
        primary_data = archive.read(primary_file)
        members[primary_dest] = primary_data
        for info in archive.infolist():
            source_member = self._safe_zip_member_path(info.filename)
            if source_member is None or source_member in {
                "manifest.json",
                primary_file,
                "index.md",
                "build-provenance.json",
            }:
                continue
            if info.is_dir():
                continue
            dest = f"{root}/{source_member}"
            members[dest] = archive.read(source_member)
            member_names.append(dest)
        return {
            "ref": {"package": package_id, "version": version},
            "manifestEntry": {
                "role": "rule-engine",
                "package": package_id,
                "version": version,
                "file": primary_dest,
                "members": member_names,
                "sha256": self._sha256_bytes(primary_data),
            },
            "members": members,
            "dependencyRoot": root,
        }

    def _dedupe_dependency_refs(self, refs: list[dict]) -> list[dict]:
        deduped = []
        seen = set()
        for ref in refs:
            key = (ref.get("package"), ref.get("version"))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(ref)
        return deduped

    def _sha256_bytes(self, data: bytes) -> str:
        return sha256(data).hexdigest()

    def _safe_dependency_path_segment(self, value: str) -> str:
        parts = []
        for part in value.replace("\\", "/").split("/"):
            if part in {"", ".", ".."}:
                continue
            safe_part = re.sub(r"[^A-Za-z0-9_.-]+", "-", part).strip(".-")
            if safe_part:
                parts.append(safe_part)
        safe = re.sub(r"-+", "-", "-".join(parts)).strip(".-")
        return safe or "package"

    def _unique_background_dependency_file(
        self,
        base_name: str,
        package_id: str,
        version: str,
        primary_file: str,
        reserved_member_paths: set[str],
    ) -> str:
        dest = f"deps/{base_name}.bgpkg.json"
        if dest not in reserved_member_paths:
            return dest
        suffix = self._dependency_path_fingerprint(
            "background-package",
            package_id,
            version,
            primary_file,
        )
        candidate = f"deps/{base_name}--{suffix}.bgpkg.json"
        counter = 2
        while candidate in reserved_member_paths:
            candidate = f"deps/{base_name}--{suffix}-{counter}.bgpkg.json"
            counter += 1
        return candidate

    def _unique_rule_dependency_root(
        self,
        base_name: str,
        package_id: str,
        version: str,
        primary_file: str,
        reserved_dependency_roots: set[str],
    ) -> str:
        root = f"deps/{base_name}.ruleengine"
        if root not in reserved_dependency_roots:
            return root
        suffix = self._dependency_path_fingerprint(
            "rule-engine",
            package_id,
            version,
            primary_file,
        )
        candidate = f"deps/{base_name}--{suffix}.ruleengine"
        counter = 2
        while candidate in reserved_dependency_roots:
            candidate = f"deps/{base_name}--{suffix}-{counter}.ruleengine"
            counter += 1
        return candidate

    def _dependency_path_fingerprint(
        self,
        role: str,
        package_id: str,
        version: str,
        primary_file: str,
    ) -> str:
        raw = "\0".join([role, package_id, version, primary_file]).encode("utf-8")
        return sha256(raw).hexdigest()[:8]

    def _infer_intended_experience(
        self,
        brief: str,
        confirmed_milestones: list[dict],
    ) -> str:
        haystack = " ".join(
            [
                brief,
                *[
                    str(milestone.get("summary") or "")
                    for milestone in confirmed_milestones
                    if isinstance(milestone, dict)
                ],
            ]
        ).lower()
        if any(token in haystack for token in ("mystery", "investigat", "haunted", "ghost")):
            return "mystery"
        if any(token in haystack for token in ("explor", "journey", "travel")):
            return "exploration"
        if any(token in haystack for token in ("combat", "war", "battle", "conflict")):
            return "conflict"
        return "mixed"

    def _scenario_scope_from_milestones(self, confirmed_milestones: list[dict]) -> dict:
        scope = self._proposal_value(confirmed_milestones, "scope")
        target_scale = self._proposal_string(confirmed_milestones, "targetScale")
        primary_currency = self._proposal_string(confirmed_milestones, "primaryCurrency")
        content_budget = self._proposal_dict(confirmed_milestones, "contentBudget")
        if isinstance(scope, dict):
            target_scale = target_scale or self._string_field(scope, "targetScale")
            primary_currency = primary_currency or self._string_field(
                scope,
                "primaryCurrency",
            )
            if not content_budget and isinstance(scope.get("contentBudget"), dict):
                content_budget = dict(scope["contentBudget"])
        elif isinstance(scope, str) and scope:
            target_scale = target_scale or scope
        target_scale = target_scale or "one-shot"
        if target_scale not in {"one-shot", "mini-campaign", "long-campaign"}:
            target_scale = "one-shot"
        if primary_currency not in {"beats", "nodes", "fronts"}:
            primary_currency = "beats"
        return {
            "targetScale": target_scale,
            "primaryCurrency": primary_currency,
            "contentBudget": self._normalize_content_budget(content_budget),
        }

    def _proposal_value(self, confirmed_milestones: list[dict], key: str):
        for milestone in confirmed_milestones:
            if not isinstance(milestone, dict):
                continue
            proposal = milestone.get("proposal")
            if isinstance(proposal, dict) and key in proposal:
                return proposal[key]
        return None

    def _proposal_string(self, confirmed_milestones: list[dict], key: str) -> str | None:
        value = self._proposal_value(confirmed_milestones, key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    def _proposal_dict(self, confirmed_milestones: list[dict], key: str) -> dict | None:
        value = self._proposal_value(confirmed_milestones, key)
        if isinstance(value, dict) and value:
            return dict(value)
        return None

    def _normalize_content_budget(self, value) -> dict:
        allowed_keys = ("beats", "nodes", "fronts")
        if not isinstance(value, dict):
            return {"beats": 3}
        budget = {}
        for key in allowed_keys:
            amount = value.get(key)
            if isinstance(amount, int) and amount > 0:
                budget[key] = amount
        return budget or {"beats": 3}

    def _scenario_hard_constraints_from_milestones(
        self,
        confirmed_milestones: list[dict],
    ) -> list:
        value = self._proposal_value(confirmed_milestones, "hardConstraints")
        if not isinstance(value, list):
            return []
        constraints = []
        for item in value:
            if isinstance(item, str) and item.strip():
                constraints.append(item.strip())
                continue
            if not isinstance(item, dict):
                continue
            constraint = self._string_field(item, "constraint")
            tier = self._string_field(item, "tier")
            if not constraint or tier not in {"locked", "overridable"}:
                continue
            normalized = {"constraint": constraint, "tier": tier}
            override_cost = self._string_field(item, "overrideCost")
            if override_cost:
                normalized["overrideCost"] = override_cost
            constraints.append(normalized)
        return constraints

    def _scenario_arc_from_milestones(
        self,
        confirmed_milestones: list[dict],
        brief: str,
    ) -> dict:
        value = self._proposal_value(confirmed_milestones, "arc")
        if not isinstance(value, dict):
            return {"throughline": brief}
        throughline = self._string_field(value, "throughline")
        if not throughline:
            return {"throughline": brief}
        arc = {"throughline": throughline}
        for key in ("stakesOrDraw", "climax", "curveNote"):
            text = self._string_field(value, key)
            if text:
                arc[key] = text
        beats = self._normalize_scenario_beats(value.get("beats"))
        if beats:
            arc["beats"] = beats
        return arc

    def _normalize_scenario_beats(self, value) -> list[dict]:
        if not isinstance(value, list):
            return []
        beats = []
        for beat in value:
            if not isinstance(beat, dict):
                continue
            beat_id = self._string_field(beat, "id")
            agenda = self._string_field(beat, "agenda")
            if not beat_id or not agenda:
                continue
            normalized = {"id": beat_id, "agenda": agenda}
            beat_kind = self._string_field(beat, "beatKind")
            if beat_kind in {"agenda", "draw", "texture"}:
                normalized["beatKind"] = beat_kind
            for key in (
                "summary",
                "resolution",
                "carryingCapacity",
                "crystallizeCharter",
            ):
                text = self._string_field(beat, key)
                if text:
                    normalized[key] = text
            scale_hint = self._string_field(beat, "scaleHint")
            if scale_hint in {"moment", "scene", "sequence", "arc", "campaign"}:
                normalized["scaleHint"] = scale_hint
            tension = beat.get("tension")
            if isinstance(tension, int | float) and 0 <= tension <= 1:
                normalized["tension"] = tension
            leads_to = self._string_values(beat.get("leadsTo"))
            if leads_to:
                normalized["leadsTo"] = leads_to
            if isinstance(beat.get("expandable"), bool):
                normalized["expandable"] = beat["expandable"]
            children = self._normalize_scenario_beats(beat.get("children"))
            if children:
                normalized["children"] = children
            beats.append(normalized)
        return beats

    def _scenario_default_timeline_from_milestones(
        self,
        confirmed_milestones: list[dict],
    ) -> list[dict]:
        value = self._proposal_value(confirmed_milestones, "defaultTimeline")
        if not isinstance(value, list):
            return []
        entries = []
        for entry in value:
            if not isinstance(entry, dict):
                continue
            seq = entry.get("seq")
            description = self._string_field(entry, "description")
            if not isinstance(seq, int) or not description:
                continue
            normalized = {"seq": seq, "description": description}
            participants = self._string_values(entry.get("participants"))
            if participants:
                normalized["participants"] = participants
            for key in (
                "effects",
                "drivenBy",
                "simTraceRef",
                "randomnessNote",
            ):
                text = self._string_field(entry, key)
                if text:
                    normalized[key] = text
            ripples = self._string_values(entry.get("secondOrderRipples"))
            if ripples:
                normalized["secondOrderRipples"] = ripples
            ripple_status = self._normalize_ripple_status(entry.get("rippleStatus"))
            if ripple_status:
                normalized["rippleStatus"] = ripple_status
            entries.append(normalized)
        return entries

    def _normalize_ripple_status(self, value) -> list[dict]:
        if not isinstance(value, list):
            return []
        statuses = []
        for item in value:
            if not isinstance(item, dict):
                continue
            ripple = self._string_field(item, "ripple")
            status = self._string_field(item, "status")
            if not ripple or status not in {"fired", "fizzled"}:
                continue
            normalized = {"ripple": ripple, "status": status}
            roll_ref = self._string_field(item, "rollRef")
            if roll_ref:
                normalized["rollRef"] = roll_ref
            statuses.append(normalized)
        return statuses

    def _scenario_ending_conditions_from_milestones(
        self,
        confirmed_milestones: list[dict],
    ) -> list[dict]:
        value = self._proposal_value(confirmed_milestones, "endingConditions")
        if not isinstance(value, list):
            return []
        endings = []
        for ending in value:
            if not isinstance(ending, dict):
                continue
            trigger = self._string_field(ending, "trigger")
            if not trigger:
                continue
            normalized = {"trigger": trigger}
            for key in ("towardClose", "openness"):
                text = self._string_field(ending, key)
                if text:
                    normalized[key] = text
            endings.append(normalized)
        return endings

    def _scenario_local_canon_from_milestones(
        self,
        confirmed_milestones: list[dict],
    ) -> dict:
        proposals = [
            milestone["proposal"]
            for milestone in confirmed_milestones
            if isinstance(milestone, dict) and isinstance(milestone.get("proposal"), dict)
        ]
        local_canon_proposals = [
            proposal["localCanon"]
            for proposal in proposals
            if isinstance(proposal.get("localCanon"), dict)
        ]
        local_canon: dict = {}
        entities = self._world_model_entities_from_items(
            [
                *self._proposal_objects(local_canon_proposals, "entities"),
                *self._proposal_objects(proposals, "entities"),
            ],
            default_provenance="generated",
        )
        if entities:
            local_canon["entities"] = entities
        relations = self._world_model_relations_from_items(
            [
                *self._proposal_objects(local_canon_proposals, "relations"),
                *self._proposal_objects(proposals, "relations"),
            ],
            include_canon_provenance=True,
        )
        if relations:
            local_canon["relations"] = relations
        events = self._world_model_events_from_items(
            [
                *self._proposal_objects(local_canon_proposals, "events"),
                *self._proposal_objects(proposals, "events"),
            ],
            default_provenance="generated",
        )
        if events:
            local_canon["events"] = events
        narratives = self._world_model_narratives_from_items(
            [
                *self._proposal_objects(local_canon_proposals, "narratives"),
                *self._proposal_objects(proposals, "narratives"),
            ],
            default_provenance="generated",
        )
        if narratives:
            local_canon["narratives"] = narratives
        clocks = self._world_model_clocks_from_items(
            [
                *self._proposal_objects(local_canon_proposals, "clocks"),
                *self._proposal_objects(proposals, "clocks"),
            ],
        )
        if clocks:
            local_canon["clocks"] = clocks
        return local_canon

    def _normalize_party_size(self, party_size: dict) -> dict:
        normalized = dict(party_size)
        min_size = normalized.get("min")
        max_size = normalized.get("max")
        if not isinstance(min_size, int) or min_size < 1:
            min_size = 1
        if not isinstance(max_size, int) or max_size < min_size:
            max_size = max(min_size, 1)
        normalized["min"] = min_size
        normalized["max"] = max_size
        if not isinstance(normalized.get("supportsSolo"), bool):
            normalized["supportsSolo"] = min_size <= 1
        if not isinstance(normalized.get("supportsMulti"), bool):
            normalized["supportsMulti"] = max_size > 1
        return normalized

    def _normalize_casting_options(self, casting_options: list[dict]) -> list[dict]:
        normalized = []
        for option in casting_options:
            item = dict(option)
            if item.get("kind") not in {"pregen", "self-build", "archetype"}:
                item["kind"] = "self-build"
            if item["kind"] in {"self-build", "archetype"} and not item.get("hardRequirements"):
                item["hardRequirements"] = [
                    {
                        "id": f"{item['id']}-premise-tie",
                        "text": "Must have a concrete tie to the scenario premise.",
                        "mustMention": "scenario premise",
                    }
                ]
            if item["kind"] in {"self-build", "archetype"}:
                character_creation = dict(item.get("characterCreation") or {})
                if not character_creation.get("hardRequirements"):
                    character_creation["hardRequirements"] = self._requirement_texts(
                        item.get("hardRequirements") or []
                    )
                if item.get("recommendedRequirements") and not character_creation.get(
                    "recommendedRequirements"
                ):
                    character_creation["recommendedRequirements"] = [
                        str(requirement)
                        for requirement in item.get("recommendedRequirements") or []
                        if str(requirement).strip()
                    ]
                if item.get("statStandard") and not character_creation.get("statStandard"):
                    character_creation["statStandard"] = json.dumps(
                        item["statStandard"],
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                item["characterCreation"] = character_creation
            normalized.append(item)
        return normalized

    def _requirement_texts(self, requirements: list) -> list[str]:
        texts = []
        for requirement in requirements:
            if isinstance(requirement, str) and requirement.strip():
                texts.append(requirement.strip())
                continue
            if isinstance(requirement, dict):
                for key in ("text", "mustMention", "id"):
                    value = requirement.get(key)
                    if isinstance(value, str) and value.strip():
                        texts.append(value.strip())
                        break
        return texts

    def _normalize_access_points(self, access_points: list[dict]) -> list[dict]:
        normalized = []
        for point in access_points:
            item = dict(point)
            label = (
                item.get("descriptionSpoilerFree")
                or item.get("title")
                or item.get("name")
                or item.get("id")
                or "entry point"
            )
            item.setdefault("where", str(label))
            item.setdefault("bendsToward", "A concrete way for the chosen characters to intervene.")
            normalized.append(item)
        return normalized

    def _normalize_strong_start(self, strong_start: list[dict]) -> list[dict]:
        normalized = []
        for start in strong_start:
            item = dict(start)
            label = (
                item.get("descriptionSpoilerFree")
                or item.get("title")
                or item.get("name")
                or item.get("id")
                or "opening scene"
            )
            item.setdefault("scene", str(label))
            normalized.append(item)
        return normalized

    def _player_packaging_from_milestones(self, confirmed_milestones: list[dict]) -> dict:
        packaging = next(
            (
                milestone
                for milestone in reversed(confirmed_milestones)
                if isinstance(milestone, dict)
                and milestone.get("id") == "player-facing-packaging"
            ),
            None,
        )
        if not packaging:
            return {}
        proposal = packaging.get("proposal")
        if not isinstance(proposal, dict):
            return {}
        option_catalog = self._player_packaging_option_catalog(confirmed_milestones)
        result: dict = {}
        brief = proposal.get("briefSpoilerFree")
        if isinstance(brief, str) and brief.strip():
            result["briefSpoilerFree"] = brief.strip()
        party_size = proposal.get("partySize")
        if not isinstance(party_size, dict):
            party_size = self._last_proposal_dict_before_packaging(
                confirmed_milestones,
                "partySize",
            )
        if isinstance(party_size, dict):
            result["partySize"] = dict(party_size)
        casting_options = self._resolve_valid_options(
            proposal.get("castingOptions"),
            required_fields=("id", "descriptionSpoilerFree"),
            catalog=option_catalog.get("castingOptions", {}),
        )
        if casting_options:
            result["castingOptions"] = casting_options
        difficulty_presets = self._resolve_valid_options(
            proposal.get("difficultyPresets"),
            required_fields=("id", "experienceNote"),
            catalog=option_catalog.get("difficultyPresets", {}),
        )
        if difficulty_presets:
            result["difficultyPresets"] = difficulty_presets
        optional_rules = self._resolve_valid_options(
            proposal.get("optionalRules"),
            required_fields=("id", "impactSpoilerFree"),
            catalog=option_catalog.get("optionalRules", {}),
        )
        if optional_rules:
            result["optionalRules"] = optional_rules
        access_points = self._resolve_valid_options(
            proposal.get("accessPoints"),
            required_fields=("id",),
            catalog=option_catalog.get("accessPoints", {}),
        )
        if access_points:
            result["accessPoints"] = access_points
        strong_start = self._resolve_valid_options(
            proposal.get("strongStart"),
            required_fields=("id",),
            catalog=option_catalog.get("strongStart", {}),
        )
        if strong_start:
            result["strongStart"] = strong_start
        stat_schema = proposal.get("statSchema")
        if not isinstance(stat_schema, dict) or not stat_schema:
            stat_schema = self._last_proposal_dict_before_packaging(
                confirmed_milestones,
                "statSchema",
            )
        if isinstance(stat_schema, dict) and stat_schema:
            result["statSchema"] = dict(stat_schema)
        return result

    def _player_packaging_option_catalog(
        self,
        confirmed_milestones: list[dict],
    ) -> dict[str, dict[str, dict]]:
        catalog: dict[str, dict[str, dict]] = {
            "castingOptions": {},
            "difficultyPresets": {},
            "optionalRules": {},
            "accessPoints": {},
            "strongStart": {},
        }
        for milestone in confirmed_milestones:
            if not isinstance(milestone, dict):
                continue
            proposal = milestone.get("proposal")
            if not isinstance(proposal, dict):
                continue
            for key, options in catalog.items():
                for option in self._valid_options(
                    proposal.get(key),
                    required_fields=("id",),
                ):
                    options[option["id"]] = option
        return catalog

    def _last_proposal_dict_before_packaging(
        self,
        confirmed_milestones: list[dict],
        key: str,
    ) -> dict | None:
        for milestone in reversed(confirmed_milestones):
            if not isinstance(milestone, dict):
                continue
            if milestone.get("id") == "player-facing-packaging":
                continue
            proposal = milestone.get("proposal")
            if not isinstance(proposal, dict):
                continue
            value = proposal.get(key)
            if isinstance(value, dict) and value:
                return dict(value)
        return None

    def _resolve_valid_options(
        self,
        value,
        required_fields: tuple[str, ...],
        catalog: dict[str, dict],
    ) -> list[dict]:
        if not isinstance(value, list):
            return []
        resolved = []
        for option in value:
            if isinstance(option, str):
                candidate = catalog.get(option.strip())
                if candidate is not None:
                    resolved.append(dict(candidate))
                continue
            if isinstance(option, dict):
                resolved.append(dict(option))
        return self._valid_options(resolved, required_fields)

    def _valid_options(self, value, required_fields: tuple[str, ...]) -> list[dict]:
        if not isinstance(value, list):
            return []
        options = []
        for option in value:
            if not isinstance(option, dict):
                continue
            if not all(isinstance(option.get(field), str) and option[field] for field in required_fields):
                continue
            options.append(dict(option))
        return options

    def _build_public_notes(self, session, job_id: str) -> list[dict]:
        events = list_job_events(session, job_id)
        return [
            {
                "role": event.payload.get("role"),
                "text": event.payload.get("text"),
            }
            for event in events
            if event.kind == "user-input"
            and event.payload.get("source") == "napcat-group"
            and not self._is_build_control_note(event.payload.get("text"))
        ]

    def _is_build_control_note(self, text) -> bool:
        if not isinstance(text, str):
            return False
        stripped = text.strip()
        return stripped in {"/trpg build accept", "/trpg build confirm"}

    def _build_library_manifest(
        self,
        bundle_type: str,
        package_id: str,
        primary_role: str,
        primary_file: str,
    ) -> dict:
        return {
            "bundleType": bundle_type,
            "schemaVersion": "0.1",
            "okfVersion": "0.1",
            "scenarioId": package_id,
            "producedBy": "build",
            "primary": {"role": primary_role, "file": primary_file},
            "vendoredDependencies": [],
            "mustNotContain": ["*.review.md", "*.camp.json"],
        }

    def _build_minimal_background_package_document(self, job, package_id: str) -> dict:
        brief = str(job.input.get("brief") or package_id).strip() or package_id
        proposals = self._confirmed_build_proposals(job)
        scope = self._first_proposal_string(
            proposals,
            "scope",
            default="Reusable background package created through build-world.",
        )
        summaries = self._background_summaries_from_proposals(
            proposals,
            package_id=package_id,
            fallback_summary=self._first_proposal_string(proposals, "summary", default=brief),
        )
        canon = {
            "summaries": summaries,
        }
        entities = self._background_entities_from_proposals(proposals)
        relations = self._background_relations_from_proposals(proposals)
        if entities:
            canon["entities"] = entities
        if relations:
            canon["relations"] = relations
        events = self._background_events_from_proposals(proposals)
        narratives = self._background_narratives_from_proposals(proposals)
        if events:
            canon["events"] = events
        if narratives:
            canon["narratives"] = narratives
        hard_constraints = self._first_proposal_string_list(
            proposals,
            "hardConstraints",
            default=[
                "Preserve the reusable canon established during build-world confirmation."
            ],
        )
        package = {
            "meta": {
                "id": package_id,
                "version": "0.1.0",
                "title": brief,
                "scope": scope,
            },
            "canon": canon,
            "hardConstraints": hard_constraints,
        }
        depends_on = self._valid_depends_on(proposals)
        local_overrides = self._valid_local_overrides(proposals)
        conflicts = self._valid_conflicts(proposals)
        if depends_on:
            package["dependsOn"] = depends_on
        if local_overrides:
            package["localOverrides"] = local_overrides
        if conflicts:
            package["conflicts"] = conflicts
        return package

    def _build_minimal_rule_package_document(self, job, package_id: str) -> dict:
        brief = str(job.input.get("brief") or package_id).strip() or package_id
        proposals = self._confirmed_build_proposals(job)
        package = {
            "meta": {
                "id": package_id,
                "version": "0.1.0",
                "title": self._first_proposal_string(proposals, "title", default=brief),
                "deps": self._valid_rule_deps(proposals),
            },
            "entry": "engine.py",
            "rulesDoc": "rules.md",
        }
        for key in ("modules", "data", "content"):
            values = self._first_proposal_string_list(proposals, key)
            if values:
                package[key] = values
        for key in ("vocab", "contentSchema"):
            value = self._first_proposal_string(proposals, key)
            if value:
                package[key] = value
        local_overrides = self._valid_local_overrides(proposals)
        conflicts = self._valid_conflicts(proposals)
        if local_overrides:
            package["localOverrides"] = local_overrides
        if conflicts:
            package["conflicts"] = conflicts
        return package

    def _confirmed_rule_engine_source(self, proposals: list[dict]) -> str | None:
        source = self._first_proposal_string(proposals, "engineSource")
        if (
            source
            and "def resolve(" in source
            and "def run_examples(" in source
        ):
            return source
        return None

    def _confirmed_rule_package_member_contents(
        self,
        proposals: list[dict],
        declared_members: list[str],
    ) -> dict[str, str]:
        declared = set(declared_members)
        contents: dict[str, str] = {}
        for proposal in proposals:
            for file_entry in self._proposal_objects([proposal], "files"):
                member = self._safe_zip_member_path(file_entry.get("path") or file_entry.get("file"))
                if member in declared and "content" in file_entry:
                    contents[member] = self._rule_package_member_text(file_entry["content"])

            mapping = proposal.get("fileContents")
            if isinstance(mapping, dict):
                for raw_member, content in mapping.items():
                    member = self._safe_zip_member_path(raw_member)
                    if member in declared:
                        contents[member] = self._rule_package_member_text(content)
        return contents

    def _rule_package_member_text(self, content) -> str:
        if isinstance(content, str):
            return content if content.endswith("\n") else f"{content}\n"
        return json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    def _build_provenance_document(self, job) -> dict:
        checkpoint = job.checkpoint or {}
        job_input = job.input or {}
        return {
            "phase": "build-world",
            "jobId": job.id,
            "productType": self._build_product_type(job),
            "brief": job_input.get("brief") or "",
            "sourceArtifacts": list(checkpoint.get("sourceArtifacts") or []),
            "researchMaterials": list(checkpoint.get("researchMaterials") or []),
            "confirmedMilestones": list(checkpoint.get("confirmedMilestones") or []),
        }

    def _confirmed_build_proposals(self, job) -> list[dict]:
        proposals = []
        for milestone in (job.checkpoint or {}).get("confirmedMilestones") or []:
            if not isinstance(milestone, dict):
                continue
            proposal = milestone.get("proposal")
            if isinstance(proposal, dict):
                proposals.append(proposal)
        return proposals

    def _first_proposal_string(
        self,
        proposals: list[dict],
        key: str,
        default: str | None = None,
    ) -> str | None:
        for proposal in proposals:
            value = proposal.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return default

    def _first_proposal_string_list(
        self,
        proposals: list[dict],
        key: str,
        default: list[str] | None = None,
    ) -> list[str]:
        for proposal in proposals:
            values = proposal.get(key)
            if isinstance(values, list):
                strings = [value.strip() for value in values if isinstance(value, str) and value.strip()]
                if strings:
                    return list(dict.fromkeys(strings))
        return list(default or [])

    def _proposal_objects(self, proposals: list[dict], key: str) -> list[dict]:
        objects = []
        for proposal in proposals:
            values = proposal.get(key)
            if not isinstance(values, list):
                continue
            objects.extend(value for value in values if isinstance(value, dict))
        return objects

    def _background_entities_from_proposals(self, proposals: list[dict]) -> list[dict]:
        return self._world_model_entities_from_items(
            self._proposal_objects(proposals, "entities"),
            default_provenance="canon",
        )

    def _world_model_entities_from_items(
        self,
        items: list[dict],
        default_provenance: str,
    ) -> list[dict]:
        entities = []
        for item in items:
            entity_id = self._string_field(item, "id")
            name = self._string_field(item, "name") or entity_id
            entity_type = self._string_field(item, "type") or self._string_field(item, "kind")
            if not entity_id or not name or not entity_type:
                continue
            entity_provenance = self._valid_provenance(
                item.get("provenance"),
                default=default_provenance,
            )
            entity = {
                "id": entity_id,
                "type": entity_type,
                "name": name,
                "provenance": entity_provenance,
            }
            for key in ("summary", "status", "lod"):
                value = self._string_field(item, key)
                if value:
                    entity[key] = value
            for key in ("aliases", "tags"):
                values = self._string_values(item.get(key))
                if values:
                    entity[key] = values
            core_facts = self._world_model_core_facts_from_entity(item, entity_provenance)
            if core_facts:
                entity["coreFacts"] = core_facts
            if isinstance(item.get("attributes"), dict):
                entity["attributes"] = item["attributes"]
            entities.append(entity)
        return entities

    def _world_model_core_facts_from_entity(
        self,
        entity: dict,
        entity_provenance: str,
    ) -> list[dict]:
        values = entity.get("coreFacts")
        if not isinstance(values, list):
            return []
        facts = []
        for item in values:
            if not isinstance(item, dict):
                continue
            key = self._string_field(item, "key")
            value = self._string_field(item, "value")
            if not key or not value:
                continue
            provenance = self._valid_provenance(
                item.get("provenance") or entity_provenance
            )
            fact = {
                "key": key,
                "value": value,
            }
            for field in ("type", "salience", "evidence", "validFrom", "validUntil"):
                field_value = self._string_field(item, field)
                if field_value:
                    fact[field] = field_value
            fact["provenance"] = provenance
            fact["status"] = self._valid_fact_status(item.get("status"), provenance)
            if isinstance(item.get("recruitable"), bool):
                fact["recruitable"] = item["recruitable"]
            facts.append(fact)
        return facts

    def _background_relations_from_proposals(self, proposals: list[dict]) -> list[dict]:
        return self._world_model_relations_from_items(
            self._proposal_objects(proposals, "relations"),
            include_canon_provenance=False,
        )

    def _background_events_from_proposals(self, proposals: list[dict]) -> list[dict]:
        return self._world_model_events_from_items(
            self._proposal_objects(proposals, "events"),
            default_provenance="canon",
        )

    def _background_narratives_from_proposals(self, proposals: list[dict]) -> list[dict]:
        return self._world_model_narratives_from_items(
            self._proposal_objects(proposals, "narratives"),
            default_provenance="canon",
        )

    def _world_model_relations_from_items(
        self,
        items: list[dict],
        include_canon_provenance: bool,
    ) -> list[dict]:
        relations = []
        for item in items:
            relation_id = self._string_field(item, "id")
            relation_type = self._string_field(item, "type") or self._string_field(item, "kind")
            source = self._string_field(item, "from")
            target = self._string_field(item, "to")
            if not relation_id or not relation_type or not source or not target:
                continue
            relation = {
                "id": relation_id,
                "type": relation_type,
                "from": source,
                "to": target,
            }
            provenance = self._valid_provenance(item.get("provenance"))
            if include_canon_provenance or provenance != "canon":
                relation["provenance"] = provenance
            summary = self._string_field(item, "summary")
            attributes = dict(item.get("attributes") or {})
            if summary:
                attributes.setdefault("summary", summary)
            if attributes:
                relation["attributes"] = attributes
            relations.append(relation)
        return relations

    def _world_model_events_from_items(
        self,
        items: list[dict],
        default_provenance: str,
    ) -> list[dict]:
        events = []
        for item in items:
            event_id = self._string_field(item, "id")
            seq = item.get("seq")
            when = self._string_field(item, "when")
            description = self._string_field(item, "description")
            if (
                not event_id
                or isinstance(seq, bool)
                or not isinstance(seq, int)
                or when not in {"past", "projected"}
                or not description
            ):
                continue
            event = {
                "id": event_id,
                "seq": seq,
                "when": when,
                "description": description,
                "provenance": self._valid_provenance(
                    item.get("provenance"),
                    default=default_provenance,
                ),
            }
            event_type = self._string_field(item, "type")
            if event_type:
                event["type"] = event_type
            for key in ("participants", "causes", "effects", "audience"):
                values = self._string_values(item.get(key))
                if values:
                    event[key] = values
            events.append(event)
        return events

    def _world_model_narratives_from_items(
        self,
        items: list[dict],
        default_provenance: str,
    ) -> list[dict]:
        narratives = []
        for item in items:
            narrative_id = self._string_field(item, "id")
            kind = self._string_field(item, "kind")
            title = self._string_field(item, "title")
            if (
                not narrative_id
                or kind
                not in {
                    "arc",
                    "beat",
                    "pressure",
                    "intervention_point",
                    "ending_condition",
                }
                or not title
            ):
                continue
            narrative = {
                "id": narrative_id,
                "kind": kind,
                "title": title,
            }
            for key in (
                "summary",
                "clockRef",
                "bendsToward",
                "conditions",
                "ipoclNote",
            ):
                text = self._string_field(item, key)
                if text:
                    narrative[key] = text
            tension_position = item.get("tensionPosition")
            if (
                not isinstance(tension_position, bool)
                and isinstance(tension_position, int | float)
                and 0 <= tension_position <= 1
            ):
                narrative["tensionPosition"] = tension_position
            for key in ("embodiedBy", "beats", "playstyleHooks", "audience"):
                values = self._string_values(item.get(key))
                if values:
                    narrative[key] = values
            narrative["provenance"] = self._valid_provenance(
                item.get("provenance"),
                default=default_provenance,
            )
            narratives.append(narrative)
        return narratives

    def _world_model_clocks_from_items(self, items: list[dict]) -> list[dict]:
        clocks = []
        for item in items:
            clock_id = self._string_field(item, "id")
            name = self._string_field(item, "name")
            segments = item.get("segments")
            filled = item.get("filled")
            if (
                not clock_id
                or not name
                or isinstance(segments, bool)
                or isinstance(filled, bool)
                or not isinstance(segments, int)
                or not isinstance(filled, int)
                or segments < 1
                or filled < 0
            ):
                continue
            clock = {
                "id": clock_id,
                "name": name,
                "segments": segments,
                "filled": filled,
            }
            clock_type = self._string_field(item, "type")
            if clock_type in {"danger", "racing", "linked", "countdown", "tug-of-war"}:
                clock["type"] = clock_type
            for key in ("advanceCondition", "onFill", "linkedPressure"):
                text = self._string_field(item, key)
                if text:
                    clock[key] = text
            linked_to = self._string_values(item.get("linkedTo"))
            if linked_to:
                clock["linkedTo"] = linked_to
            clocks.append(clock)
        return clocks

    def _background_summaries_from_proposals(
        self,
        proposals: list[dict],
        package_id: str,
        fallback_summary: str,
    ) -> list[dict]:
        summaries = []
        for item in self._proposal_objects(proposals, "summaries"):
            summary_id = self._string_field(item, "id")
            summary = self._string_field(item, "summary")
            if not summary_id or not summary:
                continue
            altitude = item.get("altitude")
            if not isinstance(altitude, int):
                altitude = 0
            summaries.append(
                {
                    "id": summary_id,
                    "altitude": max(0, altitude),
                    "covers": self._string_values(item.get("covers")),
                    "summary": summary,
                }
            )
        if summaries:
            return summaries
        return [
            {
                "id": f"{package_id}-summary",
                "altitude": 0,
                "covers": [],
                "summary": fallback_summary,
            }
        ]

    def _valid_depends_on(self, proposals: list[dict]) -> list[dict]:
        deps = []
        for item in self._proposal_objects(proposals, "dependsOn"):
            package = self._string_field(item, "package")
            version = self._string_field(item, "version")
            if package and version:
                deps.append({"package": package, "version": version})
        return deps

    def _valid_rule_deps(self, proposals: list[dict]) -> list[dict]:
        deps = []
        for item in self._proposal_objects(proposals, "deps"):
            pack = self._string_field(item, "pack")
            version = self._string_field(item, "version")
            if pack and version:
                deps.append({"pack": pack, "version": version})
        return deps

    def _valid_local_overrides(self, proposals: list[dict]) -> list[dict]:
        return self._valid_override_like_objects(
            proposals,
            key="localOverrides",
            required=("overrides", "newView", "reason"),
        )

    def _valid_conflicts(self, proposals: list[dict]) -> list[dict]:
        conflicts = []
        for item in self._proposal_objects(proposals, "conflicts"):
            conflict = {
                "with": self._string_field(item, "with"),
                "about": self._string_field(item, "about"),
                "resolution": self._string_field(item, "resolution"),
                "by": self._string_field(item, "by"),
            }
            if all(conflict.values()) and conflict["by"] in {
                "dependency-precedence",
                "arbitration",
                "author",
            }:
                conflicts.append(conflict)
        return conflicts

    def _valid_override_like_objects(
        self,
        proposals: list[dict],
        key: str,
        required: tuple[str, ...],
    ) -> list[dict]:
        objects = []
        for item in self._proposal_objects(proposals, key):
            normalized = {
                field: self._string_field(item, field)
                for field in required
            }
            if all(normalized.values()):
                objects.append(normalized)
        return objects

    def _valid_provenance(self, value, default: str = "canon") -> str:
        if value in {"canon", "established", "generated", "improvised-pending"}:
            return value
        if default in {"canon", "established", "generated", "improvised-pending"}:
            return default
        return "canon"

    def _valid_scenario_source(self, value, default: str | None = "request") -> str | None:
        if value in {"import", "request", "random", "continue"}:
            return value
        if default in {"import", "request", "random", "continue"}:
            return default
        return None

    def _valid_fact_status(self, value, provenance: str) -> str:
        if value in {"confirmed", "draft", "pending-review"}:
            return value
        if provenance in {"generated", "improvised-pending"}:
            return "pending-review"
        return "confirmed"

    def _string_field(self, item: dict, key: str) -> str | None:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    def _string_values(self, value) -> list[str]:
        if not isinstance(value, list):
            return []
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]

    def _write_background_package_bundle(
        self,
        job_id: str,
        safe_id: str,
        manifest: dict,
        package_file: str,
        package: dict,
        public_notes: list[dict],
        build_provenance: dict,
    ) -> Path:
        target_dir = self.artifact_root / "background-package" / job_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.background-package-bundle.zip"
        with ZipFile(target, "w") as output:
            output.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                package_file,
                json.dumps(package, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                "build-provenance.json",
                json.dumps(build_provenance, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                "index.md",
                self._library_index_markdown(
                    safe_id,
                    "background-package",
                    package_file,
                    public_notes,
                ),
            )
        return target

    def _write_rule_package_bundle(
        self,
        job_id: str,
        safe_id: str,
        manifest: dict,
        package_file: str,
        package: dict,
        rules_text: str,
        engine_source: str | None,
        member_contents: dict[str, str],
        public_notes: list[dict],
        build_provenance: dict,
    ) -> Path:
        target_dir = self.artifact_root / "rule-package" / job_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.rule-package-bundle.zip"
        with ZipFile(target, "w") as output:
            output.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                package_file,
                json.dumps(package, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                "build-provenance.json",
                json.dumps(build_provenance, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr("engine.py", self._rule_engine_python_from_source(engine_source))
            output.writestr("rules.md", rules_text)
            for member in self._rule_package_declared_members(package, package_file):
                output.writestr(
                    member,
                    member_contents.get(member, self._placeholder_rule_package_member(member)),
                )
            output.writestr(
                "index.md",
                self._library_index_markdown(
                    safe_id,
                    "rule-package",
                    package_file,
                    public_notes,
                ),
            )
        return target

    def _library_index_markdown(
        self,
        safe_id: str,
        bundle_type: str,
        primary_file: str,
        public_notes: list[dict],
    ) -> str:
        lines = [
            f"# {safe_id} {bundle_type}",
            "",
            f"- Primary: `{primary_file}`",
            "- Handoff: standalone build-world library product",
        ]
        if public_notes:
            lines.extend(["", "## Coauthor Notes"])
            for note in public_notes:
                lines.append(f"- {note.get('role') or 'author'}: {note.get('text') or ''}")
        return "\n".join(lines)

    def _minimal_rule_engine_python(self) -> str:
        return "\n".join(
            [
                "def resolve(request, state):",
                "    return {'ok': True, 'request': request, 'state': state}",
                "",
                "",
                "def run_examples():",
                "    return [{'desc': 'smoke', 'passed': True, 'expected': True, 'got': True}]",
                "",
            ]
        )

    def _rule_engine_python_from_source(self, source: str | None) -> str:
        if (
            isinstance(source, str)
            and "def resolve(" in source
            and "def run_examples(" in source
        ):
            return source if source.endswith("\n") else f"{source}\n"
        return self._minimal_rule_engine_python()

    def _rules_markdown_from_confirmed_proposals(self, job) -> str:
        rules_doc = self._first_proposal_string(
            self._confirmed_build_proposals(job),
            "rulesDoc",
        )
        if not rules_doc:
            return self._minimal_rules_markdown(job)
        if rules_doc.startswith("#"):
            return rules_doc
        brief = str(job.input.get("brief") or "Rule package").strip() or "Rule package"
        return "\n".join([f"# {brief}", "", rules_doc])

    def _rule_package_declared_members(self, package: dict, package_file: str) -> list[str]:
        reserved = {"manifest.json", package_file, "engine.py", "rules.md", "index.md"}
        members = []
        for key in ("modules", "data", "content"):
            members.extend(package.get(key) or [])
        for key in ("vocab", "contentSchema"):
            value = package.get(key)
            if isinstance(value, str):
                members.append(value)

        safe_members = []
        for member in members:
            safe_member = self._safe_zip_member_path(member)
            if safe_member and safe_member not in reserved and safe_member not in safe_members:
                safe_members.append(safe_member)
        return safe_members

    def _safe_zip_member_path(self, value) -> str | None:
        if not isinstance(value, str) or not value.strip():
            return None
        normalized = value.strip().replace("\\", "/")
        raw_parts = normalized.split("/")
        if any(part in {"", ".", ".."} for part in raw_parts):
            return None
        path = PurePosixPath(normalized)
        if path.is_absolute():
            return None
        return path.as_posix()

    def _placeholder_rule_package_member(self, member: str) -> str:
        if member.endswith(".py"):
            return "# Placeholder module reserved by the confirmed rule-package proposal.\n"
        if member.endswith(".md"):
            return "# Placeholder\n"
        if member.endswith(".json"):
            return "{}\n"
        return ""

    def _minimal_rules_markdown(self, job) -> str:
        brief = str(job.input.get("brief") or "Rule package").strip() or "Rule package"
        return "\n".join(
            [
                f"# {brief}",
                "",
                "This rule package was created through build-world.",
                "The current service artifact is a minimal executable package contract.",
            ]
        )

    def _write_scenario_bundle(
        self,
        job_id: str,
        safe_id: str,
        manifest: dict,
        scenario_file: str,
        scenario: dict,
        dependency_members: dict[str, bytes],
        public_notes: list[dict],
        build_provenance: dict,
    ) -> Path:
        target_dir = self.artifact_root / "scenario" / job_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.scenario-bundle.zip"
        with ZipFile(target, "w") as output:
            output.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                scenario_file,
                json.dumps(scenario, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                "build-provenance.json",
                json.dumps(build_provenance, ensure_ascii=False, indent=2, sort_keys=True),
            )
            for member, data in sorted(dependency_members.items()):
                output.writestr(member, data)
            output.writestr(
                "index.md",
                self._scenario_index_markdown(safe_id, scenario_file, public_notes),
            )
        return target

    def _scenario_index_markdown(
        self,
        safe_id: str,
        scenario_file: str,
        public_notes: list[dict],
    ) -> str:
        lines = [
            f"# {safe_id} scenario bundle",
            "",
            f"- Scenario: `{scenario_file}`",
            "- Handoff: build-world -> prepare-world",
        ]
        if public_notes:
            lines.extend(["", "## Coauthor Notes"])
            for note in public_notes:
                lines.append(f"- {note.get('role') or 'author'}: {note.get('text') or ''}")
        return "\n".join(lines)

    def _register_scenario_bundle(
        self,
        session,
        path: Path,
        manifest: dict,
        job_id: str,
        verification_report: dict | None = None,
    ) -> ArtifactRecord:
        artifact = ArtifactRecord(
            kind="scenario-bundle",
            project_id=None,
            path=str(path),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            schema_name=None,
            validation_status=(verification_report or {}).get("status") or "skipped",
            validation_report=verification_report,
            bundle_status="valid",
            bundle_manifest=manifest,
            source={
                "type": "build-world",
                "jobId": job_id,
            },
        )
        return add_artifact(session, artifact)

    def _register_library_bundle(
        self,
        session,
        path: Path,
        manifest: dict,
        job_id: str,
        kind: str,
        verification_report: dict | None = None,
    ) -> ArtifactRecord:
        artifact = ArtifactRecord(
            kind=kind,
            project_id=None,
            path=str(path),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            schema_name=None,
            validation_status=(verification_report or {}).get("status") or "skipped",
            validation_report=verification_report,
            bundle_status="valid",
            bundle_manifest=manifest,
            source={
                "type": "build-world",
                "jobId": job_id,
            },
        )
        return add_artifact(session, artifact)

    def _validate_library_bundle(self, bundle_path: Path, check_name: str) -> dict:
        report: dict = {"status": "valid", "checks": []}
        if self.bundle_bridge is not None:
            result = self.bundle_bridge.verify(bundle_path)
            report["checks"].append(self._bridge_result_payload(check_name, result))
            if not result.ok:
                report["status"] = "invalid"
        return report

    def _validate_scenario_outputs(
        self,
        job_id: str,
        scenario_file: str,
        scenario: dict,
        scenario_bundle_path: Path,
    ) -> dict:
        report: dict = {"status": "valid", "checks": []}
        validation_dir = self.artifact_root / "scenario" / job_id / ".validation"
        validation_dir.mkdir(parents=True, exist_ok=True)
        scenario_path = validation_dir / scenario_file
        scenario_path.write_text(
            json.dumps(scenario, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )

        if self.validation_bridge is not None:
            result = self.validation_bridge.validate(scenario_path)
            report["checks"].append(self._bridge_result_payload("validate-scenario", result))
            if not result.ok:
                report["status"] = "invalid"

        if self.bundle_bridge is not None:
            result = self.bundle_bridge.verify(scenario_bundle_path)
            report["checks"].append(self._bridge_result_payload("verify-scenario-bundle", result))
            if not result.ok:
                report["status"] = "invalid"
        return report

    def status_for_group(self, group_id: str) -> GroupJobResult:
        with session_scope(self.engine) as session:
            binding = get_napcat_job_binding_by_group(session, group_id)
            if binding is None:
                return GroupJobResult(ok=False, message="当前 QQ 群没有正在进行的流程。")
            job = get_job(session, binding.job_id)
            if job is None:
                return GroupJobResult(
                    ok=False,
                    message="当前 QQ 群记录的流程已经不存在，可以重新开始。",
                )
            event_count = len(list_job_events(session, job.id))
            return GroupJobResult(
                ok=True,
                job_id=job.id,
                message=self._render_job_status_message(job, event_count),
            )
