import assert from "node:assert/strict";
import test from "node:test";

const model = await import("./releaseConfirmationModel.ts").catch(() => ({}));

const works = {
  series: [],
  scenarios: [{
    id: "scenario 1",
    name: "Lantern Crossing",
    versions: [{
      id: "scenario-version 2",
      version: 2,
      artifactId: null,
      migrationNotes: "Keep existing cards.",
      minPlayers: 2,
      maxPlayers: 5,
      majorUpgrade: false,
      preservePrevious: true,
      parametersLocked: false,
      ruleStackPackages: [{ id: "rule-v1", name: "Lantern Rules", version: 1, majorUpgrade: false }],
      backgroundStackPackages: [],
    }],
  }],
  contentPackages: [{
    id: "rule 1",
    kind: "rule",
    name: "Lantern Rules",
    versions: [{
      id: "rule-version 1",
      version: 1,
      artifactId: null,
      migrationNotes: null,
      majorUpgrade: true,
      preservePrevious: false,
      parametersLocked: true,
    }],
  }],
};

test("release confirmation model locates row-native scenarios and packages", () => {
  assert.equal(typeof model.findReleaseTarget, "function");
  assert.deepEqual(
    model.findReleaseTarget(works, "scenario", "scenario 1", "scenario-version 2"),
    {
      productType: "scenario",
      entityId: "scenario 1",
      entityName: "Lantern Crossing",
      version: works.scenarios[0].versions[0],
    },
  );
  assert.deepEqual(
    model.findReleaseTarget(works, "rule-package", "rule 1", "rule-version 1"),
    {
      productType: "rule-package",
      entityId: "rule 1",
      entityName: "Lantern Rules",
      version: works.contentPackages[0].versions[0],
    },
  );
  assert.equal(
    model.findReleaseTarget(works, "background-package", "rule 1", "rule-version 1"),
    null,
  );
});

test("release confirmation model builds scoped parameter patches", () => {
  assert.equal(typeof model.buildReleaseParameters, "function");
  const input = {
    migrationNotes: "  Existing cards retain their resolve.  ",
    minPlayers: "2",
    maxPlayers: "5",
    majorUpgrade: true,
    preservePrevious: false,
  };
  assert.deepEqual(model.buildReleaseParameters("scenario", input), {
    ok: true,
    payload: {
      migrationNotes: "Existing cards retain their resolve.",
      minPlayers: 2,
      maxPlayers: 5,
      majorUpgrade: true,
      preservePrevious: false,
    },
  });
  assert.deepEqual(model.buildReleaseParameters("rule-package", {
    ...input,
    migrationNotes: "   ",
  }), {
    ok: true,
    payload: {
      migrationNotes: null,
      majorUpgrade: true,
      preservePrevious: false,
    },
  });
});

test("release confirmation model rejects invalid scenario player ranges", () => {
  for (const [minPlayers, maxPlayers] of [["0", "4"], ["five", "6"], ["7", "3"]]) {
    assert.deepEqual(model.buildReleaseParameters("scenario", {
      migrationNotes: "",
      minPlayers,
      maxPlayers,
      majorUpgrade: false,
      preservePrevious: false,
    }), { ok: false, reason: "invalid_player_range" });
  }
});

test("release confirmation paths encode every opaque identifier", () => {
  assert.equal(typeof model.releaseConfirmationPath, "function");
  assert.equal(
    model.releaseConfirmationPath("background-package", "package/one", "version two"),
    "/platform/author/releases/background-package/package%2Fone/version%20two",
  );
});

test("release confirmation only accepts the three U3 product types", () => {
  assert.equal(typeof model.isReleaseProductType, "function");
  assert.equal(model.isReleaseProductType("scenario"), true);
  assert.equal(model.isReleaseProductType("rule-package"), true);
  assert.equal(model.isReleaseProductType("background-package"), true);
  assert.equal(model.isReleaseProductType("freeform"), false);
});
