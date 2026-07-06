import { postJson } from "./client.ts";
import type { WorkbenchSession } from "../types";

export async function archiveAndCreateWorkbench(): Promise<{ session: WorkbenchSession }> {
  return postJson<{ session: WorkbenchSession }>(
    "/build-workbench/api/sessions/archive-and-create",
    {},
  );
}
