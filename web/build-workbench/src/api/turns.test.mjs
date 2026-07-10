import assert from "node:assert/strict";
import test from "node:test";
import { normalizeConversationPage, sendWorkbenchMessage } from "./turns.ts";

test("normalizeConversationPage fills defaults for empty payloads", () => {
  assert.deepEqual(normalizeConversationPage({}), {
    entries: [],
    hasMore: false,
    activeTask: null,
  });
});

test("normalizeConversationPage ignores missing or malformed list fields", () => {
  assert.deepEqual(normalizeConversationPage({ entries: "bad", hasMore: 1 }), {
    entries: [],
    hasMore: false,
    activeTask: null,
  });
});

test("normalizeConversationPage preserves normal conversation payloads", () => {
  const activeTask = { rootTurnId: "task_1", status: "running", steps: [], recentCompleted: [] };
  const entry = {
    id: "sev_1",
    role: "author",
    text: "写个开场",
    rootTurnId: "task_1",
    createdAt: "2026-07-06T10:00:00+00:00",
  };

  assert.deepEqual(
    normalizeConversationPage({
      entries: [entry],
      hasMore: true,
      activeTask,
    }),
    {
      entries: [entry],
      hasMore: true,
      activeTask,
    },
  );
});

test("sendWorkbenchMessage returns the root task id and carries attentionRef", async () => {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return new Response(JSON.stringify({ rootTurnId: "task_1", acceptedAt: "2026-07-10T10:00:00Z" }), {
      status: 202,
      headers: { "Content-Type": "application/json" },
    });
  };
  const attentionRef = { id: "attention_1", sourceKind: "agenda", sourceId: "player-count" };

  const accepted = await sendWorkbenchMessage({ text: "四人", attentionRef });

  assert.deepEqual(accepted, { rootTurnId: "task_1", acceptedAt: "2026-07-10T10:00:00Z" });
  assert.equal(calls[0].url, "/build-workbench/api/messages");
  assert.deepEqual(JSON.parse(calls[0].init.body), { text: "四人", attentionRef });
});
