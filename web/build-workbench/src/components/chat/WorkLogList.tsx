import { workbenchCopy } from "../../copy";
import type { TurnStep } from "../../types";
import { workLogPresentation } from "./taskProgressModel.ts";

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
        {steps.map((step) => {
          const presentation = workLogPresentation(step);
          return (
            <li key={step.id} className={presentation.className}>
              <span aria-hidden="true">{presentation.prefix}</span>
              <span>
                <strong>{step.label}</strong>
                {presentation.detail && <small>{presentation.detail}</small>}
              </span>
            </li>
          );
        })}
      </ol>
    </details>
  );
}
