import type {
  DocumentCatalog,
  DocumentNode,
  DocumentSearchPage,
  ProductType,
} from "../types.ts";
import { ApiRequestError, fetchJson, fetchJsonResponse } from "./client.ts";

export function isMissingDocumentNode(error: unknown): boolean {
  return (
    error instanceof ApiRequestError
    && error.response.status === 404
    && error.message.includes("document_node_not_found")
  );
}

interface CachedNode {
  etag: string;
  node: DocumentNode;
}

export interface DocumentNodeClient {
  read: (productType: ProductType, nodeId: string) => Promise<DocumentNode>;
  invalidate: (productType: ProductType, nodeId: string) => void;
  invalidateMany: (nodeIds: string[]) => void;
}

export async function fetchDocumentCatalog(): Promise<DocumentCatalog> {
  return fetchJson<DocumentCatalog>("/build-workbench/api/documents");
}

export async function searchDocumentNodes(
  productType: ProductType,
  query: string,
  cursor?: string,
): Promise<DocumentSearchPage> {
  const parameters = new URLSearchParams({ q: query });
  if (cursor) {
    parameters.set("cursor", cursor);
  }
  return fetchJson<DocumentSearchPage>(
    `/build-workbench/api/documents/${encodeURIComponent(productType)}/search?${parameters.toString()}`,
  );
}

export function createDocumentNodeClient(): DocumentNodeClient {
  const cache = new Map<string, CachedNode>();
  return {
    async read(productType, nodeId) {
      const key = nodeCacheKey(productType, nodeId);
      const cached = cache.get(key);
      const headers = new Headers();
      if (cached) {
        headers.set("If-None-Match", cached.etag);
      }
      const { data, response } = await fetchJsonResponse<DocumentNode>(
        `/build-workbench/api/documents/${encodeURIComponent(productType)}/nodes/${encodeURIComponent(nodeId)}`,
        { headers },
      );
      if (response.status === 304) {
        if (!cached) {
          throw new Error("document_node_cache_miss");
        }
        return cached.node;
      }
      if (!data) {
        throw new Error("document_node_response_empty");
      }
      const etag = response.headers.get("ETag") ?? `"${data.etag}"`;
      cache.set(key, { etag, node: data });
      return data;
    },
    invalidate(productType, nodeId) {
      cache.delete(nodeCacheKey(productType, nodeId));
    },
    invalidateMany(nodeIds) {
      const ids = new Set(nodeIds);
      for (const [key, cached] of cache) {
        if (ids.has(cached.node.id)) {
          cache.delete(key);
        }
      }
    },
  };
}

export const documentNodeClient = createDocumentNodeClient();

function nodeCacheKey(productType: ProductType, nodeId: string): string {
  return `${productType}:${nodeId}`;
}
