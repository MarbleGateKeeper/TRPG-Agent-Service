import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const page = await readFile(new URL("./ReleaseConfirmationPage.tsx", import.meta.url), "utf8").catch(() => "");
const api = await readFile(new URL("../../api/platformAuthor.ts", import.meta.url), "utf8");
const routes = await readFile(new URL("../../routes/PlatformRoutes.tsx", import.meta.url), "utf8");
const copy = await readFile(new URL("../../copy.ts", import.meta.url), "utf8");
const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;

test("release confirmation page uses shared detail, form, and feedback foundations", () => {
  assert.match(page, /foundation\/DetailView/);
  assert.match(page, /foundation\/FormField/);
  assert.match(page, /useToast/);
  assert.match(page, /createLatestRequestGate/);
  assert.match(page, /findReleaseTarget/);
  assert.match(page, /ruleStackPackages/);
  assert.match(page, /backgroundStackPackages/);
  assert.doesNotMatch(page, HARDCODED_CJK);
});

test("release confirmation page patches the correct version and handles locked state", () => {
  assert.match(page, /platformAuthor\.updateScenarioVersionParameters/);
  assert.match(page, /platformAuthor\.updateContentPackageVersionParameters/);
  assert.match(page, /version_params_locked/);
  assert.match(page, /parametersLocked/);
  assert.match(page, /showToast/);
  assert.match(api, /function updateScenarioVersionParameters/);
  assert.match(api, /function updateContentPackageVersionParameters/);
  assert.match(api, /"PATCH"/);
});

test("release confirmation route is creator-only without a new navigation item", () => {
  assert.match(routes, /ReleaseConfirmationPage/);
  assert.match(routes, /route\.page === "release-confirmation"/);
  assert.match(routes, /canAccessPlatformPage\(route\.page, account\.canCreate\)/);
  assert.doesNotMatch(routes, /copy\.nav\.release/);
});

test("release confirmation copy is centralized", () => {
  assert.match(copy, /releaseConfirmation:\s*\{/);
  for (const key of [
    "title",
    "migrationNotes",
    "minPlayers",
    "maxPlayers",
    "majorUpgrade",
    "preservePrevious",
    "locked",
    "invalidPlayerRange",
    "saveSuccess",
  ]) {
    assert.match(copy, new RegExp(`${key}:`));
  }
});
