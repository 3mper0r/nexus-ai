"use client";

import { createContext, type ReactNode, useContext } from "react";

/**
 * The signed-in user's email and this session's CSRF token, rendered by the server
 * (from `/auth/me`) and passed to client components. Every state-changing request
 * sends the token back; the session token itself never reaches the browser's JS.
 */
type Session = { email: string; csrf: string };

const SessionContext = createContext<Session | null>(null);

export function SessionProvider({ value, children }: { value: Session; children: ReactNode }) {
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession outside the signed-in workspace");
  return session;
}

/** A hidden form field carrying the CSRF token to a Server Action. */
export function CsrfField() {
  const { csrf } = useSession();
  return <input type="hidden" name="csrf" value={csrf} />;
}
