import { useMemo, useState } from "react";
import { statusLabel, workbenchCopy } from "../../copy.ts";
import type { DecisionAgendaProjection, ProductType } from "../../types";
import { journeyFromLedgers } from "./journeyModel.ts";
import { roadmapFromAgenda } from "./roadmapModel.ts";

export interface JourneyStripProps {
  ledgers: Record<string, unknown> | undefined;
  productType?: ProductType;
  pendingReviewCount: number;
  onOpenDecisions: () => void;
}

export default function JourneyStrip({ ledgers, productType = "scenario", pendingReviewCount, onOpenDecisions }: JourneyStripProps) {
  const [expanded, setExpanded] = useState(false);
  const roadmap = useMemo(
    () => roadmapFromAgenda(decisionAgendaForProduct(ledgers, productType)),
    [ledgers, productType],
  );
  const fallback = journeyFromLedgers(ledgers);
  const compactSteps = roadmap
    ? roadmap.stages.map((stage) => ({
        key: stage.key,
        label: stage.title,
        shortLabel: shortRoadmapLabel(stage.title),
        state: stage.state,
      }))
    : fallback.steps;
  return (
    <div className={`journey-strip ${expanded && roadmap ? "is-expanded" : ""}`} aria-label={workbenchCopy.doc.journeyLabel}>
      <div className="journey-strip-main">
        <ol>
          {compactSteps.map((step) => (
            <li key={step.key} className={`journey-step is-${step.state}`} title={step.label}>
              <span className="journey-dot" aria-hidden="true" />
              <span className="journey-label-full">{step.label}</span>
              <span className="journey-label-short">{step.shortLabel}</span>
            </li>
          ))}
        </ol>
        {roadmap ? (
          <span className="journey-progress">
            {workbenchCopy.doc.roadmapProgress(roadmap.progress.decided, roadmap.progress.visible)}
          </span>
        ) : fallback.extraMilestones > 0 ? (
          <span className="journey-extra">{workbenchCopy.doc.journeyExtra(fallback.extraMilestones)}</span>
        ) : null}
        {pendingReviewCount > 0 && (
          <button type="button" className="journey-pending" onClick={onOpenDecisions}>
            {workbenchCopy.doc.journeyPending(pendingReviewCount)}
          </button>
        )}
        {roadmap && (
          <button
            type="button"
            className="journey-toggle"
            aria-expanded={expanded}
            onClick={() => setExpanded((current) => !current)}
          >
            {expanded ? workbenchCopy.doc.roadmapCollapse : workbenchCopy.doc.roadmapExpand}
          </button>
        )}
      </div>
      {roadmap && expanded && (
        <div className="journey-roadmap-panel">
          {roadmap.stages.map((stage) => (
            <section key={stage.key} className="journey-roadmap-stage">
              <h3>{stage.title}</h3>
              <ul>
                {stage.items.map((item) => (
                  <li key={item.kind}>
                    <span className={`agenda-status is-${item.badgeKey}`}>{statusLabel(item.status)}</span>
                    <strong>{item.title}</strong>
                    {item.summary && <p>{item.summary}</p>}
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}

function decisionAgendaForProduct(
  ledgers: Record<string, unknown> | undefined,
  productType: ProductType,
): DecisionAgendaProjection | undefined {
  const agendas = ledgers?.decisionAgendas;
  if (!agendas || typeof agendas !== "object" || Array.isArray(agendas)) {
    return undefined;
  }
  const byProduct = agendas as Record<string, DecisionAgendaProjection>;
  return byProduct[productType] ?? byProduct.scenario ?? Object.values(byProduct)[0];
}

function shortRoadmapLabel(label: string): string {
  return label.length > 3 ? label.slice(0, 3) : label;
}
