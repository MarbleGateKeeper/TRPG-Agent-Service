import type { SealWorkbenchResult } from "../api/seal.ts";
import type { ProductType, WorkbenchPreview } from "../types.ts";

export interface SealFlowDependencies {
  postSeal: (productType: ProductType) => Promise<SealWorkbenchResult>;
  applyPreview: (preview: WorkbenchPreview) => void;
  refreshPreview: () => Promise<unknown>;
  recordError: (error: unknown) => void;
}

export async function executeSealFlow(
  productType: ProductType,
  dependencies: SealFlowDependencies,
): Promise<SealWorkbenchResult> {
  let result: SealWorkbenchResult;
  try {
    result = await dependencies.postSeal(productType);
  } catch (error) {
    dependencies.recordError(error);
    throw error;
  }

  if (result.preview) {
    dependencies.applyPreview(result.preview);
    return result;
  }

  try {
    await dependencies.refreshPreview();
  } catch (error) {
    dependencies.recordError(error);
  }
  return result;
}
