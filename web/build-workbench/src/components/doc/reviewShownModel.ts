export interface ShownCandidate {
  unitId: string;
  contentHash: string;
}

export function shownCandidateForNode(
  node: { id: string } | null,
  outline: Array<{ id: string; reviewUnitId?: string }>,
  reviewUnits: Array<{
    id: string;
    currentContentHash: string;
    effectiveStatus: string;
  }>,
  alreadySent: ReadonlySet<string>,
): ShownCandidate | null {
  if (!node) {
    return null;
  }
  const reviewUnitId = outline.find((item) => item.id === node.id)?.reviewUnitId;
  if (!reviewUnitId) {
    return null;
  }
  const unit = reviewUnits.find((item) => item.id === reviewUnitId);
  if (
    !unit
    || (unit.effectiveStatus !== "unshown" && unit.effectiveStatus !== "stale")
  ) {
    return null;
  }
  const key = `${unit.id}:${unit.currentContentHash}`;
  return alreadySent.has(key)
    ? null
    : { unitId: unit.id, contentHash: unit.currentContentHash };
}
