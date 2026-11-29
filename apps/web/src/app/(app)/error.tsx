"use client";

import { useEffect, useRef } from "react";

import { Alert } from "@/components/ui/alert";
import { buttonClasses } from "@/components/ui/styles";

/** Any unexpected failure inside the workspace: say what happened, offer a retry. */
export default function WorkspaceError({ error, retry }: { error: unknown; retry: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus(); // move focus to the message for keyboard and screen readers
  }, []);
  const digest = typeof error === "object" && error !== null && "digest" in error ? String(error.digest) : null;
  return (
    <div className="mx-auto max-w-xl space-y-4 py-8">
      <h1 ref={heading} tabIndex={-1} className="text-2xl font-semibold outline-none">
        Something went wrong
      </h1>
      <Alert title="This page could not be shown" requestId={digest}>
        The problem has been logged. You can try again; your documents and conversations are safe.
      </Alert>
      <button type="button" onClick={() => retry()} className={buttonClasses("primary")}>
        Try again
      </button>
    </div>
  );
}
