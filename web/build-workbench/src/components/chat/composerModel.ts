import type { WorkbenchSendContext } from "../../state/useWorkbench.ts";
import type { SourceAnchor } from "../../types.ts";
import { mergeAnchors } from "../doc/anchorModel.ts";

export type ComposerContext =
  | { kind: "material"; id: string; title: string }
  | {
      kind: "source-anchor";
      title: string;
      anchor: SourceAnchor;
      intent: "discussion" | "change-request";
    };

export function composePayload(
  text: string,
  contexts: ComposerContext[],
): { messageText: string; context: WorkbenchSendContext } {
  const materialIds = contexts
    .filter((context): context is Extract<ComposerContext, { kind: "material" }> => context.kind === "material")
    .map((context) => context.id);
  const anchorContexts = contexts.filter(
    (context): context is Extract<ComposerContext, { kind: "source-anchor" }> => context.kind === "source-anchor",
  );
  const sourceAnchors = anchorContexts.reduce<SourceAnchor[]>(
    (current, context) => mergeAnchors(current, context.anchor),
    [],
  );
  const intent = anchorContexts.some((context) => context.intent === "change-request")
    ? "change-request"
    : sourceAnchors.length > 0
      ? "discussion"
      : undefined;
  return {
    messageText: text,
    context: {
      ...(intent ? { intent } : {}),
      ...(sourceAnchors.length ? { sourceAnchors } : {}),
      ...(materialIds.length ? { selectedMaterialIds: [...new Set(materialIds)] } : {}),
    },
  };
}
