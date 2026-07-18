import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import test from "node:test";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const readIfExists = (path) => {
  try {
    return read(path);
  } catch {
    return "";
  }
};
const appSource = read("./App.tsx");
const platformRouteSource = readIfExists("./routes/PlatformRoutes.tsx");
const workbenchRouteSource = readIfExists("./routes/WorkbenchRoute.tsx");
const clientSource = read("./api/client.ts");
const platformSources = readdirSync(new URL("./components/platform/", import.meta.url), { withFileTypes: true })
  .filter((entry) => entry.isFile() && entry.name.endsWith(".tsx"))
  .map((entry) => ({ name: entry.name, source: read(`./components/platform/${entry.name}`) }));
const worksSource = platformSources.find((entry) => entry.name === "WorksPage.tsx")?.source ?? "";
const navigationSources = [
  appSource,
  read("./components/HomePage.tsx"),
  ...platformSources
    .filter((entry) => entry.name !== "WorksPage.tsx")
    .map((entry) => entry.source),
];

test("App uses a declarative browser router and the workbench route remounts state by session", () => {
  assert.match(appSource, /createBrowserRouter/);
  assert.match(appSource, /<RouterProvider router=\{router\}/);
  assert.match(appSource, /path:\s*"\/platform\/\*"/);
  assert.match(appSource, /path:\s*"\/build-workbench\/:sessionId"/);
  assert.match(workbenchRouteSource, /key=\{sessionId\}/);
});

test("reserved build-workbench service paths keep the home fallback", () => {
  assert.match(appSource, /parseAppRoute\(location\.pathname\)/);
  assert.match(appSource, /route\.kind\s*===\s*"workbench"/);
  assert.match(appSource, /route\.kind\s*===\s*"workbench"[\s\S]*?<WorkbenchRoute\s*\/>[\s\S]*?<HomePage\s*\/>/);
});

test("parameterized platform pages remount at resource identity boundaries", () => {
  assert.match(platformRouteSource, /<TablesPage key=\{routeInstanceKey\(route\)\}/);
  assert.match(platformRouteSource, /<TableRecordPage key=\{routeInstanceKey\(route\)\}/);
  assert.match(platformRouteSource, /<SeriesHomePage key=\{routeInstanceKey\(route\)\}/);
  assert.match(platformRouteSource, /className="platform-series-detail" key=\{routeInstanceKey\(route\)\}/);
  assert.match(platformRouteSource, /<AuthorRecordsPage key=\{routeInstanceKey\(route\)\}/);
});

test("internal platform and workbench navigation stays inside the SPA", () => {
  for (const source of [...navigationSources, worksSource, platformRouteSource, workbenchRouteSource]) {
    assert.doesNotMatch(source, /window\.location\.href\s*=/);
  }

  for (const source of navigationSources) {
    assert.doesNotMatch(source, /<a\b/);
  }

  const artifactAnchor = /<a\b[\s\S]*?href=\{`\/platform\/api\/author\/artifacts\/by-version\/[\s\S]*?<\/a>/;
  assert.match(worksSource, artifactAnchor);
  assert.doesNotMatch(worksSource.replace(artifactAnchor, ""), /<a\b/);
});

test("owner token consumption keeps its one-time replaceState flow", () => {
  assert.match(clientSource, /new URL\(window\.location\.href\)/);
  assert.match(clientSource, /ownerTokenConsumption/);
  assert.match(clientSource, /window\.history\.replaceState/);
  assert.match(clientSource, /url\.searchParams\.delete\("token"\)/);
});
