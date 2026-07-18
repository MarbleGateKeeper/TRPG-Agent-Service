export function nextDialogFocusIndex(
  currentIndex: number,
  focusableCount: number,
  shiftKey: boolean,
): number {
  if (focusableCount <= 0) {
    return -1;
  }
  if (currentIndex < 0 || currentIndex >= focusableCount) {
    return shiftKey ? focusableCount - 1 : 0;
  }
  if (shiftKey && currentIndex === 0) {
    return focusableCount - 1;
  }
  if (!shiftKey && currentIndex === focusableCount - 1) {
    return 0;
  }
  return currentIndex;
}
