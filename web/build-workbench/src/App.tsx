import { useEffect, useState } from "react";
import { platformAuth, type PlatformAccount } from "./api/platformAuth";
import { archiveAndCreateWorkbench } from "./api/sessions.ts";
import ConversationPane from "./components/chat/ConversationPane";
import type { ComposerContext } from "./components/chat/Composer";
import WorkspacePane from "./components/doc/WorkspacePane";
import { anchorIdentity } from "./components/doc/anchorModel";
import HomePage from "./components/HomePage";
import AccountPage from "./components/platform/AccountPage";
import AchievementsPage from "./components/platform/AchievementsPage";
import AuthorRecordsPage from "./components/platform/AuthorRecordsPage";
import CardLibraryPage from "./components/platform/CardLibraryPage";
import CanonTreePage from "./components/platform/CanonTreePage";
import LoginPage from "./components/platform/LoginPage";
import PersonalRecordPage from "./components/platform/PersonalRecordPage";
import SeriesHomePage from "./components/platform/SeriesHomePage";
import TableRecordPage from "./components/platform/TableRecordPage";
import TablesPage from "./components/platform/TablesPage";
import WorksPage from "./components/platform/WorksPage";
import WorkbenchShell from "./components/shell/WorkbenchShell";
import { apiErrorMessage, terminalStatusGuidance, workbenchCopy } from "./copy";
import { useWorkbench } from "./state/useWorkbench";
import { pendingCounts } from "./state/pendingCounts.ts";
import type { SourceAnchor, WorkbenchStatus, WorkbenchSession } from "./types";

const terminalWorkbenchStatuses = new Set<WorkbenchStatus>(["sealed", "expired", "archived"]);

function isPrivateWorkbenchRoute(pathname: string): boolean {
  if (!pathname.startsWith("/build-workbench/")) {
    return false;
  }

  const segment = pathname.slice("/build-workbench/".length).split("/")[0];
  return Boolean(segment) && segment !== "api" && segment !== "assets";
}

function isPlatformRoute(pathname: string): boolean {
  return pathname === "/platform" || pathname.startsWith("/platform/");
}

function decodedPathSegment(match: RegExpMatchArray | null): string | null {
  if (!match?.[1]) {
    return null;
  }
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return null;
  }
}

export default function App() {
  if (isPlatformRoute(window.location.pathname)) {
    return <PlatformRoute />;
  }
  if (!isPrivateWorkbenchRoute(window.location.pathname)) {
    return <HomePage />;
  }

  return <WorkbenchRoute />;
}

type PlatformAuthState =
  | { status: "loading"; account: null }
  | { status: "unauthenticated"; account: null }
  | { status: "authenticated"; account: PlatformAccount };

function PlatformRoute() {
  const copy = workbenchCopy.platform;
  const [auth, setAuth] = useState<PlatformAuthState>({ status: "loading", account: null });

  useEffect(() => {
    let cancelled = false;
    document.title = copy.eyebrow;
    platformAuth.me().then(
      (account) => {
        if (!cancelled) {
          setAuth({ status: "authenticated", account });
        }
      },
      () => {
        if (!cancelled) {
          setAuth({ status: "unauthenticated", account: null });
        }
      },
    );
    return () => {
      cancelled = true;
    };
  }, [copy.eyebrow]);

  if (auth.status === "loading") {
    return <main className="screen-guard"><p>{copy.loading}</p></main>;
  }
  if (auth.account === null) {
    return (
      <LoginPage
        onAuthenticated={(account) => setAuth({ status: "authenticated", account })}
      />
    );
  }
  const loggedOut = () => setAuth({ status: "unauthenticated", account: null });
  const seriesMatch = window.location.pathname.match(/^\/platform\/series\/([^/]+)$/);
  const seriesId = decodedPathSegment(seriesMatch);
  const seriesManageMatch = window.location.pathname.match(/^\/platform\/series\/([^/]+)\/manage$/);
  const seriesManageId = decodedPathSegment(seriesManageMatch);
  const tableRecordMatch = window.location.pathname.match(/^\/platform\/tables\/([^/]+)\/record$/);
  const tableRecordId = decodedPathSegment(tableRecordMatch);
  const authorScenarioMatch = window.location.pathname.match(/^\/platform\/author\/scenarios\/([^/]+)\/records$/);
  const authorScenarioId = decodedPathSegment(authorScenarioMatch);
  const tablesMatch = window.location.pathname.match(/^\/platform\/tables(?:\/([^/]+))?$/);
  const tableId = decodedPathSegment(tablesMatch);
  const showPersonalRecord = window.location.pathname === "/platform/record";
  const showWorks = auth.account.canCreate && window.location.pathname.startsWith("/platform/works");
  const showSeries = seriesId !== null;
  const showSeriesManage = auth.account.canCreate && seriesManageId !== null;
  const showTables = tablesMatch !== null;
  const showCards = window.location.pathname === "/platform/cards";
  return (
    <div className="platform-shell">
      <nav aria-label={copy.nav.label} className="platform-nav">
        <a href="/platform">{copy.nav.account}</a>
        <a href="/platform/tables">{copy.nav.tables}</a>
        <a href="/platform/cards">{copy.nav.cards}</a>
        <a href="/platform/record">{copy.nav.records}</a>
        {auth.account.canCreate ? <a href="/platform/works">{copy.nav.works}</a> : null}
        {showSeries || showSeriesManage ? <a href={window.location.pathname}>{copy.nav.series}</a> : null}
      </nav>
      {showPersonalRecord ? (
        <PersonalRecordPage onLoggedOut={loggedOut} />
      ) : tableRecordId ? (
        <TableRecordPage tableId={tableRecordId} onLoggedOut={loggedOut} />
      ) : authorScenarioId ? (
        <AuthorRecordsPage scenarioId={authorScenarioId} onLoggedOut={loggedOut} />
      ) : showCards ? (
        <CardLibraryPage onLoggedOut={loggedOut} />
      ) : showTables ? (
        <TablesPage tableId={tableId} onLoggedOut={loggedOut} />
      ) : showSeries ? (
        <SeriesHomePage seriesId={seriesId} onLoggedOut={loggedOut} />
      ) : showSeriesManage ? (
        <div className="platform-series-detail">
          <CanonTreePage seriesId={seriesManageId} onLoggedOut={loggedOut} />
          <AchievementsPage seriesId={seriesManageId} onLoggedOut={loggedOut} />
        </div>
      ) : showWorks ? (
        <WorksPage onLoggedOut={loggedOut} />
      ) : (
        <AccountPage
          account={auth.account}
          onAccountChange={(account) => setAuth({ status: "authenticated", account })}
          onLoggedOut={loggedOut}
        />
      )}
    </div>
  );
}

function WorkbenchRoute() {
  const workbench = useWorkbench();
  const [composerContexts, setComposerContexts] = useState<ComposerContext[]>([]);
  const [jumpTarget, setJumpTarget] = useState("");
  const [materialsDirty, setMaterialsDirty] = useState(false);
  const [restartBusy, setRestartBusy] = useState(false);
  const [composerFocusSignal, setComposerFocusSignal] = useState(0);
  const [openDecisionsSignal, setOpenDecisionsSignal] = useState(0);
  const [openSealSignal, setOpenSealSignal] = useState(0);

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
      <main className="screen-guard">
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
