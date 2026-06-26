import { FormEvent, useState } from "react";
import { AlertTriangle, Check, Edit3, Lock, PackageCheck, X } from "lucide-react";
import type { PatchProposal, ProductType, Readiness, ReviewBlock, ReviewDecisionLabel } from "../types";

interface InspectorPanelProps {
  readiness: Readiness;
  productType: ProductType;
  reviewBlocks: ReviewBlock[];
  patchProposals: PatchProposal[];
  selectedReviewBlockId: string;
  reviewDecisions: Record<string, string>;
  onSelectReviewBlock: (reviewBlockId: string) => void;
  onShowReviewBlock: (reviewBlockId: string) => Promise<void>;
  onDecision: (reviewBlockId: string, decision: ReviewDecisionLabel) => Promise<void>;
  onCreatePatchProposal: (reviewBlockId: string, authorEditedMarkdown: string) => Promise<void>;
  onApplyPatchProposal: (proposalId: string) => Promise<void>;
  onRejectPatchProposal: (proposalId: string) => Promise<void>;
  onSeal: () => Promise<void>;
  isReadOnly: boolean;
  isMutating: boolean;
  readOnlyGuidance: string;
}

function blockerLabel(blocker: Readiness["blockers"][number]): string {
  if (typeof blocker.message === "string") {
    return blocker.message;
  }
  return [
    blocker.reason,
    blocker.reviewBlockId,
    blocker.patchProposalId,
    blocker.materialId,
    blocker.status,
  ]
    .filter(Boolean)
    .join(" - ");
}

function pathLabel(path: Array<string | number>): string {
  return path.map(String).join(".");
}

function patchTextDefault(reviewBlock: ReviewBlock): string {
  const rendered = reviewBlock.shownMarkdown ?? reviewBlock.shownJson;
  if (typeof rendered === "string") {
    return rendered;
  }
  if (rendered === undefined || rendered === null) {
    return "";
  }
  return JSON.stringify(rendered, null, 2);
}

function canApplyPatch(patch: PatchProposal): boolean {
  return ["mapped", "ready"].includes(patch.status) && Array.isArray(patch.structuredPatch);
}

