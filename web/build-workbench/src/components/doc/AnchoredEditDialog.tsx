import { Check, LoaderCircle, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { ApiRequestError } from "../../api/client.ts";
import {
  applyPatchProposal,
  createPatchProposal,
  fetchPatchProposals,
  mapPatchProposalViaAi,
  validatePatchProposal,
} from "../../api/reviews.ts";
import { workbenchCopy } from "../../copy.ts";
import type { PatchProposal, SourceAnchor } from "../../types.ts";
import { anchoredEditRequest } from "./anchorModel.ts";
import { lineDiff } from "./lineDiff.ts";

export interface AnchoredEditDialogProps {
  title: string;
  sourceAnchor: SourceAnchor;
  initialText: string;
  onClose: () => void;
  onApplied?: () => void;
}

export default function AnchoredEditDialog({
  title,
  sourceAnchor,
  initialText,
  onClose,
  onApplied,
}: AnchoredEditDialogProps) {
  const [authorEditedText, setAuthorEditedText] = useState(initialText);
  const [proposal, setProposal] = useState<PatchProposal | null>(null);
  const [phase, setPhase] = useState<"editing" | "mapping" | "ready" | "applying">("editing");
  const [error, setError] = useState("");
  const diffLines = useMemo(
    () => (phase === "ready" ? lineDiff(initialText, authorEditedText) : []),
    [authorEditedText, initialText, phase],
  );

  useEffect(() => {
    if (phase !== "mapping" || !proposal) return;
    let active = true;
    const timer = window.setInterval(() => {
      void fetchPatchProposals().then(async (proposals) => {
        const current = proposals.find((item) => item.id === proposal.id);
        if (!active || !current) return;
        if (current.status === "mapped") {
          await validatePatchProposal(current.id, current.productType);
          return;
        }
        setProposal(current);
        if (current.status === "ready" || current.status === "validated") {
          setPhase("ready");
        } else if (current.status === "validation-failed" || current.status === "stale") {
          setError(current.status === "stale" ? "source_changed" : workbenchCopy.anchor.patchValidationFailed);
          setPhase("editing");
        }
      }).catch(() => undefined);
    }, 1000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [phase, proposal]);

  async function submitEdit() {
    setError("");
    try {
      const { expectedContentHash, ...request } = anchoredEditRequest(sourceAnchor, authorEditedText);
      const result = await createPatchProposal({ ...request, expectedContentHash });
      setProposal(result.proposal);
      setPhase("mapping");
      await mapPatchProposalViaAi(result.proposal.id);
    } catch (reason) {
      setError(await conflictReason(reason));
      setPhase("editing");
    }
  }

  async function apply() {
    if (!proposal) return;
    setPhase("applying");
    setError("");
    try {
      await applyPatchProposal(proposal.id, proposal.productType);
      onApplied?.();
      onClose();
    } catch (reason) {
      setError(await conflictReason(reason));
      setPhase("ready");
    }
  }

  return (
    <div className="anchored-edit-backdrop" role="presentation">
      <section className="anchored-edit-dialog" role="dialog" aria-modal="true" aria-labelledby="anchored-edit-title">
        <header>
          <h2 id="anchored-edit-title">{workbenchCopy.anchor.editTitle(title)}</h2>
          <button type="button" aria-label={workbenchCopy.anchor.close} onClick={onClose}><X aria-hidden="true" size={18} /></button>
        </header>
        <textarea value={authorEditedText} onChange={(event) => setAuthorEditedText(event.target.value)} rows={12} disabled={phase !== "editing"} />
        {proposal && phase === "ready" && (
          <div className="anchored-edit-diff">
            <h3>{workbenchCopy.anchor.editPreview}</h3>
            <pre className="anchored-diff">
              {diffLines.map((line, index, lines) => (
                <span className={`diff-line is-${line.kind}`} key={`${line.kind}:${index}`}>
                  {line.kind === "removed" ? "- " : line.kind === "added" ? "+ " : "  "}
                  {line.text}
                  {index < lines.length - 1 ? "\n" : ""}
                </span>
              ))}
            </pre>
            <details>
              <summary>{workbenchCopy.anchor.rawPatch}</summary>
              <pre className="anchored-raw-patch">{JSON.stringify(proposal.structuredPatch ?? proposal.validation ?? {}, null, 2)}</pre>
            </details>
          </div>
        )}
        {error && <p className="document-error" role="alert">{error === "source_changed" ? workbenchCopy.anchor.sourceChanged : error}</p>}
        <footer>
          <button type="button" onClick={onClose}>{workbenchCopy.anchor.cancel}</button>
          {phase === "editing" && <button type="button" onClick={() => void submitEdit()} disabled={!authorEditedText.trim()}>{workbenchCopy.anchor.generatePreview}</button>}
          {phase === "mapping" && <button type="button" disabled><LoaderCircle aria-hidden="true" size={16} />{workbenchCopy.anchor.mapping}</button>}
          {phase === "ready" && <button type="button" onClick={() => void apply()}><Check aria-hidden="true" size={16} />{workbenchCopy.anchor.apply}</button>}
          {phase === "applying" && <button type="button" disabled><LoaderCircle aria-hidden="true" size={16} />{workbenchCopy.anchor.applying}</button>}
        </footer>
      </section>
    </div>
  );
}

async function conflictReason(reason: unknown): Promise<string> {
  if (reason instanceof ApiRequestError) {
    try {
      const body = await reason.response.clone().json();
      if (body?.detail?.reason === "source_changed" || body?.detail === "source_changed") {
        return "source_changed";
      }
    } catch {
      // Fall through to the preserved API message.
    }
  }
  const message = reason instanceof Error ? reason.message : String(reason ?? "");
  return message.includes("source_changed") ? "source_changed" : message;
}
