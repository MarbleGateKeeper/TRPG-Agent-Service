import assert from "node:assert/strict";
import test from "node:test";

async function materialRemovalFlowModule() {
  try {
    return await import("./materialRemovalFlow.ts");
  } catch {
    return null;
  }
}

test("successful removal applies optimistic state and preserves success when refresh fails", async () => {
  const module = await materialRemovalFlowModule();
  assert.equal(typeof module?.executeMaterialRemovalFlow, "function");

  const refreshError = new Error("preview refresh failed");
  const events = [];
  const errors = [];

  await module.executeMaterialRemovalFlow("material-1", {
    deleteMaterial: async (materialId) => {
      events.push("delete:" + materialId);
    },
    applyRemoval: (materialId) => {
      events.push("apply:" + materialId);
    },
    refreshPreview: async () => {
      events.push("refresh");
      throw refreshError;
    },
    recordError: (error) => errors.push(error),
  });

  assert.deepEqual(events, ["delete:material-1", "apply:material-1", "refresh"]);
  assert.deepEqual(errors, [refreshError]);
});

test("failed removal rejects without applying state or refreshing", async () => {
  const module = await materialRemovalFlowModule();
  assert.equal(typeof module?.executeMaterialRemovalFlow, "function");

  const mutationError = new Error("delete failed");
  const applied = [];
  const errors = [];
  let refreshCount = 0;

  await assert.rejects(
    module.executeMaterialRemovalFlow("material-1", {
      deleteMaterial: async () => {
        throw mutationError;
      },
      applyRemoval: (materialId) => applied.push(materialId),
      refreshPreview: async () => {
        refreshCount += 1;
      },
      recordError: (error) => errors.push(error),
    }),
    mutationError,
  );

  assert.deepEqual(applied, []);
  assert.equal(refreshCount, 0);
  assert.deepEqual(errors, [mutationError]);
});
