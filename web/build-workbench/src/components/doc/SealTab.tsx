import { AlertTriangle, Check, Download, PackageCheck, X } from "lucide-react";
import { useState } from "react";
import {
  blockerLabel,
  patchStatusLabel,
  productTypeLabel,
  sectionLabel,
  statusLabel,
  workbenchCopy,
} from "../../copy.ts";
import type { ComposerContext } from "../chat/Composer.tsx";
import type { PatchProposal, ProductType, ReviewBlock, ReviewDecisionLabel, WorkbenchPreview } from "../../types";
import ReviewBadge from "./ReviewBadge.tsx";
import {
  artifactDownloadHref,
  artifactLabel,
  canApplyPatch,
  canRejectPatch,
  formatArtifactSize,
  readinessSummary,
  unboundReviewBlocks,
} from "./sealModel.ts";

export interface SealTabProps {
  preview: WorkbenchPreview;
  readOnly?: boolean;
  busy?: boolean;
  onContextsChange: (updater: (contexts: ComposerContext[]) => ComposerContext[]) => void;
  onReviewDecision: (
    reviewBlockId: string,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
    productType?: ProductType,
  ) => Promise<void> | void;
  onApplyPatch: (proposalId: string, productType?: ProductType) => Promise<void> | void;
  onRejectPatch: (proposalId: string, productType?: ProductType) => Promise<void> | void;
  onSeal: (productType: ProductType) => Promise<void> | void;
}

export default function SealTab({
  preview,
  readOnly = false,
  busy = false,
  onContextsChange,
  onReviewDecision,
  onApplyPatch,
  onRejectPatch,
  onSeal,
}: SealTabProps) {
  const [message, setMessage] = useState("");
  const summary = readinessSummary(preview.readiness);
  const disabled = readOnly || busy;
  const looseReviewBlocks = unboundReviewBlocks(preview.ledgers.reviewBlocks, preview.contentBlocks);
  const productType = preview.readiness.productType ?? preview.activeProductTypes[0] ?? "scenario";

  async function runAction(action: () => Promise<void> | void, success: string) {
    setMessage("");
    try {
      await action();
      setMessage(success);
    } catch {
      setMessage(workbenchCopy.doc.operationFailed);
    }
  }

  return (
    <section className="seal-tab" aria-label={workbenchCopy.doc.sealTitle}>
      <section className={`seal-readiness ${preview.readiness.ready ? "is-ready" : "is-blocked"}`}>
        <div>
          <span>{productTypeLabel(productType)}</span>
          <strong>
            {workbenchCopy.doc.readinessSummary(summary.confirmed, summary.required, summary.blockers, summary.warnings)}
          </strong>
        </div>
        <em>{preview.readiness.ready ? workbenchCopy.readyToSeal : workbenchCopy.pendingItems(summary.blockers)}</em>
      </section>

      <section className="seal-section">
        <h3>{workbenchCopy.doc.blockersTitle}</h3>
        <div className="blocker-list">
          {preview.readiness.blockers.length === 0 && <p className="empty-note">{workbenchCopy.doc.noBlockers}</p>}
          {preview.readiness.blockers.map((blocker, index) => (
            <article
              className={`blocker-item ${blocker.severity === "warning" ? "is-warning" : "is-blocker"}`}
              key={`${blocker.reason}-${blocker.reviewBlockId ?? blocker.patchProposalId ?? blocker.materialId ?? index}`}
            >
              <AlertTriangle aria-hidden="true" size={16} />
              <div>
                <strong>{blockerLabel(blocker)}</strong>
                {typeof blocker.repairHint === "string" && blocker.repairHint.trim() && <p>{blocker.repairHint}</p>}
              </div>
            </article>
          ))}
        </div>
      </section>

      <section className="seal-section">
        <h3>{workbenchCopy.doc.unboundReviewsTitle}</h3>
        <div className="review-badge-list">
          {looseReviewBlocks.length === 0 && <p className="empty-note">{workbenchCopy.doc.noUnboundReviews}</p>}
          {looseReviewBlocks.map((review) => (
            <ReviewBadge
              key={review.id}
              review={review}
              busy={busy}
              readOnly={readOnly}
              onDiscuss={(reviewBlock) =>
                onContextsChange((current) => addContext(current, { kind: "review", id: reviewBlock.id, title: reviewBlock.title }))
              }
              onDecision={onReviewDecision}
            />
          ))}
        </div>
      </section>

      <section className="seal-section">
        <h3>{workbenchCopy.doc.patchTitle}</h3>
        <div className="patch-list">
          {preview.ledgers.patchProposals.length === 0 && <p className="empty-note">{workbenchCopy.doc.noPatches}</p>}
          {preview.ledgers.patchProposals.map((patch) => (
            <PatchRow
              key={patch.id}
              patch={patch}
              disabled={disabled}
              onApply={() => runAction(() => onApplyPatch(patch.id, patch.productType), workbenchCopy.doc.patchApplied)}
              onReject={() => runAction(() => onRejectPatch(patch.id, patch.productType), workbenchCopy.doc.patchRejected)}
            />
          ))}
        </div>
      </section>

      {message && <p className={`operation-message ${message === workbenchCopy.doc.operationFailed ? "is-error" : ""}`}>{message}</p>}

      <section className="seal-action-panel">
        <button
          type="button"
          className="primary-button"
          disabled={disabled || !preview.readiness.ready}
          onClick={() => runAction(() => onSeal(productType), workbenchCopy.doc.sealRequested)}
        >
          <PackageCheck aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.sealAction(productTypeLabel(productType))}</span>
        </button>
      </section>

      <section className="seal-section">
        <h3>{workbenchCopy.doc.downloadsTitle}</h3>
        <div className="download-list">
          {preview.downloads.length === 0 && <p className="empty-note">{workbenchCopy.doc.noDownloads}</p>}
          {preview.downloads.map((artifact) => (
            <a className="download-row" href={artifactDownloadHref(artifact)} key={artifact.artifactId}>
              <Download aria-hidden="true" size={16} />
              <span>
                <strong>{artifactLabel(artifact)}</strong>
                <small>{shortArtifactId(artifact.artifactId)}</small>
              </span>
              <em>{formatArtifactSize(artifact.sizeBytes)}</em>
              <small>{workbenchCopy.doc.downloadRetention(artifact.retentionExpiresAt ?? preview.session.artifactRetentionExpiresAt)}</small>
            </a>
          ))}
        </div>
      </section>
    </section>
  );
}

