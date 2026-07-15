import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";


const platformDirectory = new URL(".", import.meta.url);
const platformPath = fileURLToPath(platformDirectory);
const readOptional = (url) => existsSync(url) ? readFileSync(url, "utf8") : "";
const pageSource = readOptional(new URL("./CardLibraryPage.tsx", import.meta.url));
const apiSource = readOptional(new URL("../../api/platformCards.ts", import.meta.url));
const appSource = readFileSync(new URL("../../App.tsx", import.meta.url), "utf8");
const copySource = readFileSync(new URL("../../copy.ts", import.meta.url), "utf8");
const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;


function functionSource(name) {
  const marker = `  async function ${name}`;
  const start = pageSource.indexOf(marker);
  assert.notEqual(start, -1, `${name} must exist`);
  const next = pageSource.indexOf("\n  async function ", start + marker.length);
  return pageSource.slice(start, next === -1 ? pageSource.length : next);
}


function tsxFiles(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) {
      return tsxFiles(path);
    }
    return entry.name.endsWith(".tsx") ? [path] : [];
  });
}


test("App exposes the authenticated card library route and navigation unconditionally", () => {
  assert.match(appSource, /import CardLibraryPage from "\.\/components\/platform\/CardLibraryPage"/);
  assert.match(appSource, /const showCards = window\.location\.pathname === "\/platform\/cards"/);
  assert.match(appSource, /showCards \? \(\s*<CardLibraryPage onLoggedOut=\{loggedOut\} \/>/);

  const cardNavigation = appSource.match(/<a href="\/platform\/cards">\{copy\.nav\.cards\}<\/a>/)?.[0] ?? "";
  assert.ok(cardNavigation, "card navigation must exist");
  assert.doesNotMatch(cardNavigation, /canCreate|tableId|table/);
  assert.match(copySource, /nav:\s*\{[\s\S]*cards:/);
});


test("CardLibraryPage starts independent owner-card and scenario reads in parallel", () => {
  assert.match(
    pageSource,
    /Promise\.all\(\[\s*platformCards\.list\(\),\s*platformCards\.visibleScenarios\(\),?\s*\]\)/,
  );
  assert.match(pageSource, /platformCards\.scenario\(targetScenarioId\)/);
  assert.match(pageSource, /\}, \[targetScenarioId\]\)/);
  assert.doesNotMatch(pageSource, /await platformCards\.list\(\)[\s\S]{0,120}await platformCards\.visibleScenarios\(\)/);
});


test("CardLibraryPage exposes lineage and every manual fork control", () => {
  for (const token of [
    "card.id",
    "card.forkedFrom",
    "card.retired",
    "copy.sourceCard",
    "copy.targetScenario",
    "copy.targetScenarioVersion",
    "copy.targetRule",
    "copy.name",
    "copy.sheet",
  ]) {
    assert.match(pageSource, new RegExp(token.replaceAll(".", "\\.")), token);
  }
  assert.match(pageSource, /JSON\.stringify\(card\.sheet, null, 2\)/);
  assert.doesNotMatch(pageSource, /Object\.assign\([^\n]*card|card\.sheet\s*=|selectedSource\.sheet\s*=/);

  const interactiveTags = pageSource.match(/<(?:select|input|textarea|button)\b[\s\S]*?>/g) ?? [];
  assert.ok(interactiveTags.length >= 7, "all fork controls must be interactive");
  for (const tag of interactiveTags) {
    assert.match(tag, /disabled=\{[^}]*busy/, tag);
  }
});


test("CardLibraryPage parses object-only JSON and submits exact target context", () => {
  assert.match(pageSource, /const parsed: unknown = JSON\.parse\(value\)/);
  assert.match(pageSource, /parsed === null/);
  assert.match(pageSource, /Array\.isArray\(parsed\)/);
  assert.match(pageSource, /typeof parsed !== "object"/);

  const submitSource = functionSource("submit");
  assert.match(submitSource, /if \(busy\) \{\s*return;/);
  assert.match(
    submitSource,
    /platformCards\.fork\(sourceCardId, \{\s*targetScenarioVersionId,\s*targetRuleVersionRef,\s*name,\s*sheet,?\s*\}\)/,
  );
  assert.doesNotMatch(submitSource, /seriesId|sourceCardId\s*:/);

  const inputType = apiSource.match(/export type ForkCardInput = \{[\s\S]*?\n\};/)?.[0] ?? "";
  for (const field of ["targetScenarioVersionId", "targetRuleVersionRef", "name", "sheet"]) {
    assert.match(inputType, new RegExp(`${field}:`));
  }
  assert.doesNotMatch(inputType, /seriesId|sourceCardId/);
  assert.match(apiSource, /`\/platform\/api\/cards\/\$\{encodeURIComponent\(sourceCardId\)\}\/fork`/);
});


test("CardLibraryPage reloads cards after success and preserves platform failure conventions", () => {
  const submitSource = functionSource("submit");
  const fork = submitSource.indexOf("await platformCards.fork");
  const reload = submitSource.indexOf("await platformCards.list()");
  const success = submitSource.indexOf("setSuccess(true)");
  assert.ok(fork >= 0 && fork < reload && reload < success);

  assert.match(pageSource, /cause instanceof PlatformAuthError && cause\.status === 401/);
  assert.match(pageSource, /onLoggedOut\(\)/);
  assert.match(pageSource, /card_fork_target_invalid/);
  assert.match(pageSource, /not_found/);
  assert.match(pageSource, /copy\.errors\.targetInvalid/);
  assert.match(pageSource, /copy\.errors\.notFound/);
  assert.match(pageSource, /copy\.errors\.actionFailed/);
  assert.match(copySource, /cards:\s*\{[\s\S]*success:/);
  assert.doesNotMatch(copySource, /cards:\s*\{[\s\S]*success:[^\n]*(adapted|fit|ready|table)/i);
});


test("platformCards preserves credentials and structured errors", () => {
  for (const operation of ["list", "visibleScenarios", "scenario", "fork"]) {
    assert.match(apiSource, new RegExp(`export function ${operation}`));
  }
  assert.match(apiSource, /credentials:\s*"include"/);
  assert.match(apiSource, /throw new PlatformAuthError\(message, response\.status, detail\)/);
  assert.match(apiSource, /"\/platform\/api\/library\/scenarios"/);
});


test("all TSX sources contain no hardcoded CJK text", () => {
  assert.ok(pageSource, "CardLibraryPage.tsx must exist");
  for (const file of [...tsxFiles(platformPath), fileURLToPath(new URL("../../App.tsx", import.meta.url))]) {
    assert.doesNotMatch(readFileSync(file, "utf8"), HARDCODED_CJK, file);
  }
});
