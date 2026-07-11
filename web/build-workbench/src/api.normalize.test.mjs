import assert from "node:assert/strict";
import test from "node:test";
import { answerAttention } from "./api/attention.ts";
import { ApiRequestError } from "./api/client.ts";
import { fetchWorkbenchReadiness, normalizePreview } from "./api/preview.ts";
import { recordReviewUnitDecision } from "./api/reviews.ts";

test("normalizePreview preserves playability readiness while filling preview defaults", async () => {
  const decisionAgendas = {
    scenario: {
      productType: "scenario",
      stages: [{ stage: "contract", title: "创作契约", items: [] }],
      progress: { decided: 0, visible: 0 },
    },
  };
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
      attentionCount: 3,
      decisionAgendas,
      reviewCounts: { unshown: 2, confirmed: 1 },
      downloads: [],
      materials: [],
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
    assert.deepEqual(result.materials, []);
    assert.deepEqual(result.downloads, []);
    assert.equal(result.attentionCount, 3);
    assert.deepEqual(result.decisionAgendas, decisionAgendas);
    assert.deepEqual(result.reviewCounts, { unshown: 2, confirmed: 1 });
    assert.deepEqual(calls, []);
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
          counts: { confirmedReviewUnits: 1, requiredReviewUnits: 1 },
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

test("normalizePreview defaults missing decision agendas to an empty object", async () => {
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
    attentionCount: 0,
    reviewCounts: {},
    materials: [],
    downloads: [],
    readiness: {},
  });

  assert.deepEqual(result.decisionAgendas, {});
});

test("attention answers send explicit selections, custom text, and the source hash", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), body: JSON.parse(init.body) });
    return new Response(
      JSON.stringify({ rootTurnId: "task_1", acceptedAt: "2026-07-10T10:00:00Z" }),
      { status: 202, headers: { "Content-Type": "application/json" } },
    );
  };

  try {
    await answerAttention("attention-1", {
      selectedOptionIds: ["gentle", "standard"],
      customText: "保留恢复窗口",
      expectedSourceHash: "a".repeat(64),
    });

    assert.deepEqual(calls, [
      {
        url: "/build-workbench/api/attention/attention-1/answer",
        body: {
          selectedOptionIds: ["gentle", "standard"],
          customText: "保留恢复窗口",
          expectedSourceHash: "a".repeat(64),
        },
      },
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("review conflict preserves the server readback for comparison", async () => {
  const originalFetch = globalThis.fetch;
  const detail = {
    reason: "source_changed",
    currentContentHash: "b".repeat(64),
    reviewUnit: { id: "review-1", effectiveStatus: "stale" },
  };
  globalThis.fetch = async () => new Response(JSON.stringify({ detail }), {
    status: 409,
    headers: { "Content-Type": "application/json" },
  });

  try {
    let conflict;
    try {
      await recordReviewUnitDecision({
        reviewUnitId: "review-1",
        decision: "accepted",
        expectedContentHash: "a".repeat(64),
        idempotencyKey: "idem-1",
      });
    } catch (error) {
      conflict = error;
    }
    assert.equal(conflict instanceof ApiRequestError, true);
    assert.deepEqual(await conflict.response.clone().json(), { detail });
  } finally {
    globalThis.fetch = originalFetch;
  }
});
