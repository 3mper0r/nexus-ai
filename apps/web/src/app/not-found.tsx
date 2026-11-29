import Link from "next/link";

import { buttonClasses } from "@/components/ui/styles";

export default function NotFound() {
  return (
    <main id="main" className="mx-auto flex min-h-dvh max-w-xl flex-col justify-center gap-4 px-4">
      <p className="font-mono text-xs uppercase tracking-[0.2em] text-accent">404</p>
      <h1 className="text-2xl font-semibold">This page does not exist</h1>
      <p className="text-muted">
        It may have been deleted, or it belongs to another account. Content of other accounts is never shown.
      </p>
      <div>
        <Link href="/" className={buttonClasses("primary")}>
          Back to the overview
        </Link>
      </div>
    </main>
  );
}
