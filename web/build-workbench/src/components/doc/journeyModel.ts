export interface JourneyStep {
  key: string;
  label: string;
  shortLabel: string;
  state: "done" | "current" | "todo";
}

export interface JourneyView {
  steps: JourneyStep[];
  extraMilestones: number;
}

export const JOURNEY_MILESTONES: Array<{ key: string; label: string; shortLabel: string }> = [
  { key: "scope-budget", label: "规模与预算", shortLabel: "规模" },
  { key: "skeleton", label: "骨架方向", shortLabel: "骨架" },
  { key: "timeline", label: "默认时间线", shortLabel: "时间线" },
  { key: "beats-details", label: "节拍与细节", shortLabel: "节拍" },
  { key: "player-packaging", label: "玩家面封装", shortLabel: "封装" },
];

export function journeyFromLedgers(ledgers: Record<string, unknown> | undefined): JourneyView {
  const ledger = (ledgers?.confirmationLedger ?? {}) as { milestones?: unknown };
  const milestones =
    ledger.milestones && typeof ledger.milestones === "object" && !Array.isArray(ledger.milestones)
      ? (ledger.milestones as Record<string, unknown>)
      : {};
  const doneKeys = new Set(Object.keys(milestones));
  let currentAssigned = false;
  const steps = JOURNEY_MILESTONES.map(({ key, label, shortLabel }): JourneyStep => {
    if (doneKeys.has(key)) {
      return { key, label, shortLabel, state: "done" };
    }
    if (!currentAssigned) {
      currentAssigned = true;
      return { key, label, shortLabel, state: "current" };
    }
    return { key, label, shortLabel, state: "todo" };
  });
  const extraMilestones = [...doneKeys].filter(
    (key) => !JOURNEY_MILESTONES.some((milestone) => milestone.key === key),
  ).length;
  return { steps, extraMilestones };
}
