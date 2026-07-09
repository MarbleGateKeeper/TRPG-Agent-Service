import assert from "node:assert/strict";
import test from "node:test";
import { sectionGroupsFromPreview } from "./documentModel.ts";

function block(overrides = {}) {
  return {
    id: "block_body",
    productType: "scenario",
    section: "scenes",
    title: "场景",
    content: { authorText: "雪站第一幕。" },
    draftRef: { draftId: "draft_1", draftType: "scenario", version: 1 },
    sourceEventIds: [],
    ...overrides,
  };
}

function review(overrides = {}) {
  return {
    id: "rev_required",
    productType: "scenario",
    blockType: "scope",
    required: true,
    status: "shown",
    draftId: "draft_1",
    draftVersion: 1,
    draftPath: ["scope"],
    contentHash: "hash_scope",
    title: "确认规模",
    shownEventIds: ["evt_show"],
    decisionEventIds: [],
    decisions: [],
    ...overrides,
  };
}

function preview(overrides = {}) {
  const bodyBlock = block();
  const candidateBlock = block({
    id: "block_candidates",
    section: "arcCandidates",
    title: "arcCandidates",
    content: [
      { id: "calm", label: "观景者之路", pitch: "更重游览。", bestFor: "轻压力" },
      { id: "storm", label: "裂冠之夜", pitch: "更重冲突。" },
    ],
  });
  const questionBlock = block({
    id: "block_questions",
    section: "openQuestions",
    title: "openQuestions",
    content: { authorText: "玩家要从哪座城出发？" },
  });
  return {
    stageSessionId: "stg_1",
    stage: "build-world",
    title: "雪站",
    session: { stageSessionId: "stg_1", ownerUserId: "owner", groupId: "group", status: "active" },
    activeProductTypes: ["scenario"],
    worldLayers: [],
    structureTree: [
      { id: "root", kind: "draft", productType: "scenario", title: "剧本", draftRef: {}, section: "scenario" },
      {
        id: "node_body",
        kind: "section",
        productType: "scenario",
        title: "场景",
        draftRef: {},
        parentId: "root",
        section: "scenes",
        contentBlockId: "block_body",
      },
      {
        id: "node_candidates",
        kind: "section",
        productType: "scenario",
        title: "arcCandidates",
        draftRef: {},
        parentId: "root",
        section: "arcCandidates",
        contentBlockId: "block_candidates",
      },
      {
        id: "node_questions",
        kind: "section",
        productType: "scenario",
        title: "openQuestions",
        draftRef: {},
        parentId: "root",
        section: "openQuestions",
        contentBlockId: "block_questions",
      },
    ],
    contentBlocks: [bodyBlock, candidateBlock, questionBlock],
    sourceMaterials: [],
    materials: [],
    downloads: [],
    versions: [],
    ledgers: { reviewBlocks: [review(), review({ id: "rev_optional", required: false })], patchProposals: [] },
    readiness: { ready: false, productType: "scenario", blockers: [], counts: {}, materials: {}, resolvedDependencies: [] },
    ...overrides,
  };
}

test("decisionItemsFromPreview gathers candidate sections, required reviews, and open questions", async () => {
  const { decisionItemsFromPreview } = await import("./decisionModel.ts");
  const items = decisionItemsFromPreview(preview());

  assert.deepEqual(
    items.map((item) => item.kind),
    ["candidate-section", "review", "open-questions"],
  );
  assert.equal(items[0].title, "候选骨架");
  assert.deepEqual(
    items[0].candidates.map((candidate) => candidate.label),
    ["观景者之路", "裂冠之夜"],
  );
  assert.equal(items[1].review.id, "rev_required");
  assert.equal(items[2].block.id, "block_questions");
});

test("sectionGroupsFromPreview removes candidate sections from the body list", () => {
  const groups = sectionGroupsFromPreview(preview());
  const visibleSections = groups.flatMap((group) => group.sections.map((section) => section.section));

  assert.deepEqual(visibleSections, ["scenes", "openQuestions"]);
});

test("candidatePickState disables a picked candidate until its section disappears", async () => {
  const { candidatePickState } = await import("./decisionModel.ts");
  const currentPreview = preview();
  const candidateBlock = currentPreview.contentBlocks.find((item) => item.id === "block_candidates");
  const picked = { sectionId: "block_candidates", label: "观景者之路" };

  assert.deepEqual(candidatePickState(currentPreview, candidateBlock, "观景者之路", picked), {
    disabled: true,
    label: "已选,等待织机归档",
    picked: true,
  });
  assert.deepEqual(
    candidatePickState(
      { ...currentPreview, contentBlocks: currentPreview.contentBlocks.filter((item) => item.id !== "block_candidates") },
      candidateBlock,
      "观景者之路",
      picked,
    ),
    { disabled: false, label: "选这个", picked: false },
  );
});

test("candidate card selections carry the candidate section source, option id, and label", async () => {
  const { selectedOptionFromCandidate } = await import("./decisionModel.ts");
  const currentPreview = preview();
  const candidateBlock = currentPreview.contentBlocks.find((item) => item.id === "block_candidates");
  const candidate = {
    id: "calm",
    label: "观景者之路",
    pitch: "更重游览。",
    fields: [],
  };

  assert.deepEqual(selectedOptionFromCandidate(candidateBlock, candidate), {
    sourceTurnId: "block_candidates",
    optionId: "calm",
    label: "观景者之路",
  });
});

test("agendaProposedItems extracts proposed agenda defaults across stages", async () => {
  const { agendaProposedItems } = await import("./decisionModel.ts");
  const projection = {
    productType: "scenario",
    progress: { decided: 1, visible: 3 },
    stages: [
      {
        stage: "foundations",
        title: "奠基",
        items: [
          { kind: "rules-track", title: "规则两轨", status: "proposed", summary: "默认:轻规则自由叙事", source: "agenda" },
          { kind: "player-count", title: "游玩人数", status: "open", source: "agenda" },
        ],
      },
      {
        stage: "beats-details",
        title: "细节",
        items: [
          { kind: "background-packaging", title: "背景是否拆包", status: "proposed", summary: "默认:内联保留", source: "agenda" },
          { kind: "beats-details", title: "节拍细节", status: "decided", source: "ledger" },
        ],
      },
    ],
  };

  assert.deepEqual(agendaProposedItems(projection), [
    { kind: "rules-track", title: "规则两轨", summary: "默认:轻规则自由叙事" },
    { kind: "background-packaging", title: "背景是否拆包", summary: "默认:内联保留" },
  ]);
});

test("agendaConfirmOption uses agenda selectedOption anchors", async () => {
  const { agendaConfirmOption } = await import("./decisionModel.ts");

  assert.deepEqual(agendaConfirmOption({ kind: "rules-track", title: "规则两轨", summary: "默认:轻规则自由叙事" }), {
    sourceTurnId: "agenda:rules-track",
    optionId: "agenda:rules-track",
    label: "我确认议程项《规则两轨》按当前默认执行",
  });
});
