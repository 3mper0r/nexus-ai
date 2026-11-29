/**
 * Response contracts for the NEXUS API (mirrors apps/api Pydantic models) plus
 * runtime guards. TypeScript types vanish at runtime, so data crossing the
 * network boundary is narrowed by a guard before it is trusted.
 */

export type LivenessResponse = { status: "ok" };

export type DependencyCheck = {
  status: "up" | "down";
  latency_ms: number | null;
  error: "timeout" | "unavailable" | "loading" | null;
};

export type ReadinessResponse = {
  status: "ready" | "not_ready";
  checks: Record<string, DependencyCheck>;
};

export type ApiErrorBody = {
  error: { code: string; message: string; request_id: string };
};

export type ApiFailureKind = "timeout" | "network" | "http" | "invalid_response";

export type ApiFailure = {
  kind: ApiFailureKind;
  message: string;
  status?: number;
  /** Stable machine-readable error code from the API envelope, when present. */
  code?: string;
  requestId?: string | null;
};

export type ApiResult<T> =
  | { ok: true; data: T; status: number; requestId: string | null; durationMs: number }
  | { ok: false; error: ApiFailure; durationMs: number };

export type Guard<T> = (value: unknown) => value is T;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isLivenessResponse(value: unknown): value is LivenessResponse {
  return isRecord(value) && value.status === "ok";
}

function isDependencyCheck(value: unknown): value is DependencyCheck {
  return (
    isRecord(value) &&
    (value.status === "up" || value.status === "down") &&
    (value.latency_ms === null || typeof value.latency_ms === "number") &&
    (value.error === null ||
      value.error === "timeout" ||
      value.error === "unavailable" ||
      value.error === "loading")
  );
}

export function isReadinessResponse(value: unknown): value is ReadinessResponse {
  return (
    isRecord(value) &&
    (value.status === "ready" || value.status === "not_ready") &&
    isRecord(value.checks) &&
    Object.values(value.checks).every(isDependencyCheck)
  );
}

export function isApiErrorBody(value: unknown): value is ApiErrorBody {
  return (
    isRecord(value) &&
    isRecord(value.error) &&
    typeof value.error.code === "string" &&
    typeof value.error.message === "string"
  );
}

// --- Documents (M1) ----------------------------------------------------------------

export const DOCUMENT_STATUSES = ["pending", "processing", "ready", "failed"] as const;
export type DocumentStatus = (typeof DOCUMENT_STATUSES)[number];

export type DocumentOut = {
  id: string;
  filename: string;
  status: DocumentStatus;
  error_code: string | null;
  size_bytes: number;
  page_count: number;
  chunk_count: number | null;
  attempts: number;
  embedding_model: string | null;
  sha256: string;
  created_at: string;
  updated_at: string;
};

export type DocumentList = { items: DocumentOut[]; next_cursor: string | null };

function isStringOrNull(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isNumberOrNull(value: unknown): value is number | null {
  return value === null || typeof value === "number";
}

export function isDocumentOut(value: unknown): value is DocumentOut {
  return (
    isRecord(value) &&
    typeof value.id === "string" &&
    typeof value.filename === "string" &&
    DOCUMENT_STATUSES.includes(value.status as DocumentStatus) &&
    isStringOrNull(value.error_code) &&
    typeof value.size_bytes === "number" &&
    typeof value.page_count === "number" &&
    isNumberOrNull(value.chunk_count) &&
    typeof value.attempts === "number" &&
    isStringOrNull(value.embedding_model) &&
    typeof value.sha256 === "string" &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string"
  );
}

export function isDocumentList(value: unknown): value is DocumentList {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(isDocumentOut) &&
    isStringOrNull(value.next_cursor)
  );
}

// --- Search (M1) -------------------------------------------------------------------

export type SearchResult = {
  chunk_id: string;
  document_id: string;
  filename: string;
  ordinal: number;
  page_start: number;
  page_end: number;
  text: string;
  score: number;
};

export type SearchResponse = {
  query: string;
  results: SearchResult[];
  embedding_model: string;
  took_ms: number;
};

function isSearchResult(value: unknown): value is SearchResult {
  return (
    isRecord(value) &&
    typeof value.chunk_id === "string" &&
    typeof value.document_id === "string" &&
    typeof value.filename === "string" &&
    typeof value.ordinal === "number" &&
    typeof value.page_start === "number" &&
    typeof value.page_end === "number" &&
    typeof value.text === "string" &&
    typeof value.score === "number"
  );
}

