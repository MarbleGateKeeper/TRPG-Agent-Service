import type { ReactNode } from "react";

import { selectSplitPane } from "./splitPaneModel.ts";

export interface SplitPaneDefinition<Pane extends string> {
  id: Pane;
  label: string;
  ariaLabel: string;
  className: string;
  content: ReactNode;
  count?: number;
}

export interface SplitPaneShellProps<Pane extends string> {
  panes: readonly [SplitPaneDefinition<Pane>, SplitPaneDefinition<Pane>];
  activePane: Pane;
  onPaneChange: (pane: Pane) => void;
  mainClassName: string;
  mobilePaneClassPrefix: string;
  tabsClassName: string;
  tabsLabel: string;
}

export default function SplitPaneShell<Pane extends string>({
  panes,
  activePane,
  onPaneChange,
  mainClassName,
  mobilePaneClassPrefix,
  tabsClassName,
  tabsLabel,
}: SplitPaneShellProps<Pane>) {
  const paneIds = panes.map((pane) => pane.id);
  return (
    <>
      <div className={`${mainClassName} ${mobilePaneClassPrefix}${activePane}`}>
        {panes.map((pane) => (
          <section className={pane.className} aria-label={pane.ariaLabel} key={pane.id}>
            {pane.content}
          </section>
        ))}
      </div>
      <nav className={tabsClassName} aria-label={tabsLabel}>
        {panes.map((pane) => (
          <button
            key={pane.id}
            type="button"
            className={activePane === pane.id ? "is-active" : ""}
            aria-pressed={activePane === pane.id}
            onClick={() => onPaneChange(selectSplitPane(pane.id, paneIds, panes[0].id))}
          >
            {pane.label}
            {pane.count && pane.count > 0 ? <span>{pane.count}</span> : null}
          </button>
        ))}
      </nav>
    </>
  );
}
