export const AUTO_CONTINUE_MAX_ROUNDS = 3;
export const AUTO_CONTINUE_MESSAGE = "继续";
export const AUTO_CONTINUE_STORAGE_KEY = "build-workbench:auto-continue";

export interface AutoContinueTurnResult {
  budgetExhausted?: boolean;
  authorOptions?: unknown[] | null;
  processing?: {
    workspaceChanged?: boolean;
  } | null;
}

export function shouldAutoContinue(
  turnResult: AutoContinueTurnResult | undefined,
  roundsUsed: number,
  enabled: boolean,
): boolean {
  if (!enabled || roundsUsed >= AUTO_CONTINUE_MAX_ROUNDS) {
    return false;
  }
  if (!turnResult?.budgetExhausted) {
    return false;
  }
  if ((turnResult.authorOptions ?? []).length > 0) {
    return false;
  }
  return turnResult.processing?.workspaceChanged === true;
}
