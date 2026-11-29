import type { Metadata } from "next";
import Link from "next/link";
import { connection } from "next/server";
import { Suspense } from "react";

import { StatusBadge } from "@/components/status-badge";
import { Alert } from "@/components/ui/alert";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { buttonClasses, cardClasses } from "@/components/ui/styles";
import { getLlmStatus, listConversations } from "@/lib/api/conversations";
import { listDocuments } from "@/lib/api/documents";
import { requireUser } from "@/lib/auth.server";
import { formatTimestamp, STATUS_TONE } from "@/lib/format";

export const metadata: Metadata = { title: "Overview" };

export default async function OverviewPage() {
  const me = await requireUser();
  return (
    <div className="space-y-10">
      <PageHeader
        title="Overview"
        description={
          <>
            Signed in as <span className="text-foreground">{me.user.email}</span>. Your documents,
            searches and conversations are private to this account.
          </>
        }
        actions={
          <>
            <Link href="/documents" className={buttonClasses("secondary")}>
              Upload a PDF
            </Link>
            <Link href="/chat" className={buttonClasses("primary")}>
              Ask your documents
            </Link>
          </>
        }
      />
      <Suspense fallback={<OverviewSkeleton />}>
        <Workspace />
      </Suspense>
    </div>
  );
}

function usd(value: number, digits: number): string {
  return "$" + value.toFixed(digits);
}

async function Workspace() {
  await connection();
  const [documents, conversations, status] = await Promise.all([
    listDocuments({ limit: 100 }),
    listConversations(),
    getLlmStatus(),
  ]);
  if (!documents.ok) {
    return (
      <Alert title="Your library could not be loaded" requestId={documents.error.requestId}>
        {documents.error.message}
      </Alert>
    );
  }
  if (!conversations.ok) {
    return (
      <Alert title="Your conversations could not be loaded" requestId={conversations.error.requestId}>
        {conversations.error.message}
      </Alert>
    );
  }
  const docs = documents.data.items;
  const ready = docs.filter((d) => d.status === "ready");
  const passages = ready.reduce((sum, d) => sum + (d.chunk_count ?? 0), 0);
  const recent = conversations.data.slice(0, 5);
  const user = status.ok ? status.data.user : undefined;
  const spent = user?.spent_today_usd;

  return (
    <div className="space-y-10">
      <section aria-labelledby="summary-heading">
        <h2 id="summary-heading" className="sr-only">
          Summary
        </h2>
        <dl className="grid gap-4 sm:grid-cols-3">
          <Stat label="Documents ready" value={String(ready.length)} detail={`${docs.length} in the library`} />
          <Stat label="Indexed passages" value={passages.toLocaleString("en")} detail="searchable by meaning" />
          <Stat
            label="API spend today"
            value={spent != null ? usd(spent, 3) : "n/a"}
            detail={user ? `of your ${usd(user.daily_budget_usd, 2)} daily limit` : "not available"}
          />
        </dl>
      </section>

      {docs.length === 0 ? (
        <EmptyState
          title="Start by adding a document"
          description="Upload a text-based PDF. NEXUS indexes it page by page, so every answer can point to its source."
          action={
            <Link href="/documents" className={buttonClasses("primary")}>
              Upload your first PDF
            </Link>
          }
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-2">
          <section aria-labelledby="recent-conversations" className={`${cardClasses} p-5`}>
            <div className="flex items-center justify-between gap-2">
              <h2 id="recent-conversations" className="font-medium">
                Recent conversations
              </h2>
              <Link href="/chat" className="rounded text-sm text-accent hover:underline">
                All conversations
              </Link>
            </div>
            {recent.length === 0 ? (
              <p className="mt-4 text-sm text-muted">No conversations yet. Ask a question in Chat.</p>
            ) : (
              <ul className="mt-3 divide-y divide-border">
                {recent.map((c) => (
                  <li key={c.id}>
                    <Link
                      href={`/chat/${c.id}`}
                      className="flex items-center justify-between gap-3 rounded-md px-1 py-2.5 text-sm hover:text-accent"
                    >
                      <span className="truncate">{c.title}</span>
                      <time dateTime={c.updated_at} className="shrink-0 font-mono text-xs text-muted">
                        {formatTimestamp(c.updated_at)}
                      </time>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section aria-labelledby="recent-documents" className={`${cardClasses} p-5`}>
            <div className="flex items-center justify-between gap-2">
              <h2 id="recent-documents" className="font-medium">
                Recent documents
              </h2>
              <Link href="/documents" className="rounded text-sm text-accent hover:underline">
                Library
              </Link>
            </div>
            <ul className="mt-3 divide-y divide-border">
              {docs.slice(0, 5).map((d) => (
                <li key={d.id} className="flex items-center justify-between gap-3 py-2.5 text-sm">
                  <span className="truncate" title={d.filename}>
                    {d.filename}
                  </span>
                  <StatusBadge tone={STATUS_TONE[d.status]} label={d.status} />
                </li>
              ))}
            </ul>
          </section>
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, detail }: { label: string; value: string; detail: string }) {
  return (
    <div className={`${cardClasses} p-5`}>
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="mt-1 text-2xl font-semibold tabular-nums">{value}</dd>
      <dd className="mt-1 text-xs text-muted">{detail}</dd>
    </div>
  );
}

function OverviewSkeleton() {
  return (
    <div className="space-y-6" aria-busy="true">
      <div className="grid gap-4 sm:grid-cols-3">
        {[0, 1, 2].map((k) => (
          <Skeleton key={k} className="h-28 rounded-card" />
        ))}
      </div>
      <Skeleton className="h-56 rounded-card" />
    </div>
  );
}
