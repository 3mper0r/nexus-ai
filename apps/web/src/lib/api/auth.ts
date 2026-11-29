import "server-only";

import { apiRequest } from "./client";
import {
  type ActiveSession,
  type IssuedSession,
  isActiveSessionList,
  isAuthOptions,
  isIssuedSession,
  isMe,
  type Me,
} from "./types";

export function signIn(email: string, password: string) {
  // The current cookie (if any) is sent: the API revokes it (session fixation).
  return apiRequest<IssuedSession>("/api/v1/auth/login", {
    method: "POST",
    body: { email, password },
    guard: isIssuedSession,
  });
}

export function signUp(email: string, password: string) {
  return apiRequest<IssuedSession>("/api/v1/auth/register", {
    method: "POST",
    body: { email, password },
    guard: isIssuedSession,
    acceptStatuses: [201],
  });
}

export function signOut(csrf: string) {
  return apiRequest<null>("/api/v1/auth/logout", { method: "POST", csrf, acceptStatuses: [204] });
}

export function getMe() {
  return apiRequest<Me>("/api/v1/auth/me", { guard: isMe });
}

export function getAuthOptions() {
  return apiRequest<{ registration_open: boolean }>("/api/v1/auth/options", {
    guard: isAuthOptions,
    authenticated: false,
  });
}

export function changePassword(current: string, next: string, csrf: string) {
  return apiRequest<IssuedSession>("/api/v1/auth/password", {
    method: "POST",
    body: { current_password: current, new_password: next },
    guard: isIssuedSession,
    csrf,
  });
}

export function listSessions() {
  return apiRequest<ActiveSession[]>("/api/v1/auth/sessions", { guard: isActiveSessionList });
}

export function signOutOtherSessions(csrf: string) {
  return apiRequest<null>("/api/v1/auth/sessions/others", { method: "DELETE", csrf });
}
