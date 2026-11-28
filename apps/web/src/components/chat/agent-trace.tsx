import Link from "next/link";

import type { AgentRun, AgentStep } from "@/lib/api/types";

/**
 * The visible record of an agent run: model steps (with the short notes the model
 * wrote before calling tools) and tool calls with their validated arguments, status
 * and the documents/pages they retrieved. Model reasoning is never shown or stored.
 */

const TOOL_LABELS: Record<string, string> = {
  search_documents: "Search",
  list_documents: "List documents",
  read_pages: "Read pages",
};

const STOP_REASONS: Record<string, string> = {
  max_model_calls: "the step limit was reached",
  max_tool_calls: "the tool-call limit was reached",
  run_budget: "the cost limit for one question was reached",
  daily_budget: "the daily budget was reached",
  time_limit: "the time limit was approaching",
  timeout: "the time limit was reached",
  tool_result_budget: "the amount of retrieved text reached its limit",
};

const STATUS_STYLE: Record<AgentStep["status"], { label: string; className: string }> = {
  running: { label: "running", className: "border-accent/40 text-accent" },
  ok: { label: "done", className: "border-success/40 text-success" },
  error: { label: "error", className: "border-danger/40 text-danger" },
  refused: { label: "not run (limit)", className: "border-warning/40 text-warning" },
  repeated: { label: "skipped (repeat)", className: "border-border-strong text-muted" },
  failed: { label: "failed", className: "border-danger/40 text-danger" },
  cancelled: { label: "stopped", className: "border-border-strong text-muted" },
};

const ERROR_TEXT: Record<string, string> = {
  invalid_arguments: "invalid arguments",
  unknown_tool: "unknown tool",
  document_not_found: "document not found",
  page_out_of_range: "page out of range",
  tool_timeout: "timed out",
  tool_failed: "tool failed",
  limit_reached: "limit reached",
  tool_result_budget: "retrieval limit reached",
};

type Props = { run: AgentRun; live: boolean };

export function AgentTrace({ run, live }: Props) {
  const tools = run.steps.filter((s) => s.kind === "tool");
  const limitNote = run.stop_reason ? STOP_REASONS[run.stop_reason] : undefined;
  return (
    <details open={live || undefined} className="group rounded-md border border-border bg-canvas/60">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-xs text-muted marker:hidden">
        <span className="font-mono uppercase tracking-[0.18em] text-accent">Research</span>
        <span>
          {run.model_calls} {run.model_calls === 1 ? "step" : "steps"} · {tools.length}{" "}
          {tools.length === 1 ? "tool call" : "tool calls"}
          {run.cost_usd !== null && ` · $${run.cost_usd.toFixed(4)}`}
        </span>
        {live && <span className="size-1.5 animate-pulse rounded-full bg-accent" aria-hidden="true" />}
        <span className="ml-auto group-open:hidden">Show</span>
      </summary>
      <ol className="space-y-1.5 border-t border-border px-3 py-2" aria-label="Research steps">
        {run.steps.map((step) =>
          step.kind === "model" ? <ModelStep key={step.ordinal} step={step} /> : <ToolStep key={step.ordinal} step={step} />,
        )}
      </ol>
      {limitNote && (
        <p className="border-t border-border px-3 py-2 text-xs text-warning">
          Research stopped early because {limitNote}; the answer uses what was found.
        </p>
      )}
    </details>
  );
}

function ModelStep({ step }: { step: AgentStep }) {
  const note = typeof step.summary.text === "string" ? step.summary.text : "";
  const final = step.summary.final === true;
  return (
    <li className="text-xs text-muted">
      <span className="font-mono text-[11px] text-foreground/70">Claude</span>
      {final ? " · final answer (no tools)" : ""}
      {step.status === "failed" ? " · failed" : ""}
      {step.status === "cancelled" ? " · stopped" : ""}
      {note && <span className="ml-1 italic text-foreground/80">“{note}”</span>}
    </li>
  );
}

function ToolStep({ step }: { step: AgentStep }) {
  const style = STATUS_STYLE[step.status];
  const error = typeof step.summary.error === "string" ? (ERROR_TEXT[step.summary.error] ?? step.summary.error) : null;
  const documents = Array.isArray(step.summary.documents) ? step.summary.documents : [];
  return (
    <li className="space-y-1 rounded border border-border bg-surface/60 px-2 py-1.5 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-foreground">{TOOL_LABELS[step.name] ?? step.name}</span>
        <span className="min-w-0 truncate font-mono text-[11px] text-muted">{describeInput(step)}</span>
        <span className={`ml-auto shrink-0 rounded-full border px-2 py-0.5 font-mono text-[10px] ${style.className}`}>
          {style.label}
        </span>
      </div>
      {error && <p className="text-danger">{error}</p>}
      {step.name === "list_documents" && typeof step.summary.count === "number" && (
        <p className="text-muted">{step.summary.count} documents listed</p>
      )}
      {step.name !== "list_documents" && documents.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Retrieved sources">
          {documents.map((doc, index) => {
            if (typeof doc !== "object" || doc === null) return null;
            const d = doc as { document_id?: unknown; filename?: unknown; pages?: unknown };
            if (typeof d.document_id !== "string" || typeof d.filename !== "string") return null;
            const pages = Array.isArray(d.pages) ? d.pages.filter((p): p is number => typeof p === "number") : [];
            return (
              <li key={`${d.document_id}-${index}`}>
                <Link
                  href={`/search?doc=${d.document_id}`}
                  className="inline-flex max-w-[16rem] items-center gap-1 rounded-full border border-accent/30 px-2 py-0.5 text-[11px] text-accent hover:bg-accent-subtle"
                >
                  <span className="truncate">{d.filename}</span>
                  {pages.length > 0 && <span className="font-mono">p. {pages.join(", ")}</span>}
                </Link>
              </li>
            );
          })}
        </ul>
      )}
      {step.status === "ok" && step.name === "search_documents" && step.summary.hits === 0 && (
        <p className="text-muted">No matching passages.</p>
      )}
    </li>
  );
}

function describeInput(step: AgentStep): string {
  const input = step.input;
  if (step.name === "search_documents" && typeof input.query === "string") return `“${input.query}”`;
  if (step.name === "read_pages" && typeof input.page_start === "number" && typeof input.page_end === "number") {
    return input.page_start === input.page_end ? `p. ${input.page_start}` : `pp. ${input.page_start}–${input.page_end}`;
  }
  if (step.name === "list_documents") {
    return typeof input.filename_contains === "string" ? `“${input.filename_contains}”` : "all";
  }
  return "";
}
