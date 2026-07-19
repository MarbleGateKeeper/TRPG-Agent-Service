import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { workbenchCopy } from "../../copy.ts";

const assistantEntry = {
  id: "msg_assistant",
  role: "assistant",
  texts: ["这一轮我没能把结果整理成能给你看的话。请再发一句,我会接着做。"],
  authorOptions: [],
  workLog: [],
  processing: { accepted: true, workspaceChanged: false, changedPaths: [] },
  createdAt: "2026-07-07T00:00:00+00:00",
};

test("frontend withheld placeholder copy matches backend texts constant", () => {
  const repoRoot = path.resolve(process.cwd(), "../..");
  const textSource = fs.readFileSync(path.join(repoRoot, "trpg_service/texts.py"), "utf8");
  const backendPlaceholder = textSource.match(
    /BUILD_WORKBENCH_WITHHELD_PLACEHOLDER\s*=\s*\(\s*"([^"]+)"\s*\)/,
  )?.[1];
  assert.equal(workbenchCopy.chat.withheldPlaceholder, backendPlaceholder);
});

test("withheldContinueChip appears only for unchanged withheld turns", async () => {
  const { withheldContinueChip } = await import("./messageModel.ts");

  assert.deepEqual(withheldContinueChip(assistantEntry), {
    label: "让织机继续",
    message: "请继续刚才没完成的整理。",
  });
  assert.equal(
    withheldContinueChip({
      ...assistantEntry,
      processing: { ...assistantEntry.processing, workspaceChanged: true },
    }),
    null,
  );
  assert.equal(withheldContinueChip({ ...assistantEntry, texts: ["正常回复"] }), null);
});

test("author MessageCard renders inline material refs and warnings through copy", () => {
  const source = fs.readFileSync(new URL("./MessageCard.tsx", import.meta.url), "utf8");

  assert.match(source, /if \(entry\.role === "author"\)/);
  assert.match(source, /entry\.materialRefs[\s\S]*?workbenchCopy\.chat\.materialReferencesLabel/);
  assert.match(source, /entry\.materialRefs[\s\S]*?workbenchCopy\.chat\.materialReference\(/);
  assert.match(source, /entry\.materialWarnings[\s\S]*?workbenchCopy\.chat\.materialReferenceWarning\(/);
});

test("author material chips label uploaded files by filename when title is absent", () => {
  const source = fs.readFileSync(new URL("./MessageCard.tsx", import.meta.url), "utf8");

  assert.match(source, /material\.title \|\| material\.url \|\| material\.fileName \|\| material\.id/);
});