export default function InspectorPanel({
  readiness,
  productType,
  reviewBlocks,
  patchProposals,
  selectedReviewBlockId,
  reviewDecisions,
  onSelectReviewBlock,
  onShowReviewBlock,
  onDecision,
  onCreatePatchProposal,
  onApplyPatchProposal,
  onRejectPatchProposal,
  onSeal,
  isReadOnly,
  isMutating,
  readOnlyGuidance,
}: InspectorPanelProps) {
  const [patchDrafts, setPatchDrafts] = useState<Record<string, string>>({});
  const [message, setMessage] = useState("");
  const disabled = isReadOnly || isMutating;
  const blockerCount = readiness.blockers.filter((blocker) => blocker.severity !== "warning").length;
  const warningCount = readiness.blockers.length - blockerCount;

  async function runAction(action: () => Promise<void>, success: string) {
    setMessage("");
    try {
      await action();
      setMessage(success);
    } catch {
      setMessage("Action failed. The workbench may need refresh or owner re-auth.");
    }
  }

  async function submitPatch(event: FormEvent<HTMLFormElement>, reviewBlock: ReviewBlock) {
    event.preventDefault();
    const draft = (patchDrafts[reviewBlock.id] ?? patchTextDefault(reviewBlock)).trim();
    if (!draft) {
      setMessage("Patch text is empty.");
      return;
    }
    await runAction(() => onCreatePatchProposal(reviewBlock.id, draft), "Patch proposal created.");
  }

  return (
    <section className="inspector-panel panel" aria-label="Review inspector">
      <div className="panel-heading">
        <div>
          <span className="eyebrow">Seal gates</span>
          <h2>审阅闸门</h2>
        </div>
        <Lock size={18} />
      </div>

      <div className="readiness-meter">
        <div>
          <strong>{readiness.ready ? "Ready" : "Blocked"}</strong>
          <span>
            {readiness.counts.confirmedReviewBlocks ?? 0}/{readiness.counts.requiredReviewBlocks ?? 0} review -{" "}
            {patchProposals.length} patch - {readiness.materials.unverifiedArtifacts ?? 0} material
          </span>
        </div>
        <div className={readiness.ready ? "meter-pass" : "meter-blocked"} />
      </div>

      <div className="seal-action">
        <button type="button" disabled={disabled || !readiness.ready} onClick={() => runAction(onSeal, "Seal requested.")}>
          <PackageCheck size={15} />
          Seal {productType}
        </button>
      </div>

      <div className="check-list">
        {readiness.blockers.map((blocker) => (
          <p
            className={`check-line ${blocker.severity === "warning" ? "warning" : "blocker"}`}
            key={`${blocker.reason}-${blocker.reviewBlockId ?? blocker.patchProposalId ?? blocker.materialId ?? blocker.status ?? "blocker"}`}
          >
            <AlertTriangle size={14} />
            {blockerLabel(blocker)}
          </p>
        ))}
        {readiness.ready && (
          <p className="check-line pass">
            <Check size={14} />
            All required blockers are closed.
          </p>
        )}
        {!readiness.ready && (
          <p className="check-line pass">
            <Check size={14} />
            {blockerCount} blocker - {warningCount} warning - {readiness.counts.versions ?? 0} versions tracked
          </p>
        )}
      </div>

      {message && <p className={`mutation-message ${message.includes("failed") ? "error" : ""}`}>{message}</p>}

      <div className="review-list">
        {isReadOnly && <p className="terminal-guidance">{readOnlyGuidance}</p>}
        {reviewBlocks.map((reviewBlock) => (
          <article
            className={`review-item ${reviewBlock.id === selectedReviewBlockId ? "selected" : ""} severity-${reviewBlock.required ? "blocker" : "warning"}`}
            key={reviewBlock.id}
          >
            <button type="button" onClick={() => onSelectReviewBlock(reviewBlock.id)}>
              <span>
                <strong>{reviewBlock.title}</strong>
                <small>{reviewBlock.shownMarkdown ?? pathLabel(reviewBlock.draftPath)}</small>
              </span>
              <em>{reviewDecisions[reviewBlock.id] ?? reviewBlock.status}</em>
            </button>
            <div className="decision-row">
              <button
                type="button"
                disabled={disabled}
                onClick={() => runAction(() => onShowReviewBlock(reviewBlock.id), "Review block marked shown.")}
              >
                <Lock size={14} />
                shown
              </button>
              <button
                type="button"
                disabled={disabled}
                onClick={() => runAction(() => onDecision(reviewBlock.id, "accepted"), "Review block accepted.")}
              >
                <Check size={14} />
                accept
              </button>
              <button
                type="button"
                disabled={disabled}
                onClick={() => runAction(() => onDecision(reviewBlock.id, "edited"), "Review block accepted with edits.")}
              >
                <Edit3 size={14} />
                edited
              </button>
              <button
                type="button"
                disabled={disabled}
                onClick={() => runAction(() => onDecision(reviewBlock.id, "rejected"), "Review block rejected.")}
              >
                <X size={14} />
                reject
              </button>
            </div>
            <form className="patch-compose" onSubmit={(event) => submitPatch(event, reviewBlock)}>
              <textarea
                value={patchDrafts[reviewBlock.id] ?? patchTextDefault(reviewBlock)}
                disabled={disabled}
                onChange={(event) =>
                  setPatchDrafts((current) => ({
                    ...current,
                    [reviewBlock.id]: event.target.value,
                  }))
                }
              />
              <button type="submit" disabled={disabled}>
                <Edit3 size={14} />
                propose patch
              </button>
            </form>
          </article>
        ))}
      </div>

      <div className="patch-list">
        {patchProposals.map((patch) => (
          <div className="patch-row" key={patch.id}>
            <Edit3 size={15} />
            <div>
              <strong>{patch.id}</strong>
              <p>{patch.authorEditedMarkdown ?? patch.status}</p>
              <code>{(patch.structuredPatch ?? []).map((operation) => `${operation.op} ${operation.path}`).join(" - ")}</code>
              <div className="patch-actions">
                <button
                  type="button"
                  disabled={disabled || !canApplyPatch(patch)}
                  onClick={() => runAction(() => onApplyPatchProposal(patch.id), "Patch proposal applied.")}
                >
                  apply
                </button>
                <button
                  type="button"
                  disabled={disabled || ["applied", "rejected"].includes(patch.status)}
                  onClick={() => runAction(() => onRejectPatchProposal(patch.id), "Patch proposal rejected.")}
                >
                  reject
                </button>
              </div>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
