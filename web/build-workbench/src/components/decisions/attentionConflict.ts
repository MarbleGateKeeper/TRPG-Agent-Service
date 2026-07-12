import { ApiRequestError } from "../../api/client.ts";

export async function isAttentionChanged(reason: unknown): Promise<boolean> {
  if (!(reason instanceof ApiRequestError) || reason.response.status !== 409) return false;
  try {
    const body = await reason.response.clone().json();
    return body?.detail?.reason === "attention_changed";
  } catch {
    return reason.message.includes("attention_changed");
  }
}
