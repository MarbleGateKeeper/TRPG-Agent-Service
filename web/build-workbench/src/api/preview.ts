import type {
  PatchProposal,
  ProductType,
  Readiness,
  ReviewBlock,
  WorkbenchPreview,
  WorkbenchPreviewPayload,
  WorkbenchSession,
} from "../types";
import { consumeOwnerTokenFromUrl, fetchJson } from "./client.ts";

function arrayOrEmpty<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : [];
}

async function fetchOptionalJson<T>(url: string): Promise<T | null> {
  try {
    return await fetchJson<T>(url);
  } catch {
    return null;
  }
}

export async function normalizePreview(preview: WorkbenchPreviewPayload): Promise<WorkbenchPreview> {
  const ledgers = preview.ledgers ?? {};
  const inlineReviewBlocks = arrayOrEmpty<ReviewBlock>(ledgers.reviewBlocks);
  const inlinePatchProposals = arrayOrEmpty<PatchProposal>(ledgers.patchProposals);
  const [reviewResponse, patchResponse] = await Promise.all([
    inlineReviewBlocks.length
      ? null
      : fetchOptionalJson<Pick<WorkbenchPreview["ledgers"], "reviewBlocks">>("/build-workbench/api/review-blocks"),
    inlinePatchProposals.length
      ? null
      : fetchOptionalJson<Pick<WorkbenchPreview["ledgers"], "patchProposals">>("/build-workbench/api/patch-proposals"),
  ]);

  const sourceMaterials = preview.sourceMaterials ?? preview.materials ?? [];
  return {
    ...preview,
    title: preview.title ?? "创世织机",
    sourceMaterials,
    materials: preview.materials?.length ? preview.materials : sourceMaterials,
    downloads: preview.downloads ?? [],
    versions: preview.versions ?? [],
    ledgers: {
      ...ledgers,
      reviewBlocks: inlineReviewBlocks.length ? inlineReviewBlocks : arrayOrEmpty<ReviewBlock>(reviewResponse?.reviewBlocks),
      patchProposals: inlinePatchProposals.length
        ? inlinePatchProposals
        : arrayOrEmpty<PatchProposal>(patchResponse?.patchProposals),
    },
    readiness: normalizeReadiness(preview.readiness, preview.activeProductTypes?.[0] ?? "scenario"),
  };
}

export function normalizeReadiness(readiness: Partial<Readiness> | null | undefined, fallbackProductType: ProductType): Readiness {
  return {
    ready: readiness?.ready ?? false,
    productType: readiness?.productType ?? fallbackProductType,
    blockers: readiness?.blockers ?? [],
    warnings: readiness?.warnings ?? [],
    counts: readiness?.counts ?? {},
    materials: readiness?.materials ?? {},
    playability: readiness?.playability,
    resolvedDependencies: Array.isArray(readiness?.resolvedDependencies) ? readiness.resolvedDependencies : [],
  };
}

export async function fetchWorkbenchReadiness(productType: ProductType): Promise<Readiness> {
  const response = await fetchJson<{ readiness?: Partial<Readiness> }>(
    `/build-workbench/api/readiness?productType=${encodeURIComponent(productType)}`,
  );
  return normalizeReadiness(response.readiness, productType);
}

async function fetchWorkbenchPreview(): Promise<WorkbenchPreview> {
  const sessionResponse = await fetchJson<{ session: WorkbenchSession }>("/build-workbench/api/session");
  const preview = await normalizePreview(await fetchJson<WorkbenchPreviewPayload>("/build-workbench/api/preview"));
  return {
    ...preview,
    session: sessionResponse.session ?? preview.session,
  };
}

export async function loadWorkbenchPreview(): Promise<WorkbenchPreview> {
  await consumeOwnerTokenFromUrl();
  return fetchWorkbenchPreview();
}
