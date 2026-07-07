import assert from "node:assert/strict";
import test from "node:test";
import { workbenchCopy } from "./copy.ts";

test("home copy preserves bot entry, creation flow, and custody sections", () => {
  assert.equal(workbenchCopy.home.title, "手稿工坊");
  assert.match(workbenchCopy.home.hero, /QQ 机器人/);
  assert.equal(workbenchCopy.home.botSteps.length, 3);
  assert.deepEqual(
    workbenchCopy.home.botSteps.map((step) => step.title),
    ["私聊机器人", "打开作者链接", "回到群里使用成果"],
  );
  assert.equal(workbenchCopy.home.flowSteps.length, 3);
  assert.deepEqual(
    workbenchCopy.home.flowSteps.map((step) => step.title),
    ["对话起稿", "确认与修改", "封包下载"],
  );
  assert.match(workbenchCopy.home.custody, /托管/);
});

test("home copy includes a player-facing play guide", () => {
  assert.equal(workbenchCopy.home.playerGuideTitle, "玩家怎么玩");
  const guideText = JSON.stringify(workbenchCopy.home.playerGuideSteps);
  for (const keyword of ["/prepare world", "/enter world", "/join", "结算这一轮", "X-card", "@"]) {
    assert.match(guideText, new RegExp(keyword.replace("/", "\\/")));
  }
});
