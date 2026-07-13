import { useEffect, useState, type FormEvent } from "react";
import { Check, DoorOpen, UserRoundCheck, X } from "lucide-react";

import {
  platformTables,
  type MineTables,
  type TablePreparation,
} from "../../api/platformTables";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import TableConsolePage from "./TableConsolePage";

type TablesPageProps = {
  tableId: string | null;
  onLoggedOut: () => void;
};

export default function TablesPage({ tableId, onLoggedOut }: TablesPageProps) {
  const copy = workbenchCopy.platform.tables;
  const [mine, setMine] = useState<MineTables | null>(null);
  const [preparation, setPreparation] = useState<TablePreparation | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cardName, setCardName] = useState("");
  const [cardSheet, setCardSheet] = useState("{}");
  const [selectedCard, setSelectedCard] = useState("");

  function sessionLost(cause: unknown): boolean {
    return cause instanceof PlatformAuthError && cause.status === 401;
  }

  function failureCopy(cause: unknown): string {
    if (cause instanceof PlatformAuthError) {
      if (cause.message === "card_version_mismatch") {
        return copy.errors.cardVersionMismatch;
      }
      if (cause.message === "invite_not_accepted") {
        return copy.errors.inviteNotAccepted;
      }
      if (cause.status === 404) {
        return copy.errors.notFound;
      }
    }
    return copy.actionFailed;
  }

  async function load() {
    try {
      const preparationRequest = tableId
        ? platformTables.preparation(tableId).catch((cause: unknown) => {
            if (cause instanceof PlatformAuthError && cause.status === 404) {
              return null;
            }
            throw cause;
          })
        : Promise.resolve(null);
      const [nextMine, nextPreparation] = await Promise.all([
        platformTables.mine(),
        preparationRequest,
      ]);
      setMine(nextMine);
      setPreparation(nextPreparation);
      setSelectedCard(nextPreparation?.seat.cardId ?? nextPreparation?.usableCards[0]?.id ?? "");
      setError(tableId && !nextPreparation && !nextMine.hostedTables.some((item) => item.id === tableId)
        ? copy.errors.notFound
        : null);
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
  }, [tableId]);

  async function run(operation: () => Promise<unknown>): Promise<boolean> {
    if (busy) {
      return false;
    }
    setBusy(true);
    setError(null);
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

  async function submitCard(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!tableId || !preparation) {
      return;
    }
    let sheet: Record<string, unknown>;
    try {
      const parsed = JSON.parse(cardSheet) as unknown;
      if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") {
        throw new Error("invalid_sheet");
      }
      sheet = parsed as Record<string, unknown>;
    } catch {
      setError(copy.invalidJson);
      return;
    }
    if (await run(() => platformTables.createCard(tableId, {
      name: cardName,
      sheet,
      ruleVersionRef: preparation.table.ruleStack[0] ?? null,
    }))) {
      setCardName("");
      setCardSheet("{}");
    }
  }

  if (!mine && !error) {
    return <section className="platform-workspace"><p>{copy.loading}</p></section>;
  }
  const isHostedTable = Boolean(
    tableId && mine?.hostedTables.some((item) => item.id === tableId),
  );
  const preparationPanel = tableId && preparation ? (
      <section className="platform-workspace" aria-labelledby="table-preparation-title">
        <header className="platform-workspace-header">
          <DoorOpen aria-hidden="true" size={24} />
          <div>
            <p>{copy.preparationEyebrow}</p>
            <h1 id="table-preparation-title">{preparation.table.scenarioName}</h1>
            <span>{copy.tableLabel(preparation.table.id)}</span>
          </div>
        </header>
        {error ? <p className="platform-error" role="alert">{error}</p> : null}
        {preparation.seat.inviteStatus === "invited" ? (
          <article className="platform-table-card">
            <h2>{copy.invitationPending}</h2>
            <div className="platform-actions">
              <button className="platform-primary-button" disabled={busy} onClick={() => void run(() => platformTables.respond(tableId, true))} type="button">
                <Check aria-hidden="true" size={16} />{copy.accept}
              </button>
              <button className="platform-secondary-button" disabled={busy} onClick={() => void run(() => platformTables.respond(tableId, false))} type="button">
                <X aria-hidden="true" size={16} />{copy.decline}
              </button>
            </div>
          </article>
        ) : null}
        {preparation.seat.inviteStatus === "accepted" ? (
          <div className="platform-table-grid">
            <form className="platform-table-card platform-form" onSubmit={submitCard}>
              <h2>{copy.createCard}</h2>
              <label className="platform-field"><span>{copy.cardName}</span><input disabled={busy} onChange={(event) => setCardName(event.target.value)} required value={cardName} /></label>
              <label className="platform-field"><span>{copy.cardSheet}</span><textarea disabled={busy} onChange={(event) => setCardSheet(event.target.value)} required rows={8} value={cardSheet} /></label>
              <button className="platform-primary-button" disabled={busy} type="submit">{copy.createCardAction}</button>
            </form>
            <article className="platform-table-card">
              <h2>{copy.assignCard}</h2>
              <label className="platform-field">
                <span>{copy.existingCard}</span>
                <select disabled={busy || !preparation.usableCards.length} onChange={(event) => setSelectedCard(event.target.value)} value={selectedCard}>
                  {preparation.usableCards.map((card) => <option key={card.id} value={card.id}>{card.name}</option>)}
                </select>
              </label>
              <button className="platform-secondary-button" disabled={busy || !selectedCard} onClick={() => void run(() => platformTables.assignCard(tableId, selectedCard))} type="button">{copy.assignCardAction}</button>
              <button className="platform-primary-button" disabled={busy || !preparation.seat.cardId} onClick={() => void run(() => platformTables.setReady(tableId, !preparation.seat.ready))} type="button">
                <UserRoundCheck aria-hidden="true" size={16} />
                {preparation.seat.ready ? copy.withdrawReady : copy.ready}
              </button>
            </article>
          </div>
        ) : null}
        {preparation.seat.inviteStatus === "declined" ? (
          <article className="platform-table-card">
            <h2>{copy.declinedNotice}</h2>
            <button className="platform-primary-button" disabled={busy} onClick={() => void run(() => platformTables.respond(tableId, true))} type="button">
              <Check aria-hidden="true" size={16} />{copy.accept}
            </button>
          </article>
        ) : null}
      </section>
  ) : null;
  if (tableId && isHostedTable && preparationPanel) {
    return (
      <div className="platform-table-detail-stack">
        <TableConsolePage tableId={tableId} onLoggedOut={onLoggedOut} />
        {preparationPanel}
      </div>
    );
  }
  if (tableId && isHostedTable) {
    return <TableConsolePage tableId={tableId} onLoggedOut={onLoggedOut} />;
  }
  if (preparationPanel) {
    return preparationPanel;
  }
  if (!mine && error) {
    return (
      <section className="platform-workspace">
        <p className="platform-error" role="alert">{error}</p>
      </section>
    );
  }
  return (
    <section className="platform-workspace" aria-labelledby="tables-title">
      <header className="platform-workspace-header">
        <DoorOpen aria-hidden="true" size={24} />
        <div><p>{workbenchCopy.platform.eyebrow}</p><h1 id="tables-title">{copy.title}</h1><span>{copy.body}</span></div>
      </header>
      {error ? <p className="platform-error" role="alert">{error}</p> : null}
      <div className="platform-table-grid">
        <section className="platform-table-card"><h2>{copy.invitationsTitle}</h2>{mine?.invitations.length ? mine.invitations.map((table) => <a href={`/platform/tables/${encodeURIComponent(table.id)}`} key={table.id}>{copy.tableListLabel(table.scenarioName, copy.tableStatusLabel(table.status))}</a>) : <p>{copy.noInvitations}</p>}</section>
        <section className="platform-table-card"><h2>{copy.hostedTitle}</h2>{mine?.hostedTables.length ? mine.hostedTables.map((table) => <a href={`/platform/tables/${encodeURIComponent(table.id)}`} key={table.id}>{copy.tableListLabel(table.scenarioName, copy.tableStatusLabel(table.status))}</a>) : <p>{copy.noHosted}</p>}</section>
      </div>
    </section>
  );
}
