import { useCallback, useEffect, useState } from "react";
import {
  applyPatchProposal,
  createPatchProposal,
  loadWorkbenchPreview,
  recordReviewBlockDecision,
  recordReviewBlockShown,
  rejectPatchProposal,
  sealWorkbench,
  sendWorkbenchMessage,
  uploadWorkbenchMaterial,
} from "./api";
import AppShell from "./components/AppShell";
import CommandBar from "./components/CommandBar";
import ContentWorkspace from "./components/ContentWorkspace";
import DownloadPanel from "./components/DownloadPanel";
import HomePage from "./components/HomePage";
import InspectorPanel from "./components/InspectorPanel";
import MaterialPanel from "./components/MaterialPanel";
import WorldLayerTree from "./components/WorldLayerTree";
import type {
  MaterialItem,
  ProductType,
  ReviewBlock,
  ReviewDecisionLabel,
  WorkbenchPreview,
  WorkbenchStatus,
} from "./types";

const terminalWorkbenchStatuses = new Set<WorkbenchStatus>(["sealed", "expired", "archived"]);

function terminalStatusGuidance(status: WorkbenchStatus): string {
  switch (status) {
    case "sealed":
      return "This workbench is sealed. Download sealed artifacts or restore/archive-create a new workbench before writing.";
    case "expired":
      return "This workbench is expired. Download retained artifacts if available, then restore/archive-create before writing.";
    case "archived":
      return "This workbench is archived. Download retained artifacts or archive-create a new workbench before writing.";
    default:
      return "";
  }
}

function isPrivateWorkbenchRoute(pathname: string): boolean {
  if (pathname.startsWith("/workbench")) {
    return true;
  }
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
  return error instanceof Error ? error.message : "Workbench action failed.";
}

