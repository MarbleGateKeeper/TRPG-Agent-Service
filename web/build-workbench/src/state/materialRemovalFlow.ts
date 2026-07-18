export interface MaterialRemovalFlowDependencies {
  deleteMaterial: (materialId: string) => Promise<unknown>;
  applyRemoval: (materialId: string) => void;
  refreshPreview: () => Promise<unknown>;
  recordError: (error: unknown) => void;
}

export async function executeMaterialRemovalFlow(
  materialId: string,
  dependencies: MaterialRemovalFlowDependencies,
): Promise<void> {
  try {
    await dependencies.deleteMaterial(materialId);
  } catch (error) {
    dependencies.recordError(error);
    throw error;
  }

  dependencies.applyRemoval(materialId);
  try {
    await dependencies.refreshPreview();
  } catch (error) {
    dependencies.recordError(error);
  }
}
