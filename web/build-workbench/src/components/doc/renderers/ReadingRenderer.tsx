import { useState, type SyntheticEvent } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import type { SourceAnchor } from "../../../types.ts";
import AnchorToolbar from "../AnchorToolbar.tsx";
import AnchoredEditDialog from "../AnchoredEditDialog.tsx";
import { fieldAnchor, textSelectionAnchor } from "../anchorModel.ts";
import type { DocumentRendererProps } from "./RendererRegistry.tsx";

interface AnnotationCapabilities {
  requestChange: boolean;
  readOnlyReason?: string;
}

export default function ReadingRenderer({ node, onAnchor }: DocumentRendererProps) {
  const [selectionAnchor, setSelectionAnchor] = useState<SourceAnchor | null>(null);
  const [editing, setEditing] = useState(false);
  const payload = node.payload;
  const editableText = typeof payload === "string"
    ? payload
    : isRecord(payload) && typeof payload.authorText === "string"
      ? payload.authorText
      : "";
  const annotationCapabilities = {
    requestChange: node.capabilities.requestChange,
    readOnlyReason: node.capabilities.readOnlyReason,
  };

  function captureSelection(event: SyntheticEvent<HTMLElement>) {
    const selection = window.getSelection();
    if (!selection || selection.isCollapsed || !event.currentTarget.contains(selection.anchorNode)) {
      setSelectionAnchor(null);
      return;
    }
    const exact = selection.toString();
    if (!exact.trim()) {
      setSelectionAnchor(null);
      return;
    }
    const localText = selection.anchorNode?.textContent ?? exact;
    const start = selection.anchorNode === selection.focusNode
      ? Math.min(selection.anchorOffset, selection.focusOffset)
      : localText.indexOf(exact);
    try {
      setSelectionAnchor(textSelectionAnchor(node.anchor, localText, Math.max(0, start), Math.max(0, start) + exact.length));
    } catch {
      setSelectionAnchor(null);
    }
  }

  const content = typeof payload === "string" ? (
    <ReactMarkdown remarkPlugins={[remarkGfm]}>{payload}</ReactMarkdown>
  ) : !isRecord(payload) ? (
    <ReadableValue value={payload} baseAnchor={node.anchor} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
  ) : (
    <ReadingRecord payload={payload} baseAnchor={node.anchor} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
  );

  return (
    <div
      className="reading-renderer"
      onMouseUp={captureSelection}
      onKeyUp={captureSelection}
      onTouchEnd={captureSelection}
    >
      {onAnchor && <AnchorToolbar anchor={node.anchor} title={node.title} onAnchor={onAnchor} requestChange={node.capabilities.requestChange} readOnlyReason={node.capabilities.readOnlyReason} directPatch={node.capabilities.directPatch && Boolean(editableText)} onDirectPatch={() => setEditing(true)} />}
      {onAnchor && <AnchorToolbar anchor={selectionAnchor} title={`${node.title}选中文本`} onAnchor={onAnchor} requestChange={node.capabilities.requestChange} readOnlyReason={node.capabilities.readOnlyReason} directPatch={node.capabilities.directPatch} onDirectPatch={() => setEditing(true)} />}
      {content}
      {editing && editableText && (
        <AnchoredEditDialog title={node.title} sourceAnchor={selectionAnchor ?? node.anchor} initialText={selectionAnchor?.textAnchor?.exact ?? editableText} onClose={() => setEditing(false)} />
      )}
    </div>
  );
}

function ReadingRecord({
  payload,
  baseAnchor,
  onAnchor,
  annotationCapabilities,
}: {
  payload: Record<string, unknown>;
  baseAnchor: SourceAnchor;
  onAnchor?: DocumentRendererProps["onAnchor"];
  annotationCapabilities: AnnotationCapabilities;
}) {
  if (typeof payload === "string") {
    return <ReactMarkdown remarkPlugins={[remarkGfm]}>{payload}</ReactMarkdown>;
  }
  const authorText = typeof payload.authorText === "string" ? payload.authorText : "";
  return (
    <>
      {authorText && (
        <div className="reading-prose">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{authorText}</ReactMarkdown>
        </div>
      )}
      {Object.entries(payload).map(([key, value]) => {
        if (key === "authorText") {
          return null;
        }
        return (
          <section className="reading-field" key={key} data-field={key}>
            <header>
              <h3>{humanizeKey(key)}</h3>
              {onAnchor && <AnchorToolbar anchor={fieldAnchor(baseAnchor, key)} title={humanizeKey(key)} onAnchor={onAnchor} {...annotationCapabilities} />}
            </header>
            <ReadableValue value={value} baseAnchor={fieldAnchor(baseAnchor, key)} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
          </section>
        );
      })}
    </>
  );
}

function ReadableValue({
  value,
  depth = 0,
  baseAnchor,
  onAnchor,
  annotationCapabilities,
}: {
  value: unknown;
  depth?: number;
  baseAnchor?: SourceAnchor;
  onAnchor?: DocumentRendererProps["onAnchor"];
  annotationCapabilities: AnnotationCapabilities;
}) {
  if (value === null || value === undefined) {
    return <p className="document-muted">未填写</p>;
  }
  if (typeof value === "string") {
    return <ReactMarkdown remarkPlugins={[remarkGfm]}>{value}</ReactMarkdown>;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return <p>{String(value)}</p>;
  }
  if (Array.isArray(value)) {
    if (value.every((item) => typeof item !== "object" || item === null)) {
      return <ul>{value.map((item, index) => <li key={index}>{String(item)}</li>)}</ul>;
    }
    return (
      <div className="reading-sequence">
        {value.map((item, index) => (
          <section className="reading-sequence-item" key={stableKey(item, index)}>
            <ReadableValue value={item} depth={depth + 1} baseAnchor={baseAnchor} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
          </section>
        ))}
      </div>
    );
  }
  if (isRecord(value)) {
    return (
      <div className="reading-fields">
        {Object.entries(value).map(([key, nested]) => (
          <div className="reading-nested-field" key={key}>
            <header>
              <h4>{humanizeKey(key)}</h4>
              {baseAnchor && onAnchor && <AnchorToolbar anchor={fieldAnchor(baseAnchor, key)} title={humanizeKey(key)} onAnchor={onAnchor} {...annotationCapabilities} />}
            </header>
            <ReadableValue value={nested} depth={depth + 1} baseAnchor={baseAnchor ? fieldAnchor(baseAnchor, key) : undefined} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
          </div>
        ))}
      </div>
    );
  }
  return <pre className="document-generic-payload">{String(value)}</pre>;
}

function humanizeKey(key: string): string {
  return key
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/[-_]/g, " ")
    .replace(/^./, (letter) => letter.toUpperCase());
}

function stableKey(value: unknown, index: number): string {
  if (isRecord(value)) {
    const identity = value.id ?? value.key ?? value.name ?? value.title;
    if (typeof identity === "string" || typeof identity === "number") {
      return String(identity);
    }
  }
  return String(index);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
