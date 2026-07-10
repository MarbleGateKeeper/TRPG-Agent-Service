import type { TaskStatus, TaskView, TurnStep } from "../../types.ts";

export interface TaskProgressModel {
  currentAction: string;
  elapsedSeconds: number;
  lastProgressSeconds: number | null;
  heartbeatSeconds: number | null;
  outcomeText: string;
  validationChangeText: string;
  recentCompleted: TurnStep[];
  statusText: string;
  canPause: boolean;
  pausePending: boolean;
}

export interface WorkLogPresentation {
  prefix: "•" | "✓" | "✕";
  className: string;
  detail?: string;
}

const STATUS_TEXT: Record<TaskStatus, string> = {
  running: "任务进行中",
  pausing: "正在安全暂停",
  paused: "任务已暂停",
  "waiting-author": "需要你的回答",
  stalled: "任务已停止：没有新的有效进展",
  failed: "任务处理失败",
  interrupted: "任务因服务中断而停止",
  completed: "任务已完成",
};

export function taskProgressModel(task: TaskView, now: number): TaskProgressModel {
  return {
    currentAction: task.currentAction || STATUS_TEXT[task.status],
    elapsedSeconds: ageSeconds(task.startedAt, now) ?? 0,
    lastProgressSeconds: ageSeconds(task.lastProgressAt, now),
    heartbeatSeconds: ageSeconds(task.heartbeatAt, now),
    outcomeText: task.outcomeSummary || task.error?.authorMessage || "",
    validationChangeText: task.validationChange
      ? `新增 ${task.validationChange.added} · 已解决 ${task.validationChange.resolved} · 未变化 ${task.validationChange.unchanged}`
      : "",
    recentCompleted: task.recentCompleted.filter((step) => step.executionStatus === "completed").slice(-5),
    statusText: STATUS_TEXT[task.status],
    canPause: task.status === "running",
    pausePending: task.status === "pausing",
  };
}

export function workLogPresentation(step: TurnStep): WorkLogPresentation {
  if (step.executionStatus === "failed") {
    return { prefix: "✕", className: "work-log-step is-failed", detail: step.detail };
  }
  if (step.executionStatus === "running") {
    return { prefix: "•", className: "work-log-step is-running", detail: step.detail };
  }
  if (step.outcome === "needs-work") {
    return { prefix: "✓", className: "work-log-step is-needs-work", detail: step.detail };
  }
  if (step.outcome === "blocked") {
    return { prefix: "✓", className: "work-log-step is-blocked", detail: step.detail };
  }
  return { prefix: "✓", className: "work-log-step is-done", detail: step.detail };
}

function ageSeconds(value: string | undefined, now: number): number | null {
  if (!value) {
    return null;
  }
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) {
    return null;
  }
  return Math.max(0, Math.round((now - timestamp) / 1000));
}
