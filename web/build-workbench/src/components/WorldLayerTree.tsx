import { Check, FileText, Filter, Image, Package, X } from "lucide-react";
import { useMemo, useState } from "react";
import type { ContentBlock, MaterialItem, ProductType, TreeNode, WorldLayer } from "../types";

interface WorldLayerTreeProps {
  layers: WorldLayer[];
  structureTree: TreeNode[];
  contentBlocks: ContentBlock[];
  materials: MaterialItem[];
  activeProductTypes: ProductType[];
  selectedLayerId: string;
  selectedBlockId: string;
  selectedMaterialId: string;
  onSelectLayer: (id: string) => void;
  onSelectBlock: (id: string) => void;
  onSelectMaterial: (materialId: string) => void;
}

const statusIcon = {
  ready: Check,
  sealed: Check,
  blocked: X,
  review: FileText,
  draft: FileText,
};

function statusForNode(node: TreeNode, blockById: Map<string, ContentBlock>): string {
  const block = node.contentBlockId ? blockById.get(node.contentBlockId) : undefined;
  return String(block?.validation?.status ?? "draft");
}

function draftRefLabel(node: TreeNode): string {
  const { draftId, draftType, version } = node.draftRef;
  return [draftType, draftId, version === undefined ? undefined : `v${version}`].filter(Boolean).join(" · ");
}

function nodeMatchesLayer(node: TreeNode, layer: WorldLayer, materialById: Map<string, MaterialItem>): boolean {
  if (layer.materialId) {
    const material = materialById.get(layer.materialId);
    return Boolean(
      material?.sourceEventIds?.some((eventId) => node.contentBlockId?.includes(eventId) || node.section?.includes(eventId)),
    );
  }

  if (layer.kind === "artifact") {
    return node.productType === "scenario";
  }

  return node.productType === layer.kind || node.section?.includes(layer.kind) === true;
}

export default function WorldLayerTree({
  layers,
  structureTree,
  contentBlocks,
  materials,
  activeProductTypes,
  selectedLayerId,
  selectedBlockId,
  selectedMaterialId,
  onSelectLayer,
  onSelectBlock,
  onSelectMaterial,
}: WorldLayerTreeProps) {
  const [filter, setFilter] = useState("");
  const [product, setProduct] = useState<ProductType>(activeProductTypes[0] ?? "build-world");
  const materialById = useMemo(() => new Map(materials.map((material) => [material.id, material])), [materials]);
  const blockById = useMemo(() => new Map(contentBlocks.map((block) => [block.id, block])), [contentBlocks]);
  const normalizedFilter = filter.trim().toLowerCase();
  const visibleNodes = structureTree.filter((node) => {
    const matchesProduct = node.productType === product;
    const draftLabel = draftRefLabel(node).toLowerCase();
    const matchesFilter =
      !normalizedFilter ||
      node.title.toLowerCase().includes(normalizedFilter) ||
      draftLabel.includes(normalizedFilter) ||
      (node.section?.toLowerCase().includes(normalizedFilter) ?? false);

    return matchesProduct && matchesFilter;
  });

  return (
    <aside className="layer-tree panel" aria-label="World layer tree">
      <div className="panel-heading">
        <div>
          <span className="eyebrow">Product</span>
          <h2>世界织层</h2>
        </div>
        <Package size={18} />
      </div>

      <div className="segmented-control" role="tablist" aria-label="Product switch">
        {activeProductTypes.map((item) => (
          <button
            key={item}
            className={product === item ? "active" : ""}
            type="button"
            onClick={() => setProduct(item)}
          >
            {item}
          </button>
        ))}
      </div>

      <label className="filter-input">
        <Filter size={15} />
        <input
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          placeholder="Filter layers, draftRef, section"
        />
      </label>

      <div className="layer-list">
        {layers.map((layer) => {
          const isSelected = layer.id === selectedLayerId;
          const layerNodes = visibleNodes.filter((node) => nodeMatchesLayer(node, layer, materialById));
          const material = layer.materialId ? materialById.get(layer.materialId) : undefined;

          return (
            <section className="layer-section" key={layer.id}>
              <button
                type="button"
                className={`layer-row ${isSelected ? "selected" : ""} status-${layer.status}`}
                onClick={() => onSelectLayer(layer.id)}
              >
                <span>{layer.title}</span>
                <small>{layer.kind} · {layer.status}</small>
              </button>
              <div className="tree-node-list">
                {layerNodes
                  .filter((node) => node.kind !== "layer")
                  .map((node) => {
                    const nodeStatus = statusForNode(node, blockById);
                    const Icon = node.kind === "material" ? Image : statusIcon[nodeStatus as keyof typeof statusIcon] ?? FileText;
                    const selected = node.contentBlockId === selectedBlockId;

                    return (
                      <button
                        type="button"
                        className={`tree-node ${selected ? "selected" : ""} status-${nodeStatus}`}
                        key={node.id}
                        onClick={() => {
                          if (node.contentBlockId) {
                            onSelectBlock(node.contentBlockId);
                          }
                        }}
                      >
                        <Icon size={15} />
                        <span>{node.title}</span>
                        <small>{node.section ?? draftRefLabel(node)}</small>
                      </button>
                    );
                  })}
                {material && (
                  <button
                    type="button"
                    className={`tree-node ${material.id === selectedMaterialId ? "selected" : ""} status-${material.status}`}
                    onClick={() => onSelectMaterial(material.id)}
                  >
                    <Image size={15} />
                    <span>{material.title}</span>
                    <small>{material.id}</small>
                  </button>
                )}
              </div>
            </section>
          );
        })}
      </div>
    </aside>
  );
}
