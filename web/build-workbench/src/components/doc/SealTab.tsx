import { AlertTriangle, Check, Download, PackageCheck, RefreshCw, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  blockerLabel,
  patchStatusLabel,
  productTypeDescription,
  productTypeLabel,
  sectionLabel,
  statusLabel,
  workbenchCopy,
} from "../../copy.ts";
import type { ComposerContext } from "../chat/Composer.tsx";
import type { PatchProposal, ProductType, Readiness, ReviewBlock, ReviewDecisionLabel, WorkbenchPreview } from "../../types";
import ReviewBadge from "./ReviewBadge.tsx";
import {
  artifactDownloadHref,
  artifactLabel,
  canApplyPatch,
  canRejectPatch,
  dependencyLines,
  formatArtifactSize,
  patchComparison,
  readinessSummary,
  sealProductChoices,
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
  onRemapPatch: (proposalId: string) => Promise<void> | void;
  readinessFor: (productType: ProductType) => Promise<Readiness>;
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
  onRemapPatch,
  readinessFor,
  onSeal,
}: SealTabProps) {
  const [message, setMessage] = useState("");
  const [selectedProductType, setSelectedProductType] = useState<ProductType>(() => initialProductType(preview));
  const [selectedReadiness, setSelectedReadiness] = useState<Readiness>(preview.readiness);
  const [loadingReadiness, setLoadingReadiness] = useState(false);
  const readinessRequestId = useRef(0);
  const activeProductTypes = preview.activeProductTypes?.length ? preview.activeProductTypes : [selectedProductType];
  const productChoices = sealProductChoices(activeProductTypes);
  const readiness = selectedReadiness.productType === selectedProductType
    ? selectedReadiness
    : readinessPlaceholder(selectedProductType);
  const summary = readinessSummary(readiness);
  const disabled = readOnly || busy || loadingReadiness;
  const looseReviewBlocks = unboundReviewBlocks(preview.ledgers.reviewBlocks, preview.contentBlocks);
  const productDescription = productTypeDescription(selectedProductType);
  const resolvedDependencyLines = dependencyLines(readiness.resolvedDependencies);

  useEffect(() => {
    readinessRequestId.current += 1;
    const nextProductType = initialProductType(preview);
    setSelectedProductType(nextProductType);
    setSelectedReadiness(preview.readiness);
    setLoadingReadiness(false);
    setMessage("");
  }, [preview]);

  async function runAction(action: () => Promise<void> | void, success: string) {
    setMessage("");
    try {
      await action();
      setMessage(success);
    } catch {
      setMessage(workbenchCopy.doc.operationFailed);
    }
  }

  async function selectProductType(nextProductType: ProductType) {
    if (nextProductType === selectedProductType && selectedReadiness.productType === nextProductType) {
      return;
    }
    const requestId = readinessRequestId.current + 1;
    readinessRequestId.current = requestId;
    setSelectedProductType(nextProductType);
    setMessage("");

    if (nextProductType === preview.readiness.productType) {
      setSelectedReadiness(preview.readiness);
      setLoadingReadiness(false);
      return;
    }

    setLoadingReadiness(true);
    try {
      const nextReadiness = await readinessFor(nextProductType);
      if (readinessRequestId.current === requestId) {
        setSelectedReadiness(nextReadiness);
      }
    } catch {
      if (readinessRequestId.current === requestId) {
        setMessage(workbenchCopy.doc.operationFailed);
      }
    } finally {
      if (readinessRequestId.current === requestId) {
        setLoadingReadiness(false);
      }
    }
  }

  return (
    <section className="seal-tab" aria-label={workbenchCopy.doc.sealTitle}>
      {(productChoices.length > 0 || productDescription) && (
        <section className="seal-product-panel" aria-label={workbenchCopy.doc.sealProductSelector}>
          {productChoices.length > 0 && (
            <div className="product-segmented" role="group" aria-label={workbenchCopy.doc.sealProductSelector}>
              {productChoices.map((choice) => (
                <button
                  key={choice.value}
                  type="button"
                  className={choice.value === selectedProductType ? "is-active" : ""}
                  aria-pressed={choice.value === selectedProductType}
                  disabled={busy || loadingReadiness}
                  onClick={() => void selectProductType(choice.value)}
                >
                  {choice.label}
                </button>
              ))}
            </div>
          )}
          {productDescription && <p className="seal-product-description">{productDescription}</p>}
        </section>
      )}

      <section className={`seal-readiness ${readiness.ready ? "is-ready" : "is-blocked"}`}>
        <div>
          <span>{productTypeLabel(selectedProductType)}</span>
          <strong>
            {workbenchCopy.doc.readinessSummary(summary.confirmed, summary.required, summary.blockers, summary.warnings)}
          </strong>
        </div>
        <em>
          {loadingReadiness
            ? workbenchCopy.doc.readinessLoading
            : readiness.ready
              ? workbenchCopy.readyToSeal
              : workbenchCopy.pendingItems(summary.blockers)}
        </em>
      </section>

      <section className="seal-section">
        <h3>{workbenchCopy.doc.blockersTitle}</h3>
        <div className="blocker-list">
          {readiness.blockers.length === 0 && <p className="empty-note">{workbenchCopy.doc.noBlockers}</p>}
          {readiness.blockers.map((blocker, index) => (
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

      {resolvedDependencyLines.length > 0 && (
        <section className="seal-section">
          <h3>{workbenchCopy.doc.resolvedDependenciesTitle}</h3>
          <ul className="dependency-list">
            {resolvedDependencyLines.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </section>
      )}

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
              onRemap={() => runAction(() => onRemapPatch(patch.id), workbenchCopy.doc.patchRemapSent)}
            />
          ))}
        </div>
      </section>

      {message && <p className={`operation-message ${message === workbenchCopy.doc.operationFailed ? "is-error" : ""}`}>{message}</p>}

      <section className="seal-action-panel">
        <button
          type="button"
          className="primary-button"
          disabled={disabled || !readiness.ready}
          onClick={() => runAction(() => onSeal(selectedProductType), workbenchCopy.doc.sealRequested)}
        >
          <PackageCheck aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.sealAction(productTypeLabel(selectedProductType))}</span>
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
  onRemap,
}: {
  patch: PatchProposal;
  disabled: boolean;
  onApply: () => void;
  onReject: () => void;
  onRemap: () => void;
}) {
  const changeCount = patch.structuredPatch?.length ?? 0;
  const comparison = patchComparison(patch);
  const canRemap = patch.status === "validation-failed" || patch.status === "stale";
  return (
    <article className={`patch-row status-${patch.status}`}>
      <div>
        <strong>{workbenchCopy.doc.patchItemTitle(sectionLabel(patch.baseDraftPath.map(String).join(".")))}</strong>
        <p>{patch.authorEditedMarkdown || patchStatusLabel[patch.status] || statusLabel(patch.status)}</p>
        <span>{changeCount ? workbenchCopy.doc.patchChangeCount(changeCount) : patchStatusLabel[patch.status] ?? statusLabel(patch.status)}</span>
        {(comparison.original || comparison.edited) && (
          <div className="patch-comparison">
            {comparison.original && (
              <section>
                <h4>{workbenchCopy.doc.patchOriginal}</h4>
                <p>{comparison.original}</p>
              </section>
            )}
            {comparison.edited && (
              <section>
                <h4>{workbenchCopy.doc.patchEdited}</h4>
                <p>{comparison.edited}</p>
              </section>
            )}
          </div>
        )}
      </div>
      <div className="patch-actions">
        {canRemap && (
          <button type="button" className="secondary-button" disabled={disabled} onClick={onRemap}>
            <RefreshCw aria-hidden="true" size={16} />
            <span>{workbenchCopy.doc.remapPatch}</span>
          </button>
        )}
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

function initialProductType(preview: WorkbenchPreview): ProductType {
  return preview.readiness.productType ?? preview.activeProductTypes?.[0] ?? "scenario";
}

function readinessPlaceholder(productType: ProductType): Readiness {
  return {
    ready: false,
    productType,
    blockers: [],
    warnings: [],
    counts: {},
    materials: {},
    resolvedDependencies: [],
  };
}

function shortArtifactId(artifactId: string): string {
  return artifactId.length > 12 ? `${artifactId.slice(0, 12)}...` : artifactId;
}
