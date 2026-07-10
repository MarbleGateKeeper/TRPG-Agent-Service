import assert from "node:assert/strict";
import test from "node:test";
import { fetchWorkbenchReadiness, normalizePreview } from "./api/preview.ts";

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
      attentionItems: [
        {
          id: "agenda:rules-track",
          type: "confirmation",
          title: "规则两轨",
          summary: "采用轻规则自由叙事。",
          action: "confirm",
          sourceRef: { id: "agenda:rules-track", sourceKind: "agenda", sourceId: "rules-track" },
          productType: "scenario",
        },
      ],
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
        resolvedDependencies: [
          {
            package: "pkg.snow-frontier",
            version: "1.2.0",
            artifactId: "art_bg_snow",
            productType: "background-package",
          },
        ],
      },
    });

    assert.deepEqual(result.readiness.playability, playability);
    assert.deepEqual(result.readiness.resolvedDependencies, [
      {
        package: "pkg.snow-frontier",
        version: "1.2.0",
        artifactId: "art_bg_snow",
        productType: "background-package",
      },
    ]);
    assert.deepEqual(result.sourceMaterials, []);
    assert.deepEqual(result.materials, []);
    assert.deepEqual(result.downloads, []);
    assert.deepEqual(result.versions, []);
    assert.deepEqual(result.ledgers.reviewBlocks, []);
    assert.deepEqual(result.ledgers.patchProposals, []);
    assert.deepEqual(result.attentionItems.map((item) => item.id), ["agenda:rules-track"]);
    assert.deepEqual(calls, [
      "/build-workbench/api/review-blocks",
      "/build-workbench/api/patch-proposals",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("fetchWorkbenchReadiness requests the selected product and normalizes dependency pins", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];

  globalThis.fetch = async (input) => {
    calls.push(String(input));
    return new Response(
      JSON.stringify({
        readiness: {
          ready: true,
          productType: "rule-package",
          blockers: [],
          counts: { confirmedReviewBlocks: 1, requiredReviewBlocks: 1 },
          materials: {},
          resolvedDependencies: [
            {
              package: "pkg.lantern-rules",
              version: "0.4.0",
              artifactId: "art_rule_lantern",
              productType: "rule-package",
            },
          ],
        },
      }),
      {
        status: 200,
        headers: { "Content-Type": "application/json" },
      },
    );
  };

  try {
    const readiness = await fetchWorkbenchReadiness("rule-package");

    assert.deepEqual(calls, ["/build-workbench/api/readiness?productType=rule-package"]);
    assert.deepEqual(readiness.resolvedDependencies, [
      {
        package: "pkg.lantern-rules",
        version: "0.4.0",
        artifactId: "art_rule_lantern",
        productType: "rule-package",
      },
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
