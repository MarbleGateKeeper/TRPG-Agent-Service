import { useCallback, useEffect, useState } from "react";
import {
  Link,
  Outlet,
  RouterProvider,
  createBrowserRouter,
  useLocation,
  useNavigate,
  useOutletContext,
} from "react-router-dom";
import { platformAuth, type PlatformAccount } from "./api/platformAuth";
import { archiveAndCreateWorkbench } from "./api/sessions.ts";
import ConversationPane from "./components/chat/ConversationPane";
import type { ComposerContext } from "./components/chat/Composer";
import WorkspacePane from "./components/doc/WorkspacePane";
import { anchorIdentity } from "./components/doc/anchorModel";
import InteractionProviders from "./components/foundation/InteractionProviders.tsx";
import { useConfirmation } from "./components/foundation/ConfirmationProvider.tsx";
import { useToast } from "./components/foundation/ToastProvider.tsx";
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
import { canAccessPlatformPage, parseAppRoute, routeInstanceKey, type AppRoute } from "./routing";

const terminalWorkbenchStatuses = new Set<WorkbenchStatus>(["sealed", "expired", "archived"]);

export default function App() {
  return <RouterProvider router={router} />;
}

function InteractionRoot() {
  return (
    <InteractionProviders>
      <Outlet />
    </InteractionProviders>
  );
}

type PlatformAuthState =
  | { status: "loading"; account: null }
  | { status: "unauthenticated"; account: null }
  | { status: "authenticated"; account: PlatformAccount };

type PlatformRouteContext = {
  account: PlatformAccount;
  accountChanged: (account: PlatformAccount) => void;
  loggedOut: () => void;
};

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
  return <AuthenticatedPlatformRoute account={auth.account} setAuth={setAuth} />;
}

function AuthenticatedPlatformRoute({
  account,
  setAuth,
}: {
  account: PlatformAccount;
  setAuth: (auth: PlatformAuthState) => void;
}) {
  const copy = workbenchCopy.platform;
  const location = useLocation();
  const route = parseAppRoute(location.pathname);
  const accountChanged = useCallback(
    (nextAccount: PlatformAccount) => setAuth({ status: "authenticated", account: nextAccount }),
    [setAuth],
  );
  const loggedOut = useCallback(
    () => setAuth({ status: "unauthenticated", account: null }),
    [setAuth],
  );
  const showSeries = route.kind === "platform"
    && (route.page === "series" || route.page === "series-manage");
  const context: PlatformRouteContext = { account, accountChanged, loggedOut };

  return (
    <div className="platform-shell">
      <nav aria-label={copy.nav.label} className="platform-nav">
        <Link to="/platform">{copy.nav.account}</Link>
        <Link to="/platform/tables">{copy.nav.tables}</Link>
        <Link to="/platform/cards">{copy.nav.cards}</Link>
        <Link to="/platform/record">{copy.nav.records}</Link>
        {account.canCreate ? <Link to="/platform/works">{copy.nav.works}</Link> : null}
        {showSeries ? <Link to={location.pathname}>{copy.nav.series}</Link> : null}
      </nav>
      <Outlet context={context} />
    </div>
  );
}

function usePlatformRouteContext(): PlatformRouteContext {
  return useOutletContext<PlatformRouteContext>();
}

function useCurrentPlatformRoute(): Extract<AppRoute, { kind: "platform" }> {
  const route = parseAppRoute(useLocation().pathname);
  return route.kind === "platform" ? route : { kind: "platform", page: "account" };
}

function PlatformAccountRoute() {
  const { account, accountChanged, loggedOut } = usePlatformRouteContext();
  return (
    <AccountPage
      account={account}
      onAccountChange={accountChanged}
      onLoggedOut={loggedOut}
    />
  );
}

function PlatformWorksRoute() {
  const { account, loggedOut } = usePlatformRouteContext();
  if (!canAccessPlatformPage("works", account.canCreate)) {
    return <PlatformAccountRoute />;
  }
  return <WorksPage onLoggedOut={loggedOut} />;
}

