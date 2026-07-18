export function mergeDescriptionIds(
  existing?: string,
  hintId?: string,
  errorId?: string,
): string | undefined {
  const ids = [existing, hintId, errorId]
    .flatMap((value) => value?.split(/\s+/) ?? [])
    .filter(Boolean);
  const merged = [...new Set(ids)].join(" ");
  return merged || undefined;
}
