import type {
  DownloadableArtifact,
  MaterialItem,
  PatchProposal,
  ProductType,
  Readiness,
  ReviewBlock,
  WorkbenchProcessingSummary,
  WorkbenchPreview,
  WorkbenchPreviewPayload,
  WorkbenchSession,
} from "./types";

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
    throw new Error(await apiErrorDetail(response, url));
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

async function postForm<T>(url: string, formData: FormData): Promise<T> {
  const response = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: jsonHeaders(),
    body: formData,
  });

  if (!response.ok) {
    throw new Error(await apiErrorDetail(response, url));
  }

  return (await response.json()) as T;
}

async function apiErrorDetail(response: Response, url: string): Promise<string> {
  const fallback = `${url} failed with ${response.status}`;
  try {
    const body = await response.clone().json();
    const detail = body?.detail;
    if (typeof detail === "string") {
      if (response.status === 409 && detail === "workspace_conflict") {
        return "工作台已被更新，请刷新后重试";
      }
      return `${response.status} ${detail}`;
    }
    if (detail && typeof detail === "object") {
      const reason = (detail as { reason?: unknown }).reason;
      if (response.status === 409 && reason === "workspace_conflict") {
        return "工作台已被更新，请刷新后重试";
      }
      return typeof reason === "string" ? `${response.status} ${reason}` : fallback;
    }
  } catch {
    return fallback;
  }
  return fallback;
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
      playability: preview.readiness?.playability,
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

  await postJson<{ session?: WorkbenchSession }>("/build-workbench/api/auth/consume-token", { token });
  removeTokenQueryParam();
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

export async function sendWorkbenchMessage(payload: {
  text: string;
  selectedReviewBlockId?: string;
  selectedPatchProposalId?: string;
  selectedMaterialIds?: string[];
}): Promise<{
  result: unknown;
  processing: WorkbenchProcessingSummary;
  pendingLaunchIntent?: WorkbenchSession["pendingLaunchIntent"];
  preview?: WorkbenchPreview;
}> {
  const response = await postJson<{
    result: unknown;
    processing?: WorkbenchProcessingSummary;
    pendingLaunchIntent?: WorkbenchSession["pendingLaunchIntent"];
    preview?: WorkbenchPreviewPayload;
  }>("/build-workbench/api/messages", payload);
  return {
    ...response,
    processing: response.processing ?? {
      accepted: true,
      workspaceChanged: Boolean(response.preview),
      changedPaths: [],
      noopReason: response.preview ? undefined : "no_workspace_change",
    },
    preview: response.preview ? await normalizePreview(response.preview) : undefined,
  };
}

export async function uploadWorkbenchMaterial(file: File): Promise<{
  material: MaterialItem;
  artifact?: unknown;
}> {
  const formData = new FormData();
  formData.set("file", file);
  return postForm<{ material: MaterialItem; artifact?: unknown }>("/build-workbench/api/materials/upload", formData);
}

export async function deselectWorkbenchMaterial(materialId: string): Promise<{
  ok: boolean;
  materialId: string;
  selectedMaterialIds: string[];
  messageAttachments: string[];
}> {
  return postJson<{
    ok: boolean;
    materialId: string;
    selectedMaterialIds: string[];
    messageAttachments: string[];
  }>(`/build-workbench/api/materials/${encodeURIComponent(materialId)}/deselect`, {});
}

export async function removeWorkbenchMaterial(materialId: string): Promise<{
  ok: boolean;
  materialId: string;
}> {
  return fetchJson<{ ok: boolean; materialId: string }>(
    `/build-workbench/api/materials/${encodeURIComponent(materialId)}`,
    {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    },
  );
}

export async function recordReviewBlockShown(
  reviewBlockId: string,
  productType?: ProductType,
): Promise<{ eventId: string; reviewBlock: ReviewBlock; readiness: Readiness }> {
  return postJson<{ eventId: string; reviewBlock: ReviewBlock; readiness: Readiness }>(
    `/build-workbench/api/review-blocks/${encodeURIComponent(reviewBlockId)}/shown`,
    { productType },
  );
}

export async function recordReviewBlockDecision(payload: {
  reviewBlockId: string;
  decision: "accepted" | "edited" | "rejected" | "delegated" | "waived";
  note?: string;
  productType?: ProductType;
}): Promise<{ eventId: string; reviewBlock: ReviewBlock; readiness: Readiness }> {
  const { reviewBlockId, decision, note, productType } = payload;
  return postJson<{ eventId: string; reviewBlock: ReviewBlock; readiness: Readiness }>(
    `/build-workbench/api/review-blocks/${encodeURIComponent(reviewBlockId)}/decision`,
    { decision, note, productType },
  );
}

export async function createPatchProposal(payload: {
  reviewBlockId: string;
  authorEditedMarkdown: string;
  productType?: ProductType;
}): Promise<{ ok: boolean; proposal: PatchProposal }> {
  return postJson<{ ok: boolean; proposal: PatchProposal }>("/build-workbench/api/patch-proposals", payload);
}

export async function applyPatchProposal(
  proposalId: string,
  productType?: ProductType,
): Promise<{ ok: boolean; proposalId: string; draftId?: string; draftVersion?: number }> {
  return postJson<{ ok: boolean; proposalId: string; draftId?: string; draftVersion?: number }>(
    `/build-workbench/api/patch-proposals/${encodeURIComponent(proposalId)}/apply`,
    { productType },
  );
}

export async function mapPatchProposalViaAi(proposalId: string): Promise<{
  result: unknown;
  processing: WorkbenchProcessingSummary;
  pendingLaunchIntent?: WorkbenchSession["pendingLaunchIntent"];
  preview?: WorkbenchPreview;
}> {
  return sendWorkbenchMessage({
    text: "请根据作者编辑内容生成结构化补丁。",
    selectedPatchProposalId: proposalId,
  });
}

export async function validatePatchProposal(
  proposalId: string,
  productType?: ProductType,
): Promise<{ ok: boolean; proposalId: string; status: string; operationCount?: number }> {
  return postJson<{ ok: boolean; proposalId: string; status: string; operationCount?: number }>(
    `/build-workbench/api/patch-proposals/${encodeURIComponent(proposalId)}/validate`,
    { productType },
  );
}

export async function rejectPatchProposal(
  proposalId: string,
  note?: string,
  productType?: ProductType,
): Promise<{ ok: boolean; proposalId: string; status: string }> {
  return postJson<{ ok: boolean; proposalId: string; status: string }>(
    `/build-workbench/api/patch-proposals/${encodeURIComponent(proposalId)}/reject`,
    { note, productType },
  );
}

export async function sealWorkbench(productType: ProductType): Promise<{
  ok: boolean;
  artifactIds?: string[];
  preview?: WorkbenchPreview;
  session?: WorkbenchSession;
  downloads?: DownloadableArtifact[];
}> {
  const response = await postJson<{
    ok: boolean;
    artifactIds?: string[];
    preview?: WorkbenchPreviewPayload;
    session?: WorkbenchSession;
    downloads?: DownloadableArtifact[];
  }>("/build-workbench/api/seal", {
    productType,
  });
  return {
    ...response,
    preview: response.preview ? await normalizePreview(response.preview) : undefined,
  };
}
