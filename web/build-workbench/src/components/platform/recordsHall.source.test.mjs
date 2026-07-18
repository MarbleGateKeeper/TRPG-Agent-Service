import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { aggregateStyleSource, loadStyleGraph } from "../../styles.test-helpers.mjs";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const seriesSource = read("./SeriesHomePage.tsx");
const tableSource = read("./TableRecordPage.tsx");
const personalSource = read("./PersonalRecordPage.tsx");
const authorSource = read("./AuthorRecordsPage.tsx");
const apiSource = read("../../api/platformRecords.ts");
const appSource = read("../../routes/PlatformRoutes.tsx");
const copySource = read("../../copy.ts");
const stylesSource = aggregateStyleSource(await loadStyleGraph(new URL("../../styles.css", import.meta.url)));
const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;

test("records client exposes all read-only records hall operations", () => {
  for (const operation of [
    "seriesHome",
    "tableRecord",
    "tableResource",
    "personalRecord",
    "authorScenarioTables",
    "authorSeriesCards",
  ]) {
    assert.match(apiSource, new RegExp(`function ${operation}`));
  }
  assert.match(apiSource, /credentials:\s*"include"/);
  assert.match(apiSource, /offset/);
  assert.match(apiSource, /limit/);
});

test("series home renders all four records sections and source links", () => {
  for (const token of ["encyclopedia", "timeline", "tables", "hallOfFame"]) {
    assert.match(seriesSource, new RegExp(token));
  }
  assert.match(seriesSource, /sourceTableHref/);
  assert.match(seriesSource, /item\.kind === "died"/);
  assert.match(seriesSource, /PlatformAuthError/);
  assert.match(seriesSource, /status === 401/);
  assert.match(seriesSource, /onLoggedOut\(\)/);
});

test("records pages preserve their read calls, logout handoff, and hidden-as-not-found presentation", () => {
  const contracts = [
    [seriesSource, /platformRecords\.seriesHome\(seriesId\)/, /copy\.loadFailed/],
    [tableSource, /platformRecords\.tableRecord\(tableId\)/, /copy\.notFound/],
    [personalSource, /platformRecords\.personalRecord\(\)/, /copy\.loadFailed/],
    [authorSource, /platformRecords\.authorScenarioTables\(scenarioId\)/, /copy\.notFound/],
  ];
  for (const [source, readCall, failureCopy] of contracts) {
    assert.match(source, readCall);
    assert.match(source, /cause instanceof PlatformAuthError && cause\.status === 401/);
    assert.match(source, /onLoggedOut\(\)/);
    assert.match(source, failureCopy);
  }
  assert.match(authorSource, /platformRecords\.authorSeriesCards\(data\.scenario\.seriesId, search\)/);
});

test("table record reads each member incrementally without rendering author audit", () => {
  assert.match(tableSource, /platformRecords\.tableRecord/);
  assert.match(tableSource, /platformRecords\.tableResource/);
  assert.match(tableSource, /nextOffset/);
  assert.match(tableSource, /done/);
  assert.match(tableSource, /resources\.filter/);
  assert.match(tableSource, /snapshots/);
  assert.match(tableSource, /achievements/);
  assert.match(tableSource, /reopenHref/);
  assert.doesNotMatch(tableSource, /record\.audits/);
  assert.doesNotMatch(tableSource, /authorView/);
});

test("table record keeps the 2000-character plain-text reader as its only pre block", () => {
  assert.match(tableSource, /const PAGE_SIZE = 2_000/);
  assert.match(tableSource, /tableResource\(tableId, resource\.resourceId, offset, PAGE_SIZE\)/);
  assert.match(tableSource, /setText\(\(current\) => current \+ page\.text\)/);
  assert.match(tableSource, /setNextOffset\(page\.nextOffset\)/);
  assert.match(tableSource, /setDone\(page\.done\)/);
  assert.match(tableSource, /<pre>\{text \|\| copy\.emptyResource\}<\/pre>/);
  assert.equal(tableSource.match(/<pre\b/g)?.length ?? 0, 1);
});

test("records hall structures every JSON detail with DetailView", () => {
  for (const source of [seriesSource, tableSource, personalSource, authorSource]) {
    assert.match(source, /foundation\/DetailView/);
    assert.doesNotMatch(source, /JSON\.stringify/);
  }
  for (const source of [seriesSource, personalSource, authorSource]) {
    assert.doesNotMatch(source, /<pre\b/);
  }

  assert.match(personalSource, /<DetailView[^>]*value=\{card\.sheet\}/);
  assert.match(personalSource, /<DetailView[^>]*value=\{node\.experience\}/);
  assert.match(tableSource, /<DetailView[^>]*value=\{record\.settlement\.seatSummaries\}/);
  assert.match(tableSource, /<DetailView[^>]*value=\{snapshot\.sheet\}/);
  assert.match(seriesSource, /<DetailView[^>]*value=\{item\.stateDelta\}/);
  assert.match(authorSource, /<DetailView[^>]*value=\{item\.record\.audits\}/);
  assert.match(authorSource, /<DetailView[^>]*value=\{card\.sheet\}/);
  assert.match(authorSource, /<DetailView[^>]*value=\{chapter\.experience\}/);
});

test("personal record shows card trees, terminal distinctions, tables and awards", () => {
  assert.match(personalSource, /nodes/);
  assert.match(personalSource, /parentId/);
  assert.match(personalSource, /kind === "died"/);
  assert.match(personalSource, /kind === "aborted"/);
  assert.match(personalSource, /record\.tables/);
  assert.match(personalSource, /record\.achievements/);
  assert.match(personalSource, /changePasswordHref/);
});

test("author records isolates audit and provides proposal and NPC references", () => {
  assert.match(authorSource, /authorScenarioTables/);
  assert.match(authorSource, /authorSeriesCards/);
  assert.match(authorSource, /item\.record\?\.audits/);
  assert.match(authorSource, /proposalQueueHref/);
  assert.match(authorSource, /readOnly/);
  assert.match(authorSource, /chapters/);
});

test("App routes all records hall pages without creator-gating the series home", () => {
  for (const component of [
    "SeriesHomePage",
    "TableRecordPage",
    "PersonalRecordPage",
    "AuthorRecordsPage",
  ]) {
    assert.match(appSource, new RegExp(`<${component}`));
  }
  assert.match(appSource, /route\.page === "record"/);
  assert.match(appSource, /route\.page === "table-record"/);
  assert.match(appSource, /route\.page === "author-records"/);
  assert.doesNotMatch(appSource, /account\.canCreate\s*&&\s*seriesId !== null/);
});

test("records hall copy stays centralized and TSX stays free of CJK", () => {
  assert.match(copySource, /records:\s*\{/);
  for (const key of [
    "seriesHome",
    "tableRecord",
    "personalRecord",
    "authorRecords",
    "hallOfFame",
    "auditTrace",
    "npcSearch",
  ]) {
    assert.match(copySource, new RegExp(`${key}:`));
  }
  for (const source of [seriesSource, tableSource, personalSource, authorSource]) {
    assert.match(source, /workbenchCopy\.platform\.records/);
    assert.doesNotMatch(source, HARDCODED_CJK);
  }
});

test("records hall layout collapses to one column on mobile", () => {
  assert.match(stylesSource, /\.platform-records-grid\s*\{[^}]*grid-template-columns:/s);
  assert.match(
    stylesSource,
    /@media\s*\(max-width:\s*960px\)[\s\S]*?\.platform-records-grid\s*\{[^}]*grid-template-columns:\s*1fr;?/,
  );
  assert.match(stylesSource, /overflow-wrap:\s*anywhere/);
});
