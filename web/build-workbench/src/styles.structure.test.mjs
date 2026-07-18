import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import postcss from "postcss";

import { canonicalMediaParams, loadStyleGraph } from "./styles.test-helpers.mjs";

const expectedImports = [
  "./theme.css",
  "./styles/base.css",
  "./styles/home.css",
  "./styles/foundation.css",
  "./styles/platform.css",
  "./styles/workbench.css",
  "./styles/responsive.css",
];

const styleGraph = await loadStyleGraph();

function importsFor(root) {
  return root.nodes
    .filter((node) => node.type === "atrule" && node.name === "import")
    .map((rule) => rule.params.replace(/^['"]|['"]$/g, ""));
}

function atRuleContext(rule) {
  const context = [];
  for (let parent = rule.parent; parent && parent.type !== "root"; parent = parent.parent) {
    if (parent.type === "atrule") {
      context.unshift(`${parent.name} ${parent.params}`);
    }
  }
  return context.join(" > ");
}

test("styles.css is an ordered module entry with theme tokens first", () => {
  const entry = styleGraph.find(({ filename }) => filename === "styles.css");
  assert.ok(entry);
  assert.deepEqual(importsFor(entry.root), expectedImports);
  assert.equal(entry.root.nodes.every((node) => node.type === "atrule" && node.name === "import"), true);
  assert.deepEqual(
    new Set(styleGraph.map(({ filename }) => filename)),
    new Set(["styles.css", "theme.css", "base.css", "home.css", "foundation.css", "platform.css", "workbench.css", "responsive.css"]),
  );
});

test("exact selectors do not repeat in the same at-rule context", () => {
  const occurrences = new Map();
  for (const module of styleGraph) {
    module.root.walkRules((rule) => {
      for (const selector of postcss.list.comma(rule.selector)) {
        const key = `${atRuleContext(rule)}::${selector.trim()}`;
        const current = occurrences.get(key) ?? [];
        current.push(`${module.filename}:${rule.source.start.line}`);
        occurrences.set(key, current);
      }
    });
  }
  const duplicates = [...occurrences].filter(([, locations]) => locations.length > 1);
  assert.deepEqual(duplicates, []);
});

test("top-level exact selectors are defined once across modules", () => {
  const occurrences = new Map();
  for (const module of styleGraph) {
    for (const rule of module.root.nodes.filter((node) => node.type === "rule")) {
      for (const selector of postcss.list.comma(rule.selector)) {
        const normalized = selector.trim();
        const current = occurrences.get(normalized) ?? [];
        current.push(`${module.filename}:${rule.source.start.line}`);
        occurrences.set(normalized, current);
      }
    }
  }
  const duplicates = [...occurrences].filter(([, locations]) => locations.length > 1);
  assert.deepEqual(duplicates, []);
});

test("responsive.css is the only media owner and each breakpoint occurs once", () => {
  const mediaOccurrences = new Map();
  for (const module of styleGraph) {
    module.root.walkAtRules("media", (rule) => {
      assert.equal(module.filename, "responsive.css", `${module.filename}:${rule.source.start.line}`);
      const key = canonicalMediaParams(rule.params);
      const current = mediaOccurrences.get(key) ?? [];
      current.push(rule.source.start.line);
      mediaOccurrences.set(key, current);
    });
  }
  assert.deepEqual(
    [...mediaOccurrences].filter(([, lines]) => lines.length > 1),
    [],
  );
  for (const required of [
    "(max-width: 520px)",
    "(max-width: 900px)",
    "(max-width: 960px)",
    "(max-width: 1280px)",
    "(min-width: 901px)",
    "(max-width: 1180px) and (min-width: 901px)",
    "(pointer: coarse)",
    "(prefers-reduced-motion: reduce)",
  ]) {
    assert.equal(mediaOccurrences.has(canonicalMediaParams(required)), true, required);
  }
});

test("theme.css exclusively owns color literals and custom property definitions", () => {
  const colorLiteral = /(^|[\s:,])(?:#[0-9a-f]{3,8}\b|(?:rgb|hsl)a?\()/i;
  const violations = [];
  const customPropertyViolations = [];
  for (const module of styleGraph) {
    module.root.walkDecls((declaration) => {
      if (module.filename !== "theme.css" && colorLiteral.test(declaration.value)) {
        violations.push(`${module.filename}:${declaration.source.start.line}`);
      }
      if (module.filename !== "theme.css" && declaration.prop.startsWith("--")) {
        customPropertyViolations.push(`${module.filename}:${declaration.source.start.line}`);
      }
    });
  }
  assert.deepEqual(violations, []);
  assert.deepEqual(customPropertyViolations, []);
});

test("domain modules retain their shell selectors and share control language", () => {
  const sources = Object.fromEntries(styleGraph.map(({ filename, source }) => [filename, source]));
  assert.match(sources["home.css"] ?? "", /\.home-page\s*\{/);
  assert.match(sources["foundation.css"] ?? "", /\.confirm-dialog\s*\{/);
  assert.match(sources["platform.css"] ?? "", /\.platform-shell\s*\{/);
  assert.match(sources["workbench.css"] ?? "", /\.workbench-shell\s*\{/);
  assert.match(sources["base.css"] ?? "", /\.platform-primary-button,\s*\.primary-button\s*\{/s);
  assert.match(sources["base.css"] ?? "", /\.platform-secondary-button,\s*\.secondary-button\s*\{/s);
  assert.match(sources["base.css"] ?? "", /:is\(\.platform-field, \.form-field\)\s*\{/);
  assert.match(sources["base.css"] ?? "", /:is\(\.platform-field, \.form-field\)\s*>\s*:is\(input, select, textarea\)/);
  assert.doesNotMatch(sources["platform.css"] ?? "", /\.platform-field\s+(?:input|select|textarea)(?!\[type="file"\])/);
  assert.match(sources["base.css"] ?? "", /\.platform-error[^\{]*\.document-error/s);
});

test("design notes describe the shipped paper-light system", async () => {
  const notes = await readFile(new URL("../DESIGN_NOTES.md", import.meta.url), "utf8");
  assert.match(notes, /paper-light/i);
  assert.match(notes, /vermilion/i);
  assert.match(notes, /bamboo/i);
  assert.match(notes, /amber/i);
  assert.match(notes, /theme\.css/);
  assert.doesNotMatch(notes, /dark ink|cyan information rails|gold anchors/i);
});
