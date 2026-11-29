"use client";

import { useActionState } from "react";

import { type AccountFormState, changePasswordAction, signOutOthersAction } from "@/app/(auth)/actions";
import { CsrfField } from "@/components/session-provider";
import { Alert } from "@/components/ui/alert";
import { Field } from "@/components/ui/field";
import { buttonClasses } from "@/components/ui/styles";

const initial: AccountFormState = { error: null };

export function ChangePasswordForm() {
  const [state, action, pending] = useActionState(changePasswordAction, initial);
  return (
    <form action={action} className="space-y-4">
      <CsrfField />
      {state.error && <Alert title="The password was not changed">{state.error}</Alert>}
      <Field label="Current password" name="current_password" type="password" autoComplete="current-password" required />
      <Field
        label="New password"
        name="new_password"
        type="password"
        autoComplete="new-password"
        required
        minLength={12}
        maxLength={128}
        hint="12 to 128 characters; common passwords are refused."
      />
      <Field label="Repeat new password" name="confirm" type="password" autoComplete="new-password" required minLength={12} maxLength={128} />
      <button type="submit" disabled={pending} className={buttonClasses("primary")}>
        {pending ? "Changing…" : "Change password"}
      </button>
    </form>
  );
}

export function SignOutOthersForm({ disabled }: { disabled: boolean }) {
  const [state, action, pending] = useActionState(signOutOthersAction, initial);
  return (
    <form action={action} className="space-y-2">
      <CsrfField />
      <button type="submit" disabled={disabled || pending} className={buttonClasses("secondary", "sm")}>
        {pending ? "Signing out…" : "Sign out all other sessions"}
      </button>
      <p aria-live="polite" className={`text-xs ${state.error ? "text-danger" : "text-success"}`}>
        {state.error ?? state.done}
      </p>
    </form>
  );
}

