import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const platformDirectory = new URL(".", import.meta.url);
const platformPath = fileURLToPath(platformDirectory);
const source = (name) => readFileSync(new URL(name, platformDirectory), "utf8");
const tablesSource = source("TablesPage.tsx");
const consoleSource = source("TableConsolePage.tsx");
const worksSource = source("WorksPage.tsx");
const authorApiSource = readFileSync(new URL("../../api/platformAuthor.ts", import.meta.url), "utf8");
const apiSource = readFileSync(new URL("../../api/platformTables.ts", import.meta.url), "utf8");
const copySource = readFileSync(new URL("../../copy.ts", import.meta.url), "utf8");
const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;

function componentFunction(name) {
  const marker = `  async function ${name}`;
  const start = tablesSource.indexOf(marker);
  assert.notEqual(start, -1, `${name} must exist`);
  const next = tablesSource.indexOf("\n  async function ", start + marker.length);
  return tablesSource.slice(start, next === -1 ? tablesSource.length : next);
}

test("preparation source exposes the node workflow and synchronous assist", () => {
  for (const operation of ["usableNodes", "enterWithNode", "updateWorkingCopy", "upgradeOptions", "adapt", "cardAssistHistory", "sendCardAssist", "saveSafety", "forkCard"]) {
    assert.match(apiSource, new RegExp(`function ${operation}`));
  }
  for (const operation of ["enterWithNode", "updateWorkingCopy", "upgradeOptions", "adapt", "sendCardAssist", "saveSafety", "forkCard"]) {
    assert.match(tablesSource, new RegExp(`platformTables\\.${operation}`));
  }
  assert.match(tablesSource, /needsAdaptation/);
  assert.match(tablesSource, /expectedRevision/);
  assert.match(tablesSource, /migrationSteps/);
  assert.match(consoleSource, /safetyMerged/);
  assert.match(consoleSource, /reloadToken/);
  assert.match(consoleSource, /fitnessIssues/);
  assert.match(tablesSource, /cause\.detail/);
  assert.match(tablesSource, /setFitnessIssues/);
  assert.match(tablesSource, /card_unfit[\s\S]*setReloadToken/);
  assert.doesNotMatch(tablesSource, /fitnessIssues\.length === 0/);
  assert.match(tablesSource, /nextPreparation\?\.seat\.fitnessBlocked/);
  assert.match(tablesSource, /setFitnessIssues\(nextPreparation\?\.seat\.fitnessBlocked/);
  assert.match(tablesSource, /sendCardAssist\(tableId, copy\.adaptationPrompt, \{ targetVersionId, expectedRevision: workingCopy\.revision \}\)/);
  assert.match(tablesSource, /packageVersionLabel\(entry\.name, entry\.version, entry\.majorUpgrade\)/);
  assert.match(tablesSource, /node\.versionSpectrum/);
  assert.match(tablesSource, /scenarioVersionLabel\(node\.versionSpectrum\.scenarioVersion\.version\)/);
  assert.match(tablesSource, /node\.versionSpectrum\.ruleStack\.map/);
  assert.match(tablesSource, /node\.versionSpectrum\.backgroundStack\.map/);
  assert.match(tablesSource, /copy\.versionSpectrumUnavailable/);
  assert.doesNotMatch(tablesSource, /\$\{entry\.name\} v\$\{entry\.version/);
  assert.match(apiSource, /targetVersionId/);
  assert.match(apiSource, /expectedRevision/);
  assert.match(apiSource, /ruleVersion: VersionPackage \| null/);
  assert.match(apiSource, /scenarioVersionId: string \| null/);
  assert.match(apiSource, /versionSpectrum: VersionSpectrum \| null/);
  assert.match(worksSource, /versionSpectrum/);
  assert.match(authorApiSource, /versionSpectrum/);
  for (const literal of ["Pinned version spectrum", "Scenario v", " · major"]) {
    assert.doesNotMatch(tablesSource, new RegExp(literal.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
    assert.doesNotMatch(consoleSource, new RegExp(literal.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
    assert.doesNotMatch(worksSource, new RegExp(literal.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
  }
  for (const kind of ["created", "settled", "aborted", "departed", "died", "major-fork"]) {
    assert.doesNotMatch(tablesSource, new RegExp(`node\\.kind[^\\n]*${kind}`));
  }
  assert.match(copySource, /packageVersionLabel/);
  assert.match(copySource, /nodeMetadataLabel/);
  assert.match(copySource, /unboundRuleVersion/);
  assert.match(copySource, /versionSpectrumUnavailable/);
});

test("platform TSX sources contain no hardcoded CJK text", () => {
  const files = readdirSync(new URL(".", import.meta.url)).filter((name) => name.endsWith(".tsx"));
  for (const file of files) {
    assert.doesNotMatch(readFileSync(join(platformPath, file), "utf8"), HARDCODED_CJK, file);
  }
});

test("preparation auxiliary reads preserve session and error boundaries", () => {
  const migrationSource = componentFunction("loadMigration");
  assert.match(migrationSource, /if \(sessionLost\(cause\)\)[\s\S]*onLoggedOut\(\)/);

  for (const name of ["proposeAdaptation", "sendAssist"]) {
    assert.doesNotMatch(componentFunction(name), /cardAssistHistory/);
  }
});

test("assistant draft editor controls the working-copy draft it updates", () => {
  assert.match(
    tablesSource,
    /copy\.assistDraft[\s\S]*onChange=\{\(event\) => setWorkingDraft\(event\.target\.value\)\}[\s\S]*value=\{workingDraft\}/,
  );
});

test("assistant drafts hydrate the working-copy editor used for adaptation", () => {
  const helperStart = tablesSource.indexOf("  function applyAssistDraft");
  assert.notEqual(helperStart, -1, "applyAssistDraft must exist");
  const helperEnd = tablesSource.indexOf("\n  async function load", helperStart);
  assert.notEqual(helperEnd, -1, "applyAssistDraft must end before load");
  const helperSource = tablesSource.slice(helperStart, helperEnd);
  assert.match(
    helperSource,
    /setAssistDraft[\s\S]*setWorkingDraft/,
  );
  assert.match(componentFunction("load"), /applyAssistDraft\(history\.cardDraft\)/);
  assert.match(componentFunction("proposeAdaptation"), /applyAssistDraft\(result\.cardDraft\)/);
  assert.match(componentFunction("sendAssist"), /applyAssistDraft\(result\.cardDraft\)/);
  assert.match(componentFunction("confirmAdaptation"), /JSON\.parse\(workingDraft\)/);
});

test("adaptation choices are scoped to the current working-copy context", () => {
  assert.match(tablesSource, /const adaptationContextKey =/);
  assert.match(tablesSource, /workingCopy\?\.sourceNodeId/);
  assert.match(tablesSource, /workingCopy\?\.contextRevision/);
  assert.match(
    tablesSource,
    /useEffect\(\(\) => \{[\s\S]*setTargetVersionId\(""\)[\s\S]*setMigrationSteps\(\[\]\)[\s\S]*\}, \[adaptationContextKey\]\)/,
  );
  assert.match(componentFunction("loadMigration"), /adaptationContextKeyRef\.current/);
});
