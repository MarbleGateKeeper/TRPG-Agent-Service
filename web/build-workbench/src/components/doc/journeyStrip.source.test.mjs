import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { aggregateStyleSource, loadStyleGraph } from "../../styles.test-helpers.mjs";

test("document workbench mounts the preview-fed journey strip above its toolbar", async () => {
  const workbench = await readFile(new URL("./DocumentWorkbench.tsx", import.meta.url), "utf8");
  const journey = await readFile(new URL("./JourneyStrip.tsx", import.meta.url), "utf8");
  const styles = aggregateStyleSource(await loadStyleGraph(new URL("../../styles.css", import.meta.url)));

  assert.match(workbench, /import JourneyStrip/);
  assert.match(workbench, /<JourneyStrip/);
  assert.match(workbench, /ledgers=\{\{ decisionAgendas: shell\.decisionAgendas \}\}/);
  assert.match(workbench, /pendingReviewCount=\{decisionCount\}/);
  assert.match(workbench, /onOpenDecisions=\{openDecisions\}/);
  assert.match(journey, /onOpenDecisions/);
  assert.doesNotMatch(journey, /onOpenSeal/);
  assert.match(styles, /grid-template-rows: auto auto minmax\(0, 1fr\)/);
});
