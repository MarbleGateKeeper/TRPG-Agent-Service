export type PlatformAccount = {
  qqUserId: string;
  isAdmin: boolean;
  canCreate: boolean;
  mustChangePassword: boolean;
};

export class PlatformAuthError extends Error {
  status: number;
  detail: unknown;

  constructor(message: string, status: number, detail: unknown = message) {
    super(message);
    this.name = "PlatformAuthError";
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  const response = await fetch(path, {
    ...init,
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    let detail: unknown = "request_failed";
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (payload.detail !== undefined) {
        detail = payload.detail;
      }
    } catch {
      detail = "request_failed";
    }
    const message = typeof detail === "string"
      ? detail
      : detail && typeof detail === "object" && typeof (detail as { reason?: unknown }).reason === "string"
        ? (detail as { reason: string }).reason
        : "request_failed";
    throw new PlatformAuthError(message, response.status, detail);
  }
  return (await response.json()) as T;
}

function post<T>(path: string, payload?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: payload === undefined ? undefined : { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
}

export async function login(username: string, password: string): Promise<PlatformAccount> {
  return post<PlatformAccount>("/platform/api/auth/login", { username, password });
}

export async function me(): Promise<PlatformAccount> {
  return request<PlatformAccount>("/platform/api/auth/me");
}

export async function changePassword(
  currentPassword: string,
  newPassword: string,
): Promise<PlatformAccount> {
  return post<PlatformAccount>("/platform/api/auth/change-password", {
    currentPassword,
    newPassword,
  });
}

export async function logout(): Promise<void> {
  await post<{ ok: boolean }>("/platform/api/auth/logout");
}

export const platformAuth = { login, me, changePassword, logout };
