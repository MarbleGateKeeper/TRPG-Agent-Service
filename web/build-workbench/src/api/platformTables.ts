import { PlatformAuthError } from "./platformAuth";
import type { ContentMode } from "../types";

export type TableStatus = "preparing" | "ready" | "active" | "suspended" | "settled" | "aborted" | "cancelled";
export type InviteStatus = "invited" | "accepted" | "declined" | "removed";

export type TableSeat = {
  id: string;
  playerAccountId: string;
  qqUserId: string | null;
  inviteStatus: InviteStatus;
  reachable: boolean | null;
  cardId: string | null;
  cardName: string | null;
  ready: boolean;
  sourceNodeId: string | null;
  workingRuleVersionRef: string | null;
  workingRevision: number;
  workingContextRevision: number;
  fitnessBlocked?: boolean;
  fitnessIssues?: string[];
  departureKind: "departed" | "died" | null;
  departureNarrative: string | null;
  departedAt: string | null;
};

export type VersionPackage = {
  id: string;
  packageId?: string;
  name: string;
  version: number | null;
  majorUpgrade: boolean;
  preservePrevious?: boolean;
};

export type VersionSpectrum = {
  scenarioVersion: {
    id: string;
    version: number;
    migrationNotes?: string | null;
    majorUpgrade?: boolean;
    preservePrevious?: boolean;
  };
  ruleStack: VersionPackage[];
  backgroundStack: VersionPackage[];
};

export type CardNode = {
  id: string;
  cardId: string;
  cardName: string | null;
  parentId: string | null;
  kind: string;
  sheet: Record<string, unknown>;
  ruleVersionRef: string | null;
  ruleVersion: VersionPackage | null;
  scenarioVersionId: string | null;
  versionSpectrum: VersionSpectrum | null;
  sourceTableId: string | null;
  experience: unknown[];
  needsAdaptation: boolean;
  isLeaf: boolean;
  childIds: string[];
};

export type WorkingCopy = {
  cardId: string | null;
  sourceNodeId: string;
  sourceNode: CardNode | null;
  sheet: Record<string, unknown>;
  ruleVersionRef: string | null;
  revision: number;
  contextRevision: number;
};

export type CharacterCard = {
  id: string;
  name: string;
  sheet: Record<string, unknown>;
  seriesId: string | null;
  ruleVersionRef: string | null;
  forkedFrom: string | null;
  retired: boolean;
};

export type TableSummary = {
  id: string;
  groupId: string;
  scenarioId: string;
  scenarioName: string;
  scenarioVersionId: string;
  ruleStack: string[];
  backgroundStack: string[];
  scenarioVersion: VersionSpectrum["scenarioVersion"];
  ruleStackPackages: VersionPackage[];
  backgroundStackPackages: VersionPackage[];
  versionSpectrum: VersionSpectrum;
  canonNodeId: string | null;
  hostAccountId: string;
  hostPlays: boolean;
  reopenedAs: string | null;
  reopenedFrom: string | null;
  status: TableStatus;
  deadlineAt: string;
  hardDeadlineAt: string;
  halfwayRemindedAt: string | null;
  finalRemindedAt: string | null;
  decisionRequestedAt: string | null;
  suspensionSummary: string | null;
};

export type MineTables = {
  invitations: Array<TableSummary & { seat: TableSeat }>;
  hostedTables: TableSummary[];
};

export type OpenTableScenario = {
  id: string;
  shareCode: string;
  name: string;
  summary: string | null;
  latestVersion: number;
  minPlayers: number | null;
  maxPlayers: number | null;
};

export type OpenTableOptions = {
  groups: Array<{
    groupId: string;
    scenarios: OpenTableScenario[];
  }>;
};

export type PublicSeatSummary = {
  displayName: string;
  inviteStatus: InviteStatus;
  ready: boolean;
};

export type TablePreparation = {
  table: TableSummary;
  seat: TableSeat;
  usableCards: CharacterCard[];
  usableNodes: CardNode[];
  workingCopy: WorkingCopy | null;
  publicSeats: PublicSeatSummary[];
  deadlineAt: string;
  minPlayers: number | null;
  maxPlayers: number | null;
};

export type TableLobbyEntry = {
  document: string;
  documentKey: string;
  documentRole: string | null;
  payloadKind: "json" | "text" | "blob";
  payload: unknown;
};

