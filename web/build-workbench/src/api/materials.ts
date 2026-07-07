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

export function normalizeMaterialUrl(value: string): string | null {
  const trimmed = value.trim();
  if (!trimmed) {
    return null;
  }
  const candidate = /^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
  try {
    const url = new URL(candidate);
    if (!["http:", "https:"].includes(url.protocol) || !url.hostname) {
      return null;
    }
    return url.toString().replace(/\/$/, url.pathname === "/" && !url.search && !url.hash ? "" : "/");
  } catch {
    return null;
  }
}

export async function registerWorkbenchUrlMaterial(url: string): Promise<{
  material: MaterialItem;
}> {
  const normalized = normalizeMaterialUrl(url);
  if (!normalized) {
    throw new Error("invalid_material_url");
  }
  return postJson<{ material: MaterialItem }>("/build-workbench/api/materials/register-url", {
    url: normalized,
  });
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
