from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass

from trpg_service.build_workbench.document_contracts import (
    canonical_content_hash,
    stable_document_id,
)


@dataclass(frozen=True)
class NodeSpec:
    key: str
    node_kind: str
    renderer: str
    title: str


@dataclass(frozen=True)
class _ProjectedNode:
    id: str
    title: str
    node_kind: str
    renderer: str
    payload: object
    source_key: str
    source_kind: str
    json_pointer: str | None = None
    semantic_id: str | None = None
    member_id: str | None = None
    parent_id: str | None = None
    child_count: int = 0
    has_body: bool = True


SCENARIO_SPECS = (
    NodeSpec("meta", "section", "reading", "创作总览"),
    NodeSpec("premise", "section", "reading", "前提"),
    NodeSpec("arc", "beat-tree", "reading", "故事弧与节拍"),
    NodeSpec("beats", "beat-tree", "reading", "故事节拍"),
    NodeSpec("scenes", "beat-tree", "reading", "场景"),
    NodeSpec("cast", "entities", "entity", "角色"),
    NodeSpec("characters", "entities", "entity", "角色"),
    NodeSpec("locations", "entities", "entity", "地点"),
    NodeSpec("clues", "catalog", "table", "线索"),
    NodeSpec("nodeGraph", "graph", "graph", "游玩节点图"),
    NodeSpec("localCanon", "entities", "entity", "本地正典"),
    NodeSpec("defaultTimeline", "timeline", "table", "默认时间线"),
    NodeSpec("difficultyPresets", "catalog", "table", "难度预设"),
    NodeSpec("playerSetup", "section", "reading", "玩家设置"),
    NodeSpec("worldGenProtocol", "protocol", "generic", "生成协议"),
    NodeSpec("generationContract", "protocol", "generic", "生成契约"),
    NodeSpec("endings", "section", "reading", "结局"),
    NodeSpec("shards", "shard-catalog", "table", "大型战役分片"),
)

BACKGROUND_SPECS = (
    NodeSpec("meta", "section", "reading", "范围与身份"),
    NodeSpec("scope", "section", "reading", "范围"),
    NodeSpec("canon", "entities", "entity", "正典内容"),
    NodeSpec("relations", "graph", "graph", "关系"),
    NodeSpec("events", "timeline", "table", "事件"),
    NodeSpec("dependencies", "dependencies", "table", "依赖"),
    NodeSpec("overrides", "overrides", "table", "覆盖"),
    NodeSpec("conflicts", "conflicts", "table", "冲突"),
    NodeSpec("hardConstraints", "constraints", "generic", "硬约束"),
)

RULE_SPECS = (
    NodeSpec("rulesDoc", "markdown", "markdown", "规则正文"),
    NodeSpec("rulesText", "markdown", "markdown", "规则正文"),
    NodeSpec("rulesDocText", "markdown", "markdown", "规则正文"),
    NodeSpec("rules", "markdown", "markdown", "规则章节"),
    NodeSpec("ruleAbi", "schema", "schema", "Rule ABI"),
    NodeSpec("requestSchema", "schema", "schema", "请求 Schema"),
    NodeSpec("resultSchema", "schema", "schema", "结果 Schema"),
    NodeSpec("contentSchema", "schema", "schema", "内容 Schema"),
    NodeSpec("content", "catalog", "table", "内容目录"),
    NodeSpec("examples", "examples", "table", "示例"),
    NodeSpec("workedExamples", "examples", "table", "演算示例"),
    NodeSpec("verification", "validation", "validation", "验证"),
    NodeSpec("validation", "validation", "validation", "验证"),
    NodeSpec("dependencies", "dependencies", "table", "依赖"),
    NodeSpec("overrides", "overrides", "table", "覆盖"),
    NodeSpec("conflicts", "conflicts", "table", "冲突"),
)

PROJECTION_RECORD_SPECS = {
    "playabilityContract": NodeSpec(
        "playabilityContract",
        "contract",
        "generic",
        "可玩性契约",
    ),
    "playUnitGraph": NodeSpec("playUnitGraph", "graph", "graph", "Play Unit 图"),
    "generationContract": NodeSpec(
        "generationContract",
        "contract",
        "generic",
        "生成契约",
    ),
    "semanticGate": NodeSpec(
        "semanticGate",
        "validation",
        "validation",
        "语义门报告",
    ),
    "semanticGateReport": NodeSpec(
        "semanticGateReport",
        "validation",
        "validation",
        "语义门报告",
    ),
}

