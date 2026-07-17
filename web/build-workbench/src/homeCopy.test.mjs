import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { workbenchCopy } from "./copy.ts";

const homePageSource = readFileSync(
  new URL("./components/HomePage.tsx", import.meta.url),
  "utf8",
);

test("home copy preserves platform entry, creation flow, and custody sections", () => {
  assert.equal(workbenchCopy.home.title, "手稿工坊");
  assert.match(workbenchCopy.home.hero, /黑门平台/);
  assert.equal(workbenchCopy.home.botSteps.length, 3);
  assert.deepEqual(
    workbenchCopy.home.botSteps.map((step) => step.title),
    ["登录平台", "打开创作工作台", "发布并开桌"],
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
  for (const keyword of ["/登录", "/开桌", "/邀请", "/开始", "/结团", "记录馆", "X-card", "@"]) {
    assert.match(guideText, new RegExp(keyword.replace("/", "\\/")));
  }
  for (const retired of [
    "/create world",
    "/build world",
    "/start world",
    "/prepare world",
    "/enter world",
  ]) {
    assert.doesNotMatch(guideText, new RegExp(retired.replace("/", "\\/")));
  }
});

test("rendered home page contains no retired command examples", () => {
  assert.deepEqual(workbenchCopy.home.commandExamples, [
    "/登录",
    "/开桌",
    "/开始",
    "/结团",
  ]);
  assert.match(homePageSource, /home\.commandExamples\.map/);
  for (const retired of [
    "/create world",
    "/build world",
    "/start world",
    "/prepare world",
    "/enter world",
  ]) {
    assert.doesNotMatch(homePageSource, new RegExp(retired.replace("/", "\\/")));
  }
});
