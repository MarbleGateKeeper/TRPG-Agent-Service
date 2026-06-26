import { useEffect, useState } from "react";
import { loadWorkbenchPreview } from "./api";
import AppShell from "./components/AppShell";
import CommandBar from "./components/CommandBar";
import ContentWorkspace from "./components/ContentWorkspace";
import DownloadPanel from "./components/DownloadPanel";
import HomePage from "./components/HomePage";
import InspectorPanel from "./components/InspectorPanel";
import MaterialPanel from "./components/MaterialPanel";
import WorldLayerTree from "./components/WorldLayerTree";
import type { MaterialItem, WorkbenchPreview, WorkbenchStatus } from "./types";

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

  const isWorkbenchRoute = isPrivateWorkbenchRoute(window.location.pathname);

  useEffect(() => {
    if (!isWorkbenchRoute) {
      return;
    }

    let ignore = false;

    loadWorkbenchPreview().then((data) => {
      if (ignore) {
        return;
      }

      const materials = data.materials?.length ? data.materials : data.sourceMaterials;

      setPreview(data);
      setSelectedLayerId(data.worldLayers[0]?.id ?? "");
      setSelectedBlockId(data.contentBlocks[0]?.id ?? "");
      setSelectedMaterialId(materials[0]?.id ?? "");
      setSelectedReviewBlockId(data.ledgers.reviewBlocks[0]?.id ?? "");
      setReviewDecisions(
        Object.fromEntries(
          data.ledgers.reviewBlocks.map((block) => [block.id, block.decisions[0]?.label ?? block.status]),
        ),
      );
    });

    return () => {
      ignore = true;
    };
  }, [isWorkbenchRoute]);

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
  const sourceMaterials = currentPreview.materials?.length ? currentPreview.materials : currentPreview.sourceMaterials;
  const reviewBlocks = currentPreview.ledgers.reviewBlocks;
  const patchProposals = currentPreview.ledgers.patchProposals;
  const sessionStatus = currentPreview.session.status;
  const isReadOnlySession = terminalWorkbenchStatuses.has(sessionStatus);
  const readOnlyGuidance = terminalStatusGuidance(sessionStatus);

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

  function updateReviewDecision(reviewBlockId: string, decision: string) {
    if (isReadOnlySession) {
      return;
    }
    setReviewDecisions((current) => ({ ...current, [reviewBlockId]: decision }));
    setSelectedReviewBlockId(reviewBlockId);
  }

  function submitCommand(command: string) {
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

    setCommandHistory((history) => [`${command} · ${context}`, ...history].slice(0, 4));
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
        <InspectorPanel
          readiness={currentPreview.readiness}
          reviewBlocks={reviewBlocks}
          patchProposals={patchProposals}
          selectedReviewBlockId={selectedReviewBlock?.id ?? ""}
          reviewDecisions={reviewDecisions}
          onSelectReviewBlock={setSelectedReviewBlockId}
          onDecision={updateReviewDecision}
          isReadOnly={isReadOnlySession}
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
        isReadOnly={isReadOnlySession}
        readOnlyGuidance={readOnlyGuidance}
      />
      <CommandBar
        selectedBlock={selectedBlock}
        selectedMaterial={selectedMaterial}
        selectedReviewBlock={selectedReviewBlock}
        commandHistory={commandHistory}
        onSubmit={submitCommand}
        isReadOnly={isReadOnlySession}
        readOnlyGuidance={readOnlyGuidance}
      />
    </AppShell>
  );
}
