import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { AuthForm } from "@/components/auth/auth-form";
import { Alert } from "@/components/ui/alert";
import { getAuthOptions } from "@/lib/api/auth";
import { preAuthCsrf } from "@/lib/session.server";

export const metadata: Metadata = { title: "Create account" };

export default async function RegisterPage() {
  const [csrf, options] = await Promise.all([preAuthCsrf(), getAuthOptions()]);
  if (options.ok && !options.data.registration_open) redirect("/login");
  if (!csrf) {
    return <Alert title="Cookies are needed to create an account">Enable cookies for this site and reload.</Alert>;
  }
  return <AuthForm mode="register" csrf={csrf} registrationOpen />;
}
