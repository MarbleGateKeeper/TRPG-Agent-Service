import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const worksSource = readFileSync(new URL("./WorksPage.tsx", import.meta.url), "utf8");
const apiSource = readFileSync(new URL("../../api/platformAuthor.ts", import.meta.url), "utf8");
const appSource = readFileSync(new URL("../../routes/PlatformRoutes.tsx", import.meta.url), "utf8");
const copySource = readFileSync(new URL("../../copy.ts", import.meta.url), "utf8");
const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;

test("works surfaces keep no author-facing memory search region", () => {
  for (const source of [worksSource, apiSource, copySource]) {
    assert.doesNotMatch(source, /memory-search|memorySearch|memoryQuery/);
  }
});

test("WorksPage exposes works, versions, grants, import, export, and workbench entry", () => {
  assert.match(worksSource, /platformAuthor\.works/);
  assert.match(worksSource, /contentPackages/);
  assert.match(worksSource, /scenarios/);
  assert.match(worksSource, /versions/);
  assert.match(worksSource, /setPublishLevel/);
  assert.match(worksSource, /grantSubject/);
  assert.match(worksSource, /revokeSubject/);
  assert.match(worksSource, /importPackage/);
  assert.match(worksSource, /openWorkbenchSession/);
  assert.match(worksSource, /by-version/);
  assert.match(worksSource, /releaseConfirmationPath/);
  assert.match(worksSource, /!version\.parametersLocked/);
  assert.match(worksSource, /versionPlayerRange\(version\.minPlayers/);
  assert.match(worksSource, /workbenchCopy\.platform\.contentModeLabel\(version\.contentMode\)/);
  assert.match(apiSource, /contentMode\?: ContentMode/);
  assert.doesNotMatch(worksSource, HARDCODED_CJK);
});

test("platform author client covers works management and targeted workbench sessions", () => {
  for (const operation of [
    "works",
    "createSeries",
    "createScenario",
    "createContentPackage",
    "setPublishLevel",
    "grantSubject",
    "revokeSubject",
    "importPackage",
    "openWorkbenchSession",
    "evolutionProposals",
    "adoptEvolutionProposal",
    "downgradeEvolutionProposal",
    "archiveEvolutionProposal",
  ]) {
    assert.match(apiSource, new RegExp(`function ${operation}`));
  }
  assert.match(apiSource, /PlatformAuthError/);
  assert.match(apiSource, /credentials:\s*"include"/);
  assert.doesNotMatch(apiSource, HARDCODED_CJK);
});

test("WorksPage migrates lost sessions to logout and App exposes creator navigation", () => {
  assert.match(worksSource, /PlatformAuthError/);
  assert.match(worksSource, /status === 401/);
  assert.match(worksSource, /onLoggedOut\(\)/);
  assert.match(appSource, /account\.canCreate/);
  assert.match(appSource, /<WorksPage/);
  assert.match(appSource, /copy\.nav\.works/);
  assert.doesNotMatch(appSource, HARDCODED_CJK);
});

test("works copy is centralized", () => {
  assert.match(copySource, /works:\s*\{/);
  for (const key of [
    "title",
    "seriesTitle",
    "scenariosTitle",
    "packagesTitle",
    "publishNew",
    "openWorkbench",
    "importAction",
    "grantAction",
    "revokeAction",
    "actionFailed",
    "importTooLarge",
    "importInvalid",
    "createTitle",
    "createType",
    "createSuccess",
    "seriesRequired",
    "invalidOverlay",
  ]) {
    assert.match(copySource, new RegExp(`${key}:`));
  }
});

test("WorksPage creates every approved author entity with shared form feedback", () => {
  assert.match(worksSource, /<FormField/);
  assert.match(worksSource, /buildWorkCreationRequest/);
  assert.match(worksSource, /platformAuthor\.createSeries/);
  assert.match(worksSource, /platformAuthor\.createScenario/);
  assert.match(worksSource, /platformAuthor\.createContentPackage/);
  assert.match(worksSource, /creationSupportsOverlay/);
  assert.match(worksSource, /showToast/);
  assert.match(worksSource, /await load\(\)/);
  assert.match(worksSource, /loadGeneration/);
  assert.doesNotMatch(worksSource, HARDCODED_CJK);
});

test("WorksPage guards double submits and distinguishes failure copy", () => {
  assert.match(worksSource, /disabled=\{busy/);
  assert.match(worksSource, /failureCopy/);
  assert.match(worksSource, /upload_too_large/);
  assert.match(worksSource, /\{error\}/);
});

test("WorksPage reviews settlement evolution proposals without hardcoded CJK", () => {
  assert.match(worksSource, /platformAuthor\.evolutionProposals/);
  assert.match(worksSource, /platformAuthor\.adoptEvolutionProposal/);
  assert.match(worksSource, /platformAuthor\.downgradeEvolutionProposal/);
  assert.match(worksSource, /platformAuthor\.archiveEvolutionProposal/);
  assert.match(worksSource, /proposal\.channel === "world"/);
  assert.doesNotMatch(worksSource, HARDCODED_CJK);
});
