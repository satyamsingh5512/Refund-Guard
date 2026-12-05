import "server-only";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";

// The console talks to the payments service from the server only. The approver JWT lives in an
// httpOnly cookie, so page scripts never see it.
const API = process.env.PAYMENTS_URL ?? "http://localhost:8080";
export const TOKEN_COOKIE = "rg_token";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

async function token(): Promise<string> {
  const t = (await cookies()).get(TOKEN_COOKIE)?.value;
  if (!t) redirect("/login");
  return t;
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API}${path}`, {
    ...init,
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${await token()}`,
      ...(init.headers ?? {}),
    },
  });
  if (res.status === 401) redirect("/login?expired=1");
  const body = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    throw new ApiError(res.status, body?.error ?? "error", body?.message ?? `Request failed (${res.status})`);
  }
  return body as T;
}

export async function login(username: string, password: string): Promise<string | null> {
  const res = await fetch(`${API}/auth/login`, {
    method: "POST",
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) return null;
  return (await res.json()).token as string;
}
