import { BookOpen, Clock3, Crown, ScrollText } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { platformRecords, type SeriesHome } from "../../api/platformRecords";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import DetailView from "../foundation/DetailView";

type SeriesHomePageProps = {
  seriesId: string;
  onLoggedOut: () => void;
};

export default function SeriesHomePage({ seriesId, onLoggedOut }: SeriesHomePageProps) {
  const copy = workbenchCopy.platform.records;
  const [home, setHome] = useState<SeriesHome | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setHome(null);
    setError(false);
    platformRecords.seriesHome(seriesId).then(
      (payload) => {
        if (!cancelled) setHome(payload);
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
  }, [onLoggedOut, seriesId]);

  if (error) {
    return <main className="platform-records-page"><p className="platform-error" role="alert">{copy.loadFailed}</p></main>;
  }
  if (!home) {
    return <main className="platform-records-page"><p>{copy.loading}</p></main>;
  }

  return (
    <main className="platform-records-page">
      <header className="platform-records-hero">
        <BookOpen aria-hidden="true" size={30} />
        <div>
          <p>{copy.seriesHome}</p>
          <h1>{home.series.name}</h1>
          <span>{home.series.summary || copy.noSummary}</span>
        </div>
        <span className="platform-status-badge">{copy.publishLevel(home.series.publishLevel)}</span>
      </header>
      <div className="platform-records-grid">
        <section className="platform-records-panel">
          <header><BookOpen aria-hidden="true" size={20} /><h2>{copy.encyclopedia}</h2></header>
          <div className="platform-record-list">
            {home.encyclopedia.length ? home.encyclopedia.map((item) => (
              <article key={item.id}>
                <strong>{item.title}</strong>
                <p>{item.summary || copy.noSummary}</p>
                {item.stateDelta ? <DetailView className="platform-record-detail" label={item.title} value={item.stateDelta} /> : null}
              </article>
            )) : <p>{copy.noEncyclopedia}</p>}
          </div>
        </section>
        <section className="platform-records-panel">
          <header><Clock3 aria-hidden="true" size={20} /><h2>{copy.timeline}</h2></header>
          <ol className="platform-record-list platform-record-timeline">
            {home.timeline.length ? home.timeline.map((item) => (
              <li key={item.id}>
                <strong>{item.title}</strong>
                <p>{item.summary || copy.noSummary}</p>
                {item.adoptedProposal ? <small>{copy.adoptedEvolution(item.adoptedProposal.channel)}</small> : null}
                {item.sourceTableHref ? <Link to={item.sourceTableHref}>{copy.openSourceTable}</Link> : null}
              </li>
            )) : <li>{copy.noTimeline}</li>}
          </ol>
        </section>
        <section className="platform-records-panel">
          <header><ScrollText aria-hidden="true" size={20} /><h2>{copy.tableArchive}</h2></header>
          <div className="platform-record-list">
            {home.tables.length ? home.tables.map((item) => (
              <article key={item.id}>
                <strong>{item.scenarioName}</strong>
                <span className="platform-status-badge">{copy.tableStatus(item.status)}</span>
                <small>{copy.recordedAt(item.createdAt)}</small>
                <Link to={item.recordHref}>{copy.openTableRecord}</Link>
              </article>
            )) : <p>{copy.noTables}</p>}
          </div>
        </section>
        <section className="platform-records-panel">
          <header><Crown aria-hidden="true" size={20} /><h2>{copy.hallOfFame}</h2></header>
          <div className="platform-record-list">
            {home.hallOfFame.length ? home.hallOfFame.map((item) => (
              <article className={item.kind === "died" ? "is-memorial" : ""} key={item.nodeId}>
                <strong>{item.cardName}</strong>
                <span className="platform-status-badge">{copy.cardNodeKind(item.kind)}</span>
                <p>{item.summary || copy.noExperience}</p>
                {item.achievements.length ? <small>{copy.achievementCount(item.achievements.length)}</small> : null}
              </article>
            )) : <p>{copy.noHallOfFame}</p>}
          </div>
        </section>
      </div>
    </main>
  );
}
