import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const appSource = await readFile(new URL("./App.tsx", import.meta.url), "utf8");

test("platform and workbench shells cross real dynamic import boundaries", () => {
  assert.match(appSource, /import\("\.\/routes\/PlatformRoutes(?:\.tsx)?"\)/);
  assert.match(appSource, /import\("\.\/routes\/WorkbenchRoute(?:\.tsx)?"\)/);
  assert.doesNotMatch(appSource, /from\s+["']\.\/components\/platform\//);
  assert.doesNotMatch(appSource, /from\s+["']\.\/components\/shell\/WorkbenchShell/);
});

test("route loading uses the centralized accessible screen guard", () => {
  assert.match(appSource, /workbenchCopy\.routeLoading/);
  assert.match(appSource, /className="screen-guard"/);
  assert.match(appSource, /role="status"/);
});
