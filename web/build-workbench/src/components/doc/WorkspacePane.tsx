import { useEffect, useMemo, useState } from "react";
import { workbenchCopy } from "../../copy.ts";
import type { ComposerContext } from "../chat/Composer.tsx";
import type { ContentBlock, ProductType, ReviewBlock, ReviewDecisionLabel, WorkbenchPreview } from "../../types";
import { findSectionBlock, sectionGroupsFromPreview } from "./documentModel.ts";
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
  onCreatePatch: (reviewBlockId: string, authorEditedMarkdown: string, productType?: ProductType) => Promise<void> | void;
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
  onCreatePatch,
}: WorkspacePaneProps) {
  const groups = useMemo(() => sectionGroupsFromPreview(preview), [preview]);
  const initialBlockId = preview.contentBlocks[0]?.id;
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("document");
  const [selectedBlockId, setSelectedBlockId] = useState(initialBlockId);
  const pendingReviewCount = useMemo(
    () => groups.reduce((count, group) => count + group.sections.reduce((inner, section) => inner + section.reviewCount, 0), 0),
    [groups],
  );

  useEffect(() => {
    if (!selectedBlockId && initialBlockId) {
      setSelectedBlockId(initialBlockId);
    }
  }, [initialBlockId, selectedBlockId]);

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

  const selectedBlock = preview.contentBlocks.find((block) => block.id === selectedBlockId) ?? preview.contentBlocks[0];

  function selectTab(tab: WorkspaceTab) {
    setActiveTab(tab);
    if (tab === "materials") {
      onMaterialsSeen?.();
    }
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
          <SectionNav groups={groups} selectedBlockId={selectedBlock?.id} onSelect={setSelectedBlockId} />
          <SectionView
            block={selectedBlock}
            reviewBlocks={preview.ledgers.reviewBlocks}
            busy={busy}
            readOnly={readOnly}
            onDiscussSection={(block) =>
              onContextsChange((current) => addContext(current, { kind: "section", title: block.title || block.section }))
            }
            onDiscussReview={(review) =>
              onContextsChange((current) => addContext(current, { kind: "review", id: review.id, title: review.title }))
            }
            onDecision={onReviewDecision}
            onCreatePatch={onCreatePatch}
          />
        </div>
      )}

      {activeTab === "materials" && (
        <section className="workspace-placeholder-tab">
          <p>{workbenchCopy.doc.materialsPlaceholder}</p>
        </section>
      )}

      {activeTab === "seal" && (
        <section className="workspace-placeholder-tab">
          <p>{workbenchCopy.doc.sealPlaceholder}</p>
        </section>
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