_COLLECTION_NODE_KINDS = {
    "catalog",
    "dependencies",
    "entities",
    "examples",
    "overrides",
    "conflicts",
    "shard-catalog",
    "timeline",
}
_MAX_PAGE_SIZE = 100


class ArtifactDocumentAdapter:
    def __init__(self, product_type: str, specs: tuple[NodeSpec, ...]):
        self.product_type = product_type
        self.specs = specs

    def catalog(
        self,
        source,
        *,
        source_key: str,
        revision: Mapping | None = None,
        projection_records: Mapping | None = None,
        source_kind: str = "draft-content",
    ) -> list[dict]:
        del revision
        return [
            self._outline_node(node)
            for node in self._project_nodes(
                source,
                source_key=source_key,
                projection_records=projection_records,
                source_kind=source_kind,
            )
        ]

    def read_node(
        self,
        source,
        node_id: str,
        *,
        source_key: str,
        revision: Mapping | None = None,
        projection_records: Mapping | None = None,
        source_kind: str = "draft-content",
        read_only_reason: str | None = None,
    ) -> dict:
        nodes = self._project_nodes(
            source,
            source_key=source_key,
            projection_records=projection_records,
            source_kind=source_kind,
        )
        node = next((candidate for candidate in nodes if candidate.id == node_id), None)
        if node is None:
            node = self._collection_item_node(
                source,
                node_id,
                source_key=source_key,
                source_kind=source_kind,
            )
        if node is None:
            raise KeyError("document_node_not_found")
        return self._document_node(
            node,
            revision=revision,
            read_only_reason=read_only_reason,
        )

    def review_definitions(
        self,
        source,
        *,
        source_key: str,
        revision: Mapping | None = None,
        projection_records: Mapping | None = None,
    ) -> list[dict]:
        definitions: list[dict] = []
        for node in self._project_nodes(
            source,
            source_key=source_key,
            source_kind="draft-content",
            projection_records=projection_records,
        ):
            document_node = self._document_node(
                node,
                revision=revision,
                read_only_reason=None,
            )
            purpose = _review_purpose(self.product_type, node)
            identity = node.semantic_id or node.member_id or node.json_pointer or "root"
            definitions.append(
                {
                    "id": stable_document_id(
                        "review",
                        self.product_type,
                        node.source_key,
                        identity,
                        purpose,
                    ),
                    "productType": self.product_type,
                    "title": node.title,
                    "purpose": purpose,
                    "blockingLevel": _review_blocking_level(
                        self.product_type,
                        node,
                        purpose,
                    ),
                    "nodeId": document_node["id"],
                    "excerpt": _review_excerpt(node.payload),
                    "anchor": document_node["anchor"],
                    "currentContentHash": document_node["anchor"]["revision"][
                        "contentHash"
                    ],
                }
            )
        return definitions

    def search(
        self,
        source,
        query: str,
        *,
        source_key: str,
        cursor: str | None = None,
        limit: int = 50,
        source_kind: str = "draft-content",
    ) -> dict:
        bounded_limit = min(max(_positive_int(limit, 50), 1), _MAX_PAGE_SIZE)
        normalized_query = str(query or "").casefold().strip()
        results: list[dict] = []
        for node in self._project_nodes(
            source,
            source_key=source_key,
            source_kind=source_kind,
        ):
            searchable_payload = None if node.child_count > 100 else node.payload
            if self._matches(normalized_query, node.title, searchable_payload):
                results.append(self._search_result(node))

        if isinstance(source, Mapping):
            for spec in self.specs:
                collection = source.get(spec.key)
                if not isinstance(collection, list):
                    continue
                parent_id = self._node_id(source_key, f"/{spec.key}", spec.renderer)
                for index, item in enumerate(collection):
                    if not self._matches(normalized_query, _item_title(item, index), item):
                        continue
                    node = self._item_node(
                        item,
                        index=index,
                        parent_key=spec.key,
                        parent_id=parent_id,
                        source_key=source_key,
                        source_kind=source_kind,
                    )
                    results.append(self._search_result(node))

        results = _deduplicate_results(results)
        start = _cursor_offset(cursor)
        page = results[start : start + bounded_limit]
        next_offset = start + len(page)
        next_cursor = str(next_offset) if next_offset < len(results) else None
        return {"results": page, "nextCursor": next_cursor}

    def _project_nodes(
        self,
        source,
        *,
        source_key: str,
        source_kind: str,
        projection_records: Mapping | None = None,
    ) -> list[_ProjectedNode]:
        if not isinstance(source, Mapping):
            return [
                self._node(
                    payload=source,
                    title=_human_title(self.product_type),
                    node_kind="document",
                    renderer="generic",
                    source_key=source_key,
                    source_kind=source_kind,
                    json_pointer="",
                )
            ]

        nodes: list[_ProjectedNode] = []
        known_keys: set[str] = set()
        for spec in self.specs:
            if spec.key not in source or spec.key == "files":
                continue
            known_keys.add(spec.key)
            payload = source[spec.key]
            child_count = _collection_size(payload, spec.node_kind)
            node = self._node(
                payload=payload,
                title=spec.title,
                node_kind=spec.node_kind,
                renderer=spec.renderer,
                source_key=source_key,
                source_kind=source_kind,
                json_pointer=f"/{_encode_pointer_token(spec.key)}",
                child_count=child_count,
                has_body=not (isinstance(payload, list) and len(payload) > 100),
            )
            nodes.append(node)
            if self.product_type == "scenario" and spec.key in {"arc", "beats", "scenes"}:
                nodes.extend(self._scenario_semantic_nodes(payload, node))

        if self.product_type == "rule-package" and "files" in source:
            known_keys.add("files")
            nodes.extend(
                self._file_nodes(
                    source["files"],
                    source_key=source_key,
                    source_kind=source_kind,
                )
            )

        for key, payload in source.items():
            if key in known_keys:
                continue
            # 决策类内容(开放问题/候选集)属于拍板区,不投影为文档节点。
            if key == "openQuestions" or _looks_like_candidate_set(payload):
                continue
            if not _has_custom_content(payload):
                continue
            nodes.append(
                self._node(
                    payload=payload,
                    title=_custom_node_title(key, payload),
                    node_kind="custom",
                    renderer="generic",
                    source_key=source_key,
                    source_kind=source_kind,
                    json_pointer=f"/{_encode_pointer_token(str(key))}",
                    child_count=_collection_size(payload, "custom"),
                )
            )

        if isinstance(projection_records, Mapping):
            for key, payload in projection_records.items():
                spec = PROJECTION_RECORD_SPECS.get(key)
                if spec is None:
                    spec = NodeSpec(key, "record", "generic", _human_title(key))
                record_source_key = f"{self.product_type}:{_kebab(key)}"
                nodes.append(
                    self._node(
                        payload=payload,
                        title=spec.title,
                        node_kind=spec.node_kind,
                        renderer=spec.renderer,
                        source_key=record_source_key,
                        source_kind="playability-record",
                        json_pointer="",
                    )
                )
        return nodes

    def _scenario_semantic_nodes(
        self,
        payload,
        parent: _ProjectedNode,
    ) -> list[_ProjectedNode]:
        nodes: list[_ProjectedNode] = []
        for pointer, value in _walk_semantic_values(payload, parent.json_pointer or ""):
            semantic_id = _semantic_id(value)
            if semantic_id is None:
                continue
            nodes.append(
                self._node(
                    payload=value,
                    title=_item_title(value, len(nodes)),
                    node_kind="beat",
                    renderer="reading",
                    source_key=parent.source_key,
                    source_kind=parent.source_kind,
                    json_pointer=pointer,
                    semantic_id=semantic_id,
                    parent_id=parent.id,
                    child_count=_nested_semantic_count(value),
                )
            )
        return nodes

    def _file_nodes(
        self,
        files,
        *,
        source_key: str,
        source_kind: str,
    ) -> list[_ProjectedNode]:
        entries: Iterable[tuple[str, object]]
        if isinstance(files, Mapping):
            entries = ((str(name), payload) for name, payload in files.items())
        elif isinstance(files, list):
            entries = (
                (str(item.get("id") or item.get("name") or f"file-{index}"), item)
                for index, item in enumerate(files)
                if isinstance(item, Mapping)
            )
        else:
            entries = ()
        return [
            self._node(
                payload=payload,
                title=name,
                node_kind="source-file",
                renderer="code",
                source_key=source_key,
                source_kind=source_kind,
                json_pointer=f"/files/{_encode_pointer_token(name)}",
                member_id=name,
            )
            for name, payload in entries
        ]

    def _collection_item_node(
        self,
        source,
        node_id: str,
        *,
        source_key: str,
        source_kind: str,
    ) -> _ProjectedNode | None:
        if not isinstance(source, Mapping):
            return None
        for spec in self.specs:
            collection = source.get(spec.key)
            if not isinstance(collection, list):
                continue
            parent_id = self._node_id(source_key, f"/{spec.key}", spec.renderer)
            for index, item in enumerate(collection):
                candidate = self._item_node(
                    item,
                    index=index,
                    parent_key=spec.key,
                    parent_id=parent_id,
                    source_key=source_key,
                    source_kind=source_kind,
                )
                if candidate.id == node_id:
                    return candidate
        return None

    def _item_node(
        self,
        item,
        *,
        index: int,
        parent_key: str,
        parent_id: str,
        source_key: str,
        source_kind: str,
    ) -> _ProjectedNode:
        semantic_id = _semantic_id(item)
        pointer = f"/{_encode_pointer_token(parent_key)}/{index}"
        identity = semantic_id or pointer
        return _ProjectedNode(
            id=stable_document_id(
                "node",
                self.product_type,
                source_key,
                f"item:{parent_key}:{identity}",
            ),
            title=_item_title(item, index),
            node_kind="catalog-item",
            renderer="generic",
            payload=deepcopy(item),
            source_key=source_key,
            source_kind=source_kind,
            json_pointer=pointer,
            semantic_id=semantic_id,
            parent_id=parent_id,
        )

    def _node(
        self,
        *,
        payload,
        title: str,
        node_kind: str,
        renderer: str,
        source_key: str,
        source_kind: str,
        json_pointer: str | None,
        semantic_id: str | None = None,
        member_id: str | None = None,
        parent_id: str | None = None,
        child_count: int = 0,
        has_body: bool = True,
    ) -> _ProjectedNode:
        identity = semantic_id or member_id or json_pointer or "root"
        return _ProjectedNode(
            id=self._node_id(source_key, identity, renderer),
            title=title,
            node_kind=node_kind,
            renderer=renderer,
            payload=deepcopy(payload),
            source_key=source_key,
            source_kind=source_kind,
            json_pointer=json_pointer,
            semantic_id=semantic_id,
            member_id=member_id,
            parent_id=parent_id,
            child_count=child_count,
            has_body=has_body,
        )

    def _node_id(self, source_key: str, identity: str, renderer: str) -> str:
        return stable_document_id(
            "node",
            self.product_type,
            source_key,
            identity,
            renderer,
        )

    def _outline_node(self, node: _ProjectedNode) -> dict:
        result = {
            "id": node.id,
            "title": node.title,
            "nodeKind": node.node_kind,
            "renderer": node.renderer,
            "childCount": node.child_count,
            "hasBody": node.has_body,
            "attentionCount": 0,
        }
        _copy_optional_identity(result, node)
        if node.parent_id is not None:
            result["parentId"] = node.parent_id
        return result

    def _document_node(
        self,
        node: _ProjectedNode,
        *,
        revision: Mapping | None,
        read_only_reason: str | None,
    ) -> dict:
        anchor = {
            "productType": self.product_type,
            "sourceKind": node.source_kind,
            "sourceKey": node.source_key,
            "revision": {"contentHash": canonical_content_hash(node.payload)},
        }
        _copy_revision(anchor["revision"], revision)
        if node.semantic_id is not None:
            anchor["semanticId"] = node.semantic_id
        if node.json_pointer is not None:
            anchor["jsonPointer"] = node.json_pointer
        if node.member_id is not None:
            anchor["memberId"] = node.member_id

        sealed = node.source_kind == "artifact-member" or read_only_reason is not None
        direct_patch = node.source_kind == "draft-content" and not sealed
        capabilities = {
            "discuss": True,
            "requestChange": not sealed,
            "directPatch": direct_patch,
        }
        if sealed:
            capabilities["readOnlyReason"] = read_only_reason or "sealed-artifact"
        return {
            "id": node.id,
            "title": node.title,
            "nodeKind": node.node_kind,
            "renderer": node.renderer,
            "payload": deepcopy(node.payload),
            "anchor": anchor,
            "referenceIds": [],
            "capabilities": capabilities,
        }

    @staticmethod
    def _matches(query: str, title: str, payload) -> bool:
        if not query:
            return True
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        return query in f"{title}\n{encoded}".casefold()

    @staticmethod
    def _search_result(node: _ProjectedNode) -> dict:
        result = {
            "nodeId": node.id,
            "title": node.title,
            "nodeKind": node.node_kind,
            "renderer": node.renderer,
            "sourceKind": node.source_kind,
        }
        if node.semantic_id is not None:
            result["semanticId"] = node.semantic_id
        if node.member_id is not None:
            result["memberId"] = node.member_id
        return result


