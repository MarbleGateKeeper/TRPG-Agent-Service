import { useEffect, useRef, useState, type FormEvent } from "react";
import { BookOpen, Check, Clock3, DoorOpen, GitFork, PenLine, Plus, Save, Send, Sparkles, UserRoundCheck, UserRoundPlus, UsersRound, X } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";

import {
  platformTables,
  type CastingOption,
  type MineTables,
  type OpenTableOptions,
  type CardAssistMessage,
  type CardNode,
  type TableLobby,
  type TablePreparation,
} from "../../api/platformTables";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import ConfirmDialog from "../foundation/ConfirmDialog";
import { useConfirmation } from "../foundation/ConfirmationProvider";
import DetailView from "../foundation/DetailView";
import SplitPaneShell from "../foundation/SplitPaneShell";
import CardSheetEditor from "./CardSheetEditor";
import { lobbyReadingEntries } from "./lobbyReadingModel";
import { preparationCountdown } from "./preparationCountdownModel";
import TableConsolePage from "./TableConsolePage";

type TablesPageProps = {
  tableId: string | null;
  onLoggedOut: () => void;
};

// Order nodes as an actual forest (DFS with sibling adjacency) so indentation
// reflects real parent/child relations across multiple cards and branches;
// a global depth sort interleaves unrelated subtrees (review M1).
export function orderNodesAsForest(nodes: CardNode[]): Array<{ node: CardNode; depth: number }> {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const children = new Map<string, CardNode[]>();
  const roots: CardNode[] = [];
  for (const node of nodes) {
    if (node.parentId && byId.has(node.parentId)) {
      const siblings = children.get(node.parentId) ?? [];
      siblings.push(node);
      children.set(node.parentId, siblings);
    } else {
      roots.push(node);
    }
  }
  const ordered: Array<{ node: CardNode; depth: number }> = [];
  const visit = (node: CardNode, depth: number) => {
    ordered.push({ node, depth: Math.min(depth, 8) });
    for (const child of children.get(node.id) ?? []) {
      visit(child, depth + 1);
    }
  };
  for (const root of roots) {
    visit(root, 0);
  }
  return ordered;
}

