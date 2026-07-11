import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("anchored edit preview renders line diff and folds raw patch details", async () => {
  const source = await readFile(new URL("./AnchoredEditDialog.tsx", import.meta.url), "utf8");

  assert.match(source, /lineDiff\(initialText, authorEditedText\)/);
  assert.match(source, /className=\{`diff-line is-\$\{line\.kind\}`\}/);
  assert.match(source, /<details>/);
  assert.match(source, /workbenchCopy\.anchor\.rawPatch/);
  assert.doesNotMatch(source, /<pre>\{JSON\.stringify/);
});