export function isSearchResponse(value: unknown): value is SearchResponse {
  return (
    isRecord(value) &&
    typeof value.query === "string" &&
    Array.isArray(value.results) &&
    value.results.every(isSearchResult) &&
    typeof value.embedding_model === "string" &&
    typeof value.took_ms === "number"
  );
}

// --- Conversations and grounded answers (M2) -----------------------------------------

export const MESSAGE_STATUSES = [
  "streaming",
  "complete",
  "no_context",
  "truncated",
  "refused",
  "failed",
  "cancelled",
  "interrupted",
] as const;
export type MessageStatus = (typeof MESSAGE_STATUSES)[number];

export type Citation = {
  number: number;
  document_id: string;
  filename: string;
  page_start: number;
  page_end: number;
  chunk_ids: string[];
  text: string;
};

export type AnswerMode = "rag" | "agent";

export type AgentStepStatus = "running" | "ok" | "error" | "refused" | "repeated" | "failed" | "cancelled";

/** One step of an agent run: a model call or a tool call (no model reasoning is ever stored). */
export type AgentStep = {
  ordinal: number;
  kind: "model" | "tool";
  name: string;
  status: AgentStepStatus;
  input: Record<string, unknown>;
  summary: Record<string, unknown>;
  cost_usd: number | null;
  duration_ms: number | null;
};

export type AgentRun = {
  status: string;
  stop_reason: string | null;
  model_calls: number;
  tool_calls: number;
  cost_usd: number | null;
  steps: AgentStep[];
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  mode: AnswerMode;
  content: string;
  status: MessageStatus;
  citations: Citation[];
  grounded: boolean | null;
  model: string | null;
  input_tokens: number | null;
  cache_creation_tokens: number | null;
  cache_read_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
  stop_reason: string | null;
  stop_category: string | null;
  error_code: string | null;
  ttft_ms: number | null;
  total_ms: number | null;
  created_at: string;
  agent: AgentRun | null;
};

export type ConversationSummary = { id: string; title: string; created_at: string; updated_at: string };
export type ConversationDetail = ConversationSummary & { messages: ChatMessage[] };

export type LlmStatus = {
  configured: boolean;
  ready: boolean;
  model: string;
  effort: string;
  max_output_tokens: number;
  daily_budget_usd: number;
  spent_today_usd: number | null; // null: database unavailable
  remaining_today_usd: number | null;
  active_generations: number;
  max_concurrent_generations: number;
  agent: {
    configured: boolean;
    effort: string;
    limits: AgentLimits;
    active_runs: number;
    max_concurrent_runs: number;
    tool_backend?: ToolBackendStatus; // M4
  };
  extraction: { configured: boolean; char_budget: number };
  /** M5: the signed-in user's own spend against their daily cap. */
  user?: { daily_budget_usd: number; spent_today_usd: number | null; remaining_today_usd: number | null };
  tracing?: TracingStatus; // M4: optional, so an older API still parses
  evaluation?: { budget_usd: number };
};

export type ToolBackendStatus = {
  kind: "direct" | "mcp";
  available: boolean;
  problem: string | null;
};

export type TracingStatus = {
  enabled: boolean;
  requested: boolean;
  content: boolean;
  sample_rate: number | null;
  target: string | null;
  problem: string | null;
};

export type AgentLimits = {
  max_model_calls: number;
  max_tool_calls: number;
  max_parallel_tools: number;
  timeout_seconds: number;
  run_budget_usd: number;
  max_tool_result_chars: number;
};

export type ExtractedFact = { fact: string; page: number };

export type ExtractionResult = {
  document_id: string;
  filename: string;
  pages_covered: number[];
  truncated: boolean;
  char_budget: number;
  chars_sent: number;
  facts: ExtractedFact[];
  dropped_facts: number;
  model: string;
  cost_usd: number;
};

const isNumberOrNullValue = (v: unknown): v is number | null => v === null || typeof v === "number";
const isStringOrNullValue = (v: unknown): v is string | null => v === null || typeof v === "string";

export function isCitation(value: unknown): value is Citation {
  return (
    isRecord(value) &&
    typeof value.number === "number" &&
    typeof value.document_id === "string" &&
    typeof value.filename === "string" &&
    typeof value.page_start === "number" &&
    typeof value.page_end === "number" &&
    Array.isArray(value.chunk_ids) &&
    value.chunk_ids.every((id) => typeof id === "string") &&
    typeof value.text === "string"
  );
}

const AGENT_STEP_STATUSES: readonly string[] = ["running", "ok", "error", "refused", "repeated", "failed", "cancelled"];

