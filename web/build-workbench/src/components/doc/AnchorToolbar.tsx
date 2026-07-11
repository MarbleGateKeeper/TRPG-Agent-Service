import { MessageSquareText, PencilLine } from "lucide-react";

import type { SourceAnchor } from "../../types.ts";

export interface AnchorToolbarProps {
  anchor: SourceAnchor | null;
  title: string;
  directPatch?: boolean;
  requestChange?: boolean;
  readOnlyReason?: string;
  onAnchor: (anchor: SourceAnchor, title: string, intent: "discussion" | "change-request") => void;
  onDirectPatch?: () => void;
}

export default function AnchorToolbar({
  anchor,
  title,
  directPatch = false,
  requestChange = true,
  readOnlyReason,
  onAnchor,
  onDirectPatch,
}: AnchorToolbarProps) {
  if (!anchor) return null;
  return (
    <div className="anchor-toolbar" role="toolbar" aria-label={`${title}批注工具`}>
      <button type="button" onClick={() => onAnchor(anchor, title, "discussion")}>
        <MessageSquareText aria-hidden="true" size={15} />提出想法
      </button>
      <button
        type="button"
        disabled={!requestChange}
        title={!requestChange ? readOnlyReason ?? "当前内容只读，不能提交修改。" : undefined}
        onClick={() => onAnchor(anchor, title, "change-request")}
      >
        <PencilLine aria-hidden="true" size={15} />建议修改
      </button>
      {directPatch && onDirectPatch && (
        <button type="button" onClick={onDirectPatch}>
          <PencilLine aria-hidden="true" size={15} />精确改写
        </button>
      )}
    </div>
  );
}
