import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("decision drawer is a focus-managed dialog with conflict-preserving forms", async () => {
  const source = await readFile(new URL("./DecisionDrawer.tsx", import.meta.url), "utf8");
  const candidateForm = await readFile(new URL("../decisions/CandidateForm.tsx", import.meta.url), "utf8");
  const attentionConflict = await readFile(new URL("../decisions/attentionConflict.ts", import.meta.url), "utf8");
  assert.match(source, /role="dialog"/);
  assert.match(source, /aria-modal="true"/);
  assert.match(source, /Escape/);
  assert.match(source, /openerRef\.current\?\.focus/);
  assert.match(source, /isAttentionChanged/);
  assert.match(attentionConflict, /attention_changed/);
  assert.match(source, /crypto\.randomUUID/);
  assert.match(source, /item\.type !== "review"/);
  assert.match(source, /reviewStatusLabel/);
  assert.match(source, /purposeLabel/);
  assert.match(source, /attentionTypeLabel/);
  assert.match(source, /onJumpToNode/);
  assert.doesNotMatch(source, />\{review\.effectiveStatus\}</);
  assert.doesNotMatch(source, />\{item\.type\}</);
  assert.doesNotMatch(source, />\{review\.purpose\}/);
  assert.match(candidateForm, /<legend className="sr-only">/);
  assert.doesNotMatch(candidateForm, /candidateSet\.prompt/);
  assert.doesNotMatch(source, /edited/);
});

test("confirmation items can submit without text as accept-default", async () => {
  const source = await readFile(new URL("../decisions/AttentionTextForm.tsx", import.meta.url), "utf8");
  assert.match(source, /isConfirmation = item\.action === "confirm"/);
  assert.match(source, /disabled \|\| submitting \|\| \(!isConfirmation && !text\.trim\(\)\)/);
  assert.match(source, /confirmDefault/);
  assert.match(source, /confirmPlaceholder/);
  // 在途防抖:提交期间禁止重复发送
  assert.match(source, /if \(submitting\) \{/);
});

test("decision drawer explains that pending items are also available in chat", async () => {
  const source = await readFile(new URL("./DecisionDrawer.tsx", import.meta.url), "utf8");
  const copy = await readFile(new URL("../../copy.ts", import.meta.url), "utf8");

  assert.match(copy, /alsoInChat:\s*"这些事项也会出现在对话里,你可以在任一处理。"/);
  assert.match(source, /workbenchCopy\.decision\.alsoInChat/);
});

test("drawer text form recovers conflicts like the chat block", async () => {
  const source = await readFile(new URL("./DecisionDrawer.tsx", import.meta.url), "utf8");

  assert.match(source, /<AttentionTextForm[\s\S]*?conflictDraft=\{conflicts\[item\.id\]\}/);
});
