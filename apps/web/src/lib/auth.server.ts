import "server-only";

import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";

import { getMe } from "@/lib/api/auth";
import type { Me } from "@/lib/api/types";

const SAME_ORIGIN = "http://nexus.invalid";

/**
 * Relative in-app paths only: never an absolute or protocol-relative URL.
 *
 * Browsers remove tabs and newlines from URLs and treat "\" like "/", so "/\t/evil"
 * becomes "//evil" (another site). Prefix checks alone were bypassed this way (M5
 * audit A2); the value is now rejected if it contains control characters, whitespace
 * or backslashes, and must parse to our own origin.
 */
export function safeNext(raw: unknown): string {
  if (typeof raw !== "string" || raw.length > 512) return "/";
  if (/[\u0000-\u001f\u007f\s\\]/.test(raw)) return "/";
  if (!raw.startsWith("/") || raw.startsWith("//")) return "/";
  let url: URL;
  try {
    url = new URL(raw, SAME_ORIGIN);
  } catch {
    return "/";
  }
  if (url.origin !== SAME_ORIGIN) return "/";
  if (url.pathname.startsWith("/login") || url.pathname.startsWith("/register")) return "/";
  return `${url.pathname}${url.search}${url.hash}`;
}

export type CurrentUser =
  | { kind: "user"; me: Me }
  | { kind: "unavailable"; message: string };

/**
 * The signed-in user for this request (one `/auth/me` call per render, deduplicated by
 * React `cache`). No session, or an expired one: redirect to sign-in. The API is down:
 * report it, so the shell can say so instead of pretending the user is signed out.
 */
export const currentUser = cache(async (): Promise<CurrentUser> => {
  const result = await getMe();
  if (result.ok) return { kind: "user", me: result.data };
  if (result.error.kind === "http" && result.error.status === 401) {
    const path = (await headers()).get("x-nexus-path") ?? "/";
    redirect(`/login?next=${encodeURIComponent(safeNext(path))}&expired=1`);
  }
  return { kind: "unavailable", message: result.error.message };
});

/** For pages that need the user (and its CSRF token) to render at all. */
export async function requireUser(): Promise<Me> {
  const user = await currentUser();
  if (user.kind === "user") return user.me;
  throw new Error(`NEXUS API unavailable: ${user.message}`);
}
