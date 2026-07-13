import { PlatformAuthError } from "./platformAuth";

export type PublishLevel = "private" | "targeted" | "public";
export type SubjectKind = "series" | "scenarios";
export type ProductType = "scenario" | "background-package" | "rule-package";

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

export type WorkbenchTarget = {
  productType: ProductType;
  entityId: string;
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

export const platformAuthor = {
  works,
  setPublishLevel,
  grantSubject,
  revokeSubject,
  importPackage,
  openWorkbenchSession,
};
