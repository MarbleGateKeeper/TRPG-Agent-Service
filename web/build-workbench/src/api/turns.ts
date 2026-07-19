import { fetchJson, postJson } from "./client.ts";
import type {
  ConversationPage,
  MaterialRef,
  MaterialWarning,
  SourceAnchor,
  TaskView,
} from "../types";

export interface SendMessagePayload {
  text: string;
  intent?: "discussion" | "change-request";
  sourceAnchors?: SourceAnchor[];
  selectedMaterialIds?: string[];
}

export async function sendWorkbenchMessage(payload: SendMessagePayload): Promise<{
  rootTurnId: string;
  acceptedAt: string;
  materialRefs?: MaterialRef[];
  materialWarnings?: MaterialWarning[];
}> {
  return postJson("/build-workbench/api/messages", {
    text: payload.text,
    ...(payload.intent ? { intent: payload.intent } : {}),
    ...(payload.sourceAnchors ? { sourceAnchors: payload.sourceAnchors } : {}),
    ...(payload.selectedMaterialIds ? { selectedMaterialIds: payload.selectedMaterialIds } : {}),
  });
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
