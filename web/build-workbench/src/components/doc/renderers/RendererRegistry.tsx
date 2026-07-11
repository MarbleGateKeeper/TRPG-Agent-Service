import { createElement, lazy, Suspense } from "react";

import type { DocumentNode, SourceAnchor } from "../../../types.ts";
import { rendererName } from "./rendererRegistryModel.ts";

export { rendererName } from "./rendererRegistryModel.ts";

const ReadingRenderer = lazy(() => import("./ReadingRenderer.tsx"));
const StructureRenderer = lazy(() => import("./StructureRenderer.tsx"));

export interface DocumentRendererProps {
  node: DocumentNode;
  viewMode: "reading" | "structure";
  readOnly: boolean;
  onAnchor?: (anchor: SourceAnchor, title: string, intent: "discussion" | "change-request") => void;
}

export default function RendererRegistry(props: DocumentRendererProps) {
  const kind = rendererName(props.node.renderer);
  const reading = props.viewMode === "reading";
  const component = reading ? ReadingRenderer : StructureRenderer;
  const forceGeneric = reading ? kind === "generic" : kind !== "structure";
  return createElement(
    Suspense,
    { fallback: createElement("p", { className: "document-loading" }, "正在整理视图...") },
    createElement(component, { ...props, forceGeneric }),
  );
}
