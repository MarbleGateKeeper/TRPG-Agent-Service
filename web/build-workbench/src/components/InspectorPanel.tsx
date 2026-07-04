import { FormEvent, useState } from "react";
import { AlertTriangle, Check, Edit3, Lock, PackageCheck, X } from "lucide-react";
import {
  blockerLabel as readableBlockerLabel,
  patchStatusLabel,
  productTypeLabel,
  reviewBlockLabel,
  secondaryLabel,
  sectionLabel,
  statusLabel,
} from "../copy";
import type { PatchProposal, ProductType, Readiness, ReviewBlock, ReviewDecisionLabel } from "../types";

interface InspectorPanelProps {
  readiness: Readiness;
  productType: ProductType;
  reviewBlocks: ReviewBlock[];
  patchProposals: PatchProposal[];
  selectedReviewBlockId: string;
  reviewDecisions: Record<string, string>;
  onSelectReviewBlock: (reviewBlockId: string) => void;
  onShowReviewBlock: (reviewBlockId: string) => Promise<void>;
  onDecision: (reviewBlockId: string, decision: ReviewDecisionLabel) => Promise<void>;
  onCreatePatchProposal: (reviewBlockId: string, authorEditedMarkdown: string) => Promise<void>;
  onMapPatchProposal: (proposalId: string) => Promise<void>;
  onValidatePatchProposal: (proposalId: string) => Promise<void>;
  onApplyPatchProposal: (proposalId: string) => Promise<void>;
  onRejectPatchProposal: (proposalId: string) => Promise<void>;
  onSeal: () => Promise<void>;
  isReadOnly: boolean;
  isMutating: boolean;
  readOnlyGuidance: string;
}

function readableValue(value: unknown): string {
  if (typeof value === "string") {
    return value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => readableValue(item)).join("\n\n");
  }
  if (value && typeof value === "object") {
    return Object.entries(value as Record<string, unknown>)
      .map(([key, item]) => `${sectionLabel(key)}：${readableValue(item)}`)
      .join("\n\n");
  }
  return String(value ?? "");
}

function patchTextDefault(reviewBlock: ReviewBlock): string {
  const rendered = reviewBlock.shownMarkdown ?? reviewBlock.shownJson;
  if (rendered === undefined || rendered === null) {
    return "";
  }
  return readableValue(rendered);
}

function canApplyPatch(patch: PatchProposal): boolean {
  return patch.status === "ready" && Array.isArray(patch.structuredPatch);
}

function canRequestAiMapping(patch: PatchProposal): boolean {
  return ["drafted", "validation-failed"].includes(patch.status);
}

function canValidatePatch(patch: PatchProposal): boolean {
  return patch.status === "mapped" && Array.isArray(patch.structuredPatch);
}

function patchSummary(patch: PatchProposal): string {
  const changeCount = patch.structuredPatch?.length ?? 0;
  if (changeCount > 0 && ["mapped", "ready"].includes(patch.status)) {
    return `这条建议会更新 ${changeCount} 处内容。`;
  }
  return patchStatusLabel[patch.status] ?? statusLabel(patch.status);
}

function reviewBlockDetail(reviewBlock: ReviewBlock, primaryLabel: string): string | undefined {
  const draftPathLabel = sectionLabel(reviewBlock.draftPath.map(String).join("."));
  return secondaryLabel(primaryLabel, reviewBlock.shownMarkdown ?? draftPathLabel);
}

