import { workbenchCopy } from "../../copy.ts";
import type { WorkbenchSendContext } from "../../state/useWorkbench";

export type ComposerContext =
  | { kind: "section"; title: string }
  | { kind: "material"; id: string; title: string }
  | { kind: "review"; id: string; title: string }
  | { kind: "agenda"; id: string; title: string };

export function composePayload(text: string, contexts: ComposerContext[]): { messageText: string; context: WorkbenchSendContext } {
  const sectionLines = contexts
    .filter((context): context is Extract<ComposerContext, { kind: "section" }> => context.kind === "section")
    .map((context) => workbenchCopy.chat.sectionPrefix(context.title));
  const materialIds = contexts
    .filter((context): context is Extract<ComposerContext, { kind: "material" }> => context.kind === "material")
    .map((context) => context.id);
  const reviews = contexts.filter(
    (context): context is Extract<ComposerContext, { kind: "review" }> => context.kind === "review",
  );
  const reviewLines = reviews.slice(1).map((context) => workbenchCopy.chat.reviewPrefix(context.title));
  const agendaLines = contexts
    .filter((context): context is Extract<ComposerContext, { kind: "agenda" }> => context.kind === "agenda")
    .map((context) => workbenchCopy.chat.agendaPrefix(context.title));
  const prefixes = [...sectionLines, ...reviewLines, ...agendaLines];

  return {
    messageText: [...prefixes, text].join(prefixes.length ? "\n" : ""),
    context: {
      selectedMaterialIds: materialIds.length ? materialIds : undefined,
      selectedReviewBlockId: reviews[0]?.id,
    },
  };
}
