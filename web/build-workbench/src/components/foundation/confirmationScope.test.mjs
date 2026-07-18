import assert from "node:assert/strict";
import test from "node:test";

async function confirmationScopeModule() {
  try {
    return await import("./confirmationScope.ts");
  } catch {
    return null;
  }
}

test("route scope changes cancel only pending confirmations", async () => {
  const module = await confirmationScopeModule();
  assert.equal(typeof module?.shouldCancelPendingConfirmation, "function");

  assert.equal(module.shouldCancelPendingConfirmation("route-a", "route-a", true), false);
  assert.equal(module.shouldCancelPendingConfirmation("route-a", "route-b", false), false);
  assert.equal(module.shouldCancelPendingConfirmation("route-a", "route-b", true), true);
});
