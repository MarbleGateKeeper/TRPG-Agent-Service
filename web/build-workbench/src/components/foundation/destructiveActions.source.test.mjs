import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const files = {
  app: "../../routes/WorkbenchRoute.tsx",
  interactionRoot: "../../App.tsx",
  tables: "../platform/TableConsolePage.tsx",
  tablesPreparation: "../platform/TablesPage.tsx",
  canon: "../platform/CanonTreePage.tsx",
  achievements: "../platform/AchievementsPage.tsx",
  works: "../platform/WorksPage.tsx",
  materials: "../doc/MaterialsTab.tsx",
};

async function load(path) {
  return readFile(new URL(path, import.meta.url), "utf8");
}

test("all destructive handlers await confirmation before issuing their API call", async () => {
  const source = Object.fromEntries(
    await Promise.all(Object.entries(files).map(async ([key, path]) => [key, await load(path)])),
  );
  assert.match(source.app, /restartWorkbench[\s\S]*?confirmAction[\s\S]*?archiveAndCreateWorkbench/);
  for (const component of [source.tables, source.works]) {
    assert.match(component, /runDestructive[\s\S]*?confirmAction[\s\S]*?run\(operation\)/);
  }
  for (const operation of ["overrideFitness", "decide", "revokeAchievement"]) {
    assert.match(source.tables, new RegExp(`runDestructive\\([^)]*[\\s\\S]{0,300}platformTables\\.${operation}`), operation);
  }
  assert.match(source.tablesPreparation, /runDestructive[\s\S]*?confirmAction[\s\S]*?run\(operation\)/);
  assert.match(
    source.tablesPreparation,
    new RegExp("runDestructive\\([^)]*[\\s\\S]{0,300}platformTables\\.overrideFitness"),
    "preparation overrideFitness",
  );
  for (const operation of ["revokeSubject", "archiveEvolutionProposal"]) {
    assert.match(source.works, new RegExp(`runDestructive\\([^)]*[\\s\\S]{0,300}platformAuthor\\.${operation}`), operation);
  }
  assert.match(source.canon, /deleteNode[\s\S]*?confirmAction[\s\S]*?deleteCanonNode/);
  assert.match(source.achievements, /deleteDefinition[\s\S]*?confirmAction[\s\S]*?deleteAchievement/);
  assert.match(source.materials, /removeMaterial[\s\S]*?confirmAction[\s\S]*?onRemove/);
  for (const component of Object.values(source)) {
    assert.doesNotMatch(component, /window\.(?:confirm|alert)/);
  }
});

test("destructive action failures retain page errors and also emit toast feedback", async () => {
  const source = Object.fromEntries(
    await Promise.all(Object.entries(files).map(async ([key, path]) => [key, await load(path)])),
  );
  for (const key of ["app", "tables", "canon", "achievements", "works", "materials"]) {
    assert.match(source[key], /useToast/);
  }
  for (const key of ["tables", "canon", "achievements", "works"]) {
    assert.match(source[key], /setError/);
  }
  assert.match(source.app, /setRestartError/);
  assert.match(source.app, /workbenchActionError/);
  assert.match(source.app, /workbench\.operationError/);
  assert.match(source.app, /actionError=\{workbenchActionError\}/);
  assert.match(source.materials, /const \[actionError, setActionError\] = useState\(""\)/);
  assert.match(source.materials, /removeMaterial[\s\S]*?setActionError\(""\)[\s\S]*?catch[\s\S]*?setActionError\(failureMessage\)/);
  assert.match(source.materials, /actionError\s*\?\s*\(?\s*<p className="document-error" role="alert">\{actionError\}<\/p>/);
  const removeHandler = source.materials.match(/async function removeMaterial[\s\S]*?\n  \}/)?.[0] ?? "";
  assert.doesNotMatch(removeHandler, /setMessage/);
  assert.match(source.interactionRoot, /<InteractionProviders/);
});

test("material removal blocks duplicate submissions until the action settles", async () => {
  const source = await load(files.materials);
  assert.match(source, /const \[actionBusy, setActionBusy\] = useState\(false\)/);
  assert.match(source, /const disabled = readOnly \|\| busy \|\| actionBusy/);
  assert.match(source, /removeMaterial[\s\S]*?if \(actionBusy\) \{[\s\S]*?return;[\s\S]*?\}/);
  assert.match(source, /confirmAction[\s\S]*?setActionBusy\(true\)[\s\S]*?try \{/);
  assert.match(source, /finally \{[\s\S]*?setActionBusy\(false\)[\s\S]*?\}/);
});

test("materials panel no longer exposes URL registration controls", async () => {
  const source = await load(files.materials);
  assert.doesNotMatch(source, /material-url-form/);
  assert.doesNotMatch(source, /onRegisterUrl/);
  assert.doesNotMatch(source, /materialUrlSubmit/);
});

test("materials panel no longer owns upload controls", async () => {
  const source = await load(files.materials);
  assert.doesNotMatch(source, /onUpload/);
  assert.doesNotMatch(source, /material-dropzone/);
  assert.doesNotMatch(source, /<Upload/);
});

test("referenced material rows expose kind, verification, last-read, and selected state", async () => {
  const source = await load(files.materials);
  assert.match(source, /materialKindLabel\(material\.kind\)/);
  assert.match(source, /materialVerification\(material\.status\)/);
  assert.match(source, /materialLastRead\(material\.lastRead\)/);
  assert.match(source, /material\.selected/);
});

test("seal material blockers open the referenced material list", async () => {
  const source = await load("../doc/WorkspacePane.tsx");
  assert.match(source, /material_expired/);
  assert.match(source, /unverified_selected_artifact/);
  assert.match(source, /selectTab\("materials"\)/);
});

test("new interaction copy remains centralized", async () => {
  const copy = await load("../../copy.ts");
  assert.match(copy, /interactions:\s*\{/);
  for (const key of [
    "confirmTitle",
    "confirmBody",
    "confirmAction",
    "cancelAction",
    "actionSucceeded",
    "actionFailed",
    "toastRegion",
    "toastClose",
    "detailEmptyObject",
    "detailEmptyArray",
    "detailNull",
  ]) {
    assert.match(copy, new RegExp(`${key}:`));
  }
});
