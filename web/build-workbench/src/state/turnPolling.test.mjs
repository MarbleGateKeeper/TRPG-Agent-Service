import assert from "node:assert/strict";
import test from "node:test";
import {
  applyPollFailure,
  applyPollSuccess,
  startPolling,
} from "./turnPolling.ts";

test("startPolling creates a running turn state", () => {
  assert.deepEqual(startPolling("web_1"), {
    turn: { turnId: "web_1", status: "running", steps: [] },
    consecutiveErrors: 0,
    unstable: false,
    done: false,
  });
});

test("applyPollSuccess marks terminal turn states as done", () => {
  const running = startPolling("web_1");

  for (const status of ["completed", "failed", "interrupted"]) {
    assert.equal(
      applyPollSuccess(running, { turnId: "web_1", status, steps: [] }).done,
      true,
      `${status} should stop polling`,
    );
  }
});

test("applyPollSuccess keeps running turns active and resets failures", () => {
  const failedState = applyPollFailure(applyPollFailure(startPolling("web_1")));

  assert.deepEqual(applyPollSuccess(failedState, { turnId: "web_1", status: "running", steps: [] }), {
    turn: { turnId: "web_1", status: "running", steps: [] },
    consecutiveErrors: 0,
    unstable: false,
    done: false,
  });
});

test("applyPollFailure marks unstable after five consecutive errors", () => {
  let state = startPolling("web_1");

  for (let index = 0; index < 4; index += 1) {
    state = applyPollFailure(state);
    assert.equal(state.unstable, false);
  }

  state = applyPollFailure(state);
  assert.equal(state.consecutiveErrors, 5);
  assert.equal(state.unstable, true);
  assert.equal(state.done, false);
});
