import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearUserHint, consumeLoginRedirect, loadUserHint, saveUserHint } from "../auth";

function fakeStorage() {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
    data,
  };
}

describe("user hint (public profile only, never a token)", () => {
  let storage: ReturnType<typeof fakeStorage>;
  beforeEach(() => {
    storage = fakeStorage();
    vi.stubGlobal("localStorage", storage);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("saves, loads and clears the profile", () => {
    expect(loadUserHint()).toBeNull();
    saveUserHint({ login: "alice", name: "Alice", avatar_url: "https://x/a.png" });
    expect(loadUserHint()).toEqual({ login: "alice", name: "Alice", avatar_url: "https://x/a.png" });
    clearUserHint();
    expect(loadUserHint()).toBeNull();
  });

  it("removes a token stored by old versions", () => {
    storage.setItem("ghgpt:token", "old.jwt.value");
    loadUserHint();
    expect(storage.data.has("ghgpt:token")).toBe(false);
  });

  it("ignores broken data", () => {
    storage.setItem("ghgpt:user", "{not json");
    expect(loadUserHint()).toBeNull();
    storage.setItem("ghgpt:user", JSON.stringify({ name: "no login" }));
    expect(loadUserHint()).toBeNull();
  });
});

describe("consumeLoginRedirect", () => {
  afterEach(() => vi.unstubAllGlobals());

  function at(hash: string) {
    const replaceState = vi.fn();
    vi.stubGlobal("window", { location: { hash, pathname: "/", search: "?x=1" } });
    vi.stubGlobal("history", { replaceState });
    return replaceState;
  }

  it("reads a successful login and wipes the hash", () => {
    const replace = at("#login=ok");
    expect(consumeLoginRedirect()).toEqual({ error: null, justLoggedIn: true });
    expect(replace).toHaveBeenCalledWith(null, "", "/?x=1");
  });

  it("reads a login error", () => {
    at("#auth_error=Sign-in%20failed");
    expect(consumeLoginRedirect()).toEqual({ error: "Sign-in failed", justLoggedIn: false });
  });

  it("leaves other pages alone", () => {
    const replace = at("");
    expect(consumeLoginRedirect()).toEqual({ error: null, justLoggedIn: false });
    expect(replace).not.toHaveBeenCalled();
  });
});
