import type { WorkbenchSession } from "../types";

export class ApiRequestError extends Error {
  response: Response;

  constructor(message: string, response: Response) {
    super(message);
    this.name = "ApiRequestError";
    this.response = response;
  }
}

function jsonHeaders(headers?: HeadersInit): Headers {
  const merged = new Headers(headers);
  if (!merged.has("Accept")) {
    merged.set("Accept", "application/json");
  }
  return merged;
}

export async function fetchJson<T>(url: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(url, {
    ...init,
    credentials: "same-origin",
    headers: jsonHeaders(init.headers),
  });

  if (!response.ok) {
    throw new ApiRequestError(await apiErrorDetail(response, url), response);
  }

  return (await response.json()) as T;
}

export async function fetchJsonResponse<T>(
  url: string,
  init: RequestInit = {},
): Promise<{ data: T | undefined; response: Response }> {
  const response = await fetch(url, {
    ...init,
    credentials: "same-origin",
    headers: jsonHeaders(init.headers),
  });

  if (response.status === 304) {
    return { data: undefined, response };
  }
  if (!response.ok) {
    throw new ApiRequestError(await apiErrorDetail(response, url), response);
  }
  return { data: (await response.json()) as T, response };
}

export async function postJson<T>(url: string, payload: unknown): Promise<T> {
  return fetchJson<T>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function postForm<T>(url: string, formData: FormData): Promise<T> {
  const response = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: jsonHeaders(),
    body: formData,
  });

  if (!response.ok) {
    throw new ApiRequestError(await apiErrorDetail(response, url), response);
  }

  return (await response.json()) as T;
}

export async function apiErrorDetail(response: Response, url: string): Promise<string> {
  const fallback = `${url} failed with ${response.status}`;
  try {
    const body = await response.clone().json();
    const detail = body?.detail;
    if (typeof detail === "string") {
      if (response.status === 409 && detail === "workspace_conflict") {
        return "工作台已被更新，请刷新后重试";
      }
      return `${response.status} ${detail}`;
    }
    if (detail && typeof detail === "object") {
      const reason = (detail as { reason?: unknown }).reason;
      if (response.status === 409 && reason === "workspace_conflict") {
        return "工作台已被更新，请刷新后重试";
      }
      return typeof reason === "string" ? `${response.status} ${reason}` : fallback;
    }
  } catch {
    return fallback;
  }
  return fallback;
}

export function removeTokenQueryParam() {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("token")) {
    return;
  }

  url.searchParams.delete("token");
  const query = url.searchParams.toString();
  window.history.replaceState(window.history.state, "", `${url.pathname}${query ? `?${query}` : ""}${url.hash}`);
}

let ownerTokenConsumption: { token: string; promise: Promise<void> } | null = null;

export async function consumeOwnerTokenFromUrl(): Promise<void> {
  const url = new URL(window.location.href);
  const token = url.searchParams.get("token");
  if (!token) {
    return;
  }
  if (ownerTokenConsumption?.token === token) {
    return ownerTokenConsumption.promise;
  }

  const promise = postJson<{ session?: WorkbenchSession }>("/build-workbench/api/auth/consume-token", { token }).then(
    () => {
      removeTokenQueryParam();
    },
    (error) => {
      if (ownerTokenConsumption?.token === token) {
        ownerTokenConsumption = null;
      }
      throw error;
    },
  );
  ownerTokenConsumption = { token, promise };
  return promise;
}
