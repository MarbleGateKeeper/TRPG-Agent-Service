import assert from "node:assert/strict";
import test from "node:test";

import {
  createDocumentNodeClient,
  fetchDocumentCatalog,
  searchDocumentNodes,
} from "./documents.ts";

const nodeA = {
  id: "node-a",
  title: "Premise",
  nodeKind: "section",
  renderer: "generic",
  payload: { premise: "The gate opens." },
  anchor: {
    productType: "scenario",
    sourceKind: "draft-content",
    sourceKey: "scenario:active-draft",
    jsonPointer: "/premise",
    revision: { sourceRecordId: "draft-1", draftVersion: 1, contentHash: "a".repeat(64) },
  },
  referenceIds: [],
  capabilities: { discuss: true, requestChange: true, directPatch: true },
  etag: "a".repeat(64),
};

const nodeB = {
  ...nodeA,
  id: "node-b",
  title: "Arc",
  payload: { arc: "The storm closes in." },
  etag: "b".repeat(64),
  anchor: {
    ...nodeA.anchor,
    jsonPointer: "/arc",
    revision: { ...nodeA.anchor.revision, contentHash: "b".repeat(64) },
  },
};

test("document catalog and search use bounded document endpoints", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url) => {
    calls.push(String(url));
    if (String(url).includes("/search")) {
      return jsonResponse({ results: [{ nodeId: "node-a", title: "Premise" }], nextCursor: "50" });
    }
    return jsonResponse({ products: [], attentionCount: 2, reviewCounts: { unshown: 4 } });
  };

  try {
    const catalog = await fetchDocumentCatalog();
    const search = await searchDocumentNodes("rule-package", "risk die", "25");

    assert.equal(catalog.attentionCount, 2);
    assert.equal(search.nextCursor, "50");
    assert.deepEqual(calls, [
      "/build-workbench/api/documents",
      "/build-workbench/api/documents/rule-package/search?q=risk+die&cursor=25",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("document node client returns cached data on 304 and sends the quoted ETag", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  let requestCount = 0;
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), headers: new Headers(init.headers) });
    requestCount += 1;
    if (requestCount === 1) {
      return jsonResponse(nodeA, { ETag: `"${nodeA.etag}"` });
    }
    return new Response(null, { status: 304, headers: { ETag: `"${nodeA.etag}"` } });
  };

  try {
    const client = createDocumentNodeClient();
    assert.deepEqual(await client.read("scenario", "node-a"), nodeA);
    assert.deepEqual(await client.read("scenario", "node-a"), nodeA);
    assert.equal(calls[0].headers.get("If-None-Match"), null);
    assert.equal(calls[1].headers.get("If-None-Match"), `"${nodeA.etag}"`);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("a failed node refresh leaves unrelated cached nodes available", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  const counts = new Map();
  globalThis.fetch = async (url, init = {}) => {
    const text = String(url);
    calls.push({ url: text, headers: new Headers(init.headers) });
    const count = (counts.get(text) ?? 0) + 1;
    counts.set(text, count);
    if (text.endsWith("/node-a")) {
      return count === 1
        ? jsonResponse(nodeA, { ETag: `"${nodeA.etag}"` })
        : jsonResponse({ detail: "temporary" }, {}, 503);
    }
    return count === 1
      ? jsonResponse(nodeB, { ETag: `"${nodeB.etag}"` })
      : new Response(null, { status: 304, headers: { ETag: `"${nodeB.etag}"` } });
  };

  try {
    const client = createDocumentNodeClient();
    await client.read("scenario", "node-a");
    await client.read("scenario", "node-b");
    await assert.rejects(client.read("scenario", "node-a"));
    assert.deepEqual(await client.read("scenario", "node-b"), nodeB);
    assert.equal(calls.at(-1).headers.get("If-None-Match"), `"${nodeB.etag}"`);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

function jsonResponse(value, headers = {}, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}


test("isMissingDocumentNode detects stale-node 404s", async () => {
  const { isMissingDocumentNode } = await import("./documents.ts");
  const { ApiRequestError } = await import("./client.ts");

  const gone = new ApiRequestError("document_node_not_found", new Response("", { status: 404 }));
  const denied = new ApiRequestError("forbidden", new Response("", { status: 403 }));

  assert.equal(isMissingDocumentNode(gone), true);
  assert.equal(isMissingDocumentNode(denied), false);
  assert.equal(isMissingDocumentNode(new Error("boom")), false);
});
