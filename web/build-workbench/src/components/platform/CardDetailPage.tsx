import { ArrowLeft, GitBranch, GitFork, Library } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { platformCards, type CardDetail, type CardDetailNode } from "../../api/platformCards";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import DetailView from "../foundation/DetailView";

type CardDetailPageProps = {
  cardId: string;
  onLoggedOut: () => void;
};

function orderedNodes(nodes: CardDetailNode[]): Array<{ node: CardDetailNode; depth: number }> {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const children = new Map<string, CardDetailNode[]>();
  const roots: CardDetailNode[] = [];
  for (const node of nodes) {
    if (node.parentId && byId.has(node.parentId)) {
      children.set(node.parentId, [...(children.get(node.parentId) ?? []), node]);
    } else {
      roots.push(node);
    }
  }
  const result: Array<{ node: CardDetailNode; depth: number }> = [];
  const visit = (node: CardDetailNode, depth: number) => {
    result.push({ node, depth });
    for (const child of children.get(node.id) ?? []) visit(child, depth + 1);
  };
  for (const root of roots) visit(root, 0);
  return result;
}

export default function CardDetailPage({ cardId, onLoggedOut }: CardDetailPageProps) {
  const copy = workbenchCopy.platform.cards;
  const [detail, setDetail] = useState<CardDetail | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setDetail(null);
    setError(false);
    platformCards.detail(cardId).then(
      (payload) => {
        if (!cancelled) setDetail(payload);
      },
      (cause) => {
        if (cancelled) return;
        if (cause instanceof PlatformAuthError && cause.status === 401) {
          onLoggedOut();
          return;
        }
        setError(true);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [cardId, onLoggedOut]);

  if (error) {
    return <main className="platform-records-page"><p className="platform-error" role="alert">{copy.detailLoadFailed}</p></main>;
  }
  if (!detail) {
    return <main className="platform-records-page"><p>{copy.detailLoading}</p></main>;
  }

  const provenance = detail.card.sheet.trpgProvenance;
  return (
    <main className="platform-records-page platform-card-detail-page">
      <header className="platform-records-hero">
        <Library aria-hidden="true" size={30} />
        <div>
          <p>{copy.title}</p>
          <h1>{detail.card.name}</h1>
          <span>{copy.detailBody}</span>
        </div>
        <div className="platform-actions">
          <Link className="platform-secondary-button" to="/platform/cards"><ArrowLeft aria-hidden="true" size={16} />{copy.backToLibrary}</Link>
          <Link className="platform-primary-button" to={`/platform/cards?source=${encodeURIComponent(detail.card.id)}`}><GitFork aria-hidden="true" size={16} />{copy.forkThisCard}</Link>
        </div>
      </header>
      <section className="platform-records-panel">
        <header><GitBranch aria-hidden="true" size={20} /><h2>{copy.sheetTitle}</h2></header>
        <DetailView className="platform-record-detail" label={copy.sheetTitle} value={detail.card.sheet} />
        {provenance ? (
          <article className="platform-card-detail-provenance">
            <h3>{copy.provenanceTitle}</h3>
            <DetailView className="platform-record-detail" label={copy.provenanceTitle} value={provenance} />
          </article>
        ) : null}
      </section>
      <section className="platform-records-panel">
        <header><GitBranch aria-hidden="true" size={20} /><h2>{copy.lineageTitle}</h2></header>
        <ol className="platform-card-detail-lineage">
          {orderedNodes(detail.nodes).map(({ node, depth }) => (
            <li key={node.id} style={{ marginInlineStart: `${Math.min(depth, 8) * 1.25}rem` }}>
              <strong>{copy.nodeKind(node.kind)}</strong>
              <small>{copy.nodeId(node.id)}</small>
              {node.scenarioVersionId ? <small>{copy.scenarioVersion(node.scenarioVersionId)}</small> : null}
              {node.sourceTableId ? <Link to={`/platform/tables/${encodeURIComponent(node.sourceTableId)}/record`}>{copy.openSourceTable}</Link> : null}
              <DetailView className="platform-record-detail" label={copy.nodeKind(node.kind)} value={node.sheet} />
              {node.experience.length ? <DetailView className="platform-record-detail" label={copy.nodeExperience} value={node.experience} /> : null}
            </li>
          ))}
        </ol>
      </section>
      <section className="platform-records-panel">
        <header><GitBranch aria-hidden="true" size={20} /><h2>{copy.experienceTitle}</h2></header>
        {detail.experienceChapters.length ? <DetailView className="platform-record-detail" label={copy.experienceTitle} value={detail.experienceChapters} /> : <p>{copy.noExperience}</p>}
      </section>
    </main>
  );
}
