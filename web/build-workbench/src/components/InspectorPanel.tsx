import { AlertTriangle, Check, Edit3, Lock, X } from "lucide-react";
import type { PatchProposal, Readiness, ReviewBlock } from "../types";

interface InspectorPanelProps {
  readiness: Readiness;
  reviewBlocks: ReviewBlock[];
  patchProposals: PatchProposal[];
  selectedReviewBlockId: string;
  reviewDecisions: Record<string, string>;
  onSelectReviewBlock: (reviewBlockId: string) => void;
  onDecision: (reviewBlockId: string, decision: string) => void;
  isReadOnly: boolean;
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
    .join(" · ");
}

function pathLabel(path: Array<string | number>): string {
  return path.map(String).join(".");
}

export default function InspectorPanel({
  readiness,
  reviewBlocks,
  patchProposals,
  selectedReviewBlockId,
  reviewDecisions,
  onSelectReviewBlock,
  onDecision,
  isReadOnly,
  readOnlyGuidance,
}: InspectorPanelProps) {
  const blockerCount = readiness.blockers.filter((blocker) => blocker.severity !== "warning").length;
  const warningCount = readiness.blockers.length - blockerCount;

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
            {readiness.counts.confirmedReviewBlocks ?? 0}/{readiness.counts.requiredReviewBlocks ?? 0} review ·{" "}
            {patchProposals.length} patch · {readiness.materials.unverifiedArtifacts ?? 0} material
          </span>
        </div>
        <div className={readiness.ready ? "meter-pass" : "meter-blocked"} />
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
            {blockerCount} blocker · {warningCount} warning · {readiness.counts.versions ?? 0} versions tracked
          </p>
        )}
      </div>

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
              <button type="button" disabled={isReadOnly} onClick={() => onDecision(reviewBlock.id, "approve")}>
                <Check size={14} />
                approve
              </button>
              <button type="button" disabled={isReadOnly} onClick={() => onDecision(reviewBlock.id, "needs_patch")}>
                <Edit3 size={14} />
                patch
              </button>
              <button type="button" disabled={isReadOnly} onClick={() => onDecision(reviewBlock.id, "reject")}>
                <X size={14} />
                reject
              </button>
            </div>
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
              <code>{(patch.structuredPatch ?? []).map((operation) => `${operation.op} ${operation.path}`).join(" · ")}</code>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
