"use client";

import { CsrfField } from "@/components/session-provider";
import Link from "next/link";
import { type ReactNode, useActionState, useState } from "react";

import { type ExtractState, extractAction } from "@/app/(app)/documents/actions";

/**
 * "Key facts": structured extraction with Claude (M3). Every fact carries a page that
 * the API validated against the pages it actually sent; other facts are dropped.
 */
/** The row's action buttons plus, when opened, the full-width "Key facts" panel. */
export function DocumentActions({
  id,
  filename,
  ready,
  extractBudget,
  children,
}: {
  id: string;
  filename: string;
  ready: boolean;
  /** Characters of a document extraction may send; null when extraction is unavailable. */
  extractBudget: number | null;
  children: ReactNode;
}) {
  const canExtract = ready && extractBudget !== null;
  const [open, setOpen] = useState(false);
  return (
    <>
      <div className="flex shrink-0 items-center gap-2">
        {canExtract && (
          <button
            type="button"
            onClick={() => setOpen((value) => !value)}
            aria-expanded={open}
            className="rounded-md px-2 py-1 text-xs text-accent transition-colors hover:bg-accent-subtle"
          >
            Key facts
            <span className="sr-only"> of {filename}</span>
          </button>
        )}
        {children}
      </div>
      {canExtract && open && (
        <ExtractFacts id={id} filename={filename} budget={extractBudget} onClose={() => setOpen(false)} />
      )}
    </>
  );
}

function ExtractFacts({
  id,
  filename,
  budget,
  onClose,
}: {
  id: string;
  filename: string;
  budget: number;
  onClose: () => void;
}) {
  const [state, formAction, pending] = useActionState(extractAction.bind(null, id), {
    kind: "idle",
  } satisfies ExtractState);

  return (
    <section
      aria-label={`Key facts of ${filename}`}
      className="w-full space-y-3 rounded-md border border-border bg-canvas/60 p-3 sm:basis-full"
    >
      <form action={formAction} className="flex flex-wrap items-end gap-2">
      <CsrfField />
        <label className="flex min-w-0 flex-1 flex-col gap-1 text-xs text-muted">
          Focus (optional)
          <input
            name="focus"
            maxLength={300}
            placeholder="e.g. deadlines and amounts"
            className="rounded-md border border-border-strong bg-surface px-2 py-1.5 text-sm text-foreground placeholder:text-muted/70 focus:border-accent focus:outline-none"
          />
        </label>
        <button
          type="submit"
          disabled={pending}
          className="h-8 rounded-md bg-accent px-3 text-xs font-medium text-on-accent transition-colors hover:bg-accent-strong disabled:opacity-50"
        >
          {pending ? "Extracting…" : "Extract"}
        </button>
        <button
          type="button"
          onClick={onClose}
          className="h-8 rounded-md px-2 text-xs text-muted hover:text-foreground"
        >
          Close
        </button>
      </form>
      <p className="text-[11px] text-muted">
        Sends the document text to Anthropic&apos;s API: whole pages from the start, up to{" "}
        <strong className="text-foreground">{budget.toLocaleString("en")} characters</strong>. Later pages of longer
        documents are not read. Use non-sensitive documents.
      </p>
      <p className="sr-only" aria-live="polite">
        {pending ? "Extracting key facts…" : state.kind === "done" ? `${state.result.facts.length} facts extracted.` : ""}
      </p>
      {state.kind === "error" && (
        <p role="alert" className="text-xs text-danger">
          {state.message}
        </p>
      )}
      {state.kind === "done" && (
        <div className="space-y-2">
          {state.result.facts.length === 0 ? (
            <p className="text-sm text-muted">No facts were found{state.result.truncated ? " in the pages sent" : ""}.</p>
          ) : (
            <ul className="space-y-1.5">
              {state.result.facts.map((fact, index) => (
                <li key={`${fact.page}-${index}`} className="flex items-start gap-2 text-sm text-foreground">
                  <Link
                    href={`/search?doc=${id}`}
                    className="mt-0.5 shrink-0 rounded-full border border-accent/40 px-2 py-0.5 font-mono text-[11px] text-accent hover:bg-accent-subtle"
                    title="Search in this document"
                  >
                    p. {fact.page}
                  </Link>
                  <span>{fact.fact}</span>
                </li>
              ))}
            </ul>
          )}
          <p className="font-mono text-[11px] text-muted">
            {state.result.truncated
              ? `Only pages ${formatPageRange(state.result.pages_covered)} were read (${state.result.chars_sent.toLocaleString("en")} of the ${state.result.char_budget.toLocaleString("en")}-character limit) · `
              : `${state.result.chars_sent.toLocaleString("en")} characters read · `}
            {state.result.dropped_facts > 0 && `${state.result.dropped_facts} unverifiable facts dropped · `}
            {state.result.model} · ${state.result.cost_usd.toFixed(4)}
          </p>
        </div>
      )}
    </section>
  );
}

function formatPageRange(pages: number[]): string {
  const first = pages[0];
  const last = pages.at(-1);
  if (first === undefined || last === undefined) return "none";
  return first === last ? `${first}` : `${first}–${last}`;
}