export type CastingOption = {
  id: string;
  label: string;
  kind: "pregen" | "archetype" | "self-build";
  descriptionSpoilerFree?: string;
  hardRequirements?: unknown;
  recommendedRequirements?: unknown;
  statStandard?: unknown;
  template?: Record<string, unknown>;
  pregenRef?: string;
  pregen?: {
    name: string;
    sheet: Record<string, unknown>;
  };
};

export type TableLobby = {
  table: TableSummary;
  contentMode: ContentMode;
  summary: string | null;
  contentEntries: TableLobbyEntry[];
  castingOptions?: CastingOption[];
};

export type TableConsole = {
  table: TableSummary;
  seats: TableSeat[];
  departure: PendingDeparture | null;
  settlementDecision: PendingSettlementDecision | null;
  settlement: TableSettlement | null;
  achievementDefinitions: TableAchievementDefinition[];
};

export type DepartureOption = {
  text: string;
  kind: "departed" | "died";
};

export type PendingDeparture = {
  id: string;
  tableId: string;
  seatId: string;
  status: "pending";
  options: DepartureOption[];
  expiresAt: string;
};

export type SettlementOption = {
  text: string;
  kind: "settled" | "aborted";
};

export type CardGrowthProposal = {
  chapter: string;
  sheetDelta: {
    set: Record<string, unknown>;
    remove: string[];
  };
};

export type PendingSettlementDecision = {
  tableId: string;
  decisionId: string;
  kind: null;
  narrative: null;
  options: SettlementOption[];
  cardGrowthProposals: Record<string, CardGrowthProposal>;
  expiresAt: string;
};

export type TableAchievementDefinition = {
  id: string;
  name: string;
  condition: string;
  hidden: boolean;
};

export type TableAchievementAward = {
  id: string;
  definitionId: string;
  playerAccountId: string;
  seatId: string;
  source: "ai" | "milestone" | "host";
  reason: string | null;
  name: string;
  condition: string;
  hidden: boolean;
  awardedAt: string;
};

export type TableSettlement = {
  tableId: string;
  kind: "settled" | "aborted";
  summary: string;
  seatSummaries: Record<string, unknown>;
  revealedAt: string | null;
  settledAt: string;
  revealEntries: Array<{
    entryId: string;
    document: string;
    documentKey: string;
    summary: string | null;
  }>;
  achievements: TableAchievementAward[];
};

export type SettlementAction = {
  tableId: string;
  decisionId: string | null;
  kind: "settled" | "aborted" | null;
  narrative: string | null;
  options: SettlementOption[];
  cardGrowthProposals: Record<string, CardGrowthProposal>;
  expiresAt: string | null;
  settlement: TableSettlement | null;
};

export type AchievementCorrection = {
  id: string;
  definitionId: string;
  playerAccountId: string;
  tableId: string;
  seatId: string;
  source: "ai" | "milestone" | "host";
  reason: string | null;
  awardedByAccountId: string | null;
  awardedAt: string;
  revokedAt: string | null;
  revokedByAccountId: string | null;
};

export type TableIntermission = {
  table: TableSummary;
  runId: string;
  narrative: string;
  summary: string | null;
};

export type CardAssistMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  createdAt: string;
};

export type CardAssistHistory = {
  messages: CardAssistMessage[];
  cardDraft: Record<string, unknown> | null;
};

export type CardAssistTarget = {
  targetVersionId: string;
  expectedRevision: number;
};

export type StartResult = {
  id: string;
  status: TableStatus;
  snapshots: Array<{ id: string; cardId: string; tableId: string; sheet: Record<string, unknown>; takenAt: string }>;
};

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  const response = await fetch(path, { ...init, credentials: "include", headers });
  if (!response.ok) {
    let detail: unknown = "request_failed";
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (payload.detail !== undefined) {
        detail = payload.detail;
      }
    } catch {
      detail = "request_failed";
    }
    const message = typeof detail === "string"
      ? detail
      : detail && typeof detail === "object" && typeof (detail as { reason?: unknown }).reason === "string"
        ? (detail as { reason: string }).reason
        : "request_failed";
    throw new PlatformAuthError(message, response.status, detail);
  }
  return (await response.json()) as T;
}

