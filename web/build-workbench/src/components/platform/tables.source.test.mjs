import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { aggregateStyleSource, loadStyleGraph } from "../../styles.test-helpers.mjs";

const tablesSource = readFileSync(new URL("./TablesPage.tsx", import.meta.url), "utf8");
const consoleSource = readFileSync(new URL("./TableConsolePage.tsx", import.meta.url), "utf8");
const lobbyReadingSource = readFileSync(new URL("./lobbyReadingModel.ts", import.meta.url), "utf8");
const apiSource = readFileSync(new URL("../../api/platformTables.ts", import.meta.url), "utf8");
const appSource = readFileSync(new URL("../../routes/PlatformRoutes.tsx", import.meta.url), "utf8");
const copySource = readFileSync(new URL("../../copy.ts", import.meta.url), "utf8");
const stylesSource = aggregateStyleSource(await loadStyleGraph(new URL("../../styles.css", import.meta.url)));
const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;

test("TablesPage covers invitations, minimal cards, assignment, and readiness", () => {
  for (const operation of ["mine", "preparation", "respond", "createCard", "assignCard", "setReady"]) {
    assert.match(tablesSource, new RegExp(`platformTables\\.${operation}`));
  }
  assert.match(tablesSource, /JSON\.parse/);
  assert.match(tablesSource, /<TableConsolePage/);
  assert.match(tablesSource, /disabled=\{busy/);
  assert.doesNotMatch(tablesSource, HARDCODED_CJK);
});

test("host participants keep console and preparation controls on one detail page", () => {
  assert.match(tablesSource, /const isHostedTable =/);
  assert.match(tablesSource, /if \(tableId && isHostedTable && preparationPanel\)/);
  assert.match(tablesSource, /className="platform-table-detail-stack"/);
  assert.match(tablesSource, /<TableConsolePage[\s\S]*\{preparationPanel\}/);
  assert.match(tablesSource, /if \(tableId && isHostedTable\)/);
  assert.match(stylesSource, /\.platform-table-detail-stack/);
});

test("table cards keep long identifiers inside the mobile viewport", () => {
  assert.match(stylesSource, /\.platform-table-card\s*>\s*\*\s*\{[^}]*min-width:\s*0/s);
  assert.match(stylesSource, /\.platform-table-card\s+p\s*\{[^}]*overflow-wrap:\s*anywhere/s);
  assert.match(
    stylesSource,
    /\.platform-table-list\s+li\s*\{[^}]*min-width:\s*0;[^}]*overflow-wrap:\s*anywhere/s,
  );
});