function PatchRow({
  patch,
  disabled,
  onApply,
  onReject,
}: {
  patch: PatchProposal;
  disabled: boolean;
  onApply: () => void;
  onReject: () => void;
}) {
  const changeCount = patch.structuredPatch?.length ?? 0;
  return (
    <article className={`patch-row status-${patch.status}`}>
      <div>
        <strong>{workbenchCopy.doc.patchItemTitle(sectionLabel(patch.baseDraftPath.map(String).join(".")))}</strong>
        <p>{patch.authorEditedMarkdown || patchStatusLabel[patch.status] || statusLabel(patch.status)}</p>
        <span>{changeCount ? workbenchCopy.doc.patchChangeCount(changeCount) : patchStatusLabel[patch.status] ?? statusLabel(patch.status)}</span>
      </div>
      <div className="patch-actions">
        <button type="button" className="secondary-button" disabled={disabled || !canApplyPatch(patch)} onClick={onApply}>
          <Check aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.applyPatch}</span>
        </button>
        <button type="button" className="danger-button" disabled={disabled || !canRejectPatch(patch)} onClick={onReject}>
          <X aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.rejectPatch}</span>
        </button>
      </div>
    </article>
  );
}

function addContext(contexts: ComposerContext[], next: ComposerContext): ComposerContext[] {
  if (contexts.some((context) => context.kind === next.kind && ("id" in context ? context.id : context.title) === ("id" in next ? next.id : next.title))) {
    return contexts;
  }
  return [...contexts, next];
}

function shortArtifactId(artifactId: string): string {
  return artifactId.length > 12 ? `${artifactId.slice(0, 12)}...` : artifactId;
}
