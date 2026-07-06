import HomePage from "./components/HomePage";
import WorkbenchShell from "./components/shell/WorkbenchShell";
import { apiErrorMessage, terminalStatusGuidance, workbenchCopy } from "./copy";
import { useWorkbench } from "./state/useWorkbench";
import type { WorkbenchStatus } from "./types";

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

  return (
    <WorkbenchShell
      preview={workbench.preview}
      readOnly={readOnly}
      readOnlyGuidance={terminalStatusGuidance(sessionStatus)}
      conversationPane={<p className="pane-placeholder">{workbenchCopy.conversationPlaceholder}</p>}
      workspacePane={<p className="pane-placeholder">{workbenchCopy.workspacePlaceholder}</p>}
    />
  );
}
