import { useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { fieldLabel, isTechnicalField, workbenchCopy } from "../../../copy.ts";
import type { SourceAnchor } from "../../../types.ts";
import AnchorToolbar from "../AnchorToolbar.tsx";
import AnchoredEditDialog from "../AnchoredEditDialog.tsx";
import SelectionToolbar from "../SelectionToolbar.tsx";
import { fieldAnchor } from "../anchorModel.ts";
import type { DocumentRendererProps } from "./RendererRegistry.tsx";

interface AnnotationCapabilities {
  requestChange: boolean;
  readOnly: boolean;
}

export default function ReadingRenderer({ node, readOnly, onAnchor }: DocumentRendererProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [editAnchor, setEditAnchor] = useState<SourceAnchor | null>(null);
  const [editing, setEditing] = useState(false);
  const payload = node.payload;
  const editableText = typeof payload === "string"
    ? payload
    : isRecord(payload) && typeof payload.authorText === "string"
      ? payload.authorText
      : "";
  const annotationCapabilities = {
    requestChange: node.capabilities.requestChange,
    readOnly,
  };

  const content = typeof payload === "string" ? (
    <ReactMarkdown remarkPlugins={[remarkGfm]}>{payload}</ReactMarkdown>
  ) : !isRecord(payload) ? (
    <ReadableValue value={payload} baseAnchor={node.anchor} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
  ) : (
    <ReadingRecord payload={payload} hiddenIdentityKey={topHiddenIdentityKey(payload, node.title)} baseAnchor={node.anchor} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
  );

  return (
    <div ref={containerRef} className="reading-renderer">
      {onAnchor && <AnchorToolbar anchor={node.anchor} title={node.title} onAnchor={onAnchor} requestChange={node.capabilities.requestChange} readOnly={readOnly} directPatch={node.capabilities.directPatch && Boolean(editableText)} onDirectPatch={() => { setEditAnchor(null); setEditing(true); }} />}
      {content}
      {onAnchor && (
        <SelectionToolbar
          containerRef={containerRef}
          baseAnchor={node.anchor}
          title={node.title}
          requestChange={node.capabilities.requestChange}
          readOnly={readOnly}
          directPatch={node.capabilities.directPatch}
          onAnchor={onAnchor}
          onDirectPatch={(anchor) => { setEditAnchor(anchor); setEditing(true); }}
        />
      )}
      {editing && (editAnchor?.textAnchor?.exact || editableText) && (
        <AnchoredEditDialog title={node.title} sourceAnchor={editAnchor ?? node.anchor} initialText={editAnchor?.textAnchor?.exact ?? editableText} onClose={() => setEditing(false)} />
      )}
    </div>
  );
}

function ReadingRecord({
  payload,
  hiddenIdentityKey,
  baseAnchor,
  onAnchor,
  annotationCapabilities,
}: {
  payload: Record<string, unknown>;
  hiddenIdentityKey?: string;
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
      {Object.entries(payload)
        .filter(([key]) => !isTechnicalField(key) && key !== hiddenIdentityKey)
        .map(([key, value]) => {
        if (key === "authorText") {
          return null;
        }
        const label = fieldLabel(key, value);
        return (
          <section className="reading-field" key={key} data-field={key}>
            <header>
              <h3>{label}</h3>
              {onAnchor && <AnchorToolbar anchor={fieldAnchor(baseAnchor, key)} title={label} variant="compact" onAnchor={onAnchor} {...annotationCapabilities} />}
            </header>
            <ReadableValue value={value} hiddenIdentityKey={identityFieldKey(value)} baseAnchor={fieldAnchor(baseAnchor, key)} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
          </section>
        );
      })}
    </>
  );
}

function ReadableValue({
  value,
  depth = 0,
  hiddenIdentityKey,
  baseAnchor,
  onAnchor,
  annotationCapabilities,
}: {
  value: unknown;
  depth?: number;
  hiddenIdentityKey?: string;
  baseAnchor?: SourceAnchor;
  onAnchor?: DocumentRendererProps["onAnchor"];
  annotationCapabilities: AnnotationCapabilities;
}) {
  if (value === null || value === undefined) {
    return <p className="document-muted">{workbenchCopy.doc.missingValue}</p>;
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
        {value.map((item, index) => {
          const itemTitle = isRecord(item) ? fieldLabel("", item) : "";
          return (
            <section className="reading-sequence-item" key={stableKey(item, index)}>
              <h4 className="reading-sequence-title">{itemTitle || workbenchCopy.doc.itemFallback(index + 1)}</h4>
              <ReadableValue value={item} depth={depth + 1} hiddenIdentityKey={identityFieldKey(item)} baseAnchor={baseAnchor} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
            </section>
          );
        })}
      </div>
    );
  }
  if (isRecord(value)) {
    return (
      <div className="reading-fields">
        {Object.entries(value)
          .filter(([key]) => !isTechnicalField(key))
          .filter(([key]) => key !== hiddenIdentityKey)
          .map(([key, nested]) => {
            const label = fieldLabel(key, nested);
            return (
              <div className="reading-nested-field" key={key}>
                <header>
                  <h4>{label}</h4>
                  {baseAnchor && onAnchor && <AnchorToolbar anchor={fieldAnchor(baseAnchor, key)} title={label} variant="compact" onAnchor={onAnchor} {...annotationCapabilities} />}
                </header>
                <ReadableValue value={nested} depth={depth + 1} hiddenIdentityKey={identityFieldKey(nested)} baseAnchor={baseAnchor ? fieldAnchor(baseAnchor, key) : undefined} onAnchor={onAnchor} annotationCapabilities={annotationCapabilities} />
              </div>
            );
          })}
      </div>
    );
  }
  return <pre className="document-generic-payload">{String(value)}</pre>;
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

// Hide a top-level identity field when it repeats the document heading.
function topHiddenIdentityKey(payload: Record<string, unknown>, nodeTitle: string): string | undefined {
  const identity = identityFieldKey(payload);
  if (!identity) {
    return undefined;
  }
  const value = payload[identity];
  return typeof value === "string" && value.trim() === nodeTitle.trim() ? identity : undefined;
}

function identityFieldKey(value: unknown): string | undefined {
  if (!isRecord(value)) return undefined;
  return ["title", "name", "label"].find((key) => typeof value[key] === "string" && value[key].trim());
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
