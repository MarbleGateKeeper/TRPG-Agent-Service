import type {
  PatchProposal,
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
    readiness: {
      ready: preview.readiness?.ready ?? false,
      productType: preview.readiness?.productType ?? preview.activeProductTypes?.[0] ?? "scenario",
      blockers: preview.readiness?.blockers ?? [],
      counts: preview.readiness?.counts ?? {},
      materials: preview.readiness?.materials ?? {},
      playability: preview.readiness?.playability,
    },
  };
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
