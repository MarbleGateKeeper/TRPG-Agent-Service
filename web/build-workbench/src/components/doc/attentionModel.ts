import type {
  AttentionItem,
  AttentionOption,
  AttentionRef,
  ReviewDecisionLabel,
  SelectedOption,
} from "../../types.ts";

export interface AttentionSubmission {
  text: string;
  selectedOption?: SelectedOption;
  attentionRef: AttentionRef;
}

export interface AttentionDiscussion {
  attentionRef: AttentionRef;
  title: string;
}

export interface AttentionReviewAction {
  reviewBlockId: string;
  decision: ReviewDecisionLabel;
  attentionRef: AttentionRef;
}

export interface PendingAttentionValue {
  attentionRef: AttentionRef;
  title: string;
}

export function attentionSubmission(item: AttentionItem, option?: AttentionOption): AttentionSubmission {
  if (item.type === "choice") {
    if (!option) {
      throw new Error("choice attention requires an option");
    }
    return {
      text: `Use ${option.label}.`,
      selectedOption: option.selectedOption,
      attentionRef: item.sourceRef,
    };
  }
  if (item.type === "confirmation") {
    return {
      text: `我确认《${item.title}》按当前默认执行。`,
      attentionRef: item.sourceRef,
    };
  }
  throw new Error(`${item.type} attention requires a composer or review action`);
}

export function attentionDiscussion(item: AttentionItem): AttentionDiscussion {
  return {
    attentionRef: item.sourceRef,
    title: item.title,
  };
}

export function attentionReviewAction(
  item: AttentionItem,
  decision: ReviewDecisionLabel,
): AttentionReviewAction {
  if (item.type !== "review") {
    throw new Error("attention review action requires a review item");
  }
  return {
    reviewBlockId: item.sourceRef.sourceId,
    decision,
    attentionRef: item.sourceRef,
  };
}

export function attentionRefForRequest(
  explicit: AttentionRef | undefined,
  pending: PendingAttentionValue | null,
): AttentionRef | undefined {
  return explicit ?? pending?.attentionRef;
}

export function pendingAttentionAfterAccepted<T extends PendingAttentionValue>(
  pending: T | null,
  accepted: AttentionRef | undefined,
): T | null {
  if (pending?.attentionRef.id === accepted?.id) {
    return null;
  }
  return pending;
}
