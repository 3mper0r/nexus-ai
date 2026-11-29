"use server";

import { redirect } from "next/navigation";

import { changePassword, signIn, signOut, signOutOtherSessions, signUp } from "@/lib/api/auth";
import { safeNext } from "@/lib/auth.server";
import {
  clearPreAuthCsrf,
  clearSessionToken,
  preAuthCsrfMatches,
  setSessionToken,
} from "@/lib/session.server";

export type AuthFormState = { error: string | null; email?: string };

const CSRF_FAILED = "The form expired. Reload the page and try again.";

function text(formData: FormData, name: string, max = 1024): string {
  const value = formData.get(name);
  return typeof value === "string" ? value.slice(0, max) : "";
}

/**
 * Sign-in (M5). Before anything reaches the API, the form's pre-authentication CSRF
 * token must match its cookie (double-submit; the Server Action origin check runs as
 * well). The API decides the credentials; the token it issues goes straight into the
 * HttpOnly cookie, and the old cookie's session is revoked by the API.
 */
export async function loginAction(_previous: AuthFormState, formData: FormData): Promise<AuthFormState> {
  const email = text(formData, "email", 320);
  if (!(await preAuthCsrfMatches(formData.get("csrf")))) return { error: CSRF_FAILED, email };
  const result = await signIn(email, text(formData, "password"));
  if (!result.ok) {
    return { error: result.error.message, email };
  }
  await setSessionToken(result.data.session_token);
  await clearPreAuthCsrf();
  redirect(safeNext(formData.get("next")));
}

export async function registerAction(_previous: AuthFormState, formData: FormData): Promise<AuthFormState> {
  const email = text(formData, "email", 320);
  if (!(await preAuthCsrfMatches(formData.get("csrf")))) return { error: CSRF_FAILED, email };
  const password = text(formData, "password");
  if (password !== text(formData, "confirm")) {
    return { error: "The two passwords do not match.", email };
  }
  const result = await signUp(email, password);
  if (!result.ok) return { error: result.error.message, email };
  await setSessionToken(result.data.session_token);
  await clearPreAuthCsrf();
  redirect("/");
}

export async function logoutAction(formData: FormData): Promise<void> {
  const csrf = text(formData, "csrf", 128);
  await signOut(csrf); // the API revokes the session (it checks the CSRF token)
  await clearSessionToken();
  redirect("/login");
}

export type AccountFormState = { error: string | null; done?: string };

export async function changePasswordAction(
  _previous: AccountFormState,
  formData: FormData,
): Promise<AccountFormState> {
  const next = text(formData, "new_password");
  if (next !== text(formData, "confirm")) return { error: "The two new passwords do not match." };
  const result = await changePassword(text(formData, "current_password"), next, text(formData, "csrf", 128));
  if (!result.ok) return { error: result.error.message };
  // Every session was revoked by the API; this browser continues with the new one.
  await setSessionToken(result.data.session_token);
  redirect("/account?changed=1");
}

export async function signOutOthersAction(
  _previous: AccountFormState,
  formData: FormData,
): Promise<AccountFormState> {
  const result = await signOutOtherSessions(text(formData, "csrf", 128));
  if (!result.ok) return { error: result.error.message };
  return { error: null, done: "All other sessions were signed out." };
}
