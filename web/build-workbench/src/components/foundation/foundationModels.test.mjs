import assert from "node:assert/strict";
import test from "node:test";

async function optionalImport(path) {
  try {
    return await import(path);
  } catch {
    return null;
  }
}

test("dialog focus wraps forward and backward at the focus boundary", async () => {
  const model = await optionalImport("./dialogFocus.ts");
  assert.ok(model, "dialog focus model must exist");
  assert.equal(model.nextDialogFocusIndex(2, 3, false), 0);
  assert.equal(model.nextDialogFocusIndex(0, 3, true), 2);
  assert.equal(model.nextDialogFocusIndex(1, 3, false), 1);
  assert.equal(model.nextDialogFocusIndex(-1, 3, false), 0);
  assert.equal(model.nextDialogFocusIndex(-1, 3, true), 2);
  assert.equal(model.nextDialogFocusIndex(-1, 0, false), -1);
});

test("toast model adds, bounds, dismisses, and clears notifications", async () => {
  const model = await optionalImport("./toastModel.ts");
  assert.ok(model, "toast model must exist");
  const first = model.addToast([], { id: "1", message: "one", tone: "success" }, 2);
  const second = model.addToast(first, { id: "2", message: "two", tone: "error" }, 2);
  const bounded = model.addToast(second, { id: "3", message: "three", tone: "info" }, 2);
  assert.deepEqual(bounded.map((toast) => toast.id), ["2", "3"]);
  assert.deepEqual(model.dismissToast(bounded, "2").map((toast) => toast.id), ["3"]);
  assert.deepEqual(model.clearToasts(bounded), []);
});

test("form field semantics merge hint and error descriptions without duplicates", async () => {
  const model = await optionalImport("./formFieldModel.ts");
  assert.ok(model, "form field model must exist");
  assert.equal(
    model.mergeDescriptionIds("external hint", "hint", "error"),
    "external hint error",
  );
  assert.equal(model.mergeDescriptionIds(undefined, undefined, undefined), undefined);
});

test("detail model normalizes nested values with stable paths and empty collections", async () => {
  const model = await optionalImport("./detailViewModel.ts");
  assert.ok(model, "detail view model must exist");
  const detail = model.normalizeDetailValue({
    enabled: true,
    score: 3,
    note: null,
    rows: [{ name: "alpha" }],
    empty: [],
  });
  assert.equal(detail.kind, "object");
  assert.equal(detail.path, "$ ".trim());
  assert.equal(detail.children[0].path, "$.enabled");
  assert.equal(detail.children[3].children[0].children[0].path, "$.rows[0].name");
  assert.equal(detail.children[4].empty, true);
});

test("split pane model accepts configured panes and falls back safely", async () => {
  const model = await optionalImport("./splitPaneModel.ts");
  assert.ok(model, "split pane model must exist");
  const panes = ["chat", "workspace"];
  assert.equal(model.selectSplitPane("workspace", panes, "chat"), "workspace");
  assert.equal(model.selectSplitPane("downloads", panes, "chat"), "chat");
});
