export function pendingCounts({
  catalog,
  preview,
}: {
  catalog: { attentionCount?: number } | null | undefined;
  preview:
    | {
        attentionCount?: number;
        readiness?: { blockers?: unknown[] };
      }
    | null
    | undefined;
}): { decisions: number; blockers: number } {
  return {
    decisions: catalog?.attentionCount ?? preview?.attentionCount ?? 0,
    blockers: preview?.readiness?.blockers?.length ?? 0,
  };
}
