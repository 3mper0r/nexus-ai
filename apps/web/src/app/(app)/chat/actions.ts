"use server";

import { redirect } from "next/navigation";

import { createConversation, deleteConversation } from "@/lib/api/conversations";

export type ConversationActionState = { error: string | null };

function submittedCsrf(formData: FormData): string {
  const value = formData.get("csrf");
  return typeof value === "string" ? value : "";
}

export async function createConversationAction(
  _previous: ConversationActionState,
  formData: FormData,
): Promise<ConversationActionState> {
  const result = await createConversation(submittedCsrf(formData));
  if (!result.ok) return { error: result.error.message };
  redirect(`/chat/${result.data.id}`);
}

export async function deleteConversationAction(
  id: string,
  _previous: ConversationActionState,
  formData: FormData,
): Promise<ConversationActionState> {
  const result = await deleteConversation(id, submittedCsrf(formData));
  if (!result.ok) return { error: result.error.message };
  redirect("/chat");
}
