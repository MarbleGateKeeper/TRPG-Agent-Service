import { Check, MessageSquare, X } from "lucide-react";

import { statusLabel, workbenchCopy } from "../../copy.ts";
import type { ReviewUnit } from "../../types.ts";

export interface ReviewBadgeProps {
  review: ReviewUnit;
  busy?: boolean;
  readOnly?: boolean;
  onDiscuss: (review: ReviewUnit) => void;
  onDecision: (review: ReviewUnit, decision: "accepted" | "rejected") => Promise<void> | void;
}

export default function ReviewBadge({
  review,
  busy = false,
  readOnly = false,
  onDiscuss,
  onDecision,
}: ReviewBadgeProps) {
  const disabled = busy || readOnly;
  const stale = review.effectiveStatus === "stale";
  return (
    <article className="review-badge">
      <header>
        <div>
          <strong>{review.title}</strong>
          <span>
            {review.blockingLevel === "required"
              ? workbenchCopy.doc.requiredReview
              : workbenchCopy.doc.optionalReview}
          </span>
        </div>
        <em>{statusLabel(review.effectiveStatus)}</em>
      </header>
      {stale && <p className="review-stale-note">{workbenchCopy.doc.staleReviewNotice}</p>}
      <div className="review-actions">
        <button
          type="button"
          className="secondary-button"
          disabled={disabled}
          onClick={() => onDiscuss(review)}
        >
          <MessageSquare aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.reviewDiscuss}</span>
        </button>
        <button
          type="button"
          className="secondary-button"
          disabled={disabled}
          onClick={() => void onDecision(review, "accepted")}
        >
          <Check aria-hidden="true" size={16} />
          <span>{stale ? workbenchCopy.doc.reconfirmReview : workbenchCopy.doc.acceptReview}</span>
        </button>
        <button
          type="button"
          className="danger-button"
          disabled={disabled}
          onClick={() => void onDecision(review, "rejected")}
        >
          <X aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.rejectReview}</span>
        </button>
      </div>
    </article>
  );
}
