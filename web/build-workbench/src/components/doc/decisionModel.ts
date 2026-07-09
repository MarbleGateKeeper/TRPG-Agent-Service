import { workbenchCopy } from "../../copy.ts";
import type { ContentBlock, DecisionAgendaProjection, ReviewBlock, SelectedOption, WorkbenchPreview } from "../../types";
import {
  candidateEntriesFromBlock,
  isPendingReview,
  sectionDisplayTitleFromBlock,
  type CandidateEntry,
} from "./documentModel.ts";

export interface CandidateDecisionItem {
  kind: "candidate-section";
  id: string;
  title: string;
  block: ContentBlock;
  candidates: CandidateEntry[];
}

export interface ReviewDecisionItem {
  kind: "review";
  id: string;
  title: string;
  review: ReviewBlock;
}

export interface OpenQuestionsDecisionItem {
  kind: "open-questions";
  id: string;
  title: string;
  block: ContentBlock;
}

export interface AgendaProposedItem {
  kind: string;
  title: string;
  summary: string;
}

export type DecisionItem = CandidateDecisionItem | ReviewDecisionItem | OpenQuestionsDecisionItem;

export interface PickedCandidate {
  sectionId: string;
  label: string;
}

export interface CandidateButtonState {
  disabled: boolean;
  label: string;
  picked: boolean;
}

export function decisionItemsFromPreview(preview: WorkbenchPreview): DecisionItem[] {
  const items: DecisionItem[] = [];

  for (const block of preview.contentBlocks) {
    const candidates = candidateEntriesFromBlock(block);
    if (candidates) {
      items.push({
        kind: "candidate-section",
        id: `candidate:${block.id}`,
        title: sectionDisplayTitleFromBlock(block),
        block,
        candidates,
      });
    }
  }

  for (const review of preview.ledgers.reviewBlocks) {
    if (review.required && isPendingReview(review)) {
      items.push({
        kind: "review",
        id: `review:${review.id}`,
        title: review.title,
        review,
      });
    }
  }

  for (const block of preview.contentBlocks) {
    if (block.section === "openQuestions") {
      items.push({
        kind: "open-questions",
        id: `open-questions:${block.id}`,
        title: sectionDisplayTitleFromBlock(block),
        block,
      });
    }
  }

  return items;
}

export function candidatePickState(
  preview: Pick<WorkbenchPreview, "contentBlocks">,
  block: Pick<ContentBlock, "id"> | undefined,
  label: string,
  picked: PickedCandidate | null | undefined,
): CandidateButtonState {
  const sectionStillExists = Boolean(block && preview.contentBlocks.some((candidateBlock) => candidateBlock.id === block.id));
  const isPicked = Boolean(sectionStillExists && block && picked?.sectionId === block.id && picked.label === label);
  return isPicked
    ? { disabled: true, label: workbenchCopy.doc.candidatePickedPending, picked: true }
    : { disabled: false, label: workbenchCopy.doc.pickCandidate, picked: false };
}

export function selectedOptionFromCandidate(
  block: Pick<ContentBlock, "id">,
  candidate: Pick<CandidateEntry, "id" | "label">,
): SelectedOption {
  return {
    sourceTurnId: block.id,
    optionId: candidate.id ?? candidate.label,
    label: candidate.label,
  };
}

export function agendaProposedItems(projection: DecisionAgendaProjection | null | undefined): AgendaProposedItem[] {
  if (!projection) {
    return [];
  }
  return projection.stages.flatMap((stage) =>
    stage.items
      .filter((item) => item.status === "proposed")
      .map((item) => ({
        kind: item.kind,
        title: item.title,
        summary: item.summary ?? "",
      })),
  );
}

export function agendaConfirmOption(item: Pick<AgendaProposedItem, "kind" | "title">): SelectedOption {
  const anchor = `agenda:${item.kind}`;
  return {
    sourceTurnId: anchor,
    optionId: anchor,
    label: workbenchCopy.doc.agendaConfirmMessage(item.title),
  };
}
