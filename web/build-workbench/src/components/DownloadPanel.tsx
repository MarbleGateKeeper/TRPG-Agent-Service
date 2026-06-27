import { AlertTriangle, Download, PackageCheck } from "lucide-react";
import { productTypeLabel } from "../copy";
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
    return `${primary} - ${productTypeLabel(bundleType)}`;
  }
  if (typeof primary === "string") {
    return primary;
  }
  return artifact.artifactId;
}

export default function DownloadPanel({ downloads, readiness, session, readOnlyGuidance }: DownloadPanelProps) {
  return (
    <section className="download-panel panel" aria-label="成果下载">
      <div className="panel-heading">
        <div>
          <span className="eyebrow">成果下载</span>
          <h2>封包成果</h2>
        </div>
        <Download size={18} />
      </div>

      {!readiness.ready && (
        <div className="retention-warning">
          <AlertTriangle size={16} />
          <p>还有确认项或修改建议没有处理完，暂时不能生成最终成果包。</p>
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
                {artifact.artifactId} - {artifact.sha256 ?? "校验码生成中"}
              </small>
            </span>
            <em>{Math.ceil((artifact.sizeBytes ?? 0) / 1024)} KB</em>
          </a>
        ))}
      </div>

      <p className="retention-copy">
        临时保存到 {downloads[0]?.retentionExpiresAt ?? session.artifactRetentionExpiresAt ?? "当前创作期结束"}。
        重要成果请下载后自行长期保管。
      </p>
    </section>
  );
}
