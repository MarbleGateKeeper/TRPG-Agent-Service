import { Award, GitBranch, KeyRound, ScrollText, UserRound } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { platformRecords, type PersonalRecord } from "../../api/platformRecords";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import DetailView from "../foundation/DetailView";

type PersonalRecordPageProps = {
  onLoggedOut: () => void;
};

type PersonalNode = PersonalRecord["cards"][number]["nodes"][number];

function orderedNodes(nodes: PersonalNode[]): Array<{ node: PersonalNode; depth: number }> {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const children = new Map<string, PersonalNode[]>();
  const roots: PersonalNode[] = [];
  for (const node of nodes) {
    if (node.parentId && byId.has(node.parentId)) {
      children.set(node.parentId, [...(children.get(node.parentId) ?? []), node]);
    } else {
      roots.push(node);
    }
  }
  const result: Array<{ node: PersonalNode; depth: number }> = [];
  const visit = (node: PersonalNode, depth: number) => {
    result.push({ node, depth });
    for (const child of children.get(node.id) ?? []) visit(child, depth + 1);
  };
  for (const root of roots) visit(root, 0);
  return result;
}

export default function PersonalRecordPage({ onLoggedOut }: PersonalRecordPageProps) {
  const copy = workbenchCopy.platform.records;
  const [record, setRecord] = useState<PersonalRecord | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    platformRecords.personalRecord().then(
      (payload) => {
        if (!cancelled) setRecord(payload);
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
  }, [onLoggedOut]);

  if (error) {
    return <main className="platform-records-page"><p className="platform-error" role="alert">{copy.loadFailed}</p></main>;
  }
  if (!record) {
    return <main className="platform-records-page"><p>{copy.loading}</p></main>;
  }

  return (
    <main className="platform-records-page">
      <header className="platform-records-hero">
        <UserRound aria-hidden="true" size={30} />
        <div><p>{copy.personalRecord}</p><h1>{copy.myChronicle}</h1><span>{copy.personalRecordBody}</span></div>
        <Link className="platform-secondary-button" to={record.changePasswordHref}><KeyRound aria-hidden="true" size={16} />{copy.changePassword}</Link>
      </header>
      <section className="platform-records-panel">
        <header><GitBranch aria-hidden="true" size={20} /><h2>{copy.cardMemorialTrees}</h2></header>
        <div className="platform-card-tree-grid">
          {record.cards.length ? record.cards.map((card) => (
            <article className="platform-card-tree" key={card.id}>
              <header><strong>{card.name}</strong>{card.retired ? <span className="platform-status-badge">{copy.retired}</span> : null}</header>
              <DetailView className="platform-record-detail" label={card.name} value={card.sheet} />
              {card.experienceChapters.length ? <DetailView className="platform-record-detail" label={copy.experienceTitle} value={card.experienceChapters} /> : <small>{copy.noExperience}</small>}
              <ol>
                {orderedNodes(card.nodes).map(({ node, depth }) => {
                  const terminalClass = node.kind === "died"
                    ? "is-memorial"
                    : node.kind === "aborted"
                      ? "is-aborted"
                      : "";
                  return (
                    <li className={terminalClass} key={node.id} style={{ marginInlineStart: `${Math.min(depth, 8) * 1.25}rem` }}>
                      <strong>{copy.cardNodeKind(node.kind)}</strong>
                      {node.experience.length ? <DetailView className="platform-record-detail" label={copy.cardNodeKind(node.kind)} value={node.experience} /> : <small>{copy.noExperience}</small>}
                      {node.sourceTableId ? <Link to={`/platform/tables/${encodeURIComponent(node.sourceTableId)}/record`}>{copy.openSourceTable}</Link> : null}
                    </li>
                  );
                })}
              </ol>
            </article>
          )) : <p>{copy.noCards}</p>}
        </div>
      </section>
      <div className="platform-records-grid">
        <section className="platform-records-panel">
          <header><ScrollText aria-hidden="true" size={20} /><h2>{copy.myTables}</h2></header>
          <div className="platform-record-list">
            {record.tables.length ? record.tables.map((table) => (
              <article key={table.id}>
                <strong>{table.scenarioName || copy.unknownScenario}</strong>
                <span className="platform-status-badge">{copy.tableStatus(table.status)}</span>
                <Link to={table.recordHref}>{copy.openTableRecord}</Link>
              </article>
            )) : <p>{copy.noTables}</p>}
          </div>
        </section>
        <section className="platform-records-panel">
          <header><Award aria-hidden="true" size={20} /><h2>{copy.myAchievements}</h2></header>
          <div className="platform-record-list">
            {record.achievements.length ? record.achievements.map((achievement) => (
              <article key={achievement.id}><strong>{achievement.name}</strong><p>{achievement.condition}</p><small>{copy.awardSource(achievement.source)}</small></article>
            )) : <p>{copy.noAchievements}</p>}
          </div>
        </section>
      </div>
    </main>
  );
}
