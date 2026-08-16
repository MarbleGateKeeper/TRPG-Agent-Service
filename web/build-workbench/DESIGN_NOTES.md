# Build Workbench Design Notes

The shipped interface uses a paper-light visual system: warm paper surfaces, charcoal text, restrained borders, and compact operational layouts. There is no dark theme.

Semantic colors:

- Vermilion: destructive actions, blockers, and errors.
- Bamboo: success, readiness, and accepted state.
- Amber: attention, progress, and non-blocking warnings.
- Paper and ink tokens: surfaces, borders, and text hierarchy.

CSS ownership:

- `theme.css` owns tokens and color literals.
- `styles.css` is the ordered import entry.
- `styles/base.css`, `home.css`, `foundation.css`, `platform.css`, and `workbench.css` own domain rules.
- `styles/responsive.css` owns media queries and breakpoints.

The workbench retains a two-pane desktop shell, compact outline behavior, and mobile pane tabs. Motion is limited to state feedback and must honor reduced-motion preferences.
