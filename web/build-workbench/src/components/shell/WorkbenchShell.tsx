import type { ReactNode } from "react";
import { statusLabel, workbenchCopy } from "../../copy";
import type { WorkbenchPreview } from "../../types";

export interface WorkbenchShellProps {
  preview: WorkbenchPreview;
  readOnly: boolean;
  readOnlyGuidance: string;
  conversationPane: ReactNode;
  workspacePane: ReactNode;
  onOpenDownloads?: () => void;
}

export default function WorkbenchShell({
  preview,
  readOnly,
  readOnlyGuidance,
  conversationPane,
  workspacePane,
  onOpenDownloads,
}: WorkbenchShellProps) {
  const pendingCount = preview.readiness.blockers.length;
  const readinessClass = preview.readiness.ready ? "is-ready" : "is-blocked";

  return (
    <main className="workbench-shell">
      <header className="workbench-header">
        <div className="workbench-heading">
          <h1>{workbenchCopy.appTitle}</h1>
          <p>{statusLabel(preview.session.status)}</p>
        </div>
        <div className="workbench-actions" aria-label={workbenchCopy.appSubtitle}>
          <span className={`readiness-pill ${readinessClass}`}>
            {preview.readiness.ready ? workbenchCopy.readyToSeal : workbenchCopy.pendingItems(pendingCount)}
          </span>
          {preview.downloads.length > 0 && (
            <button type="button" className="secondary-button" onClick={onOpenDownloads}>
              {workbenchCopy.downloadEntry}
            </button>
          )}
          <span className="workbench-meta">
            {workbenchCopy.authorMeta(preview.session.ownerUserId, preview.session.groupId)}
          </span>
        </div>
      </header>
      {readOnly && readOnlyGuidance && <p className="readonly-banner">{readOnlyGuidance}</p>}
      <div className="workbench-main">
        <section className="workbench-chat" aria-label={workbenchCopy.conversationPlaceholder}>
          {conversationPane}
        </section>
        <section className="workbench-workspace" aria-label={workbenchCopy.workspacePlaceholder}>
          {workspacePane}
        </section>
      </div>
    </main>
  );
}
