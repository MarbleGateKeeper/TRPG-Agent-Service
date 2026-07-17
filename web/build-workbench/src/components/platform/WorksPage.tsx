import { useEffect, useState, type FormEvent } from "react";
import { Archive, ArrowDown, Check, Download, ExternalLink, FileUp, Library, Plus, Rocket, Search, Trash2 } from "lucide-react";

import {
  platformAuthor,
  type AuthorMemoryHit,
  type AuthorMemorySearchResult,
  type AuthorWorks,
  type EntityVersion,
  type EvolutionProposal,
  type ProductType,
  type PublishGrant,
  type PublishLevel,
  type SubjectKind,
  type WorkbenchTarget,
} from "../../api/platformAuthor";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";

type WorksPageProps = {
  onLoggedOut: () => void;
};

function memoryEntityId(hit: AuthorMemoryHit, key: string): string | null {
  const value = hit.entityRef[key];
  return typeof value === "string" && value ? value : null;
}

function memoryTargetHref(hit: AuthorMemoryHit, fallbackSeriesId: string): string {
  const tableId = hit.source.tableId
    || memoryEntityId(hit, "tableId")
    || memoryEntityId(hit, "sourceTableId");
  if (tableId) {
    return `/platform/tables/${encodeURIComponent(tableId)}/record`;
  }
  const scenarioId = memoryEntityId(hit, "scenarioId");
  if (scenarioId) {
    return `/platform/author/scenarios/${encodeURIComponent(scenarioId)}/records`;
  }
  const seriesId = hit.source.seriesId || fallbackSeriesId;
  return `/platform/series/${encodeURIComponent(seriesId)}`;
}

type GrantManagerProps = {
  subjectKind: SubjectKind;
  subjectId: string;
  grants: PublishGrant[];
  busy: boolean;
  onGrant: (kind: SubjectKind, id: string, type: "account" | "group", value: string) => Promise<boolean>;
  onRevoke: (kind: SubjectKind, id: string, grant: PublishGrant) => Promise<void>;
};

