import { workbenchCopy } from "../../copy";
import type { TurnStep } from "../../types";

export interface WorkLogListProps {
  steps: TurnStep[];
  defaultOpen?: boolean;
}

export default function WorkLogList({ steps, defaultOpen = false }: WorkLogListProps) {
  if (steps.length === 0) {
    return null;
  }

  return (
    <details className="work-log" open={defaultOpen}>
      <summary>{workbenchCopy.chat.workLogTitle(steps.length)}</summary>
      <ol>
        {steps.map((step) => (
          <li key={step.id} className={stepClass(step)}>
            <span aria-hidden="true">{stepPrefix(step)}</span>
            <span>{step.label}</span>
          </li>
        ))}
      </ol>
    </details>
  );
}

function stepClass(step: TurnStep): string {
  if (step.kind === "tool" && step.ok === false) {
    return "work-log-step is-failed";
  }
  if (step.kind === "tool" && step.ok === true) {
    return "work-log-step is-done";
  }
  return "work-log-step is-running";
}

function stepPrefix(step: TurnStep): string {
  if (step.kind === "tool" && step.ok === false) {
    return "✕";
  }
  if (step.kind === "tool" && step.ok === true) {
    return "✓";
  }
  return "•";
}