export function isAgentStep(value: unknown): value is AgentStep {
  return (
    isRecord(value) &&
    typeof value.ordinal === "number" &&
    (value.kind === "model" || value.kind === "tool") &&
    typeof value.name === "string" &&
    AGENT_STEP_STATUSES.includes(value.status as string) &&
    isRecord(value.input) &&
    isRecord(value.summary) &&
    isNumberOrNullValue(value.cost_usd) &&
    isNumberOrNullValue(value.duration_ms)
  );
}

export function isAgentRun(value: unknown): value is AgentRun {
  return (
    isRecord(value) &&
    typeof value.status === "string" &&
    isStringOrNullValue(value.stop_reason) &&
    typeof value.model_calls === "number" &&
    typeof value.tool_calls === "number" &&
    isNumberOrNullValue(value.cost_usd) &&
    Array.isArray(value.steps) &&
    value.steps.every(isAgentStep)
  );
}

export function isChatMessage(value: unknown): value is ChatMessage {
  return (
    isRecord(value) &&
    typeof value.id === "string" &&
    (value.role === "user" || value.role === "assistant") &&
    (value.mode === "rag" || value.mode === "agent") &&
    (value.agent === null || value.agent === undefined || isAgentRun(value.agent)) &&
    typeof value.content === "string" &&
    MESSAGE_STATUSES.includes(value.status as MessageStatus) &&
    Array.isArray(value.citations) &&
    value.citations.every(isCitation) &&
    (value.grounded === null || typeof value.grounded === "boolean") &&
    isStringOrNullValue(value.model) &&
    isNumberOrNullValue(value.input_tokens) &&
    isNumberOrNullValue(value.cache_creation_tokens) &&
    isNumberOrNullValue(value.cache_read_tokens) &&
    isNumberOrNullValue(value.output_tokens) &&
    isNumberOrNullValue(value.cost_usd) &&
    isStringOrNullValue(value.stop_reason) &&
    isStringOrNullValue(value.stop_category) &&
    isStringOrNullValue(value.error_code) &&
    isNumberOrNullValue(value.ttft_ms) &&
    isNumberOrNullValue(value.total_ms) &&
    typeof value.created_at === "string"
  );
}

export function isConversationSummary(value: unknown): value is ConversationSummary {
  return (
    isRecord(value) &&
    typeof value.id === "string" &&
    typeof value.title === "string" &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string"
  );
}

export function isConversationList(value: unknown): value is ConversationSummary[] {
  return Array.isArray(value) && value.every(isConversationSummary);
}

export function isConversationDetail(value: unknown): value is ConversationDetail {
  return (
    isConversationSummary(value) &&
    "messages" in value &&
    Array.isArray(value.messages) &&
    value.messages.every(isChatMessage)
  );
}

export function isLlmStatus(value: unknown): value is LlmStatus {
  return (
    isRecord(value) &&
    typeof value.configured === "boolean" &&
    typeof value.ready === "boolean" &&
    typeof value.model === "string" &&
    typeof value.effort === "string" &&
    typeof value.max_output_tokens === "number" &&
    typeof value.daily_budget_usd === "number" &&
    isNumberOrNullValue(value.spent_today_usd) &&
    isNumberOrNullValue(value.remaining_today_usd) &&
    typeof value.active_generations === "number" &&
    typeof value.max_concurrent_generations === "number" &&
    isRecord(value.agent) &&
    typeof value.agent.configured === "boolean" &&
    isRecord(value.agent.limits) &&
    isRecord(value.extraction) &&
    typeof value.extraction.configured === "boolean" &&
    typeof value.extraction.char_budget === "number"
  );
}

export function isExtractionResult(value: unknown): value is ExtractionResult {
  return (
    isRecord(value) &&
    typeof value.document_id === "string" &&
    typeof value.filename === "string" &&
    Array.isArray(value.pages_covered) &&
    typeof value.truncated === "boolean" &&
    typeof value.char_budget === "number" &&
    typeof value.chars_sent === "number" &&
    Array.isArray(value.facts) &&
    value.facts.every((f) => isRecord(f) && typeof f.fact === "string" && typeof f.page === "number") &&
    typeof value.dropped_facts === "number" &&
    typeof value.model === "string" &&
    typeof value.cost_usd === "number"
  );
}

// Server-Sent Events from POST /api/v1/conversations/{id}/messages

export type AnswerUsage = {
  input_tokens: number | null;
  cache_creation_tokens: number | null;
  cache_read_tokens: number | null;
  output_tokens: number | null;
};

