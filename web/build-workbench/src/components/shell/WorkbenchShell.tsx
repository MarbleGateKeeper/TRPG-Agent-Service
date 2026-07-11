import { useState } from "react";
import type { ReactNode } from "react";
import { statusLabel, workbenchCopy } from "../../copy";
import type { WorkbenchPreview } from "../../types";
import { headerPill } from "./pillModel.ts";
import { switchMobilePane, type MobilePane } from "./shellLayout.ts";

export interface WorkbenchShellProps {
  preview: WorkbenchPreview;
  readOnly: boolean;
  readOnlyGuidance: string;
  conversationPane: ReactNode;
  workspacePane: ReactNode;
  decisionCount: number;
  blockerCount: number;
  onOpenDecisions: () => void;
  onOpenSeal: () => void;
  onOpenDownloads?: () => void;
  onRestartWorkbench?: () => void;
  restartBusy?: boolean;
}

export default function WorkbenchShell({
  preview,
  readOnly,
  readOnlyGuidance,
  conversationPane,
  workspacePane,
  decisionCount,
  blockerCount,
  onOpenDecisions,
  onOpenSeal,
  onOpenDownloads,
  onRestartWorkbench,
  restartBusy = false,
}: WorkbenchShellProps) {
  const pill = headerPill(decisionCount, blockerCount, preview.readiness.ready);
  const pillText = pill.label === "decisions"
    ? workbenchCopy.pendingItems(pill.count)
    : pill.label === "ready"
      ? workbenchCopy.readyToSeal
      : workbenchCopy.sealChecksRemaining(pill.count);
  const [mobilePane, setMobilePane] = useState<MobilePane>("chat");

  return (
    <main className="workbench-shell">
      <header className="workbench-header">
        <div className="workbench-heading">
          <h1>{workbenchCopy.appTitle}</h1>
          <p>{statusLabel(preview.session.status)}</p>
        </div>
        <div className="workbench-actions" aria-label={workbenchCopy.appSubtitle}>
          <button
            type="button"
            className={`readiness-pill is-${pill.tone}`}
            onClick={() => {
              setMobilePane("workspace");
              if (pill.target === "decisions") {
                onOpenDecisions();
              } else {
                onOpenSeal();
              }
            }}
          >
            {pillText}
          </button>
          {preview.downloads.length > 0 && (
            <button type="button" className="secondary-button" onClick={onOpenDownloads}>
              {workbenchCopy.downloadEntry}
            </button>
          )}
          {!readOnly && preview.session.status === "active" && onRestartWorkbench && (
            <button
              type="button"
              className="secondary-button"
              disabled={restartBusy}
              onClick={onRestartWorkbench}
            >
              {workbenchCopy.restartWorkbench}
            </button>
          )}
          <span className="workbench-meta">
            {workbenchCopy.authorMeta(preview.session.ownerUserId, preview.session.groupId)}
          </span>
        </div>
      </header>
      {readOnly && readOnlyGuidance && <p className="readonly-banner">{readOnlyGuidance}</p>}
      <div className={`workbench-main mobile-pane-${mobilePane}`}>
        <section className="workbench-chat" aria-label={workbenchCopy.conversationPlaceholder}>
          {conversationPane}
        </section>
        <section className="workbench-workspace" aria-label={workbenchCopy.workspacePlaceholder}>
          {workspacePane}
        </section>
      </div>
      <nav className="mobile-workbench-tabs" aria-label={workbenchCopy.mobileWorkbenchViews}>
        {([
          ["chat", workbenchCopy.mobileChat],
          ["workspace", workbenchCopy.mobileWorkspace],
        ] as const).map(([pane, label]) => (
          <button
            key={pane}
            type="button"
            className={mobilePane === pane ? "is-active" : ""}
            aria-pressed={mobilePane === pane}
            onClick={() => setMobilePane(switchMobilePane(pane))}
          >
            {label}
            {pane === "workspace" && decisionCount > 0 && <span>{decisionCount}</span>}
          </button>
        ))}
      </nav>
    </main>
  );
}
