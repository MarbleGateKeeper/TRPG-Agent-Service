export interface HeaderPillState {
  label: "decisions" | "ready" | "checks";
  count: number;
  tone: "attention" | "ready" | "checks";
  target: "decisions" | "seal";
}

export function headerPill(decisions: number, blockers: number, ready: boolean): HeaderPillState {
  if (decisions > 0) {
    return { label: "decisions", count: decisions, tone: "attention", target: "decisions" };
  }
  if (ready) {
    return { label: "ready", count: 0, tone: "ready", target: "seal" };
  }
  return { label: "checks", count: blockers, tone: "checks", target: "seal" };
}
