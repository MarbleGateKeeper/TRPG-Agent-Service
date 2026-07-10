import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("mobile document workspace stacks navigation above readable content", async () => {
  const styles = await readFile(new URL("./styles.css", import.meta.url), "utf8");
  const mobileStart = styles.lastIndexOf("@media (max-width: 900px)");
  const mobileEnd = styles.indexOf("@media (max-width: 520px)", mobileStart);
  const mobileStyles = styles.slice(mobileStart, mobileEnd);

  assert.match(
    mobileStyles,
    /\.workspace-pane\s*\{[^}]*height:\s*auto;[^}]*grid-template-rows:\s*auto auto;/s,
  );
  assert.match(
    mobileStyles,
    /\.document-tab\s*\{[^}]*grid-template-rows:\s*auto auto auto;/s,
  );
  assert.match(
    mobileStyles,
    /\.document-body\s*\{[^}]*min-height:\s*auto;[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/s,
  );
  assert.match(
    mobileStyles,
    /\.section-nav\s*\{[^}]*border-right:\s*0;[^}]*border-bottom:/s,
  );
  assert.match(
    mobileStyles,
    /\.section-view\s*\{[^}]*overflow-y:\s*visible;/s,
  );
});
