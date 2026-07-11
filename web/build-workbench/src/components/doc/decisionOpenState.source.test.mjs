import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("decision drawer open state lives in WorkspacePane instead of a sticky signal", async () => {
  const documentWorkbench = await readFile(new URL("./DocumentWorkbench.tsx", import.meta.url), "utf8");
  const workspacePane = await readFile(new URL("./WorkspacePane.tsx", import.meta.url), "utf8");

  assert.doesNotMatch(documentWorkbench, /openDecisionsSignal/);
  assert.doesNotMatch(documentWorkbench, /const \[decisionOpen/);
  assert.match(documentWorkbench, /decisionOpen: boolean/);
  assert.match(documentWorkbench, /onDecisionOpenChange/);

  assert.doesNotMatch(workspacePane, /decisionOpenSignal/);
  assert.match(workspacePane, /const \[decisionOpen, setDecisionOpen\] = useState\(false\)/);
  assert.match(workspacePane, /onDecisionOpenChange=\{setDecisionOpen\}/);
});
