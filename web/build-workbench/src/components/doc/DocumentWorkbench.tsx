import { BookOpen, Inbox, ListTree, Network, RefreshCcw, Search, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { nodeKindLabel, reviewStatusLabel, workbenchCopy } from "../../copy.ts";
import type {
  DocumentNode,
  DocumentSearchPage,
  ProductType,
  ReviewUnit,
  SourceAnchor,
  WorkbenchPreview,
} from "../../types.ts";
import type { DocumentResourceState } from "./documentState.ts";
import {
  nodeCacheKey,
  selectedProduct,
  visibleOutlineNodes,
} from "./documentState.ts";
import { shownCandidateForNode } from "./reviewShownModel.ts";
import DocumentOutline from "./DocumentOutline.tsx";
import DecisionDrawer from "./DecisionDrawer.tsx";
import JourneyStrip from "./JourneyStrip.tsx";
import RendererRegistry from "./renderers/RendererRegistry.tsx";

export interface DocumentWorkbenchProps {
  shell: WorkbenchPreview;
  documentState: DocumentResourceState;
  answeredAttention: ReadonlySet<string>;
  readOnly?: boolean;
  busy?: boolean;
  onProductChange: (productType: ProductType) => void;
  onModeChange: (viewMode: "reading" | "structure") => void;
  onNodeSelect: (productType: ProductType, nodeId: string) => Promise<DocumentNode | null> | DocumentNode | void;
  onNodePrefetch?: (productType: ProductType, nodeId: string) => Promise<DocumentNode> | DocumentNode | void;
  onSearch: (productType: ProductType, query: string) => Promise<DocumentSearchPage>;
  onAnchor?: (anchor: SourceAnchor, title: string, intent: "discussion" | "change-request") => void;
  onOpenDecisions?: () => void;
  onAnswerAttention: (
    attentionId: string,
    request: { selectedOptionIds: string[]; customText?: string; expectedSourceHash: string },
  ) => Promise<unknown>;
  onRefreshAttention: () => Promise<unknown>;
  onReviewDecision: (review: ReviewUnit, decision: "accepted" | "rejected", idempotencyKey: string) => Promise<void> | void;
  sentShown: ReadonlySet<string>;
  onReviewShown: (unitId: string, contentHash: string) => Promise<void> | void;
  decisionCount: number;
  decisionOpen: boolean;
  onDecisionOpenChange: (open: boolean) => void;
}

export default function DocumentWorkbench({
  shell,
  documentState,
  answeredAttention,
  readOnly = false,
  busy = false,
  onProductChange,
  onModeChange,
  onNodeSelect,
  onNodePrefetch,
  onSearch,
  onAnchor,
  onOpenDecisions,
  onAnswerAttention,
  onRefreshAttention,
  onReviewDecision,
  sentShown,
  onReviewShown,
  decisionCount,
  decisionOpen,
  onDecisionOpenChange,
}: DocumentWorkbenchProps) {
  const [query, setQuery] = useState("");
  const [searchPage, setSearchPage] = useState<DocumentSearchPage | null>(null);
  const [searching, setSearching] = useState(false);
  const [outlineOpen, setOutlineOpen] = useState(false);
  const decisionOpenerRef = useRef<HTMLButtonElement | null>(null);
  const outlineOpenerRef = useRef<HTMLButtonElement | null>(null);
  const closeDecisions = useCallback(() => onDecisionOpenChange(false), [onDecisionOpenChange]);
  const closeOutline = useCallback(() => setOutlineOpen(false), []);
  const catalog = documentState.catalog;
  const product = catalog ? selectedProduct(catalog, documentState.activeProductType) : undefined;
  const productType = product?.productType ?? null;
  const visibleOutline = product
    ? visibleOutlineNodes(product.outline, documentState.viewMode)
    : [];
  const activeNodeIsVisible = visibleOutline.some((node) => node.id === documentState.activeNodeId)
    || searchPage?.results.some((result) => result.nodeId === documentState.activeNodeId);
  const activeNodeId = activeNodeIsVisible
    ? documentState.activeNodeId
    : visibleOutline.find((node) => node.hasBody)?.id ?? null;
  const key = productType && activeNodeId ? nodeCacheKey(productType, activeNodeId) : null;
  const node = key ? documentState.nodes[key] ?? null : null;
  const nodeError = key ? documentState.nodeErrors[key] ?? "" : "";
  const activeReviewUnitId = node
    ? product?.outline.find((outlineNode) => outlineNode.id === node.id)?.reviewUnitId
    : undefined;
  const activeReviewUnit = documentState.reviewUnits.find(
    (reviewUnit) =>
      reviewUnit.id === activeReviewUnitId && reviewUnit.blockingLevel === "required",
  );

  useEffect(() => {
    if (!productType || !activeNodeId || node || nodeError) return;
    void Promise.resolve(onNodeSelect(productType, activeNodeId)).catch(() => undefined);
  }, [activeNodeId, node, nodeError, onNodeSelect, productType]);

  useEffect(() => {
    const normalized = query.trim();
    if (!productType || !normalized) {
      setSearchPage(null);
      setSearching(false);
      return;
    }
    let active = true;
    setSearching(true);
    const timer = window.setTimeout(() => {
      void onSearch(productType, normalized).then(
        (page) => {
          if (active) setSearchPage(page);
        },
        () => {
          if (active) setSearchPage({ results: [], nextCursor: null });
        },
      ).finally(() => {
        if (active) setSearching(false);
      });
    }, 200);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [onSearch, productType, query]);

  useEffect(() => {
    if (!node || !productType || !onNodePrefetch) return;
    const index = visibleOutline.findIndex((item) => item.id === node.id);
    const neighbors = [visibleOutline[index - 1], visibleOutline[index + 1]].filter(
      (item): item is NonNullable<typeof item> => Boolean(item?.hasBody),
    );
    for (const neighbor of neighbors) {
      if (!documentState.nodes[nodeCacheKey(productType, neighbor.id)]) {
        void Promise.resolve(onNodePrefetch(productType, neighbor.id)).catch(() => undefined);
      }
    }
  }, [documentState.nodes, node, onNodePrefetch, productType, visibleOutline]);

  useEffect(() => {
    if (readOnly || node?.capabilities.readOnlyReason || !node || !product) {
      return;
    }
    const candidate = shownCandidateForNode(
      node,
      product.outline,
      documentState.reviewUnits,
      sentShown,
    );
    if (!candidate) {
      return;
    }
    const timer = window.setTimeout(() => {
      void Promise.resolve(
        onReviewShown(candidate.unitId, candidate.contentHash),
      ).catch(() => undefined);
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [
    documentState.reviewUnits,
    node,
    onReviewShown,
    product,
    readOnly,
    sentShown,
  ]);

  useEffect(() => {
    if (!outlineOpen) return;
    function handleEscape(event: KeyboardEvent) {
      if (event.key === "Escape") closeOutline();
    }
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("keydown", handleEscape);
      outlineOpenerRef.current?.focus();
    };
  }, [closeOutline, outlineOpen]);

  if (!catalog || !product) {
    return <p className="document-empty">{workbenchCopy.doc.noReadableArtifact}</p>;
  }

  function selectNode(nodeId: string) {
    if (!productType) return;
    void Promise.resolve(onNodeSelect(productType, nodeId)).catch(() => undefined);
  }

  function openDecisions() {
    onDecisionOpenChange(true);
    onOpenDecisions?.();
  }

  function jumpToNode(targetProductType: ProductType, nodeId: string) {
    closeDecisions();
    onProductChange(targetProductType);
    void Promise.resolve(onNodeSelect(targetProductType, nodeId)).catch(() => undefined);
  }

  return (
    <div className="document-workbench">
      <JourneyStrip
        ledgers={{ decisionAgendas: shell.decisionAgendas }}
        productType={product.productType}
        pendingReviewCount={decisionCount}
        onOpenDecisions={openDecisions}
      />
      <header className="document-toolbar">
        <div className="document-product-tabs" role="tablist" aria-label={workbenchCopy.doc.productTabsLabel}>
          {catalog.products.map((item) => (
            <button
              key={`${item.productType}:${item.sealedArtifactId ?? "draft"}`}
              type="button"
              role="tab"
              aria-selected={item.productType === product.productType}
              className={item.productType === product.productType ? "is-active" : ""}
              onClick={() => onProductChange(item.productType)}
            >
              {item.title}
            </button>
          ))}
        </div>
        <div className="document-mode-switch" role="group" aria-label={workbenchCopy.doc.modeLabel}>
          <button type="button" className={documentState.viewMode === "reading" ? "is-active" : ""} onClick={() => onModeChange("reading")}>
            <BookOpen aria-hidden="true" size={16} />{workbenchCopy.doc.readingMode}
          </button>
          <button type="button" className={documentState.viewMode === "structure" ? "is-active" : ""} onClick={() => onModeChange("structure")}>
            <Network aria-hidden="true" size={16} />{workbenchCopy.doc.structureMode}
          </button>
        </div>
        <label className="document-search">
          <Search aria-hidden="true" size={16} />
          <span className="sr-only">{workbenchCopy.doc.search}</span>
          <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder={workbenchCopy.doc.search} />
        </label>
        <button ref={outlineOpenerRef} type="button" className="document-outline-button" onClick={() => setOutlineOpen(true)}>
          <ListTree aria-hidden="true" size={16} />{workbenchCopy.doc.outline}
        </button>
        <button ref={decisionOpenerRef} type="button" className="document-decisions-button" onClick={openDecisions}>
          <Inbox aria-hidden="true" size={16} />{workbenchCopy.decision.title}
          {decisionCount > 0 && <span>{decisionCount}</span>}
        </button>
      </header>
      <div className="document-main">
        <div className={`document-outline-sheet ${outlineOpen ? "is-open" : ""}`}>
          <header><h2>{workbenchCopy.doc.outlineTitle(product.title)}</h2><button type="button" aria-label={workbenchCopy.doc.closeOutline} onClick={closeOutline}><X aria-hidden="true" size={18} /></button></header>
          <DocumentOutline
            title={product.title}
            nodes={visibleOutline}
            activeNodeId={activeNodeId}
            reviewUnits={documentState.reviewUnits}
            searchResults={query.trim() && !searching ? searchPage?.results ?? [] : undefined}
            onSelect={(nodeId) => { selectNode(nodeId); closeOutline(); }}
          />
        </div>
        <main className="document-scroll" aria-live="polite">
          {searching && <p className="document-loading">{workbenchCopy.doc.searching}</p>}
          {!searching && !node && !nodeError && activeNodeId && <p className="document-loading">{workbenchCopy.doc.loadingBody}</p>}
          {nodeError && (
            <div className="document-error" role="alert">
              <p>{workbenchCopy.doc.loadFailed(nodeError)}</p>
              <button type="button" onClick={() => activeNodeId && selectNode(activeNodeId)}><RefreshCcw aria-hidden="true" size={16} />{workbenchCopy.doc.retry}</button>
            </div>
          )}
          {node && (
            <article className="document-node">
              <header>
                <div><span>{nodeKindLabel(node.nodeKind)}</span><h2>{node.title}</h2></div>
                {activeReviewUnit && (
                  <span className={`document-review-status is-${activeReviewUnit.effectiveStatus}`}>
                    {reviewStatusLabel(activeReviewUnit.effectiveStatus)}
                  </span>
                )}
                {activeReviewUnit
                  && !readOnly
                  && !node.capabilities.readOnlyReason
                  && ["unshown", "pending", "stale"].includes(activeReviewUnit.effectiveStatus)
                  && (
                    <button
                      type="button"
                      onClick={() => void onReviewDecision(
                        activeReviewUnit,
                        "accepted",
                        crypto.randomUUID(),
                      )}
                    >
                      {workbenchCopy.doc.confirmSection}
                    </button>
                  )}
                {(readOnly || node.capabilities.readOnlyReason) && <em title={node.capabilities.readOnlyReason}>{workbenchCopy.doc.readOnly}</em>}
              </header>
              <RendererRegistry
                node={node}
                viewMode={documentState.viewMode}
                readOnly={readOnly || Boolean(node.capabilities.readOnlyReason)}
                onAnchor={onAnchor}
              />
            </article>
          )}
          {!activeNodeId && <p className="document-empty">{workbenchCopy.doc.noVisibleNodes}</p>}
          {busy && <span className="document-busy" aria-live="polite">{workbenchCopy.doc.updating}</span>}
        </main>
      </div>
      <DecisionDrawer
        open={decisionOpen}
        openerRef={decisionOpenerRef}
        attentionItems={documentState.attentionItems}
        answeredAttention={answeredAttention}
        reviewUnits={documentState.reviewUnits}
        busy={busy}
        readOnly={readOnly}
        onClose={closeDecisions}
        onAnswer={onAnswerAttention}
        onRefreshAttention={onRefreshAttention}
        onReviewDecision={onReviewDecision}
        onJumpToNode={jumpToNode}
        onDiscussReview={(review) => {
          onAnchor?.(review.anchor, review.title, "discussion");
          closeDecisions();
        }}
      />
    </div>
  );
}
