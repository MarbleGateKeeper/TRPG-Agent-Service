import assert from "node:assert/strict";
import test from "node:test";

async function readinessCacheModule() {
  try {
    return await import("./readinessCache.ts");
  } catch {
    return null;
  }
}

test("preview generation invalidation forces a fresh request for another product", async () => {
  const module = await readinessCacheModule();
  assert.equal(typeof module?.ReadinessCache, "function");

  const calls = [];
  const cache = new module.ReadinessCache(async (productType) => {
    calls.push(productType);
    return readiness(productType, `request-${calls.length}`);
  });

  assert.equal((await cache.read("rule-package")).marker, "request-1");
  cache.replacePreview(readiness("scenario", "preview-a"));
  assert.equal((await cache.read("rule-package")).marker, "request-2");
  assert.deepEqual(calls, ["rule-package", "rule-package"]);
});

test("an old generation response cannot overwrite the new readiness cache", async () => {
  const module = await readinessCacheModule();
  assert.equal(typeof module?.ReadinessCache, "function");

  const requests = [];
  const cache = new module.ReadinessCache((productType) => new Promise((resolve) => {
    requests.push({ productType, resolve });
  }));

  const oldRequest = cache.read("rule-package", { fresh: true });
  cache.replacePreview(readiness("scenario", "preview-a"));
  const newRequest = cache.read("rule-package", { fresh: true });

  requests[1].resolve(readiness("rule-package", "new-generation"));
  assert.equal((await newRequest).marker, "new-generation");
  requests[0].resolve(readiness("rule-package", "old-generation"));
  assert.equal((await oldRequest).marker, "old-generation");

  assert.equal((await cache.read("rule-package")).marker, "new-generation");
  assert.equal(requests.length, 2);
});

function readiness(productType, marker) {
  return {
    ready: true,
    productType,
    blockers: [],
    counts: {},
    materials: {},
    marker,
  };
}
