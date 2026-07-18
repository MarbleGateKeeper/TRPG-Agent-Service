import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import test from "node:test";

const CJK = /[\u3000-\u303f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef]/u;

async function tsxFiles(directory) {
  const files = [];
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const url = new URL(`${entry.name}${entry.isDirectory() ? "/" : ""}`, directory);
    if (entry.isDirectory()) {
      files.push(...await tsxFiles(url));
    } else if (entry.name.endsWith(".tsx")) {
      files.push(url);
    }
  }
  return files;
}

test("all TSX source, including comments and accessibility text, is CJK-free", async () => {
  const violations = [];
  for (const file of await tsxFiles(new URL("./", import.meta.url))) {
    const source = await readFile(file, "utf8");
    if (CJK.test(source)) {
      violations.push(file.pathname.split("/src/").at(-1));
    }
  }
  assert.deepEqual(violations, []);
});
