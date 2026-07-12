import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("answered attention keys include the source hash", async () => {
  const moduleUrl = new URL("./answeredAttention.ts", import.meta.url);
  assert.equal(existsSync(moduleUrl), true, "answeredAttention.ts should exist");
  const { answeredKey } = await import(moduleUrl);

  assert.equal(answeredKey("attention-1", "hash-a"), "attention-1:hash-a");
});

test("workbench exposes one answered-attention set to the decision drawer", async () => {
  const stateSource = await readFile(new URL("./useWorkbench.ts", import.meta.url), "utf8");
  const drawerSource = await readFile(
    new URL("../components/doc/DecisionDrawer.tsx", import.meta.url),
    "utf8",
  );

  assert.match(stateSource, /answeredAttention:\s*ReadonlySet<string>/);
  assert.match(stateSource, /answeredAttentionRef/);
  assert.match(stateSource, /pruneAnswered/);
  assert.match(drawerSource, /answeredAttention/);
  assert.doesNotMatch(drawerSource, /resolvedAttention/);
});

test("pruneAnswered removes missing and replaced attention keys", async () => {
  const moduleUrl = new URL("./answeredAttention.ts", import.meta.url);
  assert.equal(existsSync(moduleUrl), true, "answeredAttention.ts should exist");
  const { pruneAnswered } = await import(moduleUrl);
  const answered = new Set([
    "keep:hash-a",
    "removed:hash-b",
    "changed:old-hash",
  ]);

  assert.deepEqual(
    pruneAnswered(answered, [
      { id: "keep", sourceHash: "hash-a" },
      { id: "changed", sourceHash: "new-hash" },
    ]),
    new Set(["keep:hash-a"]),
  );
});
