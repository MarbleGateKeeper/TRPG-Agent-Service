import { createElement, lazy, Suspense } from "react";

import { workbenchCopy } from "../../../copy.ts";
import type { DocumentNode, SourceAnchor } from "../../../types.ts";
import { rendererName } from "./rendererRegistryModel.ts";

export { rendererName } from "./rendererRegistryModel.ts";

const ReadingRenderer = lazy(() => import("./ReadingRenderer.tsx"));
const StructureRenderer = lazy(() => import("./StructureRenderer.tsx"));
const FileRenderer = lazy(() => import("./FileRenderer.tsx"));

export interface DocumentRendererProps {
  node: DocumentNode;
  viewMode: "reading" | "structure";
  readOnly: boolean;
  onAnchor?: (anchor: SourceAnchor, title: string, intent: "discussion" | "change-request") => void;
}

export default function RendererRegistry(props: DocumentRendererProps) {
  const kind = rendererName(props.node.renderer);
  let component;
  let forceGeneric = false;
  if (props.viewMode === "structure") {
    // Structure mode shows the package file form; code keeps line annotations.
    component = props.node.renderer === "code" ? StructureRenderer : FileRenderer;
  } else {
    // Reading mode uses prose or the matching semantic structure renderer.
    component = kind === "structure" ? StructureRenderer : ReadingRenderer;
    forceGeneric = kind === "generic";
  }
  return createElement(
    Suspense,
    { fallback: createElement("p", { className: "document-loading" }, workbenchCopy.doc.rendererLoading) },
    createElement(component, { ...props, forceGeneric }),
  );
}
