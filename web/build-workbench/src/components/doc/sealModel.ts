import { productTypeLabel } from "../../copy.ts";
import type {
  ContentBlock,
  DownloadableArtifact,
  PatchProposal,
  ProductType,
  Readiness,
  ResolvedDependency,
  ReviewBlock,
} from "../../types";
import { reviewsForSection } from "./documentModel.ts";

export interface ReadinessSummary {
  confirmed: number;
  required: number;
  blockers: number;
  warnings: number;
}

export interface SealProductChoice {
  value: ProductType;
  label: string;
}

export interface PatchComparison {
  original?: string;
  edited?: string;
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

export function sealProductChoices(activeProductTypes: ProductType[]): SealProductChoice[] {
  const uniqueProductTypes = activeProductTypes.filter((productType, index) => activeProductTypes.indexOf(productType) === index);
  if (uniqueProductTypes.length <= 1) {
    return [];
  }
  return uniqueProductTypes.map((productType) => ({
    value: productType,
    label: productTypeLabel(productType),
  }));
}

export function dependencyLines(resolvedDependencies: ResolvedDependency[] = []): string[] {
  return resolvedDependencies
    .map((dependency) => {
      const name =
        dependencyText(dependency.package) ||
        dependencyText(dependency.title) ||
        dependencyText(dependency.name) ||
        dependencyText(dependency.artifactId);
      if (!name) {
        return "";
      }
      const version = dependencyText(dependency.version);
      if (!version) {
        return name;
      }
      return `${name} ${version.startsWith("v") ? version : `v${version}`}`;
    })
    .filter(Boolean);
}

export function patchComparison(patch: Pick<PatchProposal, "originalMarkdown" | "authorEditedMarkdown">): PatchComparison {
  return {
    ...nonEmptyPatchText("original", patch.originalMarkdown),
    ...nonEmptyPatchText("edited", patch.authorEditedMarkdown),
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

function dependencyText(value: unknown): string {
  if (typeof value === "string") {
    return value.trim();
  }
  if (typeof value === "number") {
    return String(value);
  }
  return "";
}

function nonEmptyPatchText(key: keyof PatchComparison, value: string | null | undefined): PatchComparison {
  if (typeof value !== "string") {
    return {};
  }
  const text = value.trim();
  return text ? { [key]: text } : {};
}
