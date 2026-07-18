import { readFile } from "node:fs/promises";
import path from "node:path";

import postcss from "postcss";

const IMPORT_PATH = /^['"](.+?)['"]$/;

export async function loadStyleGraph(entryUrl = new URL("./styles.css", import.meta.url)) {
  const modules = [];
  const visited = new Set();

  async function visit(url) {
    const filename = path.basename(url.pathname);
    const identity = url.href;
    if (visited.has(identity)) {
      return;
    }
    visited.add(identity);
    const source = await readFile(url, "utf8");
    const root = postcss.parse(source, { from: url.pathname });
    modules.push({ filename, source, root, url });
    for (const rule of root.nodes.filter((node) => node.type === "atrule" && node.name === "import")) {
      const match = rule.params.match(IMPORT_PATH);
      if (match) {
        await visit(new URL(match[1], url));
      }
    }
  }

  await visit(entryUrl);
  return modules;
}

export function aggregateStyleSource(modules) {
  return modules.map(({ source }) => source).join("\n");
}

export function canonicalMediaParams(params) {
  return params
    .split(/\s+and\s+/i)
    .map((part) => part.trim())
    .sort()
    .join(" and ");
}
