export type DetailGuard = "cycle" | "max-depth";
export type DetailNodeKind = "object" | "array" | "string" | "number" | "boolean" | "null" | "guard";

export interface DetailNode {
  kind: DetailNodeKind;
  path: string;
  key: string | number | null;
  value?: string | number | boolean;
  guard?: DetailGuard;
  children: DetailNode[];
  empty: boolean;
}

export interface DetailNormalizationOptions {
  maxDepth?: number;
}

export const DEFAULT_DETAIL_MAX_DEPTH = Number.POSITIVE_INFINITY;

type DetailPathSegment =
  | { kind: "property"; key: string }
  | { kind: "index"; index: number };

interface DetailPathRef {
  parent: DetailPathRef | null;
  segment: DetailPathSegment | null;
  cached?: string;
}

interface VisitFrame {
  phase: "visit";
  value: unknown;
  pathRef: DetailPathRef;
  key: string | number | null;
  depth: number;
  target: DetailNode[];
  index: number;
}

interface ExitFrame {
  phase: "exit";
  value: object;
}

type NormalizationFrame = VisitFrame | ExitFrame;

function rootPathRef(path: string): DetailPathRef {
  return { parent: null, segment: null, cached: path };
}

function propertyPathRef(parent: DetailPathRef, key: string): DetailPathRef {
  return { parent, segment: { kind: "property", key } };
}

function indexPathRef(parent: DetailPathRef, index: number): DetailPathRef {
  return { parent, segment: { kind: "index", index } };
}

function materializePath(pathRef: DetailPathRef): string {
  if (pathRef.cached !== undefined) return pathRef.cached;
  const unresolved: DetailPathRef[] = [];
  let cursor: DetailPathRef | null = pathRef;
  while (cursor !== null && cursor.cached === undefined) {
    unresolved.push(cursor);
    cursor = cursor.parent;
  }
  let path = cursor?.cached ?? "$";
  for (let index = unresolved.length - 1; index >= 0; index -= 1) {
    const segment = unresolved[index].segment;
    if (segment?.kind === "index") {
      path = `${path}[${segment.index}]`;
    } else if (segment) {
      path = /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(segment.key)
        ? `${path}.${segment.key}`
        : `${path}[${JSON.stringify(segment.key)}]`;
    }
  }
  pathRef.cached = path;
  return path;
}

function detailNode(
  pathRef: DetailPathRef,
  fields: Omit<DetailNode, "path">,
): DetailNode {
  return {
    ...fields,
    get path() {
      return materializePath(pathRef);
    },
  };
}

function guardNode(
  guard: DetailGuard,
  pathRef: DetailPathRef,
  key: string | number | null,
): DetailNode {
  return detailNode(pathRef, { kind: "guard", guard, key, children: [], empty: false });
}

function normalizeNode(
  value: unknown,
  path: string,
  key: string | number | null,
  depth: number,
  maxDepth: number,
): DetailNode {
  const result = new Array<DetailNode>(1);
  const ancestors = new Set<object>();
  const stack: NormalizationFrame[] = [{
    phase: "visit",
    value,
    pathRef: rootPathRef(path),
    key,
    depth,
    target: result,
    index: 0,
  }];

  while (stack.length > 0) {
    const frame = stack.pop()!;
    if (frame.phase === "exit") {
      ancestors.delete(frame.value);
      continue;
    }

    const assign = (node: DetailNode) => {
      frame.target[frame.index] = node;
    };
    if (frame.value === null || frame.value === undefined) {
      assign(detailNode(frame.pathRef, {
        kind: "null",
        key: frame.key,
        children: [],
        empty: false,
      }));
      continue;
    }
    if (Array.isArray(frame.value)) {
      if (ancestors.has(frame.value)) {
        assign(guardNode("cycle", frame.pathRef, frame.key));
        continue;
      }
      if (frame.depth >= maxDepth) {
        assign(guardNode("max-depth", frame.pathRef, frame.key));
        continue;
      }
      const children = new Array<DetailNode>(frame.value.length);
      assign(detailNode(frame.pathRef, {
        kind: "array",
        key: frame.key,
        children,
        empty: children.length === 0,
      }));
      ancestors.add(frame.value);
      stack.push({ phase: "exit", value: frame.value });
      for (let index = frame.value.length - 1; index >= 0; index -= 1) {
        if (!(index in frame.value)) continue;
        stack.push({
          phase: "visit",
          value: frame.value[index],
          pathRef: indexPathRef(frame.pathRef, index),
          key: index,
          depth: frame.depth + 1,
          target: children,
          index,
        });
      }
      continue;
    }
    if (typeof frame.value === "object") {
      if (ancestors.has(frame.value)) {
        assign(guardNode("cycle", frame.pathRef, frame.key));
        continue;
      }
      if (frame.depth >= maxDepth) {
        assign(guardNode("max-depth", frame.pathRef, frame.key));
        continue;
      }
      const entries = Object.entries(frame.value as Record<string, unknown>);
      const children = new Array<DetailNode>(entries.length);
      assign(detailNode(frame.pathRef, {
        kind: "object",
        key: frame.key,
        children,
        empty: children.length === 0,
      }));
      ancestors.add(frame.value);
      stack.push({ phase: "exit", value: frame.value });
      for (let index = entries.length - 1; index >= 0; index -= 1) {
        const [childKey, childValue] = entries[index];
        stack.push({
          phase: "visit",
          value: childValue,
          pathRef: propertyPathRef(frame.pathRef, childKey),
          key: childKey,
          depth: frame.depth + 1,
          target: children,
          index,
        });
      }
      continue;
    }
    if (typeof frame.value === "boolean") {
      assign(detailNode(frame.pathRef, {
        kind: "boolean",
        key: frame.key,
        value: frame.value,
        children: [],
        empty: false,
      }));
      continue;
    }
    if (typeof frame.value === "number") {
      assign(detailNode(frame.pathRef, {
        kind: "number",
        key: frame.key,
        value: frame.value,
        children: [],
        empty: false,
      }));
      continue;
    }
    assign(detailNode(frame.pathRef, {
      kind: "string",
      key: frame.key,
      value: String(frame.value),
      children: [],
      empty: false,
    }));
  }

  return result[0];
}

export function normalizeDetailValue(
  value: unknown,
  options?: DetailNormalizationOptions,
): DetailNode;
export function normalizeDetailValue(
  value: unknown,
  path?: string,
  key?: string | number | null,
): DetailNode;
export function normalizeDetailValue(
  value: unknown,
  optionsOrPath: DetailNormalizationOptions | string = {},
  key: string | number | null = null,
): DetailNode {
  const options = typeof optionsOrPath === "string" ? {} : optionsOrPath;
  const path = typeof optionsOrPath === "string" ? optionsOrPath : "$";
  const requestedDepth = options.maxDepth ?? DEFAULT_DETAIL_MAX_DEPTH;
  const maxDepth = Number.isFinite(requestedDepth)
    ? Math.max(0, Math.floor(requestedDepth))
    : DEFAULT_DETAIL_MAX_DEPTH;
  return normalizeNode(value, path, key, 0, maxDepth);
}
