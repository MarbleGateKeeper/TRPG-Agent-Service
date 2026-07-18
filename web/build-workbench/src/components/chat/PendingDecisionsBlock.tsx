import { useState } from "react";

import { attentionTypeLabel, workbenchCopy } from "../../copy.ts";
import { answeredKey } from "../../state/answeredAttention.ts";
import type { AttentionItem } from "../../types.ts";
import AttentionTextForm from "../decisions/AttentionTextForm.tsx";
import CandidateForm, { type CandidateDraft } from "../decisions/CandidateForm.tsx";
import { isAttentionChanged } from "../decisions/attentionConflict.ts";

export interface PendingDecisionsBlockProps {
  attentionItems: AttentionItem[];
  answeredAttention: ReadonlySet<string>;
  busy?: boolean;
  readOnly?: boolean;
  onAnswer: (
    attentionId: string,
    request: { selectedOptionIds: string[]; customText?: string; expectedSourceHash: string },
  ) => Promise<unknown>;
  onRefreshAttention: () => Promise<unknown>;
}

export default function PendingDecisionsBlock({
  attentionItems,
  answeredAttention,
  busy = false,
  readOnly = false,
  onAnswer,
  onRefreshAttention,
}: PendingDecisionsBlockProps) {
  const [conflicts, setConflicts] = useState<Record<string, CandidateDraft>>({});
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");

  if (readOnly) return null;
  const visibleAttention = attentionItems.filter(
    (item) => item.type !== "review" && !answeredAttention.has(answeredKey(item.id, item.sourceHash)),
  );
  if (visibleAttention.length === 0) return null;

  async function submit(item: AttentionItem, draft: CandidateDraft) {
    setError("");
    setStatus("");
    try {
      await onAnswer(item.id, {
        selectedOptionIds: draft.selectedOptionIds,
        ...(draft.customText ? { customText: draft.customText } : {}),
        expectedSourceHash: item.sourceHash,
      });
      setConflicts((current) => {
        const { [item.id]: _removed, ...rest } = current;
        return rest;
      });
      setStatus(workbenchCopy.chat.decisionSubmitted);
    } catch (reason) {
      if (await isAttentionChanged(reason)) {
        setConflicts((current) => ({ ...current, [item.id]: draft }));
        try {
          await onRefreshAttention();
        } catch {
          // Refresh failure does not block conflict recovery; the next refresh reconciles items.
        }
        return;
      }
      setError(reason instanceof Error ? reason.message : String(reason ?? ""));
    }
  }

  return (
    <section className="pending-decisions" aria-labelledby="pending-decisions-title">
      <h2 id="pending-decisions-title">{workbenchCopy.chat.pendingDecisionsTitle}</h2>
      <div className="pending-decision-list">
        {visibleAttention.map((item) => (
          <article className="decision-item" key={item.id}>
            <header>
              <h3>{item.title}</h3>
              <span className="decision-kind">{attentionTypeLabel(item.type)}</span>
            </header>
            {item.summary && <p>{item.summary}</p>}
            {item.candidateSet ? (
              <CandidateForm
                key={`${item.id}:${item.sourceHash}:${Boolean(conflicts[item.id])}`}
                item={item}
                disabled={busy}
                conflictDraft={conflicts[item.id]}
                onSubmit={(draft) => submit(item, draft)}
              />
            ) : (
              <AttentionTextForm
                key={`${item.id}:${item.sourceHash}:${Boolean(conflicts[item.id])}`}
                item={item}
                disabled={busy}
                conflictDraft={conflicts[item.id]}
                onSubmit={(draft) => submit(item, draft)}
              />
            )}
          </article>
        ))}
      </div>
      {status && <p className="sr-only" aria-live="polite">{status}</p>}
      {error && <p className="document-error" role="alert">{error}</p>}
    </section>
  );
}
