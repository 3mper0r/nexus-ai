import Link from "next/link";
import { Suspense } from "react";

import { NexusMark } from "@/components/brand";
import { Skeleton } from "@/components/ui/skeleton";

export default function AuthLayout({ children }: LayoutProps<"/">) {
  return (
    <div className="flex min-h-dvh flex-col items-center justify-center px-4 py-12">
      <main id="main" className="w-full max-w-sm space-y-8">
        <Link href="/login" className="flex items-center justify-center gap-2.5" aria-label="NEXUS AI">
          <NexusMark />
          <span className="font-mono text-sm font-semibold tracking-[0.2em]">
            NEXUS<span className="text-accent">·AI</span>
          </span>
        </Link>
        {/* The forms read their CSRF cookie: request data, so they stream in. */}
        <Suspense fallback={<Skeleton className="h-96 w-full rounded-card" />}>{children}</Suspense>
      </main>
    </div>
  );
}
