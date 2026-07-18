export type PlatformPage =
  | "account"
  | "works"
  | "release-confirmation"
  | "tables"
  | "table-record"
  | "series"
  | "series-manage"
  | "cards"
  | "card-detail"
  | "record"
  | "author-records";

export type AppRoute =
  | { kind: "home" }
  | { kind: "workbench"; sessionId: string }
  | { kind: "platform"; page: "account" }
  | { kind: "platform"; page: "works" }
  | {
      kind: "platform";
      page: "release-confirmation";
      productType: "scenario" | "background-package" | "rule-package";
      entityId: string;
      versionId: string;
    }
  | { kind: "platform"; page: "tables"; tableId: string | null }
  | { kind: "platform"; page: "table-record"; tableId: string }
  | { kind: "platform"; page: "series"; seriesId: string }
  | { kind: "platform"; page: "series-manage"; seriesId: string }
  | { kind: "platform"; page: "cards" }
  | { kind: "platform"; page: "card-detail"; cardId: string }
  | { kind: "platform"; page: "record" }
  | { kind: "platform"; page: "author-records"; scenarioId: string };

const creatorPages = new Set<PlatformPage>(["works", "series-manage", "release-confirmation"]);

const releaseProductTypes = new Set(["scenario", "background-package", "rule-package"]);

function decodedSegment(segment: string | undefined): string | null {
  if (!segment) {
    return null;
  }
  try {
    return decodeURIComponent(segment) || null;
  } catch {
    return null;
  }
}

export function parseAppRoute(pathname: string): AppRoute {
  if (pathname === "/") {
    return { kind: "home" };
  }

  const segments = pathname.split("/");
  if (segments[1] === "platform") {
    if (segments.length === 2 || (segments.length === 3 && segments[2] === "")) {
      return { kind: "platform", page: "account" };
    }
    if (segments.length === 3) {
      if (segments[2] === "works") return { kind: "platform", page: "works" };
      if (segments[2] === "tables") return { kind: "platform", page: "tables", tableId: null };
      if (segments[2] === "cards") return { kind: "platform", page: "cards" };
      if (segments[2] === "record") return { kind: "platform", page: "record" };
    }
    if (segments.length === 4 && segments[2] === "cards") {
      const cardId = decodedSegment(segments[3]);
      if (cardId !== null) return { kind: "platform", page: "card-detail", cardId };
    }
    if (segments.length === 4 && segments[2] === "tables") {
      const tableId = decodedSegment(segments[3]);
      if (tableId !== null) return { kind: "platform", page: "tables", tableId };
    }
    if (segments.length === 5 && segments[2] === "tables" && segments[4] === "record") {
      const tableId = decodedSegment(segments[3]);
      if (tableId !== null) return { kind: "platform", page: "table-record", tableId };
    }
    if (segments.length === 4 && segments[2] === "series") {
      const seriesId = decodedSegment(segments[3]);
      if (seriesId !== null) return { kind: "platform", page: "series", seriesId };
    }
    if (segments.length === 5 && segments[2] === "series" && segments[4] === "manage") {
      const seriesId = decodedSegment(segments[3]);
      if (seriesId !== null) return { kind: "platform", page: "series-manage", seriesId };
    }
    if (
      segments.length === 7
      && segments[2] === "author"
      && segments[3] === "releases"
      && releaseProductTypes.has(segments[4])
    ) {
      const entityId = decodedSegment(segments[5]);
      const versionId = decodedSegment(segments[6]);
      if (entityId !== null && versionId !== null) {
        return {
          kind: "platform",
          page: "release-confirmation",
          productType: segments[4] as "scenario" | "background-package" | "rule-package",
          entityId,
          versionId,
        };
      }
    }
    if (
      segments.length === 6
      && segments[2] === "author"
      && segments[3] === "scenarios"
      && segments[5] === "records"
    ) {
      const scenarioId = decodedSegment(segments[4]);
      if (scenarioId !== null) return { kind: "platform", page: "author-records", scenarioId };
    }
    return { kind: "platform", page: "account" };
  }

  if (segments.length === 3 && segments[1] === "build-workbench") {
    const sessionId = decodedSegment(segments[2]);
    if (sessionId !== null && sessionId !== "api" && sessionId !== "assets") {
      return { kind: "workbench", sessionId };
    }
  }

  return { kind: "home" };
}

export function canAccessPlatformPage(page: PlatformPage, canCreate: boolean): boolean {
  return canCreate || !creatorPages.has(page);
}

export function routeInstanceKey(route: AppRoute): string {
  if (route.kind === "home") return "home";
  if (route.kind === "workbench") {
    return `workbench:${encodeURIComponent(route.sessionId)}`;
  }

  switch (route.page) {
    case "tables":
      return route.tableId === null
        ? "platform:tables:list"
        : `platform:tables:id:${encodeURIComponent(route.tableId)}`;
    case "table-record":
      return `platform:table-record:${encodeURIComponent(route.tableId)}`;
    case "series":
      return `platform:series:${encodeURIComponent(route.seriesId)}`;
    case "series-manage":
      return `platform:series-manage:${encodeURIComponent(route.seriesId)}`;
    case "author-records":
      return `platform:author-records:${encodeURIComponent(route.scenarioId)}`;
    case "card-detail":
      return `platform:card-detail:${encodeURIComponent(route.cardId)}`;
    case "release-confirmation":
      return `platform:release-confirmation:${encodeURIComponent(route.productType)}:${encodeURIComponent(route.entityId)}:${encodeURIComponent(route.versionId)}`;
    default:
      return `platform:${route.page}`;
  }
}
