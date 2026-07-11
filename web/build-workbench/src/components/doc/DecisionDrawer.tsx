import { BookOpen, Check, MessageSquareText, X } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";

import { ApiRequestError } from "../../api/client.ts";
import {
  attentionTypeLabel,
  purposeLabel,
  reviewStatusLabel,
  workbenchCopy,
} from "../../copy.ts";
import type { AttentionItem, ProductType, ReviewUnit } from "../../types.ts";
import CandidateForm, { type CandidateDraft } from "./CandidateForm.tsx";

export interface DecisionDrawerProps {
  open: boolean;
  openerRef: RefObject<HTMLButtonElement | null>;
  attentionItems: AttentionItem[];
  reviewUnits: ReviewUnit[];
  busy?: boolean;
  readOnly?: boolean;
  onClose: () => void;
  onAnswer: (
    attentionId: string,
    request: { selectedOptionIds: string[]; customText?: string; expectedSourceHash: string },
  ) => Promise<unknown>;
  onRefreshAttention: () => Promise<unknown>;
  onReviewDecision: (
    review: ReviewUnit,
    decision: "accepted" | "rejected",
    idempotencyKey: string,
  ) => Promise<void> | void;
  onDiscussReview?: (review: ReviewUnit) => void;
  onJumpToNode?: (productType: ProductType, nodeId: string) => void;
}

export default function DecisionDrawer({
  open,
  openerRef,
  attentionItems,
  reviewUnits,
  busy = false,
  readOnly = false,
  onClose,
  onAnswer,
  onRefreshAttention,
  onReviewDecision,
  onDiscussReview,
  onJumpToNode,
}: DecisionDrawerProps) {
  const dialogRef = useRef<HTMLElement | null>(null);
  const [conflicts, setConflicts] = useState<Record<string, CandidateDraft>>({});
  const [resolvedAttention, setResolvedAttention] = useState<Set<string>>(() => new Set());
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    const dialog = dialogRef.current;
    const focusable = dialog?.querySelectorAll<HTMLElement>(
      "button:not([disabled]), input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])",
    );
    focusable?.[0]?.focus();
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== "Tab" || !focusable?.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      openerRef.current?.focus();
    };
  }, [onClose, open, openerRef]);

  if (!open) return null;
  const pendingReviews = reviewUnits.filter(
    (review) => review.blockingLevel === "required" && review.effectiveStatus !== "confirmed",
  );
  const visibleAttention = attentionItems.filter(
    (item) => item.type !== "review" && !resolvedAttention.has(item.id),
  );
  const disabled = busy || readOnly;

  async function submitCandidate(item: AttentionItem, draft: CandidateDraft) {
    setError("");
    try {
      await onAnswer(item.id, {
        selectedOptionIds: draft.selectedOptionIds,
        ...(draft.customText ? { customText: draft.customText } : {}),
        expectedSourceHash: item.sourceHash,
      });
      setResolvedAttention((current) => new Set(current).add(item.id));
      setConflicts((current) => {
        const { [item.id]: _removed, ...rest } = current;
        return rest;
      });
    } catch (reason) {
      if (await isAttentionChanged(reason)) {
        setConflicts((current) => ({ ...current, [item.id]: draft }));
        await onRefreshAttention();
        return;
      }
      setError(reason instanceof Error ? reason.message : String(reason ?? ""));
    }
  }

  return (
    <div className="decision-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <section ref={dialogRef} className="decision-drawer decision-sheet" role="dialog" aria-modal="true" aria-labelledby="decision-title">
        <header>
          <div><span>{workbenchCopy.decision.eyebrow}</span><h2 id="decision-title">{workbenchCopy.decision.title}</h2></div>
          <button type="button" aria-label={workbenchCopy.decision.close} onClick={onClose}><X aria-hidden="true" size={18} /></button>
        </header>
        <div className="decision-scroll">
          {visibleAttention.map((item) => (
            <article className="decision-item" key={item.id}>
              <header><h3>{item.title}</h3><span className="decision-kind">{attentionTypeLabel(item.type)}</span></header>
              {item.summary && <p>{item.summary}</p>}
              {item.candidateSet ? (
                <CandidateForm
                  key={`${item.id}:${Boolean(conflicts[item.id])}`}
                  item={item}
                  disabled={disabled}
                  conflictDraft={conflicts[item.id]}
                  onSubmit={(draft) => submitCandidate(item, draft)}
                />
              ) : (
                <AttentionTextForm item={item} disabled={disabled} onSubmit={(draft) => submitCandidate(item, draft)} />
              )}
            </article>
          ))}
          {pendingReviews.map((review) => (
            <article className={`decision-item review-${review.effectiveStatus}`} key={review.id}>
              <header>
                <h3>{review.title}</h3>
                <span className="decision-kind">{purposeLabel(review.purpose)}</span>
                <span className={`decision-status is-${review.effectiveStatus}`}>
                  {reviewStatusLabel(review.effectiveStatus)}
                </span>
              </header>
              {review.excerpt && <p className="decision-excerpt">{review.excerpt}</p>}
              {review.effectiveStatus === "stale" && <p role="alert">{workbenchCopy.decision.staleNotice}</p>}
              <div className="decision-actions">
                {review.nodeId && onJumpToNode && (
                  <button type="button" onClick={() => onJumpToNode(review.productType, review.nodeId!)}>
                    <BookOpen aria-hidden="true" size={16} />{workbenchCopy.decision.viewSource}
                  </button>
                )}
                {onDiscussReview && <button type="button" disabled={disabled} onClick={() => onDiscussReview(review)}><MessageSquareText aria-hidden="true" size={16} />{workbenchCopy.decision.discuss}</button>}
                <button type="button" disabled={disabled} onClick={() => void onReviewDecision(review, "accepted", crypto.randomUUID())}><Check aria-hidden="true" size={16} />{workbenchCopy.decision.accept}</button>
                <button type="button" disabled={disabled} onClick={() => void onReviewDecision(review, "rejected", crypto.randomUUID())}><X aria-hidden="true" size={16} />{workbenchCopy.decision.reject}</button>
              </div>
            </article>
          ))}
          {visibleAttention.length === 0 && pendingReviews.length === 0 && <p className="document-empty">{workbenchCopy.decision.empty}</p>}
          {error && <p className="document-error" role="alert">{error}</p>}
        </div>
      </section>
    </div>
  );
}

function AttentionTextForm({ item, disabled, onSubmit }: { item: AttentionItem; disabled: boolean; onSubmit: (draft: CandidateDraft) => Promise<void> }) {
  const [text, setText] = useState("");
  const isConfirmation = item.action === "confirm";
  return (
    <form onSubmit={(event) => { event.preventDefault(); void onSubmit({ selectedOptionIds: [], customText: text.trim() }); }}>
      <textarea
        value={text}
        onChange={(event) => setText(event.target.value)}
        rows={4}
        disabled={disabled}
        placeholder={isConfirmation ? workbenchCopy.decision.confirmPlaceholder : undefined}
      />
      <button type="submit" disabled={disabled || (!isConfirmation && !text.trim())}>
        {isConfirmation
          ? text.trim()
            ? workbenchCopy.decision.confirm
            : workbenchCopy.decision.confirmDefault
          : workbenchCopy.decision.submitAnswer}
      </button>
    </form>
  );
}

async function isAttentionChanged(reason: unknown): Promise<boolean> {
  if (!(reason instanceof ApiRequestError) || reason.response.status !== 409) return false;
  try {
    const body = await reason.response.clone().json();
    return body?.detail?.reason === "attention_changed";
  } catch {
    return reason.message.includes("attention_changed");
  }
}
