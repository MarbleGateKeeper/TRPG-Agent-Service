import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("document body owns one vertical scroll surface and mobile uses sheets", async () => {
  const styles = await readFile(new URL("./styles.css", import.meta.url), "utf8");
  assert.match(styles, /\.document-workbench\s*\{[^}]*grid-template-rows:\s*auto auto minmax\(0,\s*1fr\)/s);
  assert.match(styles, /\.document-scroll\s*\{[^}]*min-height:\s*0;[^}]*overflow-y:\s*auto/s);
  assert.doesNotMatch(styles, /\.attention-zone\s+details/);
  const mobile = styles.slice(styles.lastIndexOf("@media (max-width: 900px)"));
  assert.match(mobile, /\.document-outline-sheet[^}]*position:\s*fixed/s);
  assert.match(mobile, /\.decision-sheet[^}]*position:\s*fixed/s);
  assert.doesNotMatch(mobile, /\.section-nav[^}]*overflow-y:\s*visible/s);
});

test("compact layout hides the outline behind a toolbar control", async () => {
  const styles = await readFile(new URL("./styles.css", import.meta.url), "utf8");
  const compactStart = styles.lastIndexOf("@media (min-width: 901px) and (max-width: 1180px)");
  assert.notEqual(compactStart, -1);
  const compact = styles.slice(compactStart);
  assert.match(compact, /\.document-outline-sheet\s*\{[^}]*display:\s*none/s);
  assert.match(compact, /\.document-outline-button\s*\{[^}]*display:\s*inline-flex/s);
});
