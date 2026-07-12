import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("decision forms live in the shared decisions directory", async () => {
  const candidateUrl = new URL("./CandidateForm.tsx", import.meta.url);
  const textFormUrl = new URL("./AttentionTextForm.tsx", import.meta.url);

  assert.equal(existsSync(candidateUrl), true, "shared CandidateForm.tsx should exist");
  assert.equal(existsSync(textFormUrl), true, "shared AttentionTextForm.tsx should exist");

  const candidateForm = await readFile(candidateUrl, "utf8");
  const textForm = await readFile(textFormUrl, "utf8");
  const drawer = await readFile(new URL("../doc/DecisionDrawer.tsx", import.meta.url), "utf8");

  assert.match(candidateForm, /confirmNewCandidate/);
  assert.match(textForm, /confirmDefault/);
  assert.doesNotMatch(drawer, /function AttentionTextForm/);
  assert.match(drawer, /from "\.\.\/decisions\/CandidateForm\.tsx"/);
  assert.match(drawer, /from "\.\.\/decisions\/AttentionTextForm\.tsx"/);
});