class ScenarioDocumentAdapter(ArtifactDocumentAdapter):
    def __init__(self):
        super().__init__("scenario", SCENARIO_SPECS)


class BackgroundDocumentAdapter(ArtifactDocumentAdapter):
    def __init__(self):
        super().__init__("background-package", BACKGROUND_SPECS)


class RulePackageDocumentAdapter(ArtifactDocumentAdapter):
    def __init__(self):
        super().__init__("rule-package", RULE_SPECS)


class GenericDocumentAdapter(ArtifactDocumentAdapter):
    def __init__(self, product_type: str):
        super().__init__(product_type, ())


def adapter_for_product(product_type: str) -> ArtifactDocumentAdapter:
    if product_type == "scenario":
        return ScenarioDocumentAdapter()
    if product_type == "background-package":
        return BackgroundDocumentAdapter()
    if product_type == "rule-package":
        return RulePackageDocumentAdapter()
    return GenericDocumentAdapter(product_type)


def _walk_semantic_values(value, pointer: str):
    if isinstance(value, Mapping):
        if _semantic_id(value) is not None:
            yield pointer, value
        for key, child in value.items():
            yield from _walk_semantic_values(
                child,
                f"{pointer}/{_encode_pointer_token(str(key))}",
            )
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk_semantic_values(child, f"{pointer}/{index}")


