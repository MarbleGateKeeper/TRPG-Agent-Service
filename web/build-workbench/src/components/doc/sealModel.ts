import { productTypeLabel } from "../../copy.ts";
import type { ContentBlock, DownloadableArtifact, PatchProposal, Readiness, ReviewBlock } from "../../types";
import { reviewsForSection } from "./documentModel.ts";

export interface ReadinessSummary {
  confirmed: number;
  required: number;
  blockers: number;
  warnings: number;
}

export function readinessSummary(readiness: Readiness): ReadinessSummary {
  const warnings = readiness.blockers.filter((blocker) => blocker.severity === "warning").length;
  return {
    confirmed: Number(readiness.counts.confirmedReviewBlocks ?? 0),
    required: Number(readiness.counts.requiredReviewBlocks ?? 0),
    blockers: readiness.blockers.length - warnings,
    warnings,
  };
}

export function unboundReviewBlocks(reviewBlocks: ReviewBlock[], contentBlocks: ContentBlock[]): ReviewBlock[] {
  return reviewBlocks.filter(
    (review) => !contentBlocks.some((block) => reviewsForSection(block, [review]).length > 0),
  );
}

export function canApplyPatch(patch: Pick<PatchProposal, "status" | "structuredPatch">): boolean {
  return patch.status === "ready" && Array.isArray(patch.structuredPatch);
}

export function canRejectPatch(patch: Pick<PatchProposal, "status">): boolean {
  return !["applied", "rejected"].includes(patch.status);
}

export function artifactDownloadHref(artifact: Pick<DownloadableArtifact, "artifactId">): string {
  return `/build-workbench/api/artifacts/${encodeURIComponent(artifact.artifactId)}/download`;
}

export function artifactLabel(artifact: DownloadableArtifact): string {
  const bundleType = artifact.manifestSummary.bundleType;
  return typeof bundleType === "string" ? `${productTypeLabel(bundleType)}封包` : "成果封包";
}

export function formatArtifactSize(sizeBytes?: number): string {
  if (!sizeBytes || sizeBytes <= 0) {
    return "大小待记录";
  }
  return `${Math.ceil(sizeBytes / 1024)} KB`;
}
