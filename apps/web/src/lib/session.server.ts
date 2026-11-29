import "server-only";

import { timingSafeEqual } from "node:crypto";
import { cookies, headers } from "next/headers";

/**
 * Browser session handling in the Next.js server (M5, ADR 0031).
 *
 * The API is the only authority on identity. This layer only:
 * - keeps the opaque session token in an HttpOnly cookie the page's JavaScript can
 *   never read (`Secure` and the `__Host-` prefix in production);
 * - forwards it to the API as `Authorization: Bearer` on server-side requests;
 * - keeps a separate pre-sign-in CSRF cookie for the login and registration forms
 *   (double-submit, SameSite=Strict);
 * - states the end user's IP to the API only when a trusted reverse proxy in front of
 *   Next.js appends it (`TRUSTED_PROXY_HOPS`); Next.js itself keeps a client-supplied
 *   `X-Forwarded-For` unchanged, so without such a proxy the header is not trusted.
 */

const SECURE = process.env.NODE_ENV === "production" && process.env.SESSION_COOKIE_INSECURE !== "true";
export const SESSION_COOKIE = SECURE ? "__Host-nexus_session" : "nexus_session";
export const PRE_AUTH_CSRF_COOKIE = SECURE ? "__Host-nexus_csrf" : "nexus_csrf";
const SESSION_MAX_AGE = 30 * 24 * 60 * 60; // the API's absolute limit; the API decides validity

export async function getSessionToken(): Promise<string | undefined> {
  const value = (await cookies()).get(SESSION_COOKIE)?.value;
  return value && value.length <= 128 ? value : undefined;
}

/** Only from Server Actions and Route Handlers (cookies are read-only elsewhere). */
export async function setSessionToken(token: string): Promise<void> {
  (await cookies()).set(SESSION_COOKIE, token, {
    httpOnly: true,
    secure: SECURE,
    sameSite: "lax",
    path: "/",
    maxAge: SESSION_MAX_AGE,
  });
}

/**
 * Expire the cookie with the same attributes it was set with. A `__Host-` cookie can only
 * be replaced by a Set-Cookie that is also Secure with Path=/; a bare delete was ignored
 * by the browser, so the (already revoked) token stayed after logout (M5 audit A3).
 */
export async function clearSessionToken(): Promise<void> {
  (await cookies()).set(SESSION_COOKIE, "", {
    httpOnly: true,
    secure: SECURE,
    sameSite: "lax",
    path: "/",
    maxAge: 0,
  });
}

export const PRE_AUTH_CSRF_OPTIONS = {
  httpOnly: true,
  secure: SECURE,
  sameSite: "strict" as const,
  path: "/",
  maxAge: 60 * 60,
};

export async function preAuthCsrf(): Promise<string | undefined> {
  return (await cookies()).get(PRE_AUTH_CSRF_COOKIE)?.value;
}

/** Constant-time comparison of the submitted form token with the cookie. */
export async function preAuthCsrfMatches(submitted: FormDataEntryValue | null): Promise<boolean> {
  const expected = await preAuthCsrf();
  if (!expected || typeof submitted !== "string" || submitted.length !== expected.length) return false;
  return timingSafeEqual(Buffer.from(submitted), Buffer.from(expected));
}

export async function clearPreAuthCsrf(): Promise<void> {
  (await cookies()).set(PRE_AUTH_CSRF_COOKIE, "", { ...PRE_AUTH_CSRF_OPTIONS, maxAge: 0 });
}

const IP = /^[0-9a-fA-F.:]{2,45}$/;

/** The end user's IP as stated by trusted proxies, or undefined (not trusted). */
export async function trustedClientIp(): Promise<string | undefined> {
  const hops = Number(process.env.TRUSTED_PROXY_HOPS ?? "0");
  if (!Number.isInteger(hops) || hops < 1) return undefined;
  const chain = ((await headers()).get("x-forwarded-for") ?? "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
  // Each trusted proxy appends the address it saw; the one `hops` from the end was
  // added by our outermost trusted proxy. Anything before it is client-controlled.
  const candidate = chain.length >= hops ? chain[chain.length - hops] : undefined;
  return candidate && IP.test(candidate) ? candidate : undefined;
}

export async function userAgent(): Promise<string | undefined> {
  return (await headers()).get("user-agent")?.slice(0, 200) ?? undefined;
}