test("TableConsolePage covers preparation and active table controls", () => {
  for (const operation of [
    "console",
    "configure",
    "invite",
    "decide",
    "start",
    "suspendTable",
    "resumeTable",
    "requestDeparture",
    "confirmDeparture",
    "requestSettlement",
    "confirmSettlement",
    "addAchievement",
    "revokeAchievement",
  ]) {
    assert.match(consoleSource, new RegExp(`platformTables\\.${operation}`));
  }
  assert.match(consoleSource, /start_without_unready/);
  assert.match(consoleSource, /disabled=\{busy/);
  assert.match(consoleSource, /suspensionSummary/);
  assert.match(consoleSource, /departureKind/);
  assert.match(consoleSource, /data\.departure/);
  assert.match(consoleSource, /data\.settlementDecision/);
  assert.match(consoleSource, /data\.settlement/);
  assert.match(consoleSource, /data\.achievementDefinitions/);
  assert.doesNotMatch(consoleSource, HARDCODED_CJK);
});

test("table pages migrate 401 to logout and split non-401 reason copy", () => {
  for (const source of [tablesSource, consoleSource]) {
    assert.match(source, /PlatformAuthError/);
    assert.match(source, /status === 401/);
    assert.match(source, /onLoggedOut\(\)/);
    assert.match(source, /failureCopy/);
  }
  assert.match(tablesSource, /card_version_mismatch/);
  assert.match(consoleSource, /group_active_table_conflict/);
  assert.match(consoleSource, /cause\.message === "invalid_table_transition"/);
  assert.match(consoleSource, /copy\.errors\.invalidTableTransition/);
  assert.match(consoleSource, /cause\.message === "table_not_active"/);
  assert.match(consoleSource, /cause\.message === "table_run_validation_failed"/);
  assert.match(copySource, /invalidTableTransition:/);
});

test("platform table API client covers every Phase 3a endpoint", () => {
  for (const operation of [
    "mine",
    "preparation",
    "respond",
    "createCard",
    "assignCard",
    "setReady",
    "console",
    "configure",
    "invite",
    "decide",
    "start",
    "suspendTable",
    "resumeTable",
    "requestDeparture",
    "confirmDeparture",
    "requestSettlement",
    "confirmSettlement",
    "addAchievement",
    "revokeAchievement",
  ]) {
    assert.match(apiSource, new RegExp(`function ${operation}`));
  }
  assert.match(apiSource, /credentials:\s*"include"/);
  assert.match(apiSource, /PlatformAuthError/);
  assert.doesNotMatch(apiSource, HARDCODED_CJK);
});

test("App routes table list and detail and exposes table navigation", () => {
  assert.match(appSource, /to="\/platform\/tables"/);
  assert.match(appSource, /<TablesPage/);
  assert.match(appSource, /copy\.nav\.tables/);
  assert.doesNotMatch(appSource, HARDCODED_CJK);
});

test("table user-facing copy is centralized", () => {
  assert.match(copySource, /tables:\s*\{/);
  for (const key of [
    "title",
    "invitationsTitle",
    "hostedTitle",
    "createCard",
    "assignCard",
    "ready",
    "consoleTitle",
    "inviteAction",
    "extendAction",
    "startWithoutUnready",
    "startAction",
    "suspendAction",
    "resumeAction",
    "departureAction",
    "departureCustomAction",
    "actionFailed",
    "invalidJson",
  ]) {
    assert.match(copySource, new RegExp(`${key}:`));
  }
});

test("acceptance-review fixes stay in place", () => {
  assert.match(consoleSource, /toLocalInputValue/);
  assert.match(consoleSource, /getTimezoneOffset/);
  assert.match(consoleSource, /inviteStatusLabel/);
  assert.match(tablesSource, /if \(busy\)/);
  assert.match(consoleSource, /if \(busy\)/);
  assert.match(tablesSource, /tableStatusLabel/);
  assert.match(tablesSource, /declinedNotice/);
  assert.match(copySource, /declinedNotice:/);
  assert.match(copySource, /tableStatusLabel:/);
  assert.match(copySource, /inviteStatusLabel:/);
});

test("reopened-table invites offer the snapshot/current card choice", () => {
  assert.match(tablesSource, /preparation\.table\.reopenedFrom/);
  assert.match(tablesSource, /platformTables\.respondReopen\(tableId, \{ cardChoice: "snapshot" \}\)/);
  assert.match(tablesSource, /platformTables\.respondReopen\(tableId, \{ cardChoice: "current", nodeId: reopenNode \}\)/);
  assert.match(tablesSource, /node\.isLeaf/);
  assert.match(tablesSource, /reopen_card_choice_required/);
  assert.match(tablesSource, /copy\.errors\.reopenChoiceRequired/);
  assert.match(apiSource, /export function respondReopen\(/);
  assert.match(apiSource, /cardChoice: "snapshot" \| "current"/);
  assert.match(apiSource, /reopenedFrom: string \| null;/);
  for (const key of [
    "reopenInviteNotice",
    "reopenAcceptSnapshot",
    "reopenAcceptCurrent",
    "reopenNodeLabel",
    "reopenChooseNode",
    "reopenChoiceRequired",
  ]) {
    assert.match(copySource, new RegExp(`${key}: "`));
  }
});

test("table lobby is membership-scoped, structured, and copy-driven", () => {
  assert.match(apiSource, /export function lobby\(/);
  assert.match(tablesSource, /platformTables\.lobby\(tableId\)/);
  assert.match(tablesSource, /import \{ lobbyReadingEntries \}/);
  assert.match(tablesSource, /lobbyReadingEntries\(tableLobby\)/);
  assert.match(lobbyReadingSource, /CASTING_CARRIER_KEYS/);
  assert.match(lobbyReadingSource, /readingPayload\.playerSetup/);
  assert.match(tablesSource, /<DetailView[^>]*value=\{entry\.payload\}/);
  assert.match(tablesSource, /copy\.lobbyUnavailable/);
  assert.match(tablesSource, /workbenchCopy\.platform\.contentModeLabel\(tableLobby\.contentMode\)/);
  assert.match(apiSource, /contentMode: ContentMode/);
  assert.match(copySource, /lobbyTitle:/);
  assert.match(copySource, /lobbyUnavailable:/);
  assert.doesNotMatch(tablesSource, HARDCODED_CJK);
});

test("casting panel covers pregen confirmation, archetype prefills, and self build", () => {
  assert.match(apiSource, /export type CastingOption/);
  assert.match(apiSource, /export function castPregen\(/);
  assert.match(tablesSource, /tableLobby\.castingOptions/);
  assert.match(tablesSource, /platformTables\.castPregen/);
  assert.match(tablesSource, /<ConfirmDialog/);
  assert.match(tablesSource, /pregenOpenerRef\.current = event\.currentTarget/);
  assert.match(tablesSource, /value=\{option\.pregen\.sheet\}/);
  assert.match(tablesSource, /setCardSheet\(JSON\.stringify\(option\.template/);
  assert.match(copySource, /castingTitle:/);
  assert.match(copySource, /castingKindLabel:/);
  assert.match(copySource, /pregenCardLabel:/);
  assert.match(copySource, /confirmPregenTitle:/);
  assert.doesNotMatch(tablesSource, HARDCODED_CJK);
});

test("preparation transparency shows bounded public readiness and deadline progress", () => {
  assert.match(apiSource, /export type PublicSeatSummary/);
  assert.match(apiSource, /publicSeats: PublicSeatSummary\[\]/);
  assert.match(tablesSource, /preparation\.publicSeats/);
  assert.match(tablesSource, /preparationCountdown\(preparation\.deadlineAt, now\)/);
  assert.match(tablesSource, /<progress/);
  assert.match(copySource, /preparationProgressTitle:/);
  assert.match(copySource, /preparationCountdownLabel:/);
  assert.match(copySource, /playerRangeLabel:/);
  assert.match(stylesSource, /\.platform-preparation-progress/);
  assert.doesNotMatch(tablesSource, HARDCODED_CJK);
});

test("web table opening stays inside hosted tables and uses the shared API surface", () => {
  assert.match(apiSource, /export function openOptions\(/);
  assert.match(apiSource, /export function openTable\(/);
  assert.match(tablesSource, /platformTables\.openOptions\(\)/);
  assert.match(tablesSource, /platformTables\.openTable\(/);
  assert.match(tablesSource, /<form[^>]*onSubmit=\{submitOpenTable\}/);
  assert.match(tablesSource, /copy\.openTableTitle/);
  assert.match(copySource, /openTableTitle:/);
  assert.match(copySource, /openGroupLabel:/);
  assert.match(copySource, /openScenarioLabel:/);
  assert.match(copySource, /openTableAction:/);
  assert.doesNotMatch(appSource, /\/platform\/tables\/open/);
  assert.doesNotMatch(tablesSource, HARDCODED_CJK);
});
