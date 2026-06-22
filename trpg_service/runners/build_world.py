import json
from collections.abc import Callable

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import has_tool_requests, run_tool_requests, strip_json_fence


BUILD_MILESTONES = [
    ("scale-and-budget", "规模与预算"),
    ("diversity-skeleton", "多样化骨架"),
    ("default-timeline", "默认时间线"),
    ("beats-and-details", "Beat 与细节"),
    ("player-facing-packaging", "玩家面封装"),
]

BACKGROUND_PACKAGE_MILESTONES = [
    ("canon-scope", "正典范围"),
    ("canon-entities", "正典实体"),
    ("constraints-and-dependencies", "约束与依赖"),
    ("summaries-and-export", "摘要与导出"),
    ("background-verification", "背景包校验"),
]

RULE_PACKAGE_MILESTONES = [
    ("rules-scope", "规则范围"),
    ("mechanics-model", "机制模型"),
    ("content-catalog", "内容目录"),
    ("examples-and-verification", "例题与验证"),
    ("rule-package-export", "规则包导出"),
]

BUILD_MILESTONES_BY_PRODUCT = {
    "scenario-bundle": BUILD_MILESTONES,
    "background-package": BACKGROUND_PACKAGE_MILESTONES,
    "rule-package": RULE_PACKAGE_MILESTONES,
}


def build_milestones_for_product(product_type: str) -> list[tuple[str, str]]:
    return BUILD_MILESTONES_BY_PRODUCT.get(product_type, BUILD_MILESTONES)


