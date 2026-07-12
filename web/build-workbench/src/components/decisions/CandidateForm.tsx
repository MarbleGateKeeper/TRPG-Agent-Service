import { useState } from "react";

import { workbenchCopy } from "../../copy.ts";
import type { AttentionItem, CandidateSet } from "../../types.ts";
import { candidateSelectionState } from "../doc/candidateModel.ts";

export { candidateSelectionState } from "../doc/candidateModel.ts";

export interface CandidateDraft {
  selectedOptionIds: string[];
  customText: string;
}

export interface CandidateFormProps {
  item: AttentionItem;
  disabled?: boolean;
  conflictDraft?: CandidateDraft | null;
  onSubmit: (draft: CandidateDraft) => Promise<void> | void;
}

export default function CandidateForm({ item, disabled = false, conflictDraft, onSubmit }: CandidateFormProps) {
  const set = item.candidateSet;
  const [selectedIds, setSelectedIds] = useState<string[]>(() => conflictDraft?.selectedOptionIds ?? []);
  const [customText, setCustomText] = useState(() => conflictDraft?.customText ?? "");
  const [submitting, setSubmitting] = useState(false);
  if (!set) return null;
  const candidateSet = set;
  const inputType = candidateSet.selection.mode === "single" ? "radio" : "checkbox";
  const selection = candidateSelectionState(candidateSet, selectedIds, customText);

  function toggle(id: string, checked: boolean) {
    if (candidateSet.selection.mode === "single") {
      setSelectedIds(checked ? [id] : []);
      return;
    }
    setSelectedIds((current) => checked ? [...new Set([...current, id])] : current.filter((value) => value !== id));
  }

  async function submit() {
    if (!selection.valid || disabled || submitting) return;
    setSubmitting(true);
    try {
      await onSubmit({ selectedOptionIds: selectedIds, customText: customText.trim() });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form className="candidate-form" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
      <fieldset disabled={disabled || submitting}>
        <legend className="sr-only">{candidateSet.title}</legend>
        <div className="candidate-options">
          {candidateSet.options.map((option) => (
            <label className="candidate-option" key={option.id}>
              <input
                type={inputType}
                name={`candidate-${item.id}`}
                value={option.id}
                checked={selectedIds.includes(option.id)}
                onChange={(event) => toggle(option.id, event.target.checked)}
              />
              <span>
                <strong>{option.label}</strong>
                <span>{option.summary}</span>
                {option.impact && <small>{option.impact}</small>}
              </span>
            </label>
          ))}
        </div>
        {candidateSet.selection.allowCustom && (
          <label className="candidate-custom">
            <span>{workbenchCopy.decision.custom}</span>
            <textarea value={customText} onChange={(event) => setCustomText(event.target.value)} rows={3} />
          </label>
        )}
      </fieldset>
      {conflictDraft && <p className="candidate-conflict" role="alert">{workbenchCopy.decision.candidateConflict}</p>}
      {!selection.valid && <p className="candidate-error">{selection.error}</p>}
      <button type="submit" disabled={disabled || submitting || !selection.valid}>
        {conflictDraft ? workbenchCopy.decision.confirmNewCandidate : workbenchCopy.decision.submitChoice}
      </button>
    </form>
  );
}

export function candidateSetFor(item: AttentionItem): CandidateSet | null {
  return item.candidateSet ?? null;
}
