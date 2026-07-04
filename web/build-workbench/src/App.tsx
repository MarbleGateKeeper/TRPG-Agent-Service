import { useCallback, useEffect, useState } from "react";
import {
  applyPatchProposal,
  createPatchProposal,
  deselectWorkbenchMaterial,
  loadWorkbenchPreview,
  mapPatchProposalViaAi,
  recordReviewBlockDecision,
  recordReviewBlockShown,
  removeWorkbenchMaterial,
  rejectPatchProposal,
  sealWorkbench,
  sendWorkbenchMessage,
  uploadWorkbenchMaterial,
  validatePatchProposal,
} from "./api";
import AppShell from "./components/AppShell";
import CommandBar from "./components/CommandBar";
import ContentWorkspace from "./components/ContentWorkspace";
import DownloadPanel from "./components/DownloadPanel";
import HomePage from "./components/HomePage";
import InspectorPanel from "./components/InspectorPanel";
import MaterialPanel from "./components/MaterialPanel";
import WorldLayerTree from "./components/WorldLayerTree";
import { apiErrorMessage, productTypeLabel, reviewBlockLabel, sectionLabel } from "./copy";
import type {
  MaterialItem,
  ProductType,
  ReviewBlock,
  ReviewDecisionLabel,
  WorkbenchPreview,
  WorkbenchSession,
  WorkbenchStatus,
} from "./types";

const terminalWorkbenchStatuses = new Set<WorkbenchStatus>(["sealed", "expired", "archived"]);

function terminalStatusGuidance(status: WorkbenchStatus): string {
  switch (status) {
    case "sealed":
      return "这个工作台已经封包。你可以下载成果；如果要继续写新版本，请重新创建工作台。";
    case "expired":
      return "这个工作台已经过期。还能下载的成果请先下载；如果要继续创作，请重新创建工作台。";
    case "archived":
      return "这个工作台已经归档。你可以下载保留的成果；如果要继续创作，请重新创建工作台。";
    default:
      return "";
  }
}

function isPrivateWorkbenchRoute(pathname: string): boolean {
  if (!pathname.startsWith("/build-workbench/")) {
    return false;
  }

  const segment = pathname.slice("/build-workbench/".length).split("/")[0];
  return Boolean(segment) && segment !== "api" && segment !== "assets";
}

function materialList(preview: WorkbenchPreview): MaterialItem[] {
  return preview.materials?.length ? preview.materials : preview.sourceMaterials;
}

function latestReviewDecision(reviewBlock: ReviewBlock): string {
  const latest = reviewBlock.decisions[reviewBlock.decisions.length - 1];
  return latest?.decision ?? latest?.label ?? reviewBlock.status;
}

function errorMessage(error: unknown): string {
  return apiErrorMessage(error instanceof Error ? error.message : String(error ?? ""));
}

function pendingLaunchIntentText(preview: WorkbenchPreview): string {
  const intent = preview.session.pendingLaunchIntent;
  if (typeof intent === "string") {
    return intent;
  }
  if (intent && typeof intent === "object" && typeof intent.text === "string") {
    return intent.text;
  }
  return "";
}

