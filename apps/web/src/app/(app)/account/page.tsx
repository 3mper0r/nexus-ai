import type { Metadata } from "next";

import { ChangePasswordForm, SignOutOthersForm } from "@/components/account/account-forms";
import { Alert } from "@/components/ui/alert";
import { PageHeader } from "@/components/ui/page-header";
import { cardClasses } from "@/components/ui/styles";
import { listSessions } from "@/lib/api/auth";
import { requireUser } from "@/lib/auth.server";
import { formatTimestamp } from "@/lib/format";

export const metadata: Metadata = { title: "Account" };

export default async function AccountPage({ searchParams }: PageProps<"/account">) {
  const [me, sessions, params] = await Promise.all([requireUser(), listSessions(), searchParams]);
  return (
    <div className="space-y-8">
      <PageHeader title="Account" description={`Signed in as ${me.user.email}.`} />
      {params.changed && (
        <Alert tone="success" title="Password changed">
          Every other session was signed out. This browser stays signed in.
        </Alert>
      )}
      <div className="grid gap-6 lg:grid-cols-2">
        <section aria-labelledby="sessions-heading" className={`${cardClasses} min-w-0 space-y-4 p-5`}>
          <h2 id="sessions-heading" className="font-medium">
            Active sessions
          </h2>
          {sessions.ok ? (
            <ul className="divide-y divide-border text-sm">
              {sessions.data.map((s) => (
                <li key={s.id} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 py-2.5">
                  {/* min-w-0 + basis-full: long user agents truncate instead of widening the page */}
                  <span className="min-w-0 basis-full truncate sm:basis-0 sm:flex-1" title={s.user_agent ?? undefined}>
                    {s.user_agent ?? "Unknown browser"}
                    {s.current && <span className="ml-2 text-xs text-accent">(this browser)</span>}
                  </span>
                  <span className="font-mono text-xs text-muted">
                    last active <time dateTime={s.last_seen_at}>{formatTimestamp(s.last_seen_at)}</time>
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <Alert title="Sessions could not be loaded">{sessions.error.message}</Alert>
          )}
          <SignOutOthersForm disabled={!sessions.ok || sessions.data.length < 2} />
        </section>
        <section aria-labelledby="password-heading" className={`${cardClasses} min-w-0 space-y-4 p-5`}>
          <h2 id="password-heading" className="font-medium">
            Change password
          </h2>
          <p className="text-sm text-muted">Changing the password signs out every other session.</p>
          <ChangePasswordForm />
        </section>
      </div>
    </div>
  );
}
