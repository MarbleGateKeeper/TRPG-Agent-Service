import { workbenchCopy } from "../../copy.ts";
import type { ConversationEntry } from "../../types.ts";

export interface WithheldContinueChip {
  label: string;
  message: string;
}

export function withheldContinueChip(entry: ConversationEntry): WithheldContinueChip | null {
  if (entry.role !== "assistant") {
    return null;
  }
  if (entry.processing?.workspaceChanged !== false) {
    return null;
  }
  if (!entry.texts.some((text) => text.includes(workbenchCopy.chat.withheldPlaceholder))) {
    return null;
  }
  return {
    label: workbenchCopy.chat.withheldContinueLabel,
    message: workbenchCopy.chat.withheldContinueMessage,
  };
}
