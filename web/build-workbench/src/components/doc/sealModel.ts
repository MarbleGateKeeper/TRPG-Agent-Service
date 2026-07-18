import { productTypeLabel } from "../../copy.ts";
import type { RowNativeMaterialization } from "../../api/seal.ts";
import type {
  DownloadableArtifact,
  PatchProposal,
  ProductType,
  Readiness,
  ResolvedDependency,
  ReviewUnit,
} from "../../types";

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

export interface SealedProductResult {
  productType: ProductType;
  rowNative: RowNativeMaterialization | null;
}

export type SealResultPresentation =
  | { kind: "success"; entityId: string; versionId: string }
  | { kind: "failure" }
  | null;

export type SealReadinessRefreshPlan =
  | { kind: "preview"; readiness: Readiness }
  | { kind: "fetch"; productType: ProductType };

export interface LatestRequestGate {
  begin: () => number;
  isCurrent: (requestId: number) => boolean;
}

export function readinessSummary(readiness: Readiness): ReadinessSummary {
  const warnings = readiness.blockers.filter((blocker) => blocker.severity === "warning").length;
  return {
    confirmed: Number(readiness.counts.confirmedReviewUnits ?? 0),
    required: Number(readiness.counts.requiredReviewUnits ?? 0),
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

export function retainedSealProduct(
  activeProductTypes: readonly ProductType[],
  selectedProductType: ProductType,
  fallbackProductType: ProductType,
): ProductType {
  const availableProductTypes = activeProductTypes.length > 0
    ? activeProductTypes
    : [fallbackProductType];
  if (availableProductTypes.includes(selectedProductType)) {
    return selectedProductType;
  }
  if (availableProductTypes.includes(fallbackProductType)) {
    return fallbackProductType;
  }
  return availableProductTypes[0] ?? fallbackProductType;
}

export function sealReadinessRefreshPlan(
  previewReadiness: Readiness,
  selectedProductType: ProductType,
): SealReadinessRefreshPlan {
  if (previewReadiness.productType === selectedProductType) {
    return { kind: "preview", readiness: previewReadiness };
  }
  return { kind: "fetch", productType: selectedProductType };
}

export function createLatestRequestGate(): LatestRequestGate {
  let latestRequestId = 0;
  return {
    begin: () => {
      latestRequestId += 1;
      return latestRequestId;
    },
    isCurrent: (requestId) => requestId === latestRequestId,
  };
}

export function sealResultPresentation(
  result: SealedProductResult | null,
  selectedProductType: ProductType,
): SealResultPresentation {
  if (!result || result.productType !== selectedProductType || !result.rowNative) {
    return null;
  }
  if (result.rowNative.status === "failed") {
    return { kind: "failure" };
  }
  const entityId = result.rowNative.entityId?.trim();
  const versionId = result.rowNative.versionId?.trim();
  if (result.rowNative.status === "materialized" && entityId && versionId) {
    return { kind: "success", entityId, versionId };
  }
  return null;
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

export function pendingReviewUnits(reviewUnits: ReviewUnit[]): ReviewUnit[] {
  return reviewUnits.filter(
    (review) => review.blockingLevel !== "required" && review.effectiveStatus !== "confirmed",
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
