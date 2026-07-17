import { PlatformAuthError } from "./platformAuth";

export type PublishLevel = "private" | "targeted" | "public";
export type SubjectKind = "series" | "scenarios";
export type ProductType = "scenario" | "background-package" | "rule-package";
export type EvolutionProfile = "card" | "overlay" | "full";

export type PublishGrant = {
  id: string;
  subjectType: "series" | "scenario";
  subjectId: string;
  granteeType: "account" | "group";
  granteeId: string;
};

export type EntityVersion = {
  id: string;
  version: number;
  artifactId: string | null;
  migrationNotes: string | null;
  ruleStackPackages?: Array<{ id: string; packageId?: string; name: string; version: number | null; majorUpgrade: boolean }>;
  backgroundStackPackages?: Array<{ id: string; packageId?: string; name: string; version: number | null; majorUpgrade: boolean }>;
  versionSpectrum?: {
    scenarioVersion: { id: string; version: number };
    ruleStack: Array<{ id: string; name: string; version: number | null; majorUpgrade: boolean }>;
    backgroundStack: Array<{ id: string; name: string; version: number | null; majorUpgrade: boolean }>;
  };
};

export type SeriesWork = {
  id: string;
  name: string;
  summary: string | null;
  publishLevel: PublishLevel;
  defaultEvolutionProfile: "card" | "overlay" | "full";
  mainlineNodeId: string | null;
  grants: PublishGrant[];
};

export type ContentPackageWork = {
  id: string;
  seriesId: string | null;
  kind: "rule" | "background";
  overlay: boolean;
  name: string;
  summary: string | null;
  versions: EntityVersion[];
};

export type ScenarioWork = {
  id: string;
  shareCode: string;
  seriesId: string | null;
  name: string;
  summary: string | null;
  publishLevel: PublishLevel;
  evolutionProfile: "card" | "overlay" | "full";
  versions: EntityVersion[];
  grants: PublishGrant[];
};

export type AuthorWorks = {
  series: SeriesWork[];
  contentPackages: ContentPackageWork[];
  scenarios: ScenarioWork[];
};

export type AuthorMemoryHit = {
  id: string;
  kind: string;
  snippet: string;
  source: {
    seriesId: string | null;
    tableId: string | null;
    seatId: string | null;
  };
  versionRef: string | null;
  entityRef: Record<string, unknown>;
};

export type AuthorMemorySearchResult = {
  seriesId: string;
  query: string;
  hits: AuthorMemoryHit[];
  truncated: boolean;
  degraded: boolean;
};

export type CanonNode = {
  id: string;
  parentId: string | null;
  title: string;
  summary: string | null;
  stateDelta: Record<string, unknown>;
  openable: boolean;
  anchoredStack: string[];
  accumulatedOverlays: string[];
};

export type CanonTree = {
  seriesId: string;
  mainlineNodeId: string | null;
  nodes: CanonNode[];
};

export type AchievementDefinition = {
  id: string;
  scopeType: "series" | "scenario";
  scopeId: string;
  name: string;
  conditionText: string;
  hidden: boolean;
};

export type WorkbenchTarget = {
  productType: ProductType;
  entityId: string;
};