class BuildMilestoneRunner:
    def __init__(
        self,
        provider: ModelProvider | None = None,
        material_reader: Callable[[dict], dict] | None = None,
        web_searcher: Callable[[dict], dict] | None = None,
    ):
        self.provider = provider
        self.material_reader = material_reader
        self.web_searcher = web_searcher

    async def draft_milestone(
        self,
        milestone_id: str,
        title: str,
        brief: str,
        confirmed_milestones: list[dict],
        public_notes: list[dict],
        authoring_sources: list[dict] | None = None,
        artifact_summaries: list[dict] | None = None,
        research_materials: list[dict] | None = None,
        product_type: str = "scenario-bundle",
    ) -> dict:
        if self.provider is None:
            return self.fallback_milestone_draft(
                milestone_id,
                title,
                brief,
                confirmed_milestones,
            )
        request = ModelRequest(
            purpose="build",
            temperature=0.5,
            metadata={"milestoneId": milestone_id},
            messages=self._prompt_messages(
                milestone_id=milestone_id,
                title=title,
                brief=brief,
                confirmed_milestones=confirmed_milestones,
                public_notes=public_notes,
                authoring_sources=authoring_sources or [],
                artifact_summaries=artifact_summaries or [],
                research_materials=research_materials or [],
                tool_results=[],
                product_type=product_type,
            ),
        )
        try:
            response = await self.provider.complete(request)
        except Exception:
            return self.fallback_milestone_draft(
                milestone_id,
                title,
                brief,
                confirmed_milestones,
            )
        tool_results: list[dict] = []
        for tool_round in range(1, 4):
            if not has_tool_requests(response.text):
                break
            new_tool_results = run_tool_requests(
                response.text,
                material_reader=self.material_reader,
                web_searcher=self.web_searcher,
            )
            if not new_tool_results:
                break
            tool_results.extend(new_tool_results)
            request = ModelRequest(
                purpose="build",
                temperature=0.5,
                metadata={"milestoneId": milestone_id, "toolRound": tool_round},
                messages=self._prompt_messages(
                    milestone_id=milestone_id,
                    title=title,
                    brief=brief,
                    confirmed_milestones=confirmed_milestones,
                    public_notes=public_notes,
                    authoring_sources=authoring_sources or [],
                    artifact_summaries=artifact_summaries or [],
                    research_materials=research_materials or [],
                    tool_results=tool_results,
                    product_type=product_type,
                ),
            )
            try:
                response = await self.provider.complete(request)
            except Exception:
                return self.fallback_milestone_draft(
                    milestone_id,
                    title,
                    brief,
                    confirmed_milestones,
                )
        try:
            parsed = self._parse_model_draft(response.text)
        except (TypeError, ValueError, json.JSONDecodeError):
            return self.fallback_milestone_draft(
                milestone_id,
                title,
                brief,
                confirmed_milestones,
            )
        return {
            "id": milestone_id,
            "title": title,
            "status": "pending-review",
            "summary": parsed["summary"],
            "proposal": parsed["proposal"],
            "questions": parsed.get("questions") or [],
            "worldMap": parsed.get("worldMap") or [],
            "changeLedger": parsed.get("changeLedger") or [],
            "reviewFocus": parsed.get("reviewFocus") or [],
            "pendingFacts": parsed.get("pendingFacts") or [],
            "source": "model",
            "confirmedBefore": self._confirmed_ids(confirmed_milestones),
        }

    def fallback_milestone_draft(
        self,
        milestone_id: str,
        title: str,
        brief: str,
        confirmed_milestones: list[dict],
    ) -> dict:
        brief_text = str(brief).strip() or "未命名剧本"
        drafts = {
            "scale-and-budget": {
                "summary": (
                    f"把《{brief_text}》先收束成一次可跑的剧本：默认 1-4 人，"
                    "重调查与选择压力，低战斗密度。"
                ),
                "proposal": {
                    "partySize": {"min": 1, "max": 4, "supportsSolo": True},
                    "scope": "one-shot",
                    "density": "playable-skeleton-with-key-details",
                },
            },
            "diversity-skeleton": {
                "summary": "给不同玩家入口留出差异：见证者、调查者、继承者都能用自己的杠杆切入。",
                "proposal": {
                    "castingFrames": ["investigator", "witness", "heir"],
                    "spotlightBudget": "each seat has a distinct question or leverage",
                },
            },
            "default-timeline": {
                "summary": "默认时间线不锁死结局，只给世界自转的压力：异常先变明显，再逼近不可逆后果。",
                "proposal": {
                    "beats": ["arrival", "first-sign", "pressure-rise", "choice-point"],
                    "endingPolicy": "open-outcome",
                },
            },
            "beats-and-details": {
                "summary": "把可接触细节落到可玩层：地点、线索、人物诉求都必须能被玩家行动触发。",
                "proposal": {
                    "detailStandard": "contactable-and-actionable",
                    "combatPolicy": "optional-or-consequence-driven",
                },
            },
            "player-facing-packaging": {
                "summary": "准备交给 prepare-world 的玩家菜单：人数、选角、自建要求、难度与可选规则。",
                "proposal": {
                    "castingOptions": ["investigator"],
                    "difficultyPresets": ["standard"],
                    "optionalRules": ["low-combat"],
                },
            },
            "canon-scope": {
                "summary": f"先界定《{brief_text}》要作为可复用背景包承载的正典范围、粒度和边界。",
                "proposal": {
                    "scopeQuestion": "what world, region, faction, lineage, or canon slice this package owns",
                    "reuseBoundary": "standalone background canon, not a table plot",
                },
            },
            "canon-entities": {
                "summary": "把可复用正典拆成实体、事件、关系和承重事实，等待作者确认哪些真正落库。",
                "proposal": {
                    "entityKinds": ["places", "groups", "events", "relationships"],
                    "factPolicy": "load-bearing facts remain pending until author review",
                },
            },
            "constraints-and-dependencies": {
                "summary": "抽出真正不可违背的硬约束，并记录依赖、局部覆盖和冲突裁定入口。",
                "proposal": {
                    "hardConstraintPolicy": "only non-negotiable canon locks",
                    "dependencyPolicy": "explicit deps, localOverrides, conflicts",
                },
            },
            "summaries-and-export": {
                "summary": "准备背景包的可读摘要和导出切片，让未来剧本能锁版本引用。",
                "proposal": {
                    "summaryLayers": ["core facts", "texture facts", "canon summaries"],
                    "exportTarget": "background-package bundle",
                },
            },
            "background-verification": {
                "summary": "封包前核对正典、硬约束和 manifest 形状，准备交付 standalone 背景包。",
                "proposal": {
                    "verification": ["background package schema", "bundle manifest"],
                    "handoff": "build reusable library product",
                },
            },
            "rules-scope": {
                "summary": f"先界定《{brief_text}》这套规则包的来源、规模、规则边界和信任来源。",
                "proposal": {
                    "sourceMode": "import, author-spec, generate, or random",
                    "scopeBoundary": "standalone reusable rule engine package",
                },
            },
            "mechanics-model": {
                "summary": "把判定范式、骰式、状态、资源和结算入口用人话摆给作者确认。",
                "proposal": {
                    "engineShape": ["resolve(request, state)", "run_examples()"],
                    "mechanicsNeedReview": ["dice", "states", "resources", "edits"],
                },
            },
            "content-catalog": {
                "summary": "确认规则包要携带哪些成批内容、vocab、content-schema 和运行时可扩展边界。",
                "proposal": {
                    "contentLayers": ["vocab", "content-schema", "content batches"],
                    "runtimeExtensible": "explicitly declared only where allowed",
                },
            },
            "examples-and-verification": {
                "summary": "准备规则书例题、内容自检和 bundle 验证，确保机制不是只写了说明。",
                "proposal": {
                    "examples": ["worked examples", "content_examples"],
                    "verification": "run_examples and package verification",
                },
            },
            "rule-package-export": {
                "summary": "封包前核对入口、rules.md、内容文件和可执行代码提醒，准备交付规则包。",
                "proposal": {
                    "exportMembers": ["manifest", "engine entry", "rules.md", "content files"],
                    "handoff": "build reusable rule-package product",
                },
            },
        }
        draft = drafts.get(
            milestone_id,
            {"summary": f"等待确认 {title}。", "proposal": {}},
        )
        return {
            "id": milestone_id,
            "title": title,
            "status": "pending-review",
            "summary": draft["summary"],
            "proposal": draft["proposal"],
            "source": "fallback",
            "confirmedBefore": self._confirmed_ids(confirmed_milestones),
        }

    def _prompt_messages(
        self,
        milestone_id: str,
        title: str,
        brief: str,
        confirmed_milestones: list[dict],
        public_notes: list[dict],
        authoring_sources: list[dict],
        artifact_summaries: list[dict],
        research_materials: list[dict],
        tool_results: list[dict],
        product_type: str,
    ) -> list[dict]:
        product_guidance = self._product_guidance(product_type)
        return [
            {
                "role": "system",
                "content": (
                    "You are the build-world authoring engine for a TRPG service. "
                    f"The current productType is {product_type}. {product_guidance} "
                    "Create one milestone proposal for a human author to review in QQ. "
                    "Do not expose internal schema or pipeline jargon. "
                    "Return one JSON object with keys summary, proposal, and questions. "
                    "summary must be author-facing prose. proposal must contain concrete "
                    "playable decisions for this milestone, not generic labels. questions "
                    "must be a short list of useful author-facing questions. Also include "
                    "worldMap, changeLedger, reviewFocus, and pendingFacts when there is "
                    "useful author-review context: worldMap is the current author-readable "
                    "map of what the world has become; changeLedger names what was kept, "
                    "changed, merged, or set aside in this draft; reviewFocus names the "
                    "concrete decisions the author should approve or correct; pendingFacts "
                    "lists load-bearing generated facts that still need author confirmation. "
                    "When the milestone establishes scenario-local canon, put reusable "
                    "proposal data under localCanon with entities, relations, and entity "
                    "coreFacts. When the milestone establishes standalone background canon, "
                    "put reusable proposal data under entities, relations, summaries, and "
                    "hardConstraints. coreFacts are atomic load-bearing facts such as titles, "
                    "species, life status, ownership, key relations, activation conditions, "
                    "or other facts that prepare-world/run-world must not infer from prose. "
                    "AI-generated load-bearing facts that the author has not explicitly "
                    "approved must use status=pending-review, not confirmed. Player character "
                    "names, appearance, and personal identity belong to prepare-world/player "
                    "character creation unless the author explicitly provides them. "
                    "If campaign promotionCandidates appear in the static context, treat them "
                    "as material to propose for background-package or rule-package promotion "
                    "only after author review; the service has not promoted them for you, and "
                    "you must not silently treat them as packaged canon or a new rule-package "
                    "version without explicit author confirmation. "
                    "Do not expose internal schema or pipeline terms in those fields. If you need a "
                    "registered URL or artifact before drafting, first return JSON with "
                    "toolRequests using tool=read_material. If you need broader subject "
                    "research before drafting, first return JSON with toolRequests using "
                    "tool=search_web and query."
                ),
            },
            {
                "role": "user",
                "content": "STATIC_BUILD_AUTHORING_CONTEXT\n"
                + _stable_json(
                    {
                        "productType": product_type,
                        "brief": brief,
                        "authoringSources": authoring_sources,
                        "artifactSummaries": artifact_summaries,
                        "researchMaterials": research_materials,
                    }
                ),
            },
            {
                "role": "user",
                "content": "DYNAMIC_BUILD_MILESTONE_CONTEXT\n"
                + _stable_json(
                    {
                        "milestoneId": milestone_id,
                        "title": title,
                        "productType": product_type,
                        "toolResults": tool_results,
                        "materialToolResults": [
                            result
                            for result in tool_results
                            if result.get("tool") == "read_material"
                            or "materialRef" in result
                            or "artifactId" in result
                            or "url" in result
                        ],
                        "confirmedMilestones": confirmed_milestones,
                        "publicNotes": public_notes,
                        "authorInterruptionPolicy": {
                            "mode": "mixed-initiative-interruption",
                            "modelResponsibility": "classify-locate-route",
                            "handleAs": [
                                "change-existing-decision",
                                "add-new-idea",
                                "remove-or-soften-material",
                                "future-step-thread",
                                "current-milestone-note",
                            ],
                            "doNotDrop": True,
                            "returnTo": "return-to-current-rhythm",
                            "confirmationDiscipline": (
                                "Restate the author's intent in author-facing prose when "
                                "there is ambiguity, locate the affected milestone or future "
                                "thread, surface impact costs before revising confirmed "
                                "load-bearing decisions, and keep coauthor input as proposals "
                                "for the initiator."
                            ),
                        },
                    }
                ),
            },
        ]

    def _product_guidance(self, product_type: str) -> str:
        if product_type == "background-package":
            return (
                "Author a standalone background-package library product: reusable canon, "
                "world-model facts, canon summaries, hardConstraints, dependencies, "
                "localOverrides/conflicts, and author-facing show-and-confirm decisions. "
                "Focus on reusable world facts rather than table setup options."
            )
        if product_type == "rule-package":
            return (
                "Author a standalone rule-package library product: rule engine behavior, "
                "content batches, vocab/content-schema shape, rules.md guidance, "
                "run_examples verification examples, and runtimeExtensible boundaries. "
                "Focus on reusable mechanics rather than table setup options."
            )
        return (
            "Author a scenario-bundle for prepare-world: playable premise, structure, "
            "timeline pressure, player-facing menu, casting options, difficulty presets, "
            "optional rules, and handoff-ready scenario decisions."
        )

    def _parse_model_draft(self, text: str) -> dict:
        parsed = json.loads(strip_json_fence(text))
        if not isinstance(parsed, dict):
            raise ValueError("model draft must be an object")
        if not isinstance(parsed.get("summary"), str) or not parsed["summary"].strip():
            raise ValueError("model draft summary is required")
        if not isinstance(parsed.get("proposal"), dict):
            raise ValueError("model draft proposal must be an object")
        questions = parsed.get("questions", [])
        if questions is not None and not isinstance(questions, list):
            raise ValueError("model draft questions must be a list")
        return {
            "summary": parsed["summary"].strip(),
            "proposal": parsed["proposal"],
            "questions": [str(question) for question in questions or []],
            "worldMap": self._string_list(parsed.get("worldMap")),
            "changeLedger": self._string_list(parsed.get("changeLedger")),
            "reviewFocus": self._string_list(parsed.get("reviewFocus")),
            "pendingFacts": self._pending_facts(parsed.get("pendingFacts")),
        }

    def _confirmed_ids(self, confirmed_milestones: list[dict]) -> list[str]:
        return [
            milestone["id"]
            for milestone in confirmed_milestones
            if isinstance(milestone, dict) and isinstance(milestone.get("id"), str)
        ]

    def _string_list(self, value) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value.strip()] if value.strip() else []
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    def _pending_facts(self, value) -> list[dict]:
        if value is None:
            return []
        if isinstance(value, dict):
            value = [value]
        if not isinstance(value, list):
            return []
        facts = []
        for item in value:
            if isinstance(item, dict):
                fact = {
                    str(key): str(field).strip()
                    for key, field in item.items()
                    if str(field).strip()
                }
                if fact:
                    facts.append(fact)
            elif str(item).strip():
                facts.append({"fact": str(item).strip(), "status": "pending-review"})
        return facts


def _stable_json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
