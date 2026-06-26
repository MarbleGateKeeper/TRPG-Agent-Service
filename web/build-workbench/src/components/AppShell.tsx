import type { ReactNode } from "react";
import { Archive, Lock, PackageCheck } from "lucide-react";
import type { Readiness, WorkbenchSession } from "../types";

interface AppShellProps {
  session: WorkbenchSession;
  readiness: Readiness;
  stage: string;
  title: string;
  children: ReactNode;
}

export default function AppShell({ session, readiness, stage, title, children }: AppShellProps) {
  return (
    <div className="workbench-shell">
      <header className="workbench-header">
        <a className="brand-lockup" href="/" aria-label="Back to public home">
          <span className="loom-sigil" aria-hidden="true" />
          <span>
            <strong>创世织机</strong>
            <small>{title}</small>
          </span>
        </a>
        <div className="session-strip" aria-label="Active session">
          <span>
            <PackageCheck size={15} />
            {stage}
          </span>
          <span>
            <Lock size={15} />
            owner {session.ownerUserId}
          </span>
          <span>
            <Archive size={15} />
            group {session.groupId}
          </span>
          <span className={readiness.ready ? "status-pass" : "status-blocked"}>
            {readiness.ready ? "Ready to seal" : `${readiness.blockers.length} seal blockers`}
          </span>
        </div>
      </header>
      <main className="workbench-grid">{children}</main>
    </div>
  );
}
