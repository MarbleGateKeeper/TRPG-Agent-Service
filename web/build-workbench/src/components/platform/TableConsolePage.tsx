import { useEffect, useState, type FormEvent } from "react";
import { Clock3, Play, Send, ShieldCheck, UsersRound } from "lucide-react";

import { platformTables, type TableConsole } from "../../api/platformTables";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";

type TableConsolePageProps = {
  tableId: string;
  onLoggedOut: () => void;
  reloadToken?: number;
  onChanged?: () => void;
};

function VersionSpectrum({ table }: { table: TableConsole["table"] }) {
  const copy = workbenchCopy.platform.tables;
  return (
    <div className="platform-version-spectrum" aria-label={copy.versionSpectrumAriaLabel}>
      <strong>{copy.scenarioVersionLabel(table.scenarioVersion.version)}</strong>
      {table.ruleStackPackages.map((entry) => <span key={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</span>)}
      {table.backgroundStackPackages.map((entry) => <span key={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</span>)}
    </div>
  );
}

export default function TableConsolePage({ tableId, onLoggedOut, reloadToken = 0, onChanged }: TableConsolePageProps) {
  const copy = workbenchCopy.platform.tables;
  const [data, setData] = useState<TableConsole | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [inviteQq, setInviteQq] = useState("");
  const [deadline, setDeadline] = useState("");
  const [hostPlays, setHostPlays] = useState(true);
  const [safetyItems, setSafetyItems] = useState<string[]>([]);

  function sessionLost(cause: unknown): boolean {
    return cause instanceof PlatformAuthError && cause.status === 401;
  }

  function failureCopy(cause: unknown): string {
    if (cause instanceof PlatformAuthError) {
      if (cause.message === "group_active_table_conflict") {
        return copy.errors.groupConflict;
      }
      if (cause.message === "invalid_table_transition") {
        return copy.errors.invalidTableTransition;
      }
      if (cause.message === "table_not_ready") {
        return copy.errors.notReady;
      }
      if (cause.message === "table_full") {
        return copy.errors.tableFull;
      }
      if (cause.message === "card_unfit") {
        return copy.errors.cardUnfit;
      }
      if (cause.message === "card_fitness_override_stale") {
        return copy.errors.overrideStale;
      }
      if (cause.status === 404) {
        return copy.errors.notFound;
      }
    }
    return copy.actionFailed;
  }

  // Backend timestamps are UTC ISO; datetime-local is interpreted in the local
  // timezone, so convert through Date first. Otherwise a UTC+8 user saving the
  // form untouched silently moves the deadline 8 hours earlier (review H1).
  function toLocalInputValue(iso: string): string {
    const value = new Date(iso);
    const offsetMs = value.getTimezoneOffset() * 60_000;
    return new Date(value.getTime() - offsetMs).toISOString().slice(0, 16);
  }

  async function load() {
    try {
      const [next, safety] = await Promise.all([
        platformTables.console(tableId),
        platformTables.safetyMerged(tableId),
      ]);
      setData(next);
      setSafetyItems(safety.items);
      setDeadline(toLocalInputValue(next.table.deadlineAt));
      setHostPlays(next.table.hostPlays);
      setError(null);
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(failureCopy(cause));
    }
  }

  useEffect(() => {
    void load();
  }, [tableId, reloadToken]);

  async function run(operation: () => Promise<unknown>): Promise<boolean> {
    if (busy) {
      return false;
    }
    setBusy(true);
    setError(null);
    try {
      await operation();
      onChanged?.();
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

  async function submitConfig(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await run(() => platformTables.configure(tableId, {
      deadlineAt: new Date(deadline).toISOString(),
      hostPlays,
    }));
  }

  async function submitInvite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (await run(() => platformTables.invite(tableId, inviteQq.trim()))) {
      setInviteQq("");
    }
  }

  const terminal = Boolean(data && ["active", "suspended", "settled", "cancelled"].includes(data.table.status));

  if (!data && !error) {
    return <section className="platform-workspace"><p>{copy.loading}</p></section>;
  }
  return (
    <section className="platform-workspace" aria-labelledby="table-console-title">
      <header className="platform-workspace-header">
        <UsersRound aria-hidden="true" size={24} />
        <div><p>{copy.consoleEyebrow}</p><h1 id="table-console-title">{data?.table.scenarioName || copy.consoleTitle}</h1><span>{data ? copy.tableLabel(data.table.id) : copy.loadFailed}</span></div>
      </header>
      {error ? <p className="platform-error" role="alert">{error}</p> : null}
      {data ? (
        <div className="platform-table-grid">
          <article className="platform-table-card">
            <h2>{copy.versionSpectrumTitle}</h2>
            <VersionSpectrum table={data.table} />
            <span className="platform-status-badge">{copy.tableStatusLabel(data.table.status)}</span>
          </article>
          <article className="platform-table-card">
            <h2>{copy.readinessTitle}</h2>
            <ul className="platform-table-list">
              {data.seats.map((seat) => <li key={seat.id}>
                <span>{seat.qqUserId || copy.unknownPlayer}<small>{copy.seatState(copy.inviteStatusLabel(seat.inviteStatus), seat.ready)}</small></span>
                <div className="platform-actions">
                  {seat.fitnessBlocked ? <span className="platform-error">{copy.fitnessBlocked}</span> : null}
                  {seat.fitnessBlocked && seat.fitnessIssues?.length ? <ul className="platform-fitness-issues" aria-label={copy.fitnessIssuesTitle}>{seat.fitnessIssues.map((issue) => <li key={issue}>{issue}</li>)}</ul> : null}
                  {seat.fitnessBlocked ? <button className="platform-secondary-button" disabled={busy || terminal} onClick={() => void run(() => platformTables.overrideFitness(tableId, seat.id, seat.workingRevision ?? 0))} type="button"><ShieldCheck aria-hidden="true" size={16} />{copy.overrideFitness}</button> : null}
                </div>
              </li>)}
            </ul>
          </article>
          <article className="platform-table-card">
            <h2>{copy.safetyMergedTitle}</h2>
            {safetyItems.length ? <ul className="platform-table-list">{safetyItems.map((item) => <li key={item}><span>{item}</span></li>)}</ul> : <p>{copy.noSafety}</p>}
            <p>{copy.safetyAnonymous}</p>
          </article>
          <form className="platform-table-card platform-form" onSubmit={submitInvite}>
            <h2>{copy.inviteTitle}</h2>
            <label className="platform-field"><span>{copy.inviteQq}</span><input disabled={busy || terminal} inputMode="numeric" onChange={(event) => setInviteQq(event.target.value)} pattern="\d+" required value={inviteQq} /></label>
            <button className="platform-secondary-button" disabled={busy || terminal} type="submit"><Send aria-hidden="true" size={16} />{copy.inviteAction}</button>
          </form>
          <form className="platform-table-card platform-form" onSubmit={submitConfig}>
            <h2>{copy.configTitle}</h2>
            <label className="platform-field"><span>{copy.deadline}</span><input disabled={busy || terminal} onChange={(event) => setDeadline(event.target.value)} required type="datetime-local" value={deadline} /></label>
            <label className="platform-checkbox"><input checked={hostPlays} disabled={busy || terminal} onChange={(event) => setHostPlays(event.target.checked)} type="checkbox" /><span>{copy.hostPlays}</span></label>
            <button className="platform-secondary-button" disabled={busy || terminal} type="submit"><Clock3 aria-hidden="true" size={16} />{copy.saveConfig}</button>
          </form>
          {data.table.decisionRequestedAt ? (
            <article className="platform-table-card">
              <h2>{copy.decisionTitle}</h2>
              <div className="platform-actions">
                <button className="platform-secondary-button" disabled={busy || !deadline} onClick={() => void run(() => platformTables.decide(tableId, "extend", new Date(deadline).toISOString()))} type="button">{copy.extendAction}</button>
                <button className="platform-secondary-button" disabled={busy} onClick={() => void run(() => platformTables.decide(tableId, "start_without_unready"))} type="button">{copy.startWithoutUnready}</button>
                <button className="platform-secondary-button" disabled={busy} onClick={() => void run(() => platformTables.decide(tableId, "cancel"))} type="button">{copy.cancelAction}</button>
              </div>
            </article>
          ) : null}
          <article className="platform-table-card">
            <h2>{copy.startTitle}</h2>
            <button className="platform-primary-button" disabled={busy || data.table.status !== "ready"} onClick={() => void run(() => platformTables.start(tableId))} type="button"><Play aria-hidden="true" size={16} />{copy.startAction}</button>
          </article>
        </div>
      ) : null}
    </section>
  );
}
