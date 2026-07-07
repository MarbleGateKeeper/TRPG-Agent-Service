import { Check, MessageSquare, Pencil, X } from "lucide-react";
import { reviewBlockLabel, statusLabel, workbenchCopy } from "../../copy.ts";
import type { ProductType, ReviewBlock, ReviewDecisionLabel } from "../../types";
import { reviewActionModel } from "./documentModel.ts";

export interface ReviewBadgeProps {
  review: ReviewBlock;
  busy?: boolean;
  readOnly?: boolean;
  onDiscuss: (review: ReviewBlock) => void;
  onDecision: (
    reviewBlockId: string,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
    productType?: ProductType,
  ) => Promise<void> | void;
}

export default function ReviewBadge({ review, busy = false, readOnly = false, onDiscuss, onDecision }: ReviewBadgeProps) {
  const disabled = busy || readOnly;
  const actionModel = reviewActionModel(review);

  return (
    <article className="review-badge">
      <header>
        <div>
          <strong>{reviewBlockLabel(review)}</strong>
          <span>{review.required ? workbenchCopy.doc.requiredReview : workbenchCopy.doc.optionalReview}</span>
        </div>
        <em>{statusLabel(review.status)}</em>
      </header>
      {actionModel.notice && <p className="review-stale-note">{actionModel.notice}</p>}
      {review.shownMarkdown && <p>{review.shownMarkdown}</p>}
      <div className="review-actions">
        <button type="button" className="secondary-button" disabled={disabled} onClick={() => onDiscuss(review)}>
          <MessageSquare aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.reviewDiscuss}</span>
        </button>
        {actionModel.stale ? (
          <button
            type="button"
            className="secondary-button"
            disabled={disabled}
            onClick={() => void onDecision(review.id, actionModel.acceptDecision, review.productType)}
          >
            <Check aria-hidden="true" size={16} />
            <span>{actionModel.acceptLabel}</span>
          </button>
        ) : (
          <>
            <button
              type="button"
              className="secondary-button"
              disabled={disabled}
              onClick={() => void onDecision(review.id, "accepted", review.productType)}
            >
              <Check aria-hidden="true" size={16} />
              <span>{actionModel.acceptLabel}</span>
            </button>
            <button
              type="button"
              className="secondary-button"
              disabled={disabled}
              onClick={() => void onDecision(review.id, "edited", review.productType)}
            >
              <Pencil aria-hidden="true" size={16} />
              <span>{workbenchCopy.doc.editedReview}</span>
            </button>
            <button
              type="button"
              className="danger-button"
              disabled={disabled}
              onClick={() => void onDecision(review.id, "rejected", review.productType)}
            >
              <X aria-hidden="true" size={16} />
              <span>{workbenchCopy.doc.rejectReview}</span>
            </button>
          </>
        )}
      </div>
    </article>
  );
}
