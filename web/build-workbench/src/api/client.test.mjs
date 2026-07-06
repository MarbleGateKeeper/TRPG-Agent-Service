import assert from "node:assert/strict";
import test from "node:test";
import { consumeOwnerTokenFromUrl } from "./client.ts";
import { fetchConversation } from "./conversation.ts";

test("consumeOwnerTokenFromUrl coalesces concurrent token consumption", async () => {
  const calls = [];
  globalThis.window = {
    location: { href: "http://127.0.0.1:5173/build-workbench/stg_1?token=bw_test" },
    history: {
      replaceState(_state, _title, nextUrl) {
        globalThis.window.location.href = `http://127.0.0.1:5173${nextUrl}`;
      },
    },
  };
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    await new Promise((resolve) => setTimeout(resolve, 5));
    return new Response(JSON.stringify({ session: { stageSessionId: "stg_1" } }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  await Promise.all([consumeOwnerTokenFromUrl(), consumeOwnerTokenFromUrl()]);

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/build-workbench/api/auth/consume-token");
  assert.equal(JSON.parse(calls[0].init.body).token, "bw_test");
  assert.equal(globalThis.window.location.href, "http://127.0.0.1:5173/build-workbench/stg_1");
});

test("fetchConversation waits for owner token consumption before requesting history", async () => {
  const calls = [];
  globalThis.window = {
    location: { href: "http://127.0.0.1:5173/build-workbench/stg_2?token=bw_next" },
    history: {
      replaceState(_state, _title, nextUrl) {
        globalThis.window.location.href = `http://127.0.0.1:5173${nextUrl}`;
      },
    },
  };
  globalThis.fetch = async (url, init) => {
    calls.push(url);
    if (url === "/build-workbench/api/auth/consume-token") {
      await new Promise((resolve) => setTimeout(resolve, 5));
      return new Response(JSON.stringify({ session: { stageSessionId: "stg_2" } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ entries: [], hasMore: false, activeTurn: null }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  await fetchConversation();

  assert.deepEqual(calls, [
    "/build-workbench/api/auth/consume-token",
    "/build-workbench/api/conversation",
  ]);
});
