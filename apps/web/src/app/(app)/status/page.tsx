import type { Metadata } from "next";
import { connection } from "next/server";
import { Suspense } from "react";

import { StatusBadge } from "@/components/status-badge";
import { getLlmStatus } from "@/lib/api/conversations";
import { getLiveness, getReadiness } from "@/lib/api/health";
import type {
  ApiResult,
  DependencyCheck,
  LlmStatus,
  ReadinessResponse,
} from "@/lib/api/types";

export const metadata: Metadata = { title: "System status" };

export default function StatusPage() {
  return (
    <div className="space-y-8">
      <header className="space-y-2">
        <h1 tabIndex={-1} className="text-2xl font-semibold tracking-tight outline-none sm:text-3xl">
          System status
        </h1>
        <p className="text-muted">
          Live probes against the NEXUS API, evaluated on the server for every request.
        </p>
      </header>
      {/* The static shell above is prerendered; the panel streams in at request time. */}
      <Suspense fallback={<StatusSkeleton />}>
        <HealthPanel />
      </Suspense>
    </div>
  );
}

async function HealthPanel() {
  // Opt out of prerendering: this must reflect the backend *now*, never build time.
  await connection();
  const requestId = `web-${crypto.randomUUID()}`;
  const [liveness, readiness, llm] = await Promise.all([
    getLiveness(requestId),
    getReadiness(requestId),
    getLlmStatus(),
  ]);
  const checkedAt = new Date().toISOString();

  return (
    <div className="space-y-4">
      {!liveness.ok && (
        <div
          role="alert"
          className="rounded-card border border-danger/30 bg-danger/10 p-4 text-sm text-danger"
        >
          <p className="font-medium">The API is unavailable.</p>
          <p className="mt-1 text-danger/90">
            {liveness.error.message} Start it with <code className="font-mono">make api</code>.
          </p>
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        <ProbeCard
          title="API process"
          description="Liveness: the HTTP process is up and serving requests."
          badge={
            liveness.ok
              ? { tone: "success", label: "live" }
              : { tone: "danger", label: liveness.error.kind }
          }
          rows={[
            ["Endpoint", "GET /api/v1/health/live"],
            ["Round trip", `${liveness.durationMs} ms`],
            ["Request ID", liveness.ok ? (liveness.requestId ?? "n/a") : "n/a"],
          ]}
        />
        <DatabaseCard readiness={readiness} />
        <EmbeddingModelCard readiness={readiness} />
        <ToolBackendCard llm={llm} />
        <TracingCard llm={llm} />
        <EvaluationCard llm={llm} />
        <BudgetCard llm={llm} />
      </div>

      <p className="break-all font-mono text-xs text-muted">
        Checked at <time dateTime={checkedAt}>{checkedAt}</time> · correlation{" "}
        <span className="text-foreground">{requestId}</span>
      </p>
    </div>
  );
}

function DatabaseCard({ readiness }: { readiness: ApiResult<ReadinessResponse> }) {
  if (!readiness.ok) {
    return (
      <ProbeCard
        title="Database"
        description="Readiness: PostgreSQL reachable within the health-check timeout."
        badge={{ tone: "neutral", label: "unknown" }}
        rows={[
          ["Endpoint", "GET /api/v1/health/ready"],
          ["Reason", readiness.error.message],
        ]}
      />
    );
  }

  const database: DependencyCheck | undefined = readiness.data.checks.database;
  const isUp = database?.status === "up";
  return (
    <ProbeCard
      title="Database"
      description="Readiness: PostgreSQL reachable within the health-check timeout."
      badge={isUp ? { tone: "success", label: "ready" } : { tone: "warning", label: "not ready" }}
      rows={[
        ["Endpoint", `GET /api/v1/health/ready → ${readiness.status}`],
        ["Query latency", database?.latency_ms != null ? `${database.latency_ms} ms` : "n/a"],
        ["Failure", database?.error ?? "none"],
      ]}
    />
  );
}

function EmbeddingModelCard({ readiness }: { readiness: ApiResult<ReadinessResponse> }) {
  const description = "Readiness: multilingual-e5-small loaded from the local model cache.";
  const model: DependencyCheck | undefined = readiness.ok
    ? readiness.data.checks.embedding_model
    : undefined;
  const badge: ProbeCardProps["badge"] = !readiness.ok
    ? { tone: "neutral", label: "unknown" }
    : model?.status === "up"
      ? { tone: "success", label: "loaded" }
      : model?.error === "loading"
        ? { tone: "warning", label: "loading" }
        : { tone: "danger", label: "unavailable" };
  return (
    <ProbeCard
      title="Embedding model"
      description={description}
      badge={badge}
      rows={[
        ["Model", "intfloat/multilingual-e5-small"],
        [
          "Hint",
          model?.error === "unavailable" ? "run make models, then restart the API" : "none",
        ],
      ]}
    />
  );
}

function ToolBackendCard({ llm }: { llm: ApiResult<LlmStatus> }) {
  const description = "Where agent tools run: in-process, or through our MCP server over stdio.";
  const backend = llm.ok ? llm.data.agent.tool_backend : undefined;
  if (!backend) {
    return (
      <ProbeCard
        title="Agent tools"
        description={description}
        badge={{ tone: "neutral", label: "unknown" }}
        rows={[["Reason", llm.ok ? "not reported by this API" : llm.error.message]]}
      />
    );
  }
  return (
    <ProbeCard
      title="Agent tools"
      description={description}
      badge={
        backend.available
          ? { tone: "success", label: backend.kind }
          : { tone: "warning", label: `${backend.kind} unavailable` }
      }
      rows={[
        ["Backend", backend.kind === "mcp" ? "MCP (stdio, allowlisted)" : "direct"],
        ["Problem", backend.problem ?? "none"],
        ["Setting", "AGENT_TOOL_BACKEND"],
      ]}
    />
  );
}

function TracingCard({ llm }: { llm: ApiResult<LlmStatus> }) {
  const description = "Langfuse traces of requests, model calls and tool calls.";
  const tracing = llm.ok ? llm.data.tracing : undefined;
  if (!tracing) {
    return (
      <ProbeCard
        title="Tracing"
        description={description}
        badge={{ tone: "neutral", label: "unknown" }}
        rows={[["Reason", llm.ok ? "not reported by this API" : llm.error.message]]}
      />
    );
  }
  const badge: ProbeCardProps["badge"] = tracing.enabled
    ? { tone: "success", label: "on" }
    : tracing.requested
      ? { tone: "warning", label: "misconfigured" }
      : { tone: "neutral", label: "off" };
  return (
    <ProbeCard
      title="Tracing"
      description={description}
      badge={badge}
      rows={[
        ["Target", tracing.target ?? "none"],
        ["Content", tracing.content ? "question and answer text included" : "metadata only"],
        [
          "Sample rate",
          tracing.sample_rate != null ? `${Math.round(tracing.sample_rate * 100)} %` : "n/a",
        ],
        ["Problem", tracing.problem ?? "none"],
      ]}
    />
  );
}

function BudgetCard({ llm }: { llm: ApiResult<LlmStatus> }) {
  const description = "Your daily API limit and the shared limit of this NEXUS instance.";
  if (!llm.ok) {
    return (
      <ProbeCard
        title="API budget"
        description={description}
        badge={{ tone: "neutral", label: "unknown" }}
        rows={[["Reason", llm.error.message]]}
      />
    );
  }
  const user = llm.data.user;
  const mine = user?.remaining_today_usd;
  const shared = llm.data.remaining_today_usd;
  const low = (mine != null && mine <= 0) || (shared != null && shared <= 0);
  return (
    <ProbeCard
      title="API budget"
      description={description}
      badge={low ? { tone: "warning", label: "used up" } : { tone: "success", label: "available" }}
      rows={[
        ["Your limit", user ? "$" + user.daily_budget_usd.toFixed(2) + " per day" : "n/a"],
        ["You spent today", user?.spent_today_usd != null ? "$" + user.spent_today_usd.toFixed(4) : "n/a"],
        ["Shared remaining", shared != null ? "$" + shared.toFixed(2) : "n/a"],
      ]}
    />
  );
}

function EvaluationCard({ llm }: { llm: ApiResult<LlmStatus> }) {
  const budget = llm.ok ? llm.data.evaluation?.budget_usd : undefined;
  return (
    <ProbeCard
      title="Evaluation"
      description="Offline retrieval metrics and opt-in, capped answer evaluation."
      badge={{ tone: "neutral", label: "offline" }}
      rows={[
        ["Retrieval", "make eval-retrieval (no API cost)"],
        ["Answers", "make eval-answers (paid)"],
        ["Cap per run", budget != null ? `$${budget.toFixed(2)}` : "n/a"],
      ]}
    />
  );
}

type ProbeCardProps = {
  title: string;
  description: string;
  badge: { tone: "success" | "danger" | "warning" | "neutral"; label: string };
  rows: ReadonlyArray<readonly [string, string]>;
};

function ProbeCard({ title, description, badge, rows }: ProbeCardProps) {
  return (
    // min-w-0: grid items default to min-width:auto, which would stop `truncate`
    // below from working and let long values widen the page on mobile.
    <section className="min-w-0 rounded-card border border-border bg-surface p-5" aria-label={title}>
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="font-medium">{title}</h2>
          <p className="mt-1 text-sm text-muted">{description}</p>
        </div>
        <StatusBadge tone={badge.tone} label={badge.label} />
      </div>
      <dl className="mt-5 space-y-2 border-t border-border pt-4 text-sm">
        {rows.map(([label, value]) => (
          <div key={label} className="flex justify-between gap-4">
            <dt className="shrink-0 text-muted">{label}</dt>
            <dd className="min-w-0 truncate text-right font-mono text-foreground" title={value}>
              {value}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function StatusSkeleton() {
  return (
    <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3" role="status" aria-busy="true" aria-label="Loading status">
      {[0, 1, 2].map((key) => (
        <div key={key} className="h-48 animate-pulse rounded-card border border-border bg-surface" />
      ))}
    </div>
  );
}