function PlatformTablesRoute() {
  const { loggedOut } = usePlatformRouteContext();
  const route = useCurrentPlatformRoute();
  if (route.page !== "tables") {
    return <PlatformAccountRoute />;
  }
  return <TablesPage key={routeInstanceKey(route)} tableId={route.tableId} onLoggedOut={loggedOut} />;
}

function PlatformTableRecordRoute() {
  const { loggedOut } = usePlatformRouteContext();
  const route = useCurrentPlatformRoute();
  if (route.page !== "table-record") {
    return <PlatformAccountRoute />;
  }
  return <TableRecordPage key={routeInstanceKey(route)} tableId={route.tableId} onLoggedOut={loggedOut} />;
}

function PlatformSeriesRoute() {
  const { loggedOut } = usePlatformRouteContext();
  const route = useCurrentPlatformRoute();
  if (route.page !== "series") {
    return <PlatformAccountRoute />;
  }
  return <SeriesHomePage key={routeInstanceKey(route)} seriesId={route.seriesId} onLoggedOut={loggedOut} />;
}

function PlatformSeriesManageRoute() {
  const { account, loggedOut } = usePlatformRouteContext();
  const route = useCurrentPlatformRoute();
  if (route.page !== "series-manage" || !canAccessPlatformPage(route.page, account.canCreate)) {
    return <PlatformAccountRoute />;
  }
  return (
    <div className="platform-series-detail" key={routeInstanceKey(route)}>
      <CanonTreePage seriesId={route.seriesId} onLoggedOut={loggedOut} />
      <AchievementsPage seriesId={route.seriesId} onLoggedOut={loggedOut} />
    </div>
  );
}

function PlatformCardsRoute() {
  const { loggedOut } = usePlatformRouteContext();
  return <CardLibraryPage onLoggedOut={loggedOut} />;
}

function PlatformPersonalRecordRoute() {
  const { loggedOut } = usePlatformRouteContext();
  return <PersonalRecordPage onLoggedOut={loggedOut} />;
}

function PlatformAuthorRecordsRoute() {
  const { loggedOut } = usePlatformRouteContext();
  const route = useCurrentPlatformRoute();
  if (route.page !== "author-records") {
    return <PlatformAccountRoute />;
  }
  return <AuthorRecordsPage key={routeInstanceKey(route)} scenarioId={route.scenarioId} onLoggedOut={loggedOut} />;
}

function WorkbenchRouteBoundary() {
  const route = parseAppRoute(useLocation().pathname);
  if (route.kind !== "workbench") {
    return <HomePage />;
  }
  const { sessionId } = route;
  return <WorkbenchRoute key={sessionId} />;
}

const router = createBrowserRouter([{
  element: <InteractionRoot />,
  children: [
    { path: "/", element: <HomePage /> },
    {
      path: "/platform",
      element: <PlatformRoute />,
      children: [
        { index: true, element: <PlatformAccountRoute /> },
        { path: "works", element: <PlatformWorksRoute /> },
        { path: "tables", element: <PlatformTablesRoute /> },
        { path: "tables/:tableId", element: <PlatformTablesRoute /> },
        { path: "tables/:tableId/record", element: <PlatformTableRecordRoute /> },
        { path: "series/:seriesId", element: <PlatformSeriesRoute /> },
        { path: "series/:seriesId/manage", element: <PlatformSeriesManageRoute /> },
        { path: "cards", element: <PlatformCardsRoute /> },
        { path: "record", element: <PlatformPersonalRecordRoute /> },
        { path: "author/scenarios/:scenarioId/records", element: <PlatformAuthorRecordsRoute /> },
        { path: "*", element: <PlatformAccountRoute /> },
      ],
    },
    { path: "/build-workbench/:sessionId", element: <WorkbenchRouteBoundary /> },
    { path: "*", element: <HomePage /> },
  ],
}]);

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
