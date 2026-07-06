import assert from "node:assert/strict";
import test from "node:test";
import { attachWorkbenchMaterialToMessage } from "./materials.ts";

test("attachWorkbenchMaterialToMessage posts to the material attach endpoint", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];

  globalThis.fetch = async (input, init = {}) => {
    calls.push({ url: String(input), init });
    return new Response(
      JSON.stringify({
        ok: true,
        materialId: "mat_123",
        attachedMaterialIds: ["mat_123"],
      }),
      {
        status: 200,
        headers: { "Content-Type": "application/json" },
      },
    );
  };

  try {
    const result = await attachWorkbenchMaterialToMessage("mat_123");

    assert.deepEqual(result.attachedMaterialIds, ["mat_123"]);
    assert.equal(calls[0].url, "/build-workbench/api/materials/mat_123/attach-to-message");
    assert.equal(calls[0].init.method, "POST");
  } finally {
    globalThis.fetch = originalFetch;
  }
});
