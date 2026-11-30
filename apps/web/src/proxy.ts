import { type NextRequest, NextResponse } from "next/server";

/**
 * Optimistic checks only (M5). Authorization always happens in the API.
 *
 * - Pages other than sign-in and sign-up need a session cookie; without one the user is
 *   sent to /login (with a safe `next`). A present but expired cookie is detected by
 *   the page's `/auth/me` call, never here.
 * - The sign-in forms get a fresh pre-authentication CSRF cookie (double-submit),
 *   also passed to this very request so the page can render it.
 * - The request path is passed on (x-nexus-path) for redirects after expiry.
 */

const SECURE = process.env.NODE_ENV === "production" && process.env.SESSION_COOKIE_INSECURE !== "true";
const SESSION_COOKIE = SECURE ? "__Host-nexus_session" : "nexus_session";
const PRE_AUTH_CSRF_COOKIE = SECURE ? "__Host-nexus_csrf" : "nexus_csrf";
const PUBLIC_PAGES = ["/login", "/register"];

function randomToken(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * Content Security Policy with a fresh nonce per request (M6, amendment A.1). Next.js
 * reads the nonce from this request header and puts it on its own inline and external
 * scripts; 'strict-dynamic' lets those scripts load the app's chunks. Inline script
 * hashes are not an option: the per-request payload scripts differ on every response.
 */
export function contentSecurityPolicy(nonce: string, isDev: boolean): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${isDev ? " 'unsafe-eval'" : ""}`,
    // Elements need the nonce; style attributes (React style={{...}}) cannot carry one.
    `style-src-elem 'self' 'nonce-${nonce}'`,
    "style-src-attr 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}

const SECURITY_HEADERS: ReadonlyArray<readonly [string, string]> = [
  ["X-Content-Type-Options", "nosniff"],
  ["X-Frame-Options", "DENY"],
  ["Referrer-Policy", "same-origin"],
  ["Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()"],
  ["Cross-Origin-Opener-Policy", "same-origin"],
];

export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  const isPublic = PUBLIC_PAGES.some((p) => pathname === p || pathname.startsWith(`${p}/`));
  const hasSession = Boolean(request.cookies.get(SESSION_COOKIE)?.value);

  if (!isPublic && !hasSession && !pathname.startsWith("/api/")) {
    const login = new URL("/login", request.url);
    if (pathname !== "/") login.searchParams.set("next", `${pathname}${search}`);
    return NextResponse.redirect(login);
  }

  const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(18))));
  const csp = contentSecurityPolicy(nonce, process.env.NODE_ENV === "development");
  const forwarded = new Headers(request.headers);
  forwarded.set("x-nexus-path", `${pathname}${search}`);
  forwarded.set("x-nonce", nonce);
  forwarded.set("content-security-policy", csp);
  let csrf: string | undefined;
  if (isPublic && !request.cookies.get(PRE_AUTH_CSRF_COOKIE)?.value) {
    csrf = randomToken();
    const cookie = forwarded.get("cookie");
    forwarded.set("cookie", `${cookie ? `${cookie}; ` : ""}${PRE_AUTH_CSRF_COOKIE}=${csrf}`);
  }
  const response = NextResponse.next({ request: { headers: forwarded } });
  response.headers.set("Content-Security-Policy", csp);
  // Also set by Caddy; here too so they hold without the edge proxy (M6, ADR 0038).
  for (const [name, value] of SECURITY_HEADERS) response.headers.set(name, value);
  if (csrf) {
    response.cookies.set(PRE_AUTH_CSRF_COOKIE, csrf, {
      httpOnly: true,
      secure: SECURE,
      sameSite: "strict",
      path: "/",
      maxAge: 60 * 60,
    });
  }
  return response;
}

export const config = {
  // Everything except static assets and Next internals.
  matcher: ["/((?!_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|ico|webp)$).*)"],
};
