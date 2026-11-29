import "server-only";

import { apiRequest } from "./client";
import { isSearchResponse, type SearchResponse } from "./types";

/** Query embedding waits behind an in-flight ingestion batch (~1-2 s worst case). */
const SEARCH_TIMEOUT_MS = 10_000;

/**
 * Search is a read that the API exposes as POST, so it carries the session's CSRF token.
 * The search page runs it on GET navigation with the token from `/auth/me`: safe only
 * because search changes nothing (a forged navigation shows results to the victim
 * alone). State-changing calls always forward the token the page submitted.
 */
export function searchDocuments(input: {
  query: string;
  topK: number;
  documentIds?: string[];
  csrf: string;
}) {
  return apiRequest<SearchResponse>("/api/v1/search", {
    method: "POST",
    csrf: input.csrf,
    body: {
      query: input.query,
      top_k: input.topK,
      ...(input.documentIds?.length ? { document_ids: input.documentIds } : {}),
    },
    guard: isSearchResponse,
    timeoutMs: SEARCH_TIMEOUT_MS,
  });
}
