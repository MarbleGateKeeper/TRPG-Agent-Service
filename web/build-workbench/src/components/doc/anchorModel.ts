import type { SourceAnchor } from "../../types.ts";

const CONTEXT_LENGTH = 48;
const MAX_ANCHORS = 8;

export function anchorIdentity(anchor: SourceAnchor): string {
  return JSON.stringify({
    productType: anchor.productType,
    sourceKind: anchor.sourceKind,
    sourceKey: anchor.sourceKey,
    semanticId: anchor.semanticId ?? null,
    jsonPointer: anchor.jsonPointer ?? null,
    memberId: anchor.memberId ?? null,
    textAnchor: anchor.textAnchor?.exact ?? null,
    lineAnchor: anchor.lineAnchor
      ? `${anchor.lineAnchor.startLine}:${anchor.lineAnchor.endLine}:${anchor.lineAnchor.exact}`
      : null,
  });
}

export function mergeAnchors(current: SourceAnchor[], next: SourceAnchor): SourceAnchor[] {
  const identity = anchorIdentity(next);
  let replaced = false;
  const merged = current.map((anchor) => {
    if (anchorIdentity(anchor) === identity) {
      replaced = true;
      return next;
    }
    return anchor;
  });
  return (replaced ? merged : [...merged, next]).slice(0, MAX_ANCHORS);
}

export function textSelectionAnchor(
  base: SourceAnchor,
  source: string,
  selectionStart: number,
  selectionEnd: number,
): SourceAnchor {
  const start = clamp(Math.min(selectionStart, selectionEnd), 0, source.length);
  const end = clamp(Math.max(selectionStart, selectionEnd), 0, source.length);
  const exact = source.slice(start, end);
  if (!exact.trim()) {
    throw new Error("anchor_selection_empty");
  }
  return {
    ...base,
    textAnchor: {
      exact,
      ...(start > 0 ? { prefix: source.slice(Math.max(0, start - CONTEXT_LENGTH), start) } : {}),
      ...(end < source.length ? { suffix: source.slice(end, end + CONTEXT_LENGTH) } : {}),
    },
    lineAnchor: undefined,
  };
}

export function domSelectionAnchor(
  base: SourceAnchor,
  exact: string,
  prefix: string,
  suffix: string,
): SourceAnchor {
  if (!exact.trim()) {
    throw new Error("anchor_selection_empty");
  }
  return {
    ...base,
    textAnchor: {
      exact,
      ...(prefix ? { prefix: prefix.slice(-CONTEXT_LENGTH) } : {}),
      ...(suffix ? { suffix: suffix.slice(0, CONTEXT_LENGTH) } : {}),
    },
    lineAnchor: undefined,
  };
}

export function fieldAnchor(base: SourceAnchor, field: string): SourceAnchor {
  const pointer = `${base.jsonPointer ?? ""}/${escapePointer(field)}`;
  return pointerAnchor(base, pointer);
}

export function pointerAnchor(base: SourceAnchor, jsonPointer: string): SourceAnchor {
  return {
    ...base,
    jsonPointer: normalizePointer(jsonPointer),
    textAnchor: undefined,
    lineAnchor: undefined,
  };
}

export function semanticAnchor(base: SourceAnchor, semanticId: string): SourceAnchor {
  return { ...base, semanticId, textAnchor: undefined, lineAnchor: undefined };
}

export function graphElementAnchor(base: SourceAnchor, kind: "node" | "edge", id: string): SourceAnchor {
  return semanticAnchor(pointerAnchor(base, `${base.jsonPointer ?? ""}/${kind === "node" ? "nodes" : "edges"}/${escapePointer(id)}`), id);
}

export function tableRowAnchor(base: SourceAnchor, rowId: string | number): SourceAnchor {
  return semanticAnchor(pointerAnchor(base, `${base.jsonPointer ?? ""}/${escapePointer(String(rowId))}`), String(rowId));
}

export function schemaPointerAnchor(base: SourceAnchor, pointer: string): SourceAnchor {
  return pointerAnchor(base, pointer);
}

export function validationIssueAnchor(base: SourceAnchor, issueId: string, index?: number): SourceAnchor {
  return semanticAnchor(pointerAnchor(base, `${base.jsonPointer ?? ""}/issues/${index ?? escapePointer(issueId)}`), issueId);
}

export function lineSelectionAnchor(
  base: SourceAnchor,
  lines: string[],
  startLine: number,
  endLine: number,
): SourceAnchor {
  const start = clamp(Math.min(startLine, endLine), 1, Math.max(1, lines.length));
  const end = clamp(Math.max(startLine, endLine), start, Math.max(start, lines.length));
  const exact = lines.slice(start - 1, end).join("\n");
  if (!exact.trim()) {
    throw new Error("anchor_selection_empty");
  }
  return {
    ...base,
    textAnchor: undefined,
    lineAnchor: { startLine: start, endLine: end, exact },
  };
}

export function anchoredEditRequest(sourceAnchor: SourceAnchor, authorEditedText: string) {
  const trimmed = authorEditedText.trim();
  if (!trimmed) {
    throw new Error("author_edit_empty");
  }
  return {
    sourceAnchor,
    authorEditedText: trimmed,
    expectedContentHash: sourceAnchor.revision.contentHash,
  };
}

function normalizePointer(pointer: string): string {
  if (!pointer || pointer === "/") return pointer || "/";
  return `/${pointer.split("/").filter(Boolean).join("/")}`;
}

function escapePointer(value: string): string {
  return value.replace(/~/g, "~0").replace(/\//g, "~1");
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, Math.floor(value)));
}
