import { useEffect, useState } from "react";

import { workbenchCopy } from "../../copy.ts";
import type { SealWorkbenchResult } from "../../api/seal.ts";
import type { ReadinessReadOptions } from "../../state/readinessCache.ts";
import type {
  DocumentNode,
  DocumentSearchPage,
  MaterialItem,
  PatchProposal,
  ProductType,
  Readiness,
  ReviewUnit,
  SourceAnchor,
  WorkbenchPreview,
} from "../../types.ts";
import type { DocumentResourceState } from "./documentState.ts";
import type { ComposerContext } from "../chat/Composer.tsx";
import DocumentWorkbench from "./DocumentWorkbench.tsx";
import MaterialsTab from "./MaterialsTab.tsx";
import SealTab from "./SealTab.tsx";

type WorkspaceTab = "document" | "materials" | "seal";

export interface WorkspacePaneProps {
  preview: WorkbenchPreview;
  documentState: DocumentResourceState;
  answeredAttention: ReadonlySet<string>;
  reviewUnits: ReviewUnit[];
  patchProposals: PatchProposal[];
  decisionCount: number;
  blockerCount: number;
  openDecisionsSignal: number;
  openSealSignal?: number;
  readOnly?: boolean;
  busy?: boolean;
  materialsDirty?: boolean;
  onMaterialsSeen?: () => void;
  onContextsChange: (updater: (contexts: ComposerContext[]) => ComposerContext[]) => void;
  onReviewDecision: (review: ReviewUnit, decision: "accepted" | "rejected", idempotencyKey?: string) => Promise<void> | void;
  sentShown: ReadonlySet<string>;
  onReviewShown: (unitId: string, contentHash: string) => Promise<void> | void;
  onAnswerAttention: (
    attentionId: string,
    request: { selectedOptionIds: string[]; customText?: string; expectedSourceHash: string },
  ) => Promise<unknown>;
  onRefreshAttention: () => Promise<unknown>;
  onDocumentProductChange: (productType: ProductType) => void;
  onDocumentModeChange: (viewMode: "reading" | "structure") => void;
  onDocumentNodeSelect: (productType: ProductType, nodeId: string) => Promise<DocumentNode | null> | void;
  onDocumentNodePrefetch: (productType: ProductType, nodeId: string) => Promise<DocumentNode> | void;
  onDocumentSearch: (productType: ProductType, query: string) => Promise<DocumentSearchPage>;
  onSourceAnchor: (anchor: SourceAnchor, title: string, intent: "discussion" | "change-request") => void;
  onUploadMaterial: (file: File) => Promise<MaterialItem>;
  onRegisterUrlMaterial: (url: string) => Promise<MaterialItem>;
  onAttachMaterial: (materialId: string) => Promise<void> | void;
  onDeselectMaterial: (materialId: string) => Promise<void> | void;
  onRemoveMaterial: (materialId: string) => Promise<void> | void;
  onApplyPatch: (proposalId: string, productType?: ProductType) => Promise<void> | void;
  onRejectPatch: (proposalId: string, productType?: ProductType) => Promise<void> | void;
  onRemapPatch: (proposalId: string) => Promise<void> | void;
  readinessFor: (productType: ProductType, options?: ReadinessReadOptions) => Promise<Readiness>;
  onSeal: (productType: ProductType) => Promise<SealWorkbenchResult>;
}

const tabs: Array<{ id: WorkspaceTab; label: string }> = [
  { id: "document", label: workbenchCopy.doc.tabs.document },
  { id: "materials", label: workbenchCopy.doc.tabs.materials },
  { id: "seal", label: workbenchCopy.doc.tabs.seal },
];

