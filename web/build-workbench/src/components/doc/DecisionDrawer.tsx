import { Check, MessageSquareText, X } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";

import { ApiRequestError } from "../../api/client.ts";
import type { AttentionItem, ReviewUnit } from "../../types.ts";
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
  const pendingReviews = reviewUnits.filter((review) => review.effectiveStatus !== "confirmed");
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
          <div><span>作者决定</span><h2 id="decision-title">待你拍板</h2></div>
          <button type="button" aria-label="关闭待处理项" onClick={onClose}><X aria-hidden="true" size={18} /></button>
        </header>
        <div className="decision-scroll">
          {visibleAttention.map((item) => (
            <article className="decision-item" key={item.id}>
              <header><h3>{item.title}</h3><span>{item.type}</span></header>
              <p>{item.summary}</p>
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
              <header><h3>{review.title}</h3><span>{review.effectiveStatus}</span></header>
              {review.purpose && <p>{review.purpose}</p>}
              {review.effectiveStatus === "stale" && <p role="alert">内容已变化，请重新查看后确认。</p>}
              <div className="decision-actions">
                {onDiscussReview && <button type="button" disabled={disabled} onClick={() => onDiscussReview(review)}><MessageSquareText aria-hidden="true" size={16} />讨论</button>}
                <button type="button" disabled={disabled} onClick={() => void onReviewDecision(review, "accepted", crypto.randomUUID())}><Check aria-hidden="true" size={16} />接受</button>
                <button type="button" disabled={disabled} onClick={() => void onReviewDecision(review, "rejected", crypto.randomUUID())}><X aria-hidden="true" size={16} />拒绝</button>
              </div>
            </article>
          ))}
          {visibleAttention.length === 0 && pendingReviews.length === 0 && <p className="document-empty">当前没有待处理项。</p>}
          {error && <p className="document-error" role="alert">{error}</p>}
        </div>
      </section>
    </div>
  );
}

function AttentionTextForm({ item, disabled, onSubmit }: { item: AttentionItem; disabled: boolean; onSubmit: (draft: CandidateDraft) => Promise<void> }) {
  const [text, setText] = useState("");
  return (
    <form onSubmit={(event) => { event.preventDefault(); void onSubmit({ selectedOptionIds: [], customText: text.trim() }); }}>
      <textarea value={text} onChange={(event) => setText(event.target.value)} rows={4} disabled={disabled} />
      <button type="submit" disabled={disabled || !text.trim()}>{item.action === "confirm" ? "确认" : "提交回答"}</button>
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
