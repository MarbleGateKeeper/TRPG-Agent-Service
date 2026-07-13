import { PlatformAuthError } from "./platformAuth";

export type TableStatus = "preparing" | "ready" | "active" | "suspended" | "settled" | "cancelled";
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
  canonNodeId: string | null;
  hostAccountId: string;
  hostPlays: boolean;
  status: TableStatus;
  deadlineAt: string;
  hardDeadlineAt: string;
  halfwayRemindedAt: string | null;
  finalRemindedAt: string | null;
  decisionRequestedAt: string | null;
};

export type MineTables = {
  invitations: Array<TableSummary & { seat: TableSeat }>;
  hostedTables: TableSummary[];
};

export type TablePreparation = {
  table: TableSummary;
  seat: TableSeat;
  usableCards: CharacterCard[];
};

export type TableConsole = {
  table: TableSummary;
  seats: TableSeat[];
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
    let detail = "request_failed";
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (typeof payload.detail === "string") {
        detail = payload.detail;
      }
    } catch {
      detail = "request_failed";
    }
    throw new PlatformAuthError(detail, response.status);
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

export function preparation(tableId: string): Promise<TablePreparation> {
  return request<TablePreparation>(`/platform/api/tables/${encodeURIComponent(tableId)}/preparation`);
}

export function respond(tableId: string, accept: boolean): Promise<TableSeat> {
  return post<TableSeat>(`/platform/api/tables/${encodeURIComponent(tableId)}/respond`, { accept });
}

export function createCard(
  tableId: string,
  payload: { name: string; sheet: Record<string, unknown>; ruleVersionRef: string | null },
): Promise<{ card: CharacterCard; seat: TableSeat }> {
  return post(`/platform/api/tables/${encodeURIComponent(tableId)}/cards`, payload);
}

export function assignCard(tableId: string, cardId: string): Promise<TableSeat> {
  return post<TableSeat>(`/platform/api/tables/${encodeURIComponent(tableId)}/assign-card`, { cardId });
}

export function setReady(tableId: string, ready: boolean): Promise<TableSeat> {
  return post<TableSeat>(`/platform/api/tables/${encodeURIComponent(tableId)}/ready`, { ready });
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

export const platformTables = {
  mine,
  preparation,
  respond,
  createCard,
  assignCard,
  setReady,
  console,
  configure,
  invite,
  decide,
  start,
};
