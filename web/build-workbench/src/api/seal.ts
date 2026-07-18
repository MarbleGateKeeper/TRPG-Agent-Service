import type { DownloadableArtifact, ProductType, WorkbenchPreview, WorkbenchPreviewPayload, WorkbenchSession } from "../types";
import { postJson } from "./client.ts";
import { normalizePreview } from "./preview.ts";

export interface RowNativeMaterialization {
  status: "materialized" | "failed" | "skipped";
  entityId: string | null;
  versionId: string | null;
  reason: string | null;
}

export interface SealWorkbenchResult {
  ok: boolean;
  artifactIds?: string[];
  preview?: WorkbenchPreview;
  session?: WorkbenchSession;
  downloads?: DownloadableArtifact[];
  rowNative?: RowNativeMaterialization;
}

export async function sealWorkbench(productType: ProductType): Promise<SealWorkbenchResult> {
  const response = await postJson<Omit<SealWorkbenchResult, "preview"> & {
    preview?: WorkbenchPreviewPayload;
  }>("/build-workbench/api/seal", {
    productType,
  });
  return {
    ...response,
    preview: response.preview ? await normalizePreview(response.preview) : undefined,
  };
}