def _semantic_id(value) -> str | None:
    if not isinstance(value, Mapping):
        return None
    candidate = value.get("semanticId") or value.get("id")
    return candidate.strip() if isinstance(candidate, str) and candidate.strip() else None


def _nested_semantic_count(value) -> int:
    if not isinstance(value, Mapping):
        return 0
    return sum(
        1
        for child in value.values()
        if isinstance(child, list)
        for item in child
        if _semantic_id(item) is not None
    )


def _collection_size(value, node_kind: str) -> int:
    if isinstance(value, list):
        return len(value)
    if node_kind in _COLLECTION_NODE_KINDS and isinstance(value, Mapping):
        for key in ("items", "entries", "entities", "events", "nodes", "edges"):
            child = value.get(key)
            if isinstance(child, list):
                return len(child)
    return 0


def _item_title(item, index: int) -> str:
    if isinstance(item, Mapping):
        for key in ("title", "label", "name", "id", "semanticId"):
            candidate = item.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    if isinstance(item, str) and item.strip():
        return item.strip()[:120]
    return f"Item {index + 1}"


def _human_title(value: str) -> str:
    text = str(value).replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:] if text else "Document"


def _kebab(value: str) -> str:
    output: list[str] = []
    for char in value:
        if char.isupper() and output:
            output.append("-")
        output.append(char.casefold())
    return "".join(output).replace("_", "-")


