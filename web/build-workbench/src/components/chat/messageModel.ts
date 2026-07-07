import { workbenchCopy } from "../../copy.ts";
import type { AuthorOption, ConversationEntry, SelectedOption } from "../../types.ts";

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

export function selectedOptionFromAuthorOption(
  option: Pick<AuthorOption, "id" | "label">,
  sourceTurnId: string,
): SelectedOption {
  return {
    sourceTurnId,
    optionId: option.id,
    label: option.label,
  };
}
