import { workbenchCopy } from "../../copy.ts";
import { journeyFromLedgers } from "./journeyModel.ts";

export interface JourneyStripProps {
  ledgers: Record<string, unknown> | undefined;
  pendingReviewCount: number;
  onOpenSeal: () => void;
}

export default function JourneyStrip({ ledgers, pendingReviewCount, onOpenSeal }: JourneyStripProps) {
  const view = journeyFromLedgers(ledgers);
  return (
    <div className="journey-strip" aria-label={workbenchCopy.doc.journeyLabel}>
      <ol>
        {view.steps.map((step) => (
          <li key={step.key} className={`journey-step is-${step.state}`} title={step.label}>
            <span className="journey-dot" aria-hidden="true" />
            <span className="journey-label-full">{step.label}</span>
            <span className="journey-label-short">{step.shortLabel}</span>
          </li>
        ))}
      </ol>
      {view.extraMilestones > 0 && (
        <span className="journey-extra">{workbenchCopy.doc.journeyExtra(view.extraMilestones)}</span>
      )}
      {pendingReviewCount > 0 && (
        <button type="button" className="journey-pending" onClick={onOpenSeal}>
          {workbenchCopy.doc.journeyPending(pendingReviewCount)}
        </button>
      )}
    </div>
  );
}
