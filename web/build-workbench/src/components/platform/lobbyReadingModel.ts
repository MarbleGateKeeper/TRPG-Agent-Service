import type { TableLobby, TableLobbyEntry } from "../../api/platformTables";

const CASTING_CARRIER_KEYS = new Set(["castingOptions", "pregenCharacters"]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && !Array.isArray(value) && typeof value === "object";
}

function withoutCastingCarriers(payload: unknown): unknown | undefined {
  if (!isRecord(payload)) return payload;
  const readingPayload: Record<string, unknown> = { ...payload };
  for (const key of CASTING_CARRIER_KEYS) delete readingPayload[key];
  if (isRecord(readingPayload.playerSetup)) {
    const playerSetup = withoutCastingCarriers(readingPayload.playerSetup);
    if (playerSetup === undefined) delete readingPayload.playerSetup;
    else readingPayload.playerSetup = playerSetup;
  }
  return Object.keys(readingPayload).length ? readingPayload : undefined;
}

export function lobbyReadingEntries(
  lobby: Pick<TableLobby, "contentEntries"> | null,
): TableLobbyEntry[] {
  const entries: TableLobbyEntry[] = [];
  for (const entry of lobby?.contentEntries ?? []) {
    if (CASTING_CARRIER_KEYS.has(entry.documentKey)) continue;
    const payload = withoutCastingCarriers(entry.payload);
    if (payload !== undefined) entries.push({ ...entry, payload });
  }
  return entries;
}
