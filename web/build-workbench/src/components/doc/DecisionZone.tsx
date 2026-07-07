import { HelpCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { workbenchCopy } from "../../copy.ts";
import type { ContentBlock, ProductType, ReviewBlock, ReviewDecisionLabel, SelectedOption, WorkbenchPreview } from "../../types";
import {
  candidatePickState,
  decisionItemsFromPreview,
  selectedOptionFromCandidate,
  type CandidateDecisionItem,
  type OpenQuestionsDecisionItem,
  type PickedCandidate,
  type ReviewDecisionItem,
} from "./decisionModel.ts";
import { fieldBlocksFromContent } from "./documentModel.ts";
import ReviewBadge from "./ReviewBadge.tsx";

export interface DecisionZoneProps {
  preview: WorkbenchPreview;
  busy?: boolean;
  readOnly?: boolean;
  onPickCandidate: (label: string, selectedOption: SelectedOption) => void;
  onDiscussSection: (block: ContentBlock) => void;
  onDiscussReview: (review: ReviewBlock) => void;
  onAnswerOpenQuestions: (block: ContentBlock) => void;
  onDecision: (
    reviewBlockId: string,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
    productType?: ProductType,
  ) => Promise<void> | void;
}

export default function DecisionZone({
  preview,
  busy = false,
  readOnly = false,
  onPickCandidate,
  onDiscussSection,
  onDiscussReview,
  onAnswerOpenQuestions,
  onDecision,
}: DecisionZoneProps) {
  const items = decisionItemsFromPreview(preview);
  const [pickedCandidate, setPickedCandidate] = useState<PickedCandidate | null>(null);

  useEffect(() => {
    if (pickedCandidate && !preview.contentBlocks.some((block) => block.id === pickedCandidate.sectionId)) {
      setPickedCandidate(null);
    }
  }, [pickedCandidate, preview.contentBlocks]);

  if (items.length === 0) {
    return null;
  }

  return (
    <section className="decision-zone" aria-label={workbenchCopy.doc.decisionZoneTitle}>
      <details open>
        <summary>
          <span>{workbenchCopy.doc.decisionZoneTitle}</span>
          <em>{workbenchCopy.doc.decisionZoneCount(items.length)}</em>
        </summary>
        <div className="decision-zone-list">
          {items.map((item) => {
            if (item.kind === "candidate-section") {
              return (
                <CandidateDecision
                  key={item.id}
                  item={item}
                  preview={preview}
                  busy={busy}
                  readOnly={readOnly}
                  pickedCandidate={pickedCandidate}
                  onPick={(label, selectedOption) => {
                    setPickedCandidate({ sectionId: item.block.id, label });
                    onPickCandidate(label, selectedOption);
                  }}
                  onDiscussSection={onDiscussSection}
                />
              );
            }
            if (item.kind === "review") {
              return (
                <ReviewDecision
                  key={item.id}
                  item={item}
                  busy={busy}
                  readOnly={readOnly}
                  onDiscussReview={onDiscussReview}
                  onDecision={onDecision}
                />
              );
            }
            return (
              <OpenQuestionsDecision
                key={item.id}
                item={item}
                busy={busy}
                readOnly={readOnly}
                onAnswerOpenQuestions={onAnswerOpenQuestions}
              />
            );
          })}
        </div>
      </details>
    </section>
  );
}

function CandidateDecision({
  item,
  preview,
  busy,
  readOnly,
  pickedCandidate,
  onPick,
  onDiscussSection,
}: {
  item: CandidateDecisionItem;
  preview: WorkbenchPreview;
  busy: boolean;
  readOnly: boolean;
  pickedCandidate: PickedCandidate | null;
  onPick: (label: string, selectedOption: SelectedOption) => void;
  onDiscussSection: (block: ContentBlock) => void;
}) {
  const disabled = busy || readOnly;
  return (
    <article className="decision-item decision-candidates">
      <header>
        <strong>{item.title}</strong>
        <span>{workbenchCopy.doc.decisionCandidateHint}</span>
      </header>
      <div className="candidate-zone">
        {item.candidates.map((candidate) => {
          const buttonState = candidatePickState(preview, item.block, candidate.label, pickedCandidate);
          return (
            <article className="candidate-card" key={candidate.id ?? candidate.label}>
              <h3>{candidate.label}</h3>
              {candidate.pitch?.split(/\n{2,}/).map((paragraph) => (
                <p className="candidate-pitch" key={paragraph}>{paragraph}</p>
              ))}
              {candidate.fields.map((field, index) => (
                <section className="section-field" key={`${field.label}-${index}`}>
                  <h3>{field.label}</h3>
                  <p>{field.text}</p>
                </section>
              ))}
              <div className="candidate-actions">
                <button
                  type="button"
                  className="secondary-button"
                  disabled={disabled || buttonState.disabled}
                  onClick={() => onPick(candidate.label, selectedOptionFromCandidate(item.block, candidate))}
                >
                  {buttonState.label}
                </button>
                <button
                  type="button"
                  className="secondary-button"
                  disabled={disabled}
                  onClick={() => onDiscussSection(item.block)}
                >
                  {workbenchCopy.doc.reviewDiscuss}
                </button>
              </div>
            </article>
          );
        })}
      </div>
    </article>
  );
}

function ReviewDecision({
  item,
  busy,
  readOnly,
  onDiscussReview,
  onDecision,
}: {
  item: ReviewDecisionItem;
  busy: boolean;
  readOnly: boolean;
  onDiscussReview: (review: ReviewBlock) => void;
  onDecision: DecisionZoneProps["onDecision"];
}) {
  return (
    <div className="decision-item">
      <ReviewBadge
        review={item.review}
        busy={busy}
        readOnly={readOnly}
        onDiscuss={onDiscussReview}
        onDecision={onDecision}
      />
    </div>
  );
}

function OpenQuestionsDecision({
  item,
  busy,
  readOnly,
  onAnswerOpenQuestions,
}: {
  item: OpenQuestionsDecisionItem;
  busy: boolean;
  readOnly: boolean;
  onAnswerOpenQuestions: (block: ContentBlock) => void;
}) {
  const { authorText, fields } = fieldBlocksFromContent(item.block.content);
  return (
    <article className="decision-item decision-open-questions">
      <header>
        <strong>{item.title}</strong>
        <span>{workbenchCopy.doc.decisionOpenQuestionsHint}</span>
      </header>
      {authorText ? <p>{authorText}</p> : fields.map((field) => <p key={field.label}>{field.text}</p>)}
      <button
        type="button"
        className="secondary-button"
        disabled={busy || readOnly}
        onClick={() => onAnswerOpenQuestions(item.block)}
      >
        <HelpCircle aria-hidden="true" size={16} />
        <span>{workbenchCopy.doc.answerOpenQuestions}</span>
      </button>
    </article>
  );
}
