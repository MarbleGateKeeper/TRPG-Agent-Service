import type { TurnView } from "../types";

export interface PollingState {
  turn: TurnView | null;
  consecutiveErrors: number;
  unstable: boolean;
  done: boolean;
}

export const idlePolling: PollingState = { turn: null, consecutiveErrors: 0, unstable: false, done: true };

export function startPolling(turnId: string): PollingState {
  return { turn: { turnId, status: "running", steps: [] }, consecutiveErrors: 0, unstable: false, done: false };
}

export function applyPollSuccess(state: PollingState, turn: TurnView): PollingState {
  const done = turn.status !== "running";
  return { turn, consecutiveErrors: 0, unstable: false, done };
}

export function applyPollFailure(state: PollingState): PollingState {
  const consecutiveErrors = state.consecutiveErrors + 1;
  return { ...state, consecutiveErrors, unstable: consecutiveErrors >= 5, done: false };
}