export default function App() {
  const [preview, setPreview] = useState<WorkbenchPreview | null>(null);
  const [selectedLayerId, setSelectedLayerId] = useState<string>("");
  const [selectedBlockId, setSelectedBlockId] = useState<string>("");
  const [selectedMaterialId, setSelectedMaterialId] = useState<string>("");
  const [selectedReviewBlockId, setSelectedReviewBlockId] = useState<string>("");
  const [reviewDecisions, setReviewDecisions] = useState<Record<string, string>>({});
  const [commandHistory, setCommandHistory] = useState<string[]>([
    "已读取 QQ 群 build-world 启动意图，并复用同 group+owner 活跃阶段。",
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

    loadWorkbenchPreview().then((data) => {
      if (!ignore) {
        applyPreview(data);
      }
    });

    return () => {
      ignore = true;
    };
  }, [applyPreview, isWorkbenchRoute]);

  if (!isWorkbenchRoute) {
    return <HomePage />;
  }

  if (!preview) {
    return (
      <main className="loading-screen">
        <div className="loom-mark" aria-hidden="true" />
        <p>创世织机正在接线...</p>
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

  const selectedLayer =
    currentPreview.worldLayers.find((layer) => layer.id === selectedLayerId) ?? currentPreview.worldLayers[0];
  const selectedBlock =
    currentPreview.contentBlocks.find((block) => block.id === selectedBlockId) ?? currentPreview.contentBlocks[0];
  const selectedMaterial =
    sourceMaterials.find((material) => material.id === selectedMaterialId) ?? sourceMaterials[0];
  const selectedReviewBlock =
    reviewBlocks.find((reviewBlock) => reviewBlock.id === selectedReviewBlockId) ?? reviewBlocks[0];

  if (!selectedLayer || !selectedBlock || !selectedMaterial) {
    return (
      <AppShell
        session={currentPreview.session}
        readiness={currentPreview.readiness}
        stage={currentPreview.stage}
        title={currentPreview.title}
      >
        <section className="empty-workbench panel">
          <div className="loom-mark" aria-hidden="true" />
          <h1>创世织机等待材料</h1>
          <p>当前阶段还没有足够的 worldLayers、contentBlocks 或 materials 来打开完整工作台。</p>
        </section>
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
      selectedBlock ? `block=${selectedBlock.id}` : "",
      selectedMaterial ? `material=${selectedMaterial.id}` : "",
      selectedReviewBlock ? `review=${selectedReviewBlock.id}` : "",
    ]
      .filter(Boolean)
      .join(" ");

    setIsSendingCommand(true);
    setOperationStatus("Sending command to build-world stage session...");
    try {
      await sendWorkbenchMessage({
        text: command,
        selectedReviewBlockId: selectedReviewBlock?.id,
        selectedMaterialIds: selectedMaterial ? [selectedMaterial.id] : [],
      });
      setCommandHistory((history) => [`${command} - ${context}`, ...history].slice(0, 4));
      await refreshPreview();
      setOperationStatus("Command sent and preview refreshed.");
    } catch (error) {
      setOperationStatus(errorMessage(error));
      throw error;
    } finally {
      setIsSendingCommand(false);
    }
  }

  async function uploadMaterial(file: File) {
    if (isReadOnlySession) {
      return;
    }

    setIsUploadingMaterial(true);
    setOperationStatus(`Uploading ${file.name}...`);
    try {
      const upload = await uploadWorkbenchMaterial(file);
      const refreshed = await refreshPreview();
      const refreshedMaterials = materialList(refreshed);
      if (refreshedMaterials.some((material) => material.id === upload.material.id)) {
        setSelectedMaterialId(upload.material.id);
      }
      setOperationStatus(`${upload.material.title} uploaded and registered.`);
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
    setOperationStatus("Recording shown review block...");
    try {
      await recordReviewBlockShown(reviewBlockId, reviewBlockProductType(reviewBlockId));
      await refreshPreview();
      setOperationStatus("Review block shown state recorded.");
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
    setOperationStatus(`Recording review decision: ${decision}...`);
    try {
      await recordReviewBlockShown(reviewBlockId, reviewBlockProductType(reviewBlockId));
      const result = await recordReviewBlockDecision({
        reviewBlockId,
        decision,
        note: `Author marked ${decision} in the build workbench.`,
        productType: reviewBlockProductType(reviewBlockId),
      });
      setReviewDecisions((current) => ({ ...current, [reviewBlockId]: result.reviewBlock.status }));
      await refreshPreview();
      setOperationStatus(`Review block ${decision}.`);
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
    setOperationStatus("Creating patch proposal...");
    try {
      await recordReviewBlockShown(reviewBlockId, reviewBlockProductType(reviewBlockId));
      await createPatchProposal({
        reviewBlockId,
        authorEditedMarkdown,
        productType: reviewBlockProductType(reviewBlockId),
      });
      await refreshPreview();
      setOperationStatus("Patch proposal created.");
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
    setOperationStatus("Applying patch proposal...");
    try {
      await applyPatchProposal(proposalId, productType);
      await refreshPreview();
      setOperationStatus("Patch proposal applied.");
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
    setOperationStatus("Rejecting patch proposal...");
    try {
      await rejectPatchProposal(proposalId, "Rejected from build workbench.", productType);
      await refreshPreview();
      setOperationStatus("Patch proposal rejected.");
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
    setOperationStatus("Sealing workbench artifacts...");
    try {
      await sealWorkbench(productType);
      await refreshPreview();
      setOperationStatus("Workbench sealed. Downloads are ready when artifacts are present.");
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
    >
      <WorldLayerTree
        layers={currentPreview.worldLayers}
        structureTree={currentPreview.structureTree}
        contentBlocks={currentPreview.contentBlocks}
        materials={sourceMaterials}
        activeProductTypes={currentPreview.activeProductTypes}
        selectedLayerId={selectedLayer.id}
        selectedBlockId={selectedBlock.id}
        selectedMaterialId={selectedMaterial.id}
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
      />
      <aside className="right-rail" aria-label="Inspector and artifacts">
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
        selectedMaterialId={selectedMaterial.id}
        onSelectMaterial={selectMaterial}
        onUpload={uploadMaterial}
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
