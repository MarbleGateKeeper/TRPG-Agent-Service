import type { ReactNode } from "react";
import { Archive, Lock, PackageCheck } from "lucide-react";
import { statusLabel } from "../copy";
import type { Readiness, WorkbenchSession } from "../types";

interface AppShellProps {
  session: WorkbenchSession;
  readiness: Readiness;
  stage: string;
  title: string;
  sessionGuidance?: string[];
  children: ReactNode;
}

export default function AppShell({ session, readiness, stage, title, sessionGuidance = [], children }: AppShellProps) {
  return (
    <div className="workbench-shell">
      <header className="workbench-header">
        <a className="brand-lockup" href="/" aria-label="返回首页">
          <span className="loom-sigil" aria-hidden="true" />
          <span>
            <strong>创世织机</strong>
            <small>{title}</small>
          </span>
        </a>
        <div className="session-strip" aria-label="当前工作台状态">
          <span>
            <PackageCheck size={15} />
            {stage === "build-world" ? "创作工作台" : stage}
          </span>
          <span>
            <Lock size={15} />
            作者 {session.ownerUserId}
          </span>
          <span>
            <Archive size={15} />
            QQ 群 {session.groupId}
          </span>
          <span className={readiness.ready ? "status-pass" : "status-blocked"}>
            {readiness.ready ? "可以封包" : `${readiness.blockers.length} 项待处理`}
          </span>
          <span>{statusLabel(session.status)}</span>
        </div>
        {sessionGuidance.length > 0 && (
          <div className="session-guidance">
            {sessionGuidance.map((guidance) => (
              <p key={guidance}>{guidance}</p>
            ))}
          </div>
        )}
      </header>
      <main className="workbench-grid">{children}</main>
    </div>
  );
}
