import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const canonSource = readFileSync(new URL("./CanonTreePage.tsx", import.meta.url), "utf8");
const achievementsSource = readFileSync(new URL("./AchievementsPage.tsx", import.meta.url), "utf8");
const apiSource = readFileSync(new URL("../../api/platformAuthor.ts", import.meta.url), "utf8");
const appSource = readFileSync(new URL("../../routes/PlatformRoutes.tsx", import.meta.url), "utf8");
const routingSource = readFileSync(new URL("../../routing.ts", import.meta.url), "utf8");
const copySource = readFileSync(new URL("../../copy.ts", import.meta.url), "utf8");
const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;

test("CanonTreePage renders hierarchy and all author operations", () => {
  assert.match(canonSource, /parentId/);
  assert.match(canonSource, /paddingInlineStart/);
  assert.match(canonSource, /createCanonNode/);
  assert.match(canonSource, /setCanonOpenable/);
  assert.match(canonSource, /setMainline/);
  assert.match(canonSource, /deleteCanonNode/);
  assert.match(canonSource, /status === 409/);
  assert.match(canonSource, /setSeriesEvolutionProfile/);
  assert.doesNotMatch(canonSource, HARDCODED_CJK);
});

test("AchievementsPage manages series and scenario definitions and profiles", () => {
  assert.match(achievementsSource, /scopeType/);
  assert.match(achievementsSource, /conditionText/);
  assert.match(achievementsSource, /hidden/);
  assert.match(achievementsSource, /createAchievement/);
  assert.match(achievementsSource, /deleteAchievement/);
  assert.match(achievementsSource, /setScenarioEvolutionProfile/);
  assert.doesNotMatch(achievementsSource, HARDCODED_CJK);
});

test("canon and achievement pages migrate 401 sessions to logout", () => {
  for (const source of [canonSource, achievementsSource]) {
    assert.match(source, /PlatformAuthError/);
    assert.match(source, /status === 401/);
    assert.match(source, /onLoggedOut\(\)/);
  }
});

test("platform author client and App route the series detail surface", () => {
  for (const operation of [
    "canonTree",
    "createCanonNode",
    "setCanonOpenable",
    "setMainline",
    "deleteCanonNode",
    "achievements",
    "createAchievement",
    "deleteAchievement",
    "setSeriesEvolutionProfile",
    "setScenarioEvolutionProfile",
  ]) {
    assert.match(apiSource, new RegExp(`function ${operation}`));
  }
  assert.match(appSource, /<CanonTreePage/);
  assert.match(appSource, /<AchievementsPage/);
  assert.match(appSource, /route\.page === "series-manage"/);
  assert.match(appSource, /canAccessPlatformPage\(route\.page, account\.canCreate\)/);
  assert.match(routingSource, /decodeURIComponent/);
  assert.doesNotMatch(appSource, HARDCODED_CJK);
});

test("canon and achievement copy is centralized", () => {
  assert.match(copySource, /canon:\s*\{/);
  assert.match(copySource, /achievements:\s*\{/);
  for (const key of ["conflict", "createNode", "advanceMainline", "hidden", "condition"] ) {
    assert.match(copySource, new RegExp(`${key}:`));
  }
});
