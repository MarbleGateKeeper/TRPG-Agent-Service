export function shouldCancelPendingConfirmation(
  previousScopeKey: string,
  nextScopeKey: string,
  hasPendingRequest: boolean,
): boolean {
  return hasPendingRequest && previousScopeKey !== nextScopeKey;
}