function post<T>(path: string, payload?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: payload === undefined ? undefined : { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
}

export function mine(): Promise<MineTables> {
  return request<MineTables>("/platform/api/tables/mine");
}

export function openOptions(): Promise<OpenTableOptions> {
  return request<OpenTableOptions>("/platform/api/tables/open-options");
}

export function openTable(groupId: string, shareCode: string): Promise<TableSummary> {
  return post<TableSummary>("/platform/api/tables/open", { groupId, shareCode });
}

export function preparation(tableId: string): Promise<TablePreparation> {
  return request<TablePreparation>(`/platform/api/tables/${encodeURIComponent(tableId)}/preparation`);
}

export function lobby(tableId: string): Promise<TableLobby> {
  return request<TableLobby>(`/platform/api/tables/${encodeURIComponent(tableId)}/lobby`);
}

export function usableNodes(tableId: string): Promise<{ table: TableSummary; seat: TableSeat; nodes: CardNode[] }> {
  return request(`/platform/api/tables/${encodeURIComponent(tableId)}/usable-nodes`);
}

export function enterWithNode(tableId: string, nodeId: string): Promise<{ seat: TableSeat; workingCopy: WorkingCopy }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/enter-with-node`, { nodeId });
}

export function readWorkingCopy(tableId: string): Promise<{ table: TableSummary; seat: TableSeat; workingCopy: WorkingCopy | null }> {
  return request(`/platform/api/tables/${encodeURIComponent(tableId)}/working-copy`);
}

export function updateWorkingCopy(tableId: string, sheet: Record<string, unknown>, expectedRevision: number): Promise<{ seat: TableSeat; workingCopy: WorkingCopy }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/working-copy`, { sheet, expectedRevision });
}

export function adapt(tableId: string, payload: { sheet: Record<string, unknown>; targetVersionId: string; expectedRevision: number }): Promise<{ seat: TableSeat; workingCopy: WorkingCopy; targetVersion: VersionPackage; migrationChain: { crossPackage: boolean; steps: Array<{ version: number; migrationNotes: string | null }> } }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/adapt`, payload);
}

export function upgradeOptions(tableId: string, targetVersionId?: string): Promise<{ options: Array<{ targetVersion: VersionPackage; migrationChain: { crossPackage: boolean; steps: Array<{ version: number; migrationNotes: string | null }> } }>; targetVersion: VersionPackage | null; migrationChain: { crossPackage: boolean; steps: Array<{ version: number; migrationNotes: string | null }> } | null; workingRevision: number }> {
  const query = targetVersionId ? `?targetVersionId=${encodeURIComponent(targetVersionId)}` : "";
  return request(`/platform/api/tables/${encodeURIComponent(tableId)}/upgrade-options${query}`);
}

export function saveSafety(tableId: string, text: string): Promise<{ seatId: string; text: string | null; notes: string | null }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/safety`, { text });
}

export function readSafety(tableId: string): Promise<{ seatId: string; text: string | null; notes: string | null }> {
  return request(`/platform/api/tables/${encodeURIComponent(tableId)}/safety`);
}

export function safetyMerged(tableId: string): Promise<{ items: string[]; entries: string[] }> {
  return request(`/platform/api/tables/${encodeURIComponent(tableId)}/safety-merged`);
}

export function cardAssistHistory(tableId: string): Promise<CardAssistHistory> {
  return request(`/platform/api/tables/${encodeURIComponent(tableId)}/card-assist`);
}

export function sendCardAssist(tableId: string, text: string, target?: CardAssistTarget): Promise<{ message: CardAssistMessage; text: string; cardDraft: Record<string, unknown> | null }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/card-assist`, target ? { text, ...target } : { text });
}

export function forkCard(tableId: string, payload: { sourceCardId: string; seriesId?: string | null; ruleVersionRef?: string | null; name: string; sheet: Record<string, unknown> }): Promise<{ card: CharacterCard; forkedFrom: string | null }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/fork-card`, payload);
}

export function upgradeCard(tableId: string, payload: { cardId: string; sheet: Record<string, unknown>; targetVersionId: string; expectedRevision: number }): Promise<{ seat: TableSeat; workingCopy: WorkingCopy; targetVersion: VersionPackage; migrationChain: { crossPackage: boolean; steps: Array<{ version: number; migrationNotes: string | null }> } }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/upgrade-card`, payload);
}

export function respond(tableId: string, accept: boolean): Promise<TableSeat> {
  return post<TableSeat>(`/platform/api/tables/${encodeURIComponent(tableId)}/respond`, { accept });
}

export function respondReopen(
  tableId: string,
  choice: { cardChoice: "snapshot" | "current"; nodeId?: string },
): Promise<{ seat: TableSeat }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/respond`, { accept: true, ...choice });
}

export function createCard(
  tableId: string,
  payload: { name: string; sheet: Record<string, unknown>; ruleVersionRef: string | null },
): Promise<{ card: CharacterCard; seat: TableSeat }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/cards`, payload);
}

export function castPregen(
  tableId: string,
  optionId: string,
): Promise<{ card: CharacterCard; seat: TableSeat; workingCopy: WorkingCopy }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/cast`, { optionId });
}

