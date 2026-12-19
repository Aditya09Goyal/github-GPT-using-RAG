import { describe, expect, it } from "vitest";
import { MAX_SAVED_BYTES, MAX_SAVED_CONTENT_CHARS, MAX_SAVED_MESSAGES, fromSaved, pickInitial, toSaved } from "../chatSync";
import type { ChatMessage } from "../../types/api";

const user = (id: string, content = "q"): ChatMessage => ({ id, role: "user", content });
const answer: ChatMessage = {
  id: "a1",
  role: "assistant",
  content: "In auth.py [1].",
  sources: ["app/auth.py"],
  citations: [{ path: "app/auth.py", start_line: 12, end_line: 40 }],
  feedback: "up",
  ms: 3200,
  streaming: false,
};

describe("toSaved", () => {
  it("keeps only the fields that are set, and never the streaming flag", () => {
    expect(toSaved([user("u1"), answer])).toEqual([
      { id: "u1", role: "user", content: "q" },
      { id: "a1", role: "assistant", content: "In auth.py [1].", sources: ["app/auth.py"], citations: answer.citations, feedback: "up", ms: 3200 },
    ]);
  });

  it("keeps the newest 60 messages", () => {
    const many = Array.from({ length: 75 }, (_, i) => user(`m${i}`));
    const saved = toSaved(many);
    expect(saved).toHaveLength(MAX_SAVED_MESSAGES);
    expect(saved[0].id).toBe("m15");
    expect(saved.at(-1)!.id).toBe("m74");
  });

  it("cuts very long messages to the server's limit", () => {
    expect(toSaved([user("u", "x".repeat(MAX_SAVED_CONTENT_CHARS + 50))])[0].content).toHaveLength(MAX_SAVED_CONTENT_CHARS);
  });

  it("drops the oldest messages until the request fits under the size limit", () => {
    const big = Array.from({ length: 30 }, (_, i) => user(`m${i}`, "é".repeat(15_000))); // 2 bytes per é
    const saved = toSaved(big);
    const bytes = new TextEncoder().encode(JSON.stringify({ messages: saved })).length;
    expect(bytes).toBeLessThanOrEqual(MAX_SAVED_BYTES);
    expect(saved.length).toBeGreaterThan(0);
    expect(saved.at(-1)!.id).toBe("m29"); // the newest are kept
  });

  it("leaves out values the server would refuse", () => {
    const odd: ChatMessage = { ...answer, sources: ["ok.py", "x".repeat(501)], ms: -5, error: false };
    const [s] = toSaved([odd]);
    expect(s.sources).toEqual(["ok.py"]);
    expect(s).not.toHaveProperty("ms");
    expect(s).not.toHaveProperty("error");
  });
});

describe("fromSaved", () => {
  it("restores missing line numbers as null and round-trips a chat", () => {
    const [m] = fromSaved([{ id: "a", role: "assistant", content: "x", citations: [{ path: "README.md" } as never] }]);
    expect(m.citations).toEqual([{ path: "README.md", start_line: null, end_line: null }]);
    const chat = [user("u1"), { ...answer, streaming: undefined }];
    expect(fromSaved(toSaved(chat))).toEqual([user("u1"), { ...answer, streaming: undefined }].map(({ streaming: _s, ...m }) => m));
  });
});

describe("pickInitial", () => {
  const local = [user("local")];
  const server = [user("server")];

  it("uses the server's copy (it may come from another device)", () => {
    expect(pickInitial(local, server, false)).toEqual({ messages: server, upload: false });
    expect(pickInitial(undefined, server, false)).toEqual({ messages: server, upload: false });
  });

  it("keeps and uploads changes the server never got", () => {
    expect(pickInitial(local, server, true)).toEqual({ messages: local, upload: true });
  });

  it("uploads a chat from before chats were saved on the server", () => {
    expect(pickInitial(local, [], false)).toEqual({ messages: local, upload: true });
  });

  it("does nothing when both are empty", () => {
    expect(pickInitial(undefined, [], false)).toEqual({ messages: [], upload: false });
    expect(pickInitial([], [], true)).toEqual({ messages: [], upload: false });
  });
});
