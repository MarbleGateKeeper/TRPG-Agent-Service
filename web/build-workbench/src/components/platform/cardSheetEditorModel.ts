export type CardSheetFieldKind = "string" | "number" | "boolean" | "json";

export type CardSheetField = {
  key: string;
  kind: CardSheetFieldKind;
  value: unknown;
};

export function parseCardSheetObject(value: string): Record<string, unknown> {
  const parsed: unknown = JSON.parse(value);
  if (parsed === null || Array.isArray(parsed) || typeof parsed !== "object") {
    throw new Error("invalid_sheet_object");
  }
  return parsed as Record<string, unknown>;
}

export function inferCardSheetFields(sheet: Record<string, unknown>): CardSheetField[] {
  return Object.entries(sheet).flatMap(([key, value]) => {
    if (key === "trpgProvenance") return [];
    const kind: CardSheetFieldKind = typeof value === "string"
      ? "string"
      : typeof value === "number"
        ? "number"
        : typeof value === "boolean"
          ? "boolean"
          : "json";
    return [{ key, kind, value }];
  });
}

export function updateCardSheetField(
  sheet: Record<string, unknown>,
  key: string,
  input: string | boolean,
  kind: CardSheetFieldKind,
): Record<string, unknown> {
  if (key === "trpgProvenance") {
    throw new Error("card_sheet_provenance_read_only");
  }
  let value: unknown;
  if (kind === "boolean") {
    value = typeof input === "boolean" ? input : input === "true";
  } else if (kind === "number") {
    if (String(input).trim() === "") throw new Error("invalid_sheet_number");
    value = Number(input);
    if (!Number.isFinite(value)) throw new Error("invalid_sheet_number");
  } else if (kind === "json") {
    value = JSON.parse(String(input));
  } else {
    value = String(input);
  }
  return { ...sheet, [key]: value };
}
