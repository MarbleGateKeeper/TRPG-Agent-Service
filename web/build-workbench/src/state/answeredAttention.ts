export function answeredKey(attentionId: string, sourceHash: string): string {
  return `${attentionId}:${sourceHash}`;
}

export function pruneAnswered(
  answered: ReadonlySet<string>,
  liveItems: Array<{ id: string; sourceHash: string }>,
): Set<string> {
  const live = new Set(liveItems.map((item) => answeredKey(item.id, item.sourceHash)));
  return new Set([...answered].filter((key) => live.has(key)));
}
