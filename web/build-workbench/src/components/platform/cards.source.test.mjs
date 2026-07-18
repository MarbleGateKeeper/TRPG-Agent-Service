import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { aggregateStyleSource, loadStyleGraph } from "../../styles.test-helpers.mjs";


const platformDirectory = new URL(".", import.meta.url);
const platformPath = fileURLToPath(platformDirectory);
const readOptional = (url) => existsSync(url) ? readFileSync(url, "utf8") : "";
const pageSource = readOptional(new URL("./CardLibraryPage.tsx", import.meta.url));
const detailPageSource = readOptional(new URL("./CardDetailPage.tsx", import.meta.url));
const apiSource = readOptional(new URL("../../api/platformCards.ts", import.meta.url));
const appSource = readFileSync(new URL("../../routes/PlatformRoutes.tsx", import.meta.url), "utf8");
const copySource = readFileSync(new URL("../../copy.ts", import.meta.url), "utf8");
const stylesSource = aggregateStyleSource(await loadStyleGraph(new URL("../../styles.css", import.meta.url)));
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
  assert.match(appSource, /import CardLibraryPage from "\.\.\/components\/platform\/CardLibraryPage/);
  assert.match(appSource, /route\.page === "cards"/);
  assert.match(appSource, /return <CardLibraryPage onLoggedOut=\{loggedOut\} \/>/);

  const cardNavigation = appSource.match(/<Link to="\/platform\/cards">\{copy\.nav\.cards\}<\/Link>/)?.[0] ?? "";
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


test("CardLibraryPage exposes owner metadata actions with destructive confirmation", () => {
  assert.match(pageSource, /ConfirmDialog/);
  assert.match(pageSource, /platformCards\.updateMetadata/);
  assert.match(pageSource, /copy\.rename/);
  assert.match(pageSource, /copy\.retire/);
  assert.match(pageSource, /copy\.unretire/);
  assert.match(pageSource, /destructive/);
  assert.match(apiSource, /export function updateMetadata/);
  assert.match(apiSource, /method: "PATCH"/);
});


test("CardDetailPage is read-only, renders lineage and keeps fork navigation", () => {
  assert.ok(detailPageSource, "CardDetailPage.tsx must exist");
  assert.match(detailPageSource, /platformCards\.detail/);
  assert.match(detailPageSource, /DetailView/);
  assert.match(detailPageSource, /experienceChapters/);
  assert.match(detailPageSource, /nodes/);
  assert.match(detailPageSource, /to="\/platform\/cards"/);
  assert.doesNotMatch(detailPageSource, /<textarea|<input|onChange=|updateMetadata/);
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
  assert.ok(fork >= 0 && fork < success && success < reload);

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


test("fork success is reconciled before an independent refresh failure", () => {
  const submitSource = functionSource("submit");
  const fork = submitSource.indexOf("await platformCards.fork");
  const localMerge = submitSource.indexOf("reconcileCards(current, createdCard)");
  const reload = submitSource.indexOf("await platformCards.list()");
  assert.ok(fork >= 0 && fork < localMerge && localMerge < reload);
  assert.match(pageSource, /function reconcileCards/);
  assert.match(submitSource, /setSuccess\(true\)[\s\S]*await platformCards\.list\(\)/);
  assert.match(submitSource, /copy\.errors\.refreshFailed/);
  assert.doesNotMatch(submitSource.slice(reload), /copy\.errors\.actionFailed/);
  assert.match(submitSource, /sessionLost\(cause\)[\s\S]*onLoggedOut\(\)[\s\S]*refreshFailed/);
  assert.match(copySource, /refreshFailed:/);
});


test("target rule options retain exact IDs while displaying package labels", () => {
  assert.match(pageSource, /selectedVersion\.ruleStack\.map/);
  assert.match(pageSource, /selectedVersion\.ruleStackPackages\.find/);
  assert.match(pageSource, /value=\{ruleId\}/);
  assert.match(pageSource, /copy\.packageVersionLabel/);
  assert.match(pageSource, /copy\.ruleVersionUnavailable/);
  assert.doesNotMatch(pageSource, /<option[^>]*>\{ruleId\}<\/option>/);
  assert.match(copySource, /ruleVersionUnavailable:/);
});


test("card-library CSS contains long metadata and control labels", () => {
  assert.match(pageSource, /className="platform-workspace platform-card-library"/);
  assert.match(pageSource, /className="platform-card-library-card-meta"/);
  assert.match(pageSource, /className="platform-card-library-select"/);
  assert.match(
    stylesSource,
    /\.platform-card-library-card-meta\s*\{[^}]*min-width:\s*0;[^}]*overflow-wrap:\s*anywhere;?/s,
  );
  assert.match(
    stylesSource,
    /\.platform-card-library-select\s*\{[^}]*width:\s*100%;[^}]*min-width:\s*0;[^}]*max-width:\s*100%;?/s,
  );
});


test("card-library reads and submits use distinct loading states and copy", () => {
  assert.match(pageSource, /const \[loading, setLoading\]/);
  assert.match(pageSource, /const \[targetLoading, setTargetLoading\]/);
  assert.match(pageSource, /const \[submitting, setSubmitting\]/);
  assert.match(pageSource, /const busy = loading \|\| targetLoading \|\| submitting/);
  assert.doesNotMatch(pageSource, /const \[busy, setBusy\]/);
  assert.match(pageSource, /copy\.loading/);
  assert.match(pageSource, /copy\.targetLoading/);
  assert.match(pageSource, /submitting \? copy\.busy : copy\.submit/);
  assert.match(pageSource, /initialLoadFailed/);
  assert.match(pageSource, /loading \? <p[^>]*>\{copy\.loading\}<\/p> : initialLoadFailed \? <button/);
  assert.match(pageSource, /copy\.retryLoad/);
  assert.match(pageSource, /setError\(copy\.loadFailed\)/);
  assert.match(copySource, /loadFailed: "卡库/);
  assert.match(copySource, /targetLoading:/);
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
