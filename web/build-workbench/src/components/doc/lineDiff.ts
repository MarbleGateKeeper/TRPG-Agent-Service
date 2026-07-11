export type DiffLine = {
  kind: "same" | "added" | "removed";
  text: string;
};

const MAX_DIFF_CELLS = 4_000_000;

export function lineDiff(before: string, after: string): DiffLine[] {
  const beforeLines = before.split("\n");
  const afterLines = after.split("\n");
  if ((beforeLines.length + 1) * (afterLines.length + 1) > MAX_DIFF_CELLS) {
    return [
      ...beforeLines.map((text): DiffLine => ({ kind: "removed", text })),
      ...afterLines.map((text): DiffLine => ({ kind: "added", text })),
    ];
  }
  const longestCommonSubsequence: number[][] = Array.from(
    { length: beforeLines.length + 1 },
    () => new Array(afterLines.length + 1).fill(0),
  );

  for (let beforeIndex = beforeLines.length - 1; beforeIndex >= 0; beforeIndex -= 1) {
    for (let afterIndex = afterLines.length - 1; afterIndex >= 0; afterIndex -= 1) {
      longestCommonSubsequence[beforeIndex][afterIndex] =
        beforeLines[beforeIndex] === afterLines[afterIndex]
          ? longestCommonSubsequence[beforeIndex + 1][afterIndex + 1] + 1
          : Math.max(
            longestCommonSubsequence[beforeIndex + 1][afterIndex],
            longestCommonSubsequence[beforeIndex][afterIndex + 1],
          );
    }
  }

  const lines: DiffLine[] = [];
  let beforeIndex = 0;
  let afterIndex = 0;
  while (beforeIndex < beforeLines.length && afterIndex < afterLines.length) {
    if (beforeLines[beforeIndex] === afterLines[afterIndex]) {
      lines.push({ kind: "same", text: beforeLines[beforeIndex] });
      beforeIndex += 1;
      afterIndex += 1;
    } else if (
      longestCommonSubsequence[beforeIndex + 1][afterIndex]
      >= longestCommonSubsequence[beforeIndex][afterIndex + 1]
    ) {
      lines.push({ kind: "removed", text: beforeLines[beforeIndex] });
      beforeIndex += 1;
    } else {
      lines.push({ kind: "added", text: afterLines[afterIndex] });
      afterIndex += 1;
    }
  }
  while (beforeIndex < beforeLines.length) {
    lines.push({ kind: "removed", text: beforeLines[beforeIndex] });
    beforeIndex += 1;
  }
  while (afterIndex < afterLines.length) {
    lines.push({ kind: "added", text: afterLines[afterIndex] });
    afterIndex += 1;
  }
  return lines;
}
