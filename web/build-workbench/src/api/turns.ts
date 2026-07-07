import { fetchJson, postJson } from "./client.ts";
import type { ConversationPage, SelectedOption, TurnView } from "../types";

export interface SendMessagePayload {
  text: string;
  selectedReviewBlockId?: string;
  selectedPatchProposalId?: string;
  selectedMaterialIds?: string[];
  selectedOption?: SelectedOption;
}

export async function sendWorkbenchMessage(payload: SendMessagePayload): Promise<{ turnId: string; acceptedAt: string }> {
  return postJson("/build-workbench/api/messages", payload);
}

export async function fetchTurn(turnId: string): Promise<TurnView> {
  return fetchJson(`/build-workbench/api/turns/${encodeURIComponent(turnId)}`);
}

export function normalizeConversationPage(payload: unknown): ConversationPage {
  const body = (payload ?? {}) as Partial<ConversationPage>;
  return {
    entries: Array.isArray(body.entries) ? body.entries : [],
    hasMore: body.hasMore === true,
    activeTurn: body.activeTurn ?? null,
  };
}
