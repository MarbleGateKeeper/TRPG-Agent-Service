export type PreparationCountdown = {
  expired: boolean;
  days: number;
  hours: number;
  minutes: number;
};

export function preparationCountdown(
  deadlineAt: string,
  nowMs: number,
): PreparationCountdown | null {
  const deadlineMs = Date.parse(deadlineAt);
  if (!Number.isFinite(deadlineMs)) {
    return null;
  }
  const remainingMinutes = Math.max(0, Math.ceil((deadlineMs - nowMs) / 60_000));
  const days = Math.floor(remainingMinutes / (24 * 60));
  const hours = Math.floor((remainingMinutes % (24 * 60)) / 60);
  const minutes = remainingMinutes % 60;
  return {
    expired: deadlineMs <= nowMs,
    days,
    hours,
    minutes,
  };
}
