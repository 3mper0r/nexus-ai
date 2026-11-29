import Link from "next/link";
import { Suspense } from "react";

import { AppShell } from "@/components/app-shell";
import { SessionProvider } from "@/components/session-provider";
import { Alert } from "@/components/ui/alert";
import { PageSkeleton } from "@/components/ui/skeleton";
import { buttonClasses } from "@/components/ui/styles";
import { currentUser } from "@/lib/auth.server";

/**
 * Every workspace page is rendered for the signed-in user only. `currentUser()` asks
 * the API (`/auth/me`); without a valid session it redirects to /login. The API, not
 * this layout, authorizes every request the page makes.
 *
 * The session is request data, so it is resolved inside <Suspense> (Cache Components):
 * the static part of the response is a skeleton, the workspace streams in.
 */
export default function WorkspaceLayout({ children }: LayoutProps<"/">) {
  return (
    <Suspense
      fallback={
        <div className="mx-auto max-w-6xl px-4 py-12 sm:px-6">
          <PageSkeleton label="Opening your workspace" />
        </div>
      }
    >
      <Workspace>{children}</Workspace>
    </Suspense>
  );
}

async function Workspace({ children }: { children: React.ReactNode }) {
  const user = await currentUser();
  if (user.kind === "unavailable") {
    return (
      <main id="main" className="mx-auto max-w-xl space-y-4 px-4 py-16">
        <h1 className="text-2xl font-semibold">NEXUS is not reachable right now</h1>
        <Alert title="The API did not answer">
          {user.message} Start it with <code className="font-mono">make api</code>, then try again.
        </Alert>
        <Link href="/" className={buttonClasses("secondary")}>
          Try again
        </Link>
      </main>
    );
  }
  const { me } = user;
  return (
    <SessionProvider value={{ email: me.user.email, csrf: me.csrf_token }}>
      <AppShell email={me.user.email} csrf={me.csrf_token}>
        {children}
      </AppShell>
    </SessionProvider>
  );
}