export function assignCard(tableId: string, cardId: string): Promise<TableSeat> {
  return post<TableSeat>(`/platform/api/tables/${encodeURIComponent(tableId)}/assign-card`, { cardId });
}

export function setReady(tableId: string, ready: boolean): Promise<TableSeat> {
  return post<TableSeat>(`/platform/api/tables/${encodeURIComponent(tableId)}/ready`, { ready });
}

export function overrideFitness(tableId: string, seatId: string, expectedRevision: number): Promise<TableSeat> {
  return post<TableSeat>(`/platform/api/tables/${encodeURIComponent(tableId)}/override-fitness`, { seatId, expectedRevision });
}

export function console(tableId: string): Promise<TableConsole> {
  return request<TableConsole>(`/platform/api/tables/${encodeURIComponent(tableId)}/console`);
}

export function configure(
  tableId: string,
  payload: { deadlineAt?: string; canonNodeId?: string | null; hostPlays?: boolean },
): Promise<TableSummary> {
  return post<TableSummary>(`/platform/api/tables/${encodeURIComponent(tableId)}/config`, payload);
}

export function invite(tableId: string, qqUserId: string): Promise<TableSeat> {
  return post<TableSeat>(`/platform/api/tables/${encodeURIComponent(tableId)}/invite`, { qqUserId });
}

export function decide(
  tableId: string,
  action: "extend" | "start_without_unready" | "cancel",
  deadlineAt?: string,
): Promise<TableSummary | StartResult> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/decide`, { action, deadlineAt });
}

export function start(tableId: string): Promise<StartResult> {
  return post<StartResult>(`/platform/api/tables/${encodeURIComponent(tableId)}/start`);
}

export function suspendTable(tableId: string): Promise<TableIntermission> {
  return post<TableIntermission>(`/platform/api/tables/${encodeURIComponent(tableId)}/suspend`);
}

export function resumeTable(tableId: string): Promise<TableIntermission> {
  return post<TableIntermission>(`/platform/api/tables/${encodeURIComponent(tableId)}/resume`);
}

export function requestDeparture(
  tableId: string,
  seatId: string,
): Promise<PendingDeparture> {
  return post<PendingDeparture>(`/platform/api/tables/${encodeURIComponent(tableId)}/departures`, { seatId });
}

export function confirmDeparture(
  tableId: string,
  choice: { selection: number } | { customText: string },
): Promise<{
  departureId: string;
  seatId: string;
  kind: "departed" | "died";
  narrative: string;
  cardNodeId: string;
  belowMinimum: boolean;
  playerCount: number;
  minPlayers: number | null;
}> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/departures/confirm`, choice);
}

export function requestSettlement(tableId: string): Promise<SettlementAction> {
  return post<SettlementAction>(`/platform/api/tables/${encodeURIComponent(tableId)}/settlement`);
}

export function confirmSettlement(
  tableId: string,
  choice: { selection: number } | { customText: string },
): Promise<SettlementAction> {
  return post<SettlementAction>(`/platform/api/tables/${encodeURIComponent(tableId)}/settlement/confirm`, choice);
}

export function addAchievement(
  tableId: string,
  seatId: string,
  definitionId: string,
): Promise<AchievementCorrection> {
  return post<AchievementCorrection>(`/platform/api/tables/${encodeURIComponent(tableId)}/achievements`, {
    seatId,
    definitionId,
  });
}

export function revokeAchievement(
  tableId: string,
  awardId: string,
): Promise<AchievementCorrection> {
  return post<AchievementCorrection>(`/platform/api/tables/${encodeURIComponent(tableId)}/achievements/${encodeURIComponent(awardId)}/revoke`);
}

export const platformTables = {
  mine,
  openOptions,
  openTable,
  preparation,
  lobby,
  usableNodes,
  enterWithNode,
  readWorkingCopy,
  updateWorkingCopy,
  adapt,
  upgradeOptions,
  saveSafety,
  readSafety,
  safetyMerged,
  cardAssistHistory,
  sendCardAssist,
  forkCard,
  upgradeCard,
  respond,
  respondReopen,
  createCard,
  castPregen,
  assignCard,
  setReady,
  overrideFitness,
  console,
  configure,
  invite,
  decide,
  start,
  suspendTable,
  resumeTable,
  requestDeparture,
  confirmDeparture,
  requestSettlement,
  confirmSettlement,
  addAchievement,
  revokeAchievement,
};
