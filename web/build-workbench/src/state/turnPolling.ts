import type { TaskView } from "../types";

export interface PollingState {
  task: TaskView | null;
  consecutiveErrors: number;
  unstable: boolean;
  done: boolean;
}

export const idlePolling: PollingState = { task: null, consecutiveErrors: 0, unstable: false, done: true };

export function startPolling(rootTurnId: string): PollingState {
  return {
    task: { rootTurnId, status: "running", steps: [], recentCompleted: [] },
    consecutiveErrors: 0,
    unstable: false,
    done: false,
  };
}

export function applyPollSuccess(state: PollingState, task: TaskView): PollingState {
  const done = task.status !== "running" && task.status !== "pausing";
  return { task, consecutiveErrors: 0, unstable: false, done };
}

export function applyPollFailure(state: PollingState): PollingState {
  const consecutiveErrors = state.consecutiveErrors + 1;
  return { ...state, consecutiveErrors, unstable: consecutiveErrors >= 5, done: false };
}
