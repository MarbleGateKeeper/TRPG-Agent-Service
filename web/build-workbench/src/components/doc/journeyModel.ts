export interface JourneyStep {
  key: string;
  label: string;
  state: "done" | "current" | "todo";
}

export interface JourneyView {
  steps: JourneyStep[];
  extraMilestones: number;
}

export const JOURNEY_MILESTONES: Array<{ key: string; label: string }> = [
  { key: "scope-budget", label: "规模与预算" },
  { key: "skeleton", label: "骨架方向" },
  { key: "timeline", label: "默认时间线" },
  { key: "beats-details", label: "节拍与细节" },
  { key: "player-packaging", label: "玩家面封装" },
];

export function journeyFromLedgers(ledgers: Record<string, unknown> | undefined): JourneyView {
  const ledger = (ledgers?.confirmationLedger ?? {}) as { milestones?: unknown };
  const milestones =
    ledger.milestones && typeof ledger.milestones === "object" && !Array.isArray(ledger.milestones)
      ? (ledger.milestones as Record<string, unknown>)
      : {};
  const doneKeys = new Set(Object.keys(milestones));
  let currentAssigned = false;
  const steps = JOURNEY_MILESTONES.map(({ key, label }): JourneyStep => {
    if (doneKeys.has(key)) {
      return { key, label, state: "done" };
    }
    if (!currentAssigned) {
      currentAssigned = true;
      return { key, label, state: "current" };
    }
    return { key, label, state: "todo" };
  });
  const extraMilestones = [...doneKeys].filter(
    (key) => !JOURNEY_MILESTONES.some((milestone) => milestone.key === key),
  ).length;
  return { steps, extraMilestones };
}
