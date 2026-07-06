import assert from "node:assert/strict";
import test from "node:test";
import { normalizePreview } from "./api/preview.ts";

test("normalizePreview preserves playability readiness while filling preview defaults", async () => {
  const playability = {
    playPromise: {
      publicPitch: "调查一座会改写记忆的旧剧院。",
      authorConfirmed: true,
    },
    unitGraph: {
      units: [],
      compositeCount: 0,
    },
    qualityIssues: {
      blocking: [],
      important: [],
      advisory: [],
      notApplicable: [],
    },
    randomness: {
      summary: "只在准备阶段生成舞台传闻。",
    },
    prepareRunPreview: {
      prepareVisible: "主持先读剧院历史。",
      runVisible: "玩家只看到当前幕的线索。",
    },
  };
  const originalFetch = globalThis.fetch;
  const calls = [];

  globalThis.fetch = async (input) => {
    calls.push(String(input));
    return new Response(JSON.stringify({}), {
      status: 404,
      headers: { "Content-Type": "application/json" },
    });
  };

  try {
    const result = await normalizePreview({
      stageSessionId: "stage_1",
      stage: "build",
      session: {
        stageSessionId: "stage_1",
        ownerUserId: "owner_1",
        groupId: "group_1",
        status: "active",
      },
      activeProductTypes: ["scenario"],
      worldLayers: [],
      structureTree: [],
      contentBlocks: [],
      readiness: {
        ready: false,
        productType: "scenario",
        blockers: [],
        counts: {
          playabilityBlockingIssues: 0,
          playabilityImportantWarnings: 0,
        },
        materials: {},
        playability,
      },
    });

    assert.deepEqual(result.readiness.playability, playability);
    assert.deepEqual(result.sourceMaterials, []);
    assert.deepEqual(result.materials, []);
    assert.deepEqual(result.downloads, []);
    assert.deepEqual(result.versions, []);
    assert.deepEqual(result.ledgers.reviewBlocks, []);
    assert.deepEqual(result.ledgers.patchProposals, []);
    assert.deepEqual(calls, [
      "/build-workbench/api/review-blocks",
      "/build-workbench/api/patch-proposals",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
