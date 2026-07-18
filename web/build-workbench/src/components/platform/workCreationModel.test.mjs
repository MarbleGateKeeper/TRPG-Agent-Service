import assert from "node:assert/strict";
import test from "node:test";

import {
  buildWorkCreationRequest,
  creationSupportsOverlay,
} from "./workCreationModel.ts";

const base = {
  name: "Lantern Crossing",
  summary: "A compact test work.",
  seriesId: "ser_lantern",
  overlay: false,
};

test("work creation model builds series and series-bound scenario requests", () => {
  assert.deepEqual(buildWorkCreationRequest({ ...base, kind: "series" }), {
    ok: true,
    operation: "series",
    payload: {
      name: "Lantern Crossing",
      summary: "A compact test work.",
    },
  });
  assert.deepEqual(buildWorkCreationRequest({ ...base, kind: "scenario" }), {
    ok: true,
    operation: "scenario",
    payload: {
      name: "Lantern Crossing",
      summary: "A compact test work.",
      seriesId: "ser_lantern",
    },
  });
  assert.deepEqual(
    buildWorkCreationRequest({ ...base, kind: "scenario", seriesId: " " }),
    { ok: false, reason: "series_required" },
  );
});

test("work creation model restricts overlays to background packages", () => {
  assert.equal(creationSupportsOverlay("rule"), false);
  assert.equal(creationSupportsOverlay("background"), true);
  assert.deepEqual(
    buildWorkCreationRequest({ ...base, kind: "rule", overlay: true }),
    {
      ok: true,
      operation: "content-package",
      payload: {
        kind: "rule",
        overlay: false,
        name: "Lantern Crossing",
        summary: "A compact test work.",
        seriesId: "ser_lantern",
      },
    },
  );
  assert.deepEqual(
    buildWorkCreationRequest({ ...base, kind: "background", overlay: true }),
    {
      ok: true,
      operation: "content-package",
      payload: {
        kind: "background",
        overlay: true,
        name: "Lantern Crossing",
        summary: "A compact test work.",
        seriesId: "ser_lantern",
      },
    },
  );
});

test("work creation model trims input and requires a name", () => {
  assert.deepEqual(
    buildWorkCreationRequest({ ...base, kind: "series", name: " " }),
    { ok: false, reason: "name_required" },
  );
  assert.deepEqual(
    buildWorkCreationRequest({
      ...base,
      kind: "background",
      name: "  Snow Line  ",
      summary: "  ",
      seriesId: "",
    }),
    {
      ok: true,
      operation: "content-package",
      payload: {
        kind: "background",
        overlay: false,
        name: "Snow Line",
        summary: null,
        seriesId: null,
      },
    },
  );
});
