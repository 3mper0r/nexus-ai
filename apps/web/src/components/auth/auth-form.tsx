"use client";

import Link from "next/link";
import { useActionState, useEffect, useRef } from "react";

import { type AuthFormState, loginAction, registerAction } from "@/app/(auth)/actions";
import { Alert } from "@/components/ui/alert";
import { Field } from "@/components/ui/field";
import { buttonClasses, cardClasses } from "@/components/ui/styles";

type Props = {
  mode: "login" | "register";
  csrf: string;
  next?: string;
  notice?: string | null;
  registrationOpen: boolean;
};

export function AuthForm({ mode, csrf, next = "/", notice, registrationOpen }: Props) {
  const [state, action, pending] = useActionState<AuthFormState, FormData>(
    mode === "login" ? loginAction : registerAction,
    { error: null },
  );
  const isLogin = mode === "login";
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => {
    // The form streams in after the page shell, so the autofocus attribute is not
    // honoured by the browser: focus the email field once it is interactive.
    form.current?.querySelector<HTMLInputElement>('input[name="email"]')?.focus();
  }, []);
  return (
    <div className={`${cardClasses} space-y-6 p-6`}>
      <div className="space-y-1">
        <h1 className="text-xl font-semibold tracking-tight">{isLogin ? "Sign in" : "Create your account"}</h1>
        <p className="text-sm text-muted">
          {isLogin
            ? "Your documents and conversations are private to your account."
            : "Use at least 12 characters. A short sentence works well."}
        </p>
      </div>
      {notice && !state.error && <Alert tone="info" title={notice} />}
      {state.error && <Alert title={isLogin ? "Sign-in failed" : "Could not create the account"}>{state.error}</Alert>}
      <form ref={form} action={action} className="space-y-4">
        <input type="hidden" name="csrf" value={csrf} />
        <input type="hidden" name="next" value={next} />
        <Field
          label="Email"
          name="email"
          type="email"
          autoComplete={isLogin ? "username" : "email"}
          required
          maxLength={254}
          defaultValue={state.email}
        />
        <Field
          label="Password"
          name="password"
          type="password"
          autoComplete={isLogin ? "current-password" : "new-password"}
          required
          minLength={isLogin ? undefined : 12}
          maxLength={128}
          hint={isLogin ? undefined : "12 to 128 characters; common passwords are refused."}
        />
        {!isLogin && (
          <Field
            label="Repeat password"
            name="confirm"
            type="password"
            autoComplete="new-password"
            required
            minLength={12}
            maxLength={128}
          />
        )}
        <button type="submit" disabled={pending} className={`${buttonClasses("primary")} w-full`}>
          {pending ? (isLogin ? "Signing in…" : "Creating account…") : isLogin ? "Sign in" : "Create account"}
        </button>
      </form>
      <p className="text-center text-sm text-muted">
        {isLogin ? (
          registrationOpen ? (
            <>
              New here?{" "}
              <Link href="/register" className="text-accent underline underline-offset-4 hover:text-accent-strong">
                Create an account
              </Link>
            </>
          ) : (
            "Accounts are created by an administrator."
          )
        ) : (
          <>
            Already have an account?{" "}
            <Link href="/login" className="text-accent underline underline-offset-4 hover:text-accent-strong">
              Sign in
            </Link>
          </>
        )}
      </p>
    </div>
  );
}
