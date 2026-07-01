import assert from "node:assert/strict";
import test from "node:test";
import { sendWorkbenchMessage } from "./api.ts";

test("sendWorkbenchMessage preserves playability readiness while normalizing preview payloads", async () => {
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
  const preview = {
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
    sourceMaterials: [],
    materials: [],
    ledgers: {
      reviewBlocks: [],
      patchProposals: [],
    },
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
  };
  const originalFetch = globalThis.fetch;
  const calls = [];

  globalThis.fetch = async (input) => {
    const url = String(input);
    calls.push(url);
    if (url === "/build-workbench/api/messages") {
      return new Response(
        JSON.stringify({
          result: {},
          processing: {
            accepted: true,
            workspaceChanged: true,
            changedPaths: [],
          },
          preview,
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      );
    }

    return new Response(JSON.stringify({}), {
      status: 404,
      headers: { "Content-Type": "application/json" },
    });
  };

  try {
    const result = await sendWorkbenchMessage({ text: "继续整理玩法质量" });

    assert.equal(calls[0], "/build-workbench/api/messages");
    assert.deepEqual(result.preview?.readiness.playability, playability);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