export default function WorkspacePane({
  preview,
  documentState,
  answeredAttention,
  reviewUnits,
  patchProposals,
  decisionCount,
  blockerCount,
  openDecisionsSignal,
  openSealSignal = 0,
  readOnly = false,
  busy = false,
  materialsDirty = false,
  onMaterialsSeen,
  onContextsChange,
  onReviewDecision,
  sentShown,
  onReviewShown,
  onAnswerAttention,
  onRefreshAttention,
  onDocumentProductChange,
  onDocumentModeChange,
  onDocumentNodeSelect,
  onDocumentNodePrefetch,
  onDocumentSearch,
  onSourceAnchor,
  onUploadMaterial,
  onRegisterUrlMaterial,
  onAttachMaterial,
  onDeselectMaterial,
  onRemoveMaterial,
  onApplyPatch,
  onRejectPatch,
  onRemapPatch,
  readinessFor,
  onSeal,
}: WorkspacePaneProps) {
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("document");
  const [decisionOpen, setDecisionOpen] = useState(false);

  useEffect(() => {
    if (openDecisionsSignal <= 0) {
      return;
    }
    setActiveTab("document");
    setDecisionOpen(true);
  }, [openDecisionsSignal]);

  useEffect(() => {
    if (openSealSignal <= 0) {
      return;
    }
    setActiveTab("seal");
  }, [openSealSignal]);

  function selectTab(tab: WorkspaceTab) {
    setActiveTab(tab);
    if (tab === "materials") {
      onMaterialsSeen?.();
    }
  }

  function openDecisionDrawer() {
    setActiveTab("document");
    setDecisionOpen(true);
  }

  function resolveBlocker(blocker: Readiness["blockers"][number]) {
    if (blocker.nodeId && blocker.productType) {
      setActiveTab("document");
      onDocumentProductChange(blocker.productType);
      void Promise.resolve(
        onDocumentNodeSelect(blocker.productType, blocker.nodeId),
      ).catch(() => undefined);
      return;
    }
    openDecisionDrawer();
  }

  return (
    <div className="workspace-pane">
      <div className="workspace-tabs" role="tablist" aria-label={workbenchCopy.workspacePlaceholder}>
        {tabs.map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.id}
            className={activeTab === tab.id ? "is-active" : ""}
            onClick={() => selectTab(tab.id)}
          >
            <span>{tab.label}</span>
            {tab.id === "materials" && materialsDirty && <i aria-label={workbenchCopy.doc.dirtyDot} />}
            {tab.id === "seal" && blockerCount > 0 && <i aria-label={workbenchCopy.pendingItems(blockerCount)} />}
          </button>
        ))}
      </div>

      {activeTab === "document" && (
        <DocumentWorkbench
          shell={preview}
          documentState={documentState}
          answeredAttention={answeredAttention}
          readOnly={readOnly}
          busy={busy}
          onProductChange={onDocumentProductChange}
          onModeChange={onDocumentModeChange}
          onNodeSelect={onDocumentNodeSelect}
          onNodePrefetch={onDocumentNodePrefetch}
          onSearch={onDocumentSearch}
          onAnchor={onSourceAnchor}
          onAnswerAttention={onAnswerAttention}
          onRefreshAttention={onRefreshAttention}
          onReviewDecision={(review, decision, idempotencyKey) => onReviewDecision(review, decision, idempotencyKey)}
          sentShown={sentShown}
          onReviewShown={onReviewShown}
          decisionCount={decisionCount}
          decisionOpen={decisionOpen}
          onDecisionOpenChange={setDecisionOpen}
        />
      )}

      {activeTab === "materials" && (
        <MaterialsTab
          materials={preview.materials}
          busy={busy}
          readOnly={readOnly}
          onUpload={onUploadMaterial}
          onRegisterUrl={onRegisterUrlMaterial}
          onAttach={async (material) => {
            await onAttachMaterial(material.id);
            onContextsChange((current) => addContext(current, {
              kind: "material",
              id: material.id,
              title: material.title,
            }));
          }}
          onDeselect={onDeselectMaterial}
          onRemove={onRemoveMaterial}
        />
      )}

      {activeTab === "seal" && (
        <SealTab
          preview={preview}
          reviewUnits={reviewUnits}
          patchProposals={patchProposals}
          busy={busy}
          readOnly={readOnly}
          onContextsChange={onContextsChange}
          onReviewDecision={onReviewDecision}
          onApplyPatch={onApplyPatch}
          onRejectPatch={onRejectPatch}
          onRemapPatch={onRemapPatch}
          onResolveBlocker={resolveBlocker}
          readinessFor={readinessFor}
          onSeal={onSeal}
        />
      )}
    </div>
  );
}

function addContext(contexts: ComposerContext[], next: ComposerContext): ComposerContext[] {
  const nextKey = contextKey(next);
  if (contexts.some((context) => contextKey(context) === nextKey)) {
    return contexts;
  }
  return [...contexts, next];
}

function contextKey(context: ComposerContext): string {
  if (context.kind === "material") {
    return `${context.kind}:${context.id}`;
  }
  return `${context.kind}:${context.anchor.sourceKey}:${context.anchor.semanticId ?? context.anchor.jsonPointer ?? context.anchor.memberId ?? context.title}`;
}
