import assert from "node:assert/strict";
import test from "node:test";

function task(overrides = {}) {
  const steps = Array.from({ length: 7 }, (_, index) => ({
    id: `step_${index + 1}`,
    kind: "tool",
    label: `完成项 ${index + 1}`,
    executionStatus: "completed",
    outcome: "passed",
    at: `2026-07-10T10:01:${String(index).padStart(2, "0")}Z`,
  }));
  return {
    rootTurnId: "task_1",
    status: "running",
    steps,
    currentAction: "正在补齐玩家入口",
    startedAt: "2026-07-10T10:00:00Z",
    lastProgressAt: "2026-07-10T10:01:45Z",
    recentCompleted: steps,
    outcomeSummary: "校验完成，发现 17 项待修复",
    validationChange: {
      passed: false,
      errorCount: 17,
      warningCount: 2,
      added: 3,
      resolved: 2,
      unchanged: 12,
    },
    ...overrides,
  };
}

test("task progress model exposes current work, ages, recent completions, and pause state", async () => {
  const { taskProgressModel } = await import("./taskProgressModel.ts");
  const model = taskProgressModel(task(), Date.parse("2026-07-10T10:02:00Z"));

  assert.equal(model.currentAction, "正在补齐玩家入口");
  assert.equal(model.elapsedSeconds, 120);
  assert.equal(model.lastProgressSeconds, 15);
  assert.equal(model.outcomeText, "校验完成，发现 17 项待修复");
  assert.equal(model.validationChangeText, "新增 3 · 已解决 2 · 未变化 12");
  assert.deepEqual(model.recentCompleted.map((step) => step.id), ["step_3", "step_4", "step_5", "step_6", "step_7"]);
  assert.equal(model.statusText, "任务进行中");
  assert.equal(model.canPause, true);
  assert.equal(model.pausePending, false);
});

test("task progress model maps every terminal and pausing status", async () => {
  const { taskProgressModel } = await import("./taskProgressModel.ts");
  const cases = [
    ["pausing", "正在安全暂停", false, true],
    ["paused", "任务已暂停", false, false],
    ["waiting-author", "需要你的回答", false, false],
    ["stalled", "任务已停止：没有新的有效进展", false, false],
    ["failed", "任务处理失败", false, false],
    ["interrupted", "任务因服务中断而停止", false, false],
    ["completed", "任务已完成", false, false],
  ];

  for (const [status, statusText, canPause, pausePending] of cases) {
    const model = taskProgressModel(task({ status }), Date.parse("2026-07-10T10:02:00Z"));
    assert.equal(model.statusText, statusText, status);
    assert.equal(model.canPause, canPause, status);
    assert.equal(model.pausePending, pausePending, status);
  }
});

test("task progress model tolerates missing or invalid timestamps", async () => {
  const { taskProgressModel } = await import("./taskProgressModel.ts");
  const model = taskProgressModel(
    task({ startedAt: "not-a-date", lastProgressAt: undefined }),
    Date.parse("2026-07-10T10:02:00Z"),
  );

  assert.equal(model.elapsedSeconds, 0);
  assert.equal(model.lastProgressSeconds, null);
});

test("work-log presentation separates execution failure from business findings", async () => {
  const { workLogPresentation } = await import("./taskProgressModel.ts");

  assert.deepEqual(
    workLogPresentation({
      id: "validation",
      kind: "tool",
      label: "校验草稿",
      executionStatus: "completed",
      outcome: "needs-work",
      detail: "校验完成，发现 17 项待修复",
    }),
    {
      prefix: "✓",
      className: "work-log-step is-needs-work",
      detail: "校验完成，发现 17 项待修复",
    },
  );

  assert.deepEqual(
    workLogPresentation({
      id: "failed",
      kind: "tool",
      label: "保存草稿",
      executionStatus: "failed",
      detail: "持久化失败",
    }),
    {
      prefix: "✕",
      className: "work-log-step is-failed",
      detail: "持久化失败",
    },
  );

  assert.equal(workLogPresentation({ id: "running", kind: "model-call", label: "分析中", executionStatus: "running" }).prefix, "•");
  assert.equal(workLogPresentation({ id: "blocked", kind: "tool", label: "封包", executionStatus: "completed", outcome: "blocked" }).prefix, "✓");
});
