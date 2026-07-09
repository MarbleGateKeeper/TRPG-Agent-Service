import type {
  DecisionAgendaItem,
  DecisionAgendaProjection,
  DecisionAgendaStatus,
  ProductType,
} from "../../types";

export type RoadmapBadgeKey =
  | "open"
  | "proposed"
  | "decided"
  | "deferred"
  | "not-applicable"
  | "upcoming";

export interface RoadmapItemView {
  kind: string;
  title: string;
  status: DecisionAgendaStatus;
  badgeKey: RoadmapBadgeKey;
  summary?: string;
}

export interface RoadmapStageView {
  key: string;
  title: string;
  state: "done" | "current" | "todo";
  items: RoadmapItemView[];
}

export interface RoadmapView {
  productType: ProductType;
  progress: {
    decided: number;
    visible: number;
  };
  stages: RoadmapStageView[];
}

const BADGE_KEYS = new Set<RoadmapBadgeKey>([
  "open",
  "proposed",
  "decided",
  "deferred",
  "not-applicable",
  "upcoming",
]);

const HANDLED_STATUSES = new Set(["decided", "deferred", "not-applicable"]);

export function roadmapFromAgenda(projection?: DecisionAgendaProjection | null): RoadmapView | null {
  if (!projection || !Array.isArray(projection.stages)) {
    return null;
  }
  let currentAssigned = false;
  const stages = projection.stages.map((stage): RoadmapStageView => {
    const items = Array.isArray(stage.items) ? stage.items.map(roadmapItem) : [];
    const actionableItems = items.filter((item) => item.status !== "upcoming");
    const hasOpenItem = items.some((item) => item.status === "open" || item.status === "proposed");
    const state =
      actionableItems.length > 0 && actionableItems.every((item) => HANDLED_STATUSES.has(item.status))
        ? "done"
        : !currentAssigned && hasOpenItem
          ? "current"
          : "todo";
    if (state === "current") {
      currentAssigned = true;
    }
    return {
      key: stage.stage,
      title: stage.title,
      state,
      items,
    };
  });
  return {
    productType: projection.productType,
    progress: {
      decided: Number(projection.progress?.decided ?? 0),
      visible: Number(projection.progress?.visible ?? 0),
    },
    stages,
  };
}

function roadmapItem(item: DecisionAgendaItem): RoadmapItemView {
  const status = item.status ?? "open";
  return {
    kind: item.kind,
    title: item.title || item.kind,
    status,
    badgeKey: badgeKey(status),
    summary: typeof item.summary === "string" && item.summary.trim() ? item.summary : undefined,
  };
}

function badgeKey(status: string): RoadmapBadgeKey {
  return BADGE_KEYS.has(status as RoadmapBadgeKey) ? (status as RoadmapBadgeKey) : "open";
}
