import type { MaterialItem } from "../types";
import { fetchJson, postForm, postJson } from "./client.ts";

export async function uploadWorkbenchMaterial(file: File): Promise<{
  material: MaterialItem;
  artifact?: unknown;
}> {
  const formData = new FormData();
  formData.set("file", file);
  return postForm<{ material: MaterialItem; artifact?: unknown }>("/build-workbench/api/materials/upload", formData);
}

export async function attachWorkbenchMaterialToMessage(materialId: string): Promise<{
  ok: boolean;
  materialId: string;
  attachedMaterialIds: string[];
}> {
  return postJson<{
    ok: boolean;
    materialId: string;
    attachedMaterialIds: string[];
  }>(`/build-workbench/api/materials/${encodeURIComponent(materialId)}/attach-to-message`, {});
}

export async function deselectWorkbenchMaterial(materialId: string): Promise<{
  ok: boolean;
  materialId: string;
  selectedMaterialIds: string[];
  messageAttachments: string[];
}> {
  return postJson<{
    ok: boolean;
    materialId: string;
    selectedMaterialIds: string[];
    messageAttachments: string[];
  }>(`/build-workbench/api/materials/${encodeURIComponent(materialId)}/deselect`, {});
}

export async function removeWorkbenchMaterial(materialId: string): Promise<{
  ok: boolean;
  materialId: string;
}> {
  return fetchJson<{ ok: boolean; materialId: string }>(
    `/build-workbench/api/materials/${encodeURIComponent(materialId)}`,
    {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    },
  );
}
