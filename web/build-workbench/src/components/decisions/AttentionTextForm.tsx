import { useState } from "react";

import { workbenchCopy } from "../../copy.ts";
import type { AttentionItem } from "../../types.ts";
import type { CandidateDraft } from "./CandidateForm.tsx";

export interface AttentionTextFormProps {
  item: AttentionItem;
  disabled: boolean;
  conflictDraft?: CandidateDraft | null;
  onSubmit: (draft: CandidateDraft) => Promise<void> | void;
}

export default function AttentionTextForm({
  item,
  disabled,
  conflictDraft,
  onSubmit,
}: AttentionTextFormProps) {
  const [text, setText] = useState(() => conflictDraft?.customText ?? "");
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
      {conflictDraft && <p className="candidate-conflict" role="alert">{workbenchCopy.decision.candidateConflict}</p>}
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
