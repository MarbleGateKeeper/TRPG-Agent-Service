import type { AttentionItem } from "../types.ts";
import { fetchJson, postJson } from "./client.ts";

export interface AttentionAnswerRequest {
  selectedOptionIds: string[];
  customText?: string;
  expectedSourceHash: string;
}

export async function fetchAttentionItems(): Promise<AttentionItem[]> {
  const response = await fetchJson<{ items: AttentionItem[] }>("/build-workbench/api/attention");
  return Array.isArray(response.items) ? response.items : [];
}

export async function answerAttention(
  attentionId: string,
  payload: AttentionAnswerRequest,
): Promise<{ rootTurnId: string; acceptedAt: string }> {
  return postJson(
    `/build-workbench/api/attention/${encodeURIComponent(attentionId)}/answer`,
    payload,
  );
}
