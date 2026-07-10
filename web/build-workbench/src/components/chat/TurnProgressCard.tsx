import { Pause } from "lucide-react";
import { useEffect, useState } from "react";
import { workbenchCopy } from "../../copy";
import type { PollingState } from "../../state/turnPolling";
import type { TaskView } from "../../types.ts";
import WorkLogList from "./WorkLogList";
import { taskProgressModel } from "./taskProgressModel.ts";

export interface TurnProgressCardProps {
  task: TaskView;
  polling: PollingState;
  onPause: (rootTurnId: string) => Promise<void> | void;
  onRetry?: () => void;
}

export default function TurnProgressCard({ task, polling, onPause, onRetry }: TurnProgressCardProps) {
  const [now, setNow] = useState(() => Date.now());
  const model = taskProgressModel(task, now);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  if (task.status === "interrupted") {
    return (
      <article className="turn-progress-card is-interrupted">
        <strong>{model.statusText}</strong>
        <p>{task.outcomeSummary || workbenchCopy.chat.interrupted}</p>
        <WorkLogList steps={task.steps} />
        {onRetry && (
          <button type="button" className="secondary-button" onClick={onRetry}>
            {workbenchCopy.chat.retry}
          </button>
        )}
      </article>
    );
  }

  return (
    <article className={`turn-progress-card is-${task.status}`}>
      <header>
        <span className="progress-dot" aria-hidden="true" />
        <div>
          <strong>{model.statusText}</strong>
          <span>{workbenchCopy.chat.elapsed(model.elapsedSeconds)}</span>
        </div>
      </header>
      <section className="task-current-action">
        <span>{workbenchCopy.chat.currentAction}</span>
        <strong>{model.currentAction}</strong>
      </section>
      <dl className="task-freshness">
        <div>
          <dt>{workbenchCopy.chat.lastProgress}</dt>
          <dd>{formatAge(model.lastProgressSeconds)}</dd>
        </div>
        {model.lastProgressSeconds === null && model.heartbeatSeconds !== null && (
          <div>
            <dt>{workbenchCopy.chat.heartbeat}</dt>
            <dd>{formatAge(model.heartbeatSeconds)}</dd>
          </div>
        )}
      </dl>
      {model.outcomeText && <p className="task-outcome">{model.outcomeText}</p>}
      {model.validationChangeText && <p className="task-validation-change">{model.validationChangeText}</p>}
      {model.recentCompleted.length > 0 && (
        <section className="task-recent-completed">
          <strong>{workbenchCopy.chat.recentCompleted}</strong>
          <ul>
            {model.recentCompleted.map((step) => <li key={step.id}>{step.label}</li>)}
          </ul>
        </section>
      )}
      <WorkLogList steps={task.steps} />
      {polling.unstable && <p className="unstable-note">{workbenchCopy.chat.unstable}</p>}
      {(model.canPause || model.pausePending) && (
        <button
          type="button"
          className="secondary-button task-pause-button"
          disabled={model.pausePending}
          onClick={() => void onPause(task.rootTurnId)}
        >
          <Pause aria-hidden="true" size={15} />
          <span>{model.pausePending ? workbenchCopy.chat.pausing : workbenchCopy.chat.pauseTask}</span>
        </button>
      )}
    </article>
  );
}

function formatAge(seconds: number | null): string {
  return seconds === null ? workbenchCopy.chat.noProgressYet : workbenchCopy.chat.secondsAgo(seconds);
}
