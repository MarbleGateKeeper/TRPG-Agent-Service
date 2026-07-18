import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { aggregateStyleSource, loadStyleGraph } from "../../styles.test-helpers.mjs";

async function source(name) {
  try {
    return await readFile(new URL(name, import.meta.url), "utf8");
  } catch {
    return "";
  }
}

test("ConfirmDialog exposes modal semantics and complete keyboard focus management", async () => {
  const dialog = await source("./ConfirmDialog.tsx");
  const provider = await source("./ConfirmationProvider.tsx");
  assert.match(dialog, /role="dialog"/);
  assert.match(dialog, /aria-modal="true"/);
  assert.match(dialog, /aria-labelledby/);
  assert.match(dialog, /Escape/);
  assert.match(dialog, /event\.shiftKey/);
  assert.match(dialog, /nextDialogFocusIndex/);
  assert.match(dialog, /openerRef\.current\?\.isConnected/);
  assert.match(dialog, /destructive/);
  assert.doesNotMatch(dialog, /\bbusy\b/);
  assert.match(dialog, /event\.key === "Escape"[\s\S]*?onCancel\(\)/);
  assert.match(dialog, /event\.target === event\.currentTarget[\s\S]*?onCancel\(\)/);
  assert.match(provider, /requestRef\.current/);
  assert.match(provider, /resolve\(false\)/);
});

test("route scope changes cancel pending confirmations without capturing dialog controls", async () => {
  const app = await source("../../App.tsx");
  const interactionProviders = await source("./InteractionProviders.tsx");
  const provider = await source("./ConfirmationProvider.tsx");
  assert.match(app, /function InteractionRoot/);
  assert.match(app, /<InteractionProviders>[\s\S]*?<Outlet\s*\/>[\s\S]*?<\/InteractionProviders>/);
  assert.match(app, /element:\s*<InteractionRoot\s*\/>/);
  assert.doesNotMatch(app, /<InteractionProviders><RouterProvider/);
  assert.match(interactionProviders, /useLocation\(\)/);
  assert.match(interactionProviders, /scopeKey=\{location\.key\}/);
  assert.match(provider, /scopeKey: string/);
  assert.match(provider, /shouldCancelPendingConfirmation/);
  assert.match(provider, /useRef\(scopeKey\)/);
  assert.match(provider, /settle\(false\)/);
  assert.match(provider, /const openerRef = requestRef\.current\?\.openerRef/);
});

test("foundation styles source overlay colors from the theme token", async () => {
  const styles = aggregateStyleSource(await loadStyleGraph(new URL("../../styles.css", import.meta.url)));
  const theme = await source("../../theme.css");
  const backdrop = styles.match(/\.confirm-dialog-backdrop\s*\{([\s\S]*?)\}/)?.[1] ?? "";
  assert.match(theme, /--overlay-backdrop:\s*[^;]+;/);
  assert.match(backdrop, /background:\s*var\(--overlay-backdrop\)/);
  assert.doesNotMatch(backdrop, /(?:#|\brgb\(|\bhsl\()/);
});

test("ToastProvider owns bounded lifecycle timers and an accessible live region", async () => {
  const toast = await source("./ToastProvider.tsx");
  assert.match(toast, /role="region"/);
  assert.match(toast, /aria-live="polite"/);
  assert.match(toast, /setTimeout/);
  assert.match(toast, /clearTimeout/);
  assert.match(toast, /timersRef\.current/);
  assert.match(toast, /useToast/);
  assert.doesNotMatch(toast, /role="status"/);
});

test("FormField wires native state and accessible descriptions to its control", async () => {
  const field = await source("./FormField.tsx");
  assert.match(field, /cloneElement/);
  assert.match(field, /aria-describedby/);
  assert.match(field, /aria-invalid/);
  assert.match(field, /required/);
  assert.match(field, /disabled/);
  assert.match(field, /role="alert"/);
});

test("DetailView renders every normalized value kind without JSON pre blocks", async () => {
  const detail = await source("./DetailView.tsx");
  assert.match(detail, /normalizeDetailValue/);
  assert.match(detail, /case "object"/);
  assert.match(detail, /case "array"/);
  assert.match(detail, /case "null"/);
  assert.match(detail, /case "guard"/);
  assert.match(detail, /detailCycleGuard/);
  assert.match(detail, /detailDepthGuard/);
  assert.doesNotMatch(detail, /key=\{child\.path\}/);
  assert.match(detail, /key=\{String\(child\.key\)\}/);
  assert.match(detail, /key=\{index\}/);
  assert.doesNotMatch(detail, /JSON\.stringify/);
  assert.doesNotMatch(detail, /<pre/);
});

test("SplitPaneShell is controlled and WorkbenchShell reuses it without changing public classes", async () => {
  const split = await source("./SplitPaneShell.tsx");
  const workbench = await source("../shell/WorkbenchShell.tsx");
  assert.match(split, /aria-pressed/);
  assert.match(split, /selectSplitPane/);
  assert.match(split, /activePane/);
  assert.match(workbench, /<SplitPaneShell/);
  for (const className of [
    "workbench-main",
    "workbench-chat",
    "workbench-workspace",
    "mobile-workbench-tabs",
  ]) {
    assert.match(workbench, new RegExp(className));
  }
  assert.match(workbench, /decisionCount/);
});
