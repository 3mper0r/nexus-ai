import type { Metadata } from "next";

import { AuthForm } from "@/components/auth/auth-form";
import { Alert } from "@/components/ui/alert";
import { getAuthOptions } from "@/lib/api/auth";
import { safeNext } from "@/lib/auth.server";
import { preAuthCsrf } from "@/lib/session.server";

export const metadata: Metadata = { title: "Sign in" };

export default async function LoginPage({ searchParams }: PageProps<"/login">) {
  const params = await searchParams;
  const [csrf, options] = await Promise.all([preAuthCsrf(), getAuthOptions()]);
  if (!csrf) {
    return <Alert title="Cookies are needed to sign in">Enable cookies for this site and reload.</Alert>;
  }
  const notice = params.expired ? "Your session ended. Sign in again to continue." : null;
  return (
    <AuthForm
      mode="login"
      csrf={csrf}
      next={safeNext(params.next)}
      notice={options.ok ? notice : "The NEXUS API is not reachable right now."}
      registrationOpen={options.ok ? options.data.registration_open : false}
    />
  );
}
