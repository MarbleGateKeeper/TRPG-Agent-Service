import { MessageSquareText } from "lucide-react";
import { useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import VirtualList from "../VirtualList.tsx";
import AnchorToolbar from "../AnchorToolbar.tsx";
import AnchoredEditDialog from "../AnchoredEditDialog.tsx";
import {
  graphElementAnchor,
  lineSelectionAnchor,
  schemaPointerAnchor,
  tableRowAnchor,
  validationIssueAnchor,
} from "../anchorModel.ts";
import type { DocumentRendererProps } from "./RendererRegistry.tsx";

interface StructureRendererProps extends DocumentRendererProps {
  forceGeneric?: boolean;
}

export default function StructureRenderer(props: StructureRendererProps) {
  const { node, forceGeneric = false, onAnchor, readOnly } = props;
  let content;
  if (forceGeneric) {
    content = <GenericValue value={node.payload} />;
  } else switch (node.renderer) {
    case "graph":
    case "relation":
      content = <GraphView payload={node.payload} context={props} />;
      break;
    case "table":
    case "catalog":
      content = <TableView payload={node.payload} context={props} />;
      break;
    case "entity":
      content = <EntityView payload={node.payload} context={props} />;
      break;
    case "markdown":
      content = <MarkdownView payload={node.payload} />;
      break;
    case "schema":
      content = <SchemaView payload={node.payload} context={props} />;
      break;
    case "code":
      content = <CodeView context={props} />;
      break;
    case "validation":
      content = <ValidationView payload={node.payload} context={props} />;
      break;
    case "timeline":
      return <TimelineView payload={node.payload} />;
    case "field-grid":
      return <FieldGrid payload={node.payload} />;
    default:
      content = <GenericValue value={node.payload} />;
  }
  return (
    <div className={`structure-renderer structure-${node.renderer}`}>
      {onAnchor && <AnchorToolbar anchor={node.anchor} title={node.title} onAnchor={onAnchor} requestChange={node.capabilities.requestChange} readOnly={readOnly} />}
      {content}
    </div>
  );
}

function GraphView({ payload, context }: { payload: unknown; context: DocumentRendererProps }) {
  const record = asRecord(payload);
  const nodes = asArray(record?.nodes ?? (Array.isArray(payload) ? payload : []));
  const edges = asArray(record?.edges ?? record?.relations ?? []);
  const [query, setQuery] = useState("");
  const normalized = query.trim().toLocaleLowerCase();
  const visibleNodes = nodes.filter((node) => searchableText(node).includes(normalized));
  const visibleEdges = edges.filter((edge) => searchableText(edge).includes(normalized));
  const positions = useMemo(() => graphPositions(nodes.length), [nodes.length]);
  const nodeIds = nodes.map(itemIdentity);

  return (
    <div className="structure-graph">
      <label className="document-filter">
        <span>搜索节点或连线</span>
        <input value={query} onChange={(event) => setQuery(event.target.value)} type="search" />
      </label>
      {nodes.length > 0 && (
        <svg className="graph-canvas" viewBox="0 0 800 420" role="img" aria-label="关系图">
          {edges.map((edge, index) => {
            const item = asRecord(edge);
            const from = String(item?.from ?? item?.source ?? "");
            const to = String(item?.to ?? item?.target ?? "");
            const start = positions[Math.max(0, nodeIds.indexOf(from))];
            const end = positions[Math.max(0, nodeIds.indexOf(to))];
            return start && end ? (
              <line key={itemIdentity(edge, index)} x1={start.x} y1={start.y} x2={end.x} y2={end.y} />
            ) : null;
          })}
          {nodes.map((node, index) => {
            const position = positions[index];
            return (
              <g key={itemIdentity(node, index)} transform={`translate(${position.x} ${position.y})`}>
                <circle r="30" />
                <text textAnchor="middle" dy="4">{itemLabel(node).slice(0, 14)}</text>
              </g>
            );
          })}
        </svg>
      )}
      <div className="graph-text-list">
        <section>
          <h3>节点 ({visibleNodes.length})</h3>
          <ul>{visibleNodes.map((node, index) => <li key={itemIdentity(node, index)}><GenericValue value={node} /><TargetButton context={context} anchor={graphElementAnchor(context.node.anchor, "node", itemIdentity(node, index))} title={`节点 ${itemLabel(node)}`} /></li>)}</ul>
        </section>
        <section>
          <h3>连线 ({visibleEdges.length})</h3>
          <ul>{visibleEdges.map((edge, index) => <li key={itemIdentity(edge, index)}><GenericValue value={edge} /><TargetButton context={context} anchor={graphElementAnchor(context.node.anchor, "edge", itemIdentity(edge, index))} title={`连线 ${itemLabel(edge)}`} /></li>)}</ul>
        </section>
      </div>
    </div>
  );
}

function TableView({ payload, context }: { payload: unknown; context: DocumentRendererProps }) {
  const record = asRecord(payload);
  const rows = asArray(
    Array.isArray(payload)
      ? payload
      : record?.rows ?? record?.items ?? record?.entries ?? record?.content ?? objectRows(record),
  );
  const [query, setQuery] = useState("");
  const normalized = query.trim().toLocaleLowerCase();
  const filtered = rows.filter((row) => searchableText(row).includes(normalized));
  const columns = tableColumns(filtered);
  const renderRow = (row: unknown, index: number) => (
    <div className="structure-table-row" role="row">
      {columns.map((column) => (
        <div key={column} role="cell" title={primitiveText(asRecord(row)?.[column] ?? row)}>
          {primitiveText(asRecord(row)?.[column] ?? row)}
        </div>
      ))}
      {columns.length === 0 && <div role="cell">{primitiveText(row)}</div>}
      <TargetButton context={context} anchor={tableRowAnchor(context.node.anchor, itemIdentity(row, index))} title={`表格行 ${itemLabel(row)}`} />
    </div>
  );

  return (
    <div className="structure-table-shell">
      <label className="document-filter">
        <span>搜索目录</span>
        <input value={query} onChange={(event) => setQuery(event.target.value)} type="search" />
      </label>
      <div className="structure-table" role="table">
        {columns.length > 0 && (
          <div className="structure-table-head" role="row">
            {columns.map((column) => <div key={column} role="columnheader">{column}</div>)}
          </div>
        )}
        {filtered.length > 100 ? (
          <VirtualList
            ariaLabel="目录结果"
            items={filtered}
            itemHeight={56}
            getKey={itemIdentity}
            renderItem={renderRow}
          />
        ) : filtered.map(renderRow)}
      </div>
    </div>
  );
}

function EntityView({ payload, context }: { payload: unknown; context: DocumentRendererProps }) {
  const record = asRecord(payload);
  const entities = asArray(record?.entities ?? record?.items ?? (Array.isArray(payload) ? payload : objectRows(record)));
  return (
    <div className="entity-grid">
      {entities.map((entity, index) => (
        <article className="entity-item" key={itemIdentity(entity, index)}>
          <h3>{itemLabel(entity)}</h3>
          <GenericValue value={entity} />
          <TargetButton context={context} anchor={graphElementAnchor(context.node.anchor, "node", itemIdentity(entity, index))} title={`实体 ${itemLabel(entity)}`} />
        </article>
      ))}
    </div>
  );
}

function MarkdownView({ payload }: { payload: unknown }) {
  const source = typeof payload === "string"
    ? payload
    : String(asRecord(payload)?.markdown ?? asRecord(payload)?.body ?? asRecord(payload)?.content ?? "");
  return <div className="markdown-view"><ReactMarkdown remarkPlugins={[remarkGfm]}>{source}</ReactMarkdown></div>;
}

function SchemaView({ payload, context }: { payload: unknown; context: DocumentRendererProps }) {
  return <div className="schema-tree"><SchemaNode value={payload} pointer="" name="root" context={context} /></div>;
}

function SchemaNode({ value, pointer, name, context }: { value: unknown; pointer: string; name: string; context: DocumentRendererProps }) {
  const record = asRecord(value);
  const type = typeof record?.type === "string" ? record.type : Array.isArray(value) ? "array" : typeof value;
  const required = new Set(asArray(record?.required).map(String));
  const properties = asRecord(record?.properties);
  return (
    <section className="schema-node" data-json-pointer={pointer || "/"}>
      <header><strong>{name}</strong><code>{type}</code><TargetButton context={context} anchor={schemaPointerAnchor(context.node.anchor, pointer || "/")} title={`Schema ${name}`} /></header>
      {typeof record?.description === "string" && <p>{record.description}</p>}
      {properties && Object.entries(properties).map(([key, nested]) => (
        <SchemaNode
          key={key}
          name={`${key}${required.has(key) ? " *" : ""}`}
          pointer={`${pointer}/properties/${escapePointer(key)}`}
          value={nested}
          context={context}
        />
      ))}
      {record?.items !== undefined && <SchemaNode name="items" pointer={`${pointer}/items`} value={record.items} context={context} />}
      {!properties && record?.items === undefined && record && <GenericValue value={record} />}
    </section>
  );
}

function CodeView({ context }: { context: DocumentRendererProps }) {
  const { node, onAnchor, readOnly } = context;
  const payload = node.payload;
  const source = typeof payload === "string"
    ? payload
    : String(asRecord(payload)?.code ?? asRecord(payload)?.source ?? asRecord(payload)?.body ?? "");
  const lines = source.split("\n");
  const [editingAnchor, setEditingAnchor] = useState<import("../../../types.ts").SourceAnchor | null>(null);
  return (
    <><pre className="code-view"><code>{lines.map((line, index) => {
      const anchor = line.trim() ? lineSelectionAnchor(node.anchor, lines, index + 1, index + 1) : node.anchor;
      return (
      <span className="code-line" key={index} data-line={index + 1}>
        {!readOnly && onAnchor && <button type="button" aria-label={`批注第 ${index + 1} 行`} onClick={() => onAnchor(anchor, `${node.title} 第 ${index + 1} 行`, "discussion")}>{index + 1}</button>}
        <span>{line || " "}</span>
        {!readOnly && node.capabilities.directPatch && <button type="button" className="code-edit-line" aria-label={`改写第 ${index + 1} 行`} onClick={() => setEditingAnchor(anchor)}>改</button>}
        {index < lines.length - 1 ? "\n" : ""}
      </span>
    );})}</code></pre>
    {editingAnchor && <AnchoredEditDialog title={node.title} sourceAnchor={editingAnchor} initialText={editingAnchor.lineAnchor?.exact ?? source} onClose={() => setEditingAnchor(null)} />}</>
  );
}

function ValidationView({ payload, context }: { payload: unknown; context: DocumentRendererProps }) {
  const record = asRecord(payload);
  const issues = asArray(record?.issues ?? record?.errors ?? record?.findings ?? []);
  const grouped = groupIssues(issues);
  return (
    <div className="validation-view">
      {typeof record?.ok === "boolean" && <p className={record.ok ? "validation-ok" : "validation-failed"}>{record.ok ? "检查通过" : "检查未通过"}</p>}
      {[...grouped.entries()].map(([severity, entries]) => (
        <section key={severity}>
          <h3>{severity} ({entries.length})</h3>
          <ul>{entries.map((issue, index) => <li key={itemIdentity(issue, index)}><GenericValue value={issue} /><TargetButton context={context} anchor={validationIssueAnchor(context.node.anchor, itemIdentity(issue, index), index)} title={`验证问题 ${itemLabel(issue)}`} /></li>)}</ul>
        </section>
      ))}
      {issues.length === 0 && <GenericValue value={payload} />}
    </div>
  );
}

function TimelineView({ payload }: { payload: unknown }) {
  const entries = asArray(Array.isArray(payload) ? payload : asRecord(payload)?.events ?? asRecord(payload)?.items ?? objectRows(asRecord(payload)));
  return <ol className="timeline-view">{entries.map((entry, index) => <li key={itemIdentity(entry, index)}><GenericValue value={entry} /></li>)}</ol>;
}

function FieldGrid({ payload }: { payload: unknown }) {
  const record = asRecord(payload);
  return record ? <dl className="field-grid">{Object.entries(record).map(([key, value]) => <div key={key}><dt>{key}</dt><dd><GenericValue value={value} /></dd></div>)}</dl> : <GenericValue value={payload} />;
}

function GenericValue({ value, seen = new WeakSet<object>() }: { value: unknown; seen?: WeakSet<object> }) {
  if (value === null) return <span className="value-null">null</span>;
  if (value === undefined) return <span className="value-null">undefined</span>;
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return <span>{String(value)}</span>;
  if (typeof value !== "object") return <span>{String(value)}</span>;
  if (seen.has(value)) return <span className="value-circular">[Circular]</span>;
  seen.add(value);
  if (Array.isArray(value)) {
    return <ol className="generic-list">{value.map((item, index) => <li key={itemIdentity(item, index)}><GenericValue value={item} seen={seen} /></li>)}</ol>;
  }
  return <dl className="generic-record">{Object.entries(value).map(([key, nested]) => <div key={key}><dt>{key}<small>{valueType(nested)}</small></dt><dd><GenericValue value={nested} seen={seen} /></dd></div>)}</dl>;
}

function TargetButton({ context, anchor, title }: { context: DocumentRendererProps; anchor: import("../../../types.ts").SourceAnchor; title: string }) {
  if (!context.onAnchor || context.readOnly) return null;
  return <button type="button" className="anchor-target-button" aria-label={`批注${title}`} onClick={() => context.onAnchor?.(anchor, title, "discussion")}><MessageSquareText aria-hidden="true" size={14} /></button>;
}

function graphPositions(count: number): Array<{ x: number; y: number }> {
  const radius = Math.min(165, 70 + count * 4);
  return Array.from({ length: count }, (_, index) => {
    const angle = (Math.PI * 2 * index) / Math.max(1, count) - Math.PI / 2;
    return { x: 400 + Math.cos(angle) * radius, y: 210 + Math.sin(angle) * radius };
  });
}

function tableColumns(rows: unknown[]): string[] {
  const keys = new Set<string>();
  for (const row of rows.slice(0, 50)) {
    const record = asRecord(row);
    if (record) Object.keys(record).forEach((key) => keys.add(key));
  }
  return [...keys].slice(0, 8);
}

function groupIssues(issues: unknown[]): Map<string, unknown[]> {
  const grouped = new Map<string, unknown[]>();
  for (const issue of issues) {
    const severity = String(asRecord(issue)?.severity ?? "info");
    const group = grouped.get(severity) ?? [];
    group.push(issue);
    grouped.set(severity, group);
  }
  return grouped;
}

function objectRows(record: Record<string, unknown> | null): unknown[] {
  return record ? Object.entries(record).map(([key, value]) => ({ key, value })) : [];
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function itemIdentity(value: unknown, index = 0): string {
  const record = asRecord(value);
  const identity = record?.id ?? record?.key ?? record?.name ?? record?.title;
  return typeof identity === "string" || typeof identity === "number" ? String(identity) : String(index);
}

function itemLabel(value: unknown): string {
  const record = asRecord(value);
  const label = record?.label ?? record?.title ?? record?.name ?? record?.id;
  return label === undefined ? primitiveText(value) : String(label);
}

function primitiveText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return String(value);
  try { return JSON.stringify(value); } catch { return String(value); }
}

function searchableText(value: unknown): string {
  return primitiveText(value).toLocaleLowerCase();
}

function valueType(value: unknown): string {
  if (value === null) return "null";
  if (Array.isArray(value)) return `array(${value.length})`;
  return typeof value;
}

function escapePointer(value: string): string {
  return value.replace(/~/g, "~0").replace(/\//g, "~1");
}
