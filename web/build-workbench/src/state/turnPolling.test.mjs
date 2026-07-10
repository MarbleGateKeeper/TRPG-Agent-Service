import assert from "node:assert/strict";
import test from "node:test";
import {
  applyPollFailure,
  applyPollSuccess,
  startPolling,
} from "./turnPolling.ts";

test("startPolling creates a running root-task state", () => {
  assert.deepEqual(startPolling("task_1"), {
    task: { rootTurnId: "task_1", status: "running", steps: [], recentCompleted: [] },
    consecutiveErrors: 0,
    unstable: false,
    done: false,
  });
});

test("applyPollSuccess stops for every terminal task status", () => {
  let running = startPolling("task_1");
  for (let index = 0; index < 10; index += 1) {
    running = applyPollSuccess(running, {
      rootTurnId: "task_1",
      status: "running",
      steps: [],
      recentCompleted: [],
    });
    assert.equal(running.done, false);
  }

  for (const status of ["waiting-author", "completed", "paused", "stalled", "failed", "interrupted"]) {
    assert.equal(
      applyPollSuccess(running, { rootTurnId: "task_1", status, steps: [], recentCompleted: [] }).done,
      true,
      `${status} should stop polling`,
    );
  }
});

test("applyPollSuccess keeps running and pausing tasks active and resets failures", () => {
  const failedState = applyPollFailure(applyPollFailure(startPolling("task_1")));

  for (const status of ["running", "pausing"]) {
    assert.deepEqual(
      applyPollSuccess(failedState, { rootTurnId: "task_1", status, steps: [], recentCompleted: [] }),
      {
        task: { rootTurnId: "task_1", status, steps: [], recentCompleted: [] },
        consecutiveErrors: 0,
        unstable: false,
        done: false,
      },
    );
  }
});

test("applyPollFailure marks unstable after five consecutive errors", () => {
  let state = startPolling("task_1");

  for (let index = 0; index < 4; index += 1) {
    state = applyPollFailure(state);
    assert.equal(state.unstable, false);
  }

  state = applyPollFailure(state);
  assert.equal(state.consecutiveErrors, 5);
  assert.equal(state.unstable, true);
  assert.equal(state.done, false);
});
