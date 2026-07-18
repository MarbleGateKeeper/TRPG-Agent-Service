import assert from "node:assert/strict";
import test from "node:test";

import * as model from "./cardSheetEditorModel.ts";

test("card sheet fields infer stable control kinds and exclude provenance", () => {
  assert.deepEqual(
    model.inferCardSheetFields({
      name: "Mara",
      resolve: 3,
      ready: true,
      tags: ["watchful"],
      notes: { origin: "north" },
      trpgProvenance: { kind: "created" },
    }),
    [
      { key: "name", kind: "string", value: "Mara" },
      { key: "resolve", kind: "number", value: 3 },
      { key: "ready", kind: "boolean", value: true },
      { key: "tags", kind: "json", value: ["watchful"] },
      { key: "notes", kind: "json", value: { origin: "north" } },
    ],
  );
});

test("card sheet field updates preserve unrelated values and typed JSON", () => {
  const source = { resolve: 3, tags: ["watchful"], trpgProvenance: { source: "pregen" } };
  assert.deepEqual(model.updateCardSheetField(source, "resolve", "4", "number"), {
    resolve: 4,
    tags: ["watchful"],
    trpgProvenance: { source: "pregen" },
  });
  assert.deepEqual(model.updateCardSheetField(source, "tags", '["watchful","calm"]', "json").tags, ["watchful", "calm"]);
  assert.throws(() => model.updateCardSheetField(source, "resolve", "", "number"), /invalid_sheet_number/);
  assert.throws(() => model.updateCardSheetField(source, "trpgProvenance", "{}", "json"), /card_sheet_provenance_read_only/);
});

test("JSON escape hatch accepts only object roots", () => {
  assert.deepEqual(model.parseCardSheetObject('{"resolve":4}'), { resolve: 4 });
  assert.throws(() => model.parseCardSheetObject("[]"), /invalid_sheet_object/);
});
