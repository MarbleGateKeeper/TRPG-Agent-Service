import type {
  ProductType,
  Readiness,
  WorkbenchPreview,
  WorkbenchPreviewPayload,
  WorkbenchSession,
} from "../types";
import { consumeOwnerTokenFromUrl, fetchJson } from "./client.ts";

export async function normalizePreview(preview: WorkbenchPreviewPayload): Promise<WorkbenchPreview> {
  return {
    ...preview,
    title: preview.title ?? "创世织机",
    attentionCount: Number(preview.attentionCount ?? 0),
    decisionAgendas: isRecord(preview.decisionAgendas) ? preview.decisionAgendas : {},
    reviewCounts: preview.reviewCounts ?? {},
    materials: preview.materials ?? [],
    downloads: preview.downloads ?? [],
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

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
