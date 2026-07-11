import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { apiErrorMessage, blockerLabel } from "./copy.ts";

test("apiErrorMessage maps task_in_progress to a waiting hint", () => {
  const message = apiErrorMessage("409 task_in_progress");
  assert.ok(message.includes("正在处理"), message);
  assert.ok(!message.includes("维护者"), message);
});

test("apiErrorMessage keeps generic fallback for unknown errors", () => {
  const message = apiErrorMessage("500 boom");
  assert.ok(message.includes("维护者"), message);
});

test("blockerLabel maps missing_worldgen_protocol to author-facing Chinese", () => {
  assert.equal(
    blockerLabel({ reason: "missing_worldgen_protocol" }),
    "生成引擎五件套还不完整",
  );
});

test("blockerLabel names milestone and required confirmation kinds", () => {
  assert.equal(
    blockerLabel({ reason: "missing_build_milestone_confirmation", kind: "skeleton" }),
    "里程碑「骨架方向」还没有与作者确认",
  );
  assert.equal(
    blockerLabel({ reason: "missing_build_required_confirmation", kind: "difficulty-presets" }),
    "确认项「难度预设」还没有与作者确认",
  );
});

test("blockerLabel fallback includes the backend reason code", () => {
  assert.equal(
    blockerLabel({ reason: "new_backend_reason" }),
    "还有一项内容需要处理(new_backend_reason)",
  );
});

test("blockerLabel maps review-unit reasons without leaking machine codes", () => {
  for (const reason of [
    "unshown_required_review_unit",
    "unconfirmed_required_review_unit",
    "stale_review_unit",
    "rejected_review_unit",
  ]) {
    const label = blockerLabel({ reason, title: "示例章节" });
    assert.ok(label.includes("示例章节"), label);
    assert.ok(!label.includes(reason), label);
  }
});

test("blockerLabels cover every backend readiness blocker reason", () => {
  const repoRoot = path.resolve(process.cwd(), "../..");
  const copySource = fs.readFileSync(path.join(repoRoot, "web/build-workbench/src/copy.ts"), "utf8");
  const labelBody = copySource.match(/const blockerLabels:[\s\S]*?= \{(?<body>[\s\S]*?)\n\};/)?.groups?.body;
  assert.ok(labelBody, "blockerLabels table not found");
  const mappedReasons = new Set(
    [...labelBody.matchAll(/^\s*(?:"([^"]+)"|([A-Za-z][A-Za-z0-9_]*)):/gm)].map(
      (match) => match[1] || match[2],
    ),
  );
  const backendReasons = backendReadinessReasons(repoRoot);
  const missing = [...backendReasons].filter((reason) => !mappedReasons.has(reason)).sort();
  assert.deepEqual(missing, []);
});

function backendReadinessReasons(repoRoot) {
  const files = [
    "trpg_service/build_workbench/readiness.py",
    "trpg_service/build_workbench/review_units.py",
    "trpg_service/build_workbench/seal_policy.py",
    "trpg_service/stage_sessions/build_bundle_preseal.py",
  ];
  const reasons = new Set();
  for (const relativePath of files) {
    const source = fs.readFileSync(path.join(repoRoot, relativePath), "utf8");
    collectReasonLiterals(source, reasons);
    collectMissingReasonArguments(source, reasons);
    collectTupleReasonValues(source, reasons);
    collectReviewUnitReasonLiterals(source, reasons);
  }

  const playability = fs.readFileSync(path.join(repoRoot, "trpg_service/build_workbench/playability.py"), "utf8");
  for (const match of playability.matchAll(/_missing_playability_blocker\("([a-z0-9_-]+)"/g)) {
    reasons.add(match[1]);
  }
  for (const match of playability.matchAll(/"reason":\s*"(invalid_(?:playability_contract|play_unit_graph|generation_contract|semantic_gate_report))"/g)) {
    reasons.add(match[1]);
  }
  for (const match of playability.matchAll(/"reason":\s*"(stale_semantic_gate_report|playability_blocking_issue|playability_ai_read_plan_omission)"/g)) {
    reasons.add(match[1]);
  }
  return reasons;
}

function collectReviewUnitReasonLiterals(source, reasons) {
  for (const match of source.matchAll(/"([a-z][a-z0-9_]*)"/g)) {
    if (match[1].endsWith("_review_unit")) {
      reasons.add(match[1]);
    }
  }
}

function collectReasonLiterals(source, reasons) {
  for (const match of source.matchAll(/"reason":\s*"([a-z0-9_-]+)"/g)) {
    reasons.add(match[1]);
  }
}

function collectMissingReasonArguments(source, reasons) {
  for (const match of source.matchAll(/missing_reason\s*=\s*"([a-z0-9_-]+)"/g)) {
    reasons.add(match[1]);
  }
}

function collectTupleReasonValues(source, reasons) {
  for (const match of source.matchAll(/\(\s*"[^"]+"\s*,\s*"([a-z0-9_]+)"\s*\)/g)) {
    if (match[1].includes("_")) {
      reasons.add(match[1]);
    }
  }
}
