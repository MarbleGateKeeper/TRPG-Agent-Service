export interface VisibleRangeInput {
  itemCount: number;
  itemHeight: number;
  viewportHeight: number;
  scrollTop: number;
  overscan: number;
}

export interface VisibleRange {
  start: number;
  end: number;
}

export function visibleRange(input: VisibleRangeInput): VisibleRange {
  const itemCount = Math.max(0, Math.floor(input.itemCount));
  if (itemCount === 0) {
    return { start: 0, end: 0 };
  }
  const itemHeight = Math.max(1, input.itemHeight);
  const viewportHeight = Math.max(0, input.viewportHeight);
  const scrollTop = Math.max(0, input.scrollTop);
  const overscan = Math.max(0, Math.floor(input.overscan));
  const firstVisible = Math.min(itemCount, Math.floor(scrollTop / itemHeight));
  const lastVisible = Math.min(
    itemCount,
    Math.ceil((scrollTop + viewportHeight) / itemHeight),
  );
  return {
    start: Math.max(0, firstVisible - overscan),
    end: Math.min(itemCount, lastVisible + overscan),
  };
}
