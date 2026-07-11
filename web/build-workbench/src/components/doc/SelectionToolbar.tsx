import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";

import { workbenchCopy } from "../../copy.ts";
import type { SourceAnchor } from "../../types.ts";
import AnchorToolbar from "./AnchorToolbar.tsx";
import { domSelectionAnchor } from "./anchorModel.ts";
import { placeToolbar } from "./selectionToolbarModel.ts";

interface SelectionToolbarProps {
  containerRef: RefObject<HTMLElement | null>;
  baseAnchor: SourceAnchor;
  title: string;
  requestChange: boolean;
  readOnly: boolean;
  directPatch: boolean;
  onAnchor: (anchor: SourceAnchor, title: string, intent: "discussion" | "change-request") => void;
  onDirectPatch: (anchor: SourceAnchor) => void;
}

interface ActiveSelection {
  anchor: SourceAnchor;
  rect: DOMRect;
}

export default function SelectionToolbar({
  containerRef,
  baseAnchor,
  title,
  requestChange,
  readOnly,
  directPatch,
  onAnchor,
  onDirectPatch,
}: SelectionToolbarProps) {
  const [active, setActive] = useState<ActiveSelection | null>(null);
  const toolbarRef = useRef<HTMLDivElement | null>(null);
  const [style, setStyle] = useState<CSSProperties>({ position: "fixed", visibility: "hidden" });

  useEffect(() => {
    if (readOnly) {
      setActive(null);
      return;
    }
    const container = containerRef.current;

    function readSelection() {
      const selection = window.getSelection();
      if (!container || !selection || selection.rangeCount === 0 || selection.isCollapsed) {
        setActive(null);
        return;
      }
      const range = selection.getRangeAt(0);
      if (!container.contains(range.commonAncestorContainer)) {
        setActive(null);
        return;
      }
      const exact = selection.toString();
      if (!exact.trim()) {
        setActive(null);
        return;
      }
      const prefixRange = range.cloneRange();
      prefixRange.selectNodeContents(container);
      prefixRange.setEnd(range.startContainer, range.startOffset);
      const suffixRange = range.cloneRange();
      suffixRange.selectNodeContents(container);
      suffixRange.setStart(range.endContainer, range.endOffset);
      try {
        setStyle({ position: "fixed", visibility: "hidden" });
        setActive({
          anchor: domSelectionAnchor(
            baseAnchor,
            exact,
            prefixRange.toString(),
            suffixRange.toString(),
          ),
          rect: range.getBoundingClientRect(),
        });
      } catch {
        setActive(null);
      }
    }

    document.addEventListener("selectionchange", readSelection);
    container?.addEventListener("mouseup", readSelection);
    container?.addEventListener("keyup", readSelection);
    container?.addEventListener("touchend", readSelection);
    return () => {
      document.removeEventListener("selectionchange", readSelection);
      container?.removeEventListener("mouseup", readSelection);
      container?.removeEventListener("keyup", readSelection);
      container?.removeEventListener("touchend", readSelection);
    };
  }, [baseAnchor, containerRef, readOnly]);

  useEffect(() => {
    if (!active) return;
    const scroller = containerRef.current?.closest(".document-scroll");
    const hide = () => setActive(null);
    function handleEscape(event: KeyboardEvent) {
      if (event.key === "Escape") hide();
    }
    function handlePointerDown(event: PointerEvent) {
      if (!toolbarRef.current?.contains(event.target as Node)) hide();
    }

    scroller?.addEventListener("scroll", hide);
    window.addEventListener("resize", hide);
    document.addEventListener("keydown", handleEscape);
    document.addEventListener("pointerdown", handlePointerDown, true);
    return () => {
      scroller?.removeEventListener("scroll", hide);
      window.removeEventListener("resize", hide);
      document.removeEventListener("keydown", handleEscape);
      document.removeEventListener("pointerdown", handlePointerDown, true);
    };
  }, [active, containerRef]);

  useLayoutEffect(() => {
    if (!active || !toolbarRef.current) return;
    const box = toolbarRef.current.getBoundingClientRect();
    const { top, left } = placeToolbar(
      active.rect,
      { width: box.width, height: box.height },
      { width: window.innerWidth, height: window.innerHeight },
    );
    setStyle({ position: "fixed", top, left, zIndex: 30, visibility: "visible" });
  }, [active]);

  if (readOnly || !active) return null;
  return createPortal(
    <div
      ref={toolbarRef}
      className="selection-toolbar"
      style={style}
      onPointerDown={(event) => event.preventDefault()}
    >
      <AnchorToolbar
        anchor={active.anchor}
        title={workbenchCopy.anchor.selectionTitle(title)}
        requestChange={requestChange}
        directPatch={directPatch}
        onAnchor={(anchor, anchorTitle, intent) => {
          onAnchor(anchor, anchorTitle, intent);
          setActive(null);
        }}
        onDirectPatch={() => {
          onDirectPatch(active.anchor);
          setActive(null);
        }}
      />
    </div>,
    document.body,
  );
}