function GrantManager({
  subjectKind,
  subjectId,
  grants,
  busy,
  onGrant,
  onRevoke,
}: GrantManagerProps) {
  const copy = workbenchCopy.platform.works;
  const [type, setType] = useState<"account" | "group">("account");
  const [value, setValue] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const normalized = value.trim();
    if (!normalized) {
      return;
    }
    if (await onGrant(subjectKind, subjectId, type, normalized)) {
      setValue("");
    }
  }

  return (
    <div className="platform-grants">
      <h4>{copy.grantsTitle}</h4>
      {grants.length ? (
        <ul>
          {grants.map((grant) => (
            <li key={grant.id}>
              <span>{copy.grantLabel(grant.granteeType, grant.granteeId)}</span>
              <button
                className="platform-icon-button"
                disabled={busy}
                onClick={() => void onRevoke(subjectKind, subjectId, grant)}
                title={copy.revokeAction}
                type="button"
              >
                <Trash2 aria-hidden="true" size={16} />
                <span>{copy.revokeAction}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : <p>{copy.noGrants}</p>}
      <form className="platform-inline-form" onSubmit={submit}>
        <label className="platform-field">
          <span>{copy.grantType}</span>
          <select value={type} onChange={(event) => setType(event.target.value as "account" | "group")}>
            <option value="account">{copy.accountGrant}</option>
            <option value="group">{copy.groupGrant}</option>
          </select>
        </label>
        <label className="platform-field platform-field-grow">
          <span>{copy.grantId}</span>
          <input value={value} onChange={(event) => setValue(event.target.value)} required />
        </label>
        <button className="platform-secondary-button" disabled={busy} type="submit">
          <Plus aria-hidden="true" size={16} />
          {copy.grantAction}
        </button>
      </form>
    </div>
  );
}

function VersionList({ versions }: { versions: EntityVersion[] }) {
  const copy = workbenchCopy.platform.works;
  if (!versions.length) {
    return <p>{copy.noVersions}</p>;
  }
  return (
    <div className="platform-versions">
      <h4>{copy.versionsTitle}</h4>
      <ul>
        {versions.map((version) => (
          <li key={version.id}>
            <div>
              <strong>{copy.versionLabel(version.version)}</strong>
              <span>{version.migrationNotes || copy.noMigrationNotes}</span>
              {version.versionSpectrum ? <div className="platform-version-spectrum" aria-label={copy.versionSpectrumAriaLabel}>
                <strong>{copy.scenarioVersionLabel(version.versionSpectrum.scenarioVersion.version)}</strong>
                {[...version.versionSpectrum.ruleStack, ...version.versionSpectrum.backgroundStack].map((entry) => <span key={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</span>)}
              </div> : null}
            </div>
            <a
              className="platform-secondary-button"
              href={`/platform/api/author/artifacts/by-version/${encodeURIComponent(version.id)}/download`}
            >
              <Download aria-hidden="true" size={16} />
              {copy.downloadVersion}
            </a>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function WorksPage({ onLoggedOut }: WorksPageProps) {
  const copy = workbenchCopy.platform.works;
  const [data, setData] = useState<AuthorWorks | null>(null);
  const [proposals, setProposals] = useState<EvolutionProposal[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importInputKey, setImportInputKey] = useState(0);
  const [imported, setImported] = useState(false);
  const [memorySeriesId, setMemorySeriesId] = useState("");
  const [memoryQuery, setMemoryQuery] = useState("");
  const [memoryResult, setMemoryResult] = useState<AuthorMemorySearchResult | null>(null);
  const [memorySearching, setMemorySearching] = useState(false);
  const [memorySearchError, setMemorySearchError] = useState<string | null>(null);

  function sessionLost(cause: unknown): boolean {
    return cause instanceof PlatformAuthError && cause.status === 401;
  }

  function failureCopy(cause: unknown): string {
    if (cause instanceof PlatformAuthError) {
      if (cause.message === "upload_too_large") {
        return copy.importTooLarge;
      }
      if (
        cause.message === "unsupported_artifact_type"
        || cause.message === "unsupported_domain_type"
        || cause.message === "invalid_content_entry_mapping"
      ) {
        return copy.importInvalid;
      }
      if (cause.message === "proposal_already_decided") {
        return copy.proposalAlreadyDecided;
      }
    }
    return copy.actionFailed;
  }

  async function load() {
    try {
      const [nextWorks, nextProposals] = await Promise.all([
        platformAuthor.works(),
        platformAuthor.evolutionProposals(),
      ]);
      setData(nextWorks);
      setProposals(nextProposals);
      setMemorySeriesId((current) => (
        nextWorks.series.some((series) => series.id === current)
          ? current
          : nextWorks.series[0]?.id ?? ""
      ));
      setError(null);
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(copy.loadFailed);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function run(operation: () => Promise<void>): Promise<boolean> {
    if (busy) {
      return false;
    }
    setBusy(true);
    setError(null);
    setImported(false);
    try {
      await operation();
      await load();
      return true;
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return false;
      }
      setError(failureCopy(cause));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function setPublishLevel(kind: SubjectKind, id: string, level: PublishLevel) {
    await run(() => platformAuthor.setPublishLevel(kind, id, level));
  }

  async function grantSubject(
    kind: SubjectKind,
    id: string,
    type: "account" | "group",
    value: string,
  ): Promise<boolean> {
    return run(() => platformAuthor.grantSubject(kind, id, type, value));
  }

  async function revokeSubject(kind: SubjectKind, id: string, grant: PublishGrant) {
    await run(() => platformAuthor.revokeSubject(kind, id, grant));
  }

  async function openWorkbenchSession(target?: WorkbenchTarget) {
    setBusy(true);
    try {
      const opened = await platformAuthor.openWorkbenchSession(target);
      window.location.href = opened.workbenchUrl;
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(copy.actionFailed);
      setBusy(false);
    }
  }

  async function importPackage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!importFile) {
      return;
    }
    await run(async () => {
      await platformAuthor.importPackage(importFile);
      setImportFile(null);
      setImportInputKey((current) => current + 1);
      setImported(true);
    });
  }

  function selectMemorySeries(seriesId: string) {
    setMemorySeriesId(seriesId);
    setMemoryResult(null);
    setMemorySearchError(null);
  }

  async function searchMemory(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const normalizedQuery = memoryQuery.trim();
    if (!memorySeriesId || !normalizedQuery || memorySearching) {
      return;
    }
    setMemorySearching(true);
    setMemoryResult(null);
    setMemorySearchError(null);
    try {
      const result = await platformAuthor.memorySearch(memorySeriesId, normalizedQuery);
      setMemoryResult(result);
      setMemorySearchError(result.degraded ? copy.memorySearchFailed : null);
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setMemorySearchError(copy.memorySearchFailed);
    } finally {
      setMemorySearching(false);
    }
  }

  function target(productType: ProductType, entityId: string): WorkbenchTarget {
    return { productType, entityId };
  }

  if (!data && !error) {
    return <section className="platform-workspace"><p>{copy.loading}</p></section>;
  }
  if (!data) {
    return (
      <section className="platform-workspace">
        <p className="platform-error" role="alert">{error}</p>
      </section>
    );
  }

  return (
    <section className="platform-workspace" aria-labelledby="platform-works-title">
      <header className="platform-workspace-header">
        <span className="platform-icon" aria-hidden="true"><Library size={24} /></span>
        <div>
          <p>{workbenchCopy.platform.eyebrow}</p>
          <h1 id="platform-works-title">{copy.title}</h1>
          <span>{copy.body}</span>
        </div>
        <button
          className="platform-primary-button"
          disabled={busy}
          onClick={() => void openWorkbenchSession()}
          type="button"
        >
          <Rocket aria-hidden="true" size={17} />
          {copy.openWorkbench}
        </button>
      </header>
      {error ? <p className="platform-error" role="alert">{error}</p> : null}
      <form className="platform-import-card" onSubmit={importPackage}>
        <div>
          <h2>{copy.importTitle}</h2>
          <p>{copy.importHint}</p>
        </div>
        <label className="platform-field platform-field-grow">
          <span>{copy.chooseFile}</span>
          <input
            accept=".zip,application/zip"
            key={importInputKey}
            onChange={(event) => setImportFile(event.target.files?.[0] ?? null)}
            type="file"
          />
        </label>
        <button className="platform-secondary-button" disabled={busy || !importFile} type="submit">
          <FileUp aria-hidden="true" size={17} />
          {busy ? copy.importing : copy.importAction}
        </button>
        {imported ? <p className="platform-success" role="status">{copy.importSuccess}</p> : null}
      </form>
      <section className="platform-memory-search" aria-labelledby="author-memory-search-title">
        <header>
          <span className="platform-icon" aria-hidden="true"><Search size={20} /></span>
          <div>
            <h2 id="author-memory-search-title">{copy.memoryTitle}</h2>
            <p>{copy.memoryBody}</p>
          </div>
        </header>
        <form aria-busy={memorySearching} onSubmit={searchMemory}>
          <label className="platform-field">
            <span>{copy.memorySeriesLabel}</span>
            <select
              disabled={memorySearching || data.series.length === 0}
              onChange={(event) => selectMemorySeries(event.target.value)}
              value={memorySeriesId}
            >
              {data.series.map((series) => (
                <option key={series.id} value={series.id}>{series.name}</option>
              ))}
            </select>
          </label>
          <label className="platform-field platform-field-grow">
            <span>{copy.memoryQueryLabel}</span>
            <input
              maxLength={500}
              onChange={(event) => setMemoryQuery(event.target.value)}
              placeholder={copy.memoryQueryPlaceholder}
              type="search"
              value={memoryQuery}
            />
          </label>
          <button
            className="platform-primary-button"
            disabled={memorySearching || !memorySeriesId || !memoryQuery.trim()}
            type="submit"
          >
            <Search aria-hidden="true" size={16} />
            {memorySearching ? copy.memorySearching : copy.memorySearchAction}
          </button>
        </form>
        <div aria-live="polite" className="platform-memory-results">
          {memorySearching ? <p>{copy.memorySearching}</p> : null}
          {!memorySearching && memorySearchError ? (
            <p className="platform-error" role="alert">{memorySearchError}</p>
          ) : null}
          {!memorySearching && !memorySearchError && memoryResult?.hits.length === 0 ? (
            <p>{copy.memoryEmpty}</p>
          ) : null}
          {!memorySearching && !memorySearchError && memoryResult === null ? (
            <p>{copy.memoryHint}</p>
          ) : null}
          {!memorySearching && !memorySearchError && memoryResult?.hits.length ? (
            <div className="platform-memory-result-list">
              {memoryResult.hits.map((hit) => (
                <article key={hit.id}>
                  <header>
                    <span className="platform-status-badge">{copy.memoryKind(hit.kind)}</span>
                    {hit.versionRef ? <small>{copy.memoryVersion(hit.versionRef)}</small> : null}
                  </header>
                  <p>{hit.snippet}</p>
                  <a className="platform-secondary-button" href={memoryTargetHref(hit, memoryResult.seriesId)}>
                    <ExternalLink aria-hidden="true" size={15} />
                    {copy.memoryOpenSource}
                  </a>
                </article>
              ))}
            </div>
          ) : null}
          {!memorySearching && !memorySearchError && memoryResult?.truncated ? (
            <p className="platform-notice">{copy.memoryTruncated}</p>
          ) : null}
        </div>
      </section>
      <section className="platform-proposal-section" aria-labelledby="evolution-proposals-title">
        <header>
          <h2 id="evolution-proposals-title">{copy.proposalsTitle}</h2>
          <p>{copy.proposalsBody}</p>
        </header>
        {proposals.length ? (
          <div className="platform-proposal-grid">
            {proposals.map((proposal) => (
              <article className="platform-work-card" key={proposal.id}>
                <header>
                  <span className="platform-status-badge">{copy.proposalChannel(proposal.channel)}</span>
                  <h3>{proposal.payload.title}</h3>
                  <p>{proposal.payload.summary}</p>
                  <small>{copy.proposalSource(proposal.tableId)}</small>
                </header>
                <p>{copy.proposalStatus(proposal.status)}</p>
                {proposal.status === "pending" ? (
                  <div className="platform-actions">
                    <button className="platform-primary-button" disabled={busy} onClick={() => void run(() => platformAuthor.adoptEvolutionProposal(proposal.id))} type="button">
                      <Check aria-hidden="true" size={16} />
                      {copy.adoptProposal}
                    </button>
                    {proposal.channel === "world" ? (
                      <button className="platform-secondary-button" disabled={busy} onClick={() => void run(() => platformAuthor.downgradeEvolutionProposal(proposal.id))} type="button">
                        <ArrowDown aria-hidden="true" size={16} />
                        {copy.downgradeProposal}
                      </button>
                    ) : null}
                    <button className="platform-secondary-button" disabled={busy} onClick={() => void run(() => platformAuthor.archiveEvolutionProposal(proposal.id))} type="button">
                      <Archive aria-hidden="true" size={16} />
                      {copy.archiveProposal}
                    </button>
                  </div>
                ) : null}
              </article>
            ))}
          </div>
        ) : <p>{copy.noProposals}</p>}
      </section>
      <div className="platform-work-groups">
        <section>
          <h2>{copy.seriesTitle}</h2>
          {data?.series.length ? data.series.map((series) => (
            <article className="platform-work-card" key={series.id}>
              <header><h3>{series.name}</h3><p>{series.summary || copy.noSummary}</p></header>
              <label className="platform-field">
                <span>{copy.publishLevel}</span>
                <select
                  disabled={busy}
                  onChange={(event) => void setPublishLevel("series", series.id, event.target.value as PublishLevel)}
                  value={series.publishLevel}
                >
                  <option value="private">{copy.privateLevel}</option>
                  <option value="targeted">{copy.targetedLevel}</option>
                  <option value="public">{copy.publicLevel}</option>
                </select>
              </label>
              <GrantManager
                subjectId={series.id}
                subjectKind="series"
                grants={series.grants}
                busy={busy}
                onGrant={grantSubject}
                onRevoke={revokeSubject}
              />
              <a className="platform-secondary-button" href={`/platform/series/${encodeURIComponent(series.id)}`}>
                {workbenchCopy.platform.records.seriesHome}
              </a>
              <a className="platform-secondary-button" href={`/platform/series/${encodeURIComponent(series.id)}/manage`}>
                {copy.seriesDetails}
              </a>
            </article>
          )) : <p>{copy.noSeries}</p>}
        </section>
        <section>
          <h2>{copy.scenariosTitle}</h2>
          {data?.scenarios.length ? data.scenarios.map((scenario) => (
            <article className="platform-work-card" key={scenario.id}>
              <header><h3>{scenario.name}</h3><p>{scenario.summary || copy.noSummary}</p><p>{copy.shareCode}: <code>{scenario.shareCode}</code></p></header>
              <label className="platform-field">
                <span>{copy.publishLevel}</span>
                <select
                  disabled={busy}
                  onChange={(event) => void setPublishLevel("scenarios", scenario.id, event.target.value as PublishLevel)}
                  value={scenario.publishLevel}
                >
                  <option value="private">{copy.privateLevel}</option>
                  <option value="targeted">{copy.targetedLevel}</option>
                  <option value="public">{copy.publicLevel}</option>
                </select>
              </label>
              <VersionList versions={scenario.versions} />
              <GrantManager
                subjectId={scenario.id}
                subjectKind="scenarios"
                grants={scenario.grants}
                busy={busy}
                onGrant={grantSubject}
                onRevoke={revokeSubject}
              />
              <a className="platform-secondary-button" href={`/platform/author/scenarios/${encodeURIComponent(scenario.id)}/records`}>
                {workbenchCopy.platform.records.authorRecords}
              </a>
              <button
                className="platform-primary-button"
                disabled={busy}
                onClick={() => void openWorkbenchSession(target("scenario", scenario.id))}
                type="button"
              >
                <Rocket aria-hidden="true" size={17} />
                {copy.publishNew}
              </button>
            </article>
          )) : <p>{copy.noScenarios}</p>}
        </section>
        <section>
          <h2>{copy.packagesTitle}</h2>
          {data?.contentPackages.length ? data.contentPackages.map((item) => (
            <article className="platform-work-card" key={item.id}>
              <header>
                <h3>{item.name}</h3>
                <p>{copy.packageKind(item.kind, item.overlay)}</p>
                <p>{item.summary || copy.noSummary}</p>
              </header>
              <VersionList versions={item.versions} />
              <button
                className="platform-primary-button"
                disabled={busy}
                onClick={() => void openWorkbenchSession(target(item.kind === "rule" ? "rule-package" : "background-package", item.id))}
                type="button"
              >
                <Rocket aria-hidden="true" size={17} />
                {copy.publishNew}
              </button>
            </article>
          )) : <p>{copy.noPackages}</p>}
        </section>
      </div>
    </section>
  );
}
