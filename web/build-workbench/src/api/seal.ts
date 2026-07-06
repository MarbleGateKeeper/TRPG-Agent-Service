import type { DownloadableArtifact, ProductType, WorkbenchPreview, WorkbenchPreviewPayload, WorkbenchSession } from "../types";
import { postJson } from "./client.ts";
import { normalizePreview } from "./preview.ts";

export async function sealWorkbench(productType: ProductType): Promise<{
  ok: boolean;
  artifactIds?: string[];
  preview?: WorkbenchPreview;
  session?: WorkbenchSession;
  downloads?: DownloadableArtifact[];
}> {
  const response = await postJson<{
    ok: boolean;
    artifactIds?: string[];
    preview?: WorkbenchPreviewPayload;
    session?: WorkbenchSession;
    downloads?: DownloadableArtifact[];
  }>("/build-workbench/api/seal", {
    productType,
  });
  return {
    ...response,
    preview: response.preview ? await normalizePreview(response.preview) : undefined,
  };
}
