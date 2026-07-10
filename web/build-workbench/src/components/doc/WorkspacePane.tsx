import { useEffect, useMemo, useState } from "react";
import { workbenchCopy } from "../../copy.ts";
import type { ComposerContext } from "../chat/Composer.tsx";
import type {
  AttentionItem,
  ContentBlock,
  MaterialItem,
  ProductType,
  Readiness,
  ReviewDecisionLabel,
  WorkbenchPreview,
} from "../../types";
import {
  findSectionBlock,
  isPendingReview,
  sectionDisplayTitleFromBlock,
  sectionGroupsFromPreview,
} from "./documentModel.ts";
import AttentionZone from "./AttentionZone.tsx";
import type { AttentionSubmission } from "./attentionModel.ts";
import JourneyStrip from "./JourneyStrip.tsx";
import MaterialsTab from "./MaterialsTab.tsx";
import SealTab from "./SealTab.tsx";
import SectionNav from "./SectionNav.tsx";
import SectionView from "./SectionView.tsx";

type WorkspaceTab = "document" | "materials" | "seal";

export interface WorkspacePaneProps {
  preview: WorkbenchPreview;
  jumpTarget?: string;
  readOnly?: boolean;
  busy?: boolean;
  materialsDirty?: boolean;
  onMaterialsSeen?: () => void;
  onContextsChange: (updater: (contexts: ComposerContext[]) => ComposerContext[]) => void;
  onReviewDecision: (
    reviewBlockId: string,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
    productType?: ProductType,
  ) => Promise<void> | void;
  onSubmitAttention: (submission: AttentionSubmission) => void;
  onDiscussAttention: (item: AttentionItem) => void;
  onReviewAttention: (
    item: AttentionItem,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
  ) => void;
  onCreatePatch: (reviewBlockId: string, authorEditedMarkdown: string, productType?: ProductType) => Promise<void> | void;
  onEditSectionConversational: (block: ContentBlock, text: string) => Promise<void> | void;
  onUploadMaterial: (file: File) => Promise<MaterialItem>;
  onRegisterUrlMaterial: (url: string) => Promise<MaterialItem>;
  onAttachMaterial: (materialId: string) => Promise<void> | void;
  onDeselectMaterial: (materialId: string) => Promise<void> | void;
  onRemoveMaterial: (materialId: string) => Promise<void> | void;
  onApplyPatch: (proposalId: string, productType?: ProductType) => Promise<void> | void;
  onRejectPatch: (proposalId: string, productType?: ProductType) => Promise<void> | void;
  onRemapPatch: (proposalId: string) => Promise<void> | void;
  readinessFor: (productType: ProductType) => Promise<Readiness>;
  onSeal: (productType: ProductType) => Promise<void> | void;
}

const tabs: Array<{ id: WorkspaceTab; label: string }> = [
  { id: "document", label: workbenchCopy.doc.tabs.document },
  { id: "materials", label: workbenchCopy.doc.tabs.materials },
  { id: "seal", label: workbenchCopy.doc.tabs.seal },
];

export default function WorkspacePane({
  preview,
  jumpTarget = "",
  readOnly = false,
  busy = false,
  materialsDirty = false,
  onMaterialsSeen,
  onContextsChange,
  onReviewDecision,
  onSubmitAttention,
  onDiscussAttention,
  onReviewAttention,
  onCreatePatch,
  onEditSectionConversational,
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
  const groups = useMemo(() => sectionGroupsFromPreview(preview), [preview]);
  const visibleBlocks = useMemo(
    () => groups.flatMap((group) => group.sections.map((section) => section.block).filter((block): block is ContentBlock => Boolean(block))),
    [groups],
  );
  const initialBlockId = visibleBlocks[0]?.id;
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("document");
  const [selectedBlockId, setSelectedBlockId] = useState(initialBlockId);
  const pendingReviewCount = useMemo(
    () => groups.reduce((count, group) => count + group.sections.reduce((inner, section) => inner + section.reviewCount, 0), 0),
    [groups],
  );
  const requiredPendingReviewCount = useMemo(
    () => preview.ledgers.reviewBlocks.filter((review) => review.required && isPendingReview(review)).length,
    [preview.ledgers.reviewBlocks],
  );

  useEffect(() => {
    const selectedStillVisible = visibleBlocks.some((block) => block.id === selectedBlockId);
    if ((!selectedBlockId || !selectedStillVisible) && initialBlockId) {
      setSelectedBlockId(initialBlockId);
    }
  }, [initialBlockId, selectedBlockId, visibleBlocks]);

  useEffect(() => {
    if (!jumpTarget) {
      return;
    }
    const target = findSectionBlock(preview, jumpTarget);
    if (target) {
      setSelectedBlockId(target.id);
      setActiveTab("document");
    }
  }, [jumpTarget, preview]);

  const selectedBlock = visibleBlocks.find((block) => block.id === selectedBlockId) ?? visibleBlocks[0];

  function selectTab(tab: WorkspaceTab) {
    setActiveTab(tab);
    if (tab === "materials") {
      onMaterialsSeen?.();
    }
  }

  function addSectionContext(block: ContentBlock) {
    onContextsChange((current) => addContext(current, { kind: "section", title: sectionDisplayTitleFromBlock(block) }));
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
            {tab.id === "seal" && pendingReviewCount > 0 && <i aria-label={`${pendingReviewCount} 项待处理`} />}
          </button>
        ))}
      </div>

      {activeTab === "document" && (
        <div className="document-tab">
          <JourneyStrip
            ledgers={preview.ledgers}
            productType={preview.readiness.productType ?? preview.activeProductTypes[0]}
            pendingReviewCount={requiredPendingReviewCount}
            onOpenSeal={() => selectTab("seal")}
          />
          <AttentionZone
            items={preview.attentionItems}
            busy={busy}
            readOnly={readOnly}
            onSubmit={onSubmitAttention}
            onDiscuss={onDiscussAttention}
            onReview={onReviewAttention}
          />
          <div className="document-body">
            {visibleBlocks.length === 0 ? (
              <section className="document-empty-card">
                <p>{workbenchCopy.doc.emptyDraftCard}</p>
              </section>
            ) : (
              <>
                <SectionNav groups={groups} selectedBlockId={selectedBlock?.id} onSelect={setSelectedBlockId} />
                <SectionView
                  block={selectedBlock}
                  reviewBlocks={preview.ledgers.reviewBlocks}
                  busy={busy}
                  readOnly={readOnly}
                  onDiscussSection={addSectionContext}
                  onDiscussReview={(review) =>
                    onContextsChange((current) => addContext(current, { kind: "review", id: review.id, title: review.title }))
                  }
                  onDecision={onReviewDecision}
                  onCreatePatch={onCreatePatch}
                  onEditSectionConversational={onEditSectionConversational}
                />
              </>
            )}
          </div>
        </div>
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
            onContextsChange((current) => addContext(current, { kind: "material", id: material.id, title: material.title }));
          }}
          onDeselect={onDeselectMaterial}
          onRemove={onRemoveMaterial}
        />
      )}

      {activeTab === "seal" && (
        <SealTab
          preview={preview}
          busy={busy}
          readOnly={readOnly}
          onContextsChange={onContextsChange}
          onReviewDecision={onReviewDecision}
          onApplyPatch={onApplyPatch}
          onRejectPatch={onRejectPatch}
          onRemapPatch={onRemapPatch}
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
  if (context.kind === "material" || context.kind === "review") {
    return `${context.kind}:${context.id}`;
  }
  return `${context.kind}:${context.title}`;
}
