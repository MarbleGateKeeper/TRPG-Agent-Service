import { Check, HelpCircle, MessageSquare, Pencil, X } from "lucide-react";
import { workbenchCopy } from "../../copy.ts";
import type { AttentionItem, ReviewDecisionLabel } from "../../types.ts";
import {
  attentionSubmission,
  type AttentionSubmission,
} from "./attentionModel.ts";

export interface AttentionZoneProps {
  items: AttentionItem[];
  busy: boolean;
  readOnly: boolean;
  onSubmit: (submission: AttentionSubmission) => void;
  onDiscuss: (item: AttentionItem) => void;
  onReview: (
    item: AttentionItem,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
  ) => void;
}

export default function AttentionZone({
  items,
  busy,
  readOnly,
  onSubmit,
  onDiscuss,
  onReview,
}: AttentionZoneProps) {
  if (items.length === 0) {
    return null;
  }
  const disabled = busy || readOnly;

  return (
    <section className="attention-zone" aria-label={workbenchCopy.doc.attentionZoneTitle}>
      <details open>
        <summary>
          <span>{workbenchCopy.doc.attentionZoneTitle}</span>
          <em>{workbenchCopy.doc.attentionZoneCount(items.length)}</em>
        </summary>
        <div className="attention-list">
          {items.map((item) => (
            <article className={`attention-item is-${item.type}`} key={item.id}>
              <header>
                <span>{typeLabel(item)}</span>
                <h3>{item.title}</h3>
              </header>
              {item.summary && <p>{item.summary}</p>}
              <AttentionActions
                item={item}
                disabled={disabled}
                onSubmit={onSubmit}
                onDiscuss={onDiscuss}
                onReview={onReview}
              />
            </article>
          ))}
        </div>
      </details>
    </section>
  );
}

function AttentionActions({
  item,
  disabled,
  onSubmit,
  onDiscuss,
  onReview,
}: {
  item: AttentionItem;
  disabled: boolean;
  onSubmit: AttentionZoneProps["onSubmit"];
  onDiscuss: AttentionZoneProps["onDiscuss"];
  onReview: AttentionZoneProps["onReview"];
}) {
  if (item.type === "choice") {
    return (
      <div className="attention-actions">
        {(item.options ?? []).map((option) => (
          <button
            type="button"
            className="secondary-button attention-option"
            key={option.id}
            disabled={disabled}
            title={option.summary}
            onClick={() => onSubmit(attentionSubmission(item, option))}
          >
            <Check aria-hidden="true" size={15} />
            <span>{option.label}</span>
          </button>
        ))}
        <DiscussButton disabled={disabled} onClick={() => onDiscuss(item)} />
      </div>
    );
  }
  if (item.type === "question") {
    return (
      <div className="attention-actions">
        <button type="button" className="secondary-button" disabled={disabled} onClick={() => onDiscuss(item)}>
          <HelpCircle aria-hidden="true" size={15} />
          <span>{workbenchCopy.doc.attentionAnswer}</span>
        </button>
      </div>
    );
  }
  if (item.type === "confirmation") {
    return (
      <div className="attention-actions">
        <button
          type="button"
          className="secondary-button"
          disabled={disabled}
          onClick={() => onSubmit(attentionSubmission(item))}
        >
          <Check aria-hidden="true" size={15} />
          <span>{workbenchCopy.doc.attentionConfirm}</span>
        </button>
        <DiscussButton disabled={disabled} onClick={() => onDiscuss(item)} />
      </div>
    );
  }
  return (
    <div className="attention-actions">
      <button type="button" className="secondary-button" disabled={disabled} onClick={() => onReview(item, "accepted")}>
        <Check aria-hidden="true" size={15} />
        <span>{workbenchCopy.doc.acceptReview}</span>
      </button>
      <button type="button" className="secondary-button" disabled={disabled} onClick={() => onReview(item, "edited")}>
        <Pencil aria-hidden="true" size={15} />
        <span>{workbenchCopy.doc.editedReview}</span>
      </button>
      <button type="button" className="danger-button" disabled={disabled} onClick={() => onReview(item, "rejected")}>
        <X aria-hidden="true" size={15} />
        <span>{workbenchCopy.doc.rejectReview}</span>
      </button>
      <DiscussButton disabled={disabled} onClick={() => onDiscuss(item)} />
    </div>
  );
}

function DiscussButton({ disabled, onClick }: { disabled: boolean; onClick: () => void }) {
  return (
    <button type="button" className="secondary-button" disabled={disabled} onClick={onClick}>
      <MessageSquare aria-hidden="true" size={15} />
      <span>{workbenchCopy.doc.attentionDiscuss}</span>
    </button>
  );
}

function typeLabel(item: AttentionItem): string {
  return {
    choice: workbenchCopy.doc.attentionTypeChoice,
    question: workbenchCopy.doc.attentionTypeQuestion,
    confirmation: workbenchCopy.doc.attentionTypeConfirmation,
    review: workbenchCopy.doc.attentionTypeReview,
  }[item.type];
}