def _encode_pointer_token(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _copy_optional_identity(target: dict, node: _ProjectedNode) -> None:
    if node.json_pointer is not None:
        target["jsonPointer"] = node.json_pointer
    if node.semantic_id is not None:
        target["semanticId"] = node.semantic_id
    if node.member_id is not None:
        target["memberId"] = node.member_id


def _copy_revision(target: dict, revision: Mapping | None) -> None:
    if not isinstance(revision, Mapping):
        return
    source_record_id = revision.get("sourceRecordId")
    if isinstance(source_record_id, str) and source_record_id:
        target["sourceRecordId"] = source_record_id
    draft_version = revision.get("draftVersion")
    if isinstance(draft_version, int) and not isinstance(draft_version, bool):
        target["draftVersion"] = draft_version


def _positive_int(value, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _cursor_offset(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        return max(int(cursor), 0)
    except (TypeError, ValueError):
        return 0


def _deduplicate_results(results: list[dict]) -> list[dict]:
    seen: set[str] = set()
    unique: list[dict] = []
    for result in results:
        node_id = result["nodeId"]
        if node_id in seen:
            continue
        seen.add(node_id)
        unique.append(result)
    return unique


def _review_purpose(product_type: str, node: _ProjectedNode) -> str:
    pointer = node.json_pointer or ""
    if product_type == "rule-package":
        if node.renderer == "markdown":
            return "rules-section"
        if node.renderer == "schema":
            return "rule-abi" if pointer == "/ruleAbi" else "schema"
        if node.renderer == "code":
            return "source"
        if pointer == "/content" or node.node_kind == "catalog-item":
            return "content-batch"
        if node.renderer == "validation":
            return "validation"
        if node.node_kind in {"dependencies", "overrides", "conflicts"}:
            return node.node_kind
        return "package-section"
    if product_type == "background-package":
        if node.node_kind in {"dependencies", "overrides", "conflicts"}:
            return node.node_kind
        if node.renderer == "entity":
            return "canon-group"
        if node.renderer == "graph":
            return "relation-group"
        return "background-section"
    if node.renderer == "graph":
        return "play-unit"
    if pointer == "/difficultyPresets":
        return "rules-difficulty"
    if node.node_kind in {"protocol", "contract"}:
        return "generation-contract"
    if node.renderer == "validation":
        return "quality-summary"
    return "author-section"


_ADVISORY_PURPOSES = {
    "rule-abi",
    "schema",
    "source",
    "validation",
    "quality-summary",
    "generation-contract",
    "dependencies",
    "overrides",
    "conflicts",
}


def _review_blocking_level(
    product_type: str,
    node: _ProjectedNode,
    purpose: str,
) -> str:
    if node.node_kind == "custom" or node.renderer == "generic":
        return "advisory"
    return "advisory" if purpose in _ADVISORY_PURPOSES else "required"


def _has_custom_content(payload) -> bool:
    if payload is None:
        return False
    if isinstance(payload, str):
        return bool(payload.strip())
    if isinstance(payload, Mapping):
        # {"title": "...", "items": []} 这类只剩标题的空壳不算有内容。
        return any(
            _has_custom_content(value)
            for key, value in payload.items()
            if key != "title"
        )
    if isinstance(payload, list):
        return any(_has_custom_content(value) for value in payload)
    return True


def _looks_like_candidate_set(payload) -> bool:
    # 与 attention._is_candidate_set 同构;为避免循环导入在此重复。
    return (
        isinstance(payload, Mapping)
        and "title" in payload
        and "selection" in payload
        and "options" in payload
    )


def _custom_node_title(key, payload) -> str:
    if isinstance(payload, Mapping):
        title = payload.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
    return _human_title(str(key))


def _review_excerpt(payload, limit: int = 200) -> str:
    if isinstance(payload, str):
        return payload.strip()[:limit]
    if isinstance(payload, Mapping):
        for key in ("authorText", "summary", "text"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:limit]
        titles = [_human_title(str(key)) for key in list(payload.keys())[:3]]
        return "、".join(titles)[:limit]
    if isinstance(payload, list):
        parts: list[str] = []
        for item in payload[:3]:
            if isinstance(item, str):
                part = item.strip()
            elif isinstance(item, Mapping):
                label = item.get("title") or item.get("name") or item.get("id")
                if isinstance(label, str) and label.strip():
                    part = label.strip()
                else:
                    try:
                        part = json.dumps(item, ensure_ascii=False, sort_keys=True)
                    except (TypeError, ValueError):
                        part = ""
            else:
                part = str(item)
            if part:
                parts.append(part)
        if parts:
            return "、".join(parts)[:limit]
    try:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)[:limit]
    except (TypeError, ValueError):
        return ""
