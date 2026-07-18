export type WorkCreationKind = "series" | "scenario" | "rule" | "background";

export type WorkCreationInput = {
  kind: WorkCreationKind;
  name: string;
  summary: string;
  seriesId: string;
  overlay: boolean;
};

export type WorkCreationResult =
  | { ok: false; reason: "name_required" | "series_required" }
  | {
      ok: true;
      operation: "series";
      payload: { name: string; summary: string | null };
    }
  | {
      ok: true;
      operation: "scenario";
      payload: { name: string; summary: string | null; seriesId: string };
    }
  | {
      ok: true;
      operation: "content-package";
      payload: {
        kind: "rule" | "background";
        overlay: boolean;
        name: string;
        summary: string | null;
        seriesId: string | null;
      };
    };

export function creationSupportsOverlay(kind: WorkCreationKind): boolean {
  return kind === "background";
}

export function buildWorkCreationRequest(input: WorkCreationInput): WorkCreationResult {
  const name = input.name.trim();
  if (!name) {
    return { ok: false, reason: "name_required" };
  }
  const summary = input.summary.trim() || null;
  const seriesId = input.seriesId.trim();
  if (input.kind === "series") {
    return { ok: true, operation: "series", payload: { name, summary } };
  }
  if (input.kind === "scenario") {
    if (!seriesId) {
      return { ok: false, reason: "series_required" };
    }
    return {
      ok: true,
      operation: "scenario",
      payload: { name, summary, seriesId },
    };
  }
  return {
    ok: true,
    operation: "content-package",
    payload: {
      kind: input.kind,
      overlay: creationSupportsOverlay(input.kind) && input.overlay,
      name,
      summary,
      seriesId: seriesId || null,
    },
  };
}
