import { AlertTriangle, Download, PackageCheck } from "lucide-react";
import type { DownloadableArtifact, Readiness, WorkbenchSession } from "../types";

interface DownloadPanelProps {
  downloads: DownloadableArtifact[];
  readiness: Readiness;
  session: WorkbenchSession;
  readOnlyGuidance: string;
}

function downloadHref(artifactId: string): string {
  return `/build-workbench/api/artifacts/${encodeURIComponent(artifactId)}/download`;
}

function manifestLabel(artifact: DownloadableArtifact): string {
  const primary = artifact.manifestSummary.primary;
  const bundleType = artifact.manifestSummary.bundleType;
  if (typeof primary === "string" && typeof bundleType === "string") {
    return `${primary} · ${bundleType}`;
  }
  if (typeof primary === "string") {
    return primary;
  }
  return artifact.artifactId;
}

export default function DownloadPanel({ downloads, readiness, session, readOnlyGuidance }: DownloadPanelProps) {
  return (
    <section className="download-panel panel" aria-label="Downloadable artifacts">
      <div className="panel-heading">
        <div>
          <span className="eyebrow">Downloads</span>
          <h2>封存产物</h2>
        </div>
        <Download size={18} />
      </div>

      {!readiness.ready && (
        <div className="retention-warning">
          <AlertTriangle size={16} />
          <p>Review block / patch proposal gates still block seal. Current files are preview/runtime contracts only.</p>
        </div>
      )}

      {readOnlyGuidance && (
        <div className="terminal-notice">
          <PackageCheck size={16} />
          <p>{readOnlyGuidance}</p>
        </div>
      )}

      <div className="download-list">
        {downloads.map((artifact) => (
          <a className="download-row" href={downloadHref(artifact.artifactId)} key={artifact.artifactId}>
            <PackageCheck size={16} />
            <span>
              <strong>{manifestLabel(artifact)}</strong>
              <small>
                {artifact.artifactId} · {artifact.sha256 ?? "sha256 pending"}
              </small>
            </span>
            <em>{Math.ceil((artifact.sizeBytes ?? 0) / 1024)} KB</em>
          </a>
        ))}
      </div>

      <p className="retention-copy">
        Retention expires at {downloads[0]?.retentionExpiresAt ?? session.artifactRetentionExpiresAt ?? "stage expiry"}.
        Download and keep author-owned custody outside the Service.
      </p>
    </section>
  );
}
