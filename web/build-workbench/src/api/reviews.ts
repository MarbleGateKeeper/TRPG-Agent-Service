import type { PatchProposal, ProductType, Readiness, ReviewUnit } from "../types";
import { fetchJson, postJson } from "./client.ts";
import { sendWorkbenchMessage } from "./turns.ts";

export async function fetchReviewUnits(productType?: ProductType): Promise<ReviewUnit[]> {
  const query = productType ? `?productType=${encodeURIComponent(productType)}` : "";
  const response = await fetchJson<{ reviewUnits: ReviewUnit[] }>(
    `/build-workbench/api/review-units${query}`,
  );
  return Array.isArray(response.reviewUnits) ? response.reviewUnits : [];
}

export async function recordReviewUnitDecision(payload: {
  reviewUnitId: string;
  decision: "accepted" | "rejected";
  expectedContentHash: string;
  idempotencyKey: string;
  note?: string;
}): Promise<{
  ok: boolean;
  reviewUnit: ReviewUnit;
  invalidatedNodeIds: string[];
  readiness: Readiness;
}> {
  const { reviewUnitId, ...request } = payload;
  return postJson(
    `/build-workbench/api/review-units/${encodeURIComponent(reviewUnitId)}/decision`,
    request,
  );
}

export async function recordReviewUnitShown(
  unitId: string,
  expectedContentHash: string,
): Promise<{ ok: boolean; reviewUnit: ReviewUnit }> {
  return postJson(
    `/build-workbench/api/review-units/${encodeURIComponent(unitId)}/shown`,
    { expectedContentHash },
  );
}

export async function fetchPatchProposals(): Promise<PatchProposal[]> {
  const response = await fetchJson<{ patchProposals?: PatchProposal[] }>(
    "/build-workbench/api/patch-proposals",
  );
  return Array.isArray(response.patchProposals) ? response.patchProposals : [];
}

export async function createPatchProposal(payload: {
  sourceAnchor: import("../types.ts").SourceAnchor;
  authorEditedText: string;
  expectedContentHash: string;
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

export async function mapPatchProposalViaAi(proposalId: string): Promise<{ rootTurnId: string; acceptedAt: string }> {
  return sendWorkbenchMessage({
    text: `请读取补丁建议 ${proposalId}，根据作者编辑内容重新生成并验证结构化补丁。`,
    intent: "change-request",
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
