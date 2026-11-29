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

export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  const isPublic = PUBLIC_PAGES.some((p) => pathname === p || pathname.startsWith(`${p}/`));
  const hasSession = Boolean(request.cookies.get(SESSION_COOKIE)?.value);

  if (!isPublic && !hasSession && !pathname.startsWith("/api/")) {
    const login = new URL("/login", request.url);
    if (pathname !== "/") login.searchParams.set("next", `${pathname}${search}`);
    return NextResponse.redirect(login);
  }

  const forwarded = new Headers(request.headers);
  forwarded.set("x-nexus-path", `${pathname}${search}`);
  let csrf: string | undefined;
  if (isPublic && !request.cookies.get(PRE_AUTH_CSRF_COOKIE)?.value) {
    csrf = randomToken();
    const cookie = forwarded.get("cookie");
    forwarded.set("cookie", `${cookie ? `${cookie}; ` : ""}${PRE_AUTH_CSRF_COOKIE}=${csrf}`);
  }
  const response = NextResponse.next({ request: { headers: forwarded } });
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
