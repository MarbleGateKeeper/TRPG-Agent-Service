import { useEffect, useState } from "react";
import { workbenchCopy } from "../../copy";
import type { PollingState } from "../../state/turnPolling";
import WorkLogList from "./WorkLogList";

export interface TurnProgressCardProps {
  polling: PollingState;
  onRetry?: () => void;
}

export default function TurnProgressCard({ polling, onRetry }: TurnProgressCardProps) {
  const [now, setNow] = useState(() => Date.now());
  const turn = polling.turn;

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  if (!turn) {
    return null;
  }

  if (turn.status === "interrupted") {
    return (
      <article className="turn-progress-card is-interrupted">
        <p>{workbenchCopy.chat.interrupted}</p>
        {onRetry && (
          <button type="button" className="secondary-button" onClick={onRetry}>
            {workbenchCopy.chat.retry}
          </button>
        )}
      </article>
    );
  }

  return (
    <article className="turn-progress-card">
      <header>
        <span className="progress-dot" aria-hidden="true" />
        <div>
          <strong>{workbenchCopy.chat.thinking}</strong>
          <span>{workbenchCopy.chat.elapsed(elapsedSeconds(turn.startedAt, now))}</span>
        </div>
      </header>
      <WorkLogList steps={turn.steps} defaultOpen />
      {polling.unstable && <p className="unstable-note">{workbenchCopy.chat.unstable}</p>}
    </article>
  );
}

function elapsedSeconds(startedAt: string | undefined, now: number): number {
  if (!startedAt) {
    return 0;
  }
  const started = new Date(startedAt).getTime();
  if (Number.isNaN(started)) {
    return 0;
  }
  return Math.max(0, Math.round((now - started) / 1000));
}
