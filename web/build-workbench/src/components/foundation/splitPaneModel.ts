export function selectSplitPane<Pane extends string>(
  value: string,
  panes: readonly Pane[],
  fallback: Pane,
): Pane {
  return panes.includes(value as Pane) ? value as Pane : fallback;
}
