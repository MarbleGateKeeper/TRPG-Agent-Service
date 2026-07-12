import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("conversation renders the shared pending decision forms", async () => {
  const blockUrl = new URL("./PendingDecisionsBlock.tsx", import.meta.url);
  const conflictUrl = new URL("../decisions/attentionConflict.ts", import.meta.url);
  assert.equal(existsSync(blockUrl), true, "PendingDecisionsBlock.tsx should exist");
  assert.equal(existsSync(conflictUrl), true, "shared attentionConflict.ts should exist");

  const conversation = await readFile(new URL("./ConversationPane.tsx", import.meta.url), "utf8");
  const block = await readFile(blockUrl, "utf8");
  const drawer = await readFile(new URL("../doc/DecisionDrawer.tsx", import.meta.url), "utf8");

  assert.match(conversation, /<PendingDecisionsBlock/);
  assert.match(block, /<CandidateForm/);
  assert.match(block, /<AttentionTextForm/);
  assert.match(block, /answeredAttention\.has\(answeredKey/);
  assert.match(block, /if \(readOnly\) return null/);
  assert.match(block, /isAttentionChanged/);
  assert.match(block, /onRefreshAttention/);
  assert.match(drawer, /from "\.\.\/decisions\/attentionConflict\.ts"/);
  assert.doesNotMatch(drawer, /async function isAttentionChanged/);
});

test("pending decision labels come from copy", async () => {
  const copy = await readFile(new URL("../../copy.ts", import.meta.url), "utf8");
  assert.match(copy, /pendingDecisionsTitle:\s*"待你拍板"/);
  assert.match(copy, /decisionSubmitted:\s*"已提交,织机处理中。"/);
});

test("inline decisions busy gate includes in-flight sends", async () => {
  const { readFile } = await import("node:fs/promises");
  const source = await readFile(new URL("./ConversationPane.tsx", import.meta.url), "utf8");

  assert.match(source, /busy=\{isTaskBusy\(visibleTask\) \|\| sending\}/);
});
