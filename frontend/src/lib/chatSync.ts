import type { ChatMessage, Citation } from "../types/api";

/*
  Chats are saved on the server (PUT /chats/{repo}) so they follow the user to any device.
  localStorage stays as a fast cache. These helpers are pure, so the rules are unit-tested.
*/

// Same limits as the backend (backend-v2/app/schemas/chat.py)
export const MAX_SAVED_MESSAGES = 60;
export const MAX_SAVED_CONTENT_CHARS = 20_000;
export const MAX_SAVED_REFS = 40;
export const MAX_PATH_CHARS = 500;
// The server refuses request bodies over 256 KB; stay well under it.
export const MAX_SAVED_BYTES = 200_000;

export interface SavedMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources?: string[];
  citations?: Citation[];
  feedback?: "up" | "down";
  error?: boolean;
  ms?: number;
}

const bodyBytes = (messages: SavedMessage[]) => new TextEncoder().encode(JSON.stringify({ messages })).length;

/** What is sent to the server: within its limits, only set fields, oldest messages dropped until it fits. */
export function toSaved(messages: ChatMessage[]): SavedMessage[] {
  const out: SavedMessage[] = messages.slice(-MAX_SAVED_MESSAGES).map((m) => {
    const s: SavedMessage = { id: m.id.slice(0, 64), role: m.role, content: m.content.slice(0, MAX_SAVED_CONTENT_CHARS) };
    const sources = (m.sources ?? []).filter((p) => p.length <= MAX_PATH_CHARS).slice(0, MAX_SAVED_REFS);
    const citations = (m.citations ?? []).filter((c) => c.path.length <= MAX_PATH_CHARS).slice(0, MAX_SAVED_REFS);
    if (sources.length) s.sources = sources;
    if (citations.length) s.citations = citations;
    if (m.feedback) s.feedback = m.feedback;
    if (m.error) s.error = true;
    if (m.ms != null && m.ms >= 0 && m.ms <= 3_600_000) s.ms = m.ms;
    return s;
  });
  while (out.length && bodyBytes(out) > MAX_SAVED_BYTES) out.shift();
  return out;
}

/** Server messages → the app's messages (the server leaves out fields that aren't set). */
export function fromSaved(messages: SavedMessage[]): ChatMessage[] {
  return messages.map((m) => {
    const c: ChatMessage = { id: m.id, role: m.role, content: m.content };
    if (m.sources) c.sources = m.sources;
    if (m.citations) c.citations = m.citations.map((x) => ({ path: x.path, start_line: x.start_line ?? null, end_line: x.end_line ?? null }));
    if (m.feedback) c.feedback = m.feedback;
    if (m.error) c.error = true;
    if (m.ms != null) c.ms = m.ms;
    return c;
  });
}

/**
 * Which copy to show when a repo's chat is first loaded from the server in this visit.
 * - this browser has changes the server never got (`unsaved`) → keep them and upload them
 * - otherwise the server's copy wins (it may come from another device)
 * - nothing on the server yet but a chat here (from before chats were saved) → upload it
 */
export function pickInitial(
  local: ChatMessage[] | undefined,
  server: ChatMessage[],
  unsaved: boolean,
): { messages: ChatMessage[]; upload: boolean } {
  if (local?.length && (unsaved || !server.length)) return { messages: local, upload: true };
  return { messages: server.length ? server : local ?? [], upload: false };
}
