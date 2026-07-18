import { BookMarked, Search, ShieldCheck, UsersRound } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import {
  platformRecords,
  type AuthorScenarioTables,
  type AuthorSeriesCards,
} from "../../api/platformRecords";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import DetailView from "../foundation/DetailView";

type AuthorRecordsPageProps = {
  scenarioId: string;
  onLoggedOut: () => void;
};

export default function AuthorRecordsPage({ scenarioId, onLoggedOut }: AuthorRecordsPageProps) {
  const copy = workbenchCopy.platform.records;
  const [data, setData] = useState<AuthorScenarioTables | null>(null);
  const [search, setSearch] = useState("");
  const [result, setResult] = useState<AuthorSeriesCards | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);

  function handleFailure(cause: unknown) {
    if (cause instanceof PlatformAuthError && cause.status === 401) {
      onLoggedOut();
      return;
    }
    setError(true);
  }

  useEffect(() => {
    let cancelled = false;
    platformRecords.authorScenarioTables(scenarioId).then(
      (payload) => {
        if (!cancelled) setData(payload);
      },
      (cause) => {
        if (!cancelled) handleFailure(cause);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [scenarioId]);

  async function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!data?.scenario.seriesId || busy) return;
    setBusy(true);
    setError(false);
    try {
      setResult(await platformRecords.authorSeriesCards(data.scenario.seriesId, search));
    } catch (cause) {
      handleFailure(cause);
    } finally {
      setBusy(false);
    }
  }

  if (error && !data) {
    return <main className="platform-records-page"><p className="platform-error" role="alert">{copy.notFound}</p></main>;
  }
  if (!data) {
    return <main className="platform-records-page"><p>{copy.loading}</p></main>;
  }

  return (
    <main className="platform-records-page">
      <header className="platform-records-hero">
        <BookMarked aria-hidden="true" size={30} />
        <div><p>{copy.authorRecords}</p><h1>{data.scenario.name}</h1><span>{copy.authorRecordsBody}</span></div>
        <Link className="platform-secondary-button" to={data.proposalQueueHref}>{copy.proposalQueue}</Link>
      </header>
      {error ? <p className="platform-error" role="alert">{copy.actionFailed}</p> : null}
      <section className="platform-records-panel">
        <header><UsersRound aria-hidden="true" size={20} /><h2>{copy.scenarioTables}</h2></header>
        <div className="platform-author-table-list">
          {data.tables.length ? data.tables.map((item) => (
            <article key={item.id}>
              <header>
                <strong>{copy.tableIdentifier(item.id)}</strong>
                <span className="platform-status-badge">{copy.tableStatus(item.status)}</span>
              </header>
              <p>{copy.authorTableMeta(item.participantCount, item.startedAt || item.createdAt)}</p>
              {item.record ? (
                <div className="platform-author-terminal-record">
                  <p>{item.record.settlement?.summary || copy.noSummary}</p>
                  {item.record.endingNarrative ? <blockquote>{item.record.endingNarrative}</blockquote> : null}
                  <small>{copy.resourceCount(item.record.resources.length)}</small>
                  <section>
                    <h3><ShieldCheck aria-hidden="true" size={17} />{copy.auditTrace}</h3>
                    {item.record?.audits.length ? <DetailView className="platform-record-detail" label={copy.auditTrace} value={item.record.audits} /> : <p>{copy.noAudit}</p>}
                  </section>
                </div>
              ) : <p>{copy.activeAuthorMetadataOnly}</p>}
            </article>
          )) : <p>{copy.noTables}</p>}
        </div>
      </section>
      <section className="platform-records-panel">
        <header><Search aria-hidden="true" size={20} /><h2>{copy.npcSearch}</h2></header>
        <p>{copy.npcSearchBody}</p>
        <form className="platform-inline-form" onSubmit={submitSearch}>
          <label className="platform-field platform-field-grow"><span>{copy.npcQuery}</span><input onChange={(event) => setSearch(event.target.value)} value={search} /></label>
          <button className="platform-primary-button" disabled={busy || !data.scenario.seriesId} type="submit">{busy ? copy.searching : copy.searchAction}</button>
        </form>
        <div className="platform-card-tree-grid">
          {result?.cards.map((card) => (
            <article className="platform-card-tree" key={card.cardId}>
              <header><strong>{card.name}</strong>{card.readOnly ? <span className="platform-status-badge">{copy.readOnly}</span> : null}</header>
              <small>{copy.cardOwner(card.ownerAccountId)}</small>
              <DetailView className="platform-record-detail" label={card.name} value={card.sheet} />
              <ol>
                {card.chapters.map((chapter) => (
                  <li key={chapter.nodeId}>
                    <strong>{copy.cardNodeKind(chapter.kind)}</strong>
                    <DetailView className="platform-record-detail" label={copy.cardNodeKind(chapter.kind)} value={chapter.experience} />
                  </li>
                ))}
              </ol>
            </article>
          ))}
          {result && !result.cards.length ? <p>{copy.noNpcCards}</p> : null}
        </div>
      </section>
    </main>
  );
}