export default function InspectorPanel({
  readiness,
  productType,
  reviewBlocks,
  patchProposals,
  selectedReviewBlockId,
  reviewDecisions,
  onSelectReviewBlock,
  onShowReviewBlock,
  onDecision,
  onCreatePatchProposal,
  onMapPatchProposal,
  onValidatePatchProposal,
  onApplyPatchProposal,
  onRejectPatchProposal,
  onSeal,
  isReadOnly,
  isMutating,
  readOnlyGuidance,
}: InspectorPanelProps) {
  const [patchDrafts, setPatchDrafts] = useState<Record<string, string>>({});
  const [message, setMessage] = useState("");
  const disabled = isReadOnly || isMutating;
  const blockerCount = readiness.blockers.filter((blocker) => blocker.severity !== "warning").length;
  const warningCount = readiness.blockers.length - blockerCount;
  const playabilityBlockerCount = readiness.counts.playabilityBlockingIssues ?? 0;
  const playabilityWarningCount = readiness.counts.playabilityImportantWarnings ?? 0;

  async function runAction(action: () => Promise<void>, success: string) {
    setMessage("");
    try {
      await action();
      setMessage(success);
    } catch {
      setMessage("操作失败。请刷新页面，或重新从私聊链接进入。");
    }
  }

  async function submitPatch(event: FormEvent<HTMLFormElement>, reviewBlock: ReviewBlock) {
    event.preventDefault();
    const draft = (patchDrafts[reviewBlock.id] ?? patchTextDefault(reviewBlock)).trim();
    if (!draft) {
      setMessage("请先写下要修改的内容。");
      return;
    }
    await runAction(() => onCreatePatchProposal(reviewBlock.id, draft), "修改建议已生成。");
  }

  return (
    <section className="inspector-panel panel" aria-label="封包前确认">
      <div className="panel-heading">
        <div>
          <span className="eyebrow">封包前确认</span>
          <h2>确认事项</h2>
        </div>
        <Lock size={18} />
      </div>

      <div className="readiness-meter">
        <div>
          <strong>{readiness.ready ? "可以封包" : "还有待处理"}</strong>
          <span>
            已确认 {readiness.counts.confirmedReviewBlocks ?? 0}/
            {readiness.counts.requiredReviewBlocks ?? 0} 项 - 修改建议 {patchProposals.length} 条 - 待检查材料{" "}
            {readiness.materials.unverifiedArtifacts ?? 0} 个 - 玩法质量 {playabilityBlockerCount} 项必须处理，
            {playabilityWarningCount} 项重要提醒
          </span>
        </div>
        <div className={readiness.ready ? "meter-pass" : "meter-blocked"} />
      </div>

      <div className="seal-action">
        <button type="button" disabled={disabled || !readiness.ready} onClick={() => runAction(onSeal, "已请求封包。")}>
          <PackageCheck size={15} />
          封包{productTypeLabel(productType)}
        </button>
      </div>

      <div className="check-list">
        {readiness.blockers.map((blocker) => (
          <p
            className={`check-line ${blocker.severity === "warning" ? "warning" : "blocker"}`}
            key={`${blocker.reason}-${blocker.reviewBlockId ?? blocker.patchProposalId ?? blocker.materialId ?? blocker.status ?? "blocker"}`}
          >
            <AlertTriangle size={14} />
            {readableBlockerLabel(blocker)}
            {typeof blocker.message === "string" && blocker.message.trim() && typeof blocker.repairHint === "string" && blocker.repairHint.trim()
              ? ` ${blocker.repairHint}`
              : ""}
          </p>
        ))}
        {readiness.ready && (
          <p className="check-line pass">
            <Check size={14} />
            封包前必须处理的事项都已完成。
          </p>
        )}
        {!readiness.ready && (
          <p className="check-line pass">
            <Check size={14} />
            还剩 {blockerCount} 项必须处理，{warningCount} 项提醒。
          </p>
        )}
      </div>

      {message && <p className={`mutation-message ${message.includes("失败") ? "error" : ""}`}>{message}</p>}

      <div className="review-list">
        {isReadOnly && <p className="terminal-guidance">{readOnlyGuidance}</p>}
        {reviewBlocks.map((reviewBlock) => {
          const primaryLabel = reviewBlockLabel(reviewBlock);
          const detailLabel = reviewBlockDetail(reviewBlock, primaryLabel);

          return (
            <article
              className={`review-item ${reviewBlock.id === selectedReviewBlockId ? "selected" : ""} severity-${reviewBlock.required ? "blocker" : "warning"}`}
              key={reviewBlock.id}
            >
              <button type="button" onClick={() => onSelectReviewBlock(reviewBlock.id)}>
                <span>
                  <strong>{primaryLabel}</strong>
                  {detailLabel && <small>{detailLabel}</small>}
                </span>
                <em>{statusLabel(reviewDecisions[reviewBlock.id] ?? reviewBlock.status)}</em>
              </button>
              <div className="decision-row">
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => runAction(() => onShowReviewBlock(reviewBlock.id), "已标记为看过。")}
                >
                  <Lock size={14} />
                  看过
                </button>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => runAction(() => onDecision(reviewBlock.id, "accepted"), "已接受。")}
                >
                  <Check size={14} />
                  接受
                </button>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => runAction(() => onDecision(reviewBlock.id, "edited"), "已按修改接受。")}
                >
                  <Edit3 size={14} />
                  已修改
                </button>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => runAction(() => onDecision(reviewBlock.id, "rejected"), "已拒绝。")}
                >
                  <X size={14} />
                  拒绝
                </button>
              </div>
              <form className="patch-compose" onSubmit={(event) => submitPatch(event, reviewBlock)}>
                <textarea
                  value={patchDrafts[reviewBlock.id] ?? patchTextDefault(reviewBlock)}
                  disabled={disabled}
                  onChange={(event) =>
                    setPatchDrafts((current) => ({
                      ...current,
                      [reviewBlock.id]: event.target.value,
                    }))
                  }
                />
                <button type="submit" disabled={disabled}>
                  <Edit3 size={14} />
                  生成修改建议
                </button>
              </form>
            </article>
          );
        })}
      </div>

      <div className="patch-list">
        {patchProposals.map((patch) => (
          <div className="patch-row" key={patch.id}>
            <Edit3 size={15} />
            <div>
              <strong>修改建议</strong>
              <p>{patch.authorEditedMarkdown ?? patchStatusLabel[patch.status] ?? statusLabel(patch.status)}</p>
              <p className="patch-summary">{patchSummary(patch)}</p>
              <div className="patch-actions">
                {canRequestAiMapping(patch) && (
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => runAction(() => onMapPatchProposal(patch.id), "已请求 AI 映射。")}
                  >
                    请求 AI 映射
                  </button>
                )}
                {canValidatePatch(patch) && (
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => runAction(() => onValidatePatchProposal(patch.id), "修改建议已校验。")}
                  >
                    校验
                  </button>
                )}
                <button
                  type="button"
                  disabled={disabled || !canApplyPatch(patch)}
                  onClick={() => runAction(() => onApplyPatchProposal(patch.id), "修改建议已应用。")}
                >
                  应用
                </button>
                <button
                  type="button"
                  disabled={disabled || ["applied", "rejected"].includes(patch.status)}
                  onClick={() => runAction(() => onRejectPatchProposal(patch.id), "修改建议已拒绝。")}
                >
                  拒绝
                </button>
              </div>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
