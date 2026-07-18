import { PlatformAuthError } from "./platformAuth";


export type CharacterCard = {
  id: string;
  name: string;
  sheet: Record<string, unknown>;
  seriesId: string | null;
  ruleVersionRef: string | null;
  forkedFrom: string | null;
  retired: boolean;
};

export type VisibleScenario = {
  id: string;
  name: string;
  seriesId: string | null;
  latestVersion: number | null;
};

export type ScenarioVersion = {
  id: string;
  version: number;
  ruleStack: string[];
  ruleStackPackages: Array<{
    id: string;
    name: string;
    version: number | null;
    majorUpgrade: boolean;
  }>;
};

export type ScenarioDetail = VisibleScenario & {
  versions: ScenarioVersion[];
};

export type ForkCardInput = {
  targetScenarioVersionId: string;
  targetRuleVersionRef: string | null;
  name: string;
  sheet: Record<string, unknown>;
};

export type CardDetailNode = {
  id: string;
  cardId: string;
  parentId: string | null;
  kind: string;
  sheet: Record<string, unknown>;
  ruleVersionRef: string | null;
  scenarioVersionId: string | null;
  sourceTableId: string | null;
  experience: unknown[];
  childIds: string[];
};

export type CardDetail = {
  card: CharacterCard;
  experienceChapters: unknown[];
  nodes: CardDetailNode[];
};

export type CardMetadataUpdateInput = {
  name?: string;
  retired?: boolean;
};

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  const response = await fetch(path, {
    ...init,
    credentials: "include",
    headers,
  });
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


function post<T>(path: string, payload: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}


export function list(): Promise<{ cards: CharacterCard[] }> {
  return request<{ cards: CharacterCard[] }>("/platform/api/cards");
}


export function visibleScenarios(): Promise<{ scenarios: VisibleScenario[] }> {
  return request<{ scenarios: VisibleScenario[] }>("/platform/api/library/scenarios");
}


export function scenario(scenarioId: string): Promise<ScenarioDetail> {
  return request<ScenarioDetail>(`/platform/api/library/scenarios/${encodeURIComponent(scenarioId)}`);
}


export function fork(
  sourceCardId: string,
  payload: ForkCardInput,
): Promise<{ card: CharacterCard; forkedFrom: string | null }> {
  return post<{ card: CharacterCard; forkedFrom: string | null }>(
    `/platform/api/cards/${encodeURIComponent(sourceCardId)}/fork`,
    payload,
  );
}


export function detail(cardId: string): Promise<CardDetail> {
  return request<CardDetail>(`/platform/api/cards/${encodeURIComponent(cardId)}`);
}


export function updateMetadata(
  cardId: string,
  payload: CardMetadataUpdateInput,
): Promise<{ card: CharacterCard }> {
  return request<{ card: CharacterCard }>(
    `/platform/api/cards/${encodeURIComponent(cardId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
}


export const platformCards = { list, detail, visibleScenarios, scenario, fork, updateMetadata };
