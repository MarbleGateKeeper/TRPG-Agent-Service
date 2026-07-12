import { createElement, lazy, Suspense } from "react";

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
    // 结构模式 = 文件形态:呈现封包时的原始内容;源码文件保留带行级批注的代码视图。
    component = props.node.renderer === "code" ? StructureRenderer : FileRenderer;
  } else {
    // 阅读模式 = wiki:散文走阅读渲染,结构化数据走各自的语义组件(表/图/条目...)。
    component = kind === "structure" ? StructureRenderer : ReadingRenderer;
    forceGeneric = kind === "generic";
  }
  return createElement(
    Suspense,
    { fallback: createElement("p", { className: "document-loading" }, "正在整理视图...") },
    createElement(component, { ...props, forceGeneric }),
  );
}
