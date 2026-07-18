import assert from "node:assert/strict";
import test from "node:test";

async function sealFlowModule() {
  try {
    return await import("./sealFlow.ts");
  } catch {
    return null;
  }
}

test("successful seal preserves row-native result when fallback refresh fails", async () => {
  const module = await sealFlowModule();
  assert.equal(typeof module?.executeSealFlow, "function");

  const refreshError = new Error("preview refresh failed");
  const errors = [];
  const result = {
    ok: true,
    artifactIds: ["artifact_1"],
    rowNative: {
      status: "failed",
      entityId: null,
      versionId: null,
      reason: "materialization_error",
    },
  };

  const actual = await module.executeSealFlow("scenario", {
    postSeal: async () => result,
    applyPreview: () => assert.fail("missing response preview must not be applied"),
    refreshPreview: async () => {
      throw refreshError;
    },
    recordError: (error) => errors.push(error),
  });

  assert.equal(actual, result);
  assert.deepEqual(errors, [refreshError]);
});

test("seal POST failure records the error and still rejects", async () => {
  const module = await sealFlowModule();
  assert.equal(typeof module?.executeSealFlow, "function");

  const postError = new Error("seal post failed");
  const errors = [];
  await assert.rejects(
    module.executeSealFlow("scenario", {
      postSeal: async () => {
        throw postError;
      },
      applyPreview: () => undefined,
      refreshPreview: async () => undefined,
      recordError: (error) => errors.push(error),
    }),
    postError,
  );
  assert.deepEqual(errors, [postError]);
});

test("seal response preview is applied without a fallback refresh", async () => {
  const module = await sealFlowModule();
  assert.equal(typeof module?.executeSealFlow, "function");

  const preview = { readiness: { productType: "scenario" } };
  const result = { ok: true, preview };
  const applied = [];
  let refreshCount = 0;
  const actual = await module.executeSealFlow("scenario", {
    postSeal: async () => result,
    applyPreview: (nextPreview) => applied.push(nextPreview),
    refreshPreview: async () => {
      refreshCount += 1;
    },
    recordError: assert.fail,
  });

  assert.equal(actual, result);
  assert.deepEqual(applied, [preview]);
  assert.equal(refreshCount, 0);
});
