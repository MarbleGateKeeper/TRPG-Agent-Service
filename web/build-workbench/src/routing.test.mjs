import assert from "node:assert/strict";
import test from "node:test";

import * as routing from "./routing.ts";

const { canAccessPlatformPage, parseAppRoute } = routing;

test("parseAppRoute recognizes every public, platform, and workbench URL", () => {
  const cases = [
    ["/", { kind: "home" }],
    ["/platform", { kind: "platform", page: "account" }],
    ["/platform/works", { kind: "platform", page: "works" }],
    [
      "/platform/author/releases/rule-package/package%201/version%201",
      {
        kind: "platform",
        page: "release-confirmation",
        productType: "rule-package",
        entityId: "package 1",
        versionId: "version 1",
      },
    ],
    ["/platform/tables", { kind: "platform", page: "tables", tableId: null }],
    ["/platform/tables/table%201", { kind: "platform", page: "tables", tableId: "table 1" }],
    ["/platform/tables/table%201/record", { kind: "platform", page: "table-record", tableId: "table 1" }],
    ["/platform/series/series%201", { kind: "platform", page: "series", seriesId: "series 1" }],
    ["/platform/series/series%201/manage", { kind: "platform", page: "series-manage", seriesId: "series 1" }],
    ["/platform/cards", { kind: "platform", page: "cards" }],
    ["/platform/cards/card%201", { kind: "platform", page: "card-detail", cardId: "card 1" }],
    ["/platform/record", { kind: "platform", page: "record" }],
    [
      "/platform/author/scenarios/scenario%201/records",
      { kind: "platform", page: "author-records", scenarioId: "scenario 1" },
    ],
    ["/build-workbench/session%201", { kind: "workbench", sessionId: "session 1" }],
  ];

  for (const [pathname, expected] of cases) {
    assert.deepEqual(parseAppRoute(pathname), expected, pathname);
  }
});

test("parseAppRoute sends malformed and unknown paths to their existing fallbacks", () => {
  for (const pathname of [
    "/platform/series",
    "/platform/series/%E0%A4%A",
    "/platform/series/series_1/extra",
    "/platform/tables/table_1/record/extra",
  ]) {
    assert.deepEqual(parseAppRoute(pathname), { kind: "platform", page: "account" }, pathname);
  }

  for (const pathname of [
    "/missing",
    "/build-workbench",
    "/build-workbench/api",
    "/build-workbench/assets",
    "/build-workbench/%E0%A4%A",
    "/build-workbench/session_1/extra",
  ]) {
    assert.deepEqual(parseAppRoute(pathname), { kind: "home" }, pathname);
  }
});

test("creator access protects works and series management without hiding shared routes", () => {
  for (const page of ["account", "tables", "table-record", "series", "cards", "card-detail", "record", "author-records"]) {
    assert.equal(canAccessPlatformPage(page, false), true, page);
  }
  for (const page of ["works", "series-manage", "release-confirmation"]) {
    assert.equal(canAccessPlatformPage(page, false), false, page);
    assert.equal(canAccessPlatformPage(page, true), true, page);
  }
});

test("route instance keys isolate every parameterized resource and list boundary", () => {
  assert.equal(typeof routing.routeInstanceKey, "function");
  const routeInstanceKey = routing.routeInstanceKey;
  const routes = [
    "/platform/tables",
    "/platform/cards/card_a",
    "/platform/cards/card_b",
    "/platform/tables/table_a",
    "/platform/tables/table_b",
    "/platform/tables/table_a/record",
    "/platform/tables/table_b/record",
    "/platform/series/series_a",
    "/platform/series/series_b",
    "/platform/series/series_a/manage",
    "/platform/series/series_b/manage",
    "/platform/author/scenarios/scenario_a/records",
    "/platform/author/scenarios/scenario_b/records",
    "/platform/author/releases/scenario/scenario_a/version_a",
    "/platform/author/releases/scenario/scenario_a/version_b",
  ].map(parseAppRoute);

  const keys = routes.map(routeInstanceKey);
  assert.equal(new Set(keys).size, keys.length);
});

test("route instance keys remain stable for the same resource", () => {
  assert.equal(typeof routing.routeInstanceKey, "function");
  const routeInstanceKey = routing.routeInstanceKey;
  for (const pathname of [
    "/platform/tables",
    "/platform/tables/table_a",
    "/platform/tables/table_a/record",
    "/platform/series/series_a",
    "/platform/series/series_a/manage",
    "/platform/author/scenarios/scenario_a/records",
    "/platform/author/releases/scenario/scenario_a/version_a",
  ]) {
    assert.equal(routeInstanceKey(parseAppRoute(pathname)), routeInstanceKey(parseAppRoute(pathname)));
  }
});
