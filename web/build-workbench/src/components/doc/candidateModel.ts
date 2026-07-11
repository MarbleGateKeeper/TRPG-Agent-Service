import type { CandidateSet } from "../../types.ts";

export function candidateSelectionState(
  set: CandidateSet,
  selectedIds: string[],
  customText: string,
): { count: number; valid: boolean; error: string } {
  const unique = [...new Set(selectedIds)];
  const validIds = new Set(set.options.map((option) => option.id));
  if (unique.some((id) => !validIds.has(id))) {
    return { count: unique.length, valid: false, error: "候选内容已经变化，请重新选择" };
  }
  const hasCustom = set.selection.allowCustom && customText.trim().length > 0;
  const count = unique.length + Number(hasCustom);
  if (set.selection.mode === "single" && count !== 1) {
    return { count, valid: false, error: "单选只能提交一个选项或一段自定义内容" };
  }
  if (count < set.selection.minSelections || count > set.selection.maxSelections) {
    return {
      count,
      valid: false,
      error: `请选择 ${set.selection.minSelections}-${set.selection.maxSelections} 项`,
    };
  }
  return { count, valid: true, error: "" };
}
