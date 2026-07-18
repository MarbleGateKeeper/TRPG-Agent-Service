export type DetailNodeKind = "object" | "array" | "string" | "number" | "boolean" | "null";

export interface DetailNode {
  kind: DetailNodeKind;
  path: string;
  key: string | number | null;
  value?: string | number | boolean;
  children: DetailNode[];
  empty: boolean;
}

function objectPath(parent: string, key: string): string {
  return /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(key)
    ? `${parent}.${key}`
    : `${parent}[${JSON.stringify(key)}]`;
}

export function normalizeDetailValue(
  value: unknown,
  path = "$",
  key: string | number | null = null,
): DetailNode {
  if (value === null || value === undefined) {
    return { kind: "null", path, key, children: [], empty: false };
  }
  if (Array.isArray(value)) {
    const children = value.map((item, index) => normalizeDetailValue(item, `${path}[${index}]`, index));
    return { kind: "array", path, key, children, empty: children.length === 0 };
  }
  if (typeof value === "object") {
    const children = Object.entries(value as Record<string, unknown>).map(([childKey, item]) => (
      normalizeDetailValue(item, objectPath(path, childKey), childKey)
    ));
    return { kind: "object", path, key, children, empty: children.length === 0 };
  }
  if (typeof value === "boolean") {
    return { kind: "boolean", path, key, value, children: [], empty: false };
  }
  if (typeof value === "number") {
    return { kind: "number", path, key, value, children: [], empty: false };
  }
  return { kind: "string", path, key, value: String(value), children: [], empty: false };
}
