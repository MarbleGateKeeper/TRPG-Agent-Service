import assert from "node:assert/strict";
import test from "node:test";
import { normalizeConversationPage } from "./turns.ts";

test("normalizeConversationPage fills defaults for empty payloads", () => {
  assert.deepEqual(normalizeConversationPage({}), {
    entries: [],
    hasMore: false,
    activeTurn: null,
  });
});

test("normalizeConversationPage ignores missing or malformed list fields", () => {
  assert.deepEqual(normalizeConversationPage({ entries: "bad", hasMore: 1 }), {
    entries: [],
    hasMore: false,
    activeTurn: null,
  });
});

test("normalizeConversationPage preserves normal conversation payloads", () => {
  const activeTurn = { turnId: "web_1", status: "running", steps: [] };
  const entry = {
    id: "sev_1",
    role: "author",
    text: "写个开场",
    turnId: "web_1",
    createdAt: "2026-07-06T10:00:00+00:00",
  };

  assert.deepEqual(
    normalizeConversationPage({
      entries: [entry],
      hasMore: true,
      activeTurn,
    }),
    {
      entries: [entry],
      hasMore: true,
      activeTurn,
    },
  );
});
