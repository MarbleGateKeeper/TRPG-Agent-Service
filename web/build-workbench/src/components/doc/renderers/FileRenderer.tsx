import { workbenchCopy } from "../../../copy.ts";
import AnchorToolbar from "../AnchorToolbar.tsx";
import type { DocumentRendererProps } from "./RendererRegistry.tsx";

/** File-form view for structure mode. Markdown stays raw, while other payloads use formatted JSON. */
export default function FileRenderer({ node, readOnly, onAnchor }: DocumentRendererProps) {
  const payload = node.payload;
  const source = typeof payload === "string"
    ? payload
    : JSON.stringify(payload ?? null, null, 2);
  return (
    <div className="file-renderer">
      <p className="file-renderer-note">{workbenchCopy.doc.fileViewNote}</p>
      {onAnchor && (
        <AnchorToolbar
          anchor={node.anchor}
          title={node.title}
          readOnly={readOnly}
          requestChange={node.capabilities.requestChange}
          onAnchor={onAnchor}
        />
      )}
      <pre className="file-renderer-source">{source}</pre>
    </div>
  );
}
