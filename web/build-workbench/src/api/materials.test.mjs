import assert from "node:assert/strict";
import test from "node:test";
import {
  attachWorkbenchMaterialToMessage,
  normalizeMaterialUrl,
  registerWorkbenchUrlMaterial,
} from "./materials.ts";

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

test("normalizeMaterialUrl trims, adds https, and rejects non-http urls", () => {
  assert.equal(normalizeMaterialUrl(" example.test/source "), "https://example.test/source");
  assert.equal(normalizeMaterialUrl("https://example.test/source"), "https://example.test/source");
  assert.equal(normalizeMaterialUrl("ftp://example.test/source"), null);
  assert.equal(normalizeMaterialUrl(""), null);
});

test("registerWorkbenchUrlMaterial posts normalized URL material payload", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];

  globalThis.fetch = async (input, init = {}) => {
    calls.push({ url: String(input), init });
    return new Response(
      JSON.stringify({
        material: {
          id: "mat_url",
          kind: "url",
          title: "example.test/source",
          url: "https://example.test/source",
          status: "stored",
        },
      }),
      {
        status: 200,
        headers: { "Content-Type": "application/json" },
      },
    );
  };

  try {
    const result = await registerWorkbenchUrlMaterial("example.test/source");

    assert.equal(result.material.url, "https://example.test/source");
    assert.equal(calls[0].url, "/build-workbench/api/materials/register-url");
    assert.equal(calls[0].init.method, "POST");
    assert.deepEqual(JSON.parse(calls[0].init.body), { url: "https://example.test/source" });
  } finally {
    globalThis.fetch = originalFetch;
  }
});
