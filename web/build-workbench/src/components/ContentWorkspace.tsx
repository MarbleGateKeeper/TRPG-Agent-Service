import { useMemo, useState } from "react";
import { AlertTriangle, Check, FileText, GitPullRequest, History } from "lucide-react";
import WorldLoomGraph from "./WorldLoomGraph";
import type {
  ContentBlock,
  MaterialItem,
  PatchProposal,
  ReviewBlock,
  WorkbenchVersion,
  WorldLayer,
} from "../types";

interface ContentWorkspaceProps {
  block: ContentBlock;
  layer: WorldLayer;
  materials: MaterialItem[];
  allMaterials: MaterialItem[];
  reviewBlocks: ReviewBlock[];
  patchProposals: PatchProposal[];
  versions: WorkbenchVersion[];
}

const tabs = ["body", "structured", "diff", "versions", "sources"] as const;
type WorkspaceTab = (typeof tabs)[number];

function stringifyContent(value: unknown): string {
  if (Array.isArray(value)) {
    return value.map((item) => stringifyContent(item)).join("\n\n");
  }

  if (typeof value === "string") {
    return value;
  }

  return JSON.stringify(value, null, 2);
}

function formatJson(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

function pathLabel(path: Array<string | number>): string {
  return path.map(String).join(".");
}

function draftRefLabel(block: ContentBlock): string {
  const { draftId, draftType, version } = block.draftRef;
  return [draftType, draftId, version === undefined ? undefined : `v${version}`].filter(Boolean).join(" · ");
}

export default function ContentWorkspace({
  block,
  layer,
  materials,
  allMaterials,
  reviewBlocks,
  patchProposals,
  versions,
}: ContentWorkspaceProps) {
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("body");
  const linkedReviews = useMemo(
    () =>
      reviewBlocks.filter(
        (review) =>
          review.draftId === block.draftRef.draftId && review.draftPath.map(String).join(".") === block.section,
      ),
    [block.draftRef.draftId, block.section, reviewBlocks],
  );
  const linkedPatches = useMemo(
    () =>
      patchProposals.filter(
        (patch) =>
          (patch.baseDraftId === block.draftRef.draftId &&
            patch.baseDraftPath.map(String).join(".") === block.section) ||
          linkedReviews.some((review) => review.id === patch.reviewBlockId),
      ),
    [block.draftRef.draftId, block.section, linkedReviews, patchProposals],
  );
  const blockVersions = useMemo(
    () => versions.filter((version) => version.draftId === block.draftRef.draftId),
    [block.draftRef.draftId, versions],
  );
  const status = String(block.validation?.status ?? "draft");
  const body = stringifyContent(block.content);

  return (
    <section className="content-workspace panel" aria-label="Content workspace">
      <div className="workspace-title">
        <div>
          <span className="eyebrow">{layer.title} · {block.section}</span>
          <h1>{block.title}</h1>
        </div>
        <div className={`status-chip status-${status}`}>
          {status === "blocked" ? <AlertTriangle size={15} /> : <Check size={15} />}
          {status}
        </div>
      </div>

      <WorldLoomGraph
        layer={layer}
        block={block}
        materials={materials}
        reviewBlocks={reviewBlocks}
        patchProposals={patchProposals}
      />

      <div className="tab-strip" role="tablist" aria-label="Content detail tabs">
        {tabs.map((tab) => (
          <button
            key={tab}
            className={activeTab === tab ? "active" : ""}
            type="button"
            onClick={() => setActiveTab(tab)}
          >
            {tab}
          </button>
        ))}
      </div>

      <div className="workspace-detail">
        {activeTab === "body" && (
          <article className="markdown-body">
            {body.split(/\n{2,}/).map((paragraph) => (
              <p key={paragraph}>{paragraph}</p>
            ))}
          </article>
        )}

        {activeTab === "structured" && (
          <div className="structured-list">
            <div className="source-row">
              <FileText size={16} />
              <div>
                <strong>ContentBlock JSON</strong>
                <pre>{formatJson(block)}</pre>
              </div>
            </div>
            {block.validation && (
              <div className="source-row">
                <FileText size={16} />
                <div>
                  <strong>validation</strong>
                  <pre>{formatJson(block.validation)}</pre>
                </div>
              </div>
            )}
          </div>
        )}

        {activeTab === "diff" && (
          <div className="diff-panel">
            <GitPullRequest size={18} />
            <div>
              <strong>{linkedPatches.length ? "PatchProposal structuredPatch" : "No patch proposal targets this block."}</strong>
              {linkedPatches.map((patch) => (
                <code key={patch.id}>
                  {(patch.structuredPatch ?? []).map((operation) => `${operation.op} ${operation.path}`).join(" · ")}
                </code>
              ))}
              {linkedPatches.map((patch) => (
                <p key={`${patch.id}-edit`}>{patch.authorEditedMarkdown ?? patch.status}</p>
              ))}
            </div>
          </div>
        )}

        {activeTab === "versions" && (
          <div className="version-list">
            {blockVersions.map((version) => (
              <div className="version-row current" key={`${version.draftId}-${version.version}`}>
                <History size={16} />
                <span>v{version.version ?? "?"}</span>
                <strong>{version.draftType ?? block.productType}</strong>
                <p>{version.draftId ?? "No draft id returned."}</p>
              </div>
            ))}
            {blockVersions.length === 0 && (
              <div className="version-row">
                <History size={16} />
                <span>v?</span>
                <strong>{draftRefLabel(block)}</strong>
                <p>No version row was returned for this draft.</p>
              </div>
            )}
          </div>
        )}

        {activeTab === "sources" && (
          <div className="source-materials">
            {block.sourceEventIds.map((sourceEventId) => {
              const material = allMaterials.find((item) => item.id === sourceEventId || item.sourceEventIds?.includes(sourceEventId));

              return (
                <div className="material-reference" key={sourceEventId}>
                  <span>{material?.title ?? sourceEventId}</span>
                  <small>{material?.fileName ?? "sourceEventId"}</small>
                  <strong>{material?.status ?? "event"}</strong>
                </div>
              );
            })}
            {linkedReviews.map((review) => (
              <div className="material-reference review-ref" key={review.id}>
                <span>{review.title}</span>
                <small>{review.shownMarkdown ?? pathLabel(review.draftPath)}</small>
                <strong>{review.required ? "required" : review.status}</strong>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
