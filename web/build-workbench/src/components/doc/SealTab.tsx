import { AlertTriangle, Check, Download, PackageCheck, RefreshCw, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import type { SealWorkbenchResult } from "../../api/seal.ts";
import type { ReadinessReadOptions } from "../../state/readinessCache.ts";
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
import type {
  PatchProposal,
  ProductType,
  Readiness,
  ReadinessBlocker,
  ReviewUnit,
  WorkbenchPreview,
} from "../../types";
import ReviewBadge from "./ReviewBadge.tsx";
import {
  isReleaseProductType,
  releaseConfirmationPath,
} from "../platform/releaseConfirmationModel.ts";
import {
  artifactDownloadHref,
  artifactLabel,
  canApplyPatch,
  canRejectPatch,
  dependencyLines,
  formatArtifactSize,
  patchComparison,
  createLatestRequestGate,
  retainedSealProduct,
  readinessSummary,
  sealReadinessRefreshPlan,
  sealResultPresentation,
  sealProductChoices,
  pendingReviewUnits,
  type SealedProductResult,
} from "./sealModel.ts";

export interface SealTabProps {
  preview: WorkbenchPreview;
  reviewUnits: ReviewUnit[];
  patchProposals: PatchProposal[];
  readOnly?: boolean;
  busy?: boolean;
  onContextsChange: (updater: (contexts: ComposerContext[]) => ComposerContext[]) => void;
  onReviewDecision: (review: ReviewUnit, decision: "accepted" | "rejected") => Promise<void> | void;
  onApplyPatch: (proposalId: string, productType?: ProductType) => Promise<void> | void;
  onRejectPatch: (proposalId: string, productType?: ProductType) => Promise<void> | void;
  onRemapPatch: (proposalId: string) => Promise<void> | void;
  onResolveBlocker: (blocker: ReadinessBlocker) => void;
  readinessFor: (productType: ProductType, options?: ReadinessReadOptions) => Promise<Readiness>;
  onSeal: (productType: ProductType) => Promise<SealWorkbenchResult>;
}

interface ReadinessSnapshot {
  preview: WorkbenchPreview;
  readiness: Readiness;
  loading: boolean;
}

export default function SealTab({
  preview,
  reviewUnits,
  patchProposals,
  readOnly = false,
  busy = false,
  onContextsChange,
  onReviewDecision,
  onApplyPatch,
  onRejectPatch,
  onRemapPatch,
  onResolveBlocker,
  readinessFor,
  onSeal,
}: SealTabProps) {
  const [message, setMessage] = useState("");
  const [sealResult, setSealResult] = useState<SealedProductResult | null>(null);
  const [sealing, setSealing] = useState(false);
  const [preferredProductType, setPreferredProductType] = useState<ProductType>(() => initialProductType(preview));
  const [readinessSnapshot, setReadinessSnapshot] = useState<ReadinessSnapshot>(() => ({
    preview,
    readiness: preview.readiness,
    loading: false,
  }));
  const readinessRequestId = useRef(0);
  const sealRequestGate = useRef(createLatestRequestGate());
  const fallbackProductType = initialProductType(preview);
  const activeProductTypes = preview.activeProductTypes?.length
    ? preview.activeProductTypes
    : [fallbackProductType];
  const selectedProductType = retainedSealProduct(
    activeProductTypes,
    preferredProductType,
    fallbackProductType,
  );
  const productChoices = sealProductChoices(activeProductTypes);
  const previewReadiness = preview.readiness.productType === selectedProductType
    ? preview.readiness
    : null;
  const currentSnapshot = readinessSnapshot.preview === preview
    && readinessSnapshot.readiness.productType === selectedProductType
    ? readinessSnapshot
    : null;
  const readiness = previewReadiness
    ?? currentSnapshot?.readiness
    ?? readinessPlaceholder(selectedProductType);
  const loadingReadiness = previewReadiness ? false : currentSnapshot?.loading ?? true;
  const summary = readinessSummary(readiness);
  const disabled = readOnly || busy || loadingReadiness || sealing;
  const pendingReviews = pendingReviewUnits(reviewUnits);
  const productDescription = productTypeDescription(selectedProductType);
  const resolvedDependencyLines = dependencyLines(readiness.resolvedDependencies);
  const sealPresentation = sealResultPresentation(sealResult, selectedProductType);
  const releaseConfirmationHref = sealPresentation?.kind === "success"
    && isReleaseProductType(selectedProductType)
    ? releaseConfirmationPath(
        selectedProductType,
        sealPresentation.entityId,
        sealPresentation.versionId,
      )
    : null;

  useEffect(() => {
    const requestId = readinessRequestId.current + 1;
    readinessRequestId.current = requestId;
    const refresh = sealReadinessRefreshPlan(preview.readiness, selectedProductType);
    if (refresh.kind === "preview") {
      setReadinessSnapshot({ preview, readiness: refresh.readiness, loading: false });
      return;
    }

    const placeholder = readinessPlaceholder(refresh.productType);
    setReadinessSnapshot({ preview, readiness: placeholder, loading: true });
    let cancelled = false;
    void readinessFor(refresh.productType, { fresh: true }).then(
      (nextReadiness) => {
        if (!cancelled && readinessRequestId.current === requestId) {
          setReadinessSnapshot({ preview, readiness: nextReadiness, loading: false });
        }
      },
      () => {
        if (!cancelled && readinessRequestId.current === requestId) {
          setReadinessSnapshot({ preview, readiness: placeholder, loading: false });
          setMessage(workbenchCopy.doc.operationFailed);
        }
      },
    );
    return () => {
      cancelled = true;
    };
  }, [preview, readinessFor, selectedProductType]);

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
    if (nextProductType === selectedProductType) {
      return;
    }
    setPreferredProductType(nextProductType);
    setMessage("");
  }

  async function sealSelectedProduct() {
    const requestId = sealRequestGate.current.begin();
    const sealedProductType = selectedProductType;
    setSealing(true);
    setMessage("");
    setSealResult(null);
    try {
      const result = await onSeal(sealedProductType);
      if (sealRequestGate.current.isCurrent(requestId)) {
        setSealResult({
          productType: sealedProductType,
          rowNative: result.rowNative ?? null,
        });
        setMessage(workbenchCopy.doc.sealRequested);
      }
    } catch {
      if (sealRequestGate.current.isCurrent(requestId)) {
        setMessage(workbenchCopy.doc.operationFailed);
      }
    } finally {
      if (sealRequestGate.current.isCurrent(requestId)) {
        setSealing(false);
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
                  disabled={busy || loadingReadiness || sealing}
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
              key={`${blocker.reason}-${blocker.reviewUnitId ?? blocker.patchProposalId ?? blocker.materialId ?? index}`}
            >
              <AlertTriangle aria-hidden="true" size={16} />
              <div>
                <strong>{blockerLabel(blocker)}</strong>
                {typeof blocker.repairHint === "string" && blocker.repairHint.trim() && <p>{blocker.repairHint}</p>}
              </div>
              <button type="button" onClick={() => onResolveBlocker(blocker)}>
                {workbenchCopy.doc.resolveBlocker}
              </button>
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
          {pendingReviews.length === 0 && <p className="empty-note">{workbenchCopy.doc.noUnboundReviews}</p>}
          {pendingReviews.map((review) => (
            <ReviewBadge
              key={review.id}
              review={review}
              busy={busy}
              readOnly={readOnly}
              onDiscuss={(review) =>
                onContextsChange((current) => addContext(current, {
                  kind: "source-anchor",
                  title: review.title,
                  anchor: review.anchor,
                  intent: "discussion",
                }))
              }
              onDecision={onReviewDecision}
            />
          ))}
        </div>
      </section>

      <section className="seal-section">
        <h3>{workbenchCopy.doc.patchTitle}</h3>
        <div className="patch-list">
          {patchProposals.length === 0 && <p className="empty-note">{workbenchCopy.doc.noPatches}</p>}
          {patchProposals.map((patch) => (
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

      {sealPresentation?.kind === "success" && (
        <p className="operation-message seal-result" role="status">
          <Check aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.sealMaterialized(sealPresentation.versionId)}</span>
          {releaseConfirmationHref ? (
            <Link className="platform-secondary-button" to={releaseConfirmationHref}>
              {workbenchCopy.doc.completeReleaseInformation}
            </Link>
          ) : null}
        </p>
      )}
      {sealPresentation?.kind === "failure" && (
        <p className="operation-message seal-result is-error" role="alert">
          <AlertTriangle aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.sealMaterializationFailed}</span>
        </p>
      )}

      <section className="seal-action-panel">
        <button
          type="button"
          className="primary-button"
          disabled={disabled || !readiness.ready}
          onClick={() => void sealSelectedProduct()}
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
  const target = patch.baseJsonPointer
    ?? patch.baseDraftPath?.map(String).join(".")
    ?? patch.sourceAnchor.semanticId
    ?? patch.sourceAnchor.memberId
    ?? "document";
  return (
    <article className={`patch-row status-${patch.status}`}>
      <div>
        <strong>{workbenchCopy.doc.patchItemTitle(sectionLabel(target))}</strong>
        <p>{patch.authorEditedText || patch.authorEditedMarkdown || patchStatusLabel[patch.status] || statusLabel(patch.status)}</p>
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
  const key = next.kind === "material"
    ? `material:${next.id}`
    : `source-anchor:${next.anchor.sourceKey}:${next.anchor.semanticId ?? next.anchor.jsonPointer ?? next.anchor.memberId ?? next.title}`;
  const index = contexts.findIndex((context) => {
    const contextKey = context.kind === "material"
      ? `material:${context.id}`
      : `source-anchor:${context.anchor.sourceKey}:${context.anchor.semanticId ?? context.anchor.jsonPointer ?? context.anchor.memberId ?? context.title}`;
    return contextKey === key;
  });
  if (index >= 0) {
    return contexts.map((context, itemIndex) => itemIndex === index ? next : context);
  }
  if (contexts.filter((context) => context.kind === "source-anchor").length >= 8 && next.kind === "source-anchor") {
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