function formatDateTime(value?: string): string {
  if (!value) return "保留期结束";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function sessionLifecycleGuidance(session: WorkbenchSession): string[] {
  const guidance = ["这个创作台会在长时间没有操作后自动关闭。封包完成后，成果会保留一段时间供你下载。"];
  if (session.status === "sealed" && session.artifactRetentionExpiresAt) {
    guidance.push(
      `成果保留至 ${formatDateTime(session.artifactRetentionExpiresAt)}。在此之前，你可以用这条链接查看和下载。`,
    );
  }
  return guidance;
}

function publicReplies(result: unknown): string[] {
  if (!result || typeof result !== "object") {
    return [];
  }
  const replies = (result as { publicReplies?: unknown }).publicReplies;
  return Array.isArray(replies) ? replies.filter((item): item is string => typeof item === "string") : [];
}

export default function App() {
  const [preview, setPreview] = useState<WorkbenchPreview | null>(null);
  const [loadError, setLoadError] = useState<string>("");
  const [selectedLayerId, setSelectedLayerId] = useState<string>("");
  const [selectedBlockId, setSelectedBlockId] = useState<string>("");
  const [selectedMaterialId, setSelectedMaterialId] = useState<string>("");
  const [selectedReviewBlockId, setSelectedReviewBlockId] = useState<string>("");
  const [reviewDecisions, setReviewDecisions] = useState<Record<string, string>>({});
  const [commandHistory, setCommandHistory] = useState<string[]>([
    "已读取 QQ 群里的创作请求，并为发起者打开作者工作台。",
  ]);
  const [operationStatus, setOperationStatus] = useState<string>("");
  const [isSendingCommand, setIsSendingCommand] = useState(false);
  const [isUploadingMaterial, setIsUploadingMaterial] = useState(false);
  const [isReviewMutating, setIsReviewMutating] = useState(false);

  const isWorkbenchRoute = isPrivateWorkbenchRoute(window.location.pathname);

  const applyPreview = useCallback((data: WorkbenchPreview) => {
    const materials = materialList(data);

    setPreview(data);
    setSelectedLayerId((current) =>
      data.worldLayers.some((layer) => layer.id === current) ? current : data.worldLayers[0]?.id ?? "",
    );
    setSelectedBlockId((current) =>
      data.contentBlocks.some((block) => block.id === current) ? current : data.contentBlocks[0]?.id ?? "",
    );
    setSelectedMaterialId((current) =>
      materials.some((material) => material.id === current) ? current : materials[0]?.id ?? "",
    );
    setSelectedReviewBlockId((current) =>
      data.ledgers.reviewBlocks.some((block) => block.id === current)
        ? current
        : data.ledgers.reviewBlocks[0]?.id ?? "",
    );
    setReviewDecisions(
      Object.fromEntries(data.ledgers.reviewBlocks.map((block) => [block.id, latestReviewDecision(block)])),
    );
  }, []);

  const refreshPreview = useCallback(async () => {
    const data = await loadWorkbenchPreview();
    applyPreview(data);
    return data;
  }, [applyPreview]);

  useEffect(() => {
    if (!isWorkbenchRoute) {
      return;
    }

    let ignore = false;

    loadWorkbenchPreview()
      .then((data) => {
        if (!ignore) {
          setLoadError("");
          applyPreview(data);
        }
      })
      .catch((error) => {
        if (!ignore) {
          setLoadError(errorMessage(error));
        }
      });

    return () => {
      ignore = true;
    };
  }, [applyPreview, isWorkbenchRoute]);

  if (!isWorkbenchRoute) {
    return <HomePage />;
  }

  if (loadError) {
    return (
      <main className="loading-screen">
        <div className="loom-mark" aria-hidden="true" />
        <h1>无法进入创世织机</h1>
        <p>{loadError}</p>
      </main>
    );
  }

  if (!preview) {
    return (
      <main className="loading-screen">
        <div className="loom-mark" aria-hidden="true" />
        <p>创世织机正在打开...</p>
      </main>
    );
  }

  const currentPreview = preview;
  const sourceMaterials = materialList(currentPreview);
  const reviewBlocks = currentPreview.ledgers.reviewBlocks;
  const patchProposals = currentPreview.ledgers.patchProposals;
  const sessionStatus = currentPreview.session.status;
  const isReadOnlySession = terminalWorkbenchStatuses.has(sessionStatus);
  const readOnlyGuidance = terminalStatusGuidance(sessionStatus);
  const productType: ProductType = currentPreview.readiness.productType ?? currentPreview.activeProductTypes[0] ?? "scenario";
  const productLabel = productTypeLabel(productType);
  const pendingIntentText = pendingLaunchIntentText(currentPreview);
  const sessionGuidance = sessionLifecycleGuidance(currentPreview.session);

  const selectedLayer =
    currentPreview.worldLayers.find((layer) => layer.id === selectedLayerId) ?? currentPreview.worldLayers[0];
  const selectedBlock =
    currentPreview.contentBlocks.find((block) => block.id === selectedBlockId) ?? currentPreview.contentBlocks[0];
  const selectedMaterial =
    sourceMaterials.find((material) => material.id === selectedMaterialId) ?? sourceMaterials[0];
  const selectedReviewBlock =
    reviewBlocks.find((reviewBlock) => reviewBlock.id === selectedReviewBlockId) ?? reviewBlocks[0];

  if (!selectedLayer || !selectedBlock) {
    return (
      <AppShell
        session={currentPreview.session}
        readiness={currentPreview.readiness}
        stage={currentPreview.stage}
        title={currentPreview.title}
        sessionGuidance={sessionGuidance}
      >
        <section className="empty-workbench panel">
          <div className="loom-mark" aria-hidden="true" />
          <h1>开始创作</h1>
          <p>
            先把你想创作的世界、剧本或规则写在下方输入框里。你也可以先上传设定、地图、笔记或参考文件，创世织机会根据这些材料继续整理。
          </p>
          {pendingIntentText && !isReadOnlySession && (
            <div className="empty-workbench-intent">
              <span>你刚才想创作：</span>
              <blockquote>{pendingIntentText}</blockquote>
              <button type="button" disabled={isSendingCommand} onClick={submitPendingIntent}>
                开始整理设定
              </button>
            </div>
          )}
        </section>
        <aside className="right-rail" aria-label="确认和下载">
          {operationStatus && <p className="mutation-message">{operationStatus}</p>}
          <InspectorPanel
            readiness={currentPreview.readiness}
            productType={productType}
            reviewBlocks={reviewBlocks}
            patchProposals={patchProposals}
            selectedReviewBlockId={selectedReviewBlock?.id ?? ""}
            reviewDecisions={reviewDecisions}
            onSelectReviewBlock={setSelectedReviewBlockId}
            onShowReviewBlock={showReviewBlock}
            onDecision={updateReviewDecision}
            onCreatePatchProposal={createReviewPatch}
            onMapPatchProposal={mapExistingPatch}
            onValidatePatchProposal={validateExistingPatch}
            onApplyPatchProposal={applyExistingPatch}
            onRejectPatchProposal={rejectExistingPatch}
            onSeal={sealCurrentWorkbench}
            isReadOnly={isReadOnlySession}
            isMutating={isReviewMutating}
            readOnlyGuidance={readOnlyGuidance}
          />
          <DownloadPanel
            downloads={currentPreview.downloads}
            readiness={currentPreview.readiness}
            session={currentPreview.session}
            readOnlyGuidance={readOnlyGuidance}
          />
        </aside>
        <MaterialPanel
          materials={sourceMaterials}
          selectedMaterialId={selectedMaterial?.id ?? ""}
          onSelectMaterial={selectMaterial}
          onUpload={uploadMaterial}
          onDeselect={deselectMaterial}
          onRemove={removeMaterial}
          isReadOnly={isReadOnlySession}
          isUploading={isUploadingMaterial}
          readOnlyGuidance={readOnlyGuidance}
        />
        <CommandBar
          selectedBlock={selectedBlock}
          selectedMaterial={selectedMaterial}
          selectedReviewBlock={selectedReviewBlock}
          commandHistory={commandHistory}
          onSubmit={submitCommand}
          isReadOnly={isReadOnlySession}
          isSubmitting={isSendingCommand}
          readOnlyGuidance={readOnlyGuidance}
        />
      </AppShell>
    );
  }

  const activeMaterials = sourceMaterials.filter((material) => {
    const eventIds = material.sourceEventIds ?? [];
    return (
      selectedBlock.sourceEventIds.includes(material.id) ||
      eventIds.some((eventId) => selectedBlock.sourceEventIds.includes(eventId))
    );
  });

  function selectMaterial(material: MaterialItem) {
    setSelectedMaterialId(material.id);
    const linkedBlock = currentPreview.contentBlocks.find((block) => {
      const eventIds = material.sourceEventIds ?? [];
      return block.sourceEventIds.includes(material.id) || eventIds.some((eventId) => block.sourceEventIds.includes(eventId));
    });

    if (linkedBlock) {
      setSelectedBlockId(linkedBlock.id);
      const linkedLayer = currentPreview.worldLayers.find((layer) => layer.materialId === material.id);
      if (linkedLayer) {
        setSelectedLayerId(linkedLayer.id);
      }
    }
  }

  function reviewBlockProductType(reviewBlockId: string): ProductType {
    return reviewBlocks.find((reviewBlock) => reviewBlock.id === reviewBlockId)?.productType ?? productType;
  }

  async function submitCommand(command: string) {
    if (isReadOnlySession) {
      return;
    }

    const context = [
      selectedBlock ? `正在查看：${sectionLabel(selectedBlock.section)}` : "",
      selectedMaterial ? `材料：${selectedMaterial.title}` : "",
      selectedReviewBlock ? `确认项：${reviewBlockLabel(selectedReviewBlock)}` : "",
    ]
      .filter(Boolean)
      .join(" / ");

    setIsSendingCommand(true);
    setOperationStatus("正在交给创世织机处理...");
    try {
      const response = await sendWorkbenchMessage({
        text: command,
        selectedReviewBlockId: selectedReviewBlock?.id,
        selectedMaterialIds: selectedMaterial ? [selectedMaterial.id] : [],
      });
      setCommandHistory((history) => [`${command}${context ? ` - ${context}` : ""}`, ...history].slice(0, 4));
      if (response.preview) {
        applyPreview(response.preview);
      } else {
        await refreshPreview();
      }
      const replies = publicReplies(response.result);
      if (response.processing?.workspaceChanged) {
        setOperationStatus(response.processing.authorMessage ?? replies[0] ?? "我已经把这次想法整理进创作台。");
      } else {
        setOperationStatus(
          response.processing?.authorMessage ??
            replies[0] ??
            "我已经收到这次想法，但暂时没有生成新的草稿。你可以补充更多设定、目标或参考材料。",
        );
      }
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsSendingCommand(false);
    }
  }

  async function submitPendingIntent() {
    try {
      await submitCommand(pendingIntentText);
    } catch {
      // submitCommand already shows the author-facing failure message.
    }
  }

  async function uploadMaterial(file: File) {
    if (isReadOnlySession) {
      return;
    }

    setIsUploadingMaterial(true);
    setOperationStatus(`正在上传 ${file.name}...`);
    try {
      const upload = await uploadWorkbenchMaterial(file);
      const refreshed = await refreshPreview();
      const refreshedMaterials = materialList(refreshed);
      if (refreshedMaterials.some((material) => material.id === upload.material.id)) {
        setSelectedMaterialId(upload.material.id);
      }
      setOperationStatus(`${upload.material.title} 已上传并加入材料区。`);
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsUploadingMaterial(false);
    }
  }

  async function deselectMaterial(materialId: string) {
    if (isReadOnlySession) {
      return;
    }

    setIsUploadingMaterial(true);
    setOperationStatus("正在取消选择材料...");
    try {
      await deselectWorkbenchMaterial(materialId);
      await refreshPreview();
      setOperationStatus("材料已取消选择。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsUploadingMaterial(false);
    }
  }

  async function removeMaterial(materialId: string) {
    if (isReadOnlySession) {
      return;
    }

    setIsUploadingMaterial(true);
    setOperationStatus("正在移除材料...");
    try {
      await removeWorkbenchMaterial(materialId);
      const refreshed = await refreshPreview();
      const refreshedMaterials = materialList(refreshed);
      if (!refreshedMaterials.some((material) => material.id === materialId)) {
        setSelectedMaterialId(refreshedMaterials[0]?.id ?? "");
      }
      setOperationStatus("材料已移除。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsUploadingMaterial(false);
    }
  }

  async function showReviewBlock(reviewBlockId: string) {
    if (isReadOnlySession) {
      return;
    }

    setIsReviewMutating(true);
    setSelectedReviewBlockId(reviewBlockId);
    setOperationStatus("正在记录这条确认项已查看...");
    try {
      await recordReviewBlockShown(reviewBlockId, reviewBlockProductType(reviewBlockId));
      await refreshPreview();
      setOperationStatus("已记录为看过。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsReviewMutating(false);
    }
  }

  async function updateReviewDecision(reviewBlockId: string, decision: ReviewDecisionLabel) {
    if (isReadOnlySession) {
      return;
    }

    setIsReviewMutating(true);
    setSelectedReviewBlockId(reviewBlockId);
    setOperationStatus("正在记录你的确认结果...");
    try {
      await recordReviewBlockShown(reviewBlockId, reviewBlockProductType(reviewBlockId));
      const result = await recordReviewBlockDecision({
        reviewBlockId,
        decision,
        note: `作者在创世织机中选择：${decision}`,
        productType: reviewBlockProductType(reviewBlockId),
      });
      setReviewDecisions((current) => ({ ...current, [reviewBlockId]: result.reviewBlock.status }));
      await refreshPreview();
      setOperationStatus("确认结果已记录。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsReviewMutating(false);
    }
  }

  async function createReviewPatch(reviewBlockId: string, authorEditedMarkdown: string) {
    if (isReadOnlySession) {
      return;
    }

    setIsReviewMutating(true);
    setSelectedReviewBlockId(reviewBlockId);
    setOperationStatus("正在生成修改建议...");
    try {
      await recordReviewBlockShown(reviewBlockId, reviewBlockProductType(reviewBlockId));
      await createPatchProposal({
        reviewBlockId,
        authorEditedMarkdown,
        productType: reviewBlockProductType(reviewBlockId),
      });
      await refreshPreview();
      setOperationStatus("修改建议已生成。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsReviewMutating(false);
    }
  }

  async function applyExistingPatch(proposalId: string) {
    if (isReadOnlySession) {
      return;
    }

    setIsReviewMutating(true);
    setOperationStatus("正在应用修改建议...");
    try {
      await applyPatchProposal(proposalId, productType);
      await refreshPreview();
      setOperationStatus("修改建议已应用。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsReviewMutating(false);
    }
  }

  async function mapExistingPatch(proposalId: string) {
    if (isReadOnlySession) {
      return;
    }

    setIsReviewMutating(true);
    setOperationStatus("正在请求创世织机映射修改建议...");
    try {
      const response = await mapPatchProposalViaAi(proposalId);
      if (response.preview) {
        applyPreview(response.preview);
      } else {
        await refreshPreview();
      }
      setOperationStatus(response.processing?.authorMessage ?? "修改建议已请求映射。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsReviewMutating(false);
    }
  }

  async function validateExistingPatch(proposalId: string) {
    if (isReadOnlySession) {
      return;
    }

    setIsReviewMutating(true);
    setOperationStatus("正在校验修改建议...");
    try {
      await validatePatchProposal(proposalId, productType);
      await refreshPreview();
      setOperationStatus("修改建议已校验。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsReviewMutating(false);
    }
  }

  async function rejectExistingPatch(proposalId: string) {
    if (isReadOnlySession) {
      return;
    }

    setIsReviewMutating(true);
    setOperationStatus("正在拒绝修改建议...");
    try {
      await rejectPatchProposal(proposalId, "作者在创世织机中拒绝这条修改建议。", productType);
      await refreshPreview();
      setOperationStatus("修改建议已拒绝。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsReviewMutating(false);
    }
  }

  async function sealCurrentWorkbench() {
    if (isReadOnlySession || currentPreview.readiness.ready !== true) {
      return;
    }

    setIsReviewMutating(true);
    setOperationStatus(`正在封包${productLabel}...`);
    try {
      const sealed = await sealWorkbench(productType);
      if (sealed.preview) {
        applyPreview(sealed.preview);
      } else {
        await refreshPreview();
      }
      setOperationStatus("封包完成。生成的成果会出现在下载区。");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsReviewMutating(false);
    }
  }

  return (
    <AppShell
      session={currentPreview.session}
      readiness={currentPreview.readiness}
      stage={currentPreview.stage}
      title={currentPreview.title}
      sessionGuidance={sessionGuidance}
    >
      <WorldLayerTree
        layers={currentPreview.worldLayers}
        structureTree={currentPreview.structureTree}
        contentBlocks={currentPreview.contentBlocks}
        materials={sourceMaterials}
        activeProductTypes={currentPreview.activeProductTypes}
        selectedLayerId={selectedLayer.id}
        selectedBlockId={selectedBlock.id}
        selectedMaterialId={selectedMaterial?.id ?? ""}
        onSelectLayer={setSelectedLayerId}
        onSelectBlock={setSelectedBlockId}
        onSelectMaterial={(materialId) => {
          const material = sourceMaterials.find((item) => item.id === materialId);
          if (material) {
            selectMaterial(material);
          }
        }}
      />
      <ContentWorkspace
        block={selectedBlock}
        layer={selectedLayer}
        materials={activeMaterials}
        allMaterials={sourceMaterials}
        reviewBlocks={reviewBlocks}
        patchProposals={patchProposals}
        versions={currentPreview.versions}
        playability={currentPreview.readiness.playability}
      />
      <aside className="right-rail" aria-label="确认和下载">
        {operationStatus && <p className="mutation-message">{operationStatus}</p>}
        <InspectorPanel
          readiness={currentPreview.readiness}
          productType={productType}
          reviewBlocks={reviewBlocks}
          patchProposals={patchProposals}
          selectedReviewBlockId={selectedReviewBlock?.id ?? ""}
          reviewDecisions={reviewDecisions}
          onSelectReviewBlock={setSelectedReviewBlockId}
          onShowReviewBlock={showReviewBlock}
          onDecision={updateReviewDecision}
          onCreatePatchProposal={createReviewPatch}
          onMapPatchProposal={mapExistingPatch}
          onValidatePatchProposal={validateExistingPatch}
          onApplyPatchProposal={applyExistingPatch}
          onRejectPatchProposal={rejectExistingPatch}
          onSeal={sealCurrentWorkbench}
          isReadOnly={isReadOnlySession}
          isMutating={isReviewMutating}
          readOnlyGuidance={readOnlyGuidance}
        />
        <DownloadPanel
          downloads={currentPreview.downloads}
          readiness={currentPreview.readiness}
          session={currentPreview.session}
          readOnlyGuidance={readOnlyGuidance}
        />
      </aside>
      <MaterialPanel
        materials={sourceMaterials}
        selectedMaterialId={selectedMaterial?.id ?? ""}
        onSelectMaterial={selectMaterial}
        onUpload={uploadMaterial}
        onDeselect={deselectMaterial}
        onRemove={removeMaterial}
        isReadOnly={isReadOnlySession}
        isUploading={isUploadingMaterial}
        readOnlyGuidance={readOnlyGuidance}
      />
      <CommandBar
        selectedBlock={selectedBlock}
        selectedMaterial={selectedMaterial}
        selectedReviewBlock={selectedReviewBlock}
        commandHistory={commandHistory}
        onSubmit={submitCommand}
        isReadOnly={isReadOnlySession}
        isSubmitting={isSendingCommand}
        readOnlyGuidance={readOnlyGuidance}
      />
    </AppShell>
  );
}
