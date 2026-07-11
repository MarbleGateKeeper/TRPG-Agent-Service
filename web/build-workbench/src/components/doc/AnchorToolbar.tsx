import { MessageSquareText, PencilLine, Wand2 } from "lucide-react";

import { workbenchCopy } from "../../copy.ts";
import type { SourceAnchor } from "../../types.ts";

export interface AnchorToolbarProps {
  anchor: SourceAnchor | null;
  title: string;
  variant?: "full" | "compact";
  directPatch?: boolean;
  requestChange?: boolean;
  readOnly?: boolean;
  onAnchor: (anchor: SourceAnchor, title: string, intent: "discussion" | "change-request") => void;
  onDirectPatch?: () => void;
}

export default function AnchorToolbar({
  anchor,
  title,
  variant = "full",
  directPatch = false,
  requestChange = true,
  readOnly = false,
  onAnchor,
  onDirectPatch,
}: AnchorToolbarProps) {
  if (!anchor || readOnly) return null;
  const compact = variant === "compact";
  const label = (text: string) => (compact ? <span className="sr-only">{text}</span> : text);
  return (
    <div className={`anchor-toolbar ${compact ? "is-compact" : ""}`} role="toolbar" aria-label={workbenchCopy.anchor.toolbarLabel(title)}>
      <button type="button" title={compact ? workbenchCopy.anchor.discuss : undefined} aria-label={compact ? workbenchCopy.anchor.discuss : undefined} onClick={() => onAnchor(anchor, title, "discussion")}>
        <MessageSquareText aria-hidden="true" size={15} />{label(workbenchCopy.anchor.discuss)}
      </button>
      {requestChange && (
        <button type="button" title={compact ? workbenchCopy.anchor.requestChange : undefined} aria-label={compact ? workbenchCopy.anchor.requestChange : undefined} onClick={() => onAnchor(anchor, title, "change-request")}>
          <PencilLine aria-hidden="true" size={15} />{label(workbenchCopy.anchor.requestChange)}
        </button>
      )}
      {directPatch && onDirectPatch && (
        <button type="button" title={compact ? workbenchCopy.anchor.directPatch : undefined} aria-label={compact ? workbenchCopy.anchor.directPatch : undefined} onClick={onDirectPatch}>
          <Wand2 aria-hidden="true" size={15} />{label(workbenchCopy.anchor.directPatch)}
        </button>
      )}
    </div>
  );
}
