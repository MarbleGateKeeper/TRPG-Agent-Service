import { PlatformAuthError } from "./platformAuth";

export type RecordAchievement = {
  id: string;
  name: string;
  condition: string | null;
  hidden: boolean;
  source: string;
  reason: string | null;
  awardedAt: string;
};

export type RecordResource = {
  resourceId: string;
  kind: "public" | "private" | "reveal-on-settlement";
  seatId: string | null;
  payloadKind: string | null;
  label: string | null;
};

export type RecordResourcePage = {
  resourceId: string;
  kind: RecordResource["kind"];
  seatId: string | null;
  payloadKind: string;
  encoding: "utf-8" | "base64";
  text: string;
  offset: number;
  nextOffset: number;
  done: boolean;
};

export type TableRecord = {
  table: {
    id: string;
    groupId: string;
    status: string;
    scenarioId: string;
    scenarioName: string;
    scenarioVersionId: string;
    scenarioVersion: number;
    canonNodeId: string | null;
    participantCount: number;
    createdAt: string;
    startedAt: string | null;
  };
  settlement: null | {
    tableId: string;
    kind: "settled" | "aborted";
    summary: string;
    seatSummaries: Record<string, unknown>;
    revealedAt: string | null;
    settledAt: string;
  };
  endingNarrative: string | null;
  resources: RecordResource[];
  snapshots: Array<{
    id: string;
    cardId: string;
    seatId: string;
    cardName: string;
    sheet: Record<string, unknown>;
    takenAt: string;
  }>;
  achievements: RecordAchievement[];
  audits: unknown[];
  reopenHref: string | null;
};

export type SeriesHome = {
  series: {
    id: string;
    name: string;
    summary: string | null;
    publishLevel: string;
    mainlineNodeId: string | null;
    isOwner: boolean;
  };
  encyclopedia: Array<{
    id: string;
    parentId: string | null;
    title: string;
    summary: string | null;
    stateDelta: unknown;
    openable: boolean;
    sourceTableId: string | null;
  }>;
  timeline: Array<{
    id: string;
    parentId: string | null;
    title: string;
    summary: string | null;
    stateDelta: unknown;
    sourceTableId: string | null;
    sourceTableHref: string | null;
    adoptedProposal: null | {
      id: string;
      tableId: string;
      channel: string;
      status: string;
      adoptedResourceType: string | null;
      adoptedResourceId: string | null;
    };
  }>;
  tables: Array<{
    id: string;
    status: string;
    scenarioId: string;
    scenarioName: string;
    createdAt: string;
    recordHref: string;
  }>;
  hallOfFame: Array<{
    cardId: string;
    cardName: string;
    ownerAccountId: string;
    nodeId: string;
    kind: string;
    sourceTableId: string | null;
    summary: string | null;
    experience: unknown[];
    achievements: RecordAchievement[];
    createdAt: string;
  }>;
};

export type PersonalRecord = {
  accountId: string;
  cards: Array<{
    id: string;
    name: string;
    seriesId: string | null;
    forkedFrom: string | null;
    sheet: Record<string, unknown>;
    ruleVersionRef: string | null;
    retired: boolean;
    experienceChapters: unknown[];
    nodes: Array<{
      id: string;
      parentId: string | null;
      kind: string;
      sheet: Record<string, unknown>;
      sourceTableId: string | null;
      experience: unknown[];
      createdAt: string;
    }>;
  }>;
  tables: Array<{
    id: string;
    status: string;
    scenarioId: string | null;
    scenarioName: string | null;
    createdAt: string;
    recordHref: string;
  }>;
  achievements: RecordAchievement[];
  changePasswordHref: string;
};

export type AuthorScenarioTables = {
  scenario: { id: string; name: string; seriesId: string | null };
  tables: Array<{
    id: string;
    status: string;
    groupId: string;
    participantCount: number;
    createdAt: string;
    startedAt: string | null;
    record: TableRecord | null;
  }>;
  proposalQueueHref: string;
};

export type AuthorSeriesCards = {
  seriesId: string;
  query: string;
  cards: Array<{
    cardId: string;
    ownerAccountId: string;
    seriesId: string;
    name: string;
    sheet: Record<string, unknown>;
    forkedFrom: string | null;
    readOnly: true;
    experienceChapters: unknown[];
    chapters: Array<{
      nodeId: string;
      kind: string;
      sourceTableId: string | null;
      experience: unknown[];
      createdAt: string;
    }>;
  }>;
};

async function request<T>(path: string): Promise<T> {
  const response = await fetch(path, {
    credentials: "include",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    let detail: unknown = "request_failed";
    try {
      const payload = (await response.json()) as { detail?: unknown };
      detail = payload.detail ?? detail;
    } catch {
      detail = "request_failed";
    }
    const message = typeof detail === "string" ? detail : "request_failed";
    throw new PlatformAuthError(message, response.status, detail);
  }
  return (await response.json()) as T;
}

export function seriesHome(seriesId: string): Promise<SeriesHome> {
  return request(`/platform/api/series/${encodeURIComponent(seriesId)}/home`);
}

export function tableRecord(tableId: string): Promise<TableRecord> {
  return request(`/platform/api/tables/${encodeURIComponent(tableId)}/record`);
}

export function tableResource(
  tableId: string,
  resourceId: string,
  offset: number,
  limit: number,
): Promise<RecordResourcePage> {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  return request(
    `/platform/api/tables/${encodeURIComponent(tableId)}/record/members/${encodeURIComponent(resourceId)}?${query}`,
  );
}

export function personalRecord(): Promise<PersonalRecord> {
  return request("/platform/api/me/record");
}

export function authorScenarioTables(scenarioId: string): Promise<AuthorScenarioTables> {
  return request(`/platform/api/author/scenarios/${encodeURIComponent(scenarioId)}/tables`);
}

export function authorSeriesCards(seriesId: string, query: string): Promise<AuthorSeriesCards> {
  const params = new URLSearchParams({ query });
  return request(`/platform/api/author/series/${encodeURIComponent(seriesId)}/cards?${params}`);
}

export const platformRecords = {
  seriesHome,
  tableRecord,
  tableResource,
  personalRecord,
  authorScenarioTables,
  authorSeriesCards,
};
