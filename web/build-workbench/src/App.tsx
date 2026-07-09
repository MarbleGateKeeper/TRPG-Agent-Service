import { useState } from "react";
import { archiveAndCreateWorkbench } from "./api/sessions.ts";
import ConversationPane from "./components/chat/ConversationPane";
import type { ComposerContext } from "./components/chat/Composer";
import { sectionDisplayTitle } from "./components/doc/documentModel";
import WorkspacePane from "./components/doc/WorkspacePane";
import HomePage from "./components/HomePage";
import WorkbenchShell from "./components/shell/WorkbenchShell";
import { apiErrorMessage, terminalStatusGuidance, workbenchCopy } from "./copy";
import { useWorkbench } from "./state/useWorkbench";
import type { WorkbenchStatus, WorkbenchSession } from "./types";

const terminalWorkbenchStatuses = new Set<WorkbenchStatus>(["sealed", "expired", "archived"]);

function isPrivateWorkbenchRoute(pathname: string): boolean {
  if (!pathname.startsWith("/build-workbench/")) {
    return false;
  }

  const segment = pathname.slice("/build-workbench/".length).split("/")[0];
  return Boolean(segment) && segment !== "api" && segment !== "assets";
}

export default function App() {
  if (!isPrivateWorkbenchRoute(window.location.pathname)) {
    return <HomePage />;
  }

  return <WorkbenchRoute />;
}

function WorkbenchRoute() {
  const workbench = useWorkbench();
  const [composerContexts, setComposerContexts] = useState<ComposerContext[]>([]);
  const [jumpTarget, setJumpTarget] = useState("");
  const [materialsDirty, setMaterialsDirty] = useState(false);
  const [restartBusy, setRestartBusy] = useState(false);
  const [composerFocusSignal, setComposerFocusSignal] = useState(0);

  async function restartWorkbench() {
    if (restartBusy || !window.confirm(workbenchCopy.restartConfirm)) {
      return;
    }
    setRestartBusy(true);
    try {
      const { session } = await archiveAndCreateWorkbench();
      window.location.href = `/build-workbench/${encodeURIComponent(session.stageSessionId)}`;
    } catch (error) {
      setRestartBusy(false);
      window.alert(
        `${workbenchCopy.restartFailed} ${apiErrorMessage(error instanceof Error ? error.message : String(error ?? ""))}`,
      );
    }
  }
  const loadError = workbench.operationError && !workbench.preview ? apiErrorMessage(workbench.operationError) : "";

  if (loadError) {
    return (
      <main className="screen-guard">
        <h1>{workbenchCopy.loadWorkbenchFailedTitle}</h1>
        <p>{loadError}</p>
      </main>
    );
  }

  if (!workbench.preview) {
    return (
      <main className="screen-guard">
        <p>{workbenchCopy.loadingWorkbench}</p>
      </main>
    );
  }

  const sessionStatus = workbench.preview.session.status;
  const readOnly = terminalWorkbenchStatuses.has(sessionStatus);
  const pendingLaunchIntent = pendingLaunchIntentText(workbench.preview.session);
  const busy = Boolean(workbench.activeTurnId || workbench.conversation.activeTurn || workbench.polling.turn) || workbench.sending;

  return (
    <WorkbenchShell
      preview={workbench.preview}
      readOnly={readOnly}
      readOnlyGuidance={terminalStatusGuidance(sessionStatus)}
      onRestartWorkbench={restartWorkbench}
      restartBusy={restartBusy}
      conversationPane={
        <ConversationPane
          entries={workbench.conversation.entries}
          hasMore={workbench.conversation.hasMore}
          activeTurn={workbench.conversation.activeTurn}
          polling={workbench.polling}
          pendingLaunchIntent={pendingLaunchIntent}
          readOnly={readOnly}
          sending={workbench.sending}
          focusSignal={composerFocusSignal}
          autoContinueEnabled={workbench.autoContinueEnabled}
          autoContinueActive={workbench.autoContinueActive}
          autoContinueRounds={workbench.autoContinueRounds}
          contexts={composerContexts}
          onContextsChange={setComposerContexts}
          onLoadOlder={workbench.loadOlder}
          onSendMessage={workbench.sendMessage}
          onAutoContinueEnabledChange={workbench.setAutoContinueEnabled}
          onPauseAutoContinue={workbench.pauseAutoContinue}
          onUploadMaterial={async (file) => {
            const material = await workbench.uploadMaterial(file);
            setMaterialsDirty(true);
            return material;
          }}
          onJumpToSection={setJumpTarget}
        />
      }
      workspacePane={
        <WorkspacePane
          preview={workbench.preview}
          jumpTarget={jumpTarget}
          readOnly={readOnly}
          busy={busy}
          materialsDirty={materialsDirty}
          onMaterialsSeen={() => setMaterialsDirty(false)}
          onContextsChange={(updater) => setComposerContexts((current) => updater(current))}
          onReviewDecision={workbench.recordReviewDecision}
          onPickCandidate={(label, selectedOption) =>
            workbench.sendMessage(workbenchCopy.doc.pickCandidateMessage(label), { selectedOption })
          }
          onConfirmAgenda={(message, selectedOption) => workbench.sendMessage(message, { selectedOption })}
          onFocusComposer={() => setComposerFocusSignal((current) => current + 1)}
          onCreatePatch={workbench.createSectionPatch}
          onEditSectionConversational={(block, text) =>
            workbench.sendMessage(
              workbenchCopy.doc.editSectionMessage(sectionDisplayTitle(block.section, block.title), text),
            )
          }
          onUploadMaterial={async (file) => {
            const material = await workbench.uploadMaterial(file);
            setMaterialsDirty(true);
            return material;
          }}
          onRegisterUrlMaterial={async (url) => {
            const material = await workbench.registerUrlMaterial(url);
            setMaterialsDirty(true);
            return material;
          }}
          onAttachMaterial={workbench.attachMaterial}
          onDeselectMaterial={workbench.deselectMaterial}
          onRemoveMaterial={workbench.removeMaterial}
          onApplyPatch={workbench.applyPatch}
          onRejectPatch={workbench.rejectPatch}
          onRemapPatch={workbench.remapPatch}
          readinessFor={workbench.readinessFor}
          onSeal={workbench.seal}
        />
      }
    />
  );
}

function pendingLaunchIntentText(session: WorkbenchSession): string {
  const intent = session.pendingLaunchIntent;
  if (typeof intent === "string") {
    return intent;
  }
  if (intent && typeof intent.text === "string") {
    return intent.text;
  }
  return "";
}
