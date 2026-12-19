import { describe, expect, it } from "vitest";
import { blobUrl, collectionFromRepo, parseGithubUrl, rawFileUrl, validRef } from "../repo";
import type { Repo } from "../../types/api";

describe("parseGithubUrl", () => {
  it.each([
    ["https://github.com/pallets/flask", { owner: "pallets", repo: "flask" }],
    ["github.com/pallets/flask.git", { owner: "pallets", repo: "flask" }],
    ["https://www.github.com/expressjs/express/", { owner: "expressjs", repo: "express" }],
    ["  https://github.com/a.b/c-d?tab=readme  ", { owner: "a.b", repo: "c-d" }],
  ])("%s", (url, want) => {
    expect(parseGithubUrl(url)).toEqual(want);
  });

  it.each(["https://gitlab.com/a/b", "https://github.com/onlyowner", "https://github.com/a/b/tree/main", "not a url"])("rejects %s", (url) => {
    expect(parseGithubUrl(url)).toBeNull();
  });
});

describe("collectionFromRepo", () => {
  it("makes a safe name", () => {
    expect(collectionFromRepo("Pallets", "Flask")).toBe("pallets-flask");
    expect(collectionFromRepo("a", "b")).toBe("a-b");
    expect(collectionFromRepo("a", "-")).toBe("a-repo"); // too short after cleaning
    const long = collectionFromRepo("o".repeat(40), "r".repeat(40));
    expect(long.length).toBeLessThanOrEqual(63);
    expect(long).toMatch(/^[a-z0-9][a-z0-9_-]*[a-z0-9]$/);
  });
});

describe("validRef (same rule as the backend)", () => {
  it.each(["", "main", "v2.0.1", "feature/login", "3e9e21f0a1b2c3d4e5f60718293a4b5c6d7e8f90"])("accepts %j", (r) => {
    expect(validRef(r)).toBe(true);
  });
  it.each(["-delete", "a..b", "branch.lock", "ends/", "ends.", "a//b", "has space", "x".repeat(101)])("rejects %j", (r) => {
    expect(validRef(r)).toBe(false);
  });
});

describe("file links", () => {
  const repo: Repo = { name: "n", url: "u", owner: "o", repo: "r", indexedAt: 0, sha: "abc123" };
  it("pin the indexed commit and encode paths", () => {
    expect(rawFileUrl(repo, "src/my file#1.ts")).toBe("https://raw.githubusercontent.com/o/r/abc123/src/my%20file%231.ts");
    expect(blobUrl(repo, "a.py", "#L1-L2")).toBe("https://github.com/o/r/blob/abc123/a.py#L1-L2");
    expect(blobUrl({ ...repo, sha: undefined }, "a.py")).toBe("https://github.com/o/r/blob/HEAD/a.py");
  });
});
