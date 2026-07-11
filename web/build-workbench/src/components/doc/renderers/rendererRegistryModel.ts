export function rendererName(renderer: string): "reading" | "structure" | "generic" {
  if (renderer === "reading" || renderer === "prose") {
    return "reading";
  }
  if ([
    "field-grid",
    "graph",
    "table",
    "catalog",
    "entity",
    "relation",
    "timeline",
    "markdown",
    "schema",
    "code",
    "validation",
  ].includes(renderer)) {
    return "structure";
  }
  return "generic";
}
