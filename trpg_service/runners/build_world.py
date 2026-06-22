import json
from collections.abc import Callable

from trpg_service.ai.providers.base import ModelProvider, ModelRequest
from trpg_service.runners.tool_loop import run_tool_requests, strip_json_fence


BUILD_MILESTONES = [
    ("scale-and-budget", "规模与预算"),
    ("diversity-skeleton", "多样化骨架"),
    ("default-timeline", "默认时间线"),
    ("beats-and-details", "Beat 与细节"),
    ("player-facing-packaging", "玩家面封装"),
]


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
        response = await self.provider.complete(request)
        tool_results = run_tool_requests(
            response.text,
            material_reader=self.material_reader,
            web_searcher=self.web_searcher,
        )
        if tool_results:
            request = ModelRequest(
                purpose="build",
                temperature=0.5,
                metadata={"milestoneId": milestone_id, "toolRound": 1},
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
            response = await self.provider.complete(request)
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
                    "must be a short list of useful author-facing questions. If you need a "
                    "registered URL or artifact before drafting, first return JSON with "
                    "toolRequests using tool=read_material. If you need broader subject "
                    "research before drafting, first return JSON with toolRequests using "
                    "tool=search_web and query."
                ),
            },
            {
                "role": "user",
                "content": repr(
                    {
                        "milestoneId": milestone_id,
                        "title": title,
                        "productType": product_type,
                        "brief": brief,
                        "authoringSources": authoring_sources,
                        "artifactSummaries": artifact_summaries,
                        "researchMaterials": research_materials,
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
        }

    def _confirmed_ids(self, confirmed_milestones: list[dict]) -> list[str]:
        return [
            milestone["id"]
            for milestone in confirmed_milestones
            if isinstance(milestone, dict) and isinstance(milestone.get("id"), str)
        ]
