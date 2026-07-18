import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { archiveAndCreateWorkbench } from "../api/sessions.ts";
import ConversationPane from "../components/chat/ConversationPane.tsx";
import type { ComposerContext } from "../components/chat/Composer.tsx";
import WorkspacePane from "../components/doc/WorkspacePane.tsx";
import { anchorIdentity } from "../components/doc/anchorModel.ts";
import { useConfirmation } from "../components/foundation/ConfirmationProvider.tsx";
import { useToast } from "../components/foundation/ToastProvider.tsx";
import WorkbenchShell from "../components/shell/WorkbenchShell.tsx";
import { apiErrorMessage, terminalStatusGuidance, workbenchCopy } from "../copy.ts";
import { pendingCounts } from "../state/pendingCounts.ts";
import { useWorkbench } from "../state/useWorkbench.ts";
import type { SourceAnchor, WorkbenchSession, WorkbenchStatus } from "../types.ts";

const terminalWorkbenchStatuses = new Set<WorkbenchStatus>(["sealed", "expired", "archived"]);

export default function WorkbenchRouteBoundary() {
  const { sessionId = "" } = useParams();
  return <WorkbenchRoute key={sessionId} />;
}

function WorkbenchRoute() {
  const navigate = useNavigate();
  const { confirmAction } = useConfirmation();
  const { showToast } = useToast();
  const workbench = useWorkbench();
  const [composerContexts, setComposerContexts] = useState<ComposerContext[]>([]);
  const [jumpTarget, setJumpTarget] = useState("");
  const [materialsDirty, setMaterialsDirty] = useState(false);
  const [restartBusy, setRestartBusy] = useState(false);
  const [restartError, setRestartError] = useState("");
  const [composerFocusSignal, setComposerFocusSignal] = useState(0);
  const [openDecisionsSignal, setOpenDecisionsSignal] = useState(0);
  const [openSealSignal, setOpenSealSignal] = useState(0);

  async function restartWorkbench() {
    if (restartBusy || !await confirmAction({
      actionLabel: workbenchCopy.restartWorkbench,
      body: workbenchCopy.restartConfirm,
      confirmLabel: workbenchCopy.restartWorkbench,
    })) {
      return;
    }
    setRestartBusy(true);
    setRestartError("");
    try {
      const { session } = await archiveAndCreateWorkbench();
      showToast({
        tone: "success",
        message: workbenchCopy.interactions.actionSucceeded(workbenchCopy.restartWorkbench),
      });
      navigate(`/build-workbench/${encodeURIComponent(session.stageSessionId)}`);
    } catch (error) {
      setRestartBusy(false);
      const message = `${workbenchCopy.restartFailed} ${apiErrorMessage(error instanceof Error ? error.message : String(error ?? ""))}`;
      setRestartError(message);
      showToast({
        tone: "error",
        message: workbenchCopy.interactions.actionFailed(workbenchCopy.restartWorkbench),
      });
    }
  }
  const operationError = workbench.operationError ? apiErrorMessage(workbench.operationError) : "";
  const loadError = operationError && !workbench.preview ? operationError : "";
  const workbenchActionError = [restartError, operationError].filter(Boolean).join(" ");

  function addSourceAnchor(
    anchor: SourceAnchor,
    title: string,
    intent: "discussion" | "change-request",
  ) {
    setComposerContexts((current) => {
      const identity = anchorIdentity(anchor);
      const next = { kind: "source-anchor" as const, title, anchor, intent };
      const index = current.findIndex(
        (context) => context.kind === "source-anchor" && anchorIdentity(context.anchor) === identity,
      );
      if (index >= 0) {
        return current.map((context, itemIndex) => itemIndex === index ? next : context);
      }
      if (current.filter((context) => context.kind === "source-anchor").length >= 8) {
        return current;
      }
      return [...current, next];
    });
    setComposerFocusSignal((current) => current + 1);
  }

  if (loadError) {
    return (
      <main className="screen-guard">
        <h1>{workbenchCopy.loadWorkbenchFailedTitle}</h1>
        <p>{loadError}</p>
      </main>
    );
  }

  if (!workbench.preview || !workbench.catalog) {
    return (
      <main className="screen-guard" role="status">
        <p>{workbenchCopy.loadingWorkbench}</p>
      </main>
    );
  }

  const sessionStatus = workbench.preview.session.status;
  const readOnly = terminalWorkbenchStatuses.has(sessionStatus);
  const pendingLaunchIntent = pendingLaunchIntentText(workbench.preview.session);
  const activeTask = workbench.polling.task ?? workbench.conversation.activeTask;
  const busy = workbench.sending || activeTask?.status === "running" || activeTask?.status === "pausing";
  const counts = pendingCounts({ catalog: workbench.catalog, preview: workbench.preview });

  return (
    <WorkbenchShell
      preview={workbench.preview}
      readOnly={readOnly}
      readOnlyGuidance={terminalStatusGuidance(sessionStatus)}
      decisionCount={counts.decisions}
      blockerCount={counts.blockers}
      onOpenDecisions={() => setOpenDecisionsSignal((current) => current + 1)}
      onOpenSeal={() => setOpenSealSignal((current) => current + 1)}
      onRestartWorkbench={restartWorkbench}
      restartBusy={restartBusy}
      actionError={workbenchActionError}
      conversationPane={
        <ConversationPane
          entries={workbench.conversation.entries}
          hasMore={workbench.conversation.hasMore}
          activeTask={workbench.conversation.activeTask}
          attentionItems={workbench.attentionItems}
          answeredAttention={workbench.answeredAttention}
          polling={workbench.polling}
          pendingLaunchIntent={pendingLaunchIntent}
          readOnly={readOnly}
          sending={workbench.sending}
          focusSignal={composerFocusSignal}
          contexts={composerContexts}
          onContextsChange={setComposerContexts}
          onLoadOlder={workbench.loadOlder}
          onSendMessage={workbench.sendMessage}
          onPauseTask={workbench.pauseTask}
          onAnswerAttention={workbench.answerAttention}
          onRefreshAttention={workbench.refreshAttention}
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
          documentState={workbench.documentState}
          answeredAttention={workbench.answeredAttention}
          reviewUnits={workbench.reviewUnits}
          patchProposals={workbench.patchProposals}
          decisionCount={counts.decisions}
          blockerCount={counts.blockers}
          openDecisionsSignal={openDecisionsSignal}
          openSealSignal={openSealSignal}
          readOnly={readOnly}
          busy={busy}
          materialsDirty={materialsDirty}
          onMaterialsSeen={() => setMaterialsDirty(false)}
          onContextsChange={(updater) => setComposerContexts((current) => updater(current))}
          onReviewDecision={workbench.recordReviewDecision}
          sentShown={workbench.sentShown}
          onReviewShown={workbench.markReviewShown}
          onAnswerAttention={workbench.answerAttention}
          onRefreshAttention={workbench.refreshAttention}
          onDocumentProductChange={workbench.selectDocumentProduct}
          onDocumentModeChange={workbench.selectDocumentViewMode}
          onDocumentNodeSelect={workbench.loadNode}
          onDocumentNodePrefetch={workbench.prefetchNode}
          onDocumentSearch={workbench.searchDocuments}
          onSourceAnchor={addSourceAnchor}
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
