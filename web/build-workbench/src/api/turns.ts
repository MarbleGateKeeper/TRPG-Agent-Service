import { fetchJson, postJson } from "./client.ts";
import type { AttentionRef, ConversationPage, SelectedOption, TaskView } from "../types";

export interface SendMessagePayload {
  text: string;
  selectedReviewBlockId?: string;
  selectedPatchProposalId?: string;
  selectedMaterialIds?: string[];
  selectedOption?: SelectedOption;
  attentionRef?: AttentionRef;
}

export async function sendWorkbenchMessage(payload: SendMessagePayload): Promise<{ rootTurnId: string; acceptedAt: string }> {
  return postJson("/build-workbench/api/messages", payload);
}

export async function fetchTask(rootTurnId: string): Promise<TaskView> {
  return fetchJson(`/build-workbench/api/turns/${encodeURIComponent(rootTurnId)}`);
}

export async function pauseWorkbenchTask(rootTurnId: string): Promise<{ rootTurnId: string; status: "pausing" }> {
  return postJson(`/build-workbench/api/turns/${encodeURIComponent(rootTurnId)}/pause`, {});
}

export function normalizeConversationPage(payload: unknown): ConversationPage {
  const body = (payload ?? {}) as Partial<ConversationPage>;
  return {
    entries: Array.isArray(body.entries) ? body.entries : [],
    hasMore: body.hasMore === true,
    activeTask: body.activeTask ?? null,
  };
}
