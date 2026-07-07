import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { workbenchCopy } from "../../copy.ts";

const editBoxSource = await readFile(new URL("./SectionEditBox.tsx", import.meta.url), "utf8");

test("copy exposes conversational edit help and message text", () => {
  assert.equal(
    workbenchCopy.doc.editHelpConversational,
    "直接改写这段文字。提交后会作为一条消息交给织机,由它把改动落进草稿(工作日志可见)。",
  );
  assert.equal(workbenchCopy.doc.editSectionMessage("场景", "改写这里"), "请把《场景》这一节改为:\n改写这里");
});

test("SectionEditBox keeps sections editable without a review block", () => {
  assert.match(editBoxSource, /onSubmitConversational:\s*\(text:\s*string\)/);
  assert.match(editBoxSource, /editHelpConversational/);
  assert.doesNotMatch(editBoxSource, /const disabled = busy \|\| readOnly \|\| !editableReview/);
  assert.doesNotMatch(editBoxSource, /setMessage\(workbenchCopy\.doc\.noEditableReview\)/);
});
