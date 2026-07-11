import { createElement, useMemo, useState, type CSSProperties, type ReactNode, type UIEvent } from "react";

import { visibleRange } from "./virtualListModel.ts";

export { visibleRange } from "./virtualListModel.ts";

export interface VirtualListProps<T> {
  items: readonly T[];
  itemHeight: number;
  renderItem: (item: T, index: number) => ReactNode;
  getKey?: (item: T, index: number) => string;
  viewportHeight?: number;
  overscan?: number;
  className?: string;
  ariaLabel?: string;
}

export default function VirtualList<T>({
  items,
  itemHeight,
  renderItem,
  getKey,
  viewportHeight = 440,
  overscan = 4,
  className = "",
  ariaLabel,
}: VirtualListProps<T>) {
  const [scrollTop, setScrollTop] = useState(0);
  const range = visibleRange({
    itemCount: items.length,
    itemHeight,
    viewportHeight,
    scrollTop,
    overscan,
  });
  const children = useMemo(() => {
    const visible: ReactNode[] = [];
    for (let index = range.start; index < range.end; index += 1) {
      const item = items[index];
      const style: CSSProperties = {
        position: "absolute",
        insetInline: 0,
        top: index * itemHeight,
        height: itemHeight,
      };
      visible.push(createElement(
        "div",
        {
          className: "virtual-list-row",
          key: getKey?.(item, index) ?? String(index),
          style,
          "data-virtual-index": index,
        },
        renderItem(item, index),
      ));
    }
    return visible;
  }, [getKey, itemHeight, items, range.end, range.start, renderItem]);

  function handleScroll(event: UIEvent<HTMLDivElement>) {
    setScrollTop(event.currentTarget.scrollTop);
  }

  return createElement(
    "div",
    {
      className: `virtual-list ${className}`.trim(),
      style: { height: viewportHeight, overflowY: "auto", position: "relative" },
      onScroll: handleScroll,
      role: "list",
      "aria-label": ariaLabel,
    },
    createElement(
      "div",
      { style: { height: items.length * itemHeight, position: "relative" } },
      children,
    ),
  );
}