export type EvolutionProposal = {
  id: string;
  tableId: string;
  seriesId: string;
  scenarioId: string | null;
  channel: "overlay" | "world";
  payload: {
    title: string;
    summary: string;
    materials?: Array<{ kind: string; name: string; description: string }>;
    stateDelta?: Record<string, unknown>;
  };
  status: "pending" | "adopted" | "downgraded" | "archived";
  adoptedResourceType: string | null;
  adoptedResourceId: string | null;
  decidedByAccountId: string | null;
  createdAt: string;
  decidedAt: string | null;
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

function jsonRequest<T>(path: string, method: "POST" | "DELETE", payload?: unknown): Promise<T> {
  return request<T>(path, {
    method,
    headers: payload === undefined ? undefined : { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
}

export async function works(): Promise<AuthorWorks> {
  return request<AuthorWorks>("/platform/api/author/works");
}

export async function memorySearch(
  seriesId: string,
  query: string,
  limit = 20,
): Promise<AuthorMemorySearchResult> {
  const search = new URLSearchParams({ query, limit: String(limit) });
  return request<AuthorMemorySearchResult>(
    `/platform/api/author/series/${encodeURIComponent(seriesId)}/memory-search?${search.toString()}`,
  );
}

export async function setPublishLevel(
  subjectKind: SubjectKind,
  subjectId: string,
  publishLevel: PublishLevel,
): Promise<void> {
  await jsonRequest(`/platform/api/author/${subjectKind}/${encodeURIComponent(subjectId)}/publish-level`, "POST", {
    publishLevel,
  });
}

export async function grantSubject(
  subjectKind: SubjectKind,
  subjectId: string,
  granteeType: "account" | "group",
  granteeId: string,
): Promise<void> {
  await jsonRequest(`/platform/api/author/${subjectKind}/${encodeURIComponent(subjectId)}/grants`, "POST", {
    granteeType,
    granteeId,
  });
}

export async function revokeSubject(
  subjectKind: SubjectKind,
  subjectId: string,
  grant: PublishGrant,
): Promise<void> {
  await jsonRequest(
    `/platform/api/author/${subjectKind}/${encodeURIComponent(subjectId)}/grants/${grant.granteeType}/${encodeURIComponent(grant.granteeId)}`,
    "DELETE",
  );
}

export async function importPackage(file: File): Promise<void> {
  const body = new FormData();
  body.set("file", file);
  await request("/platform/api/author/import", { method: "POST", body });
}

export async function openWorkbenchSession(target?: WorkbenchTarget): Promise<{ workbenchUrl: string }> {
  return jsonRequest("/platform/api/author/workbench-sessions", "POST", target);
}

export async function canonTree(seriesId: string): Promise<CanonTree> {
  return request<CanonTree>(`/platform/api/author/series/${encodeURIComponent(seriesId)}/canon-tree`);
}

export async function createCanonNode(
  seriesId: string,
  payload: { parentId: string | null; title: string; summary: string | null },
): Promise<void> {
  await jsonRequest(`/platform/api/author/series/${encodeURIComponent(seriesId)}/canon-nodes`, "POST", payload);
}

export async function setCanonOpenable(nodeId: string, openable: boolean): Promise<void> {
  await jsonRequest(`/platform/api/author/canon-nodes/${encodeURIComponent(nodeId)}/openable`, "POST", { openable });
}

export async function setMainline(seriesId: string, nodeId: string): Promise<void> {
  await jsonRequest(`/platform/api/author/series/${encodeURIComponent(seriesId)}/mainline`, "POST", { nodeId });
}

export async function deleteCanonNode(nodeId: string): Promise<void> {
  await jsonRequest(`/platform/api/author/canon-nodes/${encodeURIComponent(nodeId)}`, "DELETE");
}

export async function achievements(
  scopeType: "series" | "scenario",
  scopeId: string,
): Promise<AchievementDefinition[]> {
  const query = new URLSearchParams({ scopeType, scopeId });
  const result = await request<{ achievements: AchievementDefinition[] }>(
    `/platform/api/author/achievements?${query.toString()}`,
  );
  return result.achievements;
}

export async function createAchievement(payload: {
  scopeType: "series" | "scenario";
  scopeId: string;
  name: string;
  conditionText: string;
  hidden: boolean;
}): Promise<void> {
  await jsonRequest("/platform/api/author/achievements", "POST", payload);
}

export async function deleteAchievement(definitionId: string): Promise<void> {
  await jsonRequest(`/platform/api/author/achievements/${encodeURIComponent(definitionId)}`, "DELETE");
}

export async function setSeriesEvolutionProfile(
  seriesId: string,
  evolutionProfile: EvolutionProfile,
): Promise<void> {
  await jsonRequest(`/platform/api/author/series/${encodeURIComponent(seriesId)}/evolution-profile`, "POST", {
    evolutionProfile,
  });
}

export async function setScenarioEvolutionProfile(
  scenarioId: string,
  evolutionProfile: EvolutionProfile,
): Promise<void> {
  await jsonRequest(`/platform/api/author/scenarios/${encodeURIComponent(scenarioId)}/evolution-profile`, "POST", {
    evolutionProfile,
  });
}

export async function evolutionProposals(): Promise<EvolutionProposal[]> {
  const result = await request<{ proposals: EvolutionProposal[] }>(
    "/platform/api/author/proposals",
  );
  return result.proposals;
}

export async function adoptEvolutionProposal(proposalId: string): Promise<void> {
  await jsonRequest(
    `/platform/api/author/proposals/${encodeURIComponent(proposalId)}/adopt`,
    "POST",
  );
}

export async function downgradeEvolutionProposal(proposalId: string): Promise<void> {
  await jsonRequest(
    `/platform/api/author/proposals/${encodeURIComponent(proposalId)}/downgrade`,
    "POST",
  );
}

export async function archiveEvolutionProposal(proposalId: string): Promise<void> {
  await jsonRequest(
    `/platform/api/author/proposals/${encodeURIComponent(proposalId)}/archive`,
    "POST",
  );
}

export const platformAuthor = {
  works,
  memorySearch,
  setPublishLevel,
  grantSubject,
  revokeSubject,
  importPackage,
  openWorkbenchSession,
  canonTree,
  createCanonNode,
  setCanonOpenable,
  setMainline,
  deleteCanonNode,
  achievements,
  createAchievement,
  deleteAchievement,
  setSeriesEvolutionProfile,
  setScenarioEvolutionProfile,
  evolutionProposals,
  adoptEvolutionProposal,
  downgradeEvolutionProposal,
  archiveEvolutionProposal,
};
