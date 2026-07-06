import type { ConversationPage } from "../types";
import { consumeOwnerTokenFromUrl, fetchJson } from "./client.ts";
import { normalizeConversationPage } from "./turns.ts";

export async function fetchConversation(params: { before?: string; limit?: number } = {}): Promise<ConversationPage> {
  await consumeOwnerTokenFromUrl();
  const query = new URLSearchParams();
  if (params.before) {
    query.set("before", params.before);
  }
  if (typeof params.limit === "number") {
    query.set("limit", String(params.limit));
  }
  const suffix = query.toString();
  const payload = await fetchJson(`/build-workbench/api/conversation${suffix ? `?${suffix}` : ""}`);
  return normalizeConversationPage(payload);
}
