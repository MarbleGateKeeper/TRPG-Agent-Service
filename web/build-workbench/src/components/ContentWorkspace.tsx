import { useMemo, useState } from "react";
import { AlertTriangle, Check, FileText, GitPullRequest, History } from "lucide-react";
import { patchStatusLabel, productTypeLabel, reviewBlockLabel, sectionLabel, statusLabel } from "../copy";
import PlayabilityPanel from "./PlayabilityPanel";
import WorldLoomGraph from "./WorldLoomGraph";
import type {
  ContentBlock,
  MaterialItem,
  PatchProposal,
  PlayabilityReadiness,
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
  playability?: PlayabilityReadiness;
}

const tabs = ["body", "playability", "structured", "diff", "versions", "sources"] as const;
type WorkspaceTab = (typeof tabs)[number];

const tabLabels: Record<WorkspaceTab, string> = {
  body: "正文",
  playability: "玩法",
  structured: "检查",
  diff: "修改建议",
  versions: "版本",
  sources: "来源",
};

function stringifyContent(value: unknown): string {
  if (Array.isArray(value)) {
    return value.map((item) => stringifyContent(item)).join("\n\n");
  }

  if (typeof value === "string") {
    return value;
  }

  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return entries
      .map(([key, item]) => `${sectionLabel(key)}：${stringifyContent(item)}`)
      .join("\n\n");
  }

  return String(value ?? "");
}

function draftRefLabel(block: ContentBlock): string {
  const { draftType, version } = block.draftRef;
  return [productTypeLabel(draftType), version === undefined ? undefined : `第 ${version} 版`]
    .filter(Boolean)
    .join(" - ") || "作品版本";
}

function validationSummary(validation: ContentBlock["validation"], status: string): string {
  if (!validation) {
    return "这段内容还没有检查记录。";
  }
  const ok = validation.ok === false ? "检查发现问题" : validation.ok === true ? "检查通过" : "等待检查";
  return `${ok}，当前状态：${statusLabel(String(validation.status ?? status))}。`;
}

function patchSummary(patch: PatchProposal): string {
  const changeCount = patch.structuredPatch?.length ?? 0;
  if (changeCount > 0 && ["mapped", "ready"].includes(patch.status)) {
    return `这条建议会更新 ${changeCount} 处内容。`;
  }
  return patchStatusLabel[patch.status] ?? statusLabel(patch.status);
}

export default function ContentWorkspace({
  block,
  layer,
  materials,
  allMaterials,
  reviewBlocks,
  patchProposals,
  versions,
  playability,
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
    <section className="content-workspace panel" aria-label="创作正文">
      <div className="workspace-title">
        <div>
          <span className="eyebrow">{productTypeLabel(layer.kind)} - {sectionLabel(block.section)}</span>
          <h1>{sectionLabel(block.section)}</h1>
        </div>
        <div className={`status-chip status-${status}`}>
          {status === "blocked" ? <AlertTriangle size={15} /> : <Check size={15} />}
          {statusLabel(status)}
        </div>
      </div>

      <WorldLoomGraph
        layer={layer}
        block={block}
        materials={materials}
        reviewBlocks={reviewBlocks}
        patchProposals={patchProposals}
      />

      <div className="tab-strip" role="tablist" aria-label="内容详情">
        {tabs.map((tab) => (
          <button
            key={tab}
            className={activeTab === tab ? "active" : ""}
            type="button"
            onClick={() => setActiveTab(tab)}
          >
            {tabLabels[tab]}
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
                <strong>内容信息</strong>
                <p>
                  {productTypeLabel(block.productType)} - {sectionLabel(block.section)} - {draftRefLabel(block)}
                </p>
              </div>
            </div>
            <div className="source-row">
              <FileText size={16} />
              <div>
                <strong>检查结果</strong>
                <p>{validationSummary(block.validation, status)}</p>
              </div>
            </div>
          </div>
        )}

        {activeTab === "playability" && <PlayabilityPanel playability={playability} />}

        {activeTab === "diff" && (
          <div className="diff-panel">
            <GitPullRequest size={18} />
            <div>
              <strong>{linkedPatches.length ? "关联的修改建议" : "没有修改建议指向这段内容。"}</strong>
              {linkedPatches.map((patch) => (
                <p key={patch.id}>{patchSummary(patch)}</p>
              ))}
              {linkedPatches.map((patch) => (
                <p key={`${patch.id}-edit`}>
                  {patch.authorEditedMarkdown ?? patchStatusLabel[patch.status] ?? statusLabel(patch.status)}
                </p>
              ))}
            </div>
          </div>
        )}

        {activeTab === "versions" && (
          <div className="version-list">
            {blockVersions.map((version) => (
              <div className="version-row current" key={`${version.draftId}-${version.version}`}>
                <History size={16} />
                <span>第 {version.version ?? "?"} 版</span>
                <strong>{productTypeLabel(version.draftType ?? block.productType)}</strong>
                <p>当前保存的版本记录。</p>
              </div>
            ))}
            {blockVersions.length === 0 && (
              <div className="version-row">
                <History size={16} />
                <span>版本</span>
                <strong>{draftRefLabel(block)}</strong>
                <p>这段内容还没有单独的版本记录。</p>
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
                  <span>{material?.title ?? "来源记录"}</span>
                  <small>{material?.fileName ?? "来源记录"}</small>
                  <strong>{statusLabel(material?.status ?? "event")}</strong>
                </div>
              );
            })}
            {linkedReviews.map((review) => (
              <div className="material-reference review-ref" key={review.id}>
                <span>{reviewBlockLabel(review)}</span>
                <small>{review.shownMarkdown ?? sectionLabel(review.draftPath.map(String).join("."))}</small>
                <strong>{review.required ? "必须确认" : statusLabel(review.status)}</strong>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