export default function TablesPage({ tableId, onLoggedOut }: TablesPageProps) {
  const copy = workbenchCopy.platform.tables;
  const navigate = useNavigate();
  const { confirmAction } = useConfirmation();
  const [mine, setMine] = useState<MineTables | null>(null);
  const [openOptions, setOpenOptions] = useState<OpenTableOptions | null>(null);
  const [openGroupId, setOpenGroupId] = useState("");
  const [openShareCode, setOpenShareCode] = useState("");
  const [preparation, setPreparation] = useState<TablePreparation | null>(null);
  const [tableLobby, setTableLobby] = useState<TableLobby | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cardName, setCardName] = useState("");
  const [cardSheet, setCardSheet] = useState("{}");
  const [selectedCard, setSelectedCard] = useState("");
  const [reloadToken, setReloadToken] = useState(0);
  const [workingDraft, setWorkingDraft] = useState("{}");
  const [selectedNode, setSelectedNode] = useState("");
  const [assistMessages, setAssistMessages] = useState<CardAssistMessage[]>([]);
  const [assistDraft, setAssistDraft] = useState("");
  const [assistInput, setAssistInput] = useState("");
  const [safetyText, setSafetyText] = useState("");
  const [forkName, setForkName] = useState("");
  const [forkSheet, setForkSheet] = useState("{}");
  const [targetVersionId, setTargetVersionId] = useState("");
  const [migrationSteps, setMigrationSteps] = useState<Array<{ version: number; migrationNotes: string | null }>>([]);
  const [fitnessIssues, setFitnessIssues] = useState<string[]>([]);
  const [reopenNode, setReopenNode] = useState("");
  const [pendingPregen, setPendingPregen] = useState<CastingOption | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [crossPackageTarget, setCrossPackageTarget] = useState(false);
  const [workingDraftDirty, setWorkingDraftDirty] = useState(false);
  const [safetyDirty, setSafetyDirty] = useState(false);
  const [cardWorkbenchPane, setCardWorkbenchPane] = useState<"assistant" | "sheet">("assistant");
  const adaptationContextKey = [
    tableId ?? "",
    preparation?.workingCopy?.sourceNodeId ?? "",
    preparation?.workingCopy?.contextRevision ?? "",
  ].join(":");
  const adaptationContextKeyRef = useRef(adaptationContextKey);
  const migrationRequestRef = useRef(0);
  const loadRequestRef = useRef(0);
  const pregenOpenerRef = useRef<HTMLButtonElement | null>(null);
  const selectedOpenGroup = openOptions?.groups.find((group) => group.groupId === openGroupId);
  const openScenarioAvailable = selectedOpenGroup?.scenarios.some((scenario) => scenario.shareCode === openShareCode) ?? false;
  adaptationContextKeyRef.current = adaptationContextKey;

  function sessionLost(cause: unknown): boolean {
    return cause instanceof PlatformAuthError && cause.status === 401;
  }

  function failureCopy(cause: unknown): string {
    if (cause instanceof PlatformAuthError) {
      if (cause.message === "group_membership_unproven") return copy.errors.groupMembershipUnproven;
      if (cause.message === "group_not_whitelisted") return copy.errors.groupNotWhitelisted;
      if (cause.message === "scenario_not_openable" || cause.message === "scenario_unpublished" || cause.message === "no_openable_node") return copy.errors.scenarioNotOpenable;
      if (cause.message === "card_version_mismatch") {
        return copy.errors.cardVersionMismatch;
      }
      if (cause.message === "invite_not_accepted") {
        return copy.errors.inviteNotAccepted;
      }
      if (cause.message === "reopen_card_choice_required") return copy.errors.reopenChoiceRequired;
      if (cause.message === "card_unfit") return copy.errors.cardUnfit;
      if (cause.message === "card_assist_exhausted") return copy.errors.cardAssistExhausted;
      if (cause.message === "card_assist_unavailable") return copy.errors.cardAssistUnavailable;
      if (cause.message === "card_working_copy_context_changed" || cause.message === "card_adaptation_context_changed") return copy.errors.cardWorkingCopyChanged;
      if (cause.message === "card_upgrade_target_invalid") return copy.errors.cardUpgradeTargetInvalid;
      if (cause.message === "card_adaptation_package_mismatch") return copy.crossPackageTarget;
      if (cause.status === 404) {
        return copy.errors.notFound;
      }
    }
    return copy.actionFailed;
  }

  function applyAssistDraft(cardDraft: Record<string, unknown> | null) {
    const serialized = cardDraft ? JSON.stringify(cardDraft, null, 2) : "";
    setAssistDraft(serialized);
    if (cardDraft) {
      setWorkingDraft(serialized);
      setWorkingDraftDirty(false);
    }
  }

  async function load() {
    const requestId = ++loadRequestRef.current;
    try {
      const preparationRequest = tableId
        ? platformTables.preparation(tableId).catch((cause: unknown) => {
            if (cause instanceof PlatformAuthError && cause.status === 404) {
              return null;
            }
            throw cause;
          })
        : Promise.resolve(null);
      const lobbyRequest = tableId
        ? platformTables.lobby(tableId).catch((cause: unknown) => {
            if (cause instanceof PlatformAuthError && cause.status === 404) {
              return null;
            }
            throw cause;
          })
        : Promise.resolve(null);
      const openOptionsRequest = tableId
        ? Promise.resolve(null)
        : platformTables.openOptions();
      const [nextMine, nextPreparation, nextLobby, nextOpenOptions] = await Promise.all([
        platformTables.mine(),
        preparationRequest,
        lobbyRequest,
        openOptionsRequest,
      ]);
      if (requestId !== loadRequestRef.current) return;
      setMine(nextMine);
      setPreparation(nextPreparation);
      setTableLobby(nextLobby);
      setOpenOptions(nextOpenOptions);
      if (nextOpenOptions) {
        setOpenGroupId((current) => (
          nextOpenOptions.groups.some((group) => group.groupId === current)
            ? current
            : nextOpenOptions.groups[0]?.groupId ?? ""
        ));
      }
      setFitnessIssues(nextPreparation?.seat.fitnessBlocked ? nextPreparation.seat.fitnessIssues ?? [] : []);
      setSelectedCard(nextPreparation?.seat.cardId ?? nextPreparation?.usableCards[0]?.id ?? "");
      setSelectedNode(nextPreparation?.workingCopy?.sourceNodeId ?? nextPreparation?.usableNodes[0]?.id ?? "");
      if (!workingDraftDirty) {
        setWorkingDraft(nextPreparation?.workingCopy ? JSON.stringify(nextPreparation.workingCopy.sheet, null, 2) : "{}");
      }
      const preparingTable = nextPreparation
        ? nextPreparation.table.status === "preparing" || nextPreparation.table.status === "ready"
        : false;
      if (nextPreparation?.seat.inviteStatus === "accepted" && preparingTable) {
        const [history, safety] = await Promise.all([platformTables.cardAssistHistory(tableId || ""), platformTables.readSafety(tableId || "")]);
        setAssistMessages(history.messages);
        applyAssistDraft(history.cardDraft);
        if (!safetyDirty) {
          setSafetyText(safety.text || "");
        }
      } else if (!preparingTable) {
        setAssistMessages([]);
      } else {
        setAssistMessages([]);
        setAssistDraft("");
        if (!safetyDirty) {
          setSafetyText("");
        }
      }
      if (tableId && !nextPreparation && !nextMine.hostedTables.some((item) => item.id === tableId)) {
        setError(copy.errors.notFound);
      } else if (nextPreparation?.seat.fitnessBlocked) {
        setError(copy.errors.cardUnfit);
      } else {
        setError(null);
      }
    } catch (cause) {
      if (requestId !== loadRequestRef.current) return;
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(copy.loadFailed);
    }
  }

  useEffect(() => {
    void load();
  }, [tableId, reloadToken]);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    setOpenShareCode((current) => (
      selectedOpenGroup?.scenarios.some((scenario) => scenario.shareCode === current)
        ? current
        : selectedOpenGroup?.scenarios[0]?.shareCode ?? ""
    ));
  }, [openOptions, openGroupId]);

  useEffect(() => {
    migrationRequestRef.current += 1;
    setTargetVersionId("");
    setMigrationSteps([]);
    setCrossPackageTarget(false);
  }, [adaptationContextKey]);

  async function run(operation: () => Promise<unknown>): Promise<boolean> {
    if (busy) {
      return false;
    }
    setBusy(true);
    setError(null);
    setFitnessIssues([]);
    try {
      await operation();
      setReloadToken((value) => value + 1);
      await load();
      return true;
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return false;
      }
      if (cause instanceof PlatformAuthError && cause.message === "card_unfit" && cause.detail && typeof cause.detail === "object") {
        const issues = (cause.detail as { issues?: unknown }).issues;
        setFitnessIssues(Array.isArray(issues) ? issues.filter((issue): issue is string => typeof issue === "string") : []);
        setReloadToken((value) => value + 1);
      }
      setError(failureCopy(cause));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function runDestructive(
    actionLabel: string,
    operation: () => Promise<unknown>,
  ): Promise<boolean> {
    if (!(await confirmAction({ actionLabel }))) {
      return false;
    }
    return run(operation);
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

  async function submitOpenTable(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !openGroupId || !openScenarioAvailable) return;
    setBusy(true);
    setError(null);
    try {
      const table = await platformTables.openTable(openGroupId, openShareCode);
      navigate(`/platform/tables/${encodeURIComponent(table.id)}`);
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(failureCopy(cause));
    } finally {
      setBusy(false);
    }
  }

  async function castPregen() {
    const option = pendingPregen;
    setPendingPregen(null);
    if (!tableId || !option) return;
    await run(() => platformTables.castPregen(tableId, option.id));
  }

  function prefillArchetype(option: CastingOption) {
    setCardName(option.label);
    setCardSheet(JSON.stringify(option.template, null, 2));
  }

  function chooseSelfBuild() {
    setCardName("");
    setCardSheet("{}");
  }

  async function enterNode() {
    if (!tableId || !selectedNode) return;
    await run(() => platformTables.enterWithNode(tableId, selectedNode));
  }

  async function saveWorkingCopy() {
    const workingCopy = preparation?.workingCopy;
    if (!tableId || !workingCopy) return;
    try {
      const parsed = JSON.parse(workingDraft) as unknown;
      if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") throw new Error("invalid_sheet");
      if (await run(() => platformTables.updateWorkingCopy(tableId, parsed as Record<string, unknown>, workingCopy.revision))) {
        setWorkingDraftDirty(false);
      }
    } catch (cause) {
      if (cause instanceof SyntaxError || (cause instanceof Error && cause.message === "invalid_sheet")) setError(copy.invalidJson);
    }
  }

  async function loadMigration(target: string) {
    setTargetVersionId(target);
    setMigrationSteps([]);
    setCrossPackageTarget(false);
    const requestId = ++migrationRequestRef.current;
    const requestContextKey = adaptationContextKeyRef.current;
    if (!tableId || !target) return;
    try {
      const options = await platformTables.upgradeOptions(tableId, target);
      if (requestId !== migrationRequestRef.current || requestContextKey !== adaptationContextKeyRef.current) return;
      setCrossPackageTarget(Boolean(options.migrationChain?.crossPackage));
      setMigrationSteps(options.migrationChain?.steps ?? []);
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      if (requestId !== migrationRequestRef.current || requestContextKey !== adaptationContextKeyRef.current) return;
      setError(failureCopy(cause));
    }
  }

  async function proposeAdaptation() {
    const workingCopy = preparation?.workingCopy;
    if (!tableId || !targetVersionId || !workingCopy) return;
    await run(async () => {
      const result = await platformTables.sendCardAssist(tableId, copy.adaptationPrompt, { targetVersionId, expectedRevision: workingCopy.revision });
      applyAssistDraft(result.cardDraft);
    });
  }

  async function confirmAdaptation() {
    const workingCopy = preparation?.workingCopy;
    if (!tableId || !workingCopy || !targetVersionId) return;
    try {
      const parsed = JSON.parse(workingDraft) as unknown;
      if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") throw new Error("invalid_sheet");
      if (await run(() => platformTables.adapt(tableId, { sheet: parsed as Record<string, unknown>, targetVersionId, expectedRevision: workingCopy.revision }))) {
        setWorkingDraftDirty(false);
      }
    } catch (cause) {
      if (cause instanceof SyntaxError || (cause instanceof Error && cause.message === "invalid_sheet")) setError(copy.invalidJson);
    }
  }

  async function sendAssist(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = assistInput.trim();
    if (!tableId || !text) return;
    if (await run(async () => {
      const result = await platformTables.sendCardAssist(tableId, text);
      applyAssistDraft(result.cardDraft);
    })) {
      setAssistInput("");
    }
  }

  async function saveSafety() {
    if (!tableId) return;
    if (await run(() => platformTables.saveSafety(tableId, safetyText))) {
      setSafetyDirty(false);
    }
  }

  async function submitFork(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!tableId || !preparation?.seat.cardId) return;
    try {
      const sheet = JSON.parse(forkSheet) as unknown;
      if (!sheet || Array.isArray(sheet) || typeof sheet !== "object") throw new Error("invalid_sheet");
      if (await run(() => platformTables.forkCard(tableId, { sourceCardId: preparation.seat.cardId || "", name: forkName, sheet: sheet as Record<string, unknown> }))) {
        setForkName("");
        setForkSheet("{}");
      }
    } catch {
      setError(copy.invalidJson);
    }
  }

  if (!mine && !error) {
    return <section className="platform-workspace"><p>{copy.loading}</p></section>;
  }
  const isHostedTable = Boolean(
    tableId && mine?.hostedTables.some((item) => item.id === tableId),
  );
  let workingDraftPreview: Record<string, unknown> | null = null;
  try {
    const parsed: unknown = JSON.parse(workingDraft);
    if (parsed && !Array.isArray(parsed) && typeof parsed === "object") {
      workingDraftPreview = parsed as Record<string, unknown>;
    }
  } catch {
    workingDraftPreview = null;
  }
  const workingRevision = preparation?.workingCopy?.revision;
  const activePublicSeats = preparation?.publicSeats.filter((seat) => seat.inviteStatus === "invited" || seat.inviteStatus === "accepted") ?? [];
  const readyPublicSeats = activePublicSeats.filter((seat) => seat.inviteStatus === "accepted" && seat.ready).length;
  const countdown = preparation ? preparationCountdown(preparation.deadlineAt, now) : null;
  const lobbyEntries = lobbyReadingEntries(tableLobby);
  const reopenAcceptControls = tableId && preparation && preparation.table.reopenedFrom ? (
      <>
        <p>{copy.reopenInviteNotice}</p>
        <label className="platform-field">
          <span>{copy.reopenNodeLabel}</span>
          <select disabled={busy} onChange={(event) => setReopenNode(event.target.value)} value={reopenNode}>
            <option value="">{copy.reopenChooseNode}</option>
            {preparation.usableNodes.filter((node) => node.isLeaf).map((node) => (
              <option key={node.id} value={node.id}>{node.cardName || copy.unknownCard}</option>
            ))}
          </select>
        </label>
        <div className="platform-actions">
          <button className="platform-primary-button" disabled={busy} onClick={() => void run(() => platformTables.respondReopen(tableId, { cardChoice: "snapshot" }))} type="button">
            <Check aria-hidden="true" size={16} />{copy.reopenAcceptSnapshot}
          </button>
          <button className="platform-secondary-button" disabled={busy || !reopenNode} onClick={() => void run(() => platformTables.respondReopen(tableId, { cardChoice: "current", nodeId: reopenNode }))} type="button">
            <Check aria-hidden="true" size={16} />{copy.reopenAcceptCurrent}
          </button>
        </div>
      </>
  ) : null;
  const preparationPanel = tableId && preparation ? (
      <section className="platform-workspace" aria-labelledby="table-preparation-title">
        <header className="platform-workspace-header">
          <DoorOpen aria-hidden="true" size={24} />
          <div>
            <p>{copy.preparationEyebrow}</p>
            <h1 id="table-preparation-title">{preparation.table.scenarioName}</h1>
            <span>{copy.tableLabel(preparation.table.id)}</span>
            {tableLobby ? <span>{workbenchCopy.platform.contentModeLabel(tableLobby.contentMode)}</span> : null}
          </div>
        </header>
        {error ? <p className="platform-error" role="alert">{error}</p> : null}
        {fitnessIssues.length ? <ul className="platform-fitness-issues" aria-label={copy.fitnessIssuesTitle}>{fitnessIssues.map((issue) => <li key={issue}>{issue}</li>)}</ul> : null}
        {tableLobby ? <article className="platform-table-card platform-lobby-panel">
          <h2>{copy.lobbyTitle}</h2>
          {tableLobby.summary ? <p>{tableLobby.summary}</p> : null}
          {tableLobby.contentEntries.some((entry) => entry.document === "lobby") ? null : <p>{copy.lobbyUnavailable}</p>}
          {lobbyEntries.length ? <div className="platform-lobby-entries">{lobbyEntries.map((entry) => (
            <section key={`${entry.document}:${entry.documentKey}`}>
              <h3>{copy.lobbyEntryLabel(entry.document, entry.documentKey)}</h3>
              <DetailView label={copy.lobbyEntryLabel(entry.document, entry.documentKey)} value={entry.payload} />
            </section>
          ))}</div> : null}
        </article> : null}
        {tableLobby?.castingOptions?.length ? <article className="platform-table-card platform-casting-panel">
          <h2>{copy.castingTitle}</h2>
          <p>{copy.castingBody}</p>
          <div className="platform-casting-options">
            {tableLobby.castingOptions.map((option) => <section className="platform-casting-option" key={option.id}>
              <header>
                <div>
                  <strong>{option.label}</strong>
                  <span>{copy.castingKindLabel(option.kind)}</span>
                </div>
              </header>
              {option.descriptionSpoilerFree ? <p>{option.descriptionSpoilerFree}</p> : null}
              {option.hardRequirements ? <DetailView label={copy.castingRequirements} value={option.hardRequirements} /> : null}
              {option.kind === "pregen" && option.pregen ? <div className="platform-casting-card"><strong>{copy.pregenCardLabel(option.pregen.name)}</strong><DetailView label={copy.pregenCardLabel(option.pregen.name)} value={option.pregen.sheet} /></div> : null}
              {option.kind === "pregen" ? <button className="platform-primary-button" disabled={busy || preparation.seat.inviteStatus !== "accepted" || !option.pregen} onClick={(event) => { pregenOpenerRef.current = event.currentTarget; setPendingPregen(option); }} type="button"><UserRoundPlus aria-hidden="true" size={16} />{copy.choosePregen}</button> : null}
              {option.kind === "archetype" ? <button className="platform-secondary-button" disabled={busy || preparation.seat.inviteStatus !== "accepted"} onClick={() => prefillArchetype(option)} type="button"><BookOpen aria-hidden="true" size={16} />{copy.prefillArchetype}</button> : null}
              {option.kind === "self-build" ? <button className="platform-secondary-button" disabled={busy || preparation.seat.inviteStatus !== "accepted"} onClick={chooseSelfBuild} type="button"><PenLine aria-hidden="true" size={16} />{copy.chooseSelfBuild}</button> : null}
            </section>)}
          </div>
        </article> : null}
        <article className="platform-table-card platform-preparation-progress">
          <header>
            <UsersRound aria-hidden="true" size={20} />
            <h2>{copy.preparationProgressTitle}</h2>
          </header>
          <div className="platform-preparation-metrics">
            <section>
              <Clock3 aria-hidden="true" size={18} />
              <div>
                <span>{copy.preparationDeadlineTitle}</span>
                <strong>{countdown ? countdown.expired ? copy.preparationExpired : copy.preparationCountdownLabel(countdown.days, countdown.hours, countdown.minutes) : copy.preparationDeadlineUnavailable}</strong>
                <time dateTime={preparation.deadlineAt}>{new Date(preparation.deadlineAt).toLocaleString()}</time>
              </div>
            </section>
            <section>
              <UsersRound aria-hidden="true" size={18} />
              <div>
                <span>{copy.playerRangeTitle}</span>
                <strong>{copy.playerRangeLabel(preparation.minPlayers, preparation.maxPlayers)}</strong>
                <small>{copy.acceptedPlayerCount(activePublicSeats.filter((seat) => seat.inviteStatus === "accepted").length)}</small>
              </div>
            </section>
          </div>
          <div className="platform-readiness-progress">
            <div><strong>{copy.readinessCount(readyPublicSeats, activePublicSeats.length)}</strong><span>{copy.ready}</span></div>
            <progress aria-label={copy.readinessProgressLabel} max={Math.max(activePublicSeats.length, 1)} value={readyPublicSeats} />
          </div>
          <ul className="platform-public-seat-list">
            {preparation.publicSeats.map((seat) => <li key={seat.displayName}>
              <strong>{seat.displayName}</strong>
              <span>{copy.seatState(copy.inviteStatusLabel(seat.inviteStatus), seat.ready)}</span>
            </li>)}
          </ul>
        </article>
        <article className="platform-table-card">
          <h2>{copy.versionSpectrumTitle}</h2>
          <div className="platform-version-spectrum" aria-label={copy.versionSpectrumAriaLabel}>
            <strong>{copy.scenarioVersionLabel(preparation.table.scenarioVersion.version)}</strong>
            {preparation.table.ruleStackPackages.map((entry) => <span key={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</span>)}
            {preparation.table.backgroundStackPackages.map((entry) => <span key={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</span>)}
          </div>
        </article>
        {preparation.seat.inviteStatus === "invited" ? (
          <article className="platform-table-card">
            <h2>{copy.invitationPending}</h2>
            {reopenAcceptControls}
            <div className="platform-actions">
              {reopenAcceptControls ? null : (
                <button className="platform-primary-button" disabled={busy} onClick={() => void run(() => platformTables.respond(tableId, true))} type="button">
                  <Check aria-hidden="true" size={16} />{copy.accept}
                </button>
              )}
              <button className="platform-secondary-button" disabled={busy} onClick={() => void run(() => platformTables.respond(tableId, false))} type="button">
                <X aria-hidden="true" size={16} />{copy.decline}
              </button>
            </div>
          </article>
        ) : null}
        {preparation.seat.inviteStatus === "accepted" ? <>
          <article className="platform-card-workbench-shell">
            <header>
              <div><h2>{copy.cardWorkbenchTitle}</h2><p>{copy.cardWorkbenchBody}</p></div>
              {preparation.workingCopy ? <span className="platform-status-badge">{copy.workingRevisionLabel(preparation.workingCopy.revision)}</span> : null}
            </header>
            <SplitPaneShell
              activePane={cardWorkbenchPane}
              onPaneChange={setCardWorkbenchPane}
              mainClassName="platform-card-workbench"
              mobilePaneClassPrefix="platform-card-workbench-mobile-"
              tabsClassName="platform-card-workbench-tabs"
              tabsLabel={copy.cardWorkbenchTabsLabel}
              panes={[
                {
                  id: "assistant",
                  label: copy.cardWorkbenchAssistantPane,
                  ariaLabel: copy.cardWorkbenchAssistantAria,
                  className: "platform-card-workbench-pane platform-card-workbench-assistant",
                  count: assistMessages.filter((message) => message.role === "user").length,
                  content: <div className="platform-card-workbench-pane-content">
                    <header><h2>{copy.cardAssistTitle}</h2><span>{copy.cardAssistRounds(assistMessages.filter((message) => message.role === "user").length)}</span></header>
                    <div className="platform-assist-history">{assistMessages.map((message) => <p key={message.id} data-role={message.role}><strong>{message.role === "user" ? copy.youLabel : copy.assistantLabel}</strong>{message.text}</p>)}</div>
                    <form className="platform-form" onSubmit={sendAssist}><label className="platform-field"><span>{copy.cardAssistInput}</span><textarea disabled={busy} onChange={(event) => setAssistInput(event.target.value)} rows={4} value={assistInput} /></label><button className="platform-primary-button" disabled={busy || !assistInput.trim()} type="submit"><Send aria-hidden="true" size={16} />{copy.sendCardAssist}</button></form>
                    {assistDraft && workingDraftPreview ? <section className="platform-card-assist-draft"><h3>{copy.assistDraft}</h3><DetailView label={copy.assistDraft} value={workingDraftPreview} /></section> : null}
                  </div>,
                },
                {
                  id: "sheet",
                  label: copy.cardWorkbenchSheetPane,
                  ariaLabel: copy.cardWorkbenchSheetAria,
                  className: "platform-card-workbench-pane platform-card-workbench-sheet",
                  content: <div className="platform-card-workbench-pane-content">
                    <header><h2>{copy.workingCopyTitle}</h2><span className="platform-status-badge">{preparation.seat.ready ? copy.readinessReady : copy.readinessPending}</span></header>
                    <section className="platform-card-node-picker">
                      <h3>{copy.cardTreeTitle}</h3>
                      <p>{copy.cardTreeBody}</p>
                      <ul className="platform-node-tree">
                        {orderNodesAsForest(preparation.usableNodes).map(({ node, depth }) => <li key={node.id} style={{ paddingInlineStart: `${depth * 1.25}rem` }}>
                          <button className={selectedNode === node.id ? "platform-node-button platform-node-selected" : "platform-node-button"} disabled={busy} onClick={() => setSelectedNode(node.id)} type="button">
                            <strong>{node.cardName || copy.unknownCard}</strong><span>{copy.nodeMetadataLabel(node.kind, node.isLeaf)}</span>
                            {node.versionSpectrum ? <span className="platform-version-spectrum">
                              <strong>{copy.scenarioVersionLabel(node.versionSpectrum.scenarioVersion.version)}</strong>
                              {node.versionSpectrum.ruleStack.map((entry) => <span key={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</span>)}
                              {node.versionSpectrum.backgroundStack.map((entry) => <span key={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</span>)}
                            </span> : <span>{copy.versionSpectrumUnavailable}</span>}
                            {node.needsAdaptation ? <em>{copy.needsAdaptation}</em> : null}
                            {node.parentId ? <small>{copy.derivedNode}</small> : null}
                          </button>
                        </li>)}
                      </ul>
                      <button className="platform-secondary-button" disabled={busy || !selectedNode} onClick={() => void enterNode()} type="button"><DoorOpen aria-hidden="true" size={16} />{copy.enterWithNode}</button>
                    </section>
                    {preparation.workingCopy ? <>
                      <section className="platform-card-readiness-status">
                        <h3>{copy.readinessStatusTitle}</h3>
                        <p>{preparation.seat.fitnessBlocked ? copy.fitnessBlocked : preparation.seat.ready ? copy.fitnessPassed : copy.fitnessPending}</p>
                        {fitnessIssues.length ? <ul className="platform-fitness-issues" aria-label={copy.fitnessIssuesTitle}>{fitnessIssues.map((issue) => <li key={issue}>{issue}</li>)}</ul> : null}
                      </section>
                      <CardSheetEditor disabled={busy} value={workingDraft} onChange={(value) => { setWorkingDraft(value); setWorkingDraftDirty(true); }} />
                      <div className="platform-actions">
                        <button className="platform-secondary-button" disabled={busy || !workingDraftDirty || !workingDraftPreview} onClick={() => void saveWorkingCopy()} type="button"><Save aria-hidden="true" size={16} />{copy.saveWorkingCopy}</button>
                        <button className="platform-primary-button" disabled={busy || !preparation.seat.cardId} onClick={() => void run(() => platformTables.setReady(tableId, !preparation.seat.ready))} type="button"><UserRoundCheck aria-hidden="true" size={16} />{preparation.seat.ready ? copy.withdrawReady : copy.ready}</button>
                        {isHostedTable && preparation.seat.fitnessBlocked && workingRevision !== undefined ? <button className="platform-secondary-button" disabled={busy} onClick={() => void runDestructive(copy.overrideFitness, () => platformTables.overrideFitness(tableId, preparation.seat.id, workingRevision))} type="button">{copy.overrideFitness}</button> : null}
                      </div>
                      <section className="platform-card-adaptation">
                        <h3>{copy.adaptationTitle}</h3>
                        <label className="platform-field"><span>{copy.targetVersion}</span><select disabled={busy} onChange={(event) => void loadMigration(event.target.value)} value={targetVersionId}><option value="">{copy.chooseTargetVersion}</option>{preparation.table.ruleStackPackages.map((entry) => <option key={entry.id} value={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</option>)}</select></label>
                        {crossPackageTarget ? <p className="platform-error" role="alert">{copy.crossPackageTarget}</p> : null}
                        {migrationSteps.length ? <ol className="platform-migration-list">{migrationSteps.map((step) => <li key={step.version}>{`${copy.versionLabel(step.version)} · ${step.migrationNotes || copy.noMigrationNotes}`}</li>)}</ol> : null}
                        <div className="platform-actions"><button className="platform-secondary-button" disabled={busy || !targetVersionId || crossPackageTarget} onClick={() => void proposeAdaptation()} type="button"><Sparkles aria-hidden="true" size={16} />{copy.proposeAdaptation}</button><button className="platform-primary-button" disabled={busy || !targetVersionId || crossPackageTarget} onClick={() => void confirmAdaptation()} type="button">{copy.confirmAdaptation}</button></div>
                        <p>{copy.adaptationBusyGuard}</p>
                      </section>
                    </> : <div className="platform-card-onboarding">
                      <p>{copy.chooseNodeFirst}</p>
                      <form className="platform-form" onSubmit={submitCard}>
                        <h3>{copy.createCard}</h3>
                        <label className="platform-field"><span>{copy.cardName}</span><input disabled={busy} onChange={(event) => setCardName(event.target.value)} required value={cardName} /></label>
                        <label className="platform-field"><span>{copy.cardSheet}</span><textarea disabled={busy} onChange={(event) => setCardSheet(event.target.value)} required rows={8} value={cardSheet} /></label>
                        <button className="platform-primary-button" disabled={busy} type="submit">{copy.createCardAction}</button>
                      </form>
                      <section>
                        <h3>{copy.assignCard}</h3>
                        <label className="platform-field"><span>{copy.existingCard}</span><select disabled={busy || !preparation.usableCards.length} onChange={(event) => setSelectedCard(event.target.value)} value={selectedCard}>{preparation.usableCards.map((card) => <option key={card.id} value={card.id}>{card.name}</option>)}</select></label>
                        <button className="platform-secondary-button" disabled={busy || !selectedCard} onClick={() => void run(() => platformTables.assignCard(tableId, selectedCard))} type="button">{copy.assignCardAction}</button>
                      </section>
                    </div>}
                  </div>,
                },
              ]}
            />
          </article>
          <div className="platform-table-grid platform-card-workbench-tools">
            <article className="platform-table-card platform-form">
              <h2>{copy.safetyTitle}</h2>
              <p>{copy.safetyPrivacy}</p>
              <label className="platform-field"><span>{copy.safetyLabel}</span><textarea disabled={busy} onChange={(event) => { setSafetyText(event.target.value); setSafetyDirty(true); }} rows={5} value={safetyText} /></label>
              <button className="platform-secondary-button" disabled={busy} onClick={() => void saveSafety()} type="button"><Save aria-hidden="true" size={16} />{copy.saveSafety}</button>
            </article>
            <form className="platform-table-card platform-form" onSubmit={submitFork}>
              <h2>{copy.forkTitle}</h2>
              <p>{preparation.seat.cardId ? `${copy.forkSource} ${preparation.seat.cardId}` : copy.chooseNodeFirst}</p>
              <label className="platform-field"><span>{copy.forkName}</span><input disabled={busy || !preparation.seat.cardId} onChange={(event) => setForkName(event.target.value)} required value={forkName} /></label>
              <label className="platform-field"><span>{copy.cardSheet}</span><textarea disabled={busy || !preparation.seat.cardId} onChange={(event) => setForkSheet(event.target.value)} rows={6} value={forkSheet} /></label>
              <button className="platform-secondary-button" disabled={busy || !preparation.seat.cardId} type="submit"><GitFork aria-hidden="true" size={16} />{copy.forkAction}</button>
            </form>
          </div>
        </> : null}
        {preparation.seat.inviteStatus === "declined" ? (
          <article className="platform-table-card">
            <h2>{copy.declinedNotice}</h2>
            {reopenAcceptControls ?? (
              <button className="platform-primary-button" disabled={busy} onClick={() => void run(() => platformTables.respond(tableId, true))} type="button">
                <Check aria-hidden="true" size={16} />{copy.accept}
              </button>
            )}
          </article>
        ) : null}
        <ConfirmDialog
          open={pendingPregen !== null}
          title={copy.confirmPregenTitle}
          body={copy.confirmPregenBody(pendingPregen?.label ?? "")}
          confirmLabel={copy.confirmPregenAction}
          cancelLabel={workbenchCopy.interactions.cancelAction}
          openerRef={pregenOpenerRef}
          onCancel={() => setPendingPregen(null)}
          onConfirm={() => void castPregen()}
        />
      </section>
  ) : null;
  if (tableId && isHostedTable && preparationPanel) {
    return (
      <div className="platform-table-detail-stack">
        <TableConsolePage tableId={tableId} onLoggedOut={onLoggedOut} reloadToken={reloadToken} onChanged={() => setReloadToken((value) => value + 1)} />
        {preparationPanel}
      </div>
    );
  }
  if (tableId && isHostedTable) {
    return <TableConsolePage tableId={tableId} onLoggedOut={onLoggedOut} reloadToken={reloadToken} onChanged={() => setReloadToken((value) => value + 1)} />;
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
        <section className="platform-table-card"><h2>{copy.invitationsTitle}</h2>{mine?.invitations.length ? mine.invitations.map((table) => <Link key={table.id} to={`/platform/tables/${encodeURIComponent(table.id)}`}>{copy.tableListLabel(table.scenarioName, copy.tableStatusLabel(table.status))}</Link>) : <p>{copy.noInvitations}</p>}</section>
        <section className="platform-table-card">
          <h2>{copy.hostedTitle}</h2>
          <form className="platform-form platform-open-table-form" onSubmit={submitOpenTable}>
            <h3>{copy.openTableTitle}</h3>
            {openOptions?.groups.length ? (
              <>
                <label className="platform-field">
                  <span>{copy.openGroupLabel}</span>
                  <select disabled={busy} onChange={(event) => setOpenGroupId(event.target.value)} value={openGroupId}>
                    {openOptions.groups.map((group) => <option key={group.groupId} value={group.groupId}>{group.groupId}</option>)}
                  </select>
                </label>
                <label className="platform-field">
                  <span>{copy.openScenarioLabel}</span>
                  <select disabled={busy || !selectedOpenGroup?.scenarios.length} onChange={(event) => setOpenShareCode(event.target.value)} value={openShareCode}>
                    {selectedOpenGroup?.scenarios.map((scenario) => <option key={scenario.id} value={scenario.shareCode}>{copy.openScenarioOption(scenario.name, scenario.latestVersion)}</option>)}
                  </select>
                </label>
                {!selectedOpenGroup?.scenarios.length ? <p>{copy.noOpenScenarios}</p> : null}
                <button className="platform-primary-button" disabled={busy || !openScenarioAvailable} type="submit"><Plus aria-hidden="true" size={16} />{copy.openTableAction}</button>
              </>
            ) : <p>{copy.noOpenGroups}</p>}
          </form>
          {mine?.hostedTables.length ? mine.hostedTables.map((table) => <Link key={table.id} to={`/platform/tables/${encodeURIComponent(table.id)}`}>{copy.tableListLabel(table.scenarioName, copy.tableStatusLabel(table.status))}</Link>) : <p>{copy.noHosted}</p>}
        </section>
      </div>
    </section>
  );
}
