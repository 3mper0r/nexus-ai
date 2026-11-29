"use server";

import { refresh } from "next/cache";

import { deleteDocument, extractFacts, uploadDocument } from "@/lib/api/documents";
import type { ExtractionResult } from "@/lib/api/types";
import { formatBytes, MAX_UPLOAD_BYTES } from "@/lib/format";

/** The CSRF token the page submitted (hidden field); the API verifies it. */
function submittedCsrf(formData: FormData): string {
  const value = formData.get("csrf");
  return typeof value === "string" ? value : "";
}

export type UploadState =
  | { kind: "idle" }
  | { kind: "accepted" | "duplicate"; message: string; filename: string }
  | { kind: "error"; message: string };

/**
 * Forwards the upload to the API from the Next.js server (ADR 0007: the browser
 * never talks to the API directly). The API is the authority on validation; the
 * checks here only avoid a pointless round trip.
 */
export async function uploadAction(_previous: UploadState, formData: FormData): Promise<UploadState> {
  const file = formData.get("file");
  if (!(file instanceof File) || file.size === 0) {
    return { kind: "error", message: "Choose a PDF file to upload." };
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return {
      kind: "error",
      message: `The file is ${formatBytes(file.size)}; the limit is ${formatBytes(MAX_UPLOAD_BYTES)}.`,
    };
  }

  const result = await uploadDocument(file, submittedCsrf(formData), `web-${crypto.randomUUID()}`);
  if (!result.ok) {
    return { kind: "error", message: result.error.message };
  }
  refresh();
  if (result.status === 200) {
    return {
      kind: "duplicate",
      filename: result.data.filename,
      message:
        result.data.status === "ready"
          ? "This file is already in the library. Nothing was re-processed."
          : "This file is already being processed.",
    };
  }
  return {
    kind: "accepted",
    filename: result.data.filename,
    message:
      result.data.attempts > 1
        ? `Retrying ingestion (attempt ${result.data.attempts}).`
        : "Uploaded. Text extraction and embedding run in the background.",
  };
}

export type DeleteState = { error: string | null };

export async function deleteAction(
  id: string,
  _previous: DeleteState,
  formData: FormData,
): Promise<DeleteState> {
  const result = await deleteDocument(id, submittedCsrf(formData));
  if (!result.ok) {
    return { error: result.error.message };
  }
  refresh();
  return { error: null };
}

export type ExtractState =
  | { kind: "idle" }
  | { kind: "done"; result: ExtractionResult }
  | { kind: "error"; message: string };

/** Structured extraction of key facts (M3). Server Action: the origin check is built in. */
export async function extractAction(id: string, _previous: ExtractState, formData: FormData): Promise<ExtractState> {
  const raw = formData.get("focus");
  const focus = typeof raw === "string" && raw.trim() ? raw.trim().slice(0, 300) : null;
  const result = await extractFacts(id, focus, submittedCsrf(formData));
  if (!result.ok) return { kind: "error", message: result.error.message };
  return { kind: "done", result: result.data };
}
