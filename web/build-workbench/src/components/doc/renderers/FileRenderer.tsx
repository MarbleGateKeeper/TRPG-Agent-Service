import { workbenchCopy } from "../../../copy.ts";
import AnchorToolbar from "../AnchorToolbar.tsx";
import type { DocumentRendererProps } from "./RendererRegistry.tsx";

/** 结构模式的"文件形态"视图:呈现封包时将写入成品的原始内容。
 * markdown 节点显示源文本,其余节点显示美化 JSON;
 * 源码文件(renderer=code)不走这里,仍用带行级批注的代码视图。 */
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
