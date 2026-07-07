import { sectionLabel, workbenchCopy } from "../../copy.ts";
import type { ContentBlock, ReviewBlock, TreeNode, WorkbenchPreview } from "../../types";

export interface FieldBlock {
  label: string;
  text: string;
}

export interface CandidateEntry {
  id?: string;
  label: string;
  pitch?: string;
  fields: FieldBlock[];
}

const cjkPattern = /[\u4e00-\u9fff]/;

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function contentTitle(value: unknown): string | undefined {
  if (!isRecord(value)) {
    return undefined;
  }
  const title = value.title;
  if (typeof title === "string" && usableTitle(title)) {
    return title.trim();
  }
  return undefined;
}

function valueLabel(value: unknown): string | undefined {
  if (!isRecord(value)) {
    return undefined;
  }
  for (const key of ["title", "label"]) {
    const label = value[key];
    if (typeof label === "string" && usableTitle(label)) {
      return label.trim();
    }
  }
  return undefined;
}

function usableTitle(value: string): boolean {
  const trimmed = value.trim();
  return Boolean(trimmed && (cjkPattern.test(trimmed) || trimmed.length <= 24));
}

export function humanizeKey(key: string): string {
  return key
    .replace(/[-_]+/g, " ")
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .trim();
}

function displayLabel(key: string | undefined | null, value?: unknown): string {
  const labelFromValue = valueLabel(value);
  if (labelFromValue) {
    return labelFromValue;
  }
  const label = sectionLabel(key);
  if (!key || label !== key) {
    return label;
  }
  return humanizeKey(key) || key;
}

export function sectionDisplayTitle(section: string, fallbackTitle?: string | null): string {
  const label = sectionLabel(section);
  if (label !== section) {
    return label;
  }
  if (typeof fallbackTitle === "string" && usableTitle(fallbackTitle) && fallbackTitle.trim() !== section) {
    return fallbackTitle.trim();
  }
  return humanizeKey(section) || section;
}

export function sectionDisplayTitleFromBlock(
  block: Pick<ContentBlock, "section" | "title" | "content">,
): string {
  return contentTitle(block.content) ?? sectionDisplayTitle(block.section, block.title);
}

export function isCandidateSection(section: string): boolean {
  return /candidates$/i.test(section);
}

export interface SectionGroup {
  id: string;
  title: string;
  productType: string;
  sections: SectionNode[];
}

export interface SectionNode {
  id: string;
  title: string;
  section: string;
  block?: ContentBlock;
  reviewCount: number;
}

const terminalReviewStatuses = new Set(["accepted", "edited", "rejected", "delegated", "waived"]);

// 案头字段:创作指引明确属于"给织机看的后台参数",默认折叠、不当正文摆给作者。
const backstageFieldKeys = new Set([
  "experienceProfile",
  "engineRouting",
  "qualityRubric",
  "axes",
  "dramaSimDial",
  "generationTier",
  "inputCompleteness",
  "provenance",
  "orderingMode",
  "scaleHandling",
  "simClock",
  "contentHash",
  "sha256",
  "sourceEventIds",
  "schemaVersion",
  "artifactFormatVersion",
]);

const enumValueLabels: Record<string, string> = {
  high: "高",
  medium: "中",
  low: "低",
  "very-high": "极高",
  "very-low": "极低",
  hard: "硬性",
  soft: "软性",
  true: "是",
  false: "否",
  "pending-review": "待作者复核",
  confirmed: "已确认",
};

function enumValueLabel(value: string): string {
  const normalized = value.trim().toLowerCase().replace(/[_\s]+/g, "-");
  return enumValueLabels[normalized] ?? value;
}

export function stringifySectionContent(value: unknown): string {
  if (Array.isArray(value)) {
    return value.map((item) => stringifySectionContent(item)).join("\n\n");
  }

  if (typeof value === "string") {
    return enumValueLabel(value);
  }

  if (value && typeof value === "object") {
    return Object.entries(value as Record<string, unknown>)
      .map(([key, item]) => `${displayLabel(key, item)}：${stringifySectionContent(item)}`)
      .join("\n\n");
  }

  return enumValueLabel(String(value ?? ""));
}

export function candidateEntriesFromBlock(block: ContentBlock): CandidateEntry[] | null {
  if (!isCandidateSection(block.section)) {
    return null;
  }
  const content = block.content;
  if (!Array.isArray(content) || content.length === 0) {
    return null;
  }
  const entries: CandidateEntry[] = [];
  for (const item of content) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      return null;
    }
    const record = item as Record<string, unknown>;
    const label = typeof record.label === "string" && record.label.trim() ? record.label.trim() : null;
    if (!label) {
      return null;
    }
    entries.push({
      id: typeof record.id === "string" ? record.id : undefined,
      label,
      pitch: typeof record.pitch === "string" && record.pitch.trim() ? record.pitch : undefined,
      fields: Object.entries(record)
        .filter(([key]) => !["id", "label", "pitch"].includes(key))
        .map(([key, value]) => ({ label: displayLabel(key, value), text: stringifySectionContent(value) })),
    });
  }
  return entries;
}

export interface FieldBlockSplit {
  authorText?: string;
  fields: FieldBlock[];
  backstage: FieldBlock[];
  structuralCollapsed: boolean;
}

