from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import Engine

from trpg_service.artifact_packages import ArtifactPackageReader, AudienceContext
from trpg_service.build_workbench.attention import AttentionService
from trpg_service.build_workbench.document_adapters import adapter_for_product
from trpg_service.build_workbench.document_contracts import (
    normalize_source_anchor,
    resolve_anchor_value,
    stable_document_id,
)
from trpg_service.build_workbench.downloads import (
    AuthorizedArtifact,
    BuildWorkbenchDownloadService,
)
from trpg_service.build_workbench.review_units import ReviewLedger
from trpg_service.build_workbench.workspace_view import latest_product_drafts


@dataclass(frozen=True)
class AuthorDocumentContext:
    stage_session_id: str
    owner_user_id: str
    group_id: str | None


@dataclass(frozen=True)
class _ActiveDocumentSource:
    product_type: str
    source_key: str
    draft: dict


@dataclass(frozen=True)
class _SealedDocumentSource:
    product_type: str
    source_key: str
    artifact: AuthorizedArtifact
    reader: ArtifactPackageReader


class WorkbenchDocumentService:
    def __init__(
        self,
        engine: Engine,
        artifact_root: str | Path,
        *,
        page_size: int = 50,
    ):
        self.engine = engine
        self.artifact_root = Path(artifact_root)
        self.page_size = min(max(int(page_size), 1), 100)
        self.downloads = BuildWorkbenchDownloadService(engine, self.artifact_root)

    def catalog(
        self,
        workspace: dict,
        author_context: AuthorDocumentContext,
    ) -> dict:
        self._require_author(workspace, author_context)
        products = [
            self._active_product(source, workspace)
            for source in self._active_sources(workspace)
        ]
        products.extend(
            self._sealed_product(source, author_context)
            for source in self._sealed_sources(workspace, author_context)
        )
        return {
            "products": products,
            "attentionCount": len(AttentionService(workspace).items()),
            "reviewCounts": ReviewLedger(workspace).counts(),
        }

    def read_node(
        self,
        workspace: dict,
        author_context: AuthorDocumentContext,
        product_type: str,
        node_id: str,
    ) -> dict:
        self._require_author(workspace, author_context)
        for source in self._active_sources(workspace):
            if source.product_type != product_type:
                continue
            adapter = adapter_for_product(product_type)
            try:
                node = adapter.read_node(
                    source.draft.get("content"),
                    node_id,
                    source_key=source.source_key,
                    revision=_draft_revision(source.draft),
                    projection_records=_projection_records(workspace, product_type),
                )
            except KeyError:
                continue
            node["etag"] = node["anchor"]["revision"]["contentHash"]
            return node

        for source in self._sealed_sources(workspace, author_context):
            if source.product_type != product_type:
                continue
            member = self._sealed_member_for_node(source, author_context, node_id)
            if member is not None:
                return self._read_sealed_member(source, member, author_context)
        raise KeyError("document_node_not_found")

    def search(
        self,
        workspace: dict,
        author_context: AuthorDocumentContext,
        product_type: str,
        query: str,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict:
        self._require_author(workspace, author_context)
        results: list[dict] = []
        for source in self._active_sources(workspace):
            if source.product_type != product_type:
                continue
            adapter = adapter_for_product(product_type)
            adapter_cursor = None
            while True:
                page = adapter.search(
                    source.draft.get("content"),
                    query,
                    source_key=source.source_key,
                    cursor=adapter_cursor,
                    limit=100,
                )
                results.extend(page["results"])
                adapter_cursor = page["nextCursor"]
                if adapter_cursor is None:
                    break

        normalized_query = str(query or "").casefold().strip()
        for source in self._sealed_sources(workspace, author_context):
            if source.product_type != product_type:
                continue
            for member in source.reader.members(_audience(author_context)):
                title = _member_title(member)
                searchable = f"{member.id}\n{member.role}\n{member.summary}\n{title}".casefold()
                if normalized_query and normalized_query not in searchable:
                    continue
                results.append(
                    {
                        "nodeId": _sealed_node_id(source, member.id),
                        "title": title,
                        "nodeKind": member.role,
                        "renderer": _member_renderer(member),
                        "sourceKind": "artifact-member",
                        "memberId": member.id,
                        "sealedArtifactId": source.artifact.artifact_id,
                    }
                )

        unique = _deduplicate_search_results(results)
        start = _cursor_offset(cursor)
        bounded_limit = min(max(int(limit or self.page_size), 1), 100)
        page = unique[start : start + bounded_limit]
        next_offset = start + len(page)
        return {
            "results": page,
            "nextCursor": str(next_offset) if next_offset < len(unique) else None,
        }

    def resolve_anchor(
        self,
        workspace: dict,
        author_context: AuthorDocumentContext,
        anchor: Mapping,
    ) -> dict:
        self._require_author(workspace, author_context)
        normalized = normalize_source_anchor(anchor)
        if normalized["sourceKind"] == "artifact-member":
            for source in self._sealed_sources(workspace, author_context):
                if source.source_key != normalized["sourceKey"]:
                    continue
                member_id = normalized.get("memberId")
                if member_id is None:
                    break
                visible = {
                    member.id: member
                    for member in source.reader.members(_audience(author_context))
                }
                member = visible.get(member_id)
                if member is None:
                    break
                value = _member_payload(
                    source.reader.read_member(member.id, _audience(author_context))
                )
                return _resolve_value_or_whole(value, normalized, "member-id")
            return {"ok": False, "reason": "anchor_orphaned"}

        for source in self._active_sources(workspace):
            if (
                source.product_type == normalized["productType"]
                and source.source_key == normalized["sourceKey"]
            ):
                return _resolve_value_or_whole(
                    source.draft.get("content"),
                    normalized,
                    "source-key",
                )
        return {"ok": False, "reason": "anchor_orphaned"}

    def render_author_review_markdown(
        self,
        workspace: dict,
        author_context: AuthorDocumentContext,
        product_type: str,
    ) -> str:
        self._require_author(workspace, author_context)
        source = next(
            (
                item
                for item in self._active_sources(workspace)
                if item.product_type == product_type
            ),
            None,
        )
        if source is None:
            raise KeyError("document_product_not_found")
        title = _draft_title(source.draft, product_type)
        lines = [f"# {title}", ""]
        _append_markdown(lines, source.draft.get("content"), level=2)
        return "\n".join(lines).rstrip() + "\n"

    def _active_sources(self, workspace: dict) -> list[_ActiveDocumentSource]:
        return [
            _ActiveDocumentSource(
                product_type=product_type,
                source_key=f"{product_type}:active-draft",
                draft=draft,
            )
            for product_type, draft in latest_product_drafts(workspace).items()
        ]

    def _sealed_sources(
        self,
        workspace: dict,
        author_context: AuthorDocumentContext,
    ) -> list[_SealedDocumentSource]:
        session = _workbench_session(workspace)
        artifact_ids = session.get("sealedArtifactIds")
        if not isinstance(artifact_ids, list):
            return []
        sources: list[_SealedDocumentSource] = []
        for artifact_id in artifact_ids:
            if not isinstance(artifact_id, str) or not artifact_id.strip():
                continue
            authorized = self.downloads.authorize_artifact(
                author_context.stage_session_id,
                author_context.owner_user_id,
                artifact_id.strip(),
            )
            if authorized.kind != "artifact-package":
                continue
            reader = ArtifactPackageReader(authorized.path)
            manifest = reader.validate_metadata()
            product_type = authorized.domain_type or manifest.domain_type
            sources.append(
                _SealedDocumentSource(
                    product_type=product_type,
                    source_key=f"{product_type}:sealed:{authorized.artifact_id}",
                    artifact=authorized,
                    reader=reader,
                )
            )
        return sources

    def _active_product(self, source: _ActiveDocumentSource, workspace: Mapping) -> dict:
        content = source.draft.get("content")
        adapter = adapter_for_product(source.product_type)
        projection_records = _projection_records(workspace, source.product_type)
        outline = adapter.catalog(
            content,
            source_key=source.source_key,
            revision=_draft_revision(source.draft),
            projection_records=projection_records,
        )
        review_definitions = adapter.review_definitions(
            content,
            source_key=source.source_key,
            revision=_draft_revision(source.draft),
            projection_records=projection_records,
        )
        review_by_node = {
            review["nodeId"]: review["id"]
            for review in review_definitions
            if review.get("nodeId")
        }
        for node in outline:
            review_id = review_by_node.get(node["id"])
            if review_id is not None:
                node["reviewUnitId"] = review_id
        return {
            "productType": source.product_type,
            "title": _draft_title(source.draft, source.product_type),
            "draftRef": {
                "id": source.draft.get("id"),
                "version": _draft_version(source.draft),
            },
            "readOnly": False,
            "supportedViews": ["reading", "structure"],
            "outline": outline,
        }

    def _sealed_product(
        self,
        source: _SealedDocumentSource,
        author_context: AuthorDocumentContext,
    ) -> dict:
        manifest = source.reader.manifest()
        outline = [
            {
                "id": _sealed_node_id(source, member.id),
                "title": _member_title(member),
                "nodeKind": member.role,
                "renderer": _member_renderer(member),
                "childCount": 0,
                "hasBody": True,
                "attentionCount": 0,
                "memberId": member.id,
            }
            for member in source.reader.members(_audience(author_context))
        ]
        return {
            "productType": source.product_type,
            "title": manifest.title,
            "sealedArtifactId": source.artifact.artifact_id,
            "readOnly": True,
            "supportedViews": ["reading", "structure"],
            "outline": outline,
        }

    def _sealed_member_for_node(
        self,
        source: _SealedDocumentSource,
        author_context: AuthorDocumentContext,
        node_id: str,
    ):
        return next(
            (
                member
                for member in source.reader.members(_audience(author_context))
                if _sealed_node_id(source, member.id) == node_id
            ),
            None,
        )

    def _read_sealed_member(
        self,
        source: _SealedDocumentSource,
        member,
        author_context: AuthorDocumentContext,
    ) -> dict:
        read = source.reader.read_member(member.id, _audience(author_context))
        payload = _member_payload(read)
        return {
            "id": _sealed_node_id(source, member.id),
            "title": _member_title(member),
            "nodeKind": member.role,
            "renderer": _member_renderer(member),
            "payload": payload,
            "anchor": {
                "productType": source.product_type,
                "sourceKind": "artifact-member",
                "sourceKey": source.source_key,
                "memberId": member.id,
                "revision": {
                    "sourceRecordId": source.artifact.artifact_id,
                    "contentHash": member.sha256,
                },
            },
            "referenceIds": [],
            "capabilities": {
                "discuss": True,
                "requestChange": False,
                "directPatch": False,
                "readOnlyReason": "sealed-artifact",
            },
            "etag": member.sha256,
        }

    @staticmethod
    def _require_author(
        workspace: dict,
        author_context: AuthorDocumentContext,
    ) -> None:
        session = _workbench_session(workspace)
        owner = session.get("ownerUserId")
        if isinstance(owner, str) and owner and owner != author_context.owner_user_id:
            raise ValueError("owner_user_id_mismatch")
        group = session.get("groupId")
        if (
            isinstance(group, str)
            and group
            and author_context.group_id is not None
            and group != author_context.group_id
        ):
            raise ValueError("group_id_mismatch")


def _workbench_session(workspace: dict) -> dict:
    workbench = workspace.get("buildWorkbench")
    if not isinstance(workbench, Mapping):
        return {}
    session = workbench.get("session")
    return dict(session) if isinstance(session, Mapping) else {}


def _audience(context: AuthorDocumentContext) -> AudienceContext:
    return AudienceContext(
        group_id=context.group_id,
        owner_user_id=context.owner_user_id,
        user_id=context.owner_user_id,
        roles=frozenset({"group", "owner"}),
    )


def _draft_revision(draft: Mapping) -> dict:
    return {
        "sourceRecordId": draft.get("id"),
        "draftVersion": _draft_version(draft),
    }


def _draft_version(draft: Mapping) -> int:
    value = draft.get("version", 0)
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return 0


def _draft_title(draft: Mapping, product_type: str) -> str:
    title = draft.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    content = draft.get("content")
    meta = content.get("meta") if isinstance(content, Mapping) else None
    meta_title = meta.get("title") if isinstance(meta, Mapping) else None
    if isinstance(meta_title, str) and meta_title.strip():
        return meta_title.strip()
    return product_type.replace("-", " ").title()


def _projection_records(workspace: Mapping, product_type: str) -> dict:
    build = workspace.get("buildWorkspace")
    if not isinstance(build, Mapping):
        return {}
    records = build.get("documentProjectionRecords")
    if not isinstance(records, Mapping):
        return {}
    product_records = records.get(product_type)
    return deepcopy(product_records) if isinstance(product_records, Mapping) else {}


def _sealed_node_id(source: _SealedDocumentSource, member_id: str) -> str:
    return stable_document_id(
        "node",
        source.product_type,
        source.source_key,
        member_id,
    )


def _member_title(member) -> str:
    summary = member.summary.strip() if isinstance(member.summary, str) else ""
    return summary or member.id


def _member_renderer(member) -> str:
    media_type = str(member.media_type or "").casefold()
    role = str(member.role or "").casefold()
    if "markdown" in media_type or role in {"human-index", "rule-doc"}:
        return "markdown"
    if "schema" in media_type or "schema" in role:
        return "schema"
    if "python" in media_type or role in {"rule-entry", "source"}:
        return "code"
    if "validation" in role or "semantic-gate" in role:
        return "validation"
    if "graph" in role:
        return "graph"
    if role == "scenario":
        return "reading"
    return "generic"


def _member_payload(read) -> object:
    if read.json is not None:
        return deepcopy(read.json)
    if read.text is not None:
        return read.text
    return {
        "mediaType": read.member.media_type,
        "sizeBytes": len(read.bytes),
        "binary": True,
    }


def _resolve_value_or_whole(value, anchor: Mapping, resolution: str) -> dict:
    if not any(
        key in anchor
        for key in ("semanticId", "jsonPointer", "textAnchor", "lineAnchor")
    ):
        return {"ok": True, "value": deepcopy(value), "resolution": resolution}
    return resolve_anchor_value(value, anchor)


def _cursor_offset(cursor: str | None) -> int:
    try:
        return max(int(cursor or 0), 0)
    except (TypeError, ValueError):
        return 0


def _deduplicate_search_results(results: list[dict]) -> list[dict]:
    unique: list[dict] = []
    seen: set[str] = set()
    for result in results:
        node_id = result["nodeId"]
        if node_id in seen:
            continue
        seen.add(node_id)
        unique.append(result)
    return unique


def _append_markdown(lines: list[str], value, *, level: int) -> None:
    if isinstance(value, Mapping):
        author_text = value.get("authorText")
        if isinstance(author_text, str) and author_text.strip():
            lines.extend((author_text.strip(), ""))
        for key, child in value.items():
            if key == "authorText":
                continue
            lines.extend((f"{'#' * min(level, 6)} {_markdown_title(str(key))}", ""))
            _append_markdown(lines, child, level=level + 1)
        return
    if isinstance(value, list):
        for item in value:
            if isinstance(item, (Mapping, list)):
                _append_markdown(lines, item, level=level)
            else:
                lines.append(f"- {_markdown_scalar(item)}")
        lines.append("")
        return
    lines.extend((_markdown_scalar(value), ""))


def _markdown_title(value: str) -> str:
    labels = {
        "entryCondition": "进入条件",
        "failureForward": "失败推进",
    }
    return labels.get(value, value.replace("_", " ").replace("-", " "))


def _markdown_scalar(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