export type StreamEvent =
  | {
      event: "meta";
      data: {
        conversation_id: string;
        user_message_id: string;
        message_id: string;
        model: string;
        sources: { document_id: string; filename: string; passages: number }[];
        mode?: AnswerMode;
        limits?: AgentLimits;
      };
    }
  | { event: "delta"; data: { text: string; step?: number } }
  | { event: "step"; data: { step: number; model_call: number; final: boolean } }
  | { event: "tool_call"; data: { step: number; id: string; name: string; input: Record<string, unknown> } }
  | {
      event: "tool_result";
      data: { step: number; id: string; name: string; status: AgentStepStatus; summary: Record<string, unknown> };
    }
  | { event: "citation"; data: Citation }
  | {
      event: "done";
      data: {
        message_id: string;
        status: MessageStatus;
        grounded: boolean | null;
        stop_reason?: string | null;
        stop_category?: string | null;
        usage?: AnswerUsage;
        cost_usd: number | null;
        ttft_ms?: number | null;
        total_ms?: number | null;
        agent?: { status: string; stop_reason: string | null; model_calls: number; tool_calls: number };
      };
    }
  | {
      event: "error";
      data: { message_id: string; code: string; message: string; retryable: boolean; retry_after: number | null };
    };

export function parseStreamEvent(name: string, raw: string): StreamEvent | null {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isRecord(data)) return null;
  switch (name) {
    case "meta":
      return typeof data.message_id === "string" && Array.isArray(data.sources)
        ? ({ event: "meta", data } as StreamEvent)
        : null;
    case "delta":
      return typeof data.text === "string"
        ? { event: "delta", data: { text: data.text, step: typeof data.step === "number" ? data.step : undefined } }
        : null;
    case "step":
      return typeof data.step === "number" && typeof data.model_call === "number" && typeof data.final === "boolean"
        ? { event: "step", data: { step: data.step, model_call: data.model_call, final: data.final } }
        : null;
    case "tool_call":
      return typeof data.step === "number" &&
        typeof data.id === "string" &&
        typeof data.name === "string" &&
        isRecord(data.input)
        ? { event: "tool_call", data: { step: data.step, id: data.id, name: data.name, input: data.input } }
        : null;
    case "tool_result":
      return typeof data.step === "number" &&
        typeof data.id === "string" &&
        typeof data.name === "string" &&
        AGENT_STEP_STATUSES.includes(data.status as string) &&
        isRecord(data.summary)
        ? ({ event: "tool_result", data } as StreamEvent)
        : null;
    case "citation":
      return isCitation(data) ? { event: "citation", data } : null;
    case "done":
      return typeof data.message_id === "string" &&
        MESSAGE_STATUSES.includes(data.status as MessageStatus)
        ? ({ event: "done", data } as StreamEvent)
        : null;
    case "error":
      return typeof data.code === "string" && typeof data.message === "string"
        ? ({ event: "error", data } as StreamEvent)
        : null;
    default:
      return null;
  }
}

// --- Accounts (M5) -------------------------------------------------------------------

export type SessionUser = { id: string; email: string };

/** Returned once by sign-in/sign-up: the token goes into the HttpOnly cookie. */
export type IssuedSession = { user: SessionUser; session_token: string; csrf_token: string };

export type Me = { user: SessionUser; csrf_token: string; registration_open: boolean };

export type ActiveSession = {
  id: string;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  user_agent: string | null;
  current: boolean;
};

function isSessionUser(value: unknown): value is SessionUser {
  return isRecord(value) && typeof value.id === "string" && typeof value.email === "string";
}

export function isIssuedSession(value: unknown): value is IssuedSession {
  return (
    isRecord(value) &&
    isSessionUser(value.user) &&
    typeof value.session_token === "string" &&
    typeof value.csrf_token === "string"
  );
}

export function isMe(value: unknown): value is Me {
  return (
    isRecord(value) &&
    isSessionUser(value.user) &&
    typeof value.csrf_token === "string" &&
    typeof value.registration_open === "boolean"
  );
}

export function isActiveSessionList(value: unknown): value is ActiveSession[] {
  return (
    Array.isArray(value) &&
    value.every(
      (s) =>
        isRecord(s) &&
        typeof s.id === "string" &&
        typeof s.last_seen_at === "string" &&
        typeof s.current === "boolean",
    )
  );
}

export function isAuthOptions(value: unknown): value is { registration_open: boolean } {
  return isRecord(value) && typeof value.registration_open === "boolean";
}
