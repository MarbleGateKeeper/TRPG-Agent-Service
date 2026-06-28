import { productTypeLabel, sectionLabel } from "../copy";
import type { ContentBlock, MaterialItem, PatchProposal, ReviewBlock, WorldLayer } from "../types";

interface WorldLoomGraphProps {
  layer: WorldLayer;
  block: ContentBlock;
  materials: MaterialItem[];
  reviewBlocks: ReviewBlock[];
  patchProposals: PatchProposal[];
}

export default function WorldLoomGraph({
  layer,
  block,
  materials,
  reviewBlocks,
  patchProposals,
}: WorldLoomGraphProps) {
  const linkedReviewBlocks = reviewBlocks.filter(
    (review) => review.draftId === block.draftRef.draftId && review.draftPath.map(String).join(".") === block.section,
  );
  const linkedPatchProposals = patchProposals.filter(
    (patch) =>
      (patch.baseDraftId === block.draftRef.draftId && patch.baseDraftPath.map(String).join(".") === block.section) ||
      linkedReviewBlocks.some((review) => review.id === patch.reviewBlockId),
  );
  const blockVersion = block.draftRef.version ?? linkedReviewBlocks[0]?.draftVersion ?? 1;

  return (
    <div className="loom-graph" aria-label="当前内容关系图">
      <svg viewBox="0 0 760 260" role="img" aria-labelledby="loomGraphTitle">
        <title id="loomGraphTitle">当前内容、材料、确认项和修改建议的关系</title>
        <defs>
          <linearGradient id="lineFlow" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="#2dd4bf" />
            <stop offset="50%" stopColor="#f4c95d" />
            <stop offset="100%" stopColor="#fb7185" />
          </linearGradient>
        </defs>
        <path className="graph-thread thread-flow" d="M94 132 C205 35, 290 35, 388 126" />
        <path className="graph-thread thread-flow delayed" d="M388 126 C490 220, 590 220, 676 126" />
        <path className="graph-thread" d="M388 126 C455 76, 533 75, 606 88" />
        <path className="graph-thread" d="M388 126 C458 160, 520 168, 606 166" />
        <g className="graph-node node-layer" transform="translate(62 102)">
          <circle cx="32" cy="32" r="31" />
          <text x="32" y="28" textAnchor="middle">
            层
          </text>
          <text x="32" y="44" textAnchor="middle">
            {productTypeLabel(layer.kind)}
          </text>
        </g>
        <g className="graph-node node-block selected" transform="translate(318 72)">
          <circle cx="70" cy="54" r="52" />
          <text x="70" y="48" textAnchor="middle">
            {productTypeLabel(block.productType)}
          </text>
          <text x="70" y="68" textAnchor="middle">
            第 {blockVersion} 版
          </text>
        </g>
        <g className="graph-node node-material" transform="translate(594 56)">
          <circle cx="32" cy="32" r="31" />
          <text x="32" y="29" textAnchor="middle">
            材料
          </text>
          <text x="32" y="45" textAnchor="middle">
            {materials.length}
          </text>
        </g>
        <g className="graph-node node-review" transform="translate(594 134)">
          <circle cx="32" cy="32" r="31" />
          <text x="32" y="29" textAnchor="middle">
            确认
          </text>
          <text x="32" y="45" textAnchor="middle">
            {linkedReviewBlocks.length}
          </text>
        </g>
        <g className="graph-node node-patch" transform="translate(646 94)">
          <circle cx="30" cy="32" r="27" />
          <text x="30" y="37" textAnchor="middle">
            {linkedPatchProposals.length}
          </text>
        </g>
      </svg>
      <div className="graph-caption">
        <strong>{sectionLabel(block.section)}</strong>
        <span>
          {materials.map((material) => material.title).join(" - ") || "暂无关联材料"} -{" "}
          {block.sourceEventIds.length} 条来源记录 - {linkedReviewBlocks.length} 个确认项
        </span>
      </div>
    </div>
  );
}
