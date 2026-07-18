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

test("detail model retains the existing custom root path and key contract", async () => {
  const model = await optionalImport("./detailViewModel.ts");
  assert.ok(model, "detail view model must exist");

  const detail = model.normalizeDetailValue({ title: "kept" }, "$.record", "record");

  assert.equal(detail.path, "$.record");
  assert.equal(detail.key, "record");
  assert.equal(detail.children[0].path, "$.record.title");
});

test("detail model marks cycles without recursing forever", async () => {
  const model = await optionalImport("./detailViewModel.ts");
  assert.ok(model, "detail view model must exist");
  const value = { name: "root" };
  value.self = value;

  const detail = model.normalizeDetailValue(value);

  assert.equal(detail.children[1].kind, "guard");
  assert.equal(detail.children[1].guard, "cycle");
  assert.equal(detail.children[1].path, "$.self");
});

test("detail model caps extreme nesting at a predictable depth", async () => {
  const model = await optionalImport("./detailViewModel.ts");
  assert.ok(model, "detail view model must exist");

  const detail = model.normalizeDetailValue(
    { first: { second: { third: "hidden beyond the guard" } } },
    { maxDepth: 2 },
  );

  const guarded = detail.children[0].children[0];
  assert.equal(guarded.kind, "guard");
  assert.equal(guarded.guard, "max-depth");
  assert.equal(guarded.path, "$.first.second");
});

test("detail model iteratively preserves four thousand nested levels by default", async () => {
  const model = await optionalImport("./detailViewModel.ts");
  assert.ok(model, "detail view model must exist");
  let value = { leaf: "kept" };
  for (let depth = 0; depth < 4_000; depth += 1) value = { child: value };

  const detail = model.normalizeDetailValue(value);
  let cursor = detail;
  for (let depth = 0; depth < 4_000; depth += 1) {
    assert.equal(cursor.children.length, 1);
    cursor = cursor.children[0];
  }
  assert.equal(cursor.children[0].key, "leaf");
  assert.equal(cursor.children[0].value, "kept");
});

test("detail model materializes paths lazily through a getter", async () => {
  const model = await optionalImport("./detailViewModel.ts");
  assert.ok(model, "detail view model must exist");
  const detail = model.normalizeDetailValue({ child: { leaf: true } });

  const descriptor = Object.getOwnPropertyDescriptor(detail.children[0], "path");

  assert.equal(typeof descriptor?.get, "function");
  assert.equal(detail.children[0].children[0].path, "$.child.leaf");
});

test("detail model expands shared non-cyclic references in every branch", async () => {
  const model = await optionalImport("./detailViewModel.ts");
  assert.ok(model, "detail view model must exist");
  const shared = { leaf: "shown twice" };

  const detail = model.normalizeDetailValue({ left: shared, right: shared });

  assert.equal(detail.children[0].kind, "object");
  assert.equal(detail.children[0].children[0].value, "shown twice");
  assert.equal(detail.children[1].kind, "object");
  assert.equal(detail.children[1].children[0].value, "shown twice");
});

test("split pane model accepts configured panes and falls back safely", async () => {
  const model = await optionalImport("./splitPaneModel.ts");
  assert.ok(model, "split pane model must exist");
  const panes = ["chat", "workspace"];
  assert.equal(model.selectSplitPane("workspace", panes, "chat"), "workspace");
  assert.equal(model.selectSplitPane("downloads", panes, "chat"), "chat");
});
