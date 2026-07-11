import assert from "node:assert/strict";
import test from "node:test";

test("toolbar placement centers above the selection and clamps horizontally", async () => {
  const { placeToolbar } = await import("./selectionToolbarModel.ts");

  assert.deepEqual(
    placeToolbar(
      { top: 100, bottom: 120, left: 100, width: 40 },
      { width: 80, height: 30 },
      { width: 500, height: 300 },
    ),
    { top: 62, left: 80, placement: "above" },
  );
  assert.equal(
    placeToolbar(
      { top: 100, bottom: 120, left: 0, width: 10 },
      { width: 100, height: 30 },
      { width: 500, height: 300 },
    ).left,
    8,
  );
  assert.equal(
    placeToolbar(
      { top: 100, bottom: 120, left: 490, width: 20 },
      { width: 100, height: 30 },
      { width: 500, height: 300 },
    ).left,
    392,
  );
});

test("toolbar placement flips below and stays inside the viewport", async () => {
  const { placeToolbar } = await import("./selectionToolbarModel.ts");

  assert.deepEqual(
    placeToolbar(
      { top: 20, bottom: 40, left: 100, width: 40 },
      { width: 80, height: 30 },
      { width: 500, height: 300 },
    ),
    { top: 48, left: 80, placement: "below" },
  );
  assert.equal(
    placeToolbar(
      { top: 20, bottom: 195, left: 100, width: 40 },
      { width: 80, height: 30 },
      { width: 500, height: 200 },
    ).top,
    162,
  );
});
