export interface ToolbarPlacement {
  top: number;
  left: number;
  placement: "above" | "below";
}

export function placeToolbar(
  rect: { top: number; bottom: number; left: number; width: number },
  toolbar: { width: number; height: number },
  viewport: { width: number; height: number },
  gap = 8,
  margin = 8,
): ToolbarPlacement {
  const above = rect.top - toolbar.height - gap;
  const placement = above >= margin ? "above" : "below";
  const top = placement === "above"
    ? above
    : Math.min(rect.bottom + gap, viewport.height - toolbar.height - margin);
  const left = Math.min(
    Math.max(rect.left + rect.width / 2 - toolbar.width / 2, margin),
    viewport.width - toolbar.width - margin,
  );
  return { top, left, placement };
}
