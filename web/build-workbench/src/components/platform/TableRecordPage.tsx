import { Award, BookOpenText, Eye, RotateCcw, ShieldCheck, UsersRound } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import {
  platformRecords,
  type RecordResource,
  type TableRecord,
} from "../../api/platformRecords";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import DetailView from "../foundation/DetailView";

type TableRecordPageProps = {
  tableId: string;
  onLoggedOut: () => void;
};

const PAGE_SIZE = 2_000;

function ResourceReader({ tableId, resource }: { tableId: string; resource: RecordResource }) {
  const copy = workbenchCopy.platform.records;
  const [text, setText] = useState("");
  const [nextOffset, setNextOffset] = useState(0);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);

  async function loadPage(offset: number) {
    if (busy || done) return;
    setBusy(true);
    setError(false);
    try {
      const page = await platformRecords.tableResource(tableId, resource.resourceId, offset, PAGE_SIZE);
      setText((current) => current + page.text);
      setNextOffset(page.nextOffset);
      setDone(page.done);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    setText("");
    setNextOffset(0);
    setDone(false);
    setError(false);
    void platformRecords.tableResource(tableId, resource.resourceId, 0, PAGE_SIZE).then(
      (page) => {
        setText(page.text);
        setNextOffset(page.nextOffset);
        setDone(page.done);
      },
      () => setError(true),
    );
  }, [resource.resourceId, tableId]);

  return (
    <div className="platform-record-reader">
      <pre>{text || copy.emptyResource}</pre>
      {error ? <p className="platform-error" role="alert">{copy.resourceFailed}</p> : null}
      {!done ? (
        <button className="platform-secondary-button" disabled={busy} onClick={() => void loadPage(nextOffset)} type="button">
          {busy ? copy.loadingPage : copy.loadNextPage}
        </button>
      ) : <small>{copy.resourceComplete}</small>}
    </div>
  );
}

export default function TableRecordPage({ tableId, onLoggedOut }: TableRecordPageProps) {
  const copy = workbenchCopy.platform.records;
  const [record, setRecord] = useState<TableRecord | null>(null);
  const [selectedResourceId, setSelectedResourceId] = useState("");
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    platformRecords.tableRecord(tableId).then(
      (payload) => {
        if (cancelled) return;
        setRecord(payload);
        setSelectedResourceId(payload.resources[0]?.resourceId ?? "");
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
  }, [onLoggedOut, tableId]);

  const selected = useMemo(
    () => record?.resources.find((item) => item.resourceId === selectedResourceId) ?? null,
    [record, selectedResourceId],
  );
  const replayResources = record?.resources.filter((item) => item.kind === "public") ?? [];
  const revealedResources = record?.resources.filter((item) => item.kind !== "public") ?? [];

  if (error) {
    return <main className="platform-records-page"><p className="platform-error" role="alert">{copy.notFound}</p></main>;
  }
  if (!record) {
    return <main className="platform-records-page"><p>{copy.loading}</p></main>;
  }

  return (
    <main className="platform-records-page">
      <header className="platform-records-hero">
        <BookOpenText aria-hidden="true" size={30} />
        <div>
          <p>{copy.tableRecord}</p>
          <h1>{record.table.scenarioName}</h1>
          <span>{copy.tableMeta(record.table.participantCount, record.table.scenarioVersion)}</span>
        </div>
        <span className="platform-status-badge">{copy.tableStatus(record.table.status)}</span>
      </header>
      <section className="platform-records-panel platform-record-summary">
        <header><ShieldCheck aria-hidden="true" size={20} /><h2>{copy.settlementSummary}</h2></header>
        {record.settlement ? (
          <>
            <p>{record.settlement.summary}</p>
            {record.endingNarrative ? <blockquote>{record.endingNarrative}</blockquote> : null}
            <details><summary>{copy.seatSlices}</summary><DetailView className="platform-record-detail" label={copy.seatSlices} value={record.settlement.seatSummaries} /></details>
          </>
        ) : <p>{copy.activeMetadataOnly}</p>}
      </section>
      <div className="platform-records-grid">
        <section className="platform-records-panel platform-record-reader-panel">
          <header><BookOpenText aria-hidden="true" size={20} /><h2>{copy.replay}</h2></header>
          <div className="platform-resource-tabs">
            {[...replayResources, ...revealedResources].map((resource) => (
              <button
                aria-pressed={selectedResourceId === resource.resourceId}
                className={selectedResourceId === resource.resourceId ? "is-active" : ""}
                key={resource.resourceId}
                onClick={() => setSelectedResourceId(resource.resourceId)}
                type="button"
              >
                {copy.resourceLabel(resource.kind, resource.seatId)}
              </button>
            ))}
          </div>
          {selected ? <ResourceReader key={selected.resourceId} resource={selected} tableId={tableId} /> : <p>{copy.noResources}</p>}
        </section>
        <section className="platform-records-panel">
          <header><Eye aria-hidden="true" size={20} /><h2>{copy.revealedArchive}</h2></header>
          {revealedResources.length ? (
            <ul className="platform-plain-list">
              {revealedResources.map((resource) => <li key={resource.resourceId}>{copy.resourceLabel(resource.kind, resource.seatId)}</li>)}
            </ul>
          ) : <p>{record.settlement ? copy.noRevealedResources : copy.revealAfterSettlement}</p>}
        </section>
        <section className="platform-records-panel">
          <header><UsersRound aria-hidden="true" size={20} /><h2>{copy.cardSnapshots}</h2></header>
          <div className="platform-record-list">
            {record.snapshots.length ? record.snapshots.map((snapshot) => (
              <article key={snapshot.id}>
                <strong>{snapshot.cardName}</strong>
                <small>{copy.snapshotTakenAt(snapshot.takenAt)}</small>
                <DetailView className="platform-record-detail" label={snapshot.cardName} value={snapshot.sheet} />
              </article>
            )) : <p>{copy.noSnapshots}</p>}
          </div>
        </section>
        <section className="platform-records-panel">
          <header><Award aria-hidden="true" size={20} /><h2>{copy.achievements}</h2></header>
          <div className="platform-record-list">
            {record.achievements.length ? record.achievements.map((achievement) => (
              <article key={achievement.id}><strong>{achievement.name}</strong><p>{achievement.condition}</p></article>
            )) : <p>{copy.noAchievements}</p>}
          </div>
          {record.reopenHref ? <Link className="platform-secondary-button" to={record.reopenHref}><RotateCcw aria-hidden="true" size={16} />{copy.reopenTable}</Link> : null}
        </section>
      </div>
    </main>
  );
}