export function fieldBlocksFromContent(content: unknown): FieldBlockSplit {
  if (content && typeof content === "object" && !Array.isArray(content)) {
    const record = content as Record<string, unknown>;
    const rawAuthorText = record.authorText;
    const authorText =
      typeof rawAuthorText === "string" && rawAuthorText.trim() ? rawAuthorText.trim() : undefined;
    const fields: FieldBlock[] = [];
    const backstage: FieldBlock[] = [];
    for (const [key, value] of Object.entries(record)) {
      if (key === "authorText" || key === "title") {
        continue;
      }
      const target = backstageFieldKeys.has(key) ? backstage : fields;
      target.push({ label: displayLabel(key, value), text: stringifySectionContent(value) });
    }
    return {
      ...(authorText ? { authorText } : {}),
      fields,
      backstage,
      structuralCollapsed: Boolean(authorText),
    };
  }

  return {
    fields: [{ label: sectionLabel(undefined), text: stringifySectionContent(content) }],
    backstage: [],
    structuralCollapsed: false,
  };
}

export function reviewsForSection(block: ContentBlock, reviewBlocks: ReviewBlock[]): ReviewBlock[] {
  return reviewBlocks.filter(
    (review) =>
      review.draftId === block.draftRef.draftId && review.draftPath.map(String).join(".") === block.section,
  );
}

export function pendingReviewsForSection(block: ContentBlock, reviewBlocks: ReviewBlock[]): ReviewBlock[] {
  return reviewsForSection(block, reviewBlocks).filter((review) => isPendingReview(review));
}

export function editableReviewForSection(block: ContentBlock, reviewBlocks: ReviewBlock[]): ReviewBlock | undefined {
  return reviewsForSection(block, reviewBlocks).find((review) => !terminalReviewStatuses.has(review.status));
}

export interface ReviewActionModel {
  stale: boolean;
  notice?: string;
  acceptLabel: string;
  acceptDecision: "accepted";
}

export function reviewActionModel(review: ReviewBlock): ReviewActionModel {
  const stale = staleReview(review);
  return {
    stale,
    ...(stale ? { notice: workbenchCopy.doc.staleReviewNotice } : {}),
    acceptLabel: stale ? workbenchCopy.doc.reconfirmReview : workbenchCopy.doc.acceptReview,
    acceptDecision: "accepted",
  };
}

export function isPendingReview(review: ReviewBlock): boolean {
  if (terminalReviewStatuses.has(review.status)) {
    return false;
  }
  if (review.decisions.some((decision) => decision.decision && terminalReviewStatuses.has(decision.decision))) {
    return false;
  }
  return review.required || review.status !== "shown";
}

function staleReview(review: ReviewBlock): boolean {
  return (
    (review.shownDraftId !== undefined && review.shownDraftId !== review.draftId) ||
    (review.shownDraftVersion !== undefined && review.shownDraftVersion !== review.draftVersion) ||
    (review.shownContentHash !== undefined && review.shownContentHash !== review.contentHash)
  );
}

export function sectionGroupsFromPreview(preview: WorkbenchPreview): SectionGroup[] {
  const blocksById = new Map(preview.contentBlocks.map((block) => [block.id, block]));
  const blocksBySection = new Map(preview.contentBlocks.map((block) => [`${block.productType}:${block.section}`, block]));
  const childrenByParent = new Map<string, TreeNode[]>();
  const roots: TreeNode[] = [];

  for (const node of preview.structureTree) {
    if (node.parentId) {
      const children = childrenByParent.get(node.parentId) ?? [];
      children.push(node);
      childrenByParent.set(node.parentId, children);
    } else {
      roots.push(node);
    }
  }

  if (roots.length === 0 && preview.contentBlocks.length > 0) {
    return fallbackGroups(preview.contentBlocks, preview.ledgers.reviewBlocks);
  }

  return roots.map((root) => {
    const children = childrenByParent.get(root.id) ?? [];
    const sourceNodes = children.length > 0 ? children : [root];
    return {
      id: root.id,
      title: root.title || sectionLabel(root.section),
      productType: root.productType,
      sections: sourceNodes
        .map((node): SectionNode | null => {
          const block = node.contentBlockId
            ? blocksById.get(node.contentBlockId)
            : blocksBySection.get(`${node.productType}:${node.section ?? ""}`);
          const section = block?.section ?? node.section ?? "";
          if (section && isCandidateSection(section)) {
            return null;
          }
          if (!block && !node.section) {
            return null;
          }
          const title = block
            ? sectionDisplayTitleFromBlock(block)
            : sectionDisplayTitle(section, node.title);
          return {
            id: node.id,
            title,
            section,
            block,
            reviewCount: block ? pendingReviewsForSection(block, preview.ledgers.reviewBlocks).length : 0,
          };
        })
        .filter(isSectionNode),
    };
  });
}

export function findSectionBlock(preview: WorkbenchPreview, sectionIdOrPath: string): ContentBlock | undefined {
  return (
    preview.contentBlocks.find((block) => block.id === sectionIdOrPath) ??
    preview.contentBlocks.find((block) => block.section === sectionIdOrPath) ??
    preview.contentBlocks.find((block) => sectionIdOrPath.endsWith(block.section))
  );
}

function fallbackGroups(blocks: ContentBlock[], reviewBlocks: ReviewBlock[]): SectionGroup[] {
  const groups = new Map<string, SectionGroup>();
  for (const block of blocks) {
    if (isCandidateSection(block.section)) {
      continue;
    }
    const group = groups.get(block.productType) ?? {
      id: block.productType,
      title: block.productType,
      productType: block.productType,
      sections: [],
    };
    group.sections.push({
      id: block.id,
      title: sectionDisplayTitleFromBlock(block),
      section: block.section,
      block,
      reviewCount: pendingReviewsForSection(block, reviewBlocks).length,
    });
    groups.set(block.productType, group);
  }
  return [...groups.values()];
}

function isSectionNode(node: SectionNode | null): node is SectionNode {
  return node !== null;
}
