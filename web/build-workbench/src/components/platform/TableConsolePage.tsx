import { useEffect, useState, type FormEvent } from "react";
import { Award, Clock3, Eye, Flag, LogOut, Pause, Play, Plus, RotateCcw, Send, ShieldCheck, Trash2, UsersRound } from "lucide-react";

import { platformTables, type TableConsole } from "../../api/platformTables";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import { useConfirmation } from "../foundation/ConfirmationProvider.tsx";
import DetailView from "../foundation/DetailView";
import { useToast } from "../foundation/ToastProvider.tsx";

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
  const { confirmAction } = useConfirmation();
  const { showToast } = useToast();
  const [data, setData] = useState<TableConsole | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [inviteQq, setInviteQq] = useState("");
  const [deadline, setDeadline] = useState("");
  const [hostPlays, setHostPlays] = useState(true);
  const [safetyItems, setSafetyItems] = useState<string[]>([]);
  const [customDeparture, setCustomDeparture] = useState("");
  const [customSettlement, setCustomSettlement] = useState("");
  const [achievementSeatId, setAchievementSeatId] = useState("");
  const [achievementDefinitionId, setAchievementDefinitionId] = useState("");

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
      if (cause.message === "table_not_active") {
        return copy.errors.notActive;
      }
      if (cause.message === "table_not_suspended") {
        return copy.errors.notSuspended;
      }
      if (cause.message === "table_run_validation_failed") {
        return copy.errors.runValidationFailed;
      }
      if (cause.message === "engine_validation_unavailable") {
        return copy.errors.runValidationUnavailable;
      }
      if (cause.message === "group_legacy_run_active") {
        return copy.errors.legacyRunActive;
      }
      if (cause.message === "departure_request_missing") {
        return copy.errors.departureMissing;
      }
      if (cause.message === "departure_selection_invalid") {
        return copy.errors.departureSelectionInvalid;
      }
      if (cause.message === "decision_pending") {
        return copy.errors.decisionPending;
      }
      if (cause.message === "settlement_decision_missing") {
        return copy.errors.settlementMissing;
      }
      if (cause.message === "settlement_selection_invalid") {
        return copy.errors.settlementSelectionInvalid;
      }
      if (cause.message === "table_not_settleable") {
        return copy.errors.notSettleable;
      }
      if (cause.message === "award_window_closed") {
        return copy.errors.awardWindowClosed;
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
      const acceptedSeat = next.seats.find((seat) => seat.inviteStatus === "accepted");
      setAchievementSeatId((current) => next.seats.some((seat) => seat.id === current && seat.inviteStatus === "accepted") ? current : acceptedSeat?.id || "");
      setAchievementDefinitionId((current) => next.achievementDefinitions.some((definition) => definition.id === current) ? current : next.achievementDefinitions[0]?.id || "");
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

  async function runDestructive(actionLabel: string, operation: () => Promise<unknown>) {
    if (!await confirmAction({ actionLabel })) {
      return;
    }
    const succeeded = await run(operation);
    showToast({
      tone: succeeded ? "success" : "error",
      message: succeeded
        ? workbenchCopy.interactions.actionSucceeded(actionLabel)
        : workbenchCopy.interactions.actionFailed(actionLabel),
    });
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

  async function submitCustomDeparture(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const customText = customDeparture.trim();
    if (!customText) {
      return;
    }
    if (await run(() => platformTables.confirmDeparture(tableId, { customText }))) {
      setCustomDeparture("");
    }
  }

  async function submitCustomSettlement(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const customText = customSettlement.trim();
    if (!customText) {
      return;
    }
    if (await run(() => platformTables.confirmSettlement(tableId, { customText }))) {
      setCustomSettlement("");
    }
  }

  async function submitAchievement(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!achievementSeatId || !achievementDefinitionId) {
      return;
    }
    await run(() => platformTables.addAchievement(tableId, achievementSeatId, achievementDefinitionId));
  }

  const terminal = Boolean(data && ["active", "suspended", "settled", "aborted", "cancelled"].includes(data.table.status));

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
                <span>{seat.qqUserId || copy.unknownPlayer}<small>{copy.seatState(copy.inviteStatusLabel(seat.inviteStatus), seat.ready)}</small>{seat.departureKind ? <small>{copy.departureOutcome(seat.departureKind, seat.departureNarrative)}</small> : null}</span>
                <div className="platform-actions">
                  {seat.fitnessBlocked ? <span className="platform-error">{copy.fitnessBlocked}</span> : null}
                  {seat.fitnessBlocked && seat.fitnessIssues?.length ? <ul className="platform-fitness-issues" aria-label={copy.fitnessIssuesTitle}>{seat.fitnessIssues.map((issue) => <li key={issue}>{issue}</li>)}</ul> : null}
                  {seat.fitnessBlocked ? <button className="platform-secondary-button" disabled={busy || terminal} onClick={() => void runDestructive(copy.overrideFitness, () => platformTables.overrideFitness(tableId, seat.id, seat.workingRevision ?? 0))} type="button"><ShieldCheck aria-hidden="true" size={16} />{copy.overrideFitness}</button> : null}
                  {data.table.status === "active" && seat.inviteStatus === "accepted" ? <button className="platform-secondary-button" disabled={busy || Boolean(data.departure) || Boolean(data.settlementDecision)} onClick={() => void run(() => platformTables.requestDeparture(tableId, seat.id))} type="button"><LogOut aria-hidden="true" size={16} />{copy.departureAction}</button> : null}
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
                <button className="platform-secondary-button" disabled={busy} onClick={() => void runDestructive(copy.cancelAction, () => platformTables.decide(tableId, "cancel"))} type="button">{copy.cancelAction}</button>
              </div>
            </article>
          ) : null}
          {data.table.status === "active" || data.table.status === "suspended" ? (
            <article className="platform-table-card">
              <h2>{copy.intermissionTitle}</h2>
              <div className="platform-actions">
                {data.table.status === "active" ? <button className="platform-secondary-button" disabled={busy} onClick={() => void run(() => platformTables.suspendTable(tableId))} type="button"><Pause aria-hidden="true" size={16} />{copy.suspendAction}</button> : null}
                {data.table.status === "suspended" ? <button className="platform-primary-button" disabled={busy} onClick={() => void run(() => platformTables.resumeTable(tableId))} type="button"><RotateCcw aria-hidden="true" size={16} />{copy.resumeAction}</button> : null}
              </div>
              <h3>{copy.suspensionSummaryTitle}</h3>
              <p>{data.table.suspensionSummary || copy.noSuspensionSummary}</p>
            </article>
          ) : null}
          {data.table.status === "active" || data.table.status === "suspended" ? (
            <article className="platform-table-card">
              <h2>{copy.settlementTitle}</h2>
              <p>{copy.settlementBody}</p>
              <button className="platform-primary-button" disabled={busy || Boolean(data.departure) || Boolean(data.settlementDecision)} onClick={() => void run(() => platformTables.requestSettlement(tableId))} type="button">
                <Flag aria-hidden="true" size={16} />
                {copy.requestSettlement}
              </button>
            </article>
          ) : null}
          {data.departure ? (
            <article className="platform-table-card platform-form">
              <h2>{copy.departurePending}</h2>
              <div className="platform-actions">
                {data.departure.options.map((option, index) => <button className="platform-secondary-button" disabled={busy} key={`${option.kind}-${index}`} onClick={() => void run(() => platformTables.confirmDeparture(tableId, { selection: index + 1 }))} type="button">{copy.departureChoose(index + 1)} · {option.text}{option.kind === "died" ? ` · ${copy.departureDiedOption}` : ""}</button>)}
              </div>
              <form className="platform-form" onSubmit={submitCustomDeparture}>
                <label className="platform-field"><span>{copy.departureCustomLabel}</span><input disabled={busy} maxLength={800} onChange={(event) => setCustomDeparture(event.target.value)} required value={customDeparture} /></label>
                <button className="platform-primary-button" disabled={busy || !customDeparture.trim()} type="submit">{copy.departureCustomAction}</button>
              </form>
            </article>
          ) : null}
          {data.settlementDecision ? (
            <article className="platform-table-card platform-form">
              <h2>{copy.settlementPending}</h2>
              {Object.keys(data.settlementDecision.cardGrowthProposals).length ? <section className="platform-card-growth-preview"><h3>{copy.cardGrowthPreviewTitle}</h3><DetailView label={copy.cardGrowthPreviewTitle} value={data.settlementDecision.cardGrowthProposals} /></section> : null}
              <div className="platform-actions">
                {data.settlementDecision.options.map((option, index) => <button className="platform-secondary-button" disabled={busy} key={`${option.kind}-${index}`} onClick={() => void run(() => platformTables.confirmSettlement(tableId, { selection: index + 1 }))} type="button">{copy.settlementChoose(index + 1)} · {option.text}{option.kind === "aborted" ? ` · ${copy.settlementAbortedOption}` : ""}</button>)}
              </div>
              <form className="platform-form" onSubmit={submitCustomSettlement}>
                <label className="platform-field"><span>{copy.settlementCustomLabel}</span><input disabled={busy} maxLength={800} onChange={(event) => setCustomSettlement(event.target.value)} required value={customSettlement} /></label>
                <button className="platform-primary-button" disabled={busy || !customSettlement.trim()} type="submit">{copy.settlementCustomAction}</button>
              </form>
            </article>
          ) : null}
          {data.settlement ? (
            <article className="platform-table-card">
              <h2>{copy.settlementSummaryTitle}</h2>
              <span className="platform-status-badge">{copy.settlementKind(data.settlement.kind)}</span>
              <p>{data.settlement.summary}</p>
              <h3><Eye aria-hidden="true" size={16} />{copy.revealSummaryTitle}</h3>
              {data.settlement.revealEntries.length ? <ul className="platform-table-list">{data.settlement.revealEntries.map((entry) => <li key={entry.entryId}><span><strong>{entry.documentKey}</strong><small>{entry.summary || copy.noRevealSummary}</small></span></li>)}</ul> : <p>{copy.noRevealEntries}</p>}
              <h3><Award aria-hidden="true" size={16} />{copy.achievementsTitle}</h3>
              {data.settlement.achievements.length ? <ul className="platform-table-list">{data.settlement.achievements.map((award) => <li key={award.id}><span><strong>{award.name}</strong><small>{copy.achievementRecipient(data.seats.find((seat) => seat.id === award.seatId)?.qqUserId || copy.unknownPlayer)}</small><small>{award.reason || award.condition}</small></span><button className="platform-icon-button" disabled={busy} onClick={() => void runDestructive(copy.revokeAchievement, () => platformTables.revokeAchievement(tableId, award.id))} title={copy.revokeAchievement} type="button"><Trash2 aria-hidden="true" size={16} /><span>{copy.revokeAchievement}</span></button></li>)}</ul> : <p>{copy.noAchievements}</p>}
              <form className="platform-form" onSubmit={submitAchievement}>
                <h3>{copy.achievementCorrectionTitle}</h3>
                <label className="platform-field"><span>{copy.achievementSeat}</span><select disabled={busy} onChange={(event) => setAchievementSeatId(event.target.value)} required value={achievementSeatId}>{data.seats.filter((seat) => seat.inviteStatus === "accepted").map((seat) => <option key={seat.id} value={seat.id}>{seat.qqUserId || copy.unknownPlayer}</option>)}</select></label>
                <label className="platform-field"><span>{copy.achievementDefinition}</span><select disabled={busy} onChange={(event) => setAchievementDefinitionId(event.target.value)} required value={achievementDefinitionId}>{data.achievementDefinitions.map((definition) => <option key={definition.id} value={definition.id}>{definition.name}{definition.hidden ? ` · ${copy.hiddenAchievement}` : ""}</option>)}</select></label>
                <button className="platform-secondary-button" disabled={busy || !achievementSeatId || !achievementDefinitionId} type="submit"><Plus aria-hidden="true" size={16} />{copy.addAchievement}</button>
              </form>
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
