import assert from "node:assert/strict";
import test from "node:test";
import { roadmapFromAgenda } from "./roadmapModel.ts";

function projection(overrides = {}) {
  return {
    productType: "scenario",
    progress: { decided: 1, visible: 4 },
    stages: [
      {
        stage: "foundations",
        title: "奠基",
        items: [
          { kind: "intent-anchor", title: "意图锚确认", status: "decided", source: "agenda" },
          { kind: "rules-track", title: "规则两轨", status: "proposed", source: "agenda", summary: "默认:轻规则" },
        ],
      },
      {
        stage: "scope",
        title: "规模",
        items: [{ kind: "scope-budget", title: "规模与预算", status: "open", source: "ledger" }],
      },
      {
        stage: "factory",
        title: "出厂",
        items: [{ kind: "review-export", title: "审阅稿导出", status: "upcoming", source: "agenda" }],
      },
    ],
    ...overrides,
  };
}

test("roadmapFromAgenda groups agenda stages and exposes badge keys", () => {
  const view = roadmapFromAgenda(projection());

  assert.equal(view.productType, "scenario");
  assert.deepEqual(view.progress, { decided: 1, visible: 4 });
  assert.deepEqual(
    view.stages.map((stage) => [stage.key, stage.title, stage.state]),
    [
      ["foundations", "奠基", "current"],
      ["scope", "规模", "todo"],
      ["factory", "出厂", "todo"],
    ],
  );
  assert.deepEqual(
    view.stages[0].items.map((item) => [item.kind, item.status, item.badgeKey, item.summary]),
    [
      ["intent-anchor", "decided", "decided", undefined],
      ["rules-track", "proposed", "proposed", "默认:轻规则"],
    ],
  );
});

test("roadmapFromAgenda returns null without a projection", () => {
  assert.equal(roadmapFromAgenda(undefined), null);
  assert.equal(roadmapFromAgenda(null), null);
});
