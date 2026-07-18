import { FileCode2, FileText, Network, Table2 } from "lucide-react";

import { reviewStatusLabel, workbenchCopy } from "../../copy.ts";
import type { DocumentOutlineNode, DocumentSearchResult, ReviewUnit } from "../../types.ts";
import { reviewDotStatus } from "./documentState.ts";
import VirtualList from "./VirtualList.tsx";

export interface DocumentOutlineProps {
  title: string;
  nodes: DocumentOutlineNode[];
  activeNodeId: string | null;
  reviewUnits: ReviewUnit[];
  searchResults?: DocumentSearchResult[];
  onSelect: (nodeId: string) => void;
}

export default function DocumentOutline({
  title,
  nodes,
  activeNodeId,
  reviewUnits,
  searchResults,
  onSelect,
}: DocumentOutlineProps) {
  if (searchResults) {
    const renderSearchResult = (result: DocumentSearchResult) => (
      <button
        type="button"
        className={result.nodeId === activeNodeId ? "is-active" : ""}
        aria-current={result.nodeId === activeNodeId ? "page" : undefined}
        onClick={() => onSelect(result.nodeId)}
      >
        <OutlineIcon renderer={result.renderer} />
        <span>{result.title}</span>
      </button>
    );
    return (
      <nav className="document-outline" aria-label={workbenchCopy.doc.searchResultsLabel(title)}>
        {searchResults.length === 0 && <p className="document-empty">{workbenchCopy.doc.noSearchResults}</p>}
        {searchResults.length > 20 ? (
          <VirtualList
            items={searchResults}
            itemHeight={48}
            getKey={(result) => result.nodeId}
            renderItem={renderSearchResult}
            ariaLabel={workbenchCopy.doc.searchResultsListLabel(title)}
          />
        ) : searchResults.map((result) => (
          <div key={result.nodeId}>{renderSearchResult(result)}</div>
        ))}
      </nav>
    );
  }

  return (
    <nav className="document-outline" aria-label={workbenchCopy.doc.outlineLabel(title)}>
      {nodes.map((node) => {
        const status = reviewDotStatus(node, reviewUnits);
        return (
          <button
            key={node.id}
            type="button"
            className={node.id === activeNodeId ? "is-active" : ""}
            aria-current={node.id === activeNodeId ? "page" : undefined}
            disabled={!node.hasBody}
            style={{ paddingInlineStart: `${12 + outlineDepth(node.id, nodes) * 14}px` }}
            onClick={() => onSelect(node.id)}
          >
            <OutlineIcon renderer={node.renderer} />
            <span>{node.title}</span>
            {node.attentionCount > 0 && <small>{node.attentionCount}</small>}
            {status && (
              <i
                className={`review-dot is-${status}`}
                aria-label={reviewStatusLabel(status)}
              />
            )}
          </button>
        );
      })}
    </nav>
  );
}

function OutlineIcon({ renderer }: { renderer?: string }) {
  if (renderer === "graph" || renderer === "relation") return <Network aria-hidden="true" size={15} />;
  if (renderer === "table" || renderer === "catalog") return <Table2 aria-hidden="true" size={15} />;
  if (renderer === "code" || renderer === "schema") return <FileCode2 aria-hidden="true" size={15} />;
  return <FileText aria-hidden="true" size={15} />;
}

function outlineDepth(nodeId: string, outline: Array<{ id: string; parentId?: string }>): number {
  const byId = new Map(outline.map((node) => [node.id, node]));
  let depth = 0;
  let parentId = byId.get(nodeId)?.parentId;
  const seen = new Set<string>();
  while (parentId && !seen.has(parentId) && depth < 8) {
    seen.add(parentId);
    depth += 1;
    parentId = byId.get(parentId)?.parentId;
  }
  return depth;
}
