import assert from "node:assert/strict";
import test from "node:test";

const model = await import("./lobbyReadingModel.ts").catch(() => ({}));

function entry(document, documentKey, payload) {
  return {
    document,
    documentKey,
    documentRole: null,
    payloadKind: "json",
    payload,
  };
}

test("lobby reading removes casting carrier entries from every safe document", () => {
  assert.equal(typeof model.lobbyReadingEntries, "function");
  const contentEntries = [
    entry("lobby", "castingOptions", [{ id: "generated-self-build" }]),
    entry("player-setup", "pregenCharacters", { courier: { name: "Mara" } }),
    entry("notes", "public", { text: "Keep this public note." }),
  ];

  assert.deepEqual(
    model.lobbyReadingEntries({ contentEntries }),
    [contentEntries[2]],
  );
});

test("lobby reading strips row-native and nested player-setup carriers without mutating input", () => {
  assert.equal(typeof model.lobbyReadingEntries, "function");
  const lobbyRoot = entry("lobby", "$", {
    briefSpoilerFree: "Cross at dusk.",
    castingOptions: [{ id: "generated-self-build" }],
  });
  const setupRoot = entry("player-setup", "$", {
    playerSetup: {
      briefSpoilerFree: "Bring a field journal.",
      castingOptions: [{ id: "scholar" }],
      pregenCharacters: { scholar: { name: "Iria" } },
    },
    pregenCharacters: { courier: { name: "Mara" } },
  });

  assert.deepEqual(model.lobbyReadingEntries({ contentEntries: [lobbyRoot, setupRoot] }), [
    entry("lobby", "$", { briefSpoilerFree: "Cross at dusk." }),
    entry("player-setup", "$", {
      playerSetup: { briefSpoilerFree: "Bring a field journal." },
    }),
  ]);
  assert.equal(lobbyRoot.payload.castingOptions[0].id, "generated-self-build");
  assert.equal(setupRoot.payload.playerSetup.castingOptions[0].id, "scholar");
});
