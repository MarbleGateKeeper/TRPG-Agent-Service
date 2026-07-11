import type {
  AttentionItem,
  DocumentCatalog,
  DocumentNode,
  DocumentProductSummary,
  ProductType,
  ReviewUnit,
} from "../../types.ts";

export interface DocumentSelection {
  productType: ProductType | null;
  nodeId: string | null;
}

export interface DocumentResourceState {
  catalog: DocumentCatalog | null;
  activeProductType: ProductType | null;
  viewMode: "reading" | "structure";
  activeNodeId: string | null;
  nodes: Record<string, DocumentNode>;
  nodeErrors: Record<string, string>;
  attentionItems: AttentionItem[];
  reviewUnits: ReviewUnit[];
}

export type DocumentResourceAction =
  | { type: "catalog-loaded"; catalog: DocumentCatalog }
  | { type: "product-selected"; productType: ProductType }
  | { type: "view-mode-selected"; viewMode: "reading" | "structure" }
  | { type: "node-selected"; productType: ProductType; nodeId: string }
  | { type: "node-loaded"; productType: ProductType; node: DocumentNode }
  | { type: "node-failed"; productType: ProductType; nodeId: string; error: string }
  | { type: "attention-loaded"; attentionItems: AttentionItem[] }
  | { type: "review-units-loaded"; reviewUnits: ReviewUnit[] }
  | { type: "review-updated"; reviewUnit: ReviewUnit }
  | { type: "nodes-invalidated"; nodeIds: string[] };

export function initialDocumentState(): DocumentResourceState {
  return {
    catalog: null,
    activeProductType: null,
    viewMode: "reading",
    activeNodeId: null,
    nodes: {},
    nodeErrors: {},
    attentionItems: [],
    reviewUnits: [],
  };
}

export function reduceDocumentState(
  state: DocumentResourceState,
  action: DocumentResourceAction,
): DocumentResourceState {
  switch (action.type) {
    case "catalog-loaded": {
      const selection = resolveDocumentSelection(action.catalog, {
        productType: state.activeProductType,
        nodeId: state.activeNodeId,
      });
      return {
        ...state,
        catalog: action.catalog,
        activeProductType: selection.productType,
        activeNodeId: selection.nodeId,
      };
    }
    case "product-selected": {
      if (!state.catalog) {
        return state;
      }
      const selection = resolveDocumentSelection(state.catalog, {
        productType: action.productType,
        nodeId: null,
      });
      return {
        ...state,
        activeProductType: selection.productType,
        activeNodeId: selection.nodeId,
      };
    }
    case "view-mode-selected":
      return { ...state, viewMode: action.viewMode };
    case "node-selected":
      return {
        ...state,
        activeProductType: action.productType,
        activeNodeId: action.nodeId,
      };
    case "node-loaded": {
      const key = nodeCacheKey(action.productType, action.node.id);
      const { [key]: _ignored, ...nodeErrors } = state.nodeErrors;
      return {
        ...state,
        nodes: { ...state.nodes, [key]: action.node },
        nodeErrors,
      };
    }
    case "node-failed":
      return {
        ...state,
        nodeErrors: {
          ...state.nodeErrors,
          [nodeCacheKey(action.productType, action.nodeId)]: action.error,
        },
      };
    case "attention-loaded":
      return { ...state, attentionItems: action.attentionItems };
    case "review-units-loaded":
      return { ...state, reviewUnits: action.reviewUnits };
    case "review-updated":
      return {
        ...state,
        reviewUnits: state.reviewUnits.map((reviewUnit) =>
          reviewUnit.id === action.reviewUnit.id ? action.reviewUnit : reviewUnit
        ),
      };
    case "nodes-invalidated": {
      const invalidated = new Set(action.nodeIds);
      return {
        ...state,
        nodes: Object.fromEntries(
          Object.entries(state.nodes).filter(([, node]) => !invalidated.has(node.id)),
        ),
        nodeErrors: Object.fromEntries(
          Object.entries(state.nodeErrors).filter(([key]) => {
            const nodeId = key.slice(key.indexOf(":") + 1);
            return !invalidated.has(nodeId);
          }),
        ),
      };
    }
  }
}

export function nodeCacheKey(productType: ProductType, nodeId: string): string {
  return `${productType}:${nodeId}`;
}

export function invalidationForReviewDecision(result: {
  invalidatedNodeIds: string[];
}): {
  reloadCatalog: true;
  reloadReviewUnits: true;
  nodeIds: string[];
} {
  return {
    reloadCatalog: true,
    reloadReviewUnits: true,
    nodeIds: [...new Set(result.invalidatedNodeIds)],
  };
}

export function resolveDocumentSelection(
  catalog: DocumentCatalog,
  current: DocumentSelection,
): DocumentSelection {
  const product = selectedProduct(catalog, current.productType);
  if (!product) {
    return { productType: null, nodeId: null };
  }
  const nodeId = product.outline.some((node) => node.id === current.nodeId)
    ? current.nodeId
    : product.outline.find((node) => node.hasBody)?.id ?? product.outline[0]?.id ?? null;
  return { productType: product.productType, nodeId };
}

export function selectedProduct(
  catalog: DocumentCatalog,
  productType: ProductType | null,
): DocumentProductSummary | undefined {
  return catalog.products.find((product) => product.productType === productType) ?? catalog.products[0];
}

export function visibleOutlineNodes<T extends { id: string }>(
  outline: T[],
  _viewMode: "reading" | "structure",
): T[] {
  return outline;
}

export function reviewDotStatus(
  node: { id: string; reviewUnitId?: string },
  reviewUnits: Array<Pick<ReviewUnit, "id" | "effectiveStatus">>,
): ReviewUnit["effectiveStatus"] | null {
  if (!node.reviewUnitId) {
    return null;
  }
  return reviewUnits.find((reviewUnit) => reviewUnit.id === node.reviewUnitId)
    ?.effectiveStatus ?? null;
}
