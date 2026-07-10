import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

test("backend decision agenda catalog entries carry Chinese titles", () => {
  const repoRoot = path.resolve(process.cwd(), "../..");
  const source = fs.readFileSync(
    path.join(repoRoot, "trpg_service/build_workbench/decision_agenda.py"),
    "utf8",
  );
  const scenarioBody = source.match(
    /SCENARIO_DECISION_CATALOG = \((?<body>[\s\S]*?)\r?\n\)\r?\n\r?\n_PACKAGE_TITLES/,
  )?.groups?.body;
  assert.ok(scenarioBody, "SCENARIO_DECISION_CATALOG not found");
  const scenarioEntries = [...scenarioBody.matchAll(/\{\r?\n(?<entry>[\s\S]*?)\r?\n    \}/g)]
    .map((match) => match.groups.entry)
    .filter((entry) => entry.includes('"kind":'));
  assert.ok(scenarioEntries.length >= 17, "scenario catalog entries not found");
  for (const entry of scenarioEntries) {
    const title = entry.match(/"title":\s*"(?<title>[^"]+)"/)?.groups?.title;
    assert.ok(title && /[\u4e00-\u9fff]/.test(title), `missing Chinese title in ${entry}`);
  }

  const packageTitleBody = source.match(/_PACKAGE_TITLES = \{(?<body>[\s\S]*?)\r?\n\}/)?.groups?.body;
  assert.ok(packageTitleBody, "_PACKAGE_TITLES not found");
  const packageTitles = [...packageTitleBody.matchAll(/"[^"]+":\s*"(?<title>[^"]+)"/g)].map(
    (match) => match.groups.title,
  );
  assert.ok(packageTitles.length >= 9, "package agenda titles not found");
  assert.deepEqual(
    packageTitles.filter((title) => !/[\u4e00-\u9fff]/.test(title)),
    [],
  );
});
