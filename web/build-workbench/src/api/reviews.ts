import type { PatchProposal, ProductType, Readiness, ReviewBlock } from "../types";
import { postJson } from "./client.ts";
import { sendWorkbenchMessage } from "./turns.ts";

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

export async function mapPatchProposalViaAi(proposalId: string): Promise<{ rootTurnId: string; acceptedAt: string }> {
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
