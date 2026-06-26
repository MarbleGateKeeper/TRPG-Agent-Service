import { samplePreview } from "./sampleData";
import type { PatchProposal, ReviewBlock, WorkbenchPreview, WorkbenchPreviewPayload, WorkbenchSession } from "./types";

function arrayOrEmpty<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : [];
}

function jsonHeaders(headers?: HeadersInit): Headers {
  const merged = new Headers(headers);
  if (!merged.has("Accept")) {
    merged.set("Accept", "application/json");
  }
  return merged;
}

async function fetchJson<T>(url: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(url, {
    ...init,
    credentials: "same-origin",
    headers: jsonHeaders(init.headers),
  });

  if (!response.ok) {
    throw new Error(`${url} failed with ${response.status}`);
  }

  return (await response.json()) as T;
}

async function postJson<T>(url: string, payload: unknown): Promise<T> {
  return fetchJson<T>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

async function fetchOptionalJson<T>(url: string): Promise<T | null> {
  try {
    return await fetchJson<T>(url);
  } catch {
    return null;
  }
}

async function normalizePreview(preview: WorkbenchPreviewPayload): Promise<WorkbenchPreview> {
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
    },
  };
}

function removeTokenQueryParam() {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("token")) {
    return;
  }

  url.searchParams.delete("token");
  const query = url.searchParams.toString();
  window.history.replaceState(window.history.state, "", `${url.pathname}${query ? `?${query}` : ""}${url.hash}`);
}

async function consumeOwnerTokenFromUrl(): Promise<void> {
  const url = new URL(window.location.href);
  const token = url.searchParams.get("token");
  if (!token) {
    return;
  }

  try {
    await postJson<{ session?: WorkbenchSession }>("/build-workbench/api/auth/consume-token", { token });
  } catch {
    // Session and preview fetches below decide whether to fall back to sample data.
  } finally {
    removeTokenQueryParam();
  }
}

async function fetchWorkbenchPreview(): Promise<WorkbenchPreview> {
  try {
    const sessionResponse = await fetchJson<{ session: WorkbenchSession }>("/build-workbench/api/session");
    const preview = await normalizePreview(await fetchJson<WorkbenchPreviewPayload>("/build-workbench/api/preview"));
    return {
      ...preview,
      session: sessionResponse.session ?? preview.session,
    };
  } catch {
    return samplePreview;
  }
}

export async function loadWorkbenchPreview(): Promise<WorkbenchPreview> {
  await consumeOwnerTokenFromUrl();
  return fetchWorkbenchPreview();
}
